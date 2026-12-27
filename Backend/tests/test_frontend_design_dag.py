"""走生产 Adapter 和 DAG 编译验证多文件、公共模块与确认。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.graph.nodes.task_planning_adapter import create_async_workflow_planning_adapter
from app.services.frontend_design_contracts import table_rows
from app.services.unit_generation_contracts import UnitGenerationAttemptResult
from app.workspace.frontend_design_documents import design_digest, parse_design, read_design, replace_design_on_commit
from app.workspace.task_documents import load_pending_build_task_plan
from tests.dag_planning_baseline_fixtures import execution_scope
from tests.dag_planning_orchestrator_fixtures import model_tasks
from tests.frontend_design_fixtures import SimpleFrontendDesignModel, page_design_fields
from tests.test_async_workflow_planning_adapter import PlanningAdapterFixture
from tests.test_build_task_reuse_workspace import _ready_template

SHARED = "frontend/src/constants/orderStatus.ts"
MODULE_TASK = "frontend:shared:order-status::implementation"


class FrontendDesignDagTests(PlanningAdapterFixture):
    """同时测试确定性候选、局部设计校验和发布保护。"""

    def setUp(self):
        """只替换模型，保留生产事实读取、文档存储和拓扑编译。"""
        super().setUp()
        _ready_template(self.workspace)
        self.state = self._state(execution_scope())
        self.model = SimpleFrontendDesignModel(self.workspace, self._custom)
        self.enterContext(patch("app.services.frontend_implementation_design.create_chat_model", return_value=self.model))
        self.adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=self._generate)

    def _custom(self, sections, data):
        """模拟列表私有列配置引用应用级业务字典。"""
        key, page = next(iter(data["pages"].items()))
        entry = page["entry"]
        sections[("Page", key)] = page_design_fields(
            entry, private=entry.replace("index.tsx", "columns.ts"),
            dependency="order-status", dependency_path=SHARED,
        )
        sections[("Shared Module", "order-status")] = {
            "Files": f"| {SHARED} | add | 业务字典 |", "Dependencies": "none", "Imports": "none",
            "Exports": f"| {SHARED} | ORDER_STATUS |",
            "Contract": "提供一致的订单状态字典。",
        }

    async def _generate(self, job, **kwargs):
        """按冻结职责产生正常模型候选，记录真实调用所属的 Unit。"""
        self.generated_jobs.append(job)
        tasks = model_tasks(job)
        return UnitGenerationAttemptResult(identity=job.identity, input_fingerprint=job.context.input_fingerprint,
                                           raw_response=json.dumps({"tasks": tasks}), tasks=tasks)

    async def _pending(self):
        """从生产入口生成并安全回读 Pending 草稿。"""
        result = await self.adapter(self.state)
        pending = load_pending_build_task_plan(self.state)
        self.assertIsNotNone(pending, result.get("clarification"))
        return pending

    def _action(self, pending, action):
        """按原 DAG 审阅协议组装确认或重生成动作。"""
        identity = pending["draft_identity"]
        return {**self.state, "build_task_plan_confirmation": {"action": action,
                    "planning_run_id": identity["planning_run_id"], "draft_digest": identity["draft_digest"]}}

    async def test_shared_candidate_and_page_confirm(self):
        """页面精确多文件、共享模块唯一 Task 和原确认门串通。"""
        pending = await self._pending()
        self.assertIsNone(read_design(self.workspace))
        self.assertIsNotNone(read_design(self.workspace, pending=True))
        registry = pending["task_registry"]
        task = next(value for key, value in registry.items() if key.startswith("page:"))
        self.assertEqual(len(task["target_files"]), 2)
        self.assertIn(MODULE_TASK, task["dependencies"])
        self.assertNotIn(SHARED, task["allowed_paths"])
        self.assertEqual(registry[MODULE_TASK]["execution_strategy"], "agent")
        self.assertNotIn("frontend:shared:order-status", {job.context.unit_id for job in self.generated_jobs})
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "completed", result.get("clarification"))
        self.assertEqual(len(self.model.calls), 1)
        self.assertIsNotNone(read_design(self.workspace))
        self.assertIsNone(read_design(self.workspace, pending=True))

    async def test_existing_source_dependency_retry_and_confirm(self):
        """遗漏已有 Hook 时先反馈，补齐后不伪造实施任务，且只读复用进入正式计划。"""
        from tests.test_frontend_design_execution import _write

        path = "frontend/src/hooks/useOrders.ts"
        _write(self.workspace, path, "export function useOrders() { return []; }")
        _write(self.workspace, "frontend/src/pages/Orders/index.tsx",
               "import {useOrders} from '@/hooks/useOrders'; export default function Orders(){return useOrders()}")

        def reuse(sections, data):
            """第一轮只有技术决策，第二轮按错误反馈补上模块和依赖。"""
            page = sections["Page", "orders"]
            page.pop("Imports")
            page["Technical Decisions"] = "复用 `useOrders` 查询。"
            if data["validationFeedback"]:
                page["Dependencies"] = "| orders-hook |"
                sections["Shared Module", "orders-hook"] = {
                    "Files": f"| {path} | reuse | 订单查询 |",
                    "Contract": f"- 公开接口：`{path}` → `useOrders`",
                }

        self.model.custom = reuse
        pending = await self._pending()
        self.assertEqual(len(self.model.calls), 2)
        self.assertIn(path, self.model.calls[1]["validationFeedback"])
        registry = pending["task_registry"]
        self.assertNotIn("frontend:shared:orders-hook::implementation", registry)
        page = registry["page:orders::page"]
        self.assertNotIn(path, page["allowed_paths"])
        self.assertIn(path, page["frontend_design"]["shared_dependencies"][0]["source_proof"]["digests"])
        # 同名导出仍在，只有正文改变也必须阻止旧草稿确认。
        _write(self.workspace, path, "export function useOrders() { return [1]; }")
        stale = await self.adapter(self._action(pending, "confirm"))
        self.assertNotEqual(stale["status"], "completed")
        self.assertIsNone(read_design(self.workspace))
        _write(self.workspace, path, "export function useOrders() { return []; }")
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "completed", result.get("clarification"))

    async def test_recheck_cached_design_against_current_imports(self):
        """设计指纹未变，后续落地的真实导入仍可揭示依赖遗漏并触发重新生成。"""
        from tests.test_frontend_design_execution import _write

        def decisions(sections, data):
            """初次规划尚无现成模块，重新规划时依据反馈声明真实依赖。"""
            page = sections["Page", "orders"]
            page["Technical Decisions"] = "使用 `ORDER_STATUS`。"
            if data["validationFeedback"]:
                page["Dependencies"] = "| order-status |"
                sections["Shared Module", "order-status"] = {
                    "Files": f"| {SHARED} | reuse | 业务字典 |",
                    "Contract": f"- 公开接口：`{SHARED}` → `ORDER_STATUS`",
                }

        self.model.custom = decisions
        first = await self._pending()
        await self.adapter(self._action(first, "confirm"))
        _write(self.workspace, SHARED, "export const ORDER_STATUS = 'ready';")
        _write(self.workspace, "frontend/src/pages/Orders/index.tsx",
               "import {ORDER_STATUS} from '@/constants/orderStatus'; export default () => ORDER_STATUS;")
        self.state["active_run_id"] = "new-import"
        await self._pending()
        self.assertEqual(len(self.model.calls), 2)
        self.assertIn(SHARED, self.model.calls[1]["validationFeedback"])

    async def test_tampered_candidate_cannot_confirm(self):
        """候选被手工改动后不提升任何正式结果。"""
        pending = await self._pending()
        with replace_design_on_commit(self.workspace, "# changed\n", pending=True):
            pass
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertNotEqual(result["status"], "completed")
        self.assertIsNone(read_design(self.workspace))
        self.assertEqual(len(self.model.calls), 1)

    async def test_private_component_hook_and_calculation_share_page_task(self):
        """私有组件、Hook 与纯计算文件随页面任务授权，不产生新的公共任务。"""
        private_files = {
            "OrderCards.tsx": "重复订单卡片",
            "useOrderSelection.ts": "本页选择联动",
            "calculateTotals.ts": "订单统计纯计算",
        }
        expected = set()

        def private_design(sections, data):
            """附加三个不同职责的本页文件，保留默认页面入口。"""
            key, page = next(iter(data["pages"].items()))
            entry = page["entry"]
            fields = sections[("Page", key)] = page_design_fields(entry)
            expected.add(entry)
            for name, role in private_files.items():
                path = entry.removesuffix("index.tsx") + name
                fields["Files"] += f"\n| {path} | add | {role} |"
                expected.add(path)

        self.model.custom = private_design
        pending = await self._pending()
        frontend_tasks = [task for task in pending["task_registry"].values()
                          if task.get("owner") == "frontend"]
        page, = [task for task in frontend_tasks if task.get("frontend_design")]
        self.assertTrue(page["id"].startswith("page:"))
        self.assertEqual(set(page["target_files"]), expected)
        self.assertEqual(set(page["allowed_paths"]), expected)

    async def test_file_actions_corrected_before_dag_freeze_and_publication(self):
        """两类状态不符一次修正，正确动作原样交给任务及正式 Markdown。"""
        from tests.test_frontend_design_execution import _write

        entry = "frontend/src/pages/Orders/index.tsx"
        columns = "frontend/src/pages/Orders/columns.ts"
        types = "frontend/src/pages/Orders/types.ts"
        _write(self.workspace, entry, "export default function Orders() { return null; }")
        _write(self.workspace, types, "export type Row = { id: string };")

        def mismatch(sections, data):
            """返回两条状态不符、两条状态一致的模型文件操作。"""
            self._custom(sections, data)
            fields = sections[("Page", "orders")]
            fields["Files"] = fields["Files"].replace(f"{columns} | add |", f"{columns} | modify |")
            fields["Files"] += f"\n| {types} | modify | 行类型 |"

        self.model.custom = mismatch
        with self.assertLogs("app.services.frontend_implementation_design", level="WARNING") as logs:
            pending = await self._pending()
        self.assertEqual(len(logs.output), 2)
        self.assertTrue(any(f"path={entry} original_action=add file_exists=True corrected_action=modify" in line
                            for line in logs.output))
        self.assertTrue(any(f"path={columns} original_action=modify file_exists=False corrected_action=add" in line
                            for line in logs.output))
        expected = {entry: "modify", columns: "add", types: "modify", SHARED: "add"}
        markdown = read_design(self.workspace, pending=True)
        self.assertEqual(pending["frontend_design_binding"]["digest"], design_digest(markdown))
        self.assertEqual({path: action for fields in parse_design(markdown).values()
                          for path, action, _ in table_rows(fields["Files"], 3)}, expected)
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "completed", result.get("clarification"))
        for plan in (pending, result["build_task_plan"]):
            files = {file["path"]: file["operation"] for task in plan["task_registry"].values()
                     for file in task.get("frontend_design", {}).get("files", [])}
            self.assertEqual(files, expected)
        self.assertEqual(read_design(self.workspace), markdown)
        self.assertEqual(len(self.model.calls), 1)

    async def test_file_state_drift_does_not_rewrite_bound_candidate(self):
        """候选绑定后文件状态变化仍会阻止确认，草稿原文保持可追溯。"""
        from tests.test_frontend_design_execution import _write

        pending = await self._pending()
        markdown = read_design(self.workspace, pending=True)
        _write(self.workspace, SHARED, "export const ORDER_STATUS = 'ready';")
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["clarification"], {})
        self.assertIn("设计操作与真实文件状态不符", result["error"])
        self.assertEqual(read_design(self.workspace, pending=True), markdown)
        self.assertIsNone(read_design(self.workspace))
        self.assertEqual(len(self.model.calls), 1)

    async def test_regenerate_consumes_old_candidate(self):
        """显式重生成重新判定设计，旧草稿身份不能继续确认。"""
        pending = await self._pending()
        regenerate = self._action(pending, "regenerate")
        regenerate["active_run_id"] = "replace-workflow"
        await self.adapter(regenerate)
        replacement = load_pending_build_task_plan(self.state)
        self.assertNotEqual(pending["draft_identity"], replacement["draft_identity"])
        self.assertEqual(len(self.model.calls), 2)
        stale = await self.adapter(self._action(pending, "confirm"))
        self.assertNotEqual(stale["status"], "completed")

    async def test_second_page_reuses_completed_module(self):
        """跨页规划复用完成证据及真实导出，复用模块不再进入候选池。"""
        from app.workspace.json_documents import write_json_atomic
        from app.workspace.task_documents import build_task_plan_json_path
        from tests.test_frontend_design_execution import _write

        first = await self._pending()
        confirmed = (await self.adapter(self._action(first, "confirm")))["build_task_plan"]
        confirmed["task_registry"][MODULE_TASK]["status"] = "completed"
        confirmed["task_registry"]["page:orders::page"]["status"] = "completed"
        write_json_atomic(build_task_plan_json_path(self.state), confirmed)
        _write(self.workspace, SHARED, "export const ORDER_STATUS = 'ready';")
        original = self.model.custom

        def reuse(sections, data):
            """第二页面只声明依赖，公共模块改用平台核验证据。"""
            original(sections, data)
            sections.pop(("Shared Module", "order-status"))

        self.model.custom = reuse
        self.state = {**self._state(execution_scope(name="customers")), "active_run_id": "second-page"}
        second = await self._pending()
        registry = second["task_registry"]
        self.assertEqual(registry[MODULE_TASK]["status"], "completed")
        self.assertEqual(registry[MODULE_TASK]["frontend_design"]["slice_digest"],
                         confirmed["task_registry"][MODULE_TASK]["frontend_design"]["slice_digest"])
        self.assertNotIn(MODULE_TASK, second["planning_provenance"]["new_task_ids"])
        self.assertIn(MODULE_TASK, registry["page:customers::page"]["dependencies"])
        self.assertEqual(len(self.model.calls), 2)
        self.assertIn("## 页面：orders", read_design(self.workspace, pending=True))
        self.assertEqual(registry["page:orders::page"]["frontend_design"],
                         confirmed["task_registry"]["page:orders::page"]["frontend_design"])
        self.assertNotIn("page:orders::page", second["planning_provenance"]["new_task_ids"])

    async def test_existing_design_reuses_without_model(self):
        """有效设计在重新规划时按真实文件状态重算动作而不再次调用设计模型。"""
        from app.workspace.json_documents import write_json_atomic
        from app.workspace.task_documents import build_task_plan_json_path
        from tests.test_frontend_design_execution import _write

        first = await self._pending()
        confirmed = (await self.adapter(self._action(first, "confirm")))["build_task_plan"]
        confirmed["task_registry"][MODULE_TASK]["status"] = "completed"
        write_json_atomic(build_task_plan_json_path(self.state), confirmed)
        _write(self.workspace, SHARED, "export const ORDER_STATUS = 'ready';")
        self.state["active_run_id"] = "same-page-again"
        second = await self._pending()
        self.assertNotIn(MODULE_TASK, second["planning_provenance"]["new_task_ids"])
        self.assertEqual(len(self.model.calls), 1)

    async def test_abandon_cleans_matching_candidate(self):
        """放弃只清理绑定草稿，原确认动作不能再次提升。"""
        from app.services.build_task_plan_lifecycle import abandon_pending_build_task_plan

        pending = await self._pending()
        identity = pending["draft_identity"]
        abandon_pending_build_task_plan(self.state, planning_run_id=identity["planning_run_id"],
                                        draft_digest=identity["draft_digest"])
        self.assertIsNone(read_design(self.workspace, pending=True))
        self.assertIsNone(load_pending_build_task_plan(self.state))
        from app.domain.execution_recovery import RecoveryExecutionError

        with self.assertRaises(RecoveryExecutionError):
            await self.adapter(self._action(pending, "confirm"))

    async def test_design_model_leaf_and_build_share_project_jsonl(self):
        """走统一 Sink 和真实模型回调，设计叶子只计入一次且 Build 沿确认关联。"""
        from langchain_core.messages import AIMessage
        from langsmith import tracing_context

        from app.observability import build_instrumentation, telemetry
        from app.observability.telemetry_pipeline import TelemetryPipeline
        from app.observability.telemetry_sinks import LocalSink
        from tests.test_dag_planning_observability import _model

        model = self.model

        class ObservedModel:
            """用实际 LangChain 回调转发模拟设计响应。"""

            async def ainvoke(self, messages, config=None):
                """保留模拟响应的真实 Token 数及规划父子关联。"""
                response = await model.ainvoke(messages)
                fake = _model(AIMessage(content=response.content,
                                        usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}))
                return await fake.ainvoke(messages, config=config)

        @build_instrumentation.observe_task
        def dispatch(state, task):
            """模拟受控 Build 尝试，复用实际模型和任务观测。"""
            fake = _model(AIMessage(content="result", usage_metadata={
                "input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
            }))
            fake.invoke("mock shared implementation")
            return [{"task_id": task["id"], "status": "completed"}], None

        @build_instrumentation.observe_build
        def build(state):
            """让模拟 Build 根据正式确认计划记录真实规划身份。"""
            build_instrumentation.bind_build_run({
                "build_run_id": "build-design-fixture", "build_run_plan_sha256": "a" * 64,
            }, state["build_task_plan"])
            dispatch(state, state["build_task_plan"]["task_registry"][MODULE_TASK])
            return {"build_summary": {"status": "completed"}}

        with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT": "design-tests"}):
            pipeline = TelemetryPipeline(LocalSink())
        with tracing_context(enabled=False), patch.object(telemetry, "_pipeline", pipeline), patch.dict("os.environ", {
            "DEVAGENTSTUDIO_OBSERVABILITY_MODE": "local", "DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT": "design-tests",
        }), patch("app.services.user_context.current_user", return_value=("test", "")), patch(
            "app.services.frontend_implementation_design.create_chat_model", return_value=ObservedModel(),
        ):
            try:
                pending = await self._pending()
                confirmed = await self.adapter(self._action(pending, "confirm"))
                build({**self.state, **confirmed})
            finally:
                pipeline.close(3)
        self.assertEqual(pipeline.diagnostics()["validation_failed"], 0)
        directory = self.workspace / ".devagentstudio/observability/design-tests"
        rows = [json.loads(line) for path in directory.glob("events-*.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines()]
        designer, = [row for row in rows if row["data"]["run_name"] == "frontend_implementation_design"]
        by_id = {row["data"]["span_id"]: row for row in rows}
        parent = by_id[designer["data"]["parent_span_id"]]
        self.assertEqual(parent["data"]["run_name"], "prepare_build_tasks")
        self.assertEqual(designer["context"]["extra"]["frontend_design_action"], "generate")
        models = [row for row in rows if row["data"]["span_kind"] == "model"]
        self.assertEqual(len(models), 2)
        design_model, = [row for row in models if row["data"]["parent_span_id"] == designer["data"]["span_id"]]
        self.assertEqual(design_model["data"]["model"]["total_tokens"], 10)
        shared_span, = [row for row in rows if row["data"]["run_name"] == "task_attempt"]
        self.assertEqual(shared_span["context"]["extra"]["task_kind"], "frontend.shared_module")
        self.assertEqual(shared_span["context"]["extra"]["planning_run_id"], pending["draft_identity"]["planning_run_id"])

    async def test_hook_depends_on_exact_business_api_before_page(self):
        """当前 API 的确定性边指向公共 Hook，页面等待 Hook 且不写共享文件。"""
        from app.agents.frontend.task_packet import frontend_task_packet
        from app.graph.nodes.task_planning_adapter import _assemble_planning_context
        from app.services.business_acceptance import canonical_frontend_api_module_path
        from tests.test_frontend_design_execution import _write

        def hook(sections, data):
            """返回有明确 API 前置依赖的公共 Hook。"""
            key, page = next(iter(data["pages"].items()))
            api = data["apiContracts"][0]
            contract = api["apiContractId"]
            endpoint = api["endpoint"]["id"]
            path = "frontend/src/hooks/useScopedOrders.ts"
            api_path = canonical_frontend_api_module_path(contract)
            sections[("Page", key)] = page_design_fields(page["entry"], dependency="scoped-orders", dependency_path=path)
            sections[("Shared Module", "scoped-orders")] = {
                "Files": f"| {path} | add | 查询状态 |",
                "Dependencies": f"| api:{contract}:{endpoint} |",
                "Imports": f"| {path} | {api_path} |",
                "Exports": f"| {path} | useScopedOrders |",
                "Contract": "使用业务 API，管理本轮列表查询状态。",
            }

        self.model.custom = hook
        pending = await self._pending()
        registry = pending["task_registry"]
        shared = registry["frontend:shared:scoped-orders::implementation"]
        api, = shared["dependencies"]
        self.assertTrue(api.startswith("frontend:api-client::"))
        page_id = pending["build_execution_scope"]["targetId"]
        page = registry[f"page:{page_id}::page"]
        self.assertIn(shared["id"], page["dependencies"])
        self.assertEqual(page["frontend_design"]["api_dependencies"], [])
        topology = pending["task_graph"]["topological_order"]
        self.assertLess(topology.index(api), topology.index(shared["id"]))
        self.assertLess(topology.index(shared["id"]), topology.index(page["id"]))
        shared["status"] = registry[api]["status"] = "completed"
        _write(self.workspace, "frontend/src/hooks/useScopedOrders.ts", "export function useScopedOrders() {}")
        context = _assemble_planning_context(self.state)
        packet = frontend_task_packet(context.project_plan, pending, page, workspace=str(self.workspace))
        self.assertEqual(packet["implementation_contract"]["api_dependencies"], [])
        self.assertIn("/frontend/src/hooks/useScopedOrders.ts", packet["implementation_contract"]["design_read_paths"])

    async def test_missing_design_files_are_local_candidate_failures(self):
        """四套文件范围同时漏报设计文件也不能通过候选门禁。"""
        from app.services.dag_planning_orchestrator import DagPlanningError

        async def incomplete(job, **kwargs):
            """模拟形式合法但遗漏列配置的单文件页面候选。"""
            candidate = await self._generate(job, **kwargs)
            tasks = candidate.model_dump(mode="json")["tasks"]
            if job.context.frontend_design:
                for task in tasks:
                    for field in ("target_files", "allowed_paths", "change_scope"):
                        task[field] = task[field][:1]
                    task["deliverables"][0]["paths"] = task["deliverables"][0]["paths"][:1]
            return UnitGenerationAttemptResult(identity=job.identity, input_fingerprint=job.context.input_fingerprint,
                                               raw_response=json.dumps({"tasks": tasks}), tasks=tasks)

        adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=incomplete)
        with self.assertRaises(DagPlanningError):
            await adapter(self.state)
        self.assertIsNone(load_pending_build_task_plan(self.state))
        self.assertIsNone(read_design(self.workspace, pending=True))

    async def test_revise_rejects_structural_changes_without_replacing_pending(self):
        """结构性修改进入设计校验，越出范围时保留原稿。"""
        pending = await self._pending()
        state = self._action(pending, "revise")
        state["build_task_plan_confirmation"]["instruction"] = "修改前端详细设计，把列配置移到另一页面。"
        classified = SimpleNamespace(content=json.dumps({"revision_type": "frontend_design_edit",
            "summary": "移到其他页面", "design_instruction": "将列配置移到另一页面"}))
        classifier = SimpleNamespace(ainvoke=AsyncMock(return_value=classified))
        other = "frontend/src/pages/Elsewhere/index.tsx"
        self.model.custom = lambda sections, data: sections.update({("Page", "elsewhere"): page_design_fields(other)})
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=classifier):
            with self.assertRaisesRegex(ValueError, "范围之外"):
                await self.adapter(state)
        classifier.ainvoke.assert_awaited_once()
        self.assertEqual(load_pending_build_task_plan(self.state), pending)
        self.assertEqual(len(self.model.calls), 5)

    async def _revise(self, pending, instruction, *, edits=(), responses=()):
        """经生产 Adapter 执行一次结构性修订，记录分类与兼容性模型调用。"""
        state = self._action(pending, "revise")
        state["build_task_plan_confirmation"]["instruction"] = instruction
        classified = {"revision_type": "frontend_design_edit", "summary": "修订实施设计",
                      "design_instruction": instruction, "edits": list(edits)}
        model = SimpleNamespace(ainvoke=AsyncMock(side_effect=[
            SimpleNamespace(content=json.dumps(payload)) for payload in (classified, *responses)
        ]))
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=model):
            result = await self.adapter(state)
        return result, load_pending_build_task_plan(state), model.ainvoke.await_count

    async def test_revise_private_component_and_remove_unused_shared_task(self):
        """连续合并和拆分只改页面授权，非影响 Unit 无需再次调用模型。"""
        original = await self._pending()
        page_id = "page:orders::page"
        self.generated_jobs.clear()

        def card(sections, data):
            """用页面私有组件替代列配置，并取消尚未实现的公共模块。"""
            key, page = next(iter(data["pages"].items()))
            path = page["entry"].replace("index.tsx", "components/SummaryCard.tsx")
            sections[("Page", key)] = page_design_fields(page["entry"], private=path)

        self.model.custom = card
        result, first, classify_calls = await self._revise(original, "提取本页汇总卡片，合并列配置")
        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(classify_calls, 1)
        self.assertEqual(len(self.model.calls), 2)
        self.assertEqual([job.context.unit_id for job in self.generated_jobs], ["page:orders"])
        task = first["task_registry"][page_id]
        files = task["allowed_paths"]
        self.assertTrue(any(path.endswith("/components/SummaryCard.tsx") for path in files))
        self.assertFalse(any(path.endswith("/columns.ts") for path in files))
        self.assertNotIn(MODULE_TASK, first["task_registry"])
        self.assertNotIn("order-status", read_design(self.workspace, pending=True))
        self.assertNotEqual(first["frontend_design_binding"], original["frontend_design_binding"])
        self.assertEqual(result["build_context"]["frontend_design_binding"], first["frontend_design_binding"])
        self.assertNotEqual((await self.adapter(self._action(original, "confirm")))["status"], "completed")

        self.generated_jobs.clear()

        def hook(sections, data):
            """从上一版草稿保留卡片，再增加本页查询 Hook。"""
            self.assertIn("SummaryCard", data["pendingDesign"])
            card(sections, data)
            key, page = next(iter(data["pages"].items()))
            path = page["entry"].replace("index.tsx", "hooks/useSummary.ts")
            sections[("Page", key)]["Files"] += f"\n| {path} | add | 汇总查询状态 |"

        self.model.custom = hook
        _, second, _ = await self._revise(first, "增加汇总查询 Hook")
        self.assertEqual([job.context.unit_id for job in self.generated_jobs], ["page:orders"])
        self.assertTrue(set(files) < set(second["task_registry"][page_id]["allowed_paths"]))
        confirmed = await self.adapter(self._action(second, "confirm"))
        self.assertEqual(confirmed["status"], "completed")
        self.assertIn("hooks/useSummary.ts", read_design(self.workspace))
        self.assertNotIn("storage", confirmed["build_task_plan"]["frontend_design_binding"])
        self._exercise_revised_build_contract(confirmed["build_task_plan"], page_id)

    def _exercise_revised_build_contract(self, plan, page_id):
        """用正式任务的 Build 文件授权真实创建文件并核对设计验收。"""
        from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
        from app.agents.frontend.file_backend import FILE_ACCESS, FrontendScopedFilesystemBackend
        from app.agents.frontend.task_packet import frontend_task_packet
        from app.services.frontend_design_verification import read_design_source, verify_frontend_design
        from tests.test_frontend_design_execution import _write

        task = plan["task_registry"][page_id]
        design = task["frontend_design"]
        references = []
        for api in design["api_dependencies"]:
            _write(self.workspace, api["path"], "export const loadOrders = () => [];")
            references.append("import { loadOrders } from '@/" +
                              api["path"].removeprefix("frontend/src/").removesuffix(".ts") + "';")
        for dependency in task["dependencies"]:
            plan["task_registry"][dependency]["status"] = "completed"
        packet = frontend_task_packet(self.plan, plan, task, workspace=str(self.workspace))
        scope = FrontendTaskExecutionScope(str(self.workspace), [packet])
        scope.step = 2
        filesystem = FrontendScopedFilesystemBackend(scope)
        component = next(path for path in task["allowed_paths"] if path.endswith("SummaryCard.tsx"))
        hook = next(path for path in task["allowed_paths"] if path.endswith("useSummary.ts"))
        sources = {component: "export default function SummaryCard() { return null; }",
                   hook: "export const useSummary = () => 0;",
                   design["entry"]: "\n".join([*references, "import Card from './components/SummaryCard';",
                                                "import { useSummary } from './hooks/useSummary';",
                                                "export default function Orders() { useSummary(); loadOrders(); return <Card />; }"])}
        for path, source in sources.items():
            virtual = "/" + path
            scope.authorize("write_file", virtual)
            token = FILE_ACCESS.set((scope, virtual))
            try:
                self.assertIsNone(filesystem.write(virtual, source).error)
            finally:
                FILE_ACCESS.reset(token)
        self.assertEqual(verify_frontend_design(design, lambda path: read_design_source(self.workspace.resolve(), path)), [])

    async def test_revise_cancel_and_concurrent_newer_draft(self):
        """取消或并发替换发生在模型完成之后时，旧执行不能发布过期结果。"""
        import asyncio
        from app.services.run_workers import RunCancelledError

        original = await self._pending()
        self.model.custom = None
        with patch("app.services.dag_planning_revision.workspace_process_registry.is_run_cancelled", return_value=True):
            with self.assertRaises(RunCancelledError):
                await self._revise(original, "合并组件后取消")
        self.assertEqual(load_pending_build_task_plan(self.state), original)

        ready, continue_old = asyncio.Event(), asyncio.Event()
        generate = self._generate

        async def blocked_generation(job, **kwargs):
            """在旧执行编译候选时让另一执行发布更新的文字稿。"""
            if job.context.unit_id == "page:orders":
                ready.set()
                await continue_old.wait()
            return await generate(job, **kwargs)

        self.adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=blocked_generation)
        task = asyncio.create_task(self._revise(original, "合并组件但有并发修改"))
        try:
            await asyncio.wait_for(ready.wait(), timeout=10)
            page_id = "page:orders::page"
            state = self._action(original, "revise")
            state["build_task_plan_confirmation"]["instruction"] = "补充核对订单数量"
            response = {"revision_type": "task_edit", "summary": "补充核对数量",
                        "edits": [{"id": page_id, "steps": ["核对订单数量"]}]}
            classifier = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(response))))
            with patch("app.services.dag_planning_revision.create_chat_model", return_value=classifier):
                await self.adapter(state)
            newer = load_pending_build_task_plan(state)
        finally:
            continue_old.set()
        with self.assertRaisesRegex(ValueError, "已变化"):
            await task
        self.assertEqual(load_pending_build_task_plan(self.state), newer)
        self.assertEqual(newer["frontend_design_binding"], original["frontend_design_binding"])

    async def test_revise_mixed_edits_generate_shared_and_preserve_approved_steps(self):
        """先改步骤，再修订共享设计和补充验收，保留两个版本的用户调整。"""
        self.model.custom = None
        original = await self._pending()
        page_id = "page:orders::page"
        state = self._action(original, "revise")
        state["build_task_plan_confirmation"]["instruction"] = "增加空列表验证步骤"
        text = {"revision_type": "task_edit", "summary": "增加步骤", "edits": [{"id": page_id, "steps": ["验证空列表"]}]}
        classifier = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(text))))
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=classifier):
            await self.adapter(state)
        intermediate = load_pending_build_task_plan(state)
        self.assertEqual(len(self.model.calls), 1)

        self.model.custom = self._custom
        self.generated_jobs.clear()
        resolved = {**text, "edits": [{"id": page_id, "steps": ["验证空列表"], "additional_dependencies": []}]}
        _, updated, count = await self._revise(intermediate, "新增订单状态公共模块并补充验收",
            edits=[{"id": page_id, "acceptance": ["核对列表可达"]}], responses=[resolved])
        task = updated["task_registry"][page_id]
        self.assertEqual(count, 2)
        self.assertEqual([job.context.unit_id for job in self.generated_jobs], ["page:orders"])
        self.assertEqual(task["approved_revision"]["steps"], ["验证空列表"])
        self.assertEqual(task["approved_revision"]["acceptance"], ["核对列表可达"])
        self.assertIn(MODULE_TASK, task["dependencies"])
        self.assertIn(MODULE_TASK, updated["planning_provenance"]["new_task_ids"])

    async def test_revise_keeps_legacy_fixed_path_candidate_readable(self):
        """已发布的固定路径设计沿原确认门提升，随后按其绑定清理。"""
        from app.graph.nodes.task_planning_adapter import _assemble_planning_context
        from app.workspace.task_documents import (
            build_task_plan_draft_sha256, build_task_plan_pending_json_path, write_json_atomic,
        )

        pending = await self._pending()
        markdown = read_design(self.workspace, pending=True)
        pending["frontend_design_binding"].pop("storage")
        legacy = self.workspace / ".devagentstudio/drafts/plans/frontend-design.pending.md"
        legacy.write_bytes(markdown.encode("utf-8"))
        path = build_task_plan_pending_json_path(self.state)
        write_json_atomic(path, pending)
        context = _assemble_planning_context(self.state, use_pending_design=True)
        pending["draft_identity"]["input_fingerprint"] = context.inputs.sequential_inputs().input_fingerprint()
        pending["draft_identity"]["draft_digest"] = build_task_plan_draft_sha256(pending)
        write_json_atomic(path, pending)
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "completed")
        self.assertFalse(legacy.exists())
        self.assertEqual(read_design(self.workspace), markdown)

    async def test_revise_rejects_removing_existing_file_and_unbound_api_changes(self):
        """真实源码及正式 API 保持受原门禁保护。"""
        from tests.test_frontend_design_execution import _write

        _write(self.workspace, "frontend/src/pages/Orders/columns.ts", "export const columns = [];")
        original = await self._pending()
        model_calls = len(self.model.calls)
        state = self._action(original, "revise")
        state["build_task_plan_confirmation"]["instruction"] = "修改正式 API 的返回字段"
        response = {"revision_type": "upstream_change", "summary": "请先修订正式 API 契约。"}
        classifier = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=json.dumps(response))))
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=classifier):
            with self.assertRaisesRegex(ValueError, "正式 API"):
                await self.adapter(state)
        self.assertEqual(len(self.model.calls), model_calls)
        self.model.custom = None
        with self.assertRaisesRegex(ValueError, "不支持删除已有源码"):
            await self._revise(original, "删除已有的列配置文件")
        self.assertEqual(load_pending_build_task_plan(self.state), original)

    async def test_revise_pending_json_failure_preserves_binding_and_run(self):
        """内容候选落盘后注入 JSON 写入失败，旧草稿仍能读取和确认。"""
        from app.workspace.planning_run_documents import load_planning_run

        original = await self._pending()
        markdown = read_design(self.workspace, pending=True)
        run = load_planning_run(self.state)
        self.model.custom = None
        with patch("app.workspace.task_documents.write_json_atomic", side_effect=OSError("test failed Pending JSON")):
            with self.assertRaisesRegex(OSError, "failed Pending JSON"):
                await self._revise(original, "合并页面私有模块")
        self.assertEqual(load_pending_build_task_plan(self.state), original)
        self.assertEqual(read_design(self.workspace, pending=True), markdown)
        self.assertEqual(load_planning_run(self.state), run)
        candidates = self.workspace / ".devagentstudio/drafts/plans/frontend-design"
        self.assertEqual(len(list(candidates.glob("*.md"))), 2)
        self.assertEqual((await self.adapter(self._action(original, "confirm")))["status"], "completed")

    async def test_confirm_publication_failure_preserves_pending_for_retry(self):
        """正式计划写入异常回滚 Markdown，原确认请求可以安全重试。"""
        pending = await self._pending()
        with patch("app.workspace.json_documents.write_json_atomic", side_effect=OSError("test failed promotion")):
            with self.assertRaisesRegex(OSError, "test failed promotion"):
                await self.adapter(self._action(pending, "confirm"))
        self.assertIsNone(read_design(self.workspace))
        self.assertIsNotNone(read_design(self.workspace, pending=True))
        self.assertEqual(load_pending_build_task_plan(self.state), pending)
        result = await self.adapter(self._action(pending, "confirm"))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.model.calls), 1)

    async def test_interrupted_candidate_reuses_matching_recovery_fingerprint(self):
        """恢复入口只在已有真实来源的冻结指纹精确匹配时复用候选。"""
        from types import SimpleNamespace
        from app.graph.nodes.task_planning_adapter import _prepare_planning_context

        prepared = await _prepare_planning_context(self.state, None, self.policy)
        source = prepared.inputs.workflow_run_id
        current = {**self.state, "active_run_id": "continued-frontend-design"}
        fingerprint = prepared.inputs.sequential_inputs().input_fingerprint()
        with patch("app.services.build_task_planning_service._load_recovery_for_retry",
                   return_value=SimpleNamespace(input_fingerprint=fingerprint)):
            resumed = await _prepare_planning_context(
                current, None, self.policy, recovery_source_workflow_run_id=source, recovery_interrupted=True,
            )
        self.assertEqual(resumed.inputs.sequential_inputs().input_fingerprint(), fingerprint)
        self.assertEqual(len(self.model.calls), 1)

    async def test_parallel_page_units_consume_one_joint_shared_design(self):
        """两个页面共享一次联合设计和一个确定性模块候选，页面模型仍并发。"""
        import asyncio

        from app.graph.nodes.task_planning_adapter import _freeze_planning_context
        from app.services.build_unit_skeleton import ensure_build_unit_skeleton
        from app.services.dag_planning_orchestrator import plan_dag_sequential
        from app.services.frontend_implementation_design import prepare_frontend_design
        from app.services.page_task_freshness import without_ui_references
        from app.services.planning_frozen import plain_json
        from tests.dag_planning_orchestrator_fixtures import planning_inputs

        # 应用级多页由 DAG 服务的范围夹具直接演练，既有外部开发入口仍选择具体页面。
        base = planning_inputs(required=["page:a", "page:b"])
        plan = without_ui_references(plain_json(base.project_plan))
        context = self._synthetic_joint_context(plan, base, ensure_build_unit_skeleton)
        module = "frontend/src/constants/jointDictionary.ts"

        def joint(sections, data):
            """在一次模型响应中输出两页和一个共同依赖。"""
            for key, page in data["pages"].items():
                sections[("Page", key)] = page_design_fields(
                    page["entry"], dependency="joint-dictionary", dependency_path=module,
                )
            sections[("Shared Module", "joint-dictionary")] = {
                "Files": f"| {module} | add | 条目状态 |", "Dependencies": "none", "Imports": "none",
                "Exports": f"| {module} | STATES |", "Contract": "共用状态映射。",
            }

        model = SimpleFrontendDesignModel(self.workspace, joint)
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            design = await prepare_frontend_design(context, None, self.policy)
        scope = {"type": "application", "targetId": "application"}
        state = {**self.state, "build_execution_scope": scope}
        frozen = _freeze_planning_context(state, context, design)
        running = set()
        both_arrived = asyncio.Event()

        async def concurrent(job, **kwargs):
            """只在两个页面模型实际并发进入时允许它们完成。"""
            running.add(job.context.unit_id)
            if len(running) == 2:
                both_arrived.set()
            await asyncio.wait_for(both_arrived.wait(), timeout=5)
            return await self._generate(job, **kwargs)

        result = await plan_dag_sequential(
            frozen.inputs.sequential_inputs(), workspace_state=state, planning_run_id="planning-joint-pages",
            workflow_run_id=state["active_run_id"], thread_id=state["active_thread_id"],
            policy=self.policy, generate_once=concurrent,
        )
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(running, {"page:a", "page:b"})
        registry = result.assembly.assembled_plan["task_registry"]
        for key in ("page:a::page", "page:b::page"):
            self.assertIn("frontend:shared:joint-dictionary::implementation", registry[key]["dependencies"])

    def _synthetic_joint_context(self, plan, base, build_skeleton):
        """读取实际模板后组装仅供 DAG 多页能力验证的正式输入快照。"""
        from dataclasses import replace
        from app.graph.nodes.task_planning_adapter import _collect_planning_context
        from app.services.planning_frozen import plain_json

        context = _collect_planning_context(self.state)
        scope = {"type": "application", "targetId": "application"}
        build_context = {**plain_json(base.build_context),
                         "template_context": context.build_context["template_context"], "scope": scope}
        return replace(context, project_plan=plan, scope=scope, build_context=build_context,
                       skeleton=build_skeleton(plan, context.workspace_snapshot))

    async def test_custom_progress_arrives_before_model_return_and_switches_to_dag(self):
        """真实 Graph custom stream 在首字前更新，格式重试和草稿保存后切到原 DAG。"""
        import asyncio
        from types import SimpleNamespace
        from langgraph.graph import StateGraph, START, END

        model = self.model
        returned = False
        attempts = 0

        class StreamingModel:
            """保留原模拟设计内容，仅模拟真实异步正文回调与一次格式失败。"""

            async def ainvoke(self, messages, config=None):
                """等待期间允许 Graph 消费进度，正文按同一响应分片发送。"""
                nonlocal returned, attempts
                attempts += 1
                await asyncio.sleep(0.02)
                response = await model.ainvoke(messages)
                text = response.content if attempts > 1 else "invalid design"
                for callback in config["callbacks"]:
                    for offset in range(0, len(text), 80):
                        callback.on_llm_new_token(text[offset:offset + 80])
                returned = True
                return SimpleNamespace(content=text)

        from app.graph.state import ProjectState

        graph = StateGraph(ProjectState)
        graph.add_node("prepare_build_tasks", self.adapter)
        graph.add_edge(START, "prepare_build_tasks")
        graph.add_edge("prepare_build_tasks", END)
        events = []
        before_return = False
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=StreamingModel()):
            async for event in graph.compile().astream(self.state, stream_mode="custom"):
                events.append(event)
                if event.get("type") == "frontend_implementation_design.progress" and not returned:
                    before_return = True
        self.assertTrue(before_return)
        design = [event for event in events if event.get("type") == "frontend_implementation_design.progress"]
        self.assertTrue(any("自动修复" in event["message"] for event in design))
        self.assertFalse(any(row["status"] == "failed" for event in design for row in event["rows"]))
        self.assertEqual(design[-1]["retryCount"], 1)
        self.assertTrue(all(row["status"] == "completed" for row in design[-1]["rows"]))
        self.assertGreater(design[-1]["bodyChars"], 0)
        self.assertTrue(design[-1]["sections"])
        first_dag = next(index for index, event in enumerate(events) if event.get("type") == "prepare_build_tasks.progress")
        self.assertTrue(all(event.get("type") != "frontend_implementation_design.progress" for event in events[first_dag:]))

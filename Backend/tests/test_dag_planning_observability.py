"""离线验证 DAG 真实入口、并发 Worker、合同工具和统一输出。"""

import asyncio
import json
from unittest.mock import patch
from uuid import uuid4

import httpx
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langsmith import tracing_context

from app.graph.nodes.task_planning_adapter import create_async_workflow_planning_adapter
from app.observability import build_instrumentation as build, dag_instrumentation as dag, telemetry
from app.observability.build_baseline_report import _read_input
from app.observability.model_usage_callback import BuildModelUsageCallback
from app.observability.telemetry import publish as _publish
from app.observability.telemetry_models import ExecutionTraceRecord
from app.observability.telemetry_pipeline import TelemetryPipeline
from app.observability.telemetry_sinks import HttpSink, LocalSink
from app.services.unit_generation import generate_unit_candidate_once
from app.services.unit_generation_contracts import AttemptIdentity, UnitAttemptJob, UnitGenerationAttemptResult
from tests.dag_planning_baseline_fixtures import execution_scope, workspace_snapshot
from tests.dag_planning_orchestrator_fixtures import model_tasks
from tests.test_async_workflow_planning_adapter import PlanningAdapterFixture
from tests.test_backend_module_feedback import context_payload, draft
from tests.test_build_observability import ToolCapableTestModel
from tests.test_build_task_reuse_workspace import _ready_template
from tests.test_unit_generation import _settings
from tests.test_unit_generation_tool_session import _final, _store_and_job, _tool_call


def _model(*responses):
    """通过 LangChain 的真实异步回调传递模拟供应商数据。"""
    return ToolCapableTestModel(callbacks=[BuildModelUsageCallback("fake", "offline")],
                                responses=list(responses))


class DagPlanningObservationTests(PlanningAdapterFixture):
    """在隔离工作区使用正式规划、编排和待确认写入逻辑。"""

    def setUp(self):
        """隔离进程级队列和模型配置，避免触碰真实日志及模型。"""
        super().setUp()
        self.enterContext(patch("app.graph.nodes.task_planning_adapter.prepare_frontend_design", return_value=None))
        self.enterContext(tracing_context(enabled=False))
        self.enterContext(patch.dict("os.environ", {
            "DEVAGENTSTUDIO_OBSERVABILITY_MODE": "local",
            "DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT": "baseline",
            "DEVAGENTSTUDIO_OBSERVABILITY_SCENARIO": "fixture",
        }))
        self.enterContext(patch("app.graph.nodes.task_planning_adapter.load_template_state",
                                return_value=_ready_template(self.workspace)))
        self.state = {**self._state(execution_scope()), "project_id": "project", "operation_id": "op"}
        self.adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=self._generate)
        self.rows = []
        self.publish = self.enterContext(patch.object(telemetry, "publish", side_effect=self._capture))

    async def _generate(self, job, **kwargs):
        """并发调用离线模型，向平台提交符合本轮职责的候选。"""
        self.generated_jobs.append(job)
        tasks = model_tasks(job)
        response = await _model(AIMessage(content=json.dumps({"tasks": tasks}),
            usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7})).ainvoke("private")
        return UnitGenerationAttemptResult(identity=job.identity, input_fingerprint=job.context.input_fingerprint,
                                           raw_response=response.content, tasks=tasks)

    def _capture(self, row, **route):
        """收集测试记录，真实路由单独由本地 Sink 用例验证。"""
        self.rows.append(row)

    def _named(self, name):
        """按片段名选择本轮实际记录。"""
        return [r for r in self.rows if r["data"]["run_name"] == name]

    async def test_local_adapter_and_parent_chain(self):
        """从普通入口到实际 JSONL，核对每个并发调用的归属和总量。"""
        with patch(
            "app.services.user_context.current_user", return_value=("fixture", ""),
        ):
            pipeline = TelemetryPipeline(LocalSink())
            # 取消模拟提交，走原生产 publish 和异步校验链。
            with patch.object(telemetry, "_pipeline", pipeline), patch.object(telemetry, "publish", _publish):
                try:
                    result = await self.adapter(self.state)
                finally:
                    pipeline.close(3)
        self.assertEqual(pipeline.diagnostics()["validation_failed"], 0)
        directory = self.workspace / ".devagentstudio" / "observability" / "baseline"
        raw = next(directory.glob("events-*.jsonl")).read_text(encoding="utf-8")
        self.assertNotIn("private", raw)
        self.assertEqual(_read_input(directory), ({}, []))
        self.rows = [json.loads(line) for line in raw.splitlines()]
        root, = self._named("prepare_build_tasks")
        orchestration, = self._named("plan_dag_sequential")
        models = self._named("model_inference")
        self.assertGreater(len(models), 1)
        self.assertEqual(len(models), len(self.generated_jobs))
        self.assertEqual(root["data"]["metrics"]["model_spans"], len(models))
        self.assertEqual(root["data"]["status"], "awaiting_user")
        self.assertEqual(root["data"]["metrics"]["node_spans"], len(models) + 1)
        self.assertEqual(orchestration["data"]["parent_span_id"], root["data"]["span_id"])
        self.assertGreaterEqual(root["data"]["duration_ms"], orchestration["data"]["duration_ms"])
        by_id = {r["data"]["span_id"]: r for r in self.rows}
        self.assertEqual(len(by_id), len(self.rows))
        for row in self.rows:
            ExecutionTraceRecord.model_validate(row)
            self.assertEqual(row["identity"]["thread_id"], self.state["active_thread_id"])
            self.assertEqual(row["identity"]["run_id"], self.state["active_run_id"])
            self.assertEqual(row["context"]["business_stage"], "planning")
            self.assertEqual(row["context"]["extra"]["planning_run_id"], result["planning_run_id"])
            self.assertNotIn("build_run_id", row["context"]["extra"])
            self.assertEqual(row["data"]["trace_id"], root["data"]["trace_id"])
        for model in models:
            parent = by_id[model["data"]["parent_span_id"]]
            self.assertEqual(parent["data"]["parent_span_id"], orchestration["data"]["span_id"])
            self.assertEqual(parent["data"]["status"], "completed")
            model_extra = dict(model["context"]["extra"])
            self.assertTrue(model_extra.pop("callback_run_id"))
            self.assertEqual(model_extra, {**parent["context"]["extra"], "model_round": 1})
            self.assertEqual(model["data"]["model"]["total_tokens"], 7)
            self.assertIsNone(model["data"]["model"]["ttft_ms"])
        self.assertEqual({m["context"]["extra"]["attempt_id"] for m in models},
                         {j.identity.attempt_id for j in self.generated_jobs})

    async def test_regenerate_stale_confirm_and_build(self):
        """普通确认不产生模型，过期确认及手动重生成绑定各自的新身份。"""
        result = await self.adapter(self.state)
        ids = [result["planning_run_id"]]
        for action in ("regenerate", "confirm", "confirm"):
            if action == "confirm" and len(ids) == 2:
                self.snapshot_path.write_text(json.dumps({**workspace_snapshot(), "workspace_revision": "changed"}),
                                              encoding="utf-8")
            result = await self.adapter({**self.state, "build_task_plan_confirmation": {
                "action": action, "planning_run_id": result["planning_run_id"], "draft_digest": result["draft_digest"],
            }})
            if result["status"] == "requires_user_input":
                ids.append(result["planning_run_id"])
        roots = self._named("prepare_build_tasks")
        self.assertEqual([r["context"]["extra"]["planning_action"] for r in roots],
                         ["generate", "regenerate", "regenerate", "confirm"])
        self.assertEqual([r["context"]["extra"].get("planning_run_id") for r in roots], ids + [None])
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(roots[-1]["data"]["metrics"]["model_spans"], 0)

        @build.observe_build
        def run(state, plan):
            """只传入本次消费的正式计划，故意保留干扰状态。"""
            build.bind_build_run({"build_run_id": "build", "build_run_plan_sha256": "digest"}, plan)
            return {"status": "completed"}

        for plan, expected in ((result["build_task_plan"], ids[-1]), ({}, None)):
            before = json.dumps(plan)
            run({"planning_run_id": "untrusted"}, plan)
            self.assertEqual(json.dumps(plan), before)
            self.assertEqual(self.rows[-1]["context"]["extra"].get("planning_run_id"), expected)

    async def test_persistence_failure_and_cancellation(self):
        """已完成的编排不掩盖落盘失败，取消保持原异常并清空上下文。"""
        with patch("app.services.build_task_planning_service._persist_validated_pending_plan",
                   side_effect=OSError("private")), self.assertRaises(OSError):
            await self.adapter(self.state)
        self.assertEqual(self.rows[-1]["data"]["status"], "failed")
        self.assertEqual(self._named("plan_dag_sequential")[0]["data"]["status"], "completed")
        self.assertNotIn("private", json.dumps(self.rows))
        self.rows.clear()
        entered = asyncio.Event()

        async def wait(job, **kwargs):
            """等待外层取消实际运行中的 Worker。"""
            entered.set()
            await asyncio.Event().wait()

        adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=wait)
        task = asyncio.create_task(adapter(self.state))
        await asyncio.wait_for(entered.wait(), 4)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self._named("unit_attempt"))
        self.assertTrue(all(r["data"]["status"] == "cancelled" for r in self.rows))
        self.assertIsNone(build.start_model())

    async def test_prompt_reader_and_off_equivalence(self):
        """同一冻结输入在开关两侧返回相同结果，仅启用时统计首轮和读量。"""
        store, job, ref = _store_and_job()

        @dag.observe_dag_planning
        async def run(state):
            """用同一会话执行一次工具补读及第二次模型调用。"""
            dag.bind_planning_run(job.identity.planning_run_id)
            model = _model(_tool_call(ref, "/pageId", "read"), _final())
            with dag.observe_unit_attempt(job.identity) as attempt, patch(
                "app.services.unit_generation.create_chat_model", return_value=model,
            ):
                result = await generate_unit_candidate_once(job, settings=_settings(), frozen_contract_store=store)
                if attempt:
                    attempt.status = "completed"
                return {"status": "requires_user_input", "pending_build_task_plan_persisted": True,
                        "planning_run_id": result.identity.planning_run_id, "result": result}

        with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "off"}), patch.object(
            build, "utf8_size", side_effect=AssertionError,
        ) as size, patch.object(dag, "_root") as root:
            off = await run({})
            size.assert_not_called()
            root.assert_not_called()
            self.assertFalse(self.rows)
        with patch.object(dag, "record_prompt", wraps=dag.record_prompt) as prompt:
            on = await run({})
        self.assertEqual(on, off)
        self.assertEqual(on["result"].generation_metadata["model_turns"], 2)
        prompt.assert_called_once()
        text = prompt.call_args.args[0]
        self.assertIn("Platform-preloaded", text)
        self.assertEqual(self._named("initial_prompt")[0]["data"]["metrics"],
                         {"initial_prompt_chars": len(text), "initial_prompt_bytes": len(text.encode("utf-8"))})
        self.assertEqual([m["context"]["extra"]["model_round"] for m in self._named("model_inference")], [1, 2])
        tool, = [r for r in self.rows if r["data"]["span_kind"] == "tool"]
        prefetch, = self._named("contract_prefetch")
        self.assertEqual(prefetch["data"]["metrics"]["contract_reads"], 2)
        self.assertEqual(tool["data"]["metrics"]["contract_reads"], 1)
        self.assertEqual(sum(r["data"]["metrics"]["contract_bytes"] for r in (tool, prefetch)),
                         on["result"].generation_metadata["contract_bytes"])
        self.assertNotIn("Platform-preloaded", json.dumps(self.rows))
        self.publish.side_effect = RuntimeError("queue")
        self.assertEqual(await run({}), off)

    async def test_batch_retry_after_truncation(self):
        """首批成功、第二批截断，重试从第二批继续且与全局修复标记共存。"""
        context = context_payload()
        responses = [AIMessage(content=json.dumps({"tasks": [item]})) for item in draft()["tasks"]]
        responses.insert(1, AIMessage(content="", response_metadata={"finish_reason": "length"}))
        prefixes = {}

        @dag.observe_dag_planning
        async def run(state):
            """每个批次沿用生产 Session，跨尝试共享真实成功前缀。"""
            dag.bind_planning_run(context["planning_run_id"])
            for number in (1, 2):
                identity = AttemptIdentity.allocate(planning_run_id=context["planning_run_id"],
                    unit_id=context["unit_id"], generation_round=2, attempt_in_round=number)
                job = UnitAttemptJob(identity=identity, context=context, policy=self.policy)
                with dag.observe_unit_attempt(identity) as observation:
                    result = await generate_unit_candidate_once(job, settings=_settings(), batch_prefixes=prefixes)
                    if not result.validation_issues:
                        observation.status = "completed"
            return {"status": "requires_user_input", "pending_build_task_plan_persisted": True,
                        "planning_run_id": result.identity.planning_run_id, "result": result}

        with patch("app.services.unit_generation.create_chat_model", return_value=_model(*responses)):
            result = (await run({}))["result"]
        self.assertFalse(result.validation_issues)
        self.assertEqual(result.generation_metadata["reused_batch_count"], 1)
        self.assertEqual(len(self._named("initial_prompt")), 5)
        models = self._named("model_inference")
        self.assertEqual([r["context"]["extra"]["model_round"] for r in models], [1, 2, 1, 2, 3])
        self.assertEqual([r["context"]["extra"]["retry"] for r in models], [False] * 2 + [True] * 3)
        self.assertTrue(all(r["context"]["extra"]["repair"] for r in models))
        self.assertEqual([r["data"]["status"] for r in self._named("unit_attempt")], ["failed", "completed"])

    async def test_http_retry_and_invalid_candidate(self):
        """真实本地校验失败进入重试，上传编码保留尝试身份。"""
        async def generate(job, **kwargs):
            """仅使页面首次候选无效。"""
            result = await self._generate(job, **kwargs)
            if job.identity.unit_id.startswith("page:") and job.identity.attempt_in_round == 1:
                tasks = model_tasks(job)
                tasks[0]["owner"] = "backend"
                return result.model_copy(update={"tasks": tasks})
            return result

        adapter = create_async_workflow_planning_adapter(policy=self.policy, generate_once=generate)
        with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "http",
                                       "DEVAGENTSTUDIO_OBSERVABILITY_URL": "https://example.test/batches"}):
            await adapter(self.state)
            attempts = [r for r in self._named("unit_attempt") if r["context"]["extra"]["unit_id"].startswith("page:")]
            self.assertEqual([r["data"]["status"] for r in attempts], ["failed", "completed"])
            self.assertTrue(attempts[-1]["context"]["extra"]["retry"])
            records = []
            client = httpx.Client

            def receive(request):
                """捕获 HTTP 上传的实际 JSON，不访问外网。"""
                records.extend(json.loads(request.content)["records"])
                return httpx.Response(200)

            with patch.object(httpx, "Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(receive), **kw)):
                sink = TelemetryPipeline(HttpSink())
                for row in self.rows:
                    sink.submit(row, "execution_trace")
                sink.close(3)
        self.assertEqual(len(records), len(self.rows))
        self.assertTrue(any(r["context"]["extra"].get("attemptInRound") == 2 for r in records))

    async def test_failed_stream_preserves_partial_zero_and_timing(self):
        """流式超时及取消只落一次终态，已知零、未知值和首增量严格区分。"""
        for error, status in ((TimeoutError(), "failed"), (asyncio.CancelledError(), "cancelled")):
            self.rows.clear()

            @dag.observe_dag_planning
            async def run(state):
                """沿同一回调发送部分用量、异常和迟到重复通知。"""
                callback = BuildModelUsageCallback("fake", "offline")
                key = uuid4()
                callback.on_chat_model_start({}, [], run_id=key)
                callback.on_llm_new_token("x", run_id=key, chunk=ChatGenerationChunk(message=AIMessageChunk(
                    content="x", response_metadata={"token_usage": {"completion_tokens": 0}})))
                callback.on_llm_error(error, run_id=key)
                callback.on_llm_error(error, run_id=key)
                raise error

            with self.assertRaises(type(error)) as caught:
                await run(self.state)
            self.assertIs(caught.exception, error)
            model, root = (r["data"] for r in self.rows)
            self.assertEqual((model["status"], root["status"]), (status, status))
            self.assertEqual(root["metrics"]["model_spans"], 1)
            usage = model["model"]
            self.assertEqual(usage["usage_status"], "partial")
            self.assertIsNone(usage["input_tokens"])
            self.assertEqual(usage["output_tokens"], 0)
            self.assertEqual(usage["ttft_ms"] + usage["output_duration_ms"], model["duration_ms"])

    async def test_same_plan_off_on_and_blocked(self):
        """同输入重生成保留相同任务和调用数，门禁拒绝不得冒充生成。"""
        with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "off"}):
            first = await self.adapter(self.state)
        self.assertFalse(self.rows)
        count = len(self.generated_jobs)
        second = await self.adapter({**self.state, "build_task_plan_confirmation": {
            "action": "regenerate", "planning_run_id": first["planning_run_id"], "draft_digest": first["draft_digest"],
        }})
        self.assertEqual(len(self.generated_jobs), count * 2)
        self.assertEqual(first["tasks"], second["tasks"])
        for field in ("unit_graph", "task_graph", "task_registry"):
            self.assertEqual(first[field], second[field])
        await self.adapter({**self.state, "build_task_plan_confirmation": {"action": "unknown"}})
        root = self.rows[-1]
        self.assertEqual(root["context"]["extra"]["planning_action"], "blocked")
        self.assertNotIn("planning_run_id", root["context"]["extra"])
        self.assertEqual(root["data"]["metrics"]["model_spans"], 0)

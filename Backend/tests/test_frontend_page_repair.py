"""页面自动退回和显式批准文件范围后的调度回归。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deepagents.backends import StateBackend
from langchain_core.messages import HumanMessage

from app.agents.frontend.agent import create_frontend_agent
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.file_backend import FILE_ACCESS, FrontendScopedFilesystemBackend
from app.agents.frontend.task_packet import PAGE, frontend_task_packet
from app.graph.subgraphs.build import build
from app.services.build_task_planner import replace_build_task_plan_tasks
from app.services.frontend_design_contracts import compile_design
from app.services.frontend_repair_scope import check_page_files
from tests.frontend_design_fixtures import page_design_fields
from tests.test_build_subgraph_scheduler import _ready_build_state
from tests.test_frontend_build_harness import CapturingModel, call, turn
from tests.test_frontend_design_execution import _task, _write

PAGE_ID = "case-risk-investigation"
UNIT = "page:" + PAGE_ID
ENTRY = "frontend/src/pages/CaseRiskInvestigation/index.tsx"
COLS = ENTRY.replace("index.tsx", "constants.ts")
EXTRA = ENTRY.replace("index.tsx", "Actions.tsx")
INVALID = "export const buildColumns = () => [{render: () => <button>删除</button>}];\r\n"
VALID = "export const buildColumns = (render: () => unknown) => [{render}];"
PAGE_SOURCE = "import {buildColumns} from './constants'; export default function Page(){return <Table columns={buildColumns(() => <button>删除</button>)} />}"


class PageRepairTests(unittest.TestCase):
    """使用原步骤工具、真实前端文件后端及调度器，模拟模型输出。"""

    def setUp(self):
        """准备一个只有两份设计文件的失败页面。"""
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        fields = page_design_fields(ENTRY, private=COLS)
        fields.pop("Imports")
        design = compile_design(self.root, {("Page", PAGE_ID): fields}, page_ids=[PAGE_ID],
                                page_api_keys={PAGE_ID: []}, api_keys=[])[UNIT]
        self.task = _task(design, UNIT, PAGE, "page")
        self.identity = self.task["id"]
        self.formal = {"artifact_type": "technical-plan", "pages": [{"pageId": PAGE_ID, "path": "/cases"}],
                       "page_implementation_contracts": [{"pageId": PAGE_ID, "requiredEndpointIds": []}],
                       "api_contracts": [], "entities": []}
        self.state = _ready_build_state(str(self.root), {
            "workspace": str(self.root), "project_plan": self.formal,
            "build_execution_scope": {"type": "page", "targetId": PAGE_ID},
            "build_task_plan": replace_build_task_plan_tasks({
                "schema_version": "build-dag.v4", "build_units": {UNIT: {"id": UNIT, "kind": "page"}},
                "unit_graph": {"nodes": [UNIT], "edges": []},
            }, [self.task]),
        })
        _write(self.root, "frontend/AGENTS.md", "遵守前端规范")
        _write(self.root, ENTRY, PAGE_SOURCE)
        (self.root / COLS).write_bytes(INVALID.encode("utf-8"))
        self.packet = frontend_task_packet(self.formal, self.state["build_task_plan"], self.task, workspace=str(self.root))

    def test_real_agent_reopens_and_repairs(self):
        """通过真实模型工具链完成四到三的切换，再次复验且不消耗工具失败预算。"""
        scope = FrontendTaskExecutionScope(str(self.root), [self.packet])
        advance = "advance_frontend_step"
        complete = "complete_frontend_task"
        turns = [turn(call(advance, f"a{i}", task_id=self.identity, completion_evidence=str(i))) for i in range(3)]
        turns.extend([
            turn(call(complete, "check", task_id=self.identity, status="completed", summary="完成")),
            turn(call("write_file", "fix", file_path="/" + COLS, content=VALID)),
            turn(call(advance, "retry", task_id=self.identity, completion_evidence="列配置已修正")),
            turn(call(complete, "recheck", task_id=self.identity, status="completed", summary="修复完成")),
        ])
        model = CapturingModel(responses=turns, cache=False)
        agent = create_frontend_agent(model, str(self.root), user_skills_backend=StateBackend(),
                                      agent_memory_backend=StateBackend(), build_scope=scope)
        with scope.task_context():
            agent.invoke({"messages": [HumanMessage(content="执行页面任务")]})
            self.assertEqual(scope.outcomes, {self.identity: "completed"})
            self.assertEqual(scope.retry.failure_totals, {})
            self.assertIn("repair_findings", str(model.inputs[4]))
            self.assertEqual(scope.evidence[self.identity], ["0", "1", "列配置已修正"])
        self.assertEqual((self.root / COLS).read_text(encoding="utf-8"), VALID)

    def test_three_rounds_then_repair(self):
        """第四步仍只读，额度耗尽强制生成可信失败回执。"""
        scope = FrontendTaskExecutionScope(str(self.root), [self.packet])
        scope.activate_next_page()
        scope.step = 3
        scope.evidence[self.identity] = ["分析", "布局"]
        for count in range(4):
            scope.transition("advance_frontend_step", {"task_id": self.identity, "completion_evidence": "接入"})
            self.assertFalse(scope.writable())
            result = scope.transition("complete_frontend_task", {"task_id": self.identity, "status": "failed",
                "failure_category": "implementation_defect", "failure_reason": "列语法错误", "summary": "验收失败"})
            if count < 3:
                self.assertEqual(result["repair_round"], count + 1)
                self.assertEqual(scope.step, 3)
                self.assertIn("JSX", result["acceptance_failures"][0]["message"])
        self.assertEqual(scope.completed_reports[self.identity]["failure_category"], "acceptance_verification_failed")
        self.assertEqual(scope.outcomes[self.identity], "failed")

    def _start(self, changes, callback=None, decision="requires_user_confirmation"):
        """在当前应用调用中模拟开发失败和修复提案，后续仍走生产调度。"""
        def run(**kwargs):
            """首次失败，获准后运行指定文件操作。"""
            task = kwargs["tasks"][0]
            if task["id"] == self.identity:
                return [{"task_id": self.identity, "status": "failed", "failure_category": "acceptance_verification_failed",
                         "failure_reason": "FE-DESIGN-CONSISTENCY " + COLS}]
            if callback:
                callback(task, kwargs["build_task_plan"])
            return [{"task_id": task["id"], "status": "completed"}]

        self.runner = self.enterContext(patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=run))
        self.enterContext(patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
            return_value={"decision": decision, "reason": "需要独立操作列", "strategy": "列渲染修正",
                          "repair_tasks": [{"description": "修改列", "change_scope": changes}]}))
        self.enterContext(patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)))
        return build(self.state)

    def _resume(self, paused, answer="批准修复范围"):
        """复用工作台原消息格式提交答案，不额外调用阶段重试。"""
        question = paused["clarification"]["questions"][0]
        request = f"- {question['header']}：{question['question']}\n  回答：{answer}"
        return build({**self.state, **paused, "request": request})

    def test_self_report_reopens_without_platform_error(self):
        """平台规则通过后，模型自检发现的实现缺陷也可以原地修复。"""
        _write(self.root, COLS, VALID)
        scope = FrontendTaskExecutionScope(str(self.root), [self.packet])
        scope.activate_next_page()
        scope.step = 4
        result = scope.transition("complete_frontend_task", {
            "task_id": self.identity, "status": "failed", "failure_category": "implementation_defect",
            "failure_reason": "缺少删除确认", "summary": "需要完善操作列",
        })
        self.assertEqual(result["step"], "step_3")
        self.assertEqual(result["acceptance_failures"][0]["message"], "缺少删除确认")
        self.assertEqual(set(result["writable_files"]), {"/" + ENTRY, "/" + COLS})

    def test_in_scope_does_not_ask(self):
        """模型误要求确认已有文件时仍应直接派发修复。"""
        def fix(task, plan):
            """保留原设计并修改列配置。"""
            _write(self.root, COLS, VALID)

        result = self._start([{"operation": "modify", "path": COLS}], fix)
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(self.runner.call_count, 2)

    def test_scope_needed_during_repair(self):
        """原范围修复中才发现需要改名时，批准后继续同一节点，不递归追加任务。"""
        ids = []

        def run(**kwargs):
            """第一次是实现缺陷，第二次明确提出改名，第三次核对修复。"""
            identity = kwargs["tasks"][0]["id"]
            ids.append(identity)
            if len(ids) == 1:
                return [{"task_id": identity, "status": "failed", "failure_category": "implementation_defect",
                         "failure_reason": "列配置语法错误"}]
            if len(ids) == 2:
                return [{"task_id": identity, "status": "failed", "failure_category": "plan_mismatch",
                         "failure_reason": "需要改名", "change_request": "改名为 " + COLS + "x"}]
            return [{"task_id": identity, "status": "completed"}]

        self.enterContext(patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=run))
        self.enterContext(patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
            side_effect=[
                {"decision": "repair", "repair_tasks": [{"change_scope": [{"operation": "modify", "path": COLS}]}]},
                {"decision": "requires_user_confirmation", "reason": "列配置需要 JSX", "repair_tasks": [
                    {"change_scope": [{"operation": "rename", "from": COLS, "path": COLS + "x", "description": "渲染列"}]}]},
            ]))
        self.enterContext(patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)))
        paused = build(self.state)
        self.assertEqual(paused["status"], "requires_user_input", paused.get("repair_task_plan", {}).get("reason"))
        self.assertTrue((self.root / COLS).is_file())
        result = self._resume(paused)
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(ids, [self.identity, ids[1], ids[1]])
        self.assertEqual(len(result["tasks"]), 2)

    def test_approved_rename(self):
        """改名时保留 CRLF，旧路径不再授权，原始计划不被覆盖。"""
        target = COLS + "x"

        def verify(task, plan):
            """检查工作包和工程验收使用相同的新路径。"""
            packet = frontend_task_packet(self.formal, plan, task, workspace=str(self.root))
            scope = FrontendTaskExecutionScope(str(self.root), [packet])
            scope.activate_next_page()
            scope.step = 3
            self.assertEqual(set(scope.writable()), {"/" + target, "/" + ENTRY})
            self.assertFalse(scope.checks.design_findings())
            for check in task["acceptance_checks"]:
                self.assertNotIn(COLS, check.get("target_paths", []))

        paused = self._start([{"operation": "rename", "from": COLS, "path": target, "description": "列内渲染按钮"}], verify)
        self.assertEqual(paused["status"], "requires_user_input", paused.get("repair_task_plan", {}).get("reason"))
        self.assertIn(COLS + " → " + target, paused["clarification"]["reason"])
        self.assertFalse((self.root / target).exists())
        self.assertEqual(self._resume(paused, "为什么要批准修复范围？")["status"], "requires_user_input")
        result = self._resume(paused)
        self.assertEqual(result["status"], "completed", result.get("build_results"))
        self.assertEqual(self.runner.call_count, 2)
        self.assertFalse((self.root / COLS).exists())
        self.assertEqual((self.root / target).read_bytes(), INVALID.encode("utf-8"))
        self.assertIn(COLS, result["tasks"][0]["target_files"])
        self.assertEqual(set(result["build_results"][-1]["changed_files"]), {COLS, target})

    def test_approved_add_and_recheck(self):
        """只申请一个新增文件，批准后沿真实生成器重新接入原文件并复验。"""
        def invoke(**kwargs):
            """模拟模型提出确切申请，确认后通过真实步骤和排他写入工具完成修复。"""
            task = kwargs["tasks"][0]
            identity = task["id"]
            scope = kwargs["scope"]
            turns = [turn(call("advance_frontend_step", f"a{i}", task_id=identity, completion_evidence=str(i)))
                     for i in range(2)]
            if identity == self.identity:
                report = dict(status="failed", summary="需要额外文件", failure_category="plan_mismatch",
                              failure_reason="需要单独渲染组件", change_request="新增 " + EXTRA)
            else:
                report = dict(status="completed", summary="完成组件接入")
                source = "import Actions from './Actions';" + PAGE_SOURCE.replace("<button>删除</button>", "<Actions/>")
                for path, content in [(EXTRA, "export default function Actions(){return <button>删除</button>}"),
                                      (COLS, VALID), (ENTRY, source)]:
                    turns.append(turn(call("write_file", "write" + str(len(turns)), file_path="/" + path, content=content)))
            turns.extend([turn(call("advance_frontend_step", "a3", task_id=identity, completion_evidence="接入")),
                          turn(call("complete_frontend_task", "finish", task_id=identity, **report))])
            agent = create_frontend_agent(CapturingModel(responses=turns, cache=False), str(self.root),
                                          user_skills_backend=StateBackend(), agent_memory_backend=StateBackend(),
                                          build_scope=scope)
            agent.invoke({"messages": [HumanMessage(content="执行页面任务")]})
            return ""

        run = self.enterContext(patch("app.agents.frontend.generator._invoke_live_frontend_agent", side_effect=invoke))
        self.enterContext(patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
            return_value={"decision": "repair", "reason": "操作列需要独立组件", "repair_tasks": [{"change_scope": [
                {"operation": "add", "path": EXTRA, "description": "独立交互组件"}]}]}))
        self.enterContext(patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)))
        paused = build(self.state)
        self.assertEqual(paused["clarification"]["requestedPaths"], [EXTRA])
        self.assertEqual(run.call_count, 1)
        result = self._resume(paused)
        self.assertEqual(result["status"], "completed", result.get("build_results"))
        self.assertEqual(run.call_count, 2)
        self.assertIn("<Actions/>", (self.root / ENTRY).read_text(encoding="utf-8"))
        self.assertTrue(result["tasks"][0]["completed_by_repair"])

    def test_approved_modify_rechecks_each_write(self):
        """原范围外的已有文件需明确批准，批准后的外部修改也不能被覆盖。"""
        _write(self.root, EXTRA, "export const value = 1;")

        def fix(task, plan):
            """模拟模型修复中途外部编辑了同一文件。"""
            packet = frontend_task_packet(self.formal, plan, task, workspace=str(self.root))
            scope = FrontendTaskExecutionScope(str(self.root), [packet])
            scope.activate_next_page()
            scope.step = 3
            backend = FrontendScopedFilesystemBackend(scope)
            token = FILE_ACCESS.set((scope, "/" + EXTRA))
            try:
                self.assertIsNone(backend.edit("/" + EXTRA, "1", "2").error)
                self.assertIsNone(backend.edit("/" + EXTRA, "2", "3").error)
                _write(self.root, EXTRA, "外部版本")
                self.assertIn("授权的版本不一致", backend.write("/" + EXTRA, "替换").error)
            finally:
                FILE_ACCESS.reset(token)

        paused = self._start([{"operation": "modify", "path": EXTRA, "description": "接入现有组件"}], fix)
        self.assertIn("修改 " + EXTRA, paused["clarification"]["reason"])
        self.assertEqual(self._resume(paused)["status"], "failed")
        self.assertEqual((self.root / EXTRA).read_text(encoding="utf-8"), "外部版本")

    def test_add_race(self):
        """授权派发后若有同名文件抢先出现，写入和编辑都不得覆盖。"""
        def fix(task, plan):
            """在模型实际创建前由外部创建同名目标。"""
            scope = FrontendTaskExecutionScope(str(self.root), [
                frontend_task_packet(self.formal, plan, task, workspace=str(self.root))])
            scope.activate_next_page()
            scope.step = 3
            backend = FrontendScopedFilesystemBackend(scope)
            _write(self.root, EXTRA, "外部组件")
            token = FILE_ACCESS.set((scope, "/" + EXTRA))
            try:
                self.assertTrue(backend.write("/" + EXTRA, "替换").error)
                self.assertTrue(backend.edit("/" + EXTRA, "外部组件", "替换").error)
            finally:
                FILE_ACCESS.reset(token)

        paused = self._start([{"operation": "add", "path": EXTRA, "description": "新增按钮"}], fix)
        self.assertEqual(self._resume(paused)["status"], "failed")
        self.assertEqual((self.root / EXTRA).read_text(encoding="utf-8"), "外部组件")

    def test_rejected_and_stale(self):
        """拒绝、批准前目标被占用和确认清单被替换均不得执行模型。"""
        paused = self._start([{"operation": "add", "path": EXTRA, "description": "操作组件"}])
        self.assertEqual(self._resume(paused, "拒绝修复范围")["status"], "failed")
        tampered = deepcopy(paused)
        tampered["repair_task_plan"]["requires_user_confirmation"][0]["page_files"][0]["path"] = EXTRA + ".ts"
        self.assertEqual(self._resume(tampered)["status"], "failed")
        _write(self.root, EXTRA, "外部修改")
        self.assertEqual(self._resume(paused)["status"], "failed")
        self.assertEqual((self.root / EXTRA).read_text(encoding="utf-8"), "外部修改")
        self.assertEqual(self.runner.call_count, 1)

    def test_rename_origin_changed(self):
        """确认期间原文件发生变化时不移动用户修改后的文件。"""
        paused = self._start([{"operation": "rename", "from": COLS, "path": COLS + "x", "description": "按钮"}])
        _write(self.root, COLS, VALID)
        self.assertEqual(self._resume(paused)["status"], "failed")
        self.assertFalse((self.root / (COLS + "x")).exists())
        self.assertEqual((self.root / COLS).read_text(encoding="utf-8"), VALID)
        self.assertEqual(self.runner.call_count, 1)

    def test_denied_paths(self):
        """越界、模板保留、Windows 别名、通配及其他任务占用路径不能进入审批。"""
        for name in ("../Other/Actions.tsx", "CON.tsx", "actions*.tsx", "INDEX.tsx", "A\\B.tsx", "Actions.tsx"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_page_files(self.task, [{"operation": "add", "path": ENTRY.replace("index.tsx", name),
                                               "description": "申请文件"}], self.root,
                                 [{"id": "other", "allowed_paths": [EXTRA]}])
        with patch.object(type(self.root), "is_junction", return_value=True, create=True), self.assertRaises(ValueError):
            check_page_files(self.task, [{"operation": "add", "path": EXTRA, "description": "申请文件"}], self.root, [])

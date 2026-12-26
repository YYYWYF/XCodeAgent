"""验证只读归因、依据校验、阶段选择与修复权限。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.graph.subgraphs.build import run_build_scheduler
from app.services.build_failure_diagnosis import recovery_flow, task_workspace_facts
from app.services.build_repair_planner import create_build_failure_repair_plan
from app.services.build_scheduler import classify_task_result, current_failed_results
from app.services.build_task_planner import replace_build_task_plan_tasks
from app.services.page_development_files import page_build_record
from tests.test_build_subgraph_scheduler import _ready_build_state


PAGE = {"type": "page", "targetId": "orders"}
TASK = {"id": "orders.ui", "unit_id": "page:orders", "owner": "frontend", "title": "订单页面",
        "description": "必须使用订单汇总能力", "status": "failed", "dependencies": [],
        "change_scope": [{"operation": "modify", "path": "frontend/src/Orders.tsx"}],
        "allowed_paths": ["frontend/src/Orders.tsx"]}
FAILURE = {"task_id": "orders.ui", "owner": "frontend", "status": "failed",
           "failure_category": "business_acceptance_blocked", "failure_reason": "缺少订单汇总前置依赖",
           "business_acceptance_evidence": [{"status": "blocked", "evidence": "汇总任务未执行"}]}
FAILURE["scheduler_decision"] = classify_task_result(FAILURE)


def diagnosis(origin="task_plan", quote="必须使用订单汇总能力"):
    """构造包含两处可核对引用的只读模型结论。"""
    return {"decision": "terminal_failure", "reason": "任务要求使用汇总能力，但未声明前置依赖。",
            "diagnosis": {"origin": origin, "source_quote": quote, "failure_quote": "缺少订单汇总前置依赖"}}


def plan_for(response, *, failure=FAILURE, project=None, scope=PAGE, task=TASK):
    """经真实修复计划归一化，不进行外部调用。"""
    return create_build_failure_repair_plan(tasks=[task], failed_results=[failure], project_plan=project,
        diagnosis_scope=scope, repair_planner=lambda _: response)


class BuildFailureDiagnosisTests(unittest.TestCase):
    """保持调度器的失败分类与确认边界。"""

    def test_file_evidence_distinguishes_same_name_and_creator(self):
        """同名文件不是目标，截断的清单、越界路径和未来创建计划单独表达。"""
        actual = "backend/src/main/java/org/shop/Order.java"
        planned = "backend/src/main/java/shop/Order.java"
        snapshot = {"backend": {"source_paths": [actual]}}
        changes = [{"operation": "modify", "path": path}
                   for path in (planned, actual, "../outside.java", "D:/outside.java", r"..\outside.java")]
        with TemporaryDirectory() as workspace:
            root = Path(workspace).resolve()
            (root / actual).parent.mkdir(parents=True)
            (root / actual).touch()
            task = {"id": "query", "change_scope": changes}
            missing, present = task_workspace_facts(task, [task], snapshot, root)["file_operations"]
            self.assertFalse(missing["exact_path_in_snapshot"])
            self.assertFalse(missing["exact_file_now"])
            self.assertEqual(missing["different_paths_with_same_name"], [actual])
            self.assertTrue(present["exact_file_now"])
            self.assertEqual(missing["planned_creators"], [])
            creator = {"id": "create", "change_scope": [{"operation": "add", "path": planned}]}
            snapshot["file_manifest"] = {"truncated": True}
            first = task_workspace_facts(task, [creator, task], snapshot, root)["file_operations"][0]
            self.assertIsNone(first["exact_path_in_snapshot"])
            self.assertEqual(first["planned_creators"], ["create"])

    def test_missing_file_summary_keeps_full_diagnostic_in_details(self):
        """只有本次失败引用了已核实的缺失文件时才在短提示中显示文件名。"""
        path = TASK["allowed_paths"][0]
        failure = {**FAILURE, "failure_reason": f"未找到 {path}"}
        response = diagnosis(quote=path)
        response["diagnosis"]["failure_quote"] = failure["failure_reason"]
        response["reason"] = f"change_scope 要求修改 {path}，但工作区不存在该文件，且没有任务创建它。"
        with TemporaryDirectory() as workspace:
            plan = create_build_failure_repair_plan(
                tasks=[TASK], failed_results=[failure], diagnosis_scope=PAGE,
                workspace=Path(workspace).resolve(), repair_planner=lambda _: response,
            )
        flow = recovery_flow({"repair_task_plan": plan, "build_results": [failure]}, [TASK])
        self.assertEqual(flow["failureSummary"], "按计划中的路径找不到 Orders.tsx，请重新生成任务。")
        self.assertIn(response["reason"], flow["failureReason"])
        unknown = plan_for(response, failure=failure)
        flow = recovery_flow({"repair_task_plan": unknown, "build_results": [failure]}, [TASK])
        self.assertEqual(flow["failureSummary"], "当前计划无法满足开发要求，请重新生成任务。")

    def test_blocked_build_diagnoses_and_persists_instead_of_executing_repair(self):
        """验收阻断也进入诊断，经过真实执行文件重读后仍能定位到生成任务。"""
        pending = {**TASK, "status": "pending"}
        plan = replace_build_task_plan_tasks({
            "schema_version": "build-dag.v4",
            "build_units": {"page:orders": {"id": "page:orders", "kind": "page", "task_ids": [TASK["id"]]}},
            "unit_graph": {"nodes": ["page:orders"], "edges": []},
        }, [pending])
        with TemporaryDirectory() as workspace:
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"}, "build_execution_scope": PAGE,
                "build_task_plan": plan, "tasks": [pending], "active_run_id": "run-a", "active_thread_id": "orders",
            })
            with (patch("app.graph.subgraphs.build._execute_ready_tasks", return_value=([FAILURE], [])) as run,
                  patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
                        return_value=diagnosis()) as planner):
                result = run_build_scheduler(entry)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(planner.call_count, 1)
            self.assertTrue(planner.call_args.kwargs["repair_input"]["diagnosis_only"])
            self.assertEqual(result["status"], "failed")
            saved = page_build_record(Path(workspace), "orders")[0]["progress"]
            self.assertEqual(recovery_flow(saved, saved["tasks"])["action"], "redevelop")

    def test_cannot_upgrade_blocked_acceptance_or_invent_sources(self):
        """只读判断不可直接修复、申请授权或用缺失证据回退。"""
        invalid = diagnosis()
        invalid["diagnosis"]["failure_quote"] = "没有发生的失败"
        for raw in ({"decision": "repair"}, {"decision": "requires_user_confirmation"},
                    diagnosis(quote="未出现的任务要求"), diagnosis("technical_plan"), invalid, None):
            with self.subTest(raw=raw):
                plan = plan_for(raw)
                self.assertEqual(plan["decision"], "terminal_failure")
                self.assertFalse(plan["tasks"])
                self.assertIsNone(recovery_flow({"repair_task_plan": plan, "build_results": [FAILURE]}, [TASK]))

    def test_upstream_requires_matching_contract_and_latest_failure(self):
        """只有选中页面、接口的正式依据能触发返回，不能借用旧的失败。"""
        project = {"page_implementation_contracts": [{"pageId": "orders", "productAcceptance": ["订单总额必须含税"]}],
                   "api_contracts": [{"id": "sales", "endpoints": [{"id": "sales.list", "path": "/api/sales"}]}]}
        for origin, quote, scope in (("product_design", "订单总额必须含税", PAGE),
            ("technical_plan", "/api/sales", {"type": "endpoint", "apiContractId": "sales", "targetId": "sales.list"})):
            plan = plan_for(diagnosis(origin, quote), scope=scope, project=project)
            saved = {"repair_task_plan": plan, "build_results": [FAILURE]}
            flow = recovery_flow(saved, [TASK])
            self.assertEqual(flow["failureOrigin"], origin)
            self.assertEqual(flow["failureSummary"], diagnosis()["reason"])
            self.assertIsNone(flow["action"])
            saved["build_results"].append({**FAILURE, "failure_reason": "新的失败"})
            self.assertIsNone(recovery_flow(saved, [TASK]))
        self.assertFalse(current_failed_results([TASK], [FAILURE, {**FAILURE, "status": "completed"}]))

    def test_normal_fix_and_network_retry_do_not_replan(self):
        """可在原范围修复的实现错误、瞬时故障都不改变阶段。"""
        failure = {**FAILURE, "failure_category": "test_failure"}
        failure["scheduler_decision"] = classify_task_result(failure)
        plan = plan_for({**diagnosis(), "decision": "repair", "strategy": "修正订单代码"}, failure=failure)
        self.assertEqual(plan["decision"], "repair")
        self.assertEqual(plan["tasks"][0]["allowed_paths"], TASK["allowed_paths"])
        retry = {**FAILURE, "failure_category": "network_error"}
        retry["scheduler_decision"] = classify_task_result(retry)
        self.assertFalse(plan_for(diagnosis(), failure=retry)["planner_inputs"])

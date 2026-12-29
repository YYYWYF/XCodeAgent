"""验证只读归因、依据校验、阶段选择与修复权限。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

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
           "failure_category": "business_acceptance_blocked", "failure_reason": "缺少订单汇总前置依赖 frontend/src/Orders.tsx",
           "business_acceptance_evidence": [{"status": "blocked", "evidence": "汇总任务未执行"}]}
FAILURE["scheduler_decision"] = classify_task_result(FAILURE)


def diagnosis(origin="task_plan", quote="frontend/src/Orders.tsx"):
    """构造包含两处可核对引用的只读模型结论。"""
    return {"decision": "terminal_failure", "reason": "任务要求使用汇总能力，但未声明前置依赖。",
            "diagnosis": {"origin": origin, "source_quote": quote, "failure_quote": FAILURE["failure_reason"]}}


def plan_for(response, *, failure=FAILURE, project=None, scope=PAGE, task=TASK, workspace=None):
    """经真实修复计划归一化，不进行外部调用。"""
    return create_build_failure_repair_plan(tasks=[task], failed_results=[failure], project_plan=project,
        diagnosis_scope=scope, workspace=workspace, repair_planner=lambda _: response)


class BuildFailureDiagnosisTests(unittest.TestCase):
    """保持调度器的失败分类与确认边界。"""

    def test_authorized_implementation_error_gets_bounded_reconsideration(self):
        """前后端都不能用真实路径和真实报错证明文件未授权。"""
        for owner, path in (("frontend", "frontend/src/pages/Orders/index.tsx"),
                            ("backend", "backend/src/main/java/shop/OrdersController.java")):
            with self.subTest(owner=owner), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                (root / path).parent.mkdir(parents=True)
                (root / path).touch()
                operation = {"operation": "modify", "path": path}
                task = {**TASK, "owner": owner, "allowed_paths": [path], "target_files": [path],
                        "change_scope": [operation]}
                failure = {**FAILURE, "failure_category": "type_error", "failure_reason": f"{path} 类型错误",
                           "business_acceptance_evidence": [], "scheduler_decision": {"action": "repair"}}
                wrong = diagnosis(quote=path)
                wrong["diagnosis"]["failure_quote"] = failure["failure_reason"]
                planner = Mock(side_effect=[wrong, {"decision": "repair", "strategy": "修正变量类型",
                                                     "repair_tasks": [{"change_scope": [operation]}]}])
                plan = create_build_failure_repair_plan(tasks=[task], failed_results=[failure],
                    repair_planner=planner, diagnosis_scope=PAGE, workspace=root)
                self.assertEqual(planner.call_count, 2)
                self.assertTrue(planner.call_args.args[0]["reconsider_repair"])
                self.assertEqual(plan["decision"], "repair")
                self.assertEqual(plan["tasks"][0]["allowed_paths"], [path])
                self.assertFalse(plan["terminal_failures"])

    def test_unproven_diagnosis_never_escalates_or_loops(self):
        """未知证据、已有创建者或其他任务的错误不能触发重排，阻断验收不重试。"""
        from app.services.artifact_regeneration_handoff import needs_task_regeneration

        for action, count in (("terminal_failure", 1), ("repair", 2)):
            failure = {**FAILURE, "scheduler_decision": {"action": action}}
            planner = Mock(return_value={**diagnosis(), "failure_handling": "replan_build_dag"})
            with TemporaryDirectory() as directory:
                creator = {"id": "creator", "change_scope": [{"operation": "add", "path": TASK["allowed_paths"][0]}]}
                plan = create_build_failure_repair_plan(tasks=[TASK, creator], failed_results=[failure],
                    workspace=Path(directory).resolve(), diagnosis_scope=PAGE, repair_planner=planner)
            self.assertEqual(planner.call_count, count)
            saved = {"repair_task_plan": plan, "build_results": [failure]}
            self.assertIsNone(recovery_flow(saved, [TASK]))
            self.assertFalse(needs_task_regeneration(saved))
            self.assertEqual(plan["reason"], failure["failure_reason"])
        raw = {"decision": "terminal_failure", "failure_handling": "replan_build_dag"}
        self.assertFalse(needs_task_regeneration({"repair_task_plan": plan_for(raw)}))

    def test_skipped_acceptance_does_not_turn_implementation_defects_into_plan_errors(self):
        """复现表单保存缺陷，关闭业务自检时仍只在原有授权内修复。"""
        failure = {**FAILURE, "failure_category": "implementation_defect", "failure_reason": "日期格式转换错误",
                   "business_acceptance_evidence": [{"status": "skipped"}]}
        failure["scheduler_decision"] = classify_task_result(failure)
        self.assertEqual(failure["scheduler_decision"]["action"], "repair")
        plan = plan_for({"decision": "repair", "strategy": "保留表单日期类型"}, failure=failure)
        self.assertEqual(plan["decision"], "repair")
        self.assertEqual(plan["tasks"][0]["allowed_paths"], TASK["allowed_paths"])
        for status in ("passed", "skipped"):
            terminal = {**FAILURE, "business_acceptance_evidence": [{"status": status}]}
            self.assertFalse(plan_for(diagnosis(), failure=terminal)["planner_inputs"])
            mixed = {**FAILURE, "failure_reason": "其他校验失败",
                     "acceptance_evidence": [{"status": status, "evidence": FAILURE["failure_reason"]}]}
            with TemporaryDirectory() as directory:
                plan = plan_for(diagnosis(), failure=mixed, workspace=Path(directory).resolve())
            self.assertIsNone(recovery_flow({"repair_task_plan": plan, "build_results": [mixed]}, [TASK]))

    def test_only_verified_source_change_can_trigger_regeneration(self):
        """诊断文本提及哈希变化时，仍由正式验收的结构化事实决定是否重排。"""
        from app.services.artifact_regeneration_handoff import needs_task_regeneration

        evidence = {"status": "blocked", "evidence": "模型猜测哈希已变化"}
        failure = {**FAILURE, "business_acceptance_evidence": [evidence]}
        for changed in (False, True):
            if changed:
                evidence["facts"] = {"reason_code": "formal_source_changed"}
            plan = plan_for({"decision": "terminal_failure"}, failure=failure)
            self.assertEqual(needs_task_regeneration({"repair_task_plan": plan}), changed)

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
        self.assertIsNone(flow)
        # 模型截短引用也不能拿同前缀文件的报错证明原文件引发了失败。
        other = {**failure, "failure_reason": f"未找到 {path}.backup"}
        with TemporaryDirectory() as workspace:
            unrelated = plan_for(response, failure=other, workspace=Path(workspace).resolve())
        self.assertIsNone(recovery_flow({"repair_task_plan": unrelated, "build_results": [other]}, [TASK]))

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

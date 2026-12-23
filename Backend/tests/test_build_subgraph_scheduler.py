from __future__ import annotations

import os
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.graph.subgraphs.build import (
    _bound_build_task_plan_for_build,
    _build_run_plan_drift_errors,
    _execute_ready_tasks,
    _latest_build_task_plan_for_build,
    _verify_business_results,
    _workspace_snapshot_from_state,
    build,
    run_build_scheduler,
)
from app.agents.auto_dedup_backend import AutoDedupFilesystemBackend
from app.agents.data_source.prompt_context import execution_task_packet
from app.tools.delete_file import create_delete_file_tool
from app.domain.execution_recovery import WorkflowReentryReason
from app.protocols.workflow.projection import _workflow_node_detail
from app.services.authorization_platform_projection import PlatformProjectionError
from app.services.template_route_projector import TemplateRouteProjectorError
from app.services.node_recovery_context import NodeRecoveryContext, bind_node_recovery, bind_recovery_runtime
from app.services.build_task_planner import replace_build_task_plan_tasks, tasks_from_build_task_plan
from app.services.build_scheduler import attribute_task_file_changes, normalize_task_results, select_ready_build_batch
from app.services.template_state import load_template_state, template_context
from app.workspace.task_documents import write_build_execution_record


def _write_workspace_file(workspace: str | None, rel_path: str) -> None:
    """模拟 agent 向工作区写入文件，使 capture_workspace_changes 能检测到变更。"""
    if not workspace:
        return
    full_path = os.path.join(workspace, rel_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(f"// auto-generated: {rel_path}\n")


def _ready_build_state(workspace: str, state: dict) -> dict:
    """为调度器测试落盘一份已确认的当前 JSON DAG，匹配真实 Build 门禁。"""

    plan = dict(state.get("build_task_plan") or {})
    template_state_path = os.path.join(workspace, ".devagentstudio", "template-state.json")
    if not os.path.exists(template_state_path):
        os.makedirs(os.path.dirname(template_state_path), exist_ok=True)
        with open(template_state_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "schemaVersion": 3,
                    "templateRevision": "2026.10.16.1",
                    "requested": {},
                    "effective": {},
                    "installedArtifacts": {}, "managedContributions": {},
                },
                handle,
            )
    # v4 计划必须绑定与工作区一致的 TemplateState，夹具不能绕过真实门禁。
    plan.setdefault("template_context", template_context(load_template_state(workspace)))
    contracts = os.path.join(workspace, ".devagentstudio", "template-contracts")
    os.makedirs(contracts, exist_ok=True)
    with open(os.path.join(contracts, "route-projector.json"), "w", encoding="utf-8") as handle:
        json.dump({"schemaVersion": "route-projector-contract.v2", "protocol": "route-projector.v2", "inputSchema": "route-projector-input.schema.json", "outputSchema": "route-projector-output.schema.json", "command": ["node", ".devagentstudio/template-contracts/route-projector-test.mjs"]}, handle)
    schema = {"type": "object", "required": ["protocol", "pages"], "properties": {"protocol": {"const": "route-projector.v2"}, "pages": {"type": "array"}}}
    with open(os.path.join(contracts, "route-projector-input.schema.json"), "w", encoding="utf-8") as handle:
        json.dump(schema, handle)
    output_schema = {"type": "object", "required": ["status", "requestedPageIds", "appliedPageIds", "skippedPageIds"], "properties": {"status": {"const": "applied"}, "requestedPageIds": {"type": "array"}, "appliedPageIds": {"type": "array"}, "skippedPageIds": {"type": "array"}}}
    with open(os.path.join(contracts, "route-projector-output.schema.json"), "w", encoding="utf-8") as handle:
        json.dump(output_schema, handle)
    with open(os.path.join(contracts, "route-projector-test.mjs"), "w", encoding="utf-8") as handle:
        handle.write("import fs from 'node:fs'; const input = JSON.parse(fs.readFileSync(0, 'utf8')); const directory = (id) => id.split('_').map((part) => part[0].toUpperCase() + part.slice(1)).join(''); const appliedPageIds = input.pages.map((page) => page.pageId).filter((id) => fs.existsSync(`frontend/src/pages/${directory(id)}/index.tsx`)); const skippedPageIds = input.pages.map((page) => page.pageId).filter((id) => !appliedPageIds.includes(id)); process.stdout.write(JSON.stringify({status: 'applied', requestedPageIds: input.pages.map((page) => page.pageId), appliedPageIds, skippedPageIds}));\n")
    plan["status"] = "ready"
    plan["confirmation_status"] = "confirmed"
    plan["confirmed_at"] = "2026-08-19T00:00:00+00:00"
    scope = state.get("build_execution_scope")
    plan["build_execution_scope"] = dict(scope) if isinstance(scope, dict) else {}
    graph = plan.get("task_graph") if isinstance(plan.get("task_graph"), dict) else {}
    # 调度器测试把任务计划视为已经通过前置 DAG 编译；图结构本身由规划器测试覆盖。
    graph["validation"] = {"is_valid": True, "errors": []}
    plan["task_graph"] = graph
    path = os.path.join(workspace, ".devagentstudio", "plans", "build-task-plan.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, ensure_ascii=False)
    pages = [
        {"pageId": item["target_id"], "name": item["target_id"]}
        for task in plan.get("tasks", [])
        if isinstance(task, dict)
        for item in task.get("deliverables", [])
        if isinstance(item, dict) and item.get("kind") == "frontend.page" and item.get("target_id")
    ]
    return {**state, "build_task_plan": plan, "product_plan": state.get("product_plan", {"pages": pages})}


class BuildSubgraphSchedulerTests(unittest.TestCase):
    def test_ast_warnings_preserve_completion_and_dependency_readiness(self) -> None:
        """真实归一化与验收汇合后，AST 告警不阻断依赖，混合非 AST 失败仍阻断。"""
        for kind in ("frontend.api_module", "frontend.page"):
            for status in ("passed", "failed", "blocked"):
                for initial in ("completed", "already_satisfied"):
                    for hard_failure in (None, "failed", "blocked"):
                        with self.subTest(kind=kind, status=status, initial=initial, hard=hard_failure):
                            task = {"id": "upstream", "owner": "frontend", "dependencies": [],
                                    "deliverables": [{"kind": kind, "paths": ["frontend/src/upstream.tsx"]}]}
                            evidence = [{"status": status, "verification_source": "typescript_ast",
                                         "evidence": "原始 AST 发现", "facts": {"reason_code": "unsupported"}}]
                            if hard_failure:
                                evidence.append({"status": hard_failure, "evidence": "正式来源失效"})
                            summary = {key: sum(item["status"] == key for item in evidence)
                                       for key in ("passed", "failed", "blocked")}
                            business = {"status": "failed" if summary["failed"] else "blocked" if summary["blocked"] else "passed",
                                        "business_acceptance_evidence": evidence,
                                        "business_acceptance_summary": summary}
                            normalized = normalize_task_results(dispatched_tasks=[task], raw_results=[{
                                "task_id": task["id"], "owner": "frontend", "status": initial}])
                            with patch("app.graph.subgraphs.build.dag_business_self_check_enabled", return_value=True), patch(
                                "app.graph.subgraphs.build.verify_business_acceptance", return_value=business):
                                result = _verify_business_results({}, [task], normalized, workspace_root=None)[0]
                            self.assertEqual(result["business_acceptance_evidence"], evidence)
                            self.assertEqual(result["business_acceptance_summary"], summary)
                            self.assertEqual(result["status"], "failed" if hard_failure else initial)
                            self.assertEqual(result["acceptance_status"]["business"], hard_failure or (
                                "passed" if status == "passed" else "warning"))
                            if not hard_failure:
                                self.assertIsNone(result["failure_category"])
                                self.assertIsNone(result["failure_reason"])
                                self.assertNotEqual(result["scheduler_decision"]["action"], "repair")
                            ready = select_ready_build_batch([
                                {**task, "status": result["status"]},
                                {"id": "downstream", "owner": "frontend", "status": "pending", "dependencies": [task["id"]]},
                            ])
                            self.assertEqual(ready["ready_task_ids"], [] if hard_failure else ["downstream"])

    def test_plan_mismatch_confirms_one_create_only_java_file(self) -> None:
        """真实调度器暂停并复验新增权限，批准后的修复保留仓储任务身份。"""
        unit_id = "backend:endpoint:cards:admins"
        task_id = f"{unit_id}::repository"
        repository = "backend/src/main/java/cards/domain/repository/AdminRepository.java"
        addition = "backend/src/main/java/cards/domain/entity/Admin.java"
        task = {
            "id": task_id, "unit_id": unit_id, "owner": "backend", "status": "pending", "dependencies": [],
            "target_files": [repository], "allowed_paths": [repository],
            "change_scope": [{"operation": "modify", "path": repository}],
            "description": "1. 返回 ID 为 Long 的查询结果。",
        }
        proposal = {
            "decision": "requires_user_confirmation", "reason": "缺少类型化查询结果。",
            "boundaries": {"requested_add": {"path": addition, "description": "新增包含 Long id 的领域结果。"}},
            "repair_tasks": [{"change_scope": [{"operation": "modify", "path": repository}]}],
        }

        for outcome in ("created", "stale", "no_write"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as workspace:
                _write_workspace_file(workspace, repository)
                filesystem = AutoDedupFilesystemBackend(root_dir=workspace, virtual_mode=True)

                def runner(**kwargs):
                    """模拟 Java Agent 首次报告缺口，修复时走真实文件工具。"""
                    dispatched = kwargs["tasks"][0]
                    if dispatched["id"] == task_id:
                        return [{"task_id": task_id, "status": "failed", "failure_category": "plan_mismatch",
                                 "change_request": {"reason": "缺少领域结果类型。"}}]
                    self.assertEqual(dispatched["allowed_paths"], [repository, addition])
                    with patch("app.agents.data_source.prompt_context.task_implementation_contract", return_value={}):
                        self.assertEqual(execution_task_packet({}, dispatched)["stage"], "repository")
                    if outcome == "no_write":
                        return [{"task_id": dispatched["id"], "status": "already_satisfied"}]
                    self.assertIsNone(filesystem.write(f"/{addition}", "class Admin {}").error)
                    self.assertIsNotNone(filesystem.write(f"/{addition}", "overwritten").error)
                    self.assertIsNotNone(filesystem.edit(f"/{addition}", "Admin", "Edited").error)
                    self.assertIsNotNone(filesystem.write("/backend/src/main/java/Unrelated.java", "class Unrelated {}").error)
                    delete = create_delete_file_tool(workspace)
                    self.assertEqual(json.loads(delete.invoke({"file_path": f"/{addition}"}))["status"], "error")
                    self.assertIsNone(filesystem.write(f"/{repository}", "interface AdminRepository {}").error)
                    return [{"task_id": dispatched["id"], "status": "completed"}]

                state = _ready_build_state(workspace, {
                    "workspace": workspace, "project_plan": {},
                    "build_task_plan": replace_build_task_plan_tasks({
                        "schema_version": "build-dag.v4", "build_units": {unit_id: {"id": unit_id, "kind": "backend"}},
                        "unit_graph": {"nodes": [unit_id], "edges": []},
                    }, [task]),
                })
                with (
                    patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner) as owner,
                    patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent", return_value=proposal),
                    patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
                ):
                    paused = build(state)
                    self.assertEqual(paused["status"], "requires_user_input")
                    self.assertEqual(paused["clarification"]["requestedPaths"], [addition])
                    self.assertIn(f"请求新增文件：{addition}", paused["clarification"]["questions"][0]["question"])
                    self.assertIn(addition, paused["clarification"]["reason"])
                    self.assertEqual(owner.call_count, 1)
                    still_paused = build({**state, **paused, "request": "为什么要批准修复范围？"})
                    self.assertEqual(still_paused["status"], "requires_user_input")
                    if outcome == "stale":
                        _write_workspace_file(workspace, addition)
                    result = build({**state, **paused, "request": "批准修复范围"})

                if outcome == "stale":
                    self.assertEqual(result["status"], "failed")
                    self.assertIn("新增目标已存在", result["error"])
                    self.assertEqual(owner.call_count, 1)
                elif outcome == "created":
                    self.assertEqual(result["status"], "completed", result.get("build_results"))
                    self.assertEqual(owner.call_count, 2)
                    self.assertEqual((Path(workspace) / addition).read_text(encoding="utf-8"), "class Admin {}")
                else:
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["build_results"][-1]["failure_category"], "repair_addition_missing")

    def test_native_build_without_internal_progress_executes_original_node(self) -> None:
        """可信入口没有业务失败快照时，Build 仍派发原计划任务。"""

        scope = {"type": "application", "targetId": "application"}
        task = {"id": "A", "owner": "backend", "status": "pending", "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/A.py"}]}
        calls: list[list[str]] = []

        def runner(**kwargs):
            """记录实际调度并生成授权文件。"""

            ids = [item["id"] for item in kwargs["tasks"]]
            calls.append(ids)
            for item in kwargs["tasks"]:
                _write_workspace_file(kwargs.get("workspace"), item["change_scope"][0]["path"])
            return [{"task_id": item_id, "owner": "backend", "status": "completed"} for item_id in ids]

        with tempfile.TemporaryDirectory() as workspace:
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"},
                "build_execution_scope": scope,
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["A"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, [task]),
                "tasks": [task], "active_run_id": "run-child", "active_thread_id": "thread-build",
            })
            context = NodeRecoveryContext(
                source_run_id="run-source", execution_run_id="run-child",
                thread_id="thread-build", target_node="build", checkpoint_id="entry-build",
                reentry_reason=WorkflowReentryReason.FAILURE_RETRY,
                entry_state={**entry, "active_run_id": "run-source"},
            )
            with (
                bind_recovery_runtime(context), bind_node_recovery(entry, "build"),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
            ):
                result = run_build_scheduler(entry)
            self.assertEqual(calls, [["A"]])
            self.assertEqual(result["build_summary"]["status"], "completed")

    def test_runner_failure_overwrites_upstream_authorization_message(self) -> None:
        """真实调度器在失败边界发布自己的错误，不能把权限提示遗留给收尾节点。"""
        task = {"id": "A", "owner": "backend", "status": "pending", "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/A.py"}]}
        with tempfile.TemporaryDirectory() as workspace:
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"},
                "message": "权限数据库初始化脚本执行失败，请检查本地 Bootstrap 日志。",
                "error": "", "build_execution_scope": {"type": "application", "targetId": "application"},
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["A"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, [task]), "tasks": [task],
            })
            with patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=RuntimeError("当前运行已停止")):
                result = run_build_scheduler(entry)
            self.assertEqual(result["status"], "failed")
            self.assertIn("当前运行已停止", result["error"])
            self.assertEqual(result["message"], result["error"])
            self.assertNotIn("权限数据库初始化", result["error"])

    def test_native_build_recovery_keeps_completed_task_and_retries_network_failure(self) -> None:
        """节点入口旧任务为 pending 时，可信 source 运行态仍阻止 A 重跑并派发 B。"""

        scope = {"type": "application", "targetId": "application"}
        tasks = [
            {"id": task_id, "owner": "backend", "status": "pending", "dependencies": [],
             "change_scope": [{"operation": "add", "path": f"Backend/app/{task_id}.py"}]}
            for task_id in ("A", "B")
        ]
        calls: list[list[str]] = []

        def runner(**kwargs):
            """记录执行器任务并为本轮成功写入实际工作区文件。"""

            ids = [task["id"] for task in kwargs["tasks"]]
            calls.append(ids)
            for task in kwargs["tasks"]:
                _write_workspace_file(kwargs.get("workspace"), task["change_scope"][0]["path"])
            return [{"task_id": task_id, "owner": "backend", "status": "completed"} for task_id in ids]

        with tempfile.TemporaryDirectory() as workspace:
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"},
                "build_execution_scope": scope,
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["A", "B"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, tasks),
                "tasks": tasks, "active_run_id": "run-child", "active_thread_id": "thread-build",
            })
            _, binding, errors = _bound_build_task_plan_for_build(entry)
            self.assertEqual(errors, [])
            formal_tasks = tasks_from_build_task_plan(entry["build_task_plan"])
            source = {
                **entry, **binding, "active_run_id": "run-source",
                "tasks": [{**formal_tasks[0], "status": "completed"}, {**formal_tasks[1], "status": "failed"}],
                "build_results": [
                    {"task_id": "A", "owner": "backend", "status": "completed"},
                    {"task_id": "B", "owner": "backend", "status": "failed", "failure_category": "network_error"},
                ],
            }
            context = NodeRecoveryContext(
                source_run_id="run-source", execution_run_id="run-child",
                thread_id="thread-build", target_node="build", checkpoint_id="entry-build",
                reentry_reason=WorkflowReentryReason.FAILURE_RETRY,
                entry_state={**entry, "active_run_id": "run-source"},
                internal_progress=source,
            )
            with (
                bind_recovery_runtime(context), bind_node_recovery(entry, "build"),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
            ):
                result = run_build_scheduler(entry)
            self.assertEqual(calls, [["B"]])
            self.assertEqual(result["build_summary"]["status"], "completed")
            self.assertEqual(result["build_summary"]["retry_task_ids"], ["B"])

    def test_disk_progress_activates_failure_retry_without_entry_flag(self) -> None:
        """磁盘来源经原节点恢复后应派发可重试的 B，入口 retry 标志无关。"""

        scope = {"type": "application", "targetId": "application"}
        tasks = [
            {"id": name, "owner": "backend", "status": "pending", "dependencies": [],
             "change_scope": [{"operation": "add", "path": f"Backend/app/{name}.py"}]}
            for name in ("A", "B")
        ]
        calls: list[list[str]] = []

        def runner(**kwargs):
            """记录恢复后实际派发，并生成任务授权的文件。"""

            ids = [task["id"] for task in kwargs["tasks"]]
            calls.append(ids)
            for task in kwargs["tasks"]:
                _write_workspace_file(kwargs.get("workspace"), task["change_scope"][0]["path"])
            return [{"task_id": name, "owner": "backend", "status": "completed"} for name in ids]

        with tempfile.TemporaryDirectory() as workspace:
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"},
                "build_execution_scope": scope,
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["A", "B"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, tasks),
                "tasks": tasks, "active_run_id": "run-child", "active_thread_id": "thread-build",
                "retry_failed_tasks": False,
            })
            _, binding, errors = _bound_build_task_plan_for_build(entry)
            self.assertEqual(errors, [])
            formal_tasks = tasks_from_build_task_plan(entry["build_task_plan"])
            progress = {
                **binding, "active_run_id": "run-source", "build_execution_scope": scope,
                "tasks": [{**formal_tasks[0], "status": "completed"},
                          {**formal_tasks[1], "status": "failed"}],
                "build_results": [
                    {"task_id": "A", "owner": "backend", "status": "completed"},
                    {"task_id": "B", "owner": "backend", "status": "failed", "failure_category": "network_error"},
                ],
            }
            write_build_execution_record(entry, {
                "execution_run_id": "run-source", "thread_id": "thread-build",
                "build_execution_scope": scope, **binding, "progress": progress,
                "progress_source_run_id": "run-source", "execution_stage": "batch_committed",
            })
            # 新重试只传源执行身份，进度从上述业务文件读取，不绑定 checkpoint 上下文。
            entry["retry_source_run_id"] = "run-source"
            entry["request"] = "只重试未完成任务"
            with (
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
            ):
                result = run_build_scheduler(entry)
            self.assertEqual(calls, [["B"]])
            self.assertEqual(result["build_summary"]["status"], "completed")

    def test_empty_dag_enters_post_dag_finalization(self) -> None:
        """没有业务任务的确认 DAG 仍必须进入 Post-DAG Finalization。"""

        plan = {
            "schema_version": "build-dag.v4",
            "status": "ready",
            "confirmation_status": "confirmed",
            "build_execution_scope": {},
            "task_registry": {},
            "task_graph": {"nodes": [], "validation": {"is_valid": True, "errors": []}},
        }
        with tempfile.TemporaryDirectory() as workspace:
            template_path = os.path.join(workspace, ".devagentstudio", "template-state.json")
            os.makedirs(os.path.dirname(template_path), exist_ok=True)
            with open(template_path, "w", encoding="utf-8") as handle:
                json.dump({
                    "schemaVersion": 3,
                    "templateRevision": "2026.10.16.1",
                    "requested": {}, "effective": {}, "installedArtifacts": {}, "managedContributions": {},
                }, handle)
            plan["template_context"] = template_context(load_template_state(workspace))
            plan_path = os.path.join(workspace, ".devagentstudio", "plans", "build-task-plan.json")
            os.makedirs(os.path.dirname(plan_path), exist_ok=True)
            with open(plan_path, "w", encoding="utf-8") as handle:
                json.dump(plan, handle)
            state = _ready_build_state(workspace, {"workspace": workspace, "project_plan": {"version": "1.0.0"}, "build_task_plan": plan})
            with patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, ["scheduler:route_projection_applied"], None)) as finalize:
                result = run_build_scheduler(state)

        self.assertEqual(result["build_summary"]["status"], "completed")
        finalize.assert_called_once()

    def test_route_projection_runs_for_application_and_page_scopes(self) -> None:
        """application 与 page 成功收尾时仍以完整 ProductPlan 投影路由。"""

        pages = [
            {"pageId": "orders", "name": "订单"},
            {"pageId": "users", "name": "用户"},
        ]
        for scope in (
            {"type": "application", "targetId": "application"},
            {"type": "page", "targetId": "orders"},
        ):
            with self.subTest(scope=scope["type"]), tempfile.TemporaryDirectory() as workspace:
                plan = {
                    "schema_version": "build-dag.v4",
                    "status": "ready",
                    "confirmation_status": "confirmed",
                    "build_execution_scope": scope,
                    "task_registry": {},
                    "task_graph": {"nodes": [], "validation": {"is_valid": True, "errors": []}},
                }
                route_result = {
                    "status": "applied",
                    "requestedPageIds": ["orders", "users"],
                    "appliedPageIds": [],
                    "skippedPageIds": ["orders", "users"],
                }
                with (
                    patch("app.graph.subgraphs.build.apply_template_route_projection", return_value=route_result) as projection,
                    patch("app.graph.subgraphs.build.apply_platform_projections", return_value={"status": "applied", "files": []}),
                    patch("app.graph.subgraphs.build.verify_authorization_edd", return_value=[]),
                ):
                    result = run_build_scheduler(
                        _ready_build_state(
                            workspace,
                            {
                                "workspace": workspace,
                                "product_plan": {"pages": pages},
                                "project_plan": {"version": "1.0.0"},
                                "build_execution_scope": scope,
                                "build_task_plan": plan,
                                "timeline": [],
                            },
                        )
                    )

                self.assertEqual(result["status"], "completed")
                self.assertEqual(projection.call_args.args[1]["pages"], pages)
                self.assertIn("scheduler:route_projection_applied", result["build_events"])

    def test_route_projection_skips_endpoint_and_data_source_scopes(self) -> None:
        """endpoint 与 data_source 成功收尾跳过路由但继续平台投影和 EDD。"""

        for scope in (
            {"type": "endpoint", "apiContractId": "orders", "targetId": "list"},
            {"type": "data_source", "targetId": "orders"},
        ):
            with self.subTest(scope=scope["type"]), tempfile.TemporaryDirectory() as workspace:
                plan = {
                    "schema_version": "build-dag.v4",
                    "status": "ready",
                    "confirmation_status": "confirmed",
                    "build_execution_scope": scope,
                    "task_registry": {},
                    "task_graph": {"nodes": [], "validation": {"is_valid": True, "errors": []}},
                }
                with (
                    patch("app.graph.subgraphs.build.apply_template_route_projection") as projection,
                    patch("app.graph.subgraphs.build.apply_platform_projections", return_value={"status": "applied", "files": []}) as platform_projection,
                    patch("app.graph.subgraphs.build.verify_authorization_edd", return_value=[]) as edd,
                ):
                    result = run_build_scheduler(
                        _ready_build_state(
                            workspace,
                            {
                                "workspace": workspace,
                                "product_plan": {"pages": [{"pageId": "orders", "name": "订单"}]},
                                "project_plan": {"version": "1.0.0"},
                                "build_execution_scope": scope,
                                "build_task_plan": plan,
                                "timeline": [],
                            },
                        )
                    )

                self.assertEqual(result["status"], "completed")
                projection.assert_not_called()
                platform_projection.assert_called_once()
                edd.assert_called_once()
                self.assertEqual(result["route_projection_evidence"], {})
                self.assertIn("scheduler:route_projection_skipped_no_route_impact", result["build_events"])

    def test_build_debug_rerun_reuses_all_completed_tasks(self) -> None:
        """从 Build 调试重跑时复用当前 DAG 中全部已完成任务。"""

        dispatched_task_ids: list[str] = []
        tasks = [
            {
                "id": "backend:bootstrap::bootstrap",
                "unit_id": "backend:bootstrap",
                "owner": "backend",
                "task_type": "backend.code",
                "status": "pending",
                "dependencies": [],
                "change_scope": [
                    {"operation": "modify", "path": "backend/pom.xml"}
                ],
            },
            {
                "id": "backend:endpoint:orders:list::controller",
                "unit_id": "backend:endpoint:orders:list",
                "owner": "backend",
                "task_type": "backend.code",
                "status": "pending",
                "dependencies": ["backend:bootstrap::bootstrap"],
                "change_scope": [
                    {"operation": "add", "path": "backend/src/OrdersController.java"}
                ],
            },
            {
                "id": "backend:endpoint:orders:list::verify",
                "unit_id": "backend:endpoint:orders:list",
                "owner": "backend",
                "task_type": "backend.verify",
                "status": "pending",
                "dependencies": ["backend:endpoint:orders:list::controller"],
                "change_scope": [
                    {"operation": "modify", "path": "backend/src/OrdersController.java"}
                ],
            },
        ]

        def backend_runner(**kwargs):
            results = []
            for task in kwargs["tasks"]:
                dispatched_task_ids.append(task["id"])
                if task["unit_id"] == "backend:bootstrap":
                    results.append(
                        {
                            "task_id": task["id"],
                            "owner": "backend",
                            "status": "already_satisfied",
                            "summary": "依赖检测已完成，当前环境无需修改。",
                        }
                    )
                    continue
                _write_workspace_file(
                    kwargs.get("workspace"),
                    "backend/src/OrdersController.java",
                )
                results.append(
                    {
                        "task_id": task["id"],
                        "owner": "backend",
                        "status": "completed",
                        "summary": "接口实现已完成。",
                    }
                )
            return results

        with tempfile.TemporaryDirectory() as workspace:
            pom_path = os.path.join(workspace, "backend", "pom.xml")
            os.makedirs(os.path.dirname(pom_path), exist_ok=True)
            with open(pom_path, "w", encoding="utf-8") as handle:
                handle.write("<project />\n")
            initial_state = _ready_build_state(
                workspace,
                {
                    "workspace": workspace,
                    "project_plan": {"version": "1.0.0"},
                    "build_execution_scope": {
                        "type": "endpoint",
                        "apiContractId": "orders",
                        "targetId": "list",
                    },
                    "build_task_plan": replace_build_task_plan_tasks(
                        {
                            "schema_version": "build-dag.v4",
                            "build_units": {
                                "backend:bootstrap": {
                                    "id": "backend:bootstrap",
                                    "kind": "backend",
                                },
                                "backend:endpoint:orders:list": {
                                    "id": "backend:endpoint:orders:list",
                                    "kind": "backend",
                                },
                            },
                            "unit_graph": {
                                "nodes": [
                                    "backend:bootstrap",
                                    "backend:endpoint:orders:list",
                                ],
                                "edges": [
                                    {
                                        "from": "backend:bootstrap",
                                        "to": "backend:endpoint:orders:list",
                                        "type": "depends_on",
                                    }
                                ],
                            },
                        },
                        tasks,
                    ),
                    "timeline": [],
                },
            )
            with patch(
                "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                side_effect=backend_runner,
            ):
                first = run_build_scheduler(initial_state)
                first_dispatches = list(dispatched_task_ids)
                dispatched_task_ids.clear()
                second = run_build_scheduler(
                    {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "product_plan": {"pages": []},
                        "build_execution_scope": {
                            "type": "endpoint",
                            "apiContractId": "orders",
                            "targetId": "list",
                        },
                        "timeline": [],
                    }
                )

            plan_path = os.path.join(
                workspace, ".devagentstudio", "plans", "build-task-plan.json"
            )
            with open(plan_path, encoding="utf-8") as handle:
                persisted = json.load(handle)

        self.assertEqual(
            first_dispatches,
            [
                "backend:bootstrap::bootstrap",
                "backend:endpoint:orders:list::controller",
                "backend:endpoint:orders:list::verify",
            ],
        )
        self.assertEqual(dispatched_task_ids, [])
        self.assertEqual(first["build_summary"]["status"], "completed")
        self.assertEqual(second["build_summary"]["status"], "completed")
        self.assertEqual(second["build_execution_slice"]["summary"]["reused"], 3)
        self.assertEqual(
            persisted["task_registry"][
                "backend:endpoint:orders:list::controller"
            ]["status"],
            "completed",
        )


    def test_platform_projection_does_not_run_when_page_task_failed(self) -> None:
        """任一页面任务失败时，平台不得提前写入路由或资源文件。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = self._platform_projection_plan(workspace)
            failed_task = {**plan["tasks"][0], "status": "failed"}
            plan["tasks"] = [failed_task]
            plan["task_registry"] = {"page-orders": failed_task}
            with patch("app.graph.subgraphs.build.apply_platform_projections") as projection:
                result = run_build_scheduler(
                    _ready_build_state(
                        workspace,
                        {
                            "workspace": workspace,
                            "project_plan": {"version": "1.0.0"},
                            "build_task_plan": plan,
                            "tasks": [failed_task],
                            "build_results": [{"task_id": "page-orders", "owner": "frontend", "status": "failed"}],
                            "timeline": [],
                        },
                    )
                )

        self.assertEqual(result["status"], "failed")
        projection.assert_not_called()
        self.assertEqual(result["platform_projection_evidence"], {})

    def test_route_projection_skips_missing_page_file(self) -> None:
        """页面任务未落盘时，模板应返回 skipped 而非将 Route Projection 视为异常。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = self._platform_projection_plan(workspace)
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                return_value=[{"task_id": "page-orders", "owner": "frontend", "status": "completed"}],
            ):
                result = run_build_scheduler(
                    _ready_build_state(
                        workspace,
                        {
                            "workspace": workspace,
                            "project_plan": {"version": "1.0.0"},
                            "build_task_plan": plan,
                            "tasks": plan["tasks"],
                            "timeline": [],
                        },
                    )
                )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["route_projection_evidence"]["skippedPageIds"], ["orders"])
        self.assertIn("scheduler:route_projection_applied", result["build_events"])

    def test_platform_projection_runs_after_page_task_and_stays_out_of_agent_changes(self) -> None:
        """真实页面生成后才写入 routes，平台差异不能混入 Agent change set。"""

        def write_page_runner(**kwargs):
            """模拟页面 Agent 先完成业务页面，再返回成功结果。"""

            _write_workspace_file(kwargs.get("workspace"), "frontend/src/pages/Orders/index.tsx")
            return [{"task_id": "page-orders", "owner": "frontend", "status": "completed"}]

        with tempfile.TemporaryDirectory() as workspace:
            plan = self._platform_projection_plan(workspace)
            with (
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=write_page_runner,
                ),
                patch(
                    "app.services.builtin_authorization_bootstrap.ensure_builtin_build_projection",
                    side_effect=ValueError("Builtin 受管文件摘要、DDL 或投影收据已漂移"),
                ) as builtin_projection,
            ):
                result = run_build_scheduler(
                    _ready_build_state(
                        workspace,
                        {
                            "workspace": workspace,
                            "project_plan": {"version": "1.0.0"},
                            "build_task_plan": plan,
                            "tasks": plan["tasks"],
                            "timeline": [],
                        },
                    )
                )

        builtin_projection.assert_not_called()
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["platform_projection_evidence"]["status"], "applied")
        self.assertIn("scheduler:platform_projection_applied", result["build_events"])
        self.assertIn("scheduler:authorization_edd_passed", result["build_events"])
        self.assertNotIn("authorization_warnings", result["build_summary"])
        self.assertNotIn(
            "frontend/src/constants/routes.tsx",
            [item["path"] for item in result["code_changes"]["files"]],
        )

    def test_authorization_warnings_preserve_build_completion_and_reach_workflow_detail(self) -> None:
        """任务接入、共享投影和 EDD 告警均保留证据，业务任务照常完成。"""

        def write_page(**kwargs):
            """生成一个可读但尚未接入 Permission 的业务页面。"""

            _write_workspace_file(kwargs["workspace"], "frontend/src/pages/Orders/index.tsx")
            return [{"task_id": "page-orders", "status": "completed"}]

        for projection_fails in (False, True):
            with self.subTest(projection_fails=projection_fails), tempfile.TemporaryDirectory() as workspace:
                plan = self._platform_projection_plan(workspace)
                task = plan["task_registry"]["page-orders"]
                task.update(
                    unit_id="page:orders",
                    source_refs={"authorization": {"actions": [
                        {"actionId": "approve", "resourceKey": "orders_approve"},
                    ]}},
                )
                unit = plan["build_units"].pop("application:root")
                plan["build_units"]["page:orders"] = {**unit, "id": "page:orders", "kind": "page"}
                plan["unit_graph"]["nodes"] = ["page:orders"]
                state = _ready_build_state(workspace, {
                    "workspace": workspace,
                    "project_plan": {"version": "1.0.0"},
                    "build_task_plan": plan,
                })
                with (
                    patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=write_page),
                    patch(
                        "app.graph.subgraphs.build.apply_platform_projections",
                        side_effect=PlatformProjectionError("token=test-secret") if projection_fails else None,
                        return_value={"status": "applied", "files": []},
                    ),
                    patch("app.graph.subgraphs.build.verify_authorization_edd", return_value=["EDD 缺少接入证据"]),
                    patch("app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent") as repair,
                ):
                    result = run_build_scheduler(state)

                repair.assert_not_called()
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["build_summary"]["status"], "completed")
                task_result = result["build_results"][0]
                self.assertEqual(task_result["status"], "completed")
                self.assertEqual(task_result["acceptance_evidence"][0]["status"], "warning")
                self.assertIn("Permission", task_result["authorization_warnings"][0])
                evidence = result["platform_projection_evidence"]
                self.assertIn("EDD 缺少接入证据", evidence["warnings"][-1])
                self.assertIn("scheduler:authorization_edd_warning", result["build_events"])
                self.assertNotIn("scheduler:authorization_edd_passed", result["build_events"])
                self.assertEqual("scheduler:platform_projection_applied" in result["build_events"], not projection_fails)
                self.assertEqual(evidence["status"], "warning" if projection_fails else "applied")
                if projection_fails:
                    self.assertIn("scheduler:authorization_projection_warning", result["build_events"])
                    self.assertIn("部分文件可能已写入", evidence["warnings"][0])
                    self.assertNotIn("test-secret", str(evidence))
                    self.assertEqual(evidence["files"], [])
                detail = _workflow_node_detail("build", result)
                self.assertIn("Build 已完成，部分权限事项待检查。", detail["message"])
                self.assertIn("EDD 缺少接入证据", detail["message"])

    def test_route_projection_failure_still_blocks_build(self) -> None:
        """路由投影失败仍阻断收尾，跳过之后的权限投影和 EDD。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = self._platform_projection_plan(workspace)
            state = _ready_build_state(workspace, {
                "workspace": workspace,
                "project_plan": {"version": "1.0.0"},
                "build_task_plan": plan,
            })
            with (
                patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", return_value=[
                    {"task_id": "page-orders", "status": "completed"},
                ]),
                patch(
                    "app.graph.subgraphs.build.apply_template_route_projection",
                    side_effect=TemplateRouteProjectorError("模板路由不可用"),
                ),
                patch("app.graph.subgraphs.build.apply_platform_projections") as projection,
                patch("app.graph.subgraphs.build.verify_authorization_edd") as edd,
            ):
                result = run_build_scheduler(state)

        projection.assert_not_called()
        edd.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["build_results"][0]["status"], "completed")
        self.assertIn("Route Projection Finalization", result["build_summary"]["finalization_error"])

    def _platform_projection_plan(self, workspace: str) -> dict:
        """构造含单个页面任务的 v4 计划与最小无权限模板。"""

        state = {
            "schemaVersion": 3,
            "templateRevision": "2026.10.16.1",
            "requested": {},
            "effective": {},
            "installedArtifacts": {}, "managedContributions": {},
        }
        _write_workspace_file(workspace, ".devagentstudio/template-state.json")
        with open(os.path.join(workspace, ".devagentstudio/template-state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        routes = os.path.join(workspace, "frontend/src/constants/routes.tsx")
        os.makedirs(os.path.dirname(routes), exist_ok=True)
        with open(routes, "w", encoding="utf-8") as handle:
            handle.write(
                "// DEVAGENTSTUDIO_BUSINESS_ROUTE_IMPORTS_START\n"
                "// DEVAGENTSTUDIO_BUSINESS_ROUTE_IMPORTS_END\n"
                "export const PAGE_ROUTES = [\n"
                "// DEVAGENTSTUDIO_BUSINESS_ROUTES_START\n"
                "// DEVAGENTSTUDIO_BUSINESS_ROUTES_END\n];\n"
            )
        task = {
            "id": "page-orders",
            "owner": "frontend",
            "unit_id": "application:root",
            "task_type": "frontend.code",
            "status": "pending",
            "dependencies": [],
            "change_scope": [{"operation": "add", "path": "frontend/src/pages/Orders/index.tsx"}],
            "allowed_paths": ["frontend/src/pages/Orders/index.tsx"],
            "target_files": ["frontend/src/pages/Orders/index.tsx"],
            "deliverables": [{"id": "page:orders", "kind": "frontend.page", "target_id": "orders", "paths": ["frontend/src/pages/Orders/index.tsx"], "provides": ["orders.render"]}],
        }
        return {
            "schema_version": "build-dag.v4",
            "template_context": template_context(state),
            "status": "ready",
            "confirmation_status": "confirmed",
            "confirmed_at": "2026-09-07T00:00:00+00:00",
            "build_execution_scope": {},
            "tasks": [task],
            "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["page-orders"]}},
            "unit_graph": {"nodes": ["application:root"], "edges": []},
            "task_registry": {"page-orders": task},
            "task_graph": {"nodes": ["page-orders"], "topological_order": ["page-orders"], "validation": {"is_valid": True, "errors": []}},
        }
    def test_backend_workspace_snapshot_loads_from_inspection_artifact(self) -> None:
        """Build 应通过独立快照路径读取 WorkspaceSnapshot，而不是读取任务计划。"""

        snapshot = {"high_value_files": [{"path": "backend/pom.xml"}]}
        with tempfile.TemporaryDirectory() as workspace:
            snapshot_path = os.path.join(workspace, "workspace-snapshot.json")
            with open(snapshot_path, "w", encoding="utf-8") as handle:
                json.dump(snapshot, handle)

            loaded = _workspace_snapshot_from_state(
                {
                    "workspace_snapshot_path": snapshot_path,
                    "build_task_plan": {
                        "workspace_analysis": {"inspected_directories": ["wrong"]}
                    },
                }
            )

        self.assertEqual(loaded, snapshot)

    def test_build_gate_does_not_repeat_dag_semantic_validation(self) -> None:
        """已确认 DAG 的 owner 语义只由步骤 6 校验，Build 入口不重复判定。"""

        check = {
            "kind": "frontend.api_contract",
            "target_paths": [],
            "expected": {
                "endpoints": [
                    {
                        "api_contract_id": "role_api",
                        "endpoint_id": "role_api.list",
                    }
                ]
            },
        }
        tasks = [
            {
                "id": "home-api",
                "owner": "frontend",
                "target_files": ["frontend/src/apis/homeApi.ts"],
                "business_acceptance_checks": [check],
            },
            {
                "id": "role-api",
                "owner": "frontend",
                "target_files": ["frontend/src/apis/roleApi.ts"],
                "business_acceptance_checks": [check],
            },
        ]
        plan = {
            "schema_version": "build-dag.v4",
            "status": "ready",
            "confirmation_status": "confirmed",
            "build_execution_scope": {},
            "task_registry": {task["id"]: task for task in tasks},
            "task_graph": {
                "nodes": [task["id"] for task in tasks],
                "topological_order": [task["id"] for task in tasks],
                "validation": {"is_valid": True, "errors": []},
            },
        }

        with tempfile.TemporaryDirectory() as workspace:
            _ready_build_state(workspace, {"build_task_plan": plan})
            _, errors = _latest_build_task_plan_for_build({"workspace": workspace})

        self.assertEqual(errors, [])

    def test_build_run_binds_immutable_plan_copy_and_rejects_source_drift(self) -> None:
        """Build Run 必须持续使用首次绑定的副本，规划文件变化后不得继续派发任务。"""

        plan = {
            "schema_version": "build-dag.v4",
            "status": "ready",
            "confirmation_status": "confirmed",
            "build_execution_scope": {},
            "task_registry": {},
            "task_graph": {"nodes": [], "validation": {"is_valid": True, "errors": []}},
        }
        with tempfile.TemporaryDirectory() as workspace:
            state = _ready_build_state(workspace, {"workspace": workspace, "build_task_plan": plan})
            snapshot, binding, errors = _bound_build_task_plan_for_build(state)
            self.assertEqual(errors, [])
            self.assertTrue(os.path.isfile(binding["build_run_plan_path"]))
            self.assertEqual(snapshot, state["build_task_plan"])

            changed_plan = {**plan, "task_registry": {"page:changed": {
                "id": "page:changed", "owner": "page", "description": "实际新增的页面实现要求",
            }}}
            _ready_build_state(workspace, {"workspace": workspace, "build_task_plan": changed_plan})
            _snapshot, _next_binding, drift_errors = _bound_build_task_plan_for_build(
                {**state, **binding}
            )
            dispatch_drift_errors = _build_run_plan_drift_errors({**state, **binding})
            # 查看旧执行只读取自己的已绑定计划，不能把最新计划的变化作为入口错误。
            with patch("app.graph.subgraphs.build._latest_build_task_plan_for_build",
                       side_effect=AssertionError("只读展示不校验当前正式计划")):
                displayed, displayed_binding, display_errors = _bound_build_task_plan_for_build(
                    {**state, **binding}, validate_current_plan=False
                )
            self.assertEqual(display_errors, [])
            self.assertEqual(displayed, snapshot)
            self.assertEqual(displayed_binding, binding)

            # 只读路径仍拒绝损坏副本，不能用最新计划替代原执行合同。
            Path(binding["build_run_plan_path"]).write_text("{}", encoding="utf-8")
            _, _, corrupt_errors = _bound_build_task_plan_for_build(
                {**state, **binding}, validate_current_plan=False
            )
            self.assertIn("副本摘要不匹配", "；".join(corrupt_errors))

        self.assertIn("已变化", "；".join(drift_errors))
        self.assertIn("已变化", "；".join(dispatch_drift_errors))

    def test_backend_and_page_owners_execute_in_parallel_with_isolated_changes(self) -> None:
        """同批 backend/page 必须并发执行，并只认领各自授权文件。"""

        barrier = threading.Barrier(2)
        runner_inputs: dict[str, dict] = {}
        tasks = [
            {
                "id": "api",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/api.py"}],
            },
            {
                "id": "page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            },
        ]

        def complete_runner(**kwargs):
            runner_inputs[str(kwargs["tasks"][0]["owner"])] = kwargs
            barrier.wait(timeout=3)
            for task in kwargs["tasks"]:
                path = str(task["change_scope"][0]["path"])
                _write_workspace_file(kwargs.get("workspace"), path)
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=complete_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=complete_runner,
                ),
            ):
                results, change_sets = _execute_ready_tasks(
                    {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": {"schema_version": "build-dag.v4"},
                        "workspace_snapshot": {
                            "high_value_files": [{"path": "backend/pom.xml"}]
                        },
                    },
                    tasks,
                )

        results_by_id = {result["task_id"]: result for result in results}
        self.assertEqual(results_by_id["api"]["status"], "completed")
        self.assertEqual(results_by_id["page"]["status"], "completed")
        self.assertEqual(results_by_id["api"]["changed_files"], ["Backend/app/api.py"])
        self.assertEqual(results_by_id["page"]["changed_files"], ["Frontend/src/Page.tsx"])
        self.assertEqual(len(change_sets), 2)
        self.assertEqual(
            runner_inputs["backend"]["workspace_snapshot"]["high_value_files"],
            [{"path": "backend/pom.xml"}],
        )
        self.assertNotIn("workspace_snapshot", runner_inputs["frontend"])

    def test_parallel_task_scope_violation_only_fails_the_writing_agent(self) -> None:
        """并行任务共享工作区时，后端越界写入不得污染前端任务验收。"""

        started = threading.Barrier(2)
        backend_written = threading.Event()
        frontend_written = threading.Event()
        tasks = [
            {
                "id": "backend-bootstrap",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [
                    {"operation": "add", "path": "backend/pom.xml"}
                ],
            },
            {
                "id": "frontend-api",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [
                    {"operation": "add", "path": "frontend/src/apis/roleApi.ts"}
                ],
            },
        ]

        def backend_runner(**kwargs):
            started.wait(timeout=3)
            workspace = kwargs.get("workspace")
            _write_workspace_file(workspace, "backend/pom.xml")
            unauthorized = "backend/src/main/java/example/MyBatisPlusConfig.java"
            _write_workspace_file(workspace, unauthorized)
            kwargs["on_tool_activity"](
                {
                    "callId": "backend-write-config",
                    "tool": "write_file",
                    "category": "write",
                    "status": "completed",
                    "path": f"/{unauthorized}",
                }
            )
            backend_written.set()
            self.assertTrue(frontend_written.wait(timeout=3))
            return [
                {
                    "task_id": "backend-bootstrap",
                    "owner": "backend",
                    "status": "completed",
                }
            ]

        def frontend_runner(**kwargs):
            started.wait(timeout=3)
            self.assertTrue(backend_written.wait(timeout=3))
            _write_workspace_file(
                kwargs.get("workspace"),
                "frontend/src/apis/roleApi.ts",
            )
            frontend_written.set()
            return [
                {
                    "task_id": "frontend-api",
                    "owner": "frontend",
                    "status": "completed",
                }
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=backend_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=frontend_runner,
                ),
            ):
                results, _ = _execute_ready_tasks(
                    {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": {"schema_version": "build-dag.v4"},
                    },
                    tasks,
                )

        results_by_id = {result["task_id"]: result for result in results}
        self.assertEqual(results_by_id["backend-bootstrap"]["status"], "completed")
        self.assertEqual(
            results_by_id["backend-bootstrap"]["acceptance_status"],
            {"engineering": "skipped", "business": "skipped"},
        )
        self.assertEqual(results_by_id["frontend-api"]["status"], "completed")
        self.assertEqual(
            results_by_id["frontend-api"]["changed_files"],
            ["frontend/src/apis/roleApi.ts"],
        )
        self.assertEqual(
            results_by_id["frontend-api"]["acceptance_status"],
            {"engineering": "skipped", "business": "skipped"},
        )

    def test_business_acceptance_is_skipped_by_default(self) -> None:
        """默认关闭业务自检时跳过非接口任务，并记录可展示的跳过状态。"""

        task = {
            "id": "frontend-page",
            "business_acceptance_checks": [
                {"id": "business-page", "kind": "frontend.page_endpoint_usage"}
            ],
        }
        result = {
            "task_id": "frontend-page",
            "status": "completed",
            "acceptance_status": {"engineering": "passed"},
        }
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "app.graph.subgraphs.build.verify_business_acceptance"
            ) as business_verifier,
        ):
            verified = _verify_business_results(
                {"project_plan": {}},
                [task],
                [result],
                workspace_root=None,
            )

        business_verifier.assert_not_called()
        self.assertEqual(verified[0]["status"], "completed")
        self.assertEqual(verified[0]["acceptance_status"]["business"], "skipped")
        self.assertEqual(
            verified[0]["business_acceptance_evidence"][0]["status"],
            "skipped",
        )

    def test_business_acceptance_runs_without_engineering_verification(self) -> None:
        """跳过工程验收后仍须独立执行业务验收并保留业务失败证据。"""

        task = {
            "id": "frontend-api",
            "owner": "frontend",
            "status": "pending",
            "dependencies": [],
            "change_scope": [
                {"operation": "add", "path": "frontend/src/apis/roleApi.ts"}
            ],
        }

        def frontend_runner(**kwargs):
            _write_workspace_file(
                kwargs.get("workspace"),
                "frontend/src/apis/roleApi.ts",
            )
            unauthorized = "frontend/src/apis/extraApi.ts"
            _write_workspace_file(kwargs.get("workspace"), unauthorized)
            kwargs["on_tool_activity"](
                {
                    "callId": "frontend-write-extra",
                    "tool": "write_file",
                    "category": "write",
                    "status": "completed",
                    "path": f"/{unauthorized}",
                }
            )
            return [
                {
                    "task_id": "frontend-api",
                    "owner": "frontend",
                    "status": "completed",
                }
            ]

        business_result = {
            "status": "failed",
            "business_acceptance_evidence": [
                {
                    "check_id": "business-api",
                    "kind": "frontend.api_contract",
                    "status": "failed",
                    "evidence": "API 契约不匹配。",
                }
            ],
            "business_acceptance_summary": {
                "total": 1,
                "passed": 0,
                "failed": 1,
                "blocked": 0,
                "duration_ms_total": 1,
                "duration_ms_avg": 1,
                "by_kind": {},
            },
        }
        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch.dict(
                    os.environ,
                    {"DEVAGENTSTUDIO_DAG_BUSINESS_SELF_CHECK_ENABLED": "true"},
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=frontend_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.verify_business_acceptance",
                    return_value=business_result,
                ) as business_verifier,
            ):
                results, _ = _execute_ready_tasks(
                    {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": {"schema_version": "build-dag.v4"},
                    },
                    [task],
                )

        result = results[0]
        business_verifier.assert_called_once()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            result["acceptance_status"],
            {"engineering": "skipped", "business": "failed"},
        )
        self.assertIn("业务验收未通过", result["failure_reason"])
        self.assertIn("API 契约不匹配", result["failure_reason"])
        self.assertNotIn("acceptance_evidence", result)
        self.assertTrue(result["business_acceptance_evidence"])

    def test_file_changes_are_attributed_to_each_task_scope(self) -> None:
        """同 owner 批次的实际变更只能记到授权路径命中的任务。"""

        results = attribute_task_file_changes(
            results=[
                {"task_id": "page-a", "status": "completed"},
                {"task_id": "page-b", "status": "completed"},
            ],
            code_change_set={
                "files": [
                    {"path": "Frontend/src/PageA.tsx", "changeType": "modified"}
                ]
            },
            tasks=[
                {"id": "page-a", "allowed_paths": ["Frontend/src/PageA.tsx"]},
                {"id": "page-b", "allowed_paths": ["Frontend/src/PageB.tsx"]},
            ],
        )

        self.assertEqual(results[0]["changed_files"], ["Frontend/src/PageA.tsx"])
        self.assertEqual(results[0]["status"], "completed")
        self.assertEqual(results[1]["status"], "completed")
        self.assertEqual(results[1]["changed_files"], [])

    def test_build_owner_execution_skips_engineering_verification(self) -> None:
        """代码生成完成后只归属真实差异，不再执行逐项工程验收。"""

        task = {
            "id": "page",
            "owner": "frontend",
            "status": "pending",
            "dependencies": [],
            "change_scope": [
                {"operation": "add", "path": "Frontend/src/Page.tsx"}
            ],
            "acceptance_checks": [
                {
                    "id": "page-file",
                    "kind": "file_operation",
                    "path": "Frontend/src/Page.tsx",
                }
            ],
        }

        def complete_runner(**kwargs):
            workspace = kwargs.get("workspace")
            _write_workspace_file(workspace, "Frontend/src/Page.tsx")
            # Maven/编译工具产生的 target 文件不属于任务 scope，但不应再阻断任务完成。
            _write_workspace_file(
                workspace,
                "backend/target/classes/application.yml",
            )
            return [{"task_id": "page", "owner": "frontend", "status": "completed"}]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                side_effect=complete_runner,
            ):
                results, _ = _execute_ready_tasks(
                    {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": {"schema_version": "build-dag.v4"},
                    },
                    [task],
                )

        self.assertEqual(results[0]["status"], "completed")
        self.assertEqual(results[0]["changed_files"], ["Frontend/src/Page.tsx"])
        self.assertEqual(
            results[0]["acceptance_status"],
            {"engineering": "skipped", "business": "skipped"},
        )

    def test_build_scheduler_runs_dependency_order_until_complete(self) -> None:
        runner_skill_sets: list[list[str] | None] = []
        tasks = [
            {
                "id": "api",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/api.py"}],
            },
            {
                "id": "page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["api"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            },
        ]

        def data_runner(**kwargs):
            runner_skill_sets.append(kwargs.get("selected_skill_names"))
            _write_workspace_file(kwargs.get("workspace"), "Backend/app/api.py")
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        def frontend_runner(**kwargs):
            runner_skill_sets.append(kwargs.get("selected_skill_names"))
            _write_workspace_file(kwargs.get("workspace"), "Frontend/src/Page.tsx")
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=data_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=frontend_runner,
                ),
            ):
                result = build(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": ["api", "page"],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                        "selected_skill_names": ["workflow-skill"],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertEqual(result["build_summary"]["completed"], 2)
        self.assertEqual([task["status"] for task in result["tasks"]], ["completed", "completed"])
        self.assertIn("scheduler:dispatch:api", result["build_events"])
        self.assertIn("scheduler:dispatch:page", result["build_events"])
        self.assertEqual(runner_skill_sets, [["workflow-skill"], ["workflow-skill"]])

    def test_explicit_build_resume_restarts_formal_tasks(self) -> None:
        """主动停止后从 Build 节点重新进入，应重新派发正式任务及下游。"""

        calls: list[list[str]] = []
        tasks = [
            {
                "id": "api",
                "owner": "backend",
                "status": "failed",
                "failure_category": "runner_crash",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/api.py"}],
            },
            {
                "id": "page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["api"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            },
        ]
        initial_results = [
            {
                "task_id": "api",
                "owner": "backend",
                "status": "failed",
                "failure_category": "runner_crash",
            }
        ]

        def complete_runner(**kwargs):
            calls.append([str(task["id"]) for task in kwargs["tasks"]])
            for task in kwargs["tasks"]:
                change = task.get("change_scope", [{}])[0]
                _write_workspace_file(kwargs.get("workspace"), str(change.get("path") or ""))
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=complete_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=complete_runner,
                ),
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": ["api", "page"],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "build_results": initial_results,
                        # 旧快照可能残留修复计划；显式重试不能把它重新派发。
                        "repair_task_plan": {
                            "decision": "repair",
                            "tasks": [
                                {
                                    "id": "stale-repair",
                                    "owner": "backend",
                                    "status": "pending",
                                    "dependencies": [],
                                }
                            ],
                        },
                        "resume_from": "build",
                        "timeline": [],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertFalse(result["retry_failed_tasks"])
        self.assertEqual(calls, [["api"], ["page"]])
        self.assertIn("scheduler:dispatch:api", result["build_events"])
        self.assertEqual([task["status"] for task in result["tasks"]], ["completed", "completed"])

    def test_explicit_retry_resets_protocol_failure_and_releases_downstream(self) -> None:
        """结果缺失的协议失败可重试，并在成功后继续执行其下游任务。"""

        calls: list[list[str]] = []
        tasks = [
            {
                "id": "api",
                "owner": "backend",
                "status": "failed",
                "failure_category": "runner_protocol_error",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/api.py"}],
            },
            {
                "id": "page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["api"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            },
        ]
        initial_results = [
            {
                "task_id": "api",
                "owner": "backend",
                "status": "failed",
                "failure_category": "runner_protocol_error",
            }
        ]

        def complete_runner(**kwargs):
            calls.append([str(task["id"]) for task in kwargs["tasks"]])
            for task in kwargs["tasks"]:
                change = task.get("change_scope", [{}])[0]
                _write_workspace_file(kwargs.get("workspace"), str(change.get("path") or ""))
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=complete_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=complete_runner,
                ),
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": ["api", "page"],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "build_results": initial_results,
                        # 旧快照可能残留修复计划；显式重试不能把它重新派发。
                        "repair_task_plan": {
                            "decision": "repair",
                            "tasks": [
                                {
                                    "id": "stale-repair",
                                    "owner": "backend",
                                    "status": "pending",
                                    "dependencies": [],
                                }
                            ],
                        },
                        "retry_failed_tasks": True,
                        "timeline": [],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertEqual(result["build_summary"]["retry_task_ids"], ["api"])
        self.assertEqual(calls, [["api"], ["page"]])
        self.assertIn("scheduler:retry:api", result["build_events"])
        self.assertEqual([task["status"] for task in result["tasks"]], ["completed", "completed"])
    def test_explicit_retry_reports_when_no_task_is_retryable(self) -> None:
        """没有 retry 分类候选时应返回明确提示，而不是静默重跑或伪造成功。"""

        tasks = [
            {
                "id": "contract-task",
                "owner": "backend",
                "status": "failed",
                "failure_category": "business_acceptance_blocked",
                "dependencies": [],
            }
        ]
        with tempfile.TemporaryDirectory() as workspace:
            result = run_build_scheduler(
                _ready_build_state(workspace, {
                    "workspace": workspace,
                    "project_plan": {"version": "1.0.0"},
                    "build_task_plan": replace_build_task_plan_tasks(
                        {
                            "schema_version": "build-dag.v4",
                            "build_units": {
                                "application:root": {
                                    "id": "application:root",
                                    "kind": "application",
                                    "task_ids": ["contract-task"],
                                }
                            },
                            "unit_graph": {"nodes": ["application:root"], "edges": []},
                        },
                        tasks,
                    ),
                    "build_results": [
                        {
                            "task_id": "contract-task",
                            "owner": "backend",
                            "status": "failed",
                            "failure_category": "business_acceptance_blocked",
                        }
                    ],
                    "retry_failed_tasks": True,
                    "timeline": [],
                })
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["build_summary"]["retry_task_ids"], [])
        self.assertIn("当前没有可重试的构建任务", result["build_summary"]["retry_message"])
        self.assertIn("scheduler:retry:no_candidates", result["build_events"])

    def test_stage_retry_resets_exhausted_repairable_task_from_disk_progress(self) -> None:
        """自动修复耗尽后用户点击阶段重试，应重置原失败任务重新执行并保留已完成进度。"""

        scope = {"type": "application", "targetId": "application"}
        tasks = [
            {
                "id": "done-task",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "modify", "path": "frontend/src/apis/doneApi.ts"}],
            },
            {
                "id": "api-task",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "modify", "path": "frontend/src/apis/personApi.ts"}],
            },
            {
                "id": "page-task",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["api-task"],
                "change_scope": [{"operation": "modify", "path": "frontend/src/pages/PersonList/index.tsx"}],
            },
        ]
        calls: list[list[str]] = []

        def complete_runner(**kwargs):
            ids = [str(item["id"]) for item in kwargs["tasks"]]
            calls.append(ids)
            for item in kwargs["tasks"]:
                _write_workspace_file(kwargs.get("workspace"), item["change_scope"][0]["path"])
            return [{"task_id": item_id, "owner": "frontend", "status": "completed"} for item_id in ids]

        with tempfile.TemporaryDirectory() as workspace:
            _write_workspace_file(workspace, "frontend/src/apis/doneApi.ts")
            _write_workspace_file(workspace, "frontend/src/apis/personApi.ts")
            _write_workspace_file(workspace, "frontend/src/pages/PersonList/index.tsx")
            entry = _ready_build_state(workspace, {
                "workspace": workspace,
                "project_plan": {"version": "1.0.0"},
                "build_execution_scope": scope,
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["done-task", "api-task", "page-task"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, tasks),
                "tasks": tasks,
                "active_run_id": "retry-stage-next",
                "active_thread_id": "thread-1",
                "retry_failed_tasks": False,
            })
            _, binding, errors = _bound_build_task_plan_for_build(entry)
            self.assertEqual(errors, [])
            formal_tasks = tasks_from_build_task_plan(entry["build_task_plan"])
            formal_by_id = {item["id"]: item for item in formal_tasks}
            source_run_id = "run-exhausted-source"
            progress = {
                **binding,
                "active_run_id": source_run_id,
                "build_execution_scope": scope,
                "tasks": [
                    {**formal_by_id["done-task"], "status": "completed"},
                    {**formal_by_id["api-task"], "status": "failed", "failure_category": "acceptance_verification_failed", "failure_reason": "前次验收失败"},
                    formal_by_id["page-task"],
                ],
                "build_results": [
                    {"task_id": "done-task", "owner": "frontend", "status": "completed"},
                    {
                        "task_id": "api-task",
                        "owner": "frontend",
                        "status": "failed",
                        "failure_category": "acceptance_verification_failed",
                        "failure_reason": "前次验收失败",
                    },
                ],
                "build_summary": {"status": "needs_repair", "failed": 1, "repairable_failures": 1},
                "repair_task_plan": {"source": "build_scheduler", "decision": "terminal_failure", "status": "terminal_failure", "tasks": []},
                "repair_tasks": [],
            }
            write_build_execution_record(
                entry,
                {
                    "execution_run_id": source_run_id,
                    "thread_id": "thread-1",
                    "build_execution_scope": scope,
                    **binding,
                    "progress": progress,
                    "progress_source_run_id": source_run_id,
                    "execution_stage": "finalized",
                },
            )
            entry["retry_source_run_id"] = source_run_id
            with (
                patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=complete_runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
            ):
                result = run_build_scheduler(entry)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(calls, [["api-task"], ["page-task"]])

    def test_explicit_retry_executes_ready_repair_plan_when_original_failure_is_repairable(self) -> None:
        """验收失败没有瞬时重试候选时，显式恢复应执行已有修复任务。"""

        calls: list[list[str]] = []
        tasks = [
            {
                "id": "page",
                "owner": "frontend",
                "status": "failed",
                "failure_category": "acceptance_verification_failed",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            }
        ]
        repair_task = {
            "id": "repair-page",
            "kind": "repair",
            "owner": "frontend",
            "status": "pending",
            "task_type": "frontend.code",
            "dependencies": [],
            "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
            "allowed_paths": ["Frontend/src/Page.tsx"],
            "target_files": ["Frontend/src/Page.tsx"],
            "repairs": {"task_id": "page", "result_task_id": "page"},
        }

        def complete_runner(**kwargs):
            calls.append([str(task["id"]) for task in kwargs["tasks"]])
            for task in kwargs["tasks"]:
                _write_workspace_file(
                    kwargs.get("workspace"),
                    str(task.get("change_scope", [{}])[0].get("path") or ""),
                )
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                side_effect=complete_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": ["page"],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "build_results": [
                            {
                                "task_id": "page",
                                "owner": "frontend",
                                "status": "failed",
                                "failure_category": "acceptance_verification_failed",
                            }
                        ],
                        "repair_task_plan": {
                            "source": "build_scheduler",
                            "status": "ready",
                            "decision": "repair",
                            "tasks": [repair_task],
                        },
                        "retry_failed_tasks": True,
                        "timeline": [],
                    })
                )

        self.assertEqual(calls, [["repair-page"]])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["build_summary"]["recovery_mode"], "repair")
        self.assertIn("scheduler:retry:repair:repair-page", result["build_events"])

    def test_retry_does_not_dispatch_integration_repair_as_build_task(self) -> None:
        """测试阶段的修复计划不能在 Build 重试时进入 Build DAG。"""

        task = {
            "id": "api",
            "owner": "backend",
            "status": "failed",
            "failure_category": "business_acceptance_blocked",
            "dependencies": [],
        }
        leaked_task = {"id": "repair:test:backend_build:backend", "kind": "repair", "owner": "backend", "status": "failed", "dependencies": []}
        with tempfile.TemporaryDirectory() as workspace:
            result = run_build_scheduler(
                _ready_build_state(workspace, {
                    "workspace": workspace,
                    "project_plan": {"version": "1.0.0"},
                    "build_task_plan": replace_build_task_plan_tasks(
                        {
                            "schema_version": "build-dag.v4",
                            "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["api"]}},
                            "unit_graph": {"nodes": ["application:root"], "edges": []},
                        },
                        [task, leaked_task],
                    ),
                    "tasks": [task, leaked_task],
                    "build_results": [{"task_id": "api", "owner": "backend", "status": "failed", "failure_category": "business_acceptance_blocked"}],
                    "repair_task_plan": {
                        "source": "integration_test",
                        "status": "ready",
                        "decision": "repair",
                        "tasks": [{**leaked_task, "status": "pending"}],
                    },
                    "retry_failed_tasks": True,
                    "timeline": [],
                })
            )

        self.assertEqual(result["build_summary"]["status"], "failed")
        self.assertEqual([item["id"] for item in result["tasks"]], ["api"])
        self.assertIn("scheduler:retry:no_candidates", result["build_events"])

    def test_explicit_retry_resets_stale_failed_repair_task_before_dispatch(self) -> None:
        """恢复计划仍为 pending 时，必须重置 DAG 中同 ID 的旧失败修复节点。"""

        calls: list[list[str]] = []
        original_task = {
            "id": "page",
            "owner": "frontend",
            "status": "failed",
            "failure_category": "acceptance_verification_failed",
            "dependencies": [],
            "change_scope": [{"operation": "modify", "path": "Frontend/src/Page.tsx"}],
        }
        repair_task = {
            "id": "repair-page",
            "kind": "repair",
            "owner": "frontend",
            "status": "pending",
            "task_type": "frontend.code",
            "dependencies": [],
            "change_scope": [{"operation": "modify", "path": "Frontend/src/Page.tsx"}],
            "allowed_paths": ["Frontend/src/Page.tsx"],
            "target_files": ["Frontend/src/Page.tsx"],
            "repairs": {"task_id": "page", "result_task_id": "page"},
        }
        stale_repair_task = {
            **repair_task,
            "status": "failed",
            "failure_category": "acceptance_verification_failed",
            "failure_reason": "previous recovery attempt stopped before dispatch",
        }

        def complete_runner(**kwargs):
            calls.append([str(task["id"]) for task in kwargs["tasks"]])
            _write_workspace_file(kwargs.get("workspace"), "Frontend/src/Page.tsx")
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            baseline_path = os.path.join(workspace, "Frontend/src/Page.tsx")
            os.makedirs(os.path.dirname(baseline_path), exist_ok=True)
            with open(baseline_path, "w", encoding="utf-8") as file:
                file.write("// existing baseline\n")
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                side_effect=complete_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "unit_graph": {
                                    "nodes": ["application:root"],
                                    "edges": [],
                                },
                            },
                            [original_task, stale_repair_task],
                        ),
                        "build_results": [
                            {
                                "task_id": "page",
                                "owner": "frontend",
                                "status": "failed",
                                "failure_category": "acceptance_verification_failed",
                            }
                        ],
                        "repair_task_plan": {
                            "source": "build_scheduler",
                            "status": "ready",
                            "decision": "repair",
                            "tasks": [repair_task],
                        },
                        "retry_failed_tasks": True,
                        "timeline": [],
                    })
                )

        self.assertEqual(calls, [["repair-page"]])
        self.assertIn("scheduler:dispatch:repair-page", result["build_events"])
        self.assertEqual(result["status"], "completed")

    def test_database_owner_uses_database_runner_without_file_change_verification(self) -> None:
        """数据库任务由 database.deep_agent 执行，成功结果不要求工作区文件变更。"""

        tasks = [
            {
                "id": "orders-db",
                "unit_id": "database:orders",
                "owner": "database",
                "status": "pending",
                "dependencies": [],
                "task_type": "database.change",
            }
        ]

        def database_runner(**kwargs):
            return [
                {
                    "task_id": task["id"],
                    "owner": "database",
                    "status": "completed",
                    "database_execution": {"status": "completed"},
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_database_with_deep_agent",
                side_effect=database_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "database",
                                    }
                                },
                                "unit_graph": {"nodes": ["database:orders"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertEqual(result["tasks"][0]["status"], "completed")
        self.assertEqual(result["build_results"][0]["owner"], "database")

    def test_database_high_risk_result_pauses_for_user_approval(self) -> None:
        """高危数据库计划必须先返回审批交互，任务保持 pending 以便批准后重试。"""

        tasks = [
            {
                "id": "orders-db",
                "unit_id": "database:orders",
                "owner": "database",
                "status": "pending",
                "dependencies": [],
                "task_type": "database.change",
            }
        ]

        def database_runner(**kwargs):
            return [
                {
                    "task_id": "orders-db",
                    "owner": "database",
                    "status": "failed",
                    "failure_category": "database_approval_required",
                    "failure_reason": "需要审批。",
                    "database_change_plan": {"statements": ["ALTER TABLE orders DROP COLUMN old_col"]},
                    "database_risk": {
                        "level": "high",
                        "reasons": ["删除字段"],
                    },
                    "database_approval": {
                        "id": "approval-1",
                        "tool": "database.execute",
                        "title": "高危数据库操作审批",
                        "description": "需要审批。",
                        "subject": "sales / abc123",
                        "risk": {"level": "high", "reasons": ["删除字段"]},
                        "status": "pending",
                    },
                }
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_database_with_deep_agent",
                side_effect=database_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "database",
                                    }
                                },
                                "unit_graph": {"nodes": ["database:orders"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                    })
                )

        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(result["build_summary"]["status"], "requires_confirmation")
        self.assertEqual(result["tasks"][0]["status"], "pending")
        self.assertEqual(result["clarification"]["mode"], "agent_approval")
        self.assertEqual(result["clarification"]["approval"]["tool"], "database.execute")
        self.assertIn("scheduler:database_requires_approval", result["build_events"])

    def test_database_approval_rejection_fails_paused_tasks_without_redispatch(self) -> None:
        """用户拒绝高危数据库审批后，恢复构建应直接失败数据库任务而不是重新调度。"""

        tasks = [
            {
                "id": "orders-db",
                "unit_id": "database:orders",
                "owner": "database",
                "status": "pending",
                "dependencies": [],
                "task_type": "database.change",
                "scheduler": {"paused_for": "database_approval"},
            }
        ]
        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_database_with_deep_agent",
                side_effect=AssertionError("拒绝后不得重新调度数据库任务"),
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "request": "拒绝执行",
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "database",
                                    }
                                },
                                "unit_graph": {"nodes": ["database:orders"], "edges": []},
                            },
                            tasks,
                        ),
                        "build_results": [],
                        "timeline": [],
                    })
                )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["build_summary"]["status"], "failed")
        self.assertEqual(result["tasks"][0]["status"], "failed")
        self.assertEqual(
            result["tasks"][0]["scheduler"]["paused_for"],
            "database_approval_rejected",
        )
        self.assertEqual(
            result["build_results"][0]["failure_category"],
            "database_approval_rejected",
        )
        self.assertIn("scheduler:database_approval_rejected", result["build_events"])

    def test_database_approval_resume_reuses_approved_plan(self) -> None:
        """批准恢复后必须复用已审批的数据库计划，避免重新生成导致审批指纹变化。"""

        approved_plan = {
            "summary": "创建 orders 表。",
            "statements": ["CREATE TABLE orders (id BIGINT PRIMARY KEY)"],
        }
        tasks = [
            {
                "id": "orders-db",
                "unit_id": "database:orders",
                "owner": "database",
                "status": "pending",
                "dependencies": [],
                "task_type": "database.change",
                "scheduler": {"paused_for": "database_approval"},
                "approved_database_change_plan": approved_plan,
            }
        ]
        captured: dict = {}

        def database_runner(**kwargs):
            captured.update(kwargs)
            return [
                {
                    "task_id": task["id"],
                    "owner": "database",
                    "status": "completed",
                    "database_execution": {"status": "completed"},
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_database_with_deep_agent",
                side_effect=database_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "request": "同意执行，仅本次",
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "database",
                                    }
                                },
                                "unit_graph": {"nodes": ["database:orders"], "edges": []},
                            },
                            tasks,
                        ),
                        "build_results": [],
                        "timeline": [],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertEqual(captured["database_change_plan"], approved_plan)

    def test_build_scheduler_streams_task_progress_snapshots(self) -> None:
        """调度器应在任务运行和结果应用时输出当前执行切片。"""

        progress_events: list[dict] = []
        tasks = [
            {
                "id": "api",
                "unit_id": "database:orders",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/orders.py"}],
            },
            {
                "id": "page",
                "unit_id": "page:orders",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["api"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Orders.tsx"}],
            },
        ]

        def complete_runner(**kwargs):
            for task in kwargs["tasks"]:
                change = task.get("change_scope", [{}])[0]
                _write_workspace_file(kwargs.get("workspace"), str(change.get("path") or ""))
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=complete_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=complete_runner,
                ),
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_execution_scope": {
                            "type": "page",
                            "targetId": "orders",
                        },
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "data_source",
                                    },
                                    "page:orders": {"id": "page:orders", "kind": "page"},
                                },
                                "unit_graph": {
                                    "nodes": ["database:orders", "page:orders"],
                                    "edges": [
                                        {
                                            "from": "database:orders",
                                            "to": "page:orders",
                                            "type": "depends_on",
                                        }
                                    ],
                                },
                            },
                            tasks,
                        ),
                        "timeline": [],
                    }),
                    progress_writer=progress_events.append,
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertGreaterEqual(len(progress_events), 4)
        first_slice = progress_events[0]["state"]["build_execution_slice"]
        self.assertEqual(first_slice["scope"], {"type": "page", "targetId": "orders"})
        self.assertEqual(first_slice["summary"]["running"], 1)
        self.assertEqual(
            {task["id"]: task["status"] for task in first_slice["tasks"]},
            {"api": "running", "page": "pending"},
        )
        final_slice = progress_events[-1]["state"]["build_execution_slice"]
        self.assertEqual(final_slice["summary"]["completed"], 2)
        self.assertTrue(
            all(task["status"] == "completed" for task in final_slice["tasks"])
        )

    def test_build_scheduler_streams_ephemeral_tool_activity_and_clears_it(self) -> None:
        """工具活动应只进入运行中任务的临时切片，并在批次结束后清除。"""

        progress_events: list[dict] = []
        tasks = [
            {
                "id": "page-a",
                "unit_id": "page:home",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "allowed_paths": ["Frontend/src/PageA.tsx"],
            },
            {
                "id": "page-b",
                "unit_id": "page:home",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "allowed_paths": ["Frontend/src/PageB.tsx"],
            },
        ]

        def frontend_runner(**kwargs):
            for task in kwargs["tasks"]:
                path = task["allowed_paths"][0]
                activity = {
                    "callId": f"edit-{task['id']}",
                    "tool": "edit_file",
                    "category": "write",
                    "status": "running",
                    "message": f"正在编辑文件：/{path}",
                    "path": f"/{path}",
                }
                kwargs["on_tool_activity"](activity)
                _write_workspace_file(kwargs.get("workspace"), path)
                kwargs["on_tool_activity"](
                    {
                        **activity,
                        "status": "completed",
                        "message": f"已编辑文件：/{path}",
                    }
                )
            return [
                {"task_id": task["id"], "owner": task["owner"], "status": "completed"}
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                side_effect=frontend_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "page:home": {"id": "page:home", "kind": "page"},
                                },
                                "unit_graph": {"nodes": ["page:home"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                    }),
                    progress_writer=progress_events.append,
                )

        activity_events = [event for event in progress_events if event.get("ephemeral")]
        self.assertGreaterEqual(len(activity_events), 4)
        active_snapshots = [
            event["state"]["build_execution_slice"]["tasks"]
            for event in activity_events
            if any(
                "activeToolActivity" in task
                for task in event["state"]["build_execution_slice"]["tasks"]
            )
        ]
        self.assertEqual(
            {
                task["activeToolActivity"]["callId"]
                for tasks_snapshot in active_snapshots
                for task in tasks_snapshot
                if "activeToolActivity" in task
            },
            {"edit-page-a", "edit-page-b"},
        )
        self.assertTrue(
            all(
                task["status"] == "running"
                for tasks_snapshot in active_snapshots
                for task in tasks_snapshot
                if "activeToolActivity" in task
            )
        )
        cleared_tasks = activity_events[-1]["state"]["build_execution_slice"]["tasks"]
        self.assertTrue(all("activeToolActivity" not in task for task in cleared_tasks))
        self.assertTrue(
            all("activeToolActivity" not in task for task in result["build_execution_slice"]["tasks"])
        )

    def test_build_scheduler_plans_and_runs_repair_task(self) -> None:
        tasks = [
            {
                "id": "page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Page.tsx"}],
                "allowed_paths": ["Frontend/src/**"],
                "acceptance_criteria": ["页面可渲染"],
            },
        ]

        def frontend_runner(**kwargs):
            results = []
            for task in kwargs["tasks"]:
                if task.get("kind") == "repair":
                    _write_workspace_file(kwargs.get("workspace"), "Frontend/src/Page.tsx")
                    results.append(
                        {
                            "task_id": task["id"],
                            "owner": task["owner"],
                            "status": "completed",
                        }
                    )
                else:
                    results.append(
                        {
                            "task_id": task["id"],
                            "owner": task["owner"],
                            "status": "failed",
                            "failure_category": "test_failure",
                            "failure_signature": "test_failure:page",
                        }
                    )
            return results

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=frontend_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
                    return_value={
                        "decision": "repair",
                        "strategy": "修复页面测试失败。",
                        "boundaries": {},
                        "repair_tasks": [
                            {
                                "title": "修复页面测试失败",
                                "description": "只在原任务范围内修复测试失败。",
                            }
                        ],
                    },
                ) as repair_planner,
            ):
                result = build(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": ["page"],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                        "selected_skill_names": ["repair-skill"],
                    })
                )

        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertEqual(result["tasks"][0]["status"], "completed")
        self.assertTrue(result["tasks"][0]["completed_by_repair"])
        self.assertEqual(result["repair_task_plan"]["status"], "ready")
        self.assertIn("scheduler:repair_planned:1", result["build_events"])
        self.assertEqual(
            repair_planner.call_args.kwargs["selected_skill_names"],
            ["repair-skill"],
        )

    def test_contract_mismatch_exposes_repair_confirmation_instead_of_empty_pause(self) -> None:
        """契约不匹配必须生成可操作的修复确认，不能退化为待确认事项为零。"""

        tasks = [
            {
                "id": "api",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [
                    {"operation": "add", "path": "Backend/app/api.py"}
                ],
                "allowed_paths": ["Backend/app/**"],
            }
        ]

        def backend_runner(**_kwargs):
            return [
                {
                    "task_id": "api",
                    "owner": "backend",
                    "status": "failed",
                    "failure_category": "contract_mismatch",
                    "failure_reason": "接口合同缺少实现所需语义。",
                    "change_request": {"reason": "请确认补充接口语义。"},
                }
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=backend_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.plan_build_failure_repair_with_repair_planner_agent",
                    return_value={
                        "decision": "requires_user_confirmation",
                        "strategy": "确认接口语义后重试失败任务。",
                        "reason": "当前契约信息不足。",
                        "boundaries": {
                            "requested_resources": [
                                {"type": "api_contract", "targetId": "age-api"}
                            ]
                        },
                        "repair_tasks": [],
                    },
                ),
            ):
                result = build(
                    _ready_build_state(
                        workspace,
                        {
                            "workspace": workspace,
                            "project_plan": {"version": "1.0.0"},
                            "build_task_plan": replace_build_task_plan_tasks(
                                {
                                    "schema_version": "build-dag.v4",
                                    "build_units": {
                                        "application:root": {
                                            "id": "application:root",
                                            "kind": "application",
                                            "task_ids": ["api"],
                                        }
                                    },
                                    "unit_graph": {
                                        "nodes": ["application:root"],
                                        "edges": [],
                                    },
                                },
                                tasks,
                            ),
                            "timeline": [],
                        },
                    )
                )

        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(result["build_summary"]["status"], "requires_confirmation")
        self.assertEqual(result["clarification"]["mode"], "repair_scope_confirmation")
        self.assertTrue(result["clarification"]["planId"])
        self.assertEqual(
            result["clarification"]["requestedResources"],
            [{"type": "api_contract", "targetId": "age-api"}],
        )

    def test_failed_task_does_not_abort_independent_ready_tasks(self) -> None:
        """失败任务不应阻止与其无依赖关系的独立任务继续执行。"""
        tasks = [
            {
                "id": "task_backend_bootstrap",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/bootstrap.py"}],
            },
            {
                "id": "task_frontend_api_client",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Frontend/src/apiClient.ts"}],
            },
            {
                "id": "task_frontend_ledger_page",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["task_frontend_api_client"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Ledger.tsx"}],
            },
            {
                "id": "task_backend_project_list",
                "owner": "backend",
                "status": "pending",
                "dependencies": ["task_backend_bootstrap"],
                "change_scope": [{"operation": "add", "path": "Backend/app/project_list.py"}],
            },
        ]

        def backend_runner(**kwargs):
            # bootstrap 始终崩溃（runner_crash，可重试但不可修复）
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "failed",
                    "failure_category": "runner_crash",
                    "failure_reason": "ReadTimeout",
                }
                for task in kwargs["tasks"]
            ]

        def frontend_runner(**kwargs):
            for task in kwargs["tasks"]:
                _write_workspace_file(
                    kwargs.get("workspace"), task["change_scope"][0]["path"]
                )
            return [
                {"task_id": task["id"], "owner": task["owner"], "status": "completed"}
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=backend_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=frontend_runner,
                ),
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "application:root": {
                                        "id": "application:root",
                                        "kind": "application",
                                        "task_ids": [
                                            "task_backend_bootstrap",
                                            "task_frontend_api_client",
                                            "task_frontend_ledger_page",
                                            "task_backend_project_list",
                                        ],
                                    }
                                },
                                "unit_graph": {"nodes": ["application:root"], "edges": []},
                            },
                            tasks,
                        ),
                        "timeline": [],
                    })
                )

        statuses = {task["id"]: task["status"] for task in result["tasks"]}
        # 独立任务必须实际执行完成（修复前会停在 pending）
        self.assertEqual(statuses["task_frontend_api_client"], "completed")
        self.assertEqual(statuses["task_frontend_ledger_page"], "completed")
        # 失败任务保持失败
        self.assertEqual(statuses["task_backend_bootstrap"], "failed")
        # 被失败任务阻塞的下游保持 pending（未被派发）
        self.assertEqual(statuses["task_backend_project_list"], "pending")
        # ledger 必须出现在派发事件中（关键断言：修复前不会出现）
        self.assertIn(
            "scheduler:dispatch:task_frontend_ledger_page", result["build_events"]
        )
        # 最终构建状态为 failed（bootstrap 失败且其下游永久阻塞）
        self.assertEqual(result["build_summary"]["status"], "failed")
        self.assertEqual(result["build_summary"]["completed"], 2)
        self.assertEqual(result["build_summary"]["failed"], 1)
        self.assertEqual(result["build_summary"]["pending"], 1)

    def test_page_scope_does_not_execute_unrelated_page_tasks(self) -> None:
        """页面范围只调度目标页面闭包内任务，不更新其他页面任务。"""

        dispatched_task_ids: list[str] = []
        tasks = [
            {
                "id": "orders-api",
                "unit_id": "database:orders",
                "owner": "backend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Backend/app/orders.py"}],
            },
            {
                "id": "orders-page",
                "unit_id": "page:orders",
                "owner": "frontend",
                "status": "pending",
                "dependencies": ["orders-api"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Orders.tsx"}],
            },
            {
                "id": "customers-page",
                "unit_id": "page:customers",
                "owner": "frontend",
                "status": "pending",
                "dependencies": [],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Customers.tsx"}],
            },
        ]

        def complete_runner(**kwargs):
            dispatched_task_ids.extend(task["id"] for task in kwargs["tasks"])
            for task in kwargs["tasks"]:
                change = task.get("change_scope", [{}])[0]
                _write_workspace_file(kwargs.get("workspace"), str(change.get("path") or ""))
            return [
                {
                    "task_id": task["id"],
                    "owner": task["owner"],
                    "status": "completed",
                }
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.graph.subgraphs.build.generate_data_sources_with_deep_agent",
                    side_effect=complete_runner,
                ),
                patch(
                    "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                    side_effect=complete_runner,
                ),
            ):
                result = build(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {
                                    "database:orders": {
                                        "id": "database:orders",
                                        "kind": "data_source",
                                    },
                                    "page:orders": {"id": "page:orders", "kind": "page"},
                                    "page:customers": {
                                        "id": "page:customers",
                                        "kind": "page",
                                    },
                                },
                                "unit_graph": {
                                    "nodes": [
                                        "database:orders",
                                        "page:orders",
                                        "page:customers",
                                    ],
                                    "edges": [
                                        {
                                            "from": "database:orders",
                                            "to": "page:orders",
                                            "type": "depends_on",
                                        }
                                    ],
                                },
                            },
                            tasks,
                        ),
                        "timeline": [],
                    })
                )

        self.assertEqual(dispatched_task_ids, ["orders-api", "orders-page"])
        statuses = {task["id"]: task["status"] for task in result["tasks"]}
        self.assertEqual(statuses["orders-api"], "completed")
        self.assertEqual(statuses["orders-page"], "completed")
        self.assertEqual(statuses["customers-page"], "pending")
        self.assertEqual(result["build_execution_slice"]["task_ids"], ["orders-api", "orders-page"])
        self.assertEqual(result["build_summary"]["status"], "completed")

    def test_incoming_integration_repair_task_enters_page_scope_and_counts_on_dispatch(self) -> None:
        """测试修复任务必须追加到最新计划、命中页面切片并在真实派发后计数。"""

        dispatched_task_ids: list[str] = []
        tasks = [
            {
                "id": "orders-page",
                "unit_id": "page:orders",
                "owner": "frontend",
                "status": "completed",
                "dependencies": [],
                "allowed_paths": ["Frontend/src/Orders.tsx"],
                "change_scope": [{"operation": "add", "path": "Frontend/src/Orders.tsx"}],
            }
        ]
        repair_task = {
            "id": "repair:plan-1:frontend_build:frontend",
            "task_id": "repair:plan-1:frontend_build:frontend",
            "kind": "repair",
            "unit_id": "page:orders",
            "owner": "frontend",
            "status": "pending",
            "dependencies": [],
            "allowed_paths": ["Frontend/src/Orders.tsx"],
            "change_scope": [{"operation": "add", "path": "Frontend/src/Orders.tsx"}],
        }

        def repair_runner(**kwargs):
            dispatched_task_ids.extend(task["id"] for task in kwargs["tasks"])
            _write_workspace_file(kwargs.get("workspace"), "Frontend/src/Orders.tsx")
            return [
                {"task_id": task["id"], "owner": "frontend", "status": "completed"}
                for task in kwargs["tasks"]
            ]

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.subgraphs.build.generate_frontend_with_deep_agent",
                side_effect=repair_runner,
            ):
                result = run_build_scheduler(
                    _ready_build_state(workspace, {
                        "workspace": workspace,
                        "project_plan": {"version": "1.0.0"},
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "build_task_plan": replace_build_task_plan_tasks(
                            {
                                "schema_version": "build-dag.v4",
                                "build_units": {"page:orders": {"id": "page:orders", "kind": "page"}},
                                "unit_graph": {"nodes": ["page:orders"], "edges": []},
                            },
                            tasks,
                        ),
                        "tasks": tasks,
                        "repair_task_plan": {
                            "source": "build_scheduler",
                            "status": "ready",
                            "decision": "repair",
                            "tasks": [repair_task],
                        },
                        "repair_iteration": 0,
                    })
                )

        self.assertEqual(dispatched_task_ids, [repair_task["id"]])
        self.assertIn(repair_task["id"], result["build_execution_slice"]["task_ids"])
        self.assertEqual(result["repair_iteration"], 1)
        self.assertEqual(result["build_summary"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()

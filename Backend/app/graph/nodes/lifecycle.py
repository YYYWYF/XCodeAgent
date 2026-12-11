from typing import Any

from langgraph.config import get_stream_writer

from app.domain.development_artifacts import TestEntryGate
from app.graph.state import ProjectState
from app.graph.subgraphs.acceptance import run_acceptance_subgraph
from app.services.build_scheduler import summarize_build_runtime
from app.services.development_artifacts import (
    complete_initial_development, complete_scope_target_development,
    refresh_development_artifacts, require_test_entry, test_entry_gate,
)
from app.services.development_review_files import development_review_files
from app.services.project_launcher import launch_project_preview
from app.services.stage_prerequisites import frontend_only_development
from app.workspace.spec_documents import workspace_root


def _stream_writer() -> Any:
    """获取 LangGraph custom writer，单元测试或非 Graph 调用时使用空实现。"""

    try:
        return get_stream_writer()
    except RuntimeError:
        return lambda _event: None


def launch_project(state: ProjectState) -> dict:
    """按应用权威数据源类型启动预览，并返回完整启动证据。"""

    root = workspace_root(state).resolve()
    writer = _stream_writer()

    def on_progress(stage: str, status: str, message: str) -> None:
        """把启动阶段转换为稳定的 Graph custom 事件，供前端实时推进步骤。"""

        writer(
            {
                "type": "launch_project.progress",
                "node_name": "launch_project",
                "message": message,
                "detail": {"stage": stage, "status": status},
            }
        )

    launch = launch_project_preview(
        root,
        on_progress=on_progress,
        frontend_only=frontend_only_development(state),
    )
    if launch.get("status") == "failed":
        return _failed_project_launch(launch)
    preview_url = launch.get("preview_url")
    # 启动节点返回增量状态时显式携带审查结果和独立构建状态，
    # 让启动过程中的每个快照都能继续渲染三项检查，不依赖隐式 checkpoint 合并。
    review_context = {
        key: state[key]
        for key in (
            "code_review_result",
            "code_review_report_path",
            "code_review_repair_status",
            "code_review_repair_result",
            "code_review_build_results",
            "code_review_repair_iteration",
            "code_review_max_repair_iterations",
        )
        if state.get(key) is not None
    }
    return {
        **review_context,
        "phase": "launch_project",
        "status": "requires_user_input",
        "message": "项目已启动，请预览页面并完成最终验收。",
        "error": "",
        "preview_url": preview_url,
        "launch_result": launch,
        "acceptance_request": {
            "status": "requires_user_input",
            "message": "项目已通过集成测试并启动预览，请用户验收。",
            "preview_url": preview_url,
            "package_json_path": launch.get("package_json_path"),
            "server": launch.get("server"),
        },
        "clarification": {
            "mode": "page_acceptance",
            "status": "requires_user_input",
            "message": "请预览页面并完成最终验收。",
            "questions": [],
        },
        "timeline": ["launch_project"],
    }


def _test_target_record(state: ProjectState) -> dict[str, str]:
    """根据当前构建范围生成测试确认卡需要展示的稳定目标摘要。"""

    scope = state.get("build_execution_scope")
    scope = scope if isinstance(scope, dict) else {}
    target_type = str(scope.get("type") or "application").strip() or "application"
    target_id = str(scope.get("targetId") or scope.get("target_id") or "").strip()
    scope_label = str(
        scope.get("targetLabel")
        or scope.get("target_label")
        or scope.get("label")
        or scope.get("name")
        or ""
    ).strip()
    project_plan = state.get("project_plan")
    project_plan = project_plan if isinstance(project_plan, dict) else {}

    def records(key: str) -> list[dict[str, Any]]:
        """读取项目计划中指定的结构化记录列表。"""

        value = project_plan.get(key)
        if not isinstance(value, list):
            value = state.get(key)
        return (
            [item for item in value if isinstance(item, dict)]
            if isinstance(value, list)
            else []
        )

    def page_records() -> list[dict[str, Any]]:
        """读取当前计划的页面记录，兼容菜单树根节点的运行时投影。"""

        pages = records("pages") or records("frontend_pages")
        flattened: list[dict[str, Any]] = []

        def visit(items: list[dict[str, Any]]) -> None:
            """递归收集页面叶子，保留稳定页面标识和名称。"""

            for item in items:
                children = records_from_value(item.get("children"))
                if children:
                    visit(children)
                else:
                    flattened.append(item)

        visit(pages)
        return flattened

    def record_label(record: dict[str, Any], *, endpoint: bool = False) -> str:
        """从页面、接口或数据源记录中选择用户可读名称。"""

        if endpoint:
            for key in ("label", "name", "title", "display_name"):
                value = str(record.get(key) or "").strip()
                if value:
                    return value
            method = str(
                record.get("method") or record.get("http_method") or ""
            ).strip().upper()
            path = str(
                record.get("path") or record.get("url") or record.get("name") or ""
            ).strip()
            if method and path:
                return f"{method} {path}"
        for key in ("label", "name", "title", "display_name", "path", "id"):
            value = str(record.get(key) or "").strip()
            if value:
                return value
        return ""

    label = ""
    if target_type == "page":
        label = next(
            (
                record_label(item)
                for item in page_records()
                if str(
                    item.get("pageId")
                    or item.get("page_id")
                    or item.get("key")
                    or item.get("id")
                    or ""
                )
                == target_id
            ),
            "",
        )
    elif target_type == "endpoint":
        for contract in records("api_contracts"):
            for endpoint in records_from_value(contract.get("endpoints")):
                endpoint_key = str(
                    endpoint.get("id")
                    or endpoint.get("endpointId")
                    or endpoint.get("endpoint_id")
                    or ""
                )
                if endpoint_key == target_id:
                    label = record_label(endpoint, endpoint=True)
                    break
            if label:
                break
    elif target_type == "data_source":
        label = next(
            (
                record_label(item)
                for item in records("data_sources")
                if str(
                    item.get("id")
                    or item.get("dataSourceId")
                    or item.get("data_source_id")
                    or ""
                )
                == target_id
            ),
            "",
        )

    application_name = str(state.get("application_name") or "").strip()
    return {
        "type": target_type,
        "id": target_id or "application",
        "label": scope_label or label or target_id or application_name or "当前应用",
    }


def records_from_value(value: Any) -> list[dict[str, Any]]:
    """将任意列表值裁剪为结构化记录，避免测试目标摘要读取不可信对象。"""

    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _completed_build_summary(state: ProjectState) -> dict[str, Any] | None:
    """读取或从服务端任务事实恢复已完成的 Build 摘要。"""

    summary = state.get("build_summary")
    if isinstance(summary, dict) and summary.get("status") == "completed":
        return summary
    tasks = [
        item for item in state.get("tasks", []) if isinstance(item, dict)
    ]
    if not tasks:
        return None
    build_results = [
        item for item in state.get("build_results", []) if isinstance(item, dict)
    ]
    recovered = summarize_build_runtime(tasks, build_results)
    if recovered.get("status") == "completed":
        return recovered

    # 节点调试曾把落盘 DAG 中的 pending 任务覆盖到 checkpoint，但同一 Build Run
    # 的执行切片与结果流仍是服务端事实。只有计划绑定存在、切片明确全部完成，且每个
    # 当前任务的最后一次结果均成功时才恢复，避免旧结果误放行新的 Build 计划。
    execution_slice = state.get("build_execution_slice")
    execution_slice = execution_slice if isinstance(execution_slice, dict) else {}
    slice_summary = execution_slice.get("summary")
    slice_summary = slice_summary if isinstance(slice_summary, dict) else {}
    task_ids = [str(item.get("id") or "").strip() for item in tasks]
    slice_task_ids = [
        str(item).strip()
        for item in execution_slice.get("task_ids", [])
        if str(item).strip()
    ]
    if (
        not str(state.get("build_run_id") or "").strip()
        or not str(state.get("build_run_plan_sha256") or "").strip()
        or not task_ids
        or any(not task_id for task_id in task_ids)
        or len(set(task_ids)) != len(task_ids)
        or set(slice_task_ids) != set(task_ids)
        or slice_summary.get("completed") != len(task_ids)
        or slice_summary.get("pending") != 0
        or slice_summary.get("running") != 0
        or slice_summary.get("failed") != 0
    ):
        return None

    latest_results: dict[str, dict[str, Any]] = {}
    for result in build_results:
        result_task_id = str(result.get("task_id") or "").strip()
        if result_task_id:
            latest_results[result_task_id] = result
    if any(
        latest_results.get(task_id, {}).get("status")
        not in {"completed", "already_satisfied"}
        for task_id in task_ids
    ):
        return None

    recovered_tasks = [
        {**task, "status": latest_results[task_id]["status"]}
        for task, task_id in zip(tasks, task_ids, strict=True)
    ]
    recovered = summarize_build_runtime(recovered_tasks, build_results)
    return recovered if recovered.get("status") == "completed" else None


def test_phase_confirmation(state: ProjectState) -> dict:
    """校验当前开发目标的完成事实，并等待用户确认进入测试。"""

    target = _test_target_record(state)
    from app.services.development_artifacts import completed_deletion_target, artifact_progress
    deletion_target = completed_deletion_target(state)
    if deletion_target is not None:
        # 删除流程没有 Build/DAG/开发阶段单测，使用本轮清理完成证据和应用级门禁，
        # 测试阶段自身仍执行构建、单元测试及性能测试，不能重新进入 API 映射开发。
        lifecycle = require_test_entry(workspace_root(state))
        progress = artifact_progress(lifecycle.development_artifacts, deletion_target)
        if progress is None or progress.initial_development_status != "completed" or progress.change_status != "unchanged":
            return {
                "phase": "test_phase_confirmation", "status": "failed",
                "error": "当前删除任务尚未完成，不能进入测试阶段。", "timeline": ["test_phase_confirmation"],
            }
        submission = state.get("test_phase_confirmation")
        confirmed = isinstance(submission, dict) and submission.get("action") == "confirm"
        return {
            "phase": "test_phase_confirmation", "status": "completed" if confirmed else "requires_user_input",
            "test_phase_confirmation": {}, "test_target": target,
            "build_summary": state.get("build_summary") or {},
            "unit_test_gate_passed": True,
            "clarification": {} if confirmed else {
                "mode": "test_phase_confirmation", "status": "requires_user_input",
                "message": "全部开发和删除任务已完成，确认后进入测试阶段。",
                "testTarget": target, "testEntryGate": test_entry_gate(lifecycle).model_dump(mode="json", by_alias=True),
                "questions": [],
            },
            "integration_next_action": "integration_test" if confirmed else "await_user_input",
            "repair_iteration": 0, "max_repair_iterations": 3, "repair_return_node": "integration_test",
            "timeline": ["test_phase_confirmation"],
        }
    entity_id = str(state.get("entity_test_entry_id") or "").strip()
    if entity_id:
        # 实体没有独立 Build Unit；只有实体确认节点写入的内部标记和全量门禁
        # 同时成立时，才可复用测试阶段确认入口。
        scope = state.get("build_execution_scope")
        if (
            entity_id != str(state.get("selected_entity_id") or "").strip()
            or not isinstance(scope, dict)
            or scope.get("type") != "data_source"
            or scope.get("targetId") != entity_id
        ):
            return {
                "phase": "test_phase_confirmation", "status": "failed",
                "error": "实体测试确认目标与已确认的实体绑定不一致。",
                "timeline": ["test_phase_confirmation"],
            }
        lifecycle = require_test_entry(workspace_root(state))
        progress = lifecycle.development_artifacts.entities.get(entity_id)
        if progress is None or progress.initial_development_status != "completed":
            return {
                "phase": "test_phase_confirmation", "status": "failed",
                "error": "实体绑定尚未正式确认，不能进入测试阶段。",
                "timeline": ["test_phase_confirmation"],
            }
        submission = state.get("test_phase_confirmation")
        confirmed = (
            isinstance(submission, dict) and submission.get("action") == "confirm"
        )
        return {
            "phase": "test_phase_confirmation",
            "status": "completed" if confirmed else "requires_user_input",
            "test_phase_confirmation": {},
            "test_target": target,
            "clarification": {} if confirmed else {
                "mode": "test_phase_confirmation",
                "status": "requires_user_input",
                "message": "全部开发产物已完成，确认后进入测试阶段。",
                "testEntryGate": test_entry_gate(lifecycle).model_dump(
                    mode="json", by_alias=True
                ),
                "testTarget": target,
                "questions": [],
            },
            "integration_next_action": "integration_test" if confirmed else "await_user_input",
            "repair_iteration": 0,
            "max_repair_iterations": 3,
            "repair_return_node": "integration_test",
            "timeline": ["test_phase_confirmation"],
        }
    build_summary = _completed_build_summary(state)
    if build_summary is None:
        return {
            "phase": "test_phase_confirmation",
            "status": "in_progress",
            "message": "重新核对并完成当前构建产物。",
            "integration_next_action": "build",
            "test_target": target,
            "timeline": ["test_phase_confirmation"],
        }
    if state.get("unit_test_gate_passed") is not True:
        return {
            "phase": "test_phase_confirmation",
            "status": "in_progress",
            "message": "重新执行当前单元测试门禁。",
            "integration_next_action": "unit_test",
            "test_target": target,
            "timeline": ["test_phase_confirmation"],
        }
    # 本轮 Build 成功且单元测试门禁通过时，scope 指向的目标确实已经开发完成。
    # `complete_initial_development` 只能从 execution 认目标：执行记录缺失或已收尾时
    # 它会跳过登记甚至直接抛错，此时必须按 scope 补记完成，否则门禁会把"本轮刚开发完
    # 的目标"继续算作未完成，导致完成数永远少一个、进不了测试阶段的确认门。
    # 补记失败不能阻断确认门，所以单独兜住异常并继续走下面的门禁判定。
    lifecycle: Any = None
    try:
        lifecycle = complete_initial_development(
            workspace_root(state), run_id=str(state.get("active_run_id") or ""),
            build_state=state,
        )
    except ValueError:
        lifecycle = None
    try:
        lifecycle = complete_scope_target_development(
            workspace_root(state),
            scope=state.get("build_execution_scope"),
            run_id=str(state.get("active_run_id") or ""),
            thread_id=str(state.get("active_thread_id") or ""),
        )
    except ValueError:
        if lifecycle is None:
            lifecycle = refresh_development_artifacts(workspace_root(state))
    # 仅前端模式只要求当前页面完成，不让其他接口或实体阻断本轮前端预览。
    gate = (
        TestEntryGate(
            allowed=True, total=1, completed=1, pending=0, inProgress=0,
            blockers=[], reason=None,
        )
        if frontend_only_development(state)
        else test_entry_gate(lifecycle)
    )
    review_files = development_review_files(workspace_root(state))
    # 单个目标完成即结束本轮开发；应用尚未具备测试资格时不创建不可操作的确认门。
    if not gate.allowed:
        return {
            "phase": "test_phase_confirmation",
            "status": "completed",
            "message": "本轮开发已完成，可继续开发其他目标，或描述下一步修改。",
            "development_review_files": review_files,
            "build_summary": build_summary,
            "test_phase_confirmation": {},
            "clarification": {},
            "test_target": target,
            "integration_next_action": "end",
            "timeline": ["test_phase_confirmation"],
        }
    submission = state.get("test_phase_confirmation")
    confirmed = isinstance(submission, dict) and submission.get("action") == "confirm"
    if confirmed and gate.allowed:
        return {
            "test_phase_confirmation": {},
            "development_review_files": review_files,
            "phase": "test_phase_confirmation",
            "status": "completed",
            "build_summary": build_summary,
            "clarification": {},
            "test_target": target,
            "integration_next_action": "integration_test",
            # Build 阶段可能已经消耗过自己的修复次数；进入测试阶段时必须重新
            # 开启独立的集成测试修复预算，不能把开发阶段计数带入 SmallTask。
            "repair_iteration": 0,
            "max_repair_iterations": 3,
            "repair_return_node": "integration_test",
            "timeline": ["test_phase_confirmation"],
        }
    return {
        "phase": "test_phase_confirmation",
        "development_review_files": review_files,
        "status": "requires_user_input",
        "test_phase_confirmation": {},
        "build_summary": build_summary,
        "clarification": {
            "mode": "test_phase_confirmation",
            "status": "requires_user_input",
            "message": (
                "前端代码生成与当前页面检查已完成，确认后仅执行前端测试并启动前端预览，不检查或启动后端。"
                if frontend_only_development(state)
                else (
                    "代码生成与 Build 已完成，单元测试已跳过，确认后将进入测试阶段，执行测试与失败修复。"
                    if state.get("unit_test_decision") == "skip"
                    else "代码生成、Build 与单元测试门禁已完成，确认后将进入测试阶段，执行测试与失败修复。"
                )
                if gate.allowed else f"当前产物初次开发已完成。{gate.reason}"
            ),
            "testEntryGate": gate.model_dump(mode="json", by_alias=True),
            "testTarget": target,
            "questions": [],
        },
        "test_target": target,
        "integration_next_action": "await_user_input",
        "timeline": ["test_phase_confirmation"],
    }


def _failed_project_launch(launch: dict) -> dict:
    """将任一启动阶段失败统一映射为 Workflow 失败结果。"""

    failure_reason = str(launch.get("message") or "未知启动错误。")
    # 失败状态下前端不会自动导航，复用 preview_url 字段传递可见的失败原因。
    launch["preview_url"] = failure_reason
    return {
        "phase": "launch_project",
        "status": "failed",
        "message": f"项目启动失败：{failure_reason}",
        "error": failure_reason,
        "preview_url": failure_reason,
        "launch_result": launch,
        "acceptance_request": {
            "status": "failed",
            "message": f"项目启动失败：{failure_reason}",
            "preview_url": failure_reason,
        },
        "timeline": ["launch_project"],
    }


def acceptance(state: ProjectState) -> dict:
    """执行验收子图，统一承接项目启动与用户验收等待。"""

    return run_acceptance_subgraph(state)


def finalize_project(state: ProjectState) -> dict:
    """用户验收通过后生成版本数据库脚本，再汇总工作流最终完成状态。"""

    from app.services.database_delivery import export_database_scripts

    if state.get("accepted") is not True and state.get("acceptance_decision") != "accepted":
        return {"phase": "finalize_project", "status": "failed", "error": "请先明确通过项目验收，再生成交付产物。",
                "message": "请先明确通过项目验收，再生成交付产物。"}
    try:
        scripts = export_database_scripts(workspace_root(state))
    except (ValueError, OSError) as exc:
        message = f"数据库脚本交付失败：{exc}"
        return {"phase": "finalize_project", "status": "failed", "error": message, "message": message}

    return {
        "phase": "completed",
        "status": "completed",
        "error": "",
        "message": "项目验收完成，数据库脚本已生成：" + "、".join(scripts) if scripts else "项目验收完成。",
        "timeline": ["finalize_project"],
    }

def handle_failure(state: ProjectState) -> dict:
    """保留真实失败原因，避免把已完成节点的成功摘要当作错误。"""

    # message 是各节点共用的结果摘要；只有上游明确失败时才可作为失败原因。
    from app.services.workflow_failure_message import workflow_failure_message

    message = workflow_failure_message(state) or (
        state.get("message") if state.get("status") == "failed" else None
    ) or "Workflow 执行失败，未提供具体错误原因，请查看执行记录。"

    return {
        "phase": "failed",
        "status": "failed",
        "message": message,
        "error": message,
        "timeline": ["handle_failure"],
    }

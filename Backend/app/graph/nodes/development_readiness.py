"""开发目标的入口门禁：删除目标走删除节点，其余目标进入 Endpoint 映射门禁。"""

from __future__ import annotations

from typing import Any

from app.graph.state import ProjectState
from app.graph.nodes.api_design import api_design_readiness_gate
from app.graph.nodes.common import workspace_from_state


def development_readiness_gate(state: ProjectState) -> dict:
    """统一旧显式入口到 Endpoint 字段映射门禁，不再要求独立实体设计。"""

    return api_design_readiness_gate(state)


def delete_development_page_if_deleted(state: ProjectState) -> str:
    """当前变更快照决定页面是否需要清理。"""
    page_id = str(state.get("selectedPageId") or "").strip()
    if not page_id:
        return ""
    workspace = workspace_from_state(state)
    if not workspace:
        return ""
    from app.services.page_deletion import deleted_page_targets

    return page_id if page_id in deleted_page_targets(workspace) else ""


def delete_development_endpoint_if_deleted(state: ProjectState) -> str:
    """接口身份须同时匹配分组和接口编号。"""
    endpoint_id = str(state.get("selected_endpoint_id") or "").strip()
    contract_id = str(state.get("selected_api_contract_id") or "").strip()
    if not endpoint_id or not contract_id:
        return ""
    workspace = workspace_from_state(state)
    if not workspace:
        return ""
    from app.services.endpoint_deletion import deleted_endpoint_targets

    return (
        f"{contract_id}::{endpoint_id}"
        if f"{contract_id}::{endpoint_id}" in deleted_endpoint_targets(workspace)
        else ""
    )


def _execute_deletion(state: ProjectState, target_id: str, contract: str | None = None) -> dict:
    """先校验整批预览，文件和进度登记共用一次可恢复的提交。"""
    from app.services.development_artifacts import complete_scope_target_development
    from app.services.development_deletion import deletion_plan, deletion_sources
    from app.services.deletion_transaction import apply_deletion, deletion_lock
    from app.services.page_development_files import page_scope
    from langgraph.config import get_stream_writer

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        writer = None

    def publish(step: str, message: str) -> None:
        """只有实际进入步骤才发送进度，同一事务内不另建检查点。"""
        if writer:
            writer({"type": "development_deletion.progress", "message": message,
                    "node_name": "delete_development_endpoint" if contract else "delete_development_page",
                    "detail": {"deletionStep": step}})

    workspace = workspace_from_state(state)
    scope = state.get("build_execution_scope")
    if not workspace or not target_id or scope != page_scope(target_id, contract):
        raise ValueError("删除目标与本次执行范围不一致。")
    run_id = str(state.get("active_run_id") or "")
    thread_id = str(state.get("active_thread_id") or "")
    publish("analysis", "正在分析删除范围和关联引用。")
    with deletion_lock(workspace) as root:
        sources = deletion_sources(root, include_backend=bool(contract))
        preview, plan = deletion_plan(root, target_id, contract)
        if preview["digest"] != state.get("deletion_digest"):
            raise ValueError("删除范围已变化，请重新查看并确认删除。")
        if preview["alsoDeletes"] and state.get("confirm_related_deletion") is not True:
            raise ValueError("涉及其他待删除项，请核对范围后确认一起删除。")
        result = {**plan.result, "snapshot": preview["snapshot"], "targets": plan.targets,
                  "referencedBy": plan.referenced_by, "completed": not plan.referenced_by}
        if plan.referenced_by:
            # 已知阻塞只登记原因，不能先把能删的一部分写进工程。
            result.update(files=[], directories=[], routeEntries=[], contractRemoved=False)
            complete_scope_target_development(root, scope=scope, deletion_result=result, run_id=run_id, thread_id=thread_id)
        else:
            publish("cleanup", "正在清理目标代码和专属文件。")
            with apply_deletion(root, plan, run_id=run_id,
                                on_verify=lambda: publish("verification", "正在检查残留引用和保留文件。")):
                # 事务已经逐个复查清理清单。保留源码也须与引用分析时一致，避免漏掉新引用。
                remaining = deletion_sources(root, include_backend=bool(contract))
                for name in plan.originals:
                    sources.pop(name, None)
                    remaining.pop(name, None)
                if sources != remaining:
                    raise ValueError("清理期间其他源码发生变化，请重新分析删除范围。")
                complete_scope_target_development(root, scope=scope, deletion_result=result, run_id=run_id, thread_id=thread_id)
    return result


def delete_development_endpoint(state: ProjectState) -> dict:
    """按接口身份发起已确认的清理。"""
    contract = str(state.get("selected_api_contract_id") or "").strip()
    endpoint = str(state.get("selected_endpoint_id") or "").strip()
    if not contract:
        raise ValueError("接口删除需要明确的接口分组。")
    result = _execute_deletion(state, endpoint, contract)
    return _development_deletion_result(
        state, phase="delete_development_endpoint", result_key="deleted_endpoint_result",
        summary_key="deletedEndpoint", result=result, message=f"已删除接口「{result['endpointLabel']}」。",
    )


def _development_deletion_result(
    state: ProjectState,
    *,
    phase: str,
    result_key: str,
    summary_key: str,
    result: dict[str, Any],
    message: str,
) -> dict:
    """删除类节点统一的收尾：要么产出测试确认门，要么结束本轮并交接开发目标。

    删除没有代码生成，也就没有 Build 任务计划。`test_phase_confirmation` 的前置
    契约要求 `build-task-plan.json`，直接跳过去会被判成"任务计划不完整"并触发自动重试，
    把用户重新带回开发门禁。因此这里自己产出同样的测试确认门，后续仍是
    测试 → 审查 → 验收，只是跳过"确认构建产物"这一步。

    `result_key` / `summary_key` 让页面与接口两种删除共用同一套收尾，同时各自
    保留前端已认识的结果字段名。
    """

    from app.graph.nodes.lifecycle import _test_target_record
    from app.services.development_artifacts import refresh_development_artifacts, test_entry_gate

    workspace = workspace_from_state(state)
    if not result["completed"]:
        # 当前目标仍未完成，但不能把用户锁在一个没有下一步的通用确认页。
        # 与常规部分完成一致：结束当前 Run，保留变更快照与残留引用，交由“继续开发”
        # 卡片展示其它页面/接口；当前目标仍在 testEntryGate.blockers 中，不会被误标完成。
        gate = test_entry_gate(refresh_development_artifacts(workspace))
        target = _test_target_record(state)
        stopped_message = "仍有引用，未修改任何文件。请处理引用后重新确认。"
        return {
            "phase": phase,
            "status": "completed",
            result_key: result,
            "build_summary": {"status": "completed", "message": stopped_message, summary_key: result},
            "clarification": {
                "mode": "development_target_selection",
                "message": stopped_message + (f" {gate.reason}" if gate.reason else ""),
                "testEntryGate": gate.model_dump(mode="json", by_alias=True),
                "referencedBy": result.get("referencedBy") or [],
            },
            "test_target": target,
            "integration_next_action": "end",
            "message": stopped_message,
            "timeline": [phase],
        }
    gate = test_entry_gate(refresh_development_artifacts(workspace))
    target = _test_target_record(state)
    if not gate.allowed:
        # 其余产物还没开发完：与常规开发节点一致，结束本轮并引导用户继续开发其他目标。
        stopped_message = f"{message} 本轮开发已完成，可继续开发其他目标。"
        return {
            "phase": phase,
            "status": "completed",
            result_key: result,
            "build_summary": {"status": "completed", "message": stopped_message, summary_key: result},
            "clarification": {
                "mode": "development_target_selection",
                "message": gate.reason or "仍有产物未完成开发，请继续开发其它目标。",
                "testEntryGate": gate.model_dump(mode="json", by_alias=True),
            },
            "test_target": target,
            "integration_next_action": "end",
            "message": stopped_message,
            "timeline": [phase],
        }
    submission = state.get("test_phase_confirmation")
    confirmed = isinstance(submission, dict) and submission.get("action") == "confirm"
    return {
        "phase": "test_phase_confirmation",
        "status": "completed" if confirmed else "requires_user_input",
        result_key: result,
        "build_summary": {"status": "completed", "message": message, summary_key: result},
        "unit_test_gate_passed": True,
        "test_phase_confirmation": {},
        "test_target": target,
        "clarification": {} if confirmed else {
            "mode": "test_phase_confirmation",
            "status": "requires_user_input",
            "message": message + "全部开发产物已完成，确认后进入测试阶段。",
            "testEntryGate": gate.model_dump(mode="json", by_alias=True),
            "testTarget": target,
            "questions": [],
        },
        # 已确认则直接进入集成测试；否则停在确认门等待用户点击。
        "integration_next_action": "integration_test" if confirmed else "await_user_input",
        "repair_iteration": 0,
        "max_repair_iterations": 3,
        "repair_return_node": "integration_test",
        "timeline": [phase],
        "message": message,
    }


def delete_development_page(state: ProjectState) -> dict:
    """清理页面代码、路由和设计稿，重新扫描其它文件中的跳转和导入。"""
    page_id = str(state.get("selectedPageId") or "").strip()
    result = _execute_deletion(state, page_id)
    return _development_deletion_result(
        state, phase="delete_development_page", result_key="deleted_page_result",
        summary_key="deletedPage", result=result, message=f"已删除页面「{result['pageLabel']}」。",
    )

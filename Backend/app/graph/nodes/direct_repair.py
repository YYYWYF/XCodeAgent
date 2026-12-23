"""自由对话测试失败后的有界自动修复节点。"""

from __future__ import annotations

from typing import Any

from app.graph.state import ProjectState
from app.services.direct_modification import coding_path_allowed, coding_request_with_answers, coding_write_roots
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.services.direct_repair import authorized_direct_repair_paths


def direct_modification_repair(state: ProjectState) -> dict[str, Any]:
    """将本轮失败证据和精确写入范围直接交给二次修改 Coding Agent。"""
    from app.graph.nodes.direct_modification import execute_coding

    iteration = max(0, int(state.get("repair_iteration") or 0))
    limit = max(1, int(state.get("max_repair_iterations") or 3))
    paths = authorized_direct_repair_paths(state)
    if paths:
        # 原始诊断失效时不能仅依靠追加路径启动返修。
        roots = coding_write_roots(
            coding_request_with_answers(state),
            frontend_only=is_frontend_only_workspace(state.get("workspace") or state.get("workspace_path")),
        )
        paths = list(dict.fromkeys(
            path for path in [*paths, *state.get("direct_repair_approved_paths", [])]
            if coding_path_allowed(path, allowed_roots=roots)
        ))
    if iteration >= limit or not paths or not state.get("revision_requests"):
        return {
            "phase": "direct_modification_repair", "status": "failed",
            "message": "已达到自动修复轮数上限。" if iteration >= limit else "缺少可验证的失败证据或修复文件范围。",
            "integration_next_action": "handle_failure", "timeline": ["direct_modification_repair"],
        }
    update = execute_coding(state, repair_paths=paths)
    return {
        **update,
        "repair_iteration": iteration if update["status"] == "requires_user_input" else iteration + 1,
        "integration_next_action": "validate_direct_fix" if update["status"] == "in_progress" else "handle_failure",
    }

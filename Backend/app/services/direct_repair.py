"""自由对话自动修复的确定性路径校验。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.direct_modification import APPLICATION_ROOTS, coding_path_allowed
from app.services.direct_restart_diagnostics import verified_restart_repair_path
from app.services.direct_validation import direct_frontend_diagnostic_paths


def authorized_direct_repair_paths(state: dict[str, Any]) -> list[str]:
    """从真实差异或当前重启诊断提取本轮自动修复的精确授权路径。"""

    paths: list[str] = []

    def add(path: Any) -> None:
        """仅接受真实差异或诊断定位的安全精确路径。"""
        normalized = _normalize_path(path)
        if coding_path_allowed(normalized) and normalized not in paths:
            paths.append(normalized)

    # 重启可能暴露另一工程层的故障，只交给诊断定位的文件，避免继承无关的修改范围。
    for request in direct_repair_dict_list(state.get("revision_requests")):
        check = request.get("failed_check") or {}
        restart_paths = check.get("restart_repair_paths")
        if not isinstance(restart_paths, list):
            continue
        workspace = str(state.get("workspace") or state.get("workspace_path") or "").strip()
        owner = check.get("repair_owner")
        if workspace and owner in APPLICATION_ROOTS:
            root = Path(workspace).expanduser().resolve()
            for raw in restart_paths:
                if isinstance(raw, str) and verified_restart_repair_path(root, owner, raw) == raw:
                    add(raw)
        return paths

    for change_set in direct_repair_dict_list(state.get("direct_code_change_sets")):
        for item in direct_repair_dict_list(change_set.get("files")):
            add(item.get("path"))

    # 编译门禁可修复本轮之前已存在的源码错误，诊断解析仍保持精确文件授权。
    for path in direct_frontend_diagnostic_paths(state):
        add(path)
    return paths


def direct_repair_dict_list(value: Any) -> list[dict[str, Any]]:
    """从任意状态值提取字典列表并保持有界结构。"""

    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _normalize_path(value: Any) -> str:
    """统一 Agent 产生的相对路径格式。"""

    return str(value or "").strip().replace("\\", "/")

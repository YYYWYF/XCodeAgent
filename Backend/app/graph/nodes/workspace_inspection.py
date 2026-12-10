from __future__ import annotations

import logging
from typing import Any

from langgraph.config import get_stream_writer

logger = logging.getLogger(__name__)

from app.graph.state import ProjectState
from app.services.code_graph.manager import get_code_graph_manager
from app.services.workspace_inspector import inspect_workspace as inspect_workspace_service
from app.services.workspace_inspector import snapshot_hash
from app.workspace.spec_documents import workspace_root
from app.workspace.workspace_snapshot_documents import workspace_snapshot_cache_root


def inspect_workspace(
    state: ProjectState, *, progress_node: str = "inspect_workspace",
) -> dict:
    """扫描用户工作区；内部调用由调用方明确指定进度所属的主节点。"""

    return _scan_workspace(state, node_name="inspect_workspace", progress_node=progress_node)


def scan_workspace_code(state: ProjectState) -> dict:
    """扫描快速修改流的用户工作区，复用正式流的索引和降级策略。"""

    return _scan_workspace(state, node_name="scan_workspace_code", progress_node="scan_workspace_code")


def _scan_workspace(state: ProjectState, *, node_name: str, progress_node: str) -> dict[str, Any]:
    """执行一次共享工作区扫描；没有显式 workspaceRoot 时完全跳过 CRG。"""

    root = workspace_root(state)
    has_explicit_workspace = bool(
        str(state.get("workspace") or state.get("workspace_path") or "").strip()
    )
    writer = _stream_writer()

    def on_progress(progress: Any) -> None:
        """把扫描详情挂到调用方的主节点，不能把内部活动伪装成 Workflow 切换。"""

        detail = progress.as_dict() if hasattr(progress, "as_dict") else {}
        writer(
            {
                "type": "workspace_inspection.progress",
                "node_name": progress_node,
                "message": str(detail.get("message") or "正在扫描用户工作区代码…"),
                "detail": detail,
            }
        )

    provider = get_code_graph_manager() if has_explicit_workspace else None
    snapshot, snapshot_path, cache_hit = inspect_workspace_service(
        root,
        cache_root=workspace_snapshot_cache_root(state),
        code_graph_provider=provider,
        on_progress=on_progress,
    )
    return {
        "phase": node_name,
        "status": "completed",
        "message": str(
            ((snapshot.get("code_graph") or {}).get("message"))
            or "代码扫描完成，已建立工作区代码索引。"
        ),
        "workspace_snapshot_summary": _snapshot_summary(snapshot),
        "workspace_snapshot_path": snapshot_path,
        "workspace_snapshot_hash": snapshot_hash(snapshot),
        "workspace_revision": str(snapshot.get("workspace_revision") or ""),
        "timeline": [
            f"{node_name}:cache_hit" if cache_hit else node_name
        ],
    }


def _snapshot_summary(snapshot: dict) -> dict:
    return {
        "schema_version": snapshot.get("schema_version"),
        "workspace_revision": snapshot.get("workspace_revision"),
        "tech_stack": snapshot.get("tech_stack", []),
        "entrypoints": snapshot.get("entrypoints", []),
        "project_roots": snapshot.get("project_roots", []),
        "file_manifest": snapshot.get("file_manifest", {}),
        "code_graph": {
            key: value
            for key, value in (snapshot.get("code_graph") or {}).items()
            if key
            in {
                "provider",
                "providerVersion",
                "status",
                "reason",
                "available",
                "buildType",
                "filesIndexed",
                "symbolsIndexed",
                "relationsIndexed",
                "languages",
                "nodesByKind",
                "relationsByKind",
                "sampleSymbols",
                "warningCount",
                "warnings",
                "message",
                "durationMs",
                "cacheHit",
            }
        },
    }


def _stream_writer() -> Any:
    """获取 LangGraph custom writer，单元测试或非 Graph 调用时使用空实现。"""

    try:
        return get_stream_writer()
    except RuntimeError:
        return lambda _event: None

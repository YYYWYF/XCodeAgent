"""页面和接口共用本轮删除身份、确认范围与复查结果。"""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.domain.development_artifacts import DeletionReceipt, DevelopmentArtifactProgress
from app.services.development_change_snapshot import read_change_snapshot


@dataclass
class CleanupPlan:
    """页面和接口共用的本次精确清单，写入和复查不再猜测已删除代码的归属。"""

    targets: list[tuple[str | None, str]]
    result: dict
    edits: dict[Path, str | None] = field(default_factory=dict)
    directories: list[str] = field(default_factory=list)
    referenced_by: list[str] = field(default_factory=list)
    originals: dict[str, str] = field(default_factory=dict)
    folders: list[str] = field(default_factory=list)


def snapshot_identity(snapshot: dict) -> str:
    """用正式快照的分支、变更和发布时间隔离上轮同名目标。"""
    return json.dumps([snapshot.get(k) for k in ("sourceBranch", "changeId", "writtenAt")])


def current_receipt(snapshot: dict, progress: DevelopmentArtifactProgress | None) -> DeletionReceipt | None:
    """只有同一轮真实执行的复查结论可以影响进度。"""
    receipt = progress.deletion_receipt if progress else None
    return receipt if receipt and receipt.snapshot == snapshot_identity(snapshot) else None


def is_deletion(snapshot: dict, target_id: str, contract: str | None = None) -> bool:
    """接口使用完整分组和接口身份，绝不依靠名称或错误描述猜测。"""
    entries = snapshot.get("endpoints" if contract else "pages")
    if contract and isinstance(entries, dict):
        entries = entries.get(contract)
    return isinstance(entries, dict) and entries.get(target_id) == "deleted"


def deletion_flow(snapshot: dict, progress: DevelopmentArtifactProgress | None) -> dict:
    """删除只看本次复查，不读取开发计划、字段映射或单测决定。"""
    receipt = current_receipt(snapshot, progress)
    if receipt and receipt.status == "completed":
        return {"stage": "completed", "status": "completed", "action": None}
    return {"stage": "deletion", "status": "blocked" if receipt else "pending", "action": "delete"}


def checked_path(root: Path, path: Path) -> Path:
    """只访问工作区内的普通路径，拒绝穿越符号链接、Windows 连接点和父目录。"""
    relative = path.relative_to(root)
    if not relative.parts or ".." in relative.parts or not path.resolve().is_relative_to(root):
        raise ValueError("删除路径不在当前工作区内。")
    current = root
    for part in relative.parts:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"删除范围包含链接，请先核对 {relative.as_posix()}")
    if path.is_file() and path.stat().st_nlink != 1:
        raise ValueError(f"删除范围包含共享文件，请先核对 {relative.as_posix()}")
    return path


def deletion_sources(root: Path, *, include_backend: bool) -> dict[str, bytes]:
    """仅在执行时核对引用分析覆盖的源码，预览和刷新不做全量校验。"""
    scopes = {"frontend/src": {".js", ".jsx", ".ts", ".tsx", ".json"}}
    if include_backend:
        scopes["backend/src/main"] = {".java", ".xml"}
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(checked_path(root, path).read_bytes()).digest()
        for folder, suffixes in scopes.items() for path in checked_path(root, root / folder).rglob("*")
        if path.suffix.lower() in suffixes and path.is_file()
    }


def deletion_preview(root: Path, target_id: str, contract: str | None = None) -> dict[str, Any]:
    """只向客户端公开范围和确认摘要，具体写入内容保留在服务端。"""
    return deletion_plan(root, target_id, contract)[0]


def deletion_plan(root: Path, target_id: str, contract: str | None = None) -> tuple[dict, CleanupPlan]:
    """从本轮删除范围展开依赖，只有也待删除的引用方可进入同一次明确确认。"""
    from app.services.endpoint_deletion import preview_endpoint_deletion, deleted_endpoint_targets
    from app.services.page_deletion import (
        preview_page_deletion, deleted_page_targets, page_directory_name, PAGES_DIR_RELATIVE, ROUTES_FILE_RELATIVE,
    )
    root = root.resolve()
    snapshot = read_change_snapshot(root) or {}
    if not is_deletion(snapshot, target_id, contract):
        raise ValueError("当前产物不属于本轮删除范围，请刷新应用产物。")
    labels = deleted_page_targets(root)
    pending = {PAGES_DIR_RELATIVE / page_directory_name(key): key for key in labels}
    plan = CleanupPlan([(contract, target_id)], {})
    references = set()
    related = []
    if contract:
        endpoint = preview_endpoint_deletion(root, contract, target_id)
        plan.result = endpoint.to_payload()
        plan.edits.update(endpoint.edits)
        if endpoint.backend_module:
            plan.directories.append(endpoint.backend_module)
        references.update(endpoint.referenced_by)
        if endpoint.contract_removed:
            names = deleted_endpoint_targets(root)
            for key in sorted(snapshot["endpoints"][contract]):
                if key != target_id:
                    plan.targets.append((contract, key))
                    related.append(names.get(f"{contract}::{key}", key))
    pages = [] if contract else [target_id]
    routes = root / ROUTES_FILE_RELATIVE
    while True:
        # 只纳入实际引用当前目标的待删页面；其余删除任务仍需单独确认。
        for path in sorted(references):
            other = pending.get(Path(path).parent)
            if not other:
                other = next((key for folder, key in pending.items() if folder in Path(path).parents), None)
            if other and other not in pages:
                pages.append(other)
                plan.targets.append((None, other))
                related.append(labels[other])
        if not pages:
            break
        key = pages.pop(0)
        pending.pop(PAGES_DIR_RELATIVE / page_directory_name(key), None)
        page = preview_page_deletion(root, key, routes=plan.edits.get(routes))
        if not plan.result:
            plan.result = page.to_payload()
        plan.directories.extend(page.directories)
        plan.edits.update(page.edits)
        references.update(page.referenced_by)
    plan.referenced_by = sorted(path for path in references
                                if not any(Path(d) in Path(path).parents for d in plan.directories))
    files = {path.relative_to(root).as_posix(): hashlib.sha256(content.encode("utf-8")).hexdigest()
             if content is not None else None for path, content in plan.edits.items()}
    paths = list(plan.edits)
    for name in plan.directories:
        folder = checked_path(root, root / name)
        paths.extend([folder, *folder.rglob("*")])
    for path in paths:
        name = checked_path(root, path).relative_to(root).as_posix()
        if path.is_dir():
            plan.folders.append(name)
        elif path.is_file():
            plan.originals[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            raise ValueError(f"清理范围内的路径不可用：{name}")
    plan.folders.sort()
    data = {"files": sorted(files), "directories": sorted(plan.directories),
            "referencedBy": plan.referenced_by, "alsoDeletes": related}
    identity = [snapshot_identity(snapshot), plan.targets, data, files, plan.originals, plan.folders]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()
    return {**data, "digest": digest, "snapshot": snapshot_identity(snapshot)}, plan


def deletion_overview(root: Path, target_id: str, contract: str | None = None) -> dict | None:
    """删除也使用开发概览的任务和关联文件，只有本轮删除回执可以证明完成。"""
    from app.services.application_lifecycle import load_application_lifecycle
    from app.services.development_artifacts import reconcile_development_artifacts
    from app.services.endpoint_deletion import _technical_endpoints
    from app.services.page_deletion import deleted_page_targets

    snapshot = read_change_snapshot(root) or {}
    if not is_deletion(snapshot, target_id, contract):
        return None
    lifecycle = load_application_lifecycle(root)
    if lifecycle:
        lifecycle = reconcile_development_artifacts(root, lifecycle)
    if not lifecycle or lifecycle.development_artifacts.catalog_error:
        raise ValueError("开发目录尚不可用，请刷新后再确认删除。")
    artifacts = lifecycle.development_artifacts
    progress = (artifacts.endpoints.get(contract, {}).get(target_id) if contract else artifacts.pages.get(target_id))
    flow = deletion_flow(snapshot, progress)
    completed = flow["stage"] == "completed"
    preview = {"files": [], "directories": [], "referencedBy": []}
    files = []
    if not completed:
        try:
            preview, plan = deletion_plan(root, target_id, contract)
            files = [{"path": name, "taskIds": ["cleanup"]} for name in sorted(plan.originals)]
        except (ValueError, OSError) as exc:
            # 预演出错仍保留开发步骤和重新检查入口，不能凭空给出可执行的空清单。
            flow.update(status="failed", failureReason=str(exc))
        else:
            if plan.referenced_by:
                flow.update(status="blocked", failureReason="以下文件仍有引用，请处理后重新检查。\n"
                            + "\n".join(plan.referenced_by))
            else:
                flow.update(status="pending")
    titles = {"analysis": "核对删除范围和关联引用",
              "cleanup": "清理接口实现和专属文件" if contract else "清理页面代码、路由和设计稿",
              "verification": "复查残留引用和保留文件"}
    tasks = [{"id": step, "title": title, "description": "", "owner": "", "unitId": target_id,
              "scope": "endpoint" if contract else "page", "dependencies": [], "updatedAt": "",
              "status": "completed" if completed else flow["status"] if step == "analysis" else "pending",
              "failureReason": flow.get("failureReason", "") if step == "analysis" else ""}
             for step, title in titles.items()]
    overview: dict[str, Any] = {
        "progress": progress.model_dump(by_alias=True, mode="json") if progress else None,
        "flow": flow, "tasks": tasks, "files": files, "issues": {}, "taskPlanAvailable": False,
        "deletion": preview,
    }
    if contract:
        endpoint = _technical_endpoints(root).get(contract, {}).get(target_id, {})
        overview["endpoint"] = {
            "apiContractId": contract, "endpointId": target_id, "contractName": endpoint.get("contractName") or contract,
            "name": endpoint.get("name") or target_id, "method": endpoint.get("method") or "",
            "path": endpoint.get("path") or "", "summary": endpoint.get("summary") or "", "contractSummary": None,
        }
    else:
        overview.update({"page": {"id": target_id, "name": deleted_page_targets(root)[target_id],
            "path": "", "description": "", "goal": "", "access": "", "actions": [], "businessRules": [],
            "acceptanceCriteria": [], "informationItems": [], "confirmationStatus": "confirmed"},
            "endpoints": [], "entities": []})
    return overview

"""页面修复的文件申请、磁盘复核和本次修复专用设计切片。"""

from copy import deepcopy
import os
from pathlib import Path, PurePosixPath

from app.services.build_repair_addition import _scope_claims_path
from app.services.build_task_planner import _task_declared_paths
from app.services.engineering_acceptance import ensure_engineering_acceptance
from app.services.frontend_design_compilation import writable_design_files
from app.services.frontend_design_contracts import design_source_path, slice_digest
from app.services.frontend_design_verification import read_design_source
from app.services.page_identity import canonical_page_entry_path
from app.services.template_state import load_template_state
from app.workspace.frontend_design_documents import design_digest


def is_design_page(task: dict) -> bool:
    """只允许已绑定页面详细设计的前端页面申请私有文件。"""
    return (task.get("owner") == "frontend" and bool((task.get("frontend_design") or {}).get("entry"))
            and [item.get("kind") for item in task.get("deliverables", [])] == ["frontend.page"])


def _page_path(root: Path, entry: str, name: str) -> Path:
    """复用前端文件和模板边界，目录按路径组件匹配，拒绝宿主路径与大小写别名。"""
    from app.agents.frontend.task_packet import PAGE, _business_path
    from app.services.unit_candidate_platform_rules import _is_platform_managed_path

    if (not isinstance(name, str) or not name.isprintable() or len(name) > 1024
            or not PurePosixPath(name).is_relative_to(PurePosixPath(entry).parent)
            or not _business_path("/" + name, PAGE) or _is_platform_managed_path(name)):
        raise ValueError(f"修复只能申请本页面目录中的私有源码：{name}。")
    return design_source_path(root, name)


def _signature(root: Path, path: str) -> dict:
    """绑定实际文件身份和原始内容，等待期间替换同名文件也需重新申请。"""
    target = design_source_path(root, path)
    before = target.stat()
    digest = design_digest(read_design_source(root, path))
    if not before.st_ino or not os.path.samestat(before, target.stat()):
        raise ValueError(f"修复文件身份已变化：{path}。")
    return {"device": str(before.st_dev), "inode": str(before.st_ino), "digest": digest}


def check_page_files(parent: dict, changes: list, workspace: Path, tasks: list, *, repair_id="") -> list[dict]:
    """提案、确认与派发均从父任务和当前磁盘推导同一份精确授权。"""
    if not is_design_page(parent) or not workspace or not changes:
        raise ValueError("未找到可申请文件授权的前端页面。")
    root = Path(workspace).resolve(strict=True)
    design = parent["frontend_design"]
    entry = design["entry"]
    if entry != canonical_page_entry_path(design["id"]) or parent["unit_id"] != f"page:{design['id']}":
        raise ValueError("前端页面入口与原任务身份不一致。")
    writable = writable_design_files(design)
    if set(writable) != set(parent["target_files"]) or set(writable) != set(parent["allowed_paths"]):
        raise ValueError("原任务文件与前端详细设计不一致。")
    template = load_template_state(root)
    reserved = [item["target"] for key in ("installedArtifacts", "managedContributions")
                for item in template.get(key, {}).values() if isinstance(item.get("target"), str)]
    for task in tasks:
        if task["id"] not in {parent["id"], repair_id}:
            reserved.extend(_task_declared_paths(task))
            reserved.extend(item["path"] for item in (task.get("frontend_design") or {}).get("files", []))
    declared = {item["path"]: item for item in design["files"]}
    spellings = {}
    result = []
    touched = set()
    for change in changes:
        if not isinstance(change, dict):
            raise ValueError("修复文件申请格式无效。")
        op, path = change.get("operation"), change.get("path")
        target = _page_path(root, entry, path)
        description = change.get("description")
        if (op not in ("add", "modify", "rename") or not isinstance(description, str)
                or not description.strip() or not description.isprintable() or len(description) > 500):
            raise ValueError("页面扩权必须说明每个文件的操作和用途。")
        if path in writable or path in touched or any(_scope_claims_path(p, path) for p in reserved):
            raise ValueError(f"文件已授权、归属冲突或受模板管理：{path}。")
        touched.add(path)
        if target.exists() != (op == "modify") or (path in declared and op != "modify"):
            raise ValueError(f"申请的文件操作与当前磁盘不符：{path} / {op}。")
        item = {"operation": op, "path": path, "description": description}
        if op == "modify":
            item["baseline"] = _signature(root, path)
        if op == "rename":
            source = change.get("from")
            origin = _page_path(root, entry, source)
            if (source not in writable or source in touched or source == entry or origin.parent != target.parent
                    or any(row["path"] == source for row in design["exports"])
                    or any(_scope_claims_path(p, source) for p in reserved)):
                raise ValueError("只可在同一目录重命名本页已授权的私有文件。")
            touched.add(source)
            item.update({"from": source, "baseline": _signature(root, source)})
        result.append(item)
    # 新目录可能尚不存在，磁盘无法发现同批次中的大小写冲突和文件/目录冲突。
    names = set(declared) | {item["path"] for item in result}
    for name in names:
        for part in (PurePosixPath(name), *PurePosixPath(name).parents):
            key = str(part)
            if spellings.setdefault(key.casefold(), key) != key or key != name and key in names:
                raise ValueError(f"文件或目录路径冲突：{name}。")
    if len(names) - sum(item["operation"] == "rename" for item in result) > 32:
        raise ValueError("修复后页面文件数量超出详细设计上限。")
    return result


def page_repair_proposal(plan: dict, parent: dict, workspace: Path | None, tasks: list, result: dict) -> tuple[dict, list]:
    """按实际操作识别扩权，不能凭模型声明的决策或文字取得路径权限。"""
    if not is_design_page(parent) or plan.get("decision") not in ("repair", "requires_user_confirmation"):
        return plan, []
    boundaries = plan.get("boundaries") or {}
    requests = plan.get("repair_tasks") or []
    if not isinstance(boundaries, dict) or not isinstance(requests, list) or len(requests) > 1:
        raise ValueError("前端修复申请格式无效。")
    # 业务资源与正式合同沿原流程处理，不与文件放权混合。
    resources = boundaries.get("requested_resources") or boundaries.get("requestedResources")
    changes = []
    for request in requests:
        if not isinstance(request, dict) or not isinstance(request.get("change_scope", []), list):
            raise ValueError("修复任务缺少精确文件操作。")
        for item in request.get("change_scope", []):
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ValueError("修复文件路径无效。")
            if item.get("operation") not in ("add", "modify", "rename"):
                raise ValueError("前端修复不允许删除文件。")
            if item["path"] not in parent["target_files"] or item["operation"] == "rename":
                changes.append(item)
    requested = boundaries.get("requestedPaths") or boundaries.get("requested_paths") or boundaries.get("allowed_paths") or []
    if (not isinstance(requested, list) or any(path not in parent["target_files"] and
            path not in [item["path"] for item in changes] for path in requested)):
        raise ValueError("新增授权必须列出每个文件的精确操作与用途。")
    if not changes and not boundaries.get("requested_add"):
        if resources or result.get("failure_category") == "contract_mismatch":
            return plan, []
        # 空清单也不能产生无具体路径的确认框。只交回原文件，并保留原业务和工程验收。
        return {**plan, "decision": "repair", "repair_tasks": requests or [{}]}, []
    if (resources or boundaries.get("requested_add") or len(requests) != 1
            or not isinstance(plan.get("reason"), str) or not plan["reason"].strip()):
        raise ValueError("请单独说明本页原文件无法修复的原因和所需文件，不得混合业务范围变更。")
    files = check_page_files(parent, changes, workspace, tasks, repair_id=result["task_id"])
    return {**plan, "decision": "requires_user_confirmation"}, files


def validate_page_approval(parent: dict, files: list, workspace: Path, tasks: list, *, repair_id="") -> None:
    """核对仍失败的父任务、待批准操作及文件基线，防止使用过期权限。"""
    current = next((item for item in tasks if item["id"] == parent["id"]), None)
    keys = ("owner", "unit_id", "frontend_design", "target_files", "allowed_paths", "change_scope", "deliverables")
    if (not current or current.get("status") != "failed"
            or any(current.get(key) != parent.get(key) for key in keys)
            or check_page_files(current, files, workspace, tasks, repair_id=repair_id) != files):
        raise ValueError("页面任务或文件已变化，本次修复授权已失效。")


def page_scope_description(files: list[dict]) -> str:
    """展示实际要授权的操作，重命名同时列出原路径和新路径。"""
    labels = {"add": "新增", "modify": "修改", "rename": "重命名"}
    return "。".join(f"{labels[item['operation']]} {item['from'] + ' → ' if 'from' in item else ''}"
                    f"{item['path']}（{item['description']}）" for item in files)


def expanded_page(parent: dict, files: list[dict]) -> dict:
    """仅派生授权后的页面实施切片，保留入口、依赖、业务预期及正式父任务。"""
    page = deepcopy(parent)
    design = page["frontend_design"]
    renamed = {item["from"]: item["path"] for item in files if "from" in item}
    records = {item["path"]: item for item in design["files"]}
    for item in files:
        path = item["path"]
        record = records.pop(item.get("from", path), None)
        if record is None:
            record = {"responsibility": item["description"]}
            design["files"].append(record)
        record.update(path=path, operation="add" if item["operation"] == "add" else "modify")
    for edge in design["required_imports"]:
        for key in ("from", "to"):
            edge[key] = renamed.get(edge[key], edge[key])
    design["slice_digest"] = slice_digest(design)
    targets = list(writable_design_files(design))
    page.update(target_files=targets, allowed_paths=targets)
    # 扩权时仍可修改原页面入口和调用方。旧路径随改名撤销，差异验收按新文件计。
    extra = {item["path"]: item for item in files}
    page["change_scope"] = [
        {"path": path, "description": extra[path]["description"],
         "operation": "modify" if extra[path]["operation"] == "modify" else "add"}
        if path in extra else {"path": path, "operation": operation, "description": "保留原页面授权，按需接入修复。"}
        for path, operation in writable_design_files(design).items()
    ]
    page["deliverables"][0]["paths"] = targets
    for check in page.get("business_acceptance_checks", []):
        original = check.get("target_paths", [])
        if any(path in parent["target_files"] for path in original):
            check["target_paths"] = list(dict.fromkeys([*(renamed.get(path, path) for path in original),
                                                       *(item["path"] for item in files)]))
    return ensure_engineering_acceptance(page)

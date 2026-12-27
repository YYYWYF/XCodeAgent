"""待确认任务只接受受限的文件纠错，授权和验收始终由平台派生。"""

from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.backend_module_candidate import _file_path
from app.services.backend_module_paths import PlanningPaths, planned_file_exists
from app.services.build_task_repair_contract import recompile_file_acceptance
from app.services.unit_candidate_platform_rules import _is_platform_managed_path


class FileChange(BaseModel):
    """按原路径定位单条操作，不接收模型提交的整份权限清单。"""
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=1024)
    new_path: str | None = Field(default=None, min_length=1, max_length=1024)
    operation: Literal["add", "modify"]


def _check_target(task, root, old, new, operation):
    """只纠正原任务的文件定位，不能借此移走已有文件或改写其他工程。"""
    if old == new:
        return
    unit = task["unit_id"]
    if unit == "frontend:api-client":
        raise ValueError("API 客户端路径由接口契约确定，不能改到其他文件。")
    if _is_platform_managed_path(new):
        raise ValueError("不能将任务指向平台管理的文件。")
    source, target = PurePosixPath(old), PurePosixPath(new)
    if (source.name.casefold() != target.name.casefold() or source.parts[:2] != target.parts[:2]
            or target.parts[:2] != (task["owner"], "src")):
        raise ValueError("只能纠正当前工程内同名文件的路径，不能替换任务职责。")
    if unit.startswith("backend:module:"):
        refs = task["source_refs"]
        _file_path(new, refs["backend_stage"], refs["source_types"])
    try:
        if operation != "modify" or not planned_file_exists(root, new):
            raise ValueError(f"新路径必须指向工作区里的真实文件：{new}")
        if old.casefold() != new.casefold() and planned_file_exists(root, old):
            raise ValueError(f"原文件仍存在，不能通过路径纠错移除其职责：{old}")
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法核实待调整的文件路径。") from exc


def apply_file_changes(plan, registry, edits, context, compilation, instruction):
    """同步目标、授权、交付物和只读骨架引用，再重编译受影响的验收。"""
    root = Path(context.workspace).resolve()
    index = PlanningPaths(context.workspace_snapshot, root)
    replacements = {}
    for edit in edits:
        if not edit.file_changes:
            continue
        task = registry[edit.id]
        if (edit.id not in plan["planning_provenance"]["new_task_ids"] or task.get("platform_executor")
                or task.get("frontend_design") or task["unit_id"].startswith(("page:", "frontend:shared:"))):
            raise ValueError("不能直接修改复用任务、平台任务或详细设计绑定的文件，请通过对应规划调整。")
        changes = {item["path"]: item for item in task["change_scope"]}
        if set(changes) != set(task["target_files"]) or set(changes) != set(task["allowed_paths"]):
            raise ValueError("任务的执行范围与文件授权不一致，请重新生成任务。")
        paths = {}
        for change in edit.file_changes:
            old = change.path
            new = change.new_path or old
            if old not in changes or old in paths or changes[old]["operation"] not in {"add", "modify"}:
                raise ValueError("文件调整必须指向原任务中唯一的新增或修改操作。")
            _check_target(task, root, old, new, change.operation)
            if new != old and new not in instruction and set(index.same_name_paths(old)) - {new}:
                raise ValueError(f"存在多个同名文件，请在修改要求里指定完整路径：{PurePosixPath(old).name}")
            if old == new and change.operation == changes[old]["operation"]:
                raise ValueError("文件路径和操作未发生变化。")
            if new != old and any(new in other.get("target_files", ()) and other["unit_id"] != task["unit_id"]
                                  for other in registry.values()):
                raise ValueError(f"文件已由其他任务单元负责：{new}")
            paths[old] = new
            changes[old].update(path=new, operation=change.operation)
        if len({item["path"].casefold() for item in changes.values()}) != len(changes):
            raise ValueError("调整后同一任务存在重复文件。")
        for name in ("target_files", "allowed_paths", "lock_scope"):
            if name in task:
                task[name] = [paths.get(path, path) for path in task[name]]
        for item in task["deliverables"]:
            item["paths"] = [paths.get(path, path) for path in item["paths"]]
        if task["owner"] == "frontend":
            from app.agents.frontend.task_packet import _target_operations, task_kind
            _target_operations(task, task_kind(task))
        if task.get("source_refs", {}).get("backend_stage") == "foundation":
            replacements.update({path: new for path, new in paths.items() if path != new})
        registry[edit.id] = recompile_file_acceptance(plan["task_registry"][edit.id], task, compilation)
    if replacements:
        for key in plan["planning_provenance"]["new_task_ids"]:
            refs = registry[key].get("source_refs", {})
            if registry[key].get("status") == "pending" and refs.get("foundation_paths"):
                refs["foundation_paths"] = sorted({replacements.get(path, path) for path in refs["foundation_paths"]})


def revision_summary(before, after):
    """对比落盘前后的任务数据，禁止把模型声称的修复当成实际结果。"""
    old, new = before["task_registry"], after["task_registry"]
    changed = []
    fields = set()
    files = []
    added, removed = [], []
    for key in dict.fromkeys([*new, *old]):
        left, right = old.get(key, {}), new.get(key, {})
        previous, current = left.get("approved_revision", {}), right.get("approved_revision", {})
        labels = [label for name, label in (("title", "标题"), ("description", "说明"), ("dependencies", "依赖"),
                  ("frontend_design", "详细设计")) if left.get(name) != right.get(name)]
        labels.extend(label for name, label in (("steps", "步骤"), ("acceptance", "补充验收"))
                      if previous.get(name, []) != current.get(name, []))
        if left.get("source_refs", {}).get("foundation_paths") != right.get("source_refs", {}).get("foundation_paths"):
            labels.append("基础文件引用")
        added.extend({"taskId": key, "text": step} for step in current.get("steps", [])
                     if step not in previous.get("steps", []))
        removed.extend(step for step in previous.get("steps", []) if step not in current.get("steps", []))
        a, b = ({item["path"]: item["operation"] for item in task.get("change_scope", ())}
                for task in (left, right))
        if a != b:
            labels.append("文件操作")
            for path in dict.fromkeys([*a, *b]):
                if a.get(path) != b.get(path):
                    files.append((path, a.get(path), b.get(path)))
        if labels:
            changed.append(key)
            fields.update(labels)
    if not changed:
        raise ValueError("本次调整未产生实际变化，请补充修改要求。")
    message = "已调整" + "、".join(sorted(fields)) + "，文件范围和操作未变。"
    if files:
        actions = {"add": "新增", "modify": "修改", "delete": "删除", None: "不涉及"}
        details = [f"{path}（{actions[src]} → {actions[dst]}）" for path, src, dst in files[:2]]
        if len(files) == 2 and files[0][2] is None and files[1][1] is None:
            details = [f"{files[0][0]} → {files[1][0]}（{actions[files[1][2]]}）"]
        more = f"等 {len(files)} 项" if len(files) > 2 else ""
        message = "已更新文件操作及对应验收：" + "、".join(details) + more + "。"
    return {"message": message, "changed": changed, "addedSteps": added, "removedSteps": removed}

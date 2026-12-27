"""从冻结前端设计确定性派生 Unit、任务文件及跨 Unit 依赖。"""

from collections.abc import Mapping
from copy import deepcopy
from urllib.parse import quote

from app.services.planning_frozen import plain_json

SHARED_UNIT_PREFIX = "frontend:shared:"
SHARED_KIND = "frontend.shared_module"


def writable_design_files(design: Mapping) -> dict[str, str]:
    """只输出需要写入的文件及精确操作。"""
    return {item["path"]: item["operation"] for item in design["files"] if item["operation"] != "reuse"}


def add_design_units(skeleton: dict, slices: dict) -> dict:
    """扩充现有 Unit 图，依赖边在启动并发候选前全部确定。"""
    result = deepcopy(skeleton)
    units = result["build_units"]
    graph = result["unit_graph"]
    replaced = set(slices)
    graph["edges"] = [edge for edge in graph["edges"] if not (
        edge["to"] in replaced and edge["from"].startswith(SHARED_UNIT_PREFIX)
    )]
    for unit_id, design in slices.items():
        if unit_id.startswith(SHARED_UNIT_PREFIX):
            units.setdefault(unit_id, {"id": unit_id, "kind": "frontend", "status": "not_prepared",
                                       "task_ids": [], "depends_on_unit_ids": [], "source_refs": {}})
        if unit_id not in units:
            raise ValueError(f"前端设计 Unit 缺少正式任务归属：{unit_id}。")
        dependencies = [SHARED_UNIT_PREFIX + item["module_id"] for item in design["shared_dependencies"]]
        if design["api_dependencies"]:
            dependencies.append("frontend:api-client")
        for dependency in dependencies:
            edge = {"from": dependency, "to": unit_id, "type": "depends_on"}
            if edge not in graph["edges"]:
                graph["edges"].append(edge)
    graph["nodes"] = list(units)
    for unit_id, unit in units.items():
        unit["depends_on_unit_ids"] = sorted({edge["from"] for edge in graph["edges"]
                                            if edge["to"] == unit_id and edge["type"] == "depends_on"})
    return result


def design_task_errors(task: Mapping, design: Mapping, *, require_bound: bool = False) -> list[str]:
    """校验候选的四套文件声明与平台设计完全一致。"""
    expected = writable_design_files(design)
    unit_id = str(task.get("unit_id") or "")
    shared = unit_id.startswith(SHARED_UNIT_PREFIX)
    suffix = "implementation" if shared else "page"
    deliverables = task.get("deliverables", ())
    if not isinstance(deliverables, (list, tuple)) or len(deliverables) != 1 or not isinstance(deliverables[0], Mapping):
        return ["必须声明唯一前端实施交付物"]
    deliverable = deliverables[0]
    changes = task.get("change_scope", ())
    if not isinstance(changes, (list, tuple)):
        return ["change_scope 必须是设计文件操作数组"]
    operations = {item["path"]: item.get("operation") for item in changes
                  if isinstance(item, Mapping) and isinstance(item.get("path"), str)}
    errors = []
    if (task.get("id") != f"{unit_id}::{suffix}" or task.get("owner") != "frontend"
            or deliverable.get("kind") != (SHARED_KIND if shared else "frontend.page")
            or deliverable.get("target_id") != design["id"]
            or task.get("execution_strategy", "agent") != "agent" or task.get("platform_executor")):
        errors.append("任务身份、交付职责或执行者与详细设计不一致")
    if operations != expected or len(changes) != len(expected):
        errors.append(f"change_scope 必须精确使用设计操作 {expected}")
    for field, paths in (("target_files", task.get("target_files", ())),
                         ("allowed_paths", task.get("allowed_paths", ())),
                         ("deliverable.paths", deliverable.get("paths", ()))):
        if (not isinstance(paths, (list, tuple)) or not all(isinstance(path, str) for path in paths)
                or sorted(paths) != sorted(expected)):
            errors.append(f"{field} 必须精确使用设计文件 {list(expected)}")
    if require_bound and plain_json(task.get("frontend_design")) != plain_json(design):
        errors.append("任务冻结设计切片与当前候选不一致")
    return errors


def confirmed_design_errors(tasks, slices, retained_ids=(), *, require_dependencies=True):
    """在全局装配和确认时检查冻结设计完整性与单一写归属。"""
    issues = []
    covered = set()
    owners = {}
    registry = {task["id"]: task for task in tasks}
    for task in registry.values():
        unit_id = task["unit_id"]
        record = slices.get(unit_id)
        if record and task["id"] not in retained_ids:
            covered.add(unit_id)
            issues.extend(f"{task['id']}：{error}" for error in design_task_errors(task, record, require_bound=True))
            if require_dependencies:
                issues.extend(_dependency_errors(task, record, registry))
        for file in task.get("target_files", ()):
            path = file.casefold()
            if record or task.get("frontend_design"):
                for other in owners.get(path, ()):
                    if other["id"] != task["id"]:
                        issues.append(f"{file} 存在重复写入归属：{other['id']} / {task['id']}")
            elif any(other.get("frontend_design") for other in owners.get(path, ())):
                issues.append(f"{file} 已由前端详细设计任务拥有")
            owners.setdefault(path, []).append(task)
    for unit_id, design in slices.items():
        if writable_design_files(design) and unit_id not in covered:
            issues.append(f"{unit_id} 缺少设计规定的实现任务")
    return issues


def _dependency_errors(task, design, registry):
    """核对每个已声明公共模块及精确 API 均有本任务直接前置。"""
    task_id = task["id"]
    dependencies = [registry[key] for key in task.get("dependencies", ()) if key in registry]
    errors = []
    for shared in design["shared_dependencies"]:
        provider = f"{SHARED_UNIT_PREFIX}{shared['module_id']}::implementation"
        if shared.get("source_proof") and provider not in registry:
            continue
        if provider not in {item["id"] for item in dependencies}:
            errors.append(f"{task_id} 缺少公共模块前置任务 {provider}。")
    for api in design["api_dependencies"]:
        _, contract, endpoint = api["identity"].split(":", 2)
        capability = f"frontend.api_module:{quote(contract, safe='')}:{quote(endpoint, safe='')}"
        providers = [item for item in dependencies if any(
            capability in deliverable.get("provides", ()) for deliverable in item.get("deliverables", ())
        )]
        if len(providers) != 1:
            errors.append(f"{task_id} 缺少唯一前置 API 任务 {contract}/{endpoint}。")
    return errors

"""为开发概览整理可读差异，不参与开发资格、任务调度或确认判断。"""

from collections import Counter
from pathlib import Path

from app.services.api_design import endpoint_api_fields, find_endpoint
from app.services.development_plan_comparison import _digest, page_dependencies, plan_content


def _field_index(fields: list[dict]) -> dict:
    """只保存对比所需的字段签名与短名称，不保留数据库来源和映射内容。"""
    result = {}
    for item in fields:
        if item["location"] not in {"request_body", "response_body"}:
            continue
        description = (item.get("description") or "").strip().rstrip("。.")
        result.setdefault(item["location"], {})[item["path"]] = {
            "type": item["type"], "required": item["required"],
            "label": description if len(description) <= 32 else "",
        }
    return result


def _endpoint_review(endpoint: dict, fields: list[dict]) -> dict:
    """以接口身份区分参数位置，约束只保存摘要，避免把示例值传给界面。"""
    return {
        "name": endpoint.get("name") or endpoint["id"],
        "method": endpoint.get("method"), "path": endpoint.get("path"),
        "summary": _digest(endpoint.get("summary")),
        "authentication": _digest(endpoint.get("authentication")),
        "errors": _digest(plan_content(endpoint.get("error_codes", []))),
        "parameters": {f'{item.get("in", "query")} · {item["name"]}': _digest(plan_content(item))
                       for item in endpoint.get("parameters", [])},
        "fields": _field_index(fields),
    }


def _page_review(page: dict, references: dict, dependencies: dict) -> dict:
    """保留页面业务项的稳定身份、名称和摘要，不复制需求正文。"""
    return {
        "name": page.get("name") or page["pageId"], "path": page.get("path"),
        "description": _digest([page.get("description"), page.get("goal")]),
        "acceptance": _digest(plan_content(page.get("acceptance_criteria"))),
        "navigation": _digest(plan_content(page.get("navigation_targets"))),
        "items": {item["itemId"]: [item.get("label") or item["itemId"], _digest(plan_content(item))]
                  for item in page.get("information_items", [])},
        "actions": {item["actionId"]: [item.get("name") or item["actionId"], _digest(plan_content(item))]
                    for item in page.get("actions", [])},
        "bindings": _digest(plan_content(references.get("action_implementations", []))),
        "dependencies": dependencies,
    }


def review_inputs(technical: dict, product: dict, digests: dict) -> dict:
    """按既有开发摘要索引展示资料，页面只引用实际依赖接口的名称及摘要。"""
    inputs = {}
    dependencies = {}
    for contract in technical.get("api_contracts", []):
        for endpoint in contract.get("endpoints", []):
            eid = endpoint["id"]
            key = f'endpoint:{contract["id"]}:{eid}'
            digest = digests.get(key)
            if not digest or digest == "deleted":
                continue
            dependencies.setdefault(eid, {})[key] = [endpoint.get("name") or eid, digest]
            try:
                inputs[digest] = _endpoint_review(endpoint, endpoint_api_fields(contract, endpoint))
            except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
                # 展示资料不完整时不影响正式规划，也不把缺失的字段描述成删除。
                continue
    references = {item["pageId"]: item.get("references") or {} for item in technical.get("pages", [])}
    for page in product.get("pages", []):
        pid = page["pageId"]
        digest = digests.get(f"page:{pid}")
        if digest and digest != "deleted":
            refs = references.get(pid, {})
            links = {key: value for eid in page_dependencies(refs)
                     for key, value in dependencies.get(eid, {}).items()}
            inputs[digest] = _page_review(page, refs, links)
    return inputs


def _field_changes(label: str, old: dict, new: dict) -> list[dict]:
    """仅当同一层级、业务名称、类型及必填性唯一对应时认定更名，歧义按增删展示。"""
    def signature(path: str, field: dict) -> tuple:
        """将不同父对象及集合下的同名字段隔离。"""
        return path.rpartition(".")[0], field["label"], field["type"], field["required"]

    def describe(field: dict) -> str:
        """类型和必填同时变化仍算同一字段。"""
        return field["type"] + (" · 必填" if field["required"] else " · 可选")

    previous = {path: signature(path, field) for path, field in old.items()}
    current = {path: signature(path, field) for path, field in new.items()}
    counts = Counter(previous.values())
    new_counts = Counter(current.values())
    added = {current[path]: path for path in new.keys() - old.keys()}
    paired = set()
    rows = []
    for path in sorted(old.keys() - new.keys()):
        key = previous[path]
        name = key[1]
        if name and counts[key] == new_counts[key] == 1 and key in added:
            other = added[key]
            paired.add(other)
            rows.append({"label": f"{label}「{name}」更名", "before": path.rsplit(".", 1)[-1],
                         "after": other.rsplit(".", 1)[-1]})
        else:
            rows.append({"label": f"删除{label}", "before": path})
    for path in sorted(new.keys() - old.keys() - paired):
        rows.append({"label": f"新增{label}", "after": path})
    for path in sorted(old.keys() & new.keys()):
        if previous[path][2:] != current[path][2:]:
            rows.append({"label": f"{label}「{path}」调整", "before": describe(old[path]), "after": describe(new[path])})
    return rows


def _build_changes(workspace: Path, overview: dict, target_id: str, contract_id: str | None) -> list[dict]:
    """从已核验的上次构建取实际使用的接口设计，包括随页面一起交付的接口。"""
    from app.services.page_artifact_overview import _document
    from app.services.page_development_files import page_scope
    from app.workspace.task_documents import build_run_task_plan_json_path, build_task_plan_sha256, load_build_task_plan_json

    ref = overview["progress"].get("lastCompletedBuild")
    if not ref or overview.get("buildExecutionRunId") != ref["executionRunId"]:
        return []
    path = build_run_task_plan_json_path({"workspace": str(workspace)}, ref["buildRunId"])
    if path.resolve() != path or not path.is_file():
        return []
    plan = load_build_task_plan_json(path)
    source_page = ref.get("sourcePageId")
    scope = page_scope(source_page) if source_page else page_scope(target_id, contract_id)
    if (plan.get("build_execution_scope") != scope or plan.get("confirmation_status") != "confirmed"
            or build_task_plan_sha256(plan) != ref["planSha256"] or (not contract_id and source_page != target_id)):
        return []
    selected = {task["id"] for task in overview["tasks"]}
    designs = {}
    for task_id, task in plan["task_registry"].items():
        if task_id not in selected or (not contract_id and task["unit_id"] != f"page:{target_id}"):
            continue
        for design in task.get("source_refs", {}).get("endpoint_designs", []):
            identity = (design["apiContractId"], design["endpointId"])
            if not contract_id or identity == (contract_id, target_id):
                designs[identity] = design
    if not designs:
        return []
    technical = _document(workspace, "plans/technical-plan.json")
    current = {(item["apiContractId"], item["endpointId"]): item["name"] for item in overview.get("endpoints", [])}
    rows = []
    for key, design in designs.items():
        endpoint = design["endpointContract"]
        if not contract_id and key not in current:
            if not overview["issues"].get("endpoints"):
                rows.append({"label": "移除关联接口", "before": endpoint.get("name") or key[1]})
            continue
        contract, definition = find_endpoint(technical, *key)
        before = _endpoint_review(endpoint, [item["endpointField"] for item in design["fieldMappings"]])
        after = _endpoint_review(definition, endpoint_api_fields(contract, definition))
        # 映射允许不配置请求字段，不能把没有映射证据的请求体判断为新增。
        before["fields"].pop("request_body", None)
        after["fields"].pop("request_body", None)
        for change in review_changes(before, after, page=False):
            if not contract_id:
                change["label"] = f"「{current[key]}」{change['label']}"
            rows.append(change)
    return rows


def add_change_details(workspace: Path, overview: dict, target_id: str, contract_id: str | None = None) -> None:
    """只给概览中的待修改操作附加差异，缺少可比依据时保留原原因，绝不影响可用操作。"""
    from app.services.development_change_snapshot import read_change_snapshot

    flow = overview.get("flow") or {}
    progress = overview.get("progress") or {}
    if (flow.get("action") != "redevelop" or flow.get("status") not in {"completed", "needs_regeneration"}
            or progress.get("initialDevelopmentStatus") != "completed" or progress.get("changeStatus") != "changed"):
        return
    try:
        snapshot = read_change_snapshot(workspace) or {}
        key = f"endpoint:{contract_id}:{target_id}" if contract_id else f"page:{target_id}"
        inputs = snapshot.get("reviewInputs", {})
        baseline = snapshot.get("completedPlans", {}).get(key, {})
        before = inputs.get(baseline.get("digest"))
        after = inputs.get(snapshot.get("targetDigests", {}).get(key))
        changes = (review_changes(before, after, page=not contract_id) if before and after
                   else _build_changes(workspace, overview, target_id, contract_id))
        if changes and all(isinstance(value, str) for row in changes for value in row.values()):
            flow["changes"] = changes
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        # 概览明细不是启动条件，资料损坏时不能改变已有 flow 或展示猜测的数量。
        return


def review_changes(before: dict, after: dict, *, page: bool) -> list[dict]:
    """按稳定身份对比两个版本，不把说明文字或列表重排推断成字段改名。"""
    rows = []
    direct = {"name": "页面名称", "path": "页面路径"} if page else {
        "name": "接口名称", "method": "请求方法", "path": "接口路径"}
    for key, label in direct.items():
        if before.get(key) != after.get(key):
            rows.append({"label": label + "调整", "before": before.get(key) or "未设置", "after": after.get(key) or "未设置"})
    sections = ({"description": "页面说明", "acceptance": "验收标准", "navigation": "页面跳转",
                 "bindings": "页面操作关联的接口"} if page else
                {"summary": "接口说明", "authentication": "登录要求", "errors": "错误码"})
    for key, label in sections.items():
        if before[key] != after[key]:
            rows.append({"label": label + "已变更"})
    groups = {"items": "页面信息", "actions": "页面操作", "dependencies": "关联接口"} if page else {"parameters": "请求参数"}
    for key, label in groups.items():
        old, new = before[key], after[key]
        for identity in sorted(old.keys() | new.keys()):
            if old.get(identity) == new.get(identity):
                continue
            left = old.get(identity)
            right = new.get(identity)
            name = (right or left)[0] if page else identity
            if not left:
                rows.append({"label": "新增" + label, "after": name})
            elif not right:
                rows.append({"label": "移除" + label, "before": name})
            elif page and left[0] != right[0]:
                rows.append({"label": label + "更名", "before": left[0], "after": right[0]})
            else:
                rows.append({"label": f"{label}「{name}」已变更"})
    if not page:
        for location, label in (("request_body", "请求字段"), ("response_body", "返回字段")):
            rows.extend(_field_changes(label, before["fields"].get(location, {}), after["fields"].get(location, {})))
    return rows

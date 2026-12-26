"""从当前工作区事实生成页面开发概览，不写盘、不推断或生成任务。"""

from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_config import read_application_config
from app.services.application_lifecycle import load_application_lifecycle
from app.services.development_change_details import add_change_details
from app.services.page_artifact_tasks import page_tasks
from app.services.feature_verification import SkippedVerification, current_verification
from app.services.feature_verification_scope import verification_scope
from app.services.development_prerequisite_overview import add_prerequisite_overview, development_flow_overview
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.workspace.content_artifacts import expand_materials
from app.workspace.prd_documents import PrdBundle, read_prd


def _document(workspace: Path, relative: str) -> dict[str, Any]:
    """读取唯一当前文档并展开当前内容引用，缺失与损坏均交由调用方明确处理。"""
    from app.workspace.legacy_planning import product_path
    root = workspace / WORKSPACE_ARTIFACT_DIR
    path = product_path(root) if relative == "specs/product.json" else root / relative
    if not path.resolve().is_relative_to(workspace):
        raise ValueError("文档不在当前工作区内。")
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("页面概览来源文档过大，无法完整读取。")
    from app.workspace.plan_documents import load_project_plan_json
    data = expand_materials(workspace, load_project_plan_json(path))
    if not isinstance(data, dict):
        raise ValueError(f"{relative} 根节点必须是对象。")
    return data


def _records(value: Any, field: str) -> list[dict[str, Any]]:
    """要求来源集合保持当前对象数组合同，损坏时不能假装成空目录。"""
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{field} 必须是对象数组。")
    return value


def _endpoints(plan: dict, page_id: str) -> list[dict[str, Any]]:
    """严格通过 TechnicalPlan 当前页面的 endpoint_dependencies 关联接口。"""
    pages = _records(plan.get("pages"), "TechnicalPlan.pages")
    page = next((item for item in pages if item.get("pageId") == page_id), None)
    if page is None:
        raise ValueError("技术规划中尚无此页面，无法读取关联接口。")
    references = page.get("references")
    if not isinstance(references, dict):
        raise ValueError("页面技术引用缺失。")
    dependencies = _records(references.get("endpoint_dependencies"), "endpoint_dependencies")
    catalog: dict[str, list[dict[str, Any]]] = {}
    for contract in _records(plan.get("api_contracts"), "api_contracts"):
        for endpoint in _records(contract.get("endpoints"), "endpoints"):
            key = str(endpoint.get("id") or "")
            catalog.setdefault(key, []).append({
                "apiContractId": str(contract.get("id") or ""),
                "endpointId": key, "name": str(endpoint.get("name") or endpoint.get("summary") or key),
                "method": str(endpoint.get("method") or ""), "path": str(endpoint.get("path") or ""),
                "summary": str(endpoint.get("summary") or ""),
            })
    result = []
    seen: set[tuple[str, str]] = set()
    for dependency in dependencies:
        key = str(dependency.get("endpoint_id") or "")
        matches = catalog.get(key, [])
        if len(matches) != 1:
            raise ValueError(f"页面关联接口 {key} 不存在或身份不唯一。")
        endpoint = matches[0]
        identity = (endpoint["apiContractId"], key)
        if identity not in seen:
            seen.add(identity)
            result.append({**endpoint, "usage": str(dependency.get("usage") or ""),
                           "trigger": str(dependency.get("trigger") or "")})
    return result


def _entities(plan: dict, endpoints: list[dict]) -> list[dict]:
    """只沿本页接口所属分组的实体引用查找，多个分组引用同一实体时只展示一次。"""
    groups = {endpoint["apiContractId"] for endpoint in endpoints}
    ids: dict[str, None] = {}
    for group in plan["api_contracts"]:
        if group.get("id") not in groups:
            continue
        references = group.get("entity_ids", [])
        if not isinstance(references, list) or not all(isinstance(key, str) and key for key in references):
            raise ValueError("接口分组的关联实体标识无效。")
        ids.update(dict.fromkeys(references))
    catalog = _records(plan.get("entities", []), "TechnicalPlan.entities")
    result = []
    for key in ids:
        matches = [entity for entity in catalog if entity.get("id") == key]
        if len(matches) != 1:
            raise ValueError(f"关联实体 {key} 不存在或身份不唯一。")
        result.append({"id": key, "name": matches[0].get("name") or key})
    return result


def _access(workspace: Path, bundle: PrdBundle, page_id: str) -> tuple[str, dict[str, list[str]]]:
    """以应用配置决定登录和权限开关，只展示当前需求中明确绑定的默认角色。"""
    config = read_application_config(workspace)
    if not config["auth"]["enable"]:
        return "所有访问者，无需登录", {}
    if not config["authorization"]["enabled"]:
        return "需登录", {}
    names = {role["id"]: role["name"] for role in bundle.spec["user_roles"]}
    grants = {rule["ruleId"]: [names[key] for key in rule["defaultGrantedRoleIds"]]
              for rule in bundle.index["permissionRules"]}
    targets = bundle.plan["authorizationTargets"]
    roles = next((grants[r["ruleId"]] for r in targets["pageRules"] if r["pageId"] == page_id), [])
    actions = {r["actionId"]: grants[r["ruleId"]] for r in targets["operationRules"] if r["pageId"] == page_id}
    return ("需登录，默认授权给" + "、".join(roles) if roles else "需登录，未指定页面授权角色"), actions


def _acceptance_criteria(workspace: Path, bundle: PrdBundle, pid: str, titles: dict[str, str]) -> list[dict]:
    """列出本页关联功能，区分等待开发的页面和已分配给其他页面的验收结果。"""
    scope = verification_scope(workspace, pid, bundle)
    results = {}
    for owner in set(scope.owners.values()) - {pid}:
        report = current_verification(workspace, owner, scope.builds[owner])
        if isinstance(report, SkippedVerification):
            results[owner] = "skipped"
        elif report and report.complete():
            results[owner] = {row.id: row.status for row in report.rows}
    criteria = []
    for feature in scope.features:
        fid = feature["id"]
        prefix = f"【{feature['name']}】" if len(scope.features) > 1 else ""
        for check in feature["acceptance"]:
            key = f"{fid}.{check['id']}"
            owner = scope.owners.get(key)
            waiting = [titles[dep] for dep in scope.waiting.get(key, []) if dep != pid]
            item = {"id": key, "title": prefix + check["text"]}
            if waiting:
                item["waitingFor"] = waiting
            elif owner and owner != pid:
                item["verificationPage"] = titles[owner]
                status = results.get(owner)
                if status:
                    item["result"] = status if status == "skipped" else status[key]
            criteria.append(item)
    return criteria


def _page_details(workspace: Path, bundle: PrdBundle, page: dict, issues: dict) -> dict:
    """沿功能覆盖关系展示规则原文，验收与运行时共用功能关联。"""
    pid = page["pageId"]
    access, grants = "", {}
    if page.get("_change_status") != "deleted":
        try:
            access, grants = _access(workspace, bundle, pid)
        except (OSError, ValueError, KeyError, TypeError):
            issues["access"] = "无法读取访问权限，请检查应用配置和授权规则。"
    features = {feature["id"]: feature for feature in bundle.spec.get("features", [])}
    rules = [{"id": feature["id"], "name": feature["name"], "text": feature["description"]}
             for feature in features.values() if any(link["pageId"] == pid for link in feature["links"])]
    titles = {p["pageId"]: p["name"] for p in bundle.plan["pages"]}
    actions = []
    for action in page.get("actions", []):
        behavior = action["behavior"]
        steps = []
        for step in behavior.get("steps", [behavior]):
            target = step.get("targetPageId")
            steps.append({"text": step["expectedResult"], "requiresConfirmation": bool(step.get("requiresConfirmation")),
                          "target": {"id": target, "name": titles[target]} if target else None})
        actions.append({"id": action["actionId"], "steps": steps,
                        "name": action["name"] if behavior["type"] == "sequence" else "",
                        "requiresConfirmation": action["requiresConfirmation"],
                        "defaultRoles": grants.get(action["actionId"], [])})
    return {"access": access, "actions": actions, "businessRules": rules,
            "acceptanceCriteria": _acceptance_criteria(workspace, bundle, pid, titles)
            if page.get("_change_status") != "deleted" else []}


def page_artifact_overview(workspace_root: str, page_id: str) -> dict[str, Any]:
    """独立读取各来源；某个来源失败时保留其余事实，并给该区域显式错误。"""
    workspace = Path(workspace_root).expanduser().resolve()
    if not workspace.is_dir() or not (workspace / WORKSPACE_ARTIFACT_DIR).is_dir():
        raise ValueError("当前应用工作区不存在。")
    from app.services.development_deletion import deletion_overview
    if deletion := deletion_overview(workspace, page_id):
        return deletion
    bundle = read_prd(workspace / WORKSPACE_ARTIFACT_DIR, max_file_bytes=16 * 1024 * 1024)
    product = bundle.plan
    pages = _records(product.get("pages"), "ProductPlan.pages")
    matches = [page for page in pages if page.get("pageId") == page_id]
    if len(matches) != 1:
        raise ValueError("产品规划中没有唯一对应的页面，请刷新应用产物目录。")
    page = matches[0]
    overview: dict[str, Any] = {
        "page": {"id": page_id, "name": str(page.get("name") or page_id),
                 "path": str(page.get("path") or ""), "description": str(page.get("description") or ""),
                 "goal": str(page.get("goal") or ""),
                 "informationItems": [
                     {"id": str(item.get("itemId") or ""), "label": str(item.get("label") or ""),
                      "description": str(item.get("description") or "")}
                     for item in _records(page.get("information_items", []), "ProductPlan.pages.information_items")
                 ],
                 "confirmationStatus": str(product.get("confirmation_status") or "")},
        "progress": None, "tasks": [], "files": [], "endpoints": [], "entities": [],
        "taskPlanAvailable": False, "issues": {},
    }
    overview["page"].update(_page_details(workspace, bundle, page, overview["issues"]))
    lifecycle = None
    try:
        lifecycle = load_application_lifecycle(workspace)
        if lifecycle is not None:
            artifacts = lifecycle.development_artifacts.model_dump(by_alias=True, mode="json")
            overview["progress"] = artifacts["pages"].get(page_id)
            if lifecycle.development_artifacts.catalog_error:
                overview["issues"]["progress"] = lifecycle.development_artifacts.catalog_error
        else:
            overview["issues"]["progress"] = "尚无应用开发状态记录。"
    except (OSError, ValueError) as exc:
        overview["issues"]["progress"] = str(exc)
    try:
        overview.update(page_tasks(workspace, page_id))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        overview["issues"]["tasks"] = str(exc)
    frontend_only = is_frontend_only_workspace(workspace)
    try:
        plan = _document(workspace, "plans/technical-plan.json")
        overview["endpoints"] = _endpoints(plan, page_id)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        overview["issues"]["endpoints"] = str(exc)
        if not frontend_only:
            overview["issues"]["entities"] = "无法从关联接口确定实体。"
    else:
        if not frontend_only:
            try:
                overview["entities"] = _entities(plan, overview["endpoints"])
            except (ValueError, KeyError, TypeError) as exc:
                overview["issues"]["entities"] = str(exc)
    try:
        overview["flow"] = development_flow_overview(workspace, overview, page_id, lifecycle)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        overview["issues"]["flow"] = str(exc)
        overview["flow"] = {"stage": "planning", "status": "unavailable", "action": None}
    add_prerequisite_overview(workspace, overview, page_id)
    add_change_details(workspace, overview, page_id)
    return overview

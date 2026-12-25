"""将同一版 PRD 组装为需求面板、权限编译和后续节点所用的内存对象。"""

import re
from copy import deepcopy

from app.services.prd_parser import ParsedPrd
from app.services.requirement_spec_merger import requirement_revision_diff
from app.services.product_plan import requirement_spec_sha256, validate_product_plan
from app.services.requirement_spec import (
    validate_authorization_requirements, validate_requirement_spec_confirmation_readiness,
)


def _permissions(doc: ParsedPrd, pages: list[dict]) -> dict:
    """按原文行定位授权依据，操作名称与页面规划中的实际受控操作一致。"""
    auth = {"restrictedPages": [], "restrictedOperations": []}
    actions = {(p["pageId"], a["actionId"]): a for p in pages for a in p["actions"]}
    operations = {t["ruleId"]: actions[t["pageId"], t["actionId"]]
                  for t in doc.product["authorizationTargets"]["operationRules"]}
    for rule in doc.requirements["permissionRules"]:
        page = rule["type"] == "page"
        rid = rule["ruleId"]
        if page:
            name, detail = doc.pages[rule["pageId"]]["name"], doc.pages[rule["pageId"]]["goal"]
        else:
            action = operations[rid]
            # 组合操作允许只写步骤，缺少独立说明时沿用所属功能的业务说明。
            name, detail = action["name"], action["description"] or doc.features[rule["featureId"]][1]
        entry = {"ruleId": rid, "name": name, "description": detail,
                 "defaultGrantedRoleIds": rule["defaultGrantedRoleIds"],
                 "sourceRefs": [f"L{doc.rule_lines[rid]}"]}
        if page:
            entry["targetPageId"] = rule["pageId"]
        auth["restrictedPages" if page else "restrictedOperations"].append(entry)
    return auth


def _action(doc: ParsedPrd, page: dict, act: dict) -> dict:
    """恢复操作说明和有序步骤，跳转目标始终保留页面 ID。"""
    label = page["actions"][act["actionId"]]
    detail = label["text"]
    title = doc.features[label["feature"]][0]
    behavior = {"type": act["type"]}
    if act["type"] == "sequence":
        steps = []
        for step, body in zip(act["steps"], label["steps"], strict=True):
            steps.append({**step, "expectedResult": body["text"]})
        behavior["steps"] = steps
        title = detail or title
        detail = " → ".join(step["expectedResult"] for step in steps)
    elif act["type"] == "navigation":
        behavior["targetPageId"] = act["targetPageId"]
        title = detail.split("，", 1)[0]
    elif sum(a["feature"] == label["feature"] for a in page["actions"].values()) > 1:
        title = re.split("[，；。]", detail, 1)[0] or title
    behavior["expectedResult"] = detail
    return {"actionId": act["actionId"], "name": title, "description": detail, "behavior": behavior,
            "requiresConfirmation": act.get("requiresConfirmation", False)}


def page_acceptance_items(pages: list[dict], features: dict) -> dict[str, list[dict[str, str]]]:
    """规划与概览共用页面归属和原文顺序，保留与功能验收清单一致的复合标识。"""
    related: dict[str, list[str]] = {}
    primary: dict[str, list[str]] = {}
    for pg in pages:
        actions = {a["actionId"] for a in pg["actions"] if a["type"] != "navigation"}
        for link in pg["coverage"]:
            fid = link["featureId"]
            related.setdefault(fid, []).append(pg["pageId"])
            if link.get("itemIds") or actions.intersection(link.get("actionIds", [])):
                primary.setdefault(fid, []).append(pg["pageId"])

    # 入口不重复展示表单的验收。归属不唯一时继续在功能级保留。
    result = {}
    for pg in pages:
        checks = []
        for link in pg["coverage"]:
            fid = link["featureId"]
            if primary.get(fid, related[fid]) == [pg["pageId"]]:
                feature = features[fid]
                checks.extend({"id": f"{fid}.{item['id']}", "title": f"【{feature['name']}】{item['text']}"}
                              for item in feature["acceptance"])
        result[pg["pageId"]] = checks
    return result


def _pages(doc: ParsedPrd, features: dict) -> tuple[list, list]:
    """由页面索引和功能关联一次组装页面说明、操作、信息与验收原文。"""
    specs, plans = [], []
    acceptance = page_acceptance_items(doc.product["pages"], features)
    for meta, pg in zip(doc.requirements["pages"], doc.product["pages"], strict=True):
        pid = meta["pageId"]
        page = doc.pages[pid]
        common = {"pageId": pid, "module_id": meta["moduleId"], "name": page["name"],
                  "path": meta["path"], "description": page["goal"]}
        specs.append(common)
        items = []
        for key, content in page["items"].items():
            parts = re.split("[，；：]", content.rstrip("。"), 1)
            items.append({"itemId": key, "label": parts[0], "description": parts[-1]})
        navigation = [s["targetPageId"] for a in pg["actions"] for s in a.get("steps", [a])
                      if s["type"] == "navigation"]
        checks = [item["title"] for item in acceptance[pid]]
        plans.append({**common, "goal": page["goal"], "information_items": items,
                      "actions": [_action(doc, page, act) for act in pg["actions"]],
                      "navigation_targets": list(dict.fromkeys(navigation)), "acceptance_criteria": checks})
    return specs, plans


def _changes(old: dict, new: dict) -> list[str]:
    """按稳定 ID 比较功能和验收原文，不把仅行号变化算作业务变更。"""
    if not old:
        return []

    def entries(spec):
        """为业务条件与跨页场景建立各自的稳定比较键。"""
        result = {}
        for feature in spec.get("features", []):
            fid = feature["id"]
            result[fid] = feature["moduleId"] + " · " + feature["name"] + "　" + feature["description"]
            # 同一功能移到另一页、原有操作或跳转被替换，都要提示重新核对。
            for link in feature["links"]:
                result[f"{fid} · {link['pageId']}"] = "，".join(link["items"] + link["actions"])
            for item in feature["acceptance"]:
                result[fid + "." + item["id"]] = item["text"]
        for item in spec.get("crossPageAcceptance", []):
            result["跨页." + item["id"]] = item["text"]
        return result

    previous, current = entries(old), entries(new)
    changes = []
    for key in dict.fromkeys([*previous, *current]):
        if key not in current:
            changes.append(f"删除 {key}　{previous[key]}")
        elif key not in previous:
            changes.append(f"新增 {key}　{current[key]}")
        elif previous[key] != current[key]:
            changes.append(f"修改 {key}　{previous[key]} → {current[key]}")
    return changes


def _page_semantic_signatures(spec: dict) -> dict[str, tuple]:
    """按页面聚合归属功能、信息项、操作、验收与授权摘要，用于判断页面内容是否实际发生变更。"""
    per_page: dict[str, list[str]] = {}
    for feature in spec.get("features") or []:
        if not isinstance(feature, dict):
            continue
        fid = str(feature.get("id") or "")
        head = f"{feature.get('moduleId', '')}|{feature.get('name', '')}|{feature.get('description', '')}"
        acceptance = "|".join(
            f"{item.get('id', '')}:{item.get('text', '')}"
            for item in (feature.get("acceptance") or [])
            if isinstance(item, dict)
        )
        for link in feature.get("links") or []:
            if not isinstance(link, dict):
                continue
            pid = str(link.get("pageId") or "").strip()
            if not pid:
                continue
            items = "|".join(str(v) for v in (link.get("items") or []))
            actions = "|".join(str(v) for v in (link.get("actions") or []))
            per_page.setdefault(pid, []).append(f"f:{fid}:{head}:{items}:{actions}:{acceptance}")

    auth = spec.get("authorizationRequirements") if isinstance(spec.get("authorizationRequirements"), dict) else {}
    for rule in auth.get("restrictedPages") or []:
        if not isinstance(rule, dict):
            continue
        pid = str(rule.get("targetPageId") or "").strip()
        if pid:
            roles = ",".join(str(r) for r in (rule.get("defaultGrantedRoleIds") or []))
            per_page.setdefault(pid, []).append(f"p:{rule.get('ruleId', '')}:{roles}")
    for rule in auth.get("restrictedOperations") or []:
        if not isinstance(rule, dict):
            continue
        rid = str(rule.get("ruleId") or "")
        roles = ",".join(str(r) for r in (rule.get("defaultGrantedRoleIds") or []))
        for pid in per_page:
            if rid.startswith(f"{pid}_") or rid.startswith(f"{pid}."):
                per_page[pid].append(f"o:{rid}:{roles}")

    return {pid: tuple(sorted(entries)) for pid, entries in per_page.items()}


def prd_review_diff(previous: dict, current: dict) -> dict:
    """删除记录只用于后续清理，计算变更时必须按真实缺失处理；页内功能与操作变更也标记该页为 modified。"""
    def active(spec):
        """去除上一轮已删除的页面，以实际页面清单为准。"""
        return {**spec, "pages": [p for p in spec.get("pages", []) if p.get("_change_status") != "deleted"]}

    diff = requirement_revision_diff(active(previous), active(current))
    if previous:
        old_sigs = _page_semantic_signatures(previous)
        new_sigs = _page_semantic_signatures(current)
        diff_pages = diff.get("pages")
        if isinstance(diff_pages, list):
            for page in diff_pages:
                if not isinstance(page, dict) or page.get("_change_status") != "unchanged":
                    continue
                pid = str(page.get("pageId") or "").strip()
                if pid and old_sigs.get(pid) != new_sigs.get(pid):
                    page["_change_status"] = "modified"
    diff["prdChanges"] = _changes(previous, current)
    return diff


def _feature_links(doc: ParsedPrd, features: dict) -> None:
    """按功能保留各页的实际承接关系，让审阅能发现只剩入口或跳转变化。"""
    for pg in doc.product["pages"]:
        page = doc.pages[pg["pageId"]]
        actions = {a["actionId"]: a for a in pg["actions"]}
        for row in pg["coverage"]:
            items = [f"{key} {page['items'][key]}" for key in row.get("itemIds", [])]
            labels = []
            for key in row.get("actionIds", []):
                action = actions[key]
                label = page["actions"][key]
                for step, content in zip(action.get("steps", [action]), label.get("steps", [label]), strict=True):
                    target = " → " + step["targetPageId"] if "targetPageId" in step else ""
                    confirm = "需确认 " if step.get("requiresConfirmation") or action.get("requiresConfirmation") else ""
                    labels.append(f"{key} {confirm}{content['text']}{target}")
            features[row["featureId"]]["links"].append({"pageId": pg["pageId"], "items": items, "actions": labels})


def project_prd(doc: ParsedPrd, metadata: dict, *, app_name: str) -> tuple[dict, dict]:
    """输出稳定的运行时视图。文档生成时间从文件读取，重复投影不产生新版本。"""
    req, product = doc.requirements, doc.product
    features = {f["id"]: {**f, "links": [], "name": doc.features[f["id"]][0], "description": doc.features[f["id"]][1]}
                for f in req["features"]}
    _feature_links(doc, features)
    roles = []
    for key, value in doc.roles.items():
        parts = re.split(r"[：:]|\s+", value, 1)
        roles.append({"id": key, "name": parts[0], "description": parts[1] if len(parts) == 2 else ""})
    modules = []
    for key, name in doc.modules.items():
        names = [f["name"] for f in features.values() if f["moduleId"] == key]
        modules.append({"id": key, "name": name, "description": doc.module_notes.get(key) or "　·　".join(names)})
    cross = [e["text"] for e in product["productAcceptance"]]
    flows = [{"id": "main", "name": "业务流程", "steps": doc.flows}]
    if cross:
        flows.append({"id": "cross", "name": "跨页验收", "steps": cross})
    specs, plans = _pages(doc, features)
    # 仅投影原文明示的业务联动，模板能力由技术配置决定。
    integrations = [
        {"integrationId": f"{page_id}_{action_id}_runiu", "system": "runiu",
         "pageId": page_id, "actionId": action_id,
         "purpose": label["text"] or "该产品操作需要联动孺牛。", "required": True}
        for page_id, page in doc.pages.items() for action_id, label in page["actions"].items()
        if label.get("runiu")
    ]
    # 权限只绑定本版页面，后面追加的已删除页面仅用于差异展示。
    permissions = _permissions(doc, plans)
    for removed in metadata.get("deletedPages", []):
        specs.append({**removed, "_change_status": "deleted"})
        plans.append({**removed, "_change_status": "deleted"})
    # 下游对象需要应用名，但名称不属于可编辑的需求原文。
    app = {"name": app_name, "summary": doc.summary}
    common = {"confirmation_status": metadata["confirmation_status"], "generated_at": metadata["generated_at"],
              "business_flows": flows}
    spec = {**common, "version": "0.1.0", "app_info": {**app, **metadata.get("menus", {})}, "summary": doc.summary,
            "sourceSha256": metadata["sourceSha256"], "feature_modules": modules,
            "features": list(features.values()), "crossPageAcceptance": product["productAcceptance"], "user_roles": roles, "entities": [], "pages": specs,
            "acceptance_criteria": [a["text"] for f in features.values() for a in f["acceptance"]],
            "authorization_requirements": permissions, "authentication_requirements": {"sourceRefs": []},
            "clarification_questions": [], "clarification_status": "clear"}
    plan = {**common, "app": app,
            "requirement_spec_sha256": requirement_spec_sha256(spec), "pages": plans,
            "authorizationTargets": deepcopy(product["authorizationTargets"]),
            "external_integrations": integrations, "product_acceptance_criteria": cross}
    errors = (validate_requirement_spec_confirmation_readiness(spec) + validate_authorization_requirements(spec)
              + validate_product_plan(plan, spec))
    if errors:
        raise ValueError("需求文档校验失败：" + "；".join(errors))
    return spec, plan

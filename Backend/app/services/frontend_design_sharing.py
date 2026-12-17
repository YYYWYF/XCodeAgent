"""为详细设计投影正式共享依据与相关页面的只读实施摘要。"""

import json
import re
from collections import Counter

from app.services.frontend_design_contracts import design_dependency_closures


def _page_mentions(pages):
    """匹配正式页面 ID 或唯一页面名称，不根据业务术语猜测页面归属。"""
    names = Counter(page.get("name") for page in pages.values())
    return {
        page_id: re.compile(
            rf"(?<![A-Za-z0-9_-]){re.escape(page_id)}(?![A-Za-z0-9_-])"
            + (f"|{re.escape(name)}" if name and len(name) > 1 and names[name] == 1 else "")
        )
        for page_id, page in pages.items()
        for name in (page.get("name"),)
    }


def _requirement_evidence(spec, pages):
    """按正式功能覆盖、页面原文与跨页验收建立带页面身份的业务依据。"""
    mentions = _page_mentions(pages)

    def record(source, text, *, page_ids=(), source_id=None):
        """保留原文、结构化归属及原文明示的页面引用。"""
        if not text:
            return None
        related = set(page_ids) | {page_id for page_id, pattern in mentions.items() if pattern.search(text)}
        return {"source": source, "id": source_id, "pageIds": sorted(related), "text": text}

    records = []
    for feature in spec.get("features", []):
        links = [link for link in feature.get("links", []) if link["pageId"] in pages]
        owners = [link["pageId"] for link in links]
        records.append(record("feature", feature.get("description"), page_ids=owners, source_id=feature["id"]))
        for item in feature.get("acceptance", []):
            records.append(record("featureAcceptance", item["text"], page_ids=owners,
                                  source_id=f"{feature['id']}.{item['id']}"))
        if len(set(owners)) > 1:
            for link in links:
                for text in (*link.get("items", []), *link.get("actions", [])):
                    if item := record("featureCoverage", text, page_ids=owners, source_id=feature["id"]):
                        records.append({**item, "ownerPageId": link["pageId"]})
    for item in spec.get("crossPageAcceptance", []):
        records.append(record("crossPageAcceptance", item["text"], source_id=item["id"]))

    # 页面要求可能分别写在两个功能下。相同原文也可关联，模型仍需判断业务语义。
    page_texts = {}
    for page_id, page in pages.items():
        for text in (page.get("goal"), *(item.get("description") for item in page.get("information_items", [])),
                     *(action.get("description") for action in page.get("actions", []))):
            if text:
                page_texts.setdefault(text, set()).add(page_id)
    for text, owners in page_texts.items():
        records.append(record("pageRequirement", text, page_ids=owners))
    return [item for item in records if item and item["pageIds"]]


def formal_sharing_by_page(spec, product, plan, selected_ids):
    """按本轮页面投影正式文字和共同接口、关联实体的结构化证据。"""
    contracts = {page["pageId"]: page for page in plan.get("page_implementation_contracts", [])}
    pages = {item["pageId"]: item for item in product.get("pages", [])
             if item["pageId"] in contracts and item.get("_change_status") != "deleted"}
    records = _requirement_evidence(spec, pages)
    entities_by_endpoint = {endpoint["id"]: set(contract.get("entity_ids", []))
                            for contract in plan.get("api_contracts", []) for endpoint in contract["endpoints"]}
    endpoints = {page_id: set(page["requiredEndpointIds"]) for page_id, page in contracts.items()}
    entities = {page_id: {entity for endpoint in ids for entity in entities_by_endpoint.get(endpoint, ())}
                for page_id, ids in endpoints.items()}
    result = {}
    for page_id in selected_ids:
        evidence = [item for item in records if page_id in item["pageIds"]]
        # 明确跨页的文字优先，页面本身的要求仍保留给私有模块与入口设计。
        evidence.sort(key=lambda item: (len(item["pageIds"]) == 1, item["source"] == "featureCoverage"))
        technical = []
        for other in sorted(contracts.keys() - {page_id}):
            shared_endpoints = sorted(endpoints[page_id] & endpoints[other])
            shared_entities = sorted(entities[page_id] & entities[other])
            if shared_endpoints or shared_entities:
                technical.append({"pageId": other, "sharedEndpointIds": shared_endpoints,
                                  "sharedEntityIdsViaApiContracts": shared_entities})
        result[page_id] = {"requirements": evidence, "technicalRelations": technical}
    return result


def _bounded_records(items, limit):
    """对模型只发送预算内的原文摘录，产生指纹时仍使用完整正式依据。"""
    result = []
    remaining = limit
    for item in items:
        excerpt = {**item, **({"text": item["text"][:480]} if "text" in item else {})}
        size = len(json.dumps(excerpt, ensure_ascii=False)) + 2
        if size <= remaining:
            result.append(excerpt)
            remaining -= size
    return result


def sharing_prompt_context(formal, prior, confirmed_plan):
    """限制共享上下文大小，只投影与当前页面有关的旧设计及冻结完成状态。"""
    budget = min(5600, 24_000 // max(1, len(formal)))
    current_ids = set(formal)
    registry = (confirmed_plan or {}).get("task_registry", {})
    closures = design_dependency_closures(prior)
    result = {}
    for page_id, facts in formal.items():
        related = {peer for item in facts["requirements"] for peer in item["pageIds"]}
        related.update(item["pageId"] for item in facts["technicalRelations"])
        dependencies = closures.get(page_id, set())
        related.update(peer for peer, modules in closures.items() if dependencies & modules)
        history = []
        for peer in sorted(related - current_ids):
            if fields := prior.get(("Page", peer)):
                task = registry.get(f"page:{peer}::page", {})
                history.append({"pageId": peer, "taskStatus": task.get("status"),
                                "dependencies": fields["Dependencies"][:480],
                                "fileResponsibilities": fields["Files"][:480],
                                "dataFlow": fields["State and Data Flow"][:480],
                                "technicalDecisions": fields["Technical Decisions"][:360]})
        result[page_id] = {
            "requirements": _bounded_records(facts["requirements"], budget * 55 // 100),
            "technicalRelations": _bounded_records(facts["technicalRelations"], budget * 10 // 100),
            "relatedPageDesigns": _bounded_records(history, budget * 35 // 100),
        }
    return result

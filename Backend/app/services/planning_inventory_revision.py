"""按规划作用域对照已确认的业务事实，定位需要复核的页面和接口。"""

import json
from hashlib import sha256

from pydantic import Field

from app.services.technical_planning_inputs import ApiItem, InputModel, page_items


def _digest(value: object) -> str:
    """只摘要业务字段，忽略字典顺序、文档生成时间和审阅标记。"""
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _active(rows: list) -> list[dict]:
    """排除只为差异展示保留的删除记录。"""
    return [row for row in rows if row.get("_change_status") != "deleted"]


def _page_facts(state: dict, page_id: str, item: dict | None = None) -> dict:
    """页面核对覆盖所有功能，单接口优先按已绑定的业务动作和功能承接关系缩小范围。"""
    spec = state.get("requirement_spec") or {}
    plan = state.get("product_plan") or {}
    page = next((p for p in _active(plan.get("pages", [])) if p["pageId"] == page_id), {})
    bindings = {(b["actionId"], b.get("stepId")) for b in (item or {}).get("bindings", [])}
    actions = {key for key, _ in bindings}
    # 缺少绑定时用整页兜底。首屏读取还需要覆盖没有绑定动作的展示内容。
    whole = not bindings
    initial = bool(item and item.get("initialLoad"))
    features, display_ids, excluded_checks = [], set(), set()
    for feature in _active(spec.get("features", [])):
        for link in _active(feature.get("links", [])):
            if link.get("pageId") != page_id:
                continue
            # PRD 投影中的动作与展示项均以稳定 ID 开头，后接业务原文。
            linked = {value.partition(" ")[0] for value in link.get("actions", [])}
            if not whole and linked and actions.isdisjoint(linked) and not (initial and link.get("items")):
                # 页面验收中包含按功能投影的原文，避免同页无关动作的验收再次引入。
                excluded_checks.update(f"【{feature.get('name')}】{a['text']}"
                                       for a in _active(feature.get("acceptance", [])))
                continue
            display_ids.update(value.partition(" ")[0] for value in link.get("items", []))
            features.append([feature.get("id"), feature.get("name"), feature.get("description"),
                             [a["text"] for a in _active(feature.get("acceptance", []))],
                             link.get("items", []), link.get("actions", [])])
    display = [[row.get("itemId"), row.get("label"), row.get("description")]
               for row in _active(page.get("information_items", []))
               if whole or initial or not features or row.get("itemId") in display_ids]
    operations = []
    for action in _active(page.get("actions", [])):
        aid = action["actionId"]
        if not whole and aid not in actions:
            continue
        behavior = action.get("behavior") or {}
        sequence = behavior.get("type") == "sequence"
        steps = behavior.get("steps", []) if sequence else [behavior]
        for part in steps:
            sid = part.get("stepId") if sequence else None
            if whole or (aid, sid) in bindings:
                operations.append([aid, sid, action.get("name"), action.get("requiresConfirmation"),
                                   part.get("type"), part.get("requiresConfirmation"),
                                   part.get("expectedResult") or action.get("description")])
    integrations = [[row.get("actionId"), row.get("system"), row.get("purpose"), row.get("required")]
                    for row in plan.get("external_integrations", []) if row.get("pageId") == page_id
                    and (whole or row.get("actionId") in actions)]
    return {"goal": page.get("goal") or page.get("description"), "features": features,
            "display": display, "actions": operations, "integrations": integrations,
            "acceptance": [text for text in page.get("acceptance_criteria", []) if text not in excluded_checks]}


def contract_basis(state: dict, items: list[dict]) -> str:
    """所有调用页面共同决定一份契约的业务版本。"""
    return _digest({row["pageId"]: _page_facts(state, row["pageId"], row) for row in items})


def inventory_basis(state: dict, items: list[dict]) -> dict:
    """确认清单时记录每页和每个接口的依据，后续修订使用当前规划范围内的版本。"""
    grouped = {}
    for item in items:
        grouped.setdefault(item["name"], []).append(item)
    return {
        "scope": state.get("planning_scope_id") or state.get("active_thread_id", ""),
        "pages": {page["pageId"]: _digest(_page_facts(state, page["pageId"])) for page in page_items(state)},
        "contracts": {name: contract_basis(state, rows) for name, rows in grouped.items()},
    }


def prepare_inventory_review(state: dict, data: dict) -> None:
    """保留原清单作对照，清单确认前不删除原页面引用和契约文件。"""
    previous = data.get("inventoryBasis")
    if not previous:
        return
    current = inventory_basis(state, data["items"])
    old, new = previous["pages"], current["pages"]
    changed = sorted(pid for pid in old.keys() | new.keys() if old.get(pid) != new.get(pid))
    if not changed:
        data.pop("inventoryReview", None)
        return
    names = [name for name in data.get("contracts", {})
             if previous["contracts"].get(name) != current["contracts"].get(name)]
    data["inventoryReview"] = {
        "pageIds": changed, "affected": names,
        "previousPages": (data.get("inventoryReview") or {}).get("previousPages", data.get("pages", [])),
    }


def changed_contracts(data: dict, rows: list[dict], names: set[str]) -> set[str]:
    """确认后按接口和全部页面引用核对，忽略清单行的排列顺序。"""

    def references(items: list[dict], name: str) -> dict:
        """逐页比较实际用途、访问要求、调用时机和绑定动作。"""
        return {item["pageId"]: item for item in items if item["name"] == name}

    return {name for name in names if references(data["items"], name) != references(rows, name)}


class ContractReuse(InputModel):
    """增量核对后可沿用的契约候选。"""

    reuseContracts: list[str] = Field(max_length=160)


def review_inventory_changes(data: dict, rows: list[dict], basis: dict, confirmation: dict,
                             workspace: str) -> set[str]:
    """按接口汇总清单差异，自动核验候选契约的调用关系和真实来源。"""
    old = {item["name"] for item in data["items"]}
    new = set(basis["contracts"])
    # 未生成契约的接口也参与清单比较，但只有已保存的契约需要判断是否失效。
    updated = changed_contracts(data, rows, old & new)
    saved = set(data.get("contracts", {}))
    previous_basis = (data.get("inventoryBasis") or {}).get("contracts", {})
    changed = updated | {name for name in saved & new
                         if previous_basis.get(name) != basis["contracts"][name]}
    invalidated = (saved - new) | (saved & changed)
    reuse = set(ContractReuse(reuseContracts=confirmation.get("reuseContracts", [])).reuseContracts)
    if not data.get("inventoryReview") and reuse:
        raise ValueError("清单核对已过期，请刷新后确认。")

    def references(items: list[dict], name: str) -> dict:
        """用途可以随需求回写更新，页面、权限和调用配置必须保持一致。"""
        return {item["pageId"]: {k: v for k, v in item.items() if k != "purpose"}
                for item in items if item["name"] == name}

    reuse = {name for name in reuse & saved & changed
             if references(data["items"], name) == references(rows, name)}
    if reuse:
        from app.services.planning_contracts import fingerprint, scope

        # 先用旧清单和实时来源还原原指纹，不能用新版业务摘要掩盖来源结构变化。
        sources = {item["name"]: ref for item, ref in zip(data["items"], data["sources"], strict=True)}
        records = dict(data["contracts"])
        for name in sorted(reuse):
            source = sources[name]
            if not source:
                reuse.remove(name)
                continue
            try:
                _, resources, previous = scope(data, name, source, workspace, frontend_only=bool(data.get("frontendOnly")))
            except ValueError:
                # 来源失效的接口单独回到待更新，不阻塞其他接口的清单确认。
                reuse.remove(name)
                continue
            if records[name]["fingerprint"] != previous:
                reuse.remove(name)
                continue
            items = [row for row in rows if row["name"] == name]
            stamp = fingerprint(items, source, resources, basis=basis["contracts"][name])
            records[name] = {**records[name], "fingerprint": stamp}
        data["contracts"] = records
    # 只刷新了同页业务摘要，接口本身没有变化，不计入已变更。
    changed -= reuse - updated
    if data.get("inventoryReview") or (data.get("inventoryBasis") and (changed or old != new)):
        data["inventoryChanges"] = {
            "added": sorted(new - old), "removed": sorted(old - new),
            "changed": sorted(changed), "unchanged": sorted((old & new) - changed),
            "reused": sorted(reuse & changed),
        }
    return invalidated - reuse


class RemovedReference(InputModel):
    """移除只作用于当前页面的一条接口引用。"""

    pageId: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)


class InventoryDelta(InputModel):
    """模型必须显式给出删除项，省略旧行代表原样保留。"""

    items: list[ApiItem] = Field(max_length=160)
    removed: list[RemovedReference] = Field(max_length=160)


def merge_inventory_delta(data: dict, result: dict) -> list[dict]:
    """只应用本轮变化页面的增删改，未触及的共享引用仍使用原页面动作。"""
    delta = InventoryDelta.model_validate(result)
    pages = {page["pageId"] for page in data["pages"]}
    allowed = pages.intersection(data["inventoryReview"]["pageIds"])
    # 整页删除由当前已确认的产品规划决定，不能让模型复活旧页面。
    indexed = {(row["pageId"], row["name"]): row for row in data["items"] if row["pageId"] in pages}
    access = {row["name"]: row.get("requiresLogin") for row in indexed.values()}
    touched, shared = set(), {}
    for removal in delta.removed:
        key = (removal.pageId, removal.name)
        if removal.pageId not in allowed or key not in indexed:
            raise ValueError("只能移除变更页面上实际存在的接口引用。")
        touched.add(key)
        del indexed[key]
    for item in delta.items:
        key = (item.pageId, item.name)
        if item.pageId not in allowed or key in touched:
            raise ValueError("请只列出变更页面的接口，每个页面引用只能操作一次。")
        touched.add(key)
        # 只改功能描述时，未提供的调用配置沿用该页原值。显式空数组才解除绑定。
        updated = {**indexed.get(key, {}), **item.model_dump(exclude_unset=True)}
        updated.setdefault("requiresLogin", access.get(item.name))
        signature = (item.purpose, updated["requiresLogin"])
        if shared.setdefault(item.name, signature) != signature:
            raise ValueError("同名接口的功能描述及访问要求必须一致。")
        indexed[key] = updated
    merged = []
    for row in indexed.values():
        if row["name"] in shared:
            purpose, login = shared[row["name"]]
            row = {**row, "purpose": purpose, "requiresLogin": login}
        merged.append(row)
    return merged

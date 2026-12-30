"""按步骤确认应用 API 清单和引用。检查点不保存连接、调试数据或数据库样本。"""
import logging
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from app.services.application_config.repository import ApplicationConfigRepository


logger = logging.getLogger(__name__)


class InputModel(BaseModel):
    """限制清单字段，禁止将完整来源对象传入工作流。"""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class ActionBinding(InputModel):
    """记录页面上触发接口的业务操作或组合步骤。"""

    actionId: str = Field(min_length=1, max_length=256)
    stepId: str | None = Field(default=None, min_length=1, max_length=256)


class ApiItem(InputModel):
    """接口用途由清单步骤确定，后续选源不能改写。"""

    pageId: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    purpose: str = Field(min_length=1, max_length=2000)
    initialLoad: bool = False
    requiresLogin: bool | None = None
    trigger: str = Field(default="", max_length=1000)
    bindings: list[ActionBinding] = Field(default_factory=list, max_length=100)


class TableRef(InputModel):
    """按连接和表名定位，避免不同库的同名表发生冲突。"""

    sourceId: str = Field(min_length=1, max_length=256)
    table: str = Field(min_length=1, max_length=256)


class OperationRef(InputModel):
    """仅允许按已登记接口的完整身份引用外部 API。"""

    sourceId: str = Field(min_length=1, max_length=256)
    directoryId: str = Field(min_length=1, max_length=256)
    operationId: str = Field(min_length=1, max_length=256)


class Resource(InputModel):
    """规划只选择编排依赖，已有规则仅供开发阶段预填。"""

    kind: Literal["table", "external", "compose"]
    tables: list[TableRef] = Field(default_factory=list)
    sourceId: str = Field(default="", max_length=256)
    table: str = Field(default="", max_length=256)
    directoryId: str = Field(default="", max_length=256)
    operationId: str = Field(default="", max_length=256)
    # 已有的数据使用说明随来源传递给开发阶段，不作为选源或契约生成的必填项。
    usageRules: str = Field(default="", max_length=2000)
    rules: str = Field(default="", max_length=4000)
    operations: list[OperationRef] = Field(default_factory=list)

    @field_validator("operations")
    @classmethod
    def validate_operations(cls, value: list[OperationRef], info: ValidationInfo) -> list[OperationRef]:
        """编排引用按接口完整标识去重，不允许跨类型混填。"""
        if value and info.data.get("kind") != "compose":
            raise ValueError("只有业务编排可以多选外部 API。")
        if len({(op.sourceId, op.directoryId, op.operationId) for op in value}) != len(value):
            raise ValueError("请勿重复选择同一个外部 API。")
        return sorted(value, key=lambda op: (op.sourceId, op.directoryId, op.operationId))

    @field_validator("usageRules")
    @classmethod
    def normalize_usage_rules(cls, value: str, info: ValidationInfo) -> str:
        """数据使用说明仅适用于数据库和外部接口，编排另有独立的业务逻辑。"""
        if value and info.data.get("kind") == "compose":
            raise ValueError("业务编排只选择依赖资源，编排逻辑在开发阶段配置。")
        return value.replace("\r\n", "\n").replace("\r", "\n")

    @field_validator("rules")
    @classmethod
    def validate_rules(cls, value: str, info: ValidationInfo) -> str:
        """禁止其他来源夹带编排规则，统一多行文本的换行符。"""
        if value and info.data.get("kind") != "compose":
            raise ValueError("只有业务编排接口可以填写编排规则。")
        return value.replace("\r\n", "\n").replace("\r", "\n")


class Inventory(InputModel):
    """按页面排序的业务清单。"""

    items: list[ApiItem] = Field(max_length=160)


class VerifiedDesign(InputModel):
    """来源确认只接受已核验的表方案，服务端重新比对实际结构。"""

    proposal: dict
    changes: list[dict]


class Choices(InputModel):
    """按确认清单的下标逐项对应资源。"""

    targets: list[str] = Field(default_factory=list, max_length=160)
    sources: list[Resource] = Field(max_length=160)
    tableDesigns: dict[str, VerifiedDesign] = Field(default_factory=dict, max_length=160)
    usage: str = Field(default="", max_length=1000)


def page_items(state: dict) -> list[dict]:
    """仅投影已确认页面的名称、路由及含业务行为的操作，跳过已删除项。"""
    result = []
    for page in (state.get("product_plan") or {}).get("pages", []):
        if page.get("_change_status") == "deleted":
            continue
        actions = []
        for action in page.get("actions") or []:
            behavior = action.get("behavior") or {}
            if action.get("_change_status") == "deleted" or not isinstance(behavior, dict):
                continue
            steps = (behavior.get("steps") or []) if behavior.get("type") == "sequence" else [behavior]
            if any(step.get("type") == "business" for step in steps):
                for part in steps:
                    if part.get("type") == "business":
                        actions.append({"actionId": action["actionId"], "stepId": part.get("stepId") if behavior.get("type") == "sequence" else None,
                                        "name": action.get("name", ""), "purpose": part.get("expectedResult") or action.get("description") or ""})
        result.append({"pageId": page["pageId"], "name": page.get("name") or page["pageId"],
                       "path": page.get("path") or "", "actions": actions})
    return result or [{"pageId": "independent", "name": "独立接口", "path": "", "actions": []}]


def _restricted_authorization_targets(state: dict) -> tuple[set[str], set[tuple[str, str]]]:
    """从已确认需求与产品规划中提取受控页面 ID 及受控 (pageId, actionId) 集合。"""
    spec = state.get("requirement_spec") or {}
    product = state.get("product_plan") or {}
    auth = spec.get("authorization_requirements") if isinstance(spec.get("authorization_requirements"), dict) else {}
    targets = product.get("authorizationTargets") if isinstance(product.get("authorizationTargets"), dict) else {}
    page_ids = {
        str(item.get("targetPageId") or "").strip()
        for item in auth.get("restrictedPages") or []
        if isinstance(item, dict) and str(item.get("targetPageId") or "").strip()
    }
    page_ids.update(
        str(item.get("pageId") or "").strip()
        for item in targets.get("pageRules") or []
        if isinstance(item, dict) and str(item.get("pageId") or "").strip()
    )
    action_pairs = {
        (str(item.get("pageId") or "").strip(), str(item.get("actionId") or "").strip())
        for item in targets.get("operationRules") or []
        if isinstance(item, dict)
        and str(item.get("pageId") or "").strip()
        and str(item.get("actionId") or "").strip()
    }
    return page_ids, action_pairs


def _item_requires_authorization(
    row: dict,
    restricted_pages: set[str],
    restricted_actions: set[tuple[str, str]],
) -> bool:
    """判断接口条目是否归属受控页面或绑定了受控业务操作。"""
    page_id = str(row.get("pageId") or "").strip()
    if page_id in restricted_pages:
        return True
    for binding in row.get("bindings") or []:
        action_id = str(binding.get("actionId") or "").strip() if isinstance(binding, dict) else ""
        if (page_id, action_id) in restricted_actions:
            return True
    return False


class InventoryFieldError(ValueError):
    """只在校验本次清单时记录出错条目及字段，不改变清单的存储格式。"""

    def __init__(self, message: str, index: int, field: str):
        """位置对应原始 items，不能用可能重复的页面或接口名称代替。"""
        super().__init__(message)
        self.index, self.field = index, field


def inventory(
    state: dict,
    items: list,
    *,
    login_enabled: bool = False,
    authorization_enabled: bool = False,
    confirm: bool = False,
) -> list[dict]:
    """校验页面归属和名称唯一性，同一接口跨页面复用时用途须一致。"""
    pages = {page["pageId"]: page for page in page_items(state)}
    slots = {(pid, a["actionId"], a["stepId"]) for pid, page in pages.items() for a in page["actions"]}
    restricted_pages, restricted_actions = (
        _restricted_authorization_targets(state) if authorization_enabled else (set(), set())
    )
    used = set()
    names, purposes, access = set(), {}, {}
    rows = Inventory(items=items).model_dump()["items"]
    for index, row in enumerate(rows):
        key = (row["pageId"], row["name"])
        if row["pageId"] not in pages or key in names:
            field = "pageId" if row["pageId"] not in pages else "name"
            raise InventoryFieldError(f"请检查「{row['name']}」的页面归属或重复名称。", index, field)
        if purposes.setdefault(row["name"], row["purpose"]) != row["purpose"]:
            raise InventoryFieldError(f"「{row['name']}」在不同页面用途不一致，请区分接口名称。", index, "name")
        controlled = authorization_enabled and _item_requires_authorization(row, restricted_pages, restricted_actions)
        if not login_enabled and row["requiresLogin"] is None:
            row["requiresLogin"] = False
        elif controlled and not confirm and row["requiresLogin"] is None:
            # 权限控制开启时，受控页面或受控操作关联接口默认建议登录后访问。
            row["requiresLogin"] = True
        if confirm:
            required = row["requiresLogin"]
            if required is None or (required and not login_enabled):
                raise ValueError(f"请在页面/API 清单确认「{row['name']}」的访问要求，并核对登录配置。")
            if controlled and not required:
                raise ValueError(f"「{row['name']}」归属受控页面或绑定受控操作，开启权限控制时访问要求必须为“登录后访问”。")
            if access.setdefault(row["name"], required) != required:
                raise ValueError(f"「{row['name']}」在不同页面的访问要求不一致。")
        names.add(key)
        for binding in row["bindings"]:
            slot = (row["pageId"], binding["actionId"], binding["stepId"])
            if slot not in slots or slot in used:
                raise InventoryFieldError(f"「{row['name']}」引用了无效或重复的页面操作。", index, "bindings")
            used.add(slot)
    return rows


def check_sources(
    items: list,
    sources: list,
    *,
    frontend_only: bool = False,
    backend_source_id: str = "",
) -> None:
    """拒绝选源缺项、资源类型混填、纯前端非外部 API 或跨接口域来源，以及共用接口指向不同来源。"""
    if len(items) != len(sources):
        raise ValueError("请为每个应用 API 选择来源。")
    seen = {}
    for item, ref in zip(items, sources, strict=True):
        if frontend_only and ref["kind"] != "external":
            raise ValueError(f"纯前端模式仅支持选择外部 API，请修改「{item['name']}」的数据来源。")
        keys = {k for k, value in ref.items() if value and k not in {"kind", "usageRules"}}
        expected = {"table": {"tables"}, "external": {"sourceId", "directoryId", "operationId"},
                    "compose": keys & {"tables", "operations", "rules"}}[ref["kind"]]
        if keys != expected:
            raise ValueError(f"请检查「{item['name']}」的数据来源或表名。")
        if frontend_only and backend_source_id and ref.get("sourceId") != backend_source_id:
            raise ValueError(f"纯前端模式仅支持选择已绑定后端接口域下的外部 API，请修改「{item['name']}」的数据来源。")
        if ref["kind"] in {"table", "compose"}:
            identities = [(t["sourceId"], t["table"]) for t in ref["tables"]]
            if len(set(identities)) != len(identities):
                raise ValueError(f"「{item['name']}」重复选择了同一张表。")
            # 选择顺序不影响跨页面共用接口的来源一致性。
            ref["tables"].sort(key=lambda t: (t["sourceId"], t["table"]))
        if seen.setdefault(item["name"], ref) != ref:
            raise ValueError(f"共用接口「{item['name']}」必须使用相同来源。")


def affected_planning_step(before: dict, after: dict, step: int) -> int | None:
    """只在确认内容发生变化时收回需要复核的后续步骤。"""
    if before == after:
        return None
    if step >= 3:
        return 4
    if step == 2 and all(row["name"] in after.get("contracts", {}) for row in after["items"]):
        return 4
    return 3


def advance(state: dict, step: int, confirmation: dict) -> dict:
    """只接收当前步骤允许修改的内容，修改清单后按页面和接口名保留可复用选择。"""
    from app.services.planning_inventory_revision import inventory_basis, prepare_inventory_review, review_inventory_changes
    from app.workspace.planning_input_documents import planning_capabilities

    config = ApplicationConfigRepository(state["workspace"]).load()
    data = dict(state.get("technical_planning_inputs") or {})
    if step >= 3 and data.get("inventoryReview"):
        raise ValueError("需求已变更，请先确认更新后的接口清单。")
    data.update(planning_capabilities(config))
    if not data["runiu"]:
        data.pop("usage", None)
    if step == 1:
        data.pop("inventoryChanges", None)
        effective_state = state
        if state.get("workspace"):
            from pathlib import Path
            from app.branding import WORKSPACE_ARTIFACT_DIR
            from app.workspace.prd_documents import PRD, PRODUCT, read_prd

            artifact_dir = Path(state["workspace"]).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR
            if (artifact_dir / PRD).is_file() and (artifact_dir / PRODUCT).is_file():
                # 步骤 1 可能修改了页面根路由并重编 product.json，按最新磁盘页面路径生成清单。
                bundle = read_prd(artifact_dir)
                effective_state = {**state, "product_plan": bundle.plan, "requirement_spec": bundle.spec}
        pages = page_items(effective_state)
        if confirmation.get("configurationChanged"):
            for key in ("inventoryBasis", "inventoryReview", "pendingUpdates"):
                data.pop(key, None)
            data.update(items=[], sources=[], contracts={})
            data.pop("tablePlans", None)
            data.pop("usage", None)
        if not config["auth"]["enable"]:
            # 关闭登录只影响需要登录的契约，其他契约在后续步骤继续核对数据来源。
            data["contracts"] = {name: record for name, record in data.get("contracts", {}).items()
                                 if not record["group"]["authentication"]["required"]
                                 and not record["group"]["endpoints"][0]["authentication"]["required"]}
        prepare_inventory_review(effective_state, data)
        if isinstance(data.get("inventoryBasis"), dict):
            scope_id = state.get("planning_scope_id") or state.get("active_thread_id", "")
            if scope_id and data["inventoryBasis"].get("scope") != scope_id:
                # 承接跨二次修改或新迭代的已确认基线后，将 scope 刷新为本轮作用域，
                # 保留 pages/contracts 业务哈希供 Step 2 核对变更。
                data["inventoryBasis"] = {**data["inventoryBasis"], "scope": scope_id}
        data["pages"] = pages
        data.setdefault("items", [])
    elif step == 2:
        rows = inventory(
            state,
            confirmation["items"],
            login_enabled=data["loginEnabled"],
            authorization_enabled=bool(data.get("authorizationEnabled")),
            confirm=True,
        )
        old = {row["name"]: ref for row, ref in zip(data["items"], data.get("sources", []))}
        basis = inventory_basis(state, rows)
        changed = review_inventory_changes(data, rows, basis, confirmation, state["workspace"])
        # 只在用户确认清单后失效受影响契约。仍存在的接口沿用原来源，新接口留待匹配。
        data["contracts"] = {name: record for name, record in data.get("contracts", {}).items()
                             if name not in changed}
        data["pendingUpdates"] = sorted((set(data.get("pendingUpdates", [])) | changed) & set(basis["contracts"]))
        data.pop("inventoryReview", None)
        data["inventoryBasis"] = basis
        data.update(items=rows, sources=[old.get(r["name"]) for r in rows])
    elif step == 3:
        choices = Choices.model_validate({k: v for k, v in confirmation.items() if k != "step"}).model_dump()
        # 按接口名绑定，同名跨页引用共享一份来源。其他接口可暂时未配置。
        targets = choices.pop("targets")
        scoped = data
        if "targets" in confirmation:
            names = {item["name"] for item in data["items"]}
            if not targets or len(set(targets)) != len(targets) or not set(targets) <= names or len(targets) != len(choices["sources"]):
                raise ValueError("请选择清单内的接口，并逐项提供来源。")
            selected = dict(zip(targets, choices["sources"], strict=True))
            rows = [item for item in data["items"] if item["name"] in selected]
            scoped = {**data, "items": rows}
            choices["sources"] = [selected[item["name"]] for item in rows]
        frontend_only = bool(data.get("frontendOnly"))
        check_sources(
            scoped["items"],
            choices["sources"],
            frontend_only=frontend_only,
            backend_source_id=str(data.get("backendSourceId") or ""),
        )
        if data["runiu"] and not choices["usage"].strip():
            raise ValueError("请填写孺牛审批的使用位置和用途。")
        from app.services.planning_contract_confirmation import bind_sources

        bound = bind_sources(state, scoped, choices)
        if not targets:
            return bound
        remaining = {name: record for name, record in data.get("contracts", {}).items() if name not in selected}
        return {**bound, "items": data["items"], "contracts": {**remaining, **bound["contracts"]},
                "sources": [selected.get(row["name"], source)
                            for row, source in zip(data["items"], data["sources"], strict=True)]}
    elif step == 4:
        # 草稿确认只核对所选接口，最终汇总和整份契约提交必须核对完整绑定。
        if "selections" not in confirmation and "discardContract" not in confirmation and (
            len(data.get("sources", [])) != len(data["items"]) or not all(data["sources"])
        ):
            raise ValueError("请先为全部接口确认数据来源。")
        if "discardContract" in confirmation:
            # 共用接口只保存一份契约，撤销引用时保留所有页面关联和来源。
            target = confirmation["discardContract"]
            contracts = dict(data.get("contracts") or {})
            if not isinstance(target, str) or target not in contracts:
                raise ValueError("该接口没有可放弃的已确认契约，请刷新后重试。")
            del contracts[target]
            return {**data, "contracts": contracts}
        from app.services.planning_contracts import confirm_one, verify_contracts

        if "contract" in confirmation:
            return confirm_one(state, data, confirmation)
        if "selections" in confirmation:
            from app.services.planning_contract_confirmation import confirm_selections

            return confirm_selections(state, data, confirmation)
        if state.get("active_thread_id"):
            from app.workspace.planning_contract_drafts import batch_store

            with batch_store(state) as batch:
                if any(row.review or row.execution for row in batch.entries.values()):
                    raise ValueError("请先完成接口冲突决策和澄清，再生成技术规划。")
        verify_contracts(
            data, evidence(state["workspace"], data), state=state,
            login=config["auth"]["enable"], frontend_only=bool(data.get("frontendOnly")),
        )
    return data


def resume_confirmed_configuration(state: dict) -> tuple[dict, dict] | None:
    """需求修订后复用本轮已确认的选型，按最新需求重新准备清单核对。"""
    from app.services.technical_planning_configuration import check_planning_configuration
    from app.workspace.planning_input_documents import read_planning_inputs, scoped_inventory

    scope = state.get("planning_scope_id") or state.get("active_thread_id")
    if not scope or not state.get("workspace"):
        return None
    # 已确认清单可以证明选型已完成。尚未确认清单时，以本轮第一步的确认记录为准。
    previous = scoped_inventory(state["workspace"], scope)
    if not previous and state.get("technical_configuration_scope") != scope:
        return None
    config = ApplicationConfigRepository(state["workspace"]).load()
    try:
        check_planning_configuration(config, state, 1)
    except ValueError:
        # 新需求可能新增授权或孺牛依赖，仍需用户补全技术配置。
        return None
    receipt = commit_planning_confirmation(
        {**state, "technical_planning_inputs": previous},
        {"step": 1, "configurationChanged": False},
        reviewing_inventory=bool(previous),
    )
    return read_planning_inputs(state["workspace"]), receipt


def commit_planning_confirmation(state: dict, confirmation: dict, *, reviewing_inventory: bool = False) -> dict:
    """按本次实际变化发布草稿，向原生流程返回继续步骤所需的标记。"""
    from app.workspace.planning_input_documents import save_planning_inputs, scoped_inventory

    step = confirmation["step"]
    before = state.get("technical_planning_inputs") or {}
    disk_before = before
    carried_over = False
    if step == 1 and not before and not confirmation.get("configurationChanged"):
        scope_id = state.get("planning_scope_id") or state.get("active_thread_id", "")
        # 需求修订交接后新线程没有下游状态。优先接续同一规划作用域的已确认清单；
        # 若因二次修改或新迭代切换了作用域，则从已确认正式基线交接还原来源与契约。
        before = scoped_inventory(state["workspace"], scope_id)
        if before:
            disk_before = before
        else:
            from app.services.planning_inputs_carryover import read_planning_inputs_carryover

            config = ApplicationConfigRepository(state["workspace"]).load()
            carried = read_planning_inputs_carryover(state["workspace"], config=config)
            if carried:
                before = carried
                disk_before = {}
                carried_over = True
        state = {**state, "technical_planning_inputs": before}
    inputs = advance(state, step, confirmation)
    if reviewing_inventory and step == 1 and inputs.get("inventoryBasis"):
        # 修订未影响接口时也展示清单核对结果，空页面范围无需调用模型。
        inputs.setdefault("inventoryReview", {"pageIds": [], "affected": [], "previousPages": before["pages"]})
    inputs.setdefault("contracts", {})
    if "pendingUpdates" in inputs:
        pending = [name for name in inputs["pendingUpdates"] if name not in inputs["contracts"]]
        if pending:
            inputs["pendingUpdates"] = pending
        else:
            inputs.pop("pendingUpdates")
    inputs.setdefault("sources", [None] * len(inputs["items"]))
    if not inputs.get("runiu") or not inputs.get("usage", "").strip():
        inputs.pop("usage", None)
    # 清单调整用途时保留仍被选中的共享表，最后一个引用移除后才清理。
    used = {(t["sourceId"], t["table"]) for ref in inputs["sources"] if ref for t in ref.get("tables", [])}
    plans = [p for p in inputs.get("tablePlans", []) if (p["sourceId"], p["table"]) in used]
    if plans:
        inputs["tablePlans"] = plans
    else:
        inputs.pop("tablePlans", None)
    affected = None
    if step == 1 and (confirmation.get("configurationChanged") or inputs.get("inventoryReview") or carried_over):
        # 增量核对或跨轮次基线承接期间先在第二步核对清单，不能直接跳到旧来源或契约。
        affected = 2
    else:
        affected = affected_planning_step(before, inputs, step)
    saved = save_planning_inputs(state["workspace"], disk_before, inputs, discard_plan=affected is not None)
    confirmed = set()
    if step == 4 and "contract" in confirmation:
        confirmed.add(confirmation["target"].strip())
    elif step == 4 and "selections" in confirmation:
        confirmed.update(row["target"].strip() for row in confirmation["selections"])
    discarded = {confirmation["discardContract"]} if step == 4 and "discardContract" in confirmation else set()
    # 仅在发布成功后清理该接口的暂存结果，避免重新展示旧草稿。
    try:
        from app.workspace.planning_contract_drafts import clear_confirmed, reconcile_drafts

        if confirmed or discarded:
            clear_confirmed(state, confirmed | discarded)
            if confirmed:
                clear_confirmed({**state, "planning_batch_mode": "match"}, confirmed)
        elif step == 3:
            # 同名接口只清理一次，避免旧来源的预览覆盖本次已确认的绑定。
            changed = {row["name"] for row, old, new in zip(inputs["items"], before["sources"], inputs["sources"])
                       if old != new}
            changed.update(set(before.get("contracts", {})) - set(inputs["contracts"]))
            if changed:
                clear_confirmed(state, changed)
            # 确认后以清单为准，结束本轮匹配，不影响未改动接口的契约队列。
            clear_confirmed({**state, "planning_batch_mode": "match"},
                            set(confirmation.get("targets") or [item["name"] for item in inputs["items"]]))
        elif step in {1, 2} and affected is not None:
            if step == 2:
                # 同线程重新确认时，旧问题和暂存结果也不能跨业务版本继续使用。
                previous = (before.get("inventoryBasis") or {}).get("contracts", {})
                current = saved["inventoryBasis"]["contracts"]
                stale = {name for name in previous if previous[name] != current.get(name)}
                if stale:
                    for mode in ("match", "generate"):
                        clear_confirmed({**state, "planning_batch_mode": mode, "technical_planning_inputs": saved}, stale)
            reconcile_drafts(state, saved)
    except Exception:
        logger.warning("技术规划清单已保存，未能同步清理契约缓存。", exc_info=True)
    return {"step": step, "stayOnStep": bool(confirmed or discarded), "affectedStep": affected}


class SourceUnavailable(ValueError):
    """所选资源缺失或已变化，允许用户调整来源后再试。"""


def planning_operation_path(path: str) -> str:
    """选源和契约仅使用路由路径。域名、查询取值和片段不进入模型上下文或草稿。"""
    return urlsplit(path.strip()).path


def evidence(workspace: str, data: dict) -> list[dict]:
    """每个选中资源只读取一次，字段投影排除鉴权头、默认值、样本与连接信息。"""
    from app.services.api_design import load_database_columns, load_external_operation
    from app.services.data_sources import public_catalog

    # 将接口与表的多对多关系按物理资源汇总，重叠的表只读取一次。
    grouped = {}
    composition_apis = set()
    for item, ref in zip(data["items"], data["sources"], strict=True):
        # 编排保留接口标识，所选表与外部接口沿用统一目录、脱敏和去重规则。
        refs = [] if ref["kind"] == "table" else [ref]
        if ref["kind"] in {"table", "compose"}:
            for t in ref["tables"]:
                if ref["kind"] == "compose" and data.get("builtin") and t["sourceId"] != "application-database":
                    raise SourceUnavailable("编排引用的表不属于当前数据库类型，请重新选择。")
                refs.append({"kind": "table", **t})
        if ref["kind"] == "compose":
            refs.extend({"kind": "external", "table": "", **op} for op in ref["operations"])
            composition_apis.update((op["sourceId"], op["directoryId"], op["operationId"]) for op in ref["operations"])
        for resource in refs:
            key = (resource["kind"], resource["sourceId"], resource["table"],
                   resource.get("directoryId"), resource.get("operationId"),
                   item["name"] if resource["kind"] == "compose" else None)
            _, users = grouped.setdefault(key, (resource, []))
            if item["name"] not in users:
                users.append(item["name"])
    from app.services.planning_tables import catalog, identity, inspect_table

    plans = {identity(p): p for p in data.get("tablePlans", [])}
    catalogs = {}
    result = []
    for ref, users in grouped.values():
        row = {"apis": users, "kind": ref["kind"], "table": ref["table"]}
        result.append(row)
        # 技术规划只汇总依赖，详细编排由开发阶段的字段映射生成。
        if ref["kind"] == "compose":
            continue
        sid = ref["sourceId"]
        try:
            if ref["kind"] == "table" and identity(ref) in plans:
                plan = plans[identity(ref)]
                if sid not in catalogs:
                    catalogs[sid] = catalog(workspace, sid)
                fields, ready = inspect_table(workspace, plan, catalogs[sid])
                if not ready:
                    raise ValueError("实际表或新增列尚未就绪，请先执行并核验。")
                row.update(name=plan["sourceName"], sourceId=sid, schema=plan["schema"])
            elif ref["kind"] == "table" and sid == "application-database" and data.get("builtin"):
                from app.services.managed_database_metadata import read_managed_columns

                fields = read_managed_columns(workspace, sid, ref["table"])["columns"]
                row.update(name="平台内置数据库", sourceId=sid)
            elif ref["kind"] == "table":
                source = next(s for s in public_catalog(workspace, source_id=sid).sources if s.id == sid and s.type == "database")
                # 从应用配置导入的外置库也使用 application-database，仅凭 ID 不能判定为内置库。
                if sid == "application-database" and source.mode == "builtin" and not data.get("builtin"):
                    raise ValueError("应用当前未启用内置数据库")
                if source.mode != "builtin" and not any(t.table == ref["table"] for t in source.managed_tables):
                    raise ValueError("数据表已取消登记")
                fields = load_database_columns(workspace, sid, ref["table"])["columns"]
                row.update(name=source.name, sourceId=sid)
            elif ref["kind"] == "external":
                op = load_external_operation(workspace, sid, ref["directoryId"], ref["operationId"])
                row.update(
                    name=op["sourceName"],
                    operationName=str(op["operation"].get("name") or ""),
                    method=op["operation"]["method"],
                    path=planning_operation_path(op["operation"]["path"]),
                )
                if op.get("runiuRelatedKey"):
                    if data.get("frontendOnly"):
                        raise SourceUnavailable("孺牛必须通过应用后端调用。")
                    if (sid, ref["directoryId"], ref["operationId"]) in composition_apis:
                        raise SourceUnavailable("孺牛 API 必须直接选为应用接口的来源。")
                    row.update(
                        runiuRelatedKey=op["runiuRelatedKey"], sourceId=sid,
                        directoryId=ref["directoryId"], operationId=ref["operationId"],
                    )
                fields = [f for f in op["fields"] if f.get("section") not in {"header", "headers"}]
            else:
                continue
        except SourceUnavailable:
            raise
        except (ValueError, KeyError, StopIteration, OSError) as exc:
            if ref["kind"] == "table" and identity(ref) in plans and isinstance(exc, ValueError):
                raise SourceUnavailable(f"「{users[0]}」表方案核验失败：{exc}") from exc
            resource_name = ref["table"] or ref.get("operationId", "")
            raise SourceUnavailable(f"「{users[0]}」引用的资源 {resource_name} 已变化或无法读取，请刷新目录后重新选择。") from exc
        if not fields and ref["kind"] == "table":
            raise SourceUnavailable(f"「{users[0]}」未读到 {ref['table']} 的表结构，请检查数据源访问权限。")
        row["fields"] = [{k: v for k, v in field.items() if k in {
            "name", "path", "section", "type", "required", "description", "primaryKey", "autoIncrement"
        }} for field in fields]
    return result

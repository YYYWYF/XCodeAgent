"""契约设计单份和批量确认的共同预检。只构造下一份完整清单，写盘由确认动作统一完成。"""

from copy import deepcopy
from typing import Literal
from uuid import uuid4

from pydantic import Field

from app.services.application_config.repository import ApplicationConfigRepository
from app.services.planning_contracts import fingerprint, scope, verify_contracts
from app.services.planning_tables import identity, verified_source
from app.services.technical_planning_inputs import InputModel, check_sources, evidence
from app.workspace.planning_contract_drafts import batch_store, read_selections


class Selection(InputModel):
    """只接受用户实际审阅的版本，不能随批量确认上传替换后的正文。"""

    target: str = Field(min_length=1, max_length=128)
    draftId: str = Field(min_length=1, max_length=128)


class BatchConfirmation(InputModel):
    """用户从当前规划线程选中的一组契约。"""

    step: Literal[4]
    selections: list[Selection] = Field(min_length=1, max_length=160)
    usage: str = Field(max_length=1000)


def confirm_selections(state: dict, data: dict, answer: dict) -> dict:
    """按名称读取用户选中的草稿，拒绝跨页重复提交或伪造的目标。"""
    payload = BatchConfirmation.model_validate(answer)
    requested = {item.target: item.draftId for item in payload.selections}
    if len(requested) != len(payload.selections):
        raise ValueError("同一接口只能确认一次。")
    names = {row["name"] for row in data["items"]}
    for name in requested:
        if name not in names or (name in data.get("contracts", {}) and len(requested) != 1):
            raise ValueError(f"「{name}」不在清单中或需要单独确认修订，请刷新后重试。")
    drafts = read_selections(state, requested)
    # 仅采用服务端按版本读取的换源草稿，任一校验失败都不会改动正式清单。
    replacements = {name: row["source"] for name, row in drafts.items() if row.get("replaceSource")}
    if replacements:
        check_recommendations(state, replacements)
        data = {**data, "sources": [replacements.get(item["name"], ref)
                                   for item, ref in zip(data["items"], data["sources"], strict=True)]}
    return apply_contracts(state, data, drafts, payload.usage)


def _verified_plans(state: dict, data: dict, drafts: dict, frontend_only: bool) -> tuple[dict, dict]:
    """对照同一份旧清单核验每个表方案，避免重复合入不同接口共用的新增列。"""
    original = {identity(plan): plan for plan in data.get("tablePlans", [])}
    updates, added = {}, {}
    for name, draft in drafts.items():
        source, contract = draft["source"], draft["contract"]
        if "proposal" not in contract:
            if "changes" in contract:
                raise ValueError(f"「{name}」缺少表方案，请重新核验。")
            continue
        if frontend_only or source["kind"] != "table" or not source["tables"]:
            raise ValueError(f"「{name}」只有数据库契约可关联表设计。")
        target = {**source, "sourceId": source["tables"][0]["sourceId"]}
        try:
            reviewed, changes = verified_source(state["workspace"], data, target, contract["proposal"])
        except ValueError as exc:
            raise ValueError(f"「{name}」表方案核验失败，{exc}") from exc
        if changes != contract.get("changes") or source["tables"] != target["tables"]:
            raise ValueError(f"「{name}」表设计或来源已变化，请重新生成。")
        plans = {identity(p): p for p in reviewed["tablePlans"]}
        for change in changes:
            key = identity(change)
            if updates.setdefault(key, plans[key]) != plans[key]:
                raise ValueError(f"「{name}」与同批其他接口的 {change['table']} 表方案不一致，请核对。")
            if change["operation"] == "alter":
                added[key] = {c["name"] for c in change["fields"]}
    if not updates:
        return data, added
    return {**data, "tablePlans": list({**original, **updates}.values())}, added


def _check_shared_tables(state: dict, data: dict, records: dict, added: dict) -> None:
    """对已确认且共用扩展表的接口，仅允许本次已核验的可空列影响指纹。"""
    if not added:
        return
    old_plans = {identity(p) for p in state["technical_planning_inputs"].get("tablePlans", [])}
    refs = {r["name"]: ref for r, ref in zip(data["items"], data["sources"], strict=True)}
    for name, record in records.items():
        source = refs.get(name)
        if not source or not any(identity(t) in added for t in source["tables"]):
            continue
        rows, actual, stamp = scope(data, name, source, state["workspace"], state=state)
        if record["fingerprint"] == stamp:
            continue
        # 从当前真实结构移除本次新增列，反推其他接口确认时所见的结构。
        baseline = deepcopy(actual)
        for row in baseline:
            if row["kind"] == "table" and identity(row) in added:
                row["fields"] = [c for c in row["fields"] if c["name"] not in added[identity(row)]]
                if identity(row) not in old_plans:
                    row.pop("schema", None)
        if record["fingerprint"] != fingerprint(rows, source, baseline, state=state):
            raise ValueError(f"「{name}」共用表还有其他结构变化，请先重新核对该契约。")
        records[name] = {**record, "fingerprint": stamp}


def _binding_key(source: dict) -> tuple:
    """按实际资源识别推荐，手动更换资源则独立处理。"""
    return (source["kind"], source["sourceId"], source["directoryId"], source["operationId"],
            sorted((row["sourceId"], row["table"]) for row in source["tables"]), source["operations"])


def approve_sources(data: dict, batch, approvals: list) -> None:
    """校验整批推荐版本和资源。"""
    updates = []
    for approval in approvals:
        name = approval.target
        entry = batch.entries.get(name)
        source = approval.source.model_dump()
        check_sources([{"name": name}], [source], frontend_only=bool(data.get("frontendOnly")),
                      backend_source_id=data.get("backendSourceId") or "")
        if (not entry or entry.status != "matched" or entry.matchId != approval.matchId or not entry.source
                or _binding_key(entry.source.model_dump()) != _binding_key(source)):
            raise ValueError(f"「{name}」推荐来源已变化，请刷新后重新确认。")
        updates.append((entry, approval.source))
    for entry, source in updates:
        entry.source = source
        entry.sourceConfirmed = True
        # 每次确认都更新版本，过期窗口不能覆盖已确认的来源。
        entry.matchId = uuid4().hex


def check_recommendations(state: dict, refs: dict) -> None:
    """校验实际引用的推荐版本和资源，首次绑定与换源修订共用。"""
    # 单项或批量确认只更新推荐草稿，绑定对应接口时才正式写入清单。
    if state.get("active_thread_id"):
        with batch_store({**state, "planning_batch_mode": "match"}) as batch:
            for name, entry in batch.entries.items():
                if entry.execution:
                    raise ValueError("请等待数据来源匹配完成。")
                if not entry.matchId or not entry.source or name not in refs:
                    continue
                suggested = entry.source.model_dump()
                if _binding_key(suggested) == _binding_key(refs[name]) and not entry.sourceConfirmed:
                    raise ValueError(f"请先确认「{name}」的 AI 推荐来源。")


def bind_sources(state: dict, data: dict, choices: dict) -> dict:
    """按真实来源重算接口指纹，仅保留输入未变化的契约。"""
    designs = choices.pop("tableDesigns")
    data = {**data, **choices}
    refs = {row["name"]: ref for row, ref in zip(data["items"], data["sources"], strict=True)}
    check_recommendations(state, refs)
    if not designs.keys() <= refs.keys():
        raise ValueError("表方案对应的接口不在当前清单中。")
    if designs:
        drafts = {name: {"source": refs[name], "contract": design} for name, design in designs.items()}
        data, _ = _verified_plans(state, data, drafts, bool(data.get("frontendOnly")))
    resources = evidence(state["workspace"], data)
    retained = {}
    for name, record in data.get("contracts", {}).items():
        rows = [row for row in data["items"] if row["name"] == name]
        scoped = [resource for resource in resources if name in resource["apis"]]
        if rows and record.get("fingerprint") == fingerprint(rows, refs[name], scoped, state=state):
            retained[name] = record
    return {**data, "contracts": retained}


def apply_contracts(state: dict, data: dict, drafts: dict, usage: str) -> dict:
    """按已确认来源校验选中的契约，同批所用表和外部接口去重读取。"""
    config = ApplicationConfigRepository(state["workspace"]).load()
    frontend_only = (config.get("engineering") or {}).get("type") == "frontend"
    rows = [item for item in data["items"] if item["name"] in drafts]
    sources = [drafts[row["name"]]["source"] for row in rows]
    check_sources(rows, sources, frontend_only=frontend_only, backend_source_id=data.get("backendSourceId") or "")
    # 契约只能使用当前接口已绑定的来源，禁止用旧预览或请求体替换绑定。
    if usage.strip() != data.get("usage", "").strip():
        raise ValueError("请在契约设计中重新配置来源并确认审批用途。")
    for row, saved in zip(data["items"], data["sources"], strict=True):
        if row["name"] in drafts and saved != drafts[row["name"]]["source"]:
            raise ValueError(f"「{row['name']}」来源已变化，请在契约设计中重新配置来源。")
    data, added = _verified_plans(state, data, drafts, frontend_only)
    records = {name: record for name, record in data.get("contracts", {}).items() if name not in drafts}
    _check_shared_tables(state, data, records, added)
    for name, draft in drafts.items():
        # 表变更单独归入 tablePlans，契约目录只保留编译后的正文、索引和校验依据。
        record = draft["contract"]
        records[name] = {k: record[k] for k in ("group", "markdown", "fingerprint") if k in record}
    scoped = {**data, "items": rows, "sources": sources, "contracts": records}
    verify_contracts(scoped, evidence(state["workspace"], scoped), state=state,
                     login=config["auth"]["enable"], frontend_only=frontend_only)

    return {**data, "contracts": records}

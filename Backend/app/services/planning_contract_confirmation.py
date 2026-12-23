"""第三步单份和批量确认的共同预检。只构造下一份完整清单，写盘由确认动作统一完成。"""

from copy import deepcopy
from typing import Literal

from pydantic import Field

from app.services.application_config.repository import ApplicationConfigRepository
from app.services.planning_contracts import fingerprint, scope, verify_contracts
from app.services.planning_tables import identity, verified_source
from app.services.technical_planning_inputs import InputModel, check_sources, evidence
from app.workspace.planning_contract_drafts import read_selections


class Selection(InputModel):
    """只接受用户实际审阅的版本，不能随批量确认上传替换后的正文。"""

    target: str = Field(min_length=1, max_length=128)
    draftId: str = Field(min_length=1, max_length=128)


class BatchConfirmation(InputModel):
    """用户从当前规划线程选中的一组契约。"""

    step: Literal[3]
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
    return apply_contracts(state, data, read_selections(state, requested), payload.usage)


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
        rows, actual, stamp = scope(data, name, source, state["workspace"])
        if record["fingerprint"] == stamp:
            continue
        # 从当前真实结构移除本次新增列，反推其他接口确认时所见的结构。
        baseline = deepcopy(actual)
        for row in baseline:
            if row["kind"] == "table" and identity(row) in added:
                row["fields"] = [c for c in row["fields"] if c["name"] not in added[identity(row)]]
                if identity(row) not in old_plans:
                    row.pop("schema", None)
        if record["fingerprint"] != fingerprint(rows, source, baseline):
            raise ValueError(f"「{name}」共用表还有其他结构变化，请先重新核对该契约。")
        records[name] = {**record, "fingerprint": stamp}


def apply_contracts(state: dict, data: dict, drafts: dict, usage: str) -> dict:
    """按选中范围更新来源，对同一批所用表和外部接口去重读取，并一次校验全部契约。"""
    config = ApplicationConfigRepository(state["workspace"]).load()
    frontend_only = (config.get("engineering") or {}).get("type") == "frontend"
    rows = [item for item in data["items"] if item["name"] in drafts]
    sources = [drafts[row["name"]]["source"] for row in rows]
    check_sources(rows, sources, frontend_only=frontend_only, backend_source_id=data.get("backendSourceId") or "")
    data, added = _verified_plans(state, data, drafts, frontend_only)
    records = {name: record for name, record in data.get("contracts", {}).items() if name not in drafts}
    _check_shared_tables(state, data, records, added)
    for name, draft in drafts.items():
        # 表变更单独归入 tablePlans，契约目录只保留编译后的正文、索引和校验依据。
        record = draft["contract"]
        records[name] = {k: record[k] for k in ("group", "markdown", "fingerprint") if k in record}
    scoped = {**data, "items": rows, "sources": sources, "contracts": records}
    verify_contracts(scoped, evidence(state["workspace"], scoped),
                     login=config["auth"]["enable"], frontend_only=frontend_only)

    # 共享接口分布在多行；未选择的接口和来源只能来自已有工作区清单。
    refs = [drafts[row["name"]]["source"] if row["name"] in drafts else saved
            for row, saved in zip(data["items"], data["sources"], strict=True)]
    return {**data, "contracts": records, "sources": refs, "usage": usage}

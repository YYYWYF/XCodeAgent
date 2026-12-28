"""开发阶段仅为正式业务编排提供建表动作，复用计划阶段的设计、执行和核验。"""

from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictBool

from app.services.api_design import find_endpoint
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_tables import add_verified, database_binding, encoded, read_registry, registry_path
from app.services.endpoint_design_detail import EndpointDesignDetailRequest, _read_current_technical_plan
from app.services.planning_table_actions import table_action
from app.services.technical_planning_inputs import Resource
from app.workspace.endpoint_design_documents import technical_plan_sha256
from app.workspace.prd_documents import _replace
from app.workspace.technical_plan_documents import LOCK


class DevelopmentTableAction(EndpointDesignDetailRequest):
    """请求只指定一个正式接口，不能覆盖其他 API 或替换规划内容。"""

    action: Literal["designTables", "generateTableSql", "executeTable", "verifyTables", "readPending"]
    technicalPlanHash: str = Field(pattern=r"^[0-9a-f]{64}$")
    target: str = Field(min_length=1, max_length=128)
    source: dict
    feedback: str = Field(default="", max_length=4000)
    proposal: dict | None = None
    confirmed: StrictBool = False
    table: str = Field(default="", max_length=64)


# 未提交的预览只在当前服务进程有效。已提交项独立落盘，重启后只核验，不重发。
_previews = OrderedDict()


def _context(request):
    """核对正式规划、来源、应用绑定与工程模式，不能用前端切换来源绕过。"""
    root = Path(request.workspace_root).resolve()
    plan = _read_current_technical_plan(root)
    if plan.get("confirmation_status") != "confirmed" or technical_plan_sha256(root) != request.technicalPlanHash:
        raise ValueError("技术规划已变化，请重新加载接口。")
    group, ep = find_endpoint(plan, request.api_contract_id, request.endpoint_id)
    data = read_registry(root)
    row = data["sources"].get(group["id"], {}).get(ep["id"], {})
    if (row.get("source", {}).get("kind") != "compose" or row.get("name") != request.target
            or ep["name"] != request.target or "deleted" in (ep.get("_change_status"), group.get("_change_status"))):
        raise ValueError("仅已确认的业务编排接口可在开发阶段设计表。")
    config = ApplicationConfigRepository(root).load()
    if (config.get("engineering") or {}).get("type") == "frontend" or database_binding(config) != data["binding"]:
        raise ValueError("当前工程或数据库不允许该操作。")
    source = Resource.model_validate(request.source)
    if source.kind != "table" or any(ref.sourceId != source.sourceId for ref in source.tables):
        raise ValueError("请选择同一数据库下的数据表。")
    item = {"pageId": "", "name": ep["name"], "purpose": ep.get("summary") or ep["name"]}
    state = {"workspace": str(root), "technical_planning_inputs": {
        "items": [item], "sources": [source.model_dump()], "builtin": bool(data["binding"]),
        "tablePlans": list(data["tables"].values())}}
    return root, data, config, state


def _preview_key(root, request, plan, binding):
    """绑定规划、接口、所选库和表、原始 SQL，防止客户端换表或改写 SQL。"""
    return sha256(encoded([str(root), request.technicalPlanHash, request.api_contract_id, request.endpoint_id,
                           binding, request.source, plan])).hexdigest()


def run_development_tables(request):
    """模型调用不占用规划锁，实际提交及回执核验串行处理。"""
    with LOCK:
        root, data, config, state = _context(request)
        owner = [request.api_contract_id, request.endpoint_id]
        if request.action == "readPending":
            pending = [v for v in data["pending"].values() if v["owner"] == owner]
            return {"pending": pending}
        if request.action in ("executeTable", "verifyTables"):
            return _apply(root, data, config, state, request, owner)
    result = table_action(state, request, config)
    if request.action == "generateTableSql" and result.get("sql") and data["binding"]:
        plan = next(row for row in request.proposal["changes"] if row["table"] == request.table)
        key = _preview_key(root, request, {**plan, "sql": result["sql"]}, data["binding"])
        with LOCK:
            _previews[key] = True
            if len(_previews) > 1024:
                _previews.popitem(last=False)
    return result


def _apply(root, data, config, state, request, owner):
    """只登记本接口已逐表确认提交且真实列核验通过的变更。"""
    from app.services.planning_table_execution import run_table_action

    if request.action == "executeTable" and (request.table in data["pending"]
            or any(v["owner"] != owner for v in data["pending"].values())):
        raise ValueError("有已受理的表变更，请先在原业务编排中核验。")

    def before_submit(plan):
        """发送前持久化用户确认的 SQL，网络中断后仍可找回核对。"""
        name = plan["table"]
        key = _preview_key(root, request, plan, data["binding"])
        if key not in _previews:
            raise ValueError("SQL 预览已失效或被修改，请重新生成并确认。")
        if plan["operation"] == "create" and name in data["tables"]:
            raise ValueError("已有该表的正式记录，不能重复创建。")
        data["pending"][name] = {"owner": owner, "source": request.source, "plan": plan}
        _replace(registry_path(root), encoded(data))
        del _previews[key]

    from app.services.managed_table_client import ManagedTableError
    original = set(data["pending"])
    try:
        result = run_table_action(state, request, config, before_submit=before_submit, receipts=data["pending"])
    except ManagedTableError as exc:
        # 明确拒绝不会产生远端变更。网络中断等结果不确定的场景仍须保留回执。
        if not exc.uncertain and request.table in data["pending"] and request.table not in original:
            del data["pending"][request.table]
            _replace(registry_path(root), encoded(data))
        raise
    if result.get("operationId"):
        data["pending"][request.table]["operationId"] = result["operationId"]
        _replace(registry_path(root), encoded(data))
        return result
    for plan, status in zip(request.proposal["changes"], result["statuses"], strict=True):
        pending = data["pending"].get(plan["table"])
        if not pending or pending["owner"] != owner or pending["plan"] != plan:
            continue
        if status == "结构已核验":
            add_verified(data, plan)
            data["operations"].append({"owner": owner, "table": plan["table"],
                "operation": plan["operation"], "operationId": pending.get("operationId"),
                "sqlHash": sha256(plan["sql"].encode("utf-8")).hexdigest(), "verified": True})
        elif status == "执行失败 · 可重试":
            _previews[_preview_key(root, request, plan, data["binding"])] = True
        else:
            continue
        del data["pending"][plan["table"]]
        _replace(registry_path(root), encoded(data))
    return result

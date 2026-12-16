"""首版组装数据类型表，使用正式 Markdown 规则解析、修正和复验。"""

from contextlib import contextmanager

from app.agents.main.technical_plan_catalog_conflict import CatalogContractConflict
from app.agents.main.technical_plan_catalog_parts_validation import (
    validate_backend_registry, validate_endpoint_directory, validate_entity_fields, validate_page_bindings,
)
from app.agents.main.technical_plan_diagnostics import WholePlanIssues
from app.agents.main.technical_plan_draft_responses import expand_standard_responses
from app.agents.main.technical_plan_draft_types import assemble_draft_types
from app.agents.main.technical_plan_generation_validation import validate_catalog, validate_contract, validate_page
from app.agents.main.technical_plan_line_errors import RowIssue, ScopedIssue
from app.agents.main.technical_plan_catalog_repair import business_slots
from app.agents.main.technical_plan_markdown_fields import unwrap_markdown
from app.workspace.technical_plan_source import parse_source, preamble


class WholePlanDraft:
    """整篇生成和局部修复后都从同一份 Markdown 原文重新编译。"""

    def __init__(self, product: dict, enabled: bool):
        """绑定本次确认的页面及登录能力。"""
        self.product = product
        self.enabled = enabled
        self.text = ""

    @contextmanager
    def section(self, title: str):
        """按原文位置记录精确的修复范围。"""
        try:
            yield
        except CatalogContractConflict:
            raise
        except ValueError as exc:
            raise ScopedIssue(title, exc) from exc

    def parse(self, text: str) -> dict:
        """诊断和纠错共用同一版组装正文，平台架构不占正文行号。"""
        self.text = text
        try:
            body, offset = unwrap_markdown(text)
            self.text, errors = assemble_draft_types(body)
            if not errors:
                self.text = expand_standard_responses(self.text)
                plan = parse_source("\n" * offset + self.text, prefix=preamble({}))
                validate_source(plan, self.product, self.enabled, self)
                return plan
        except ValueError as exc:
            raise WholePlanIssues(self.text, self.product, exc) from exc
        raise WholePlanIssues(self.text, self.product, list(errors.values()), invalid_lists=set(errors))


def validate_source(plan: dict, product: dict, enabled: bool, draft: WholePlanDraft | None = None) -> None:
    """页面归属由原文依赖计算，仍核对目录冲突、字段、路由和每个业务步骤。"""
    draft = draft or WholePlanDraft(product, enabled)
    pages = {p["pageId"]: p for p in plan["pages"]}
    expected = {p["pageId"]: p for p in product["pages"] if p.get("_change_status") != "deleted"}
    if pages.keys() != expected.keys():
        raise ValueError(f"页面依赖章节与产品页面不一致，请检查：{sorted(pages.keys() ^ expected.keys())}")
    entities = plan["entities"]
    identities = [{k: e[k] for k in ("id", "name", "description")} for e in entities]
    for entity, identity in zip(entities, identities, strict=True):
        with draft.section("实体字段 " + entity["id"]):
            validate_entity_fields({"fields": entity["fields"]}, identity)
    catalog = {"entities": [{**identity, "fields": e["fields"]} for e, identity in zip(entities, identities, strict=True)],
               "contracts": [], "action_bindings": []}
    # 先定位页面中的错误引用，避免唯一的调用写错后被误报为分组没有关联页面。
    endpoints = {e["id"]: e for group in plan["api_contracts"] for e in group["endpoints"]}
    for pid, page in pages.items():
        for dep in page["references"]["endpoint_dependencies"]:
            eid = dep["endpoint_id"]
            if eid not in endpoints:
                raise RowIssue("页面依赖引用了目录中不存在的 Endpoint。", {"接口": eid}, title="页面依赖 " + pid)
            if dep["required_for_initial_load"] and endpoints[eid]["method"] != "GET":
                raise RowIssue("首屏只可自动读取 GET 接口。", {"接口": eid}, title="页面依赖 " + pid)
    groups = []
    for group in plan["api_contracts"]:
        ids = {ep["id"] for ep in group["endpoints"]}
        owners = [pid for pid, page in pages.items() if any(
            dep["endpoint_id"] in ids for dep in page["references"]["endpoint_dependencies"])]
        groups.append({**{k: group[k] for k in ("id", "name", "entity_ids", "base_path")}, "page_ids": owners})
    registry = validate_backend_registry({"entities": identities, "contracts": groups}, product)
    for group, spec in zip(plan["api_contracts"], groups, strict=True):
        if not enabled:
            if group["authentication"]["required"]:
                raise RowIssue("当前应用未启用登录。", {"标识": group["id"]}, title="接口分组")
            for endpoint in group["endpoints"]:
                if endpoint["authentication"]["required"]:
                    raise RowIssue("当前应用未启用登录。", {"接口": endpoint["id"]}, title="接口 " + group["id"])
        entries = [{k: ep[k] for k in ("id", "name", "method", "path", "summary")} for ep in group["endpoints"]]
        with draft.section("接口 " + group["id"]):
            validate_endpoint_directory({"endpoints": entries}, identity=spec, entities=catalog["entities"],
                                        completed=catalog["contracts"], product=product, registry=registry)
            spec["endpoints"] = entries
            catalog["contracts"].append(spec)
            validate_contract({"api_contracts": [group]}, catalog, spec)
    confirmed_slots = business_slots(product)
    for pid, page in pages.items():
        refs = page["references"]
        # 在页面映射被编译、合并之前，用原始表格身份保留可修复的行。
        dependencies = {dep["endpoint_id"] for dep in refs["endpoint_dependencies"]}
        for action in refs["action_implementations"]:
            for step in action.get("stepBindings", [action]):
                aid, sid = action["actionId"], step.get("stepId")
                identity = {"操作": aid, "步骤": sid or ""}
                if (pid, aid, sid) not in confirmed_slots:
                    raise RowIssue("操作或步骤不属于当前页面已确认的业务操作。", identity, title="页面操作 " + pid)
                if step["endpointId"] not in dependencies:
                    raise RowIssue("操作使用的接口未列入本页依赖。", identity, title="页面操作 " + pid)
        with draft.section("页面 " + pid):
            validate_page({"pages": [page]}, expected[pid], plan["api_contracts"])
            bindings = []
            for dep in refs["endpoint_dependencies"]:
                eid = dep["endpoint_id"]
                slots = [(action["actionId"], step.get("stepId")) for action in refs["action_implementations"]
                         for step in action.get("stepBindings", [action]) if step["endpointId"] == eid]
                for aid, sid in slots or [(None, None)]:
                    bindings.append(dict(pageId=pid, actionId=aid, stepId=sid, endpointId=eid,
                        required_for_initial_load=dep["required_for_initial_load"], trigger=dep["trigger"]))
            validate_page_bindings({"action_bindings": bindings}, page=expected[pid], catalog=catalog)
            catalog["action_bindings"].extend(bindings)
    validate_catalog(catalog, product)

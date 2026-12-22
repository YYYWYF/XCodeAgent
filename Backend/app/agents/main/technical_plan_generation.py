"""首版优先整份生成；明确截断后在同一节点复用分段生成及缓存。"""

from copy import deepcopy
from hashlib import sha256
import json
from typing import Callable

from app.agents.main.technical_plan_generation_prompts import (
    API_RECORD_IDENTITY_RULE, API_SCHEMA_RULES, CONTRACT_RULES, FIELD_RULES, LOGIN_RULE,
    LIST_QUERY_RULE, MARKDOWN_RULES, WRITE_RESPONSE_RULE,
)
from app.agents.main.technical_plan_page_bindings import BINDING_RULES, compile_page_bindings
from app.agents.main.technical_plan_catalog_markdown import (
    ENDPOINT_FORMAT, FIELD_FORMAT, JOINT_ENDPOINT_FORMAT, REGISTRY_FORMAT,
)
from app.agents.main.technical_plan_catalog_parts import generate_catalog
from app.agents.main.technical_plan_contract_batches import generate_contract
from app.agents.main.technical_plan_fragment_retry import generate_fragment as _fragment
from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.agents.main.technical_plan_whole_prompt import local_draft, whole_prompt
from app.services.run_workers import run_worker
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from app.services.technical_planning_output import emit_technical_planning_activity


def generate_technical_plan_sections(
    requirement: dict, *, invoke: Callable[[str], str], fragments: dict | None = None,
    max_output_tokens: int = 16384,
) -> dict:
    """生成同一结构的候选，已成功片段仅在相同上游与原始要求下复用。"""

    frozen = deepcopy(requirement)
    product = frozen["confirmed_product_plan"]
    # 实体目录和页面片段只处理有效页面；旧删除记录不进入模型或片段缓存输入。
    if isinstance(product.get("pages"), list):
        product["pages"] = [
            page for page in product["pages"]
            if not isinstance(page, dict) or page.get("_change_status") != "deleted"
        ]
        frozen["pages"] = product["pages"]
    identity = {
        "product": product,
        "ui_sha256": frozen.get("confirmed_ui_design_sha256"),
        "application_config": frozen.get("application_config"),
        "request": frozen.get("planning_adjustment_request", ""),
        "catalog_registry_rules": REGISTRY_FORMAT + FIELD_FORMAT + ENDPOINT_FORMAT + JOINT_ENDPOINT_FORMAT,
        "api_record_identity_rule": API_RECORD_IDENTITY_RULE,
        "api_schema_rules": API_SCHEMA_RULES,
        "page_bindings": BINDING_RULES,
        "contract_markdown": MARKDOWN_RULES + LOGIN_RULE + CONTRACT_RULES + FIELD_RULES,
        "list_query_rule": LIST_QUERY_RULE,
        "write_response_rule": WRITE_RESPONSE_RULE,
    }
    # 首版入口统一默认整份生成。仅分段回归测试显式指定 segmented。
    whole = frozen.get("technical_plan_generation_mode") != "segmented"
    local = local_draft(frozen) if whole else ""
    if whole:
        # 整份生成还使用功能正文，分段缓存不能覆盖整份输入；本轮诊断不参与身份计算。
        identity["whole_prompt"] = local or whole_prompt({**frozen, "technical_plan_validation_feedback": ""})
    fingerprint = sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    progress = fragments if fragments is not None else {}
    if progress.get("input_sha256") != fingerprint:
        # 上游输入或生成规则变化时重建候选片段，避免复用旧的实体字段和已冻结的接口路径。
        progress.clear()
        progress.update(input_sha256=fingerprint, completed={})
    cache = progress["completed"]
    workspace = frozen.get("technical_plan_generation_workspace")
    store = TechnicalPlanFragmentStore(workspace) if workspace else None
    if store is not None:
        cache.clear()
        cache.update(store.load(fingerprint, pending=progress.setdefault("pending", {})))

    def publish_fragments(value: dict) -> None:
        """先原子发布当前目录，再更新内存，确保重试和进程重启看到相同依赖版本。"""

        with run_worker():
            if store is not None:
                store.replace(fingerprint, value)
        if any(":joint:" in key and key not in value for key in cache):
            progress.pop("pending", None)
        cache.clear()
        cache.update(value)

    def save_fragment(key: str, value: dict) -> None:
        """生产运行同步保存片段，纯函数调用只使用当前内存候选。"""

        if store is not None:
            store.save(fingerprint, key, value)

    model_requests = 0
    def read_fragment(key: str, prompt: str, validate, *, label: str, parse: Callable[[str], dict], context: dict | None = None) -> dict:
        """各片段独立重试并持久化，记录未命中请求以隔离修复反馈。"""

        nonlocal model_requests
        if key not in cache and not (key == "whole" and local):
            model_requests += 1
        from app.services.retry_guidance import retry_guidance_prompt
        prompt += retry_guidance_prompt(target="technical_planning")
        return _fragment(cache, key, prompt, invoke, validate, save_fragment, label=label, parse=parse,
                         progress=progress, requirement=frozen, context=context)

    if whole and "whole_truncated" not in cache:
        enabled = bool((frozen.get("application_config") or {}).get("auth", {}).get("enable"))

        draft = WholePlanDraft(product, enabled)

        try:
            prompt = whole_prompt(frozen) if frozen.get("technical_plan_validation_feedback") else identity["whole_prompt"]
            def parse_whole(text: str) -> dict:
                """缓存同版的原始 Markdown，断点续跑也不从结构化数据反排。"""
                return {"plan": draft.parse(text), "source": draft.text}

            # 复用原稿校验入口，纯前端也必须经过完整编译、缓存和上层确认。
            context = {"original": local} if local and "whole" not in cache else None
            result = read_fragment("whole", prompt, dict, label="完整技术规划", parse=parse_whole, context=context)
            progress["body"] = result["source"]
            return result["plan"]
        except PlanningOutputTruncated:
            # 只在供应商明确报告截断时才切换，同输入恢复时继续已有分段进度。
            publish_fragments({"whole_truncated": {"truncated": True}})
            emit_technical_planning_activity("完整技术规划达到输出上限，改为分段生成。", retry=True)
    catalog = generate_catalog(frozen, cache=cache, fragment=read_fragment, publish=publish_fragments)
    if model_requests:
        # 当前目录全部通过后，本轮目录诊断不再传给后续 Contract。
        frozen["technical_plan_validation_feedback"] = ""
    contracts = []
    for spec in catalog["contracts"]:
        requests_before = model_requests
        contracts.append(generate_contract(
            frozen, catalog, spec, cache=cache, fragment=read_fragment, publish=publish_fragments,
            max_output_tokens=max_output_tokens,
        ))
        if model_requests > requests_before:
            # 第一处未完成的 Contract 修复通过后，不能把其 Schema 诊断灌入其他能力或页面。
            frozen["technical_plan_validation_feedback"] = ""
    # 只使用已校验的映射表和完整契约，静态页面显式生成空列表，避免默认推断首屏接口。
    by_page = {}
    for binding in catalog["action_bindings"]:
        by_page.setdefault(binding["pageId"], []).append(binding)
    endpoints = {ep["id"]: ep for contract in contracts for ep in contract["endpoints"]}
    pages = [compile_page_bindings(page, by_page.get(page["pageId"], []), endpoints)
        for page in product.get("pages", [])]
    # 架构由现有物化器按权威应用配置和固定技术栈补齐，模型不再重复生成。
    return {"architecture": {}, "entities": deepcopy(catalog["entities"]), "api_contracts": contracts, "pages": pages}

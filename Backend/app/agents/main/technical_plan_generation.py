"""在同一技术规划节点内生成并缓存片段，最后组装现有四段候选。"""

from copy import deepcopy
from hashlib import sha256
import json
from typing import Callable

from app.agents.main.technical_plan_generation_prompts import (
    API_RECORD_IDENTITY_RULE, API_SCHEMA_RULES, LIST_QUERY_RULE, WRITE_RESPONSE_RULE, page_prompt,
)
from app.agents.main.technical_plan_generation_validation import validate_page
from app.agents.main.technical_plan_catalog_parts import generate_catalog
from app.agents.main.technical_plan_contract_batches import generate_contract
from app.agents.main.technical_plan_fragment_retry import generate_fragment as _fragment
from app.services.run_workers import run_worker
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore


def generate_technical_plan_sections(
    requirement: dict, *, invoke: Callable[[str], str], fragments: dict | None = None,
    max_output_tokens: int = 16384,
) -> dict:
    """统一实体和接口目录后逐模块生成，已成功片段仅在相同上游与原始要求下复用。"""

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
        "application_config": frozen.get("application_config"),
        "request": frozen.get("planning_adjustment_request", ""),
        "catalog_registry_rules": "joint_backend_entities_and_contracts",
        "api_record_identity_rule": API_RECORD_IDENTITY_RULE,
        "api_schema_rules": API_SCHEMA_RULES,
        "list_query_rule": LIST_QUERY_RULE,
        "write_response_rule": WRITE_RESPONSE_RULE,
    }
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
        cache.update(store.load(fingerprint))

    def publish_fragments(value: dict) -> None:
        """先原子发布当前目录，再更新内存，确保重试和进程重启看到相同依赖版本。"""

        with run_worker():
            if store is not None:
                store.replace(fingerprint, value)
        cache.clear()
        cache.update(value)

    def save_fragment(key: str, value: dict) -> None:
        """生产运行同步保存片段，纯函数调用只使用当前内存候选。"""

        if store is not None:
            store.save(fingerprint, key, value)

    model_requests = 0
    def read_fragment(key: str, prompt: str, validate, *, label: str) -> dict:
        """各片段独立重试并持久化，记录未命中请求以隔离修复反馈。"""

        nonlocal model_requests
        if key not in cache:
            model_requests += 1
        return _fragment(cache, key, prompt, invoke, validate, save_fragment, label=label)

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
    pages = []
    for page in product.get("pages", []):
        requests_before = model_requests
        pages.append(read_fragment(
            f"page:{page['pageId']}", page_prompt(frozen, catalog, page, contracts),
            lambda value, page=page: validate_page(value, page, contracts),
            label=f"「{page['name']}」页面接口绑定",
        ))
        if model_requests > requests_before:
            frozen["technical_plan_validation_feedback"] = ""
    # 架构由现有物化器按权威应用配置和固定技术栈补齐，模型不再重复生成。
    return {"architecture": {}, "entities": deepcopy(catalog["entities"]), "api_contracts": contracts, "pages": pages}

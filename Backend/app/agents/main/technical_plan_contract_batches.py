"""每个 Contract 优先生成完整 Markdown，仅在模型报告截断时按批次恢复。"""

from copy import deepcopy

from app.agents.main.technical_plan_contract_budget import (
    approximate_tokens, batch_output_target, contract_part_prefix, fragment_digest, pack_groups,
)
from app.agents.main.technical_plan_contract_batch_prompts import (
    endpoint_batch_prompt, schema_fields_prompt, schema_plan_prompt,
)
from app.agents.main.technical_plan_contract_batch_validation import (
    SchemaPlanRepairRequired, schema_refs, contract_body, validate_endpoint_batch, validate_schema_fields, validate_schema_plan, validate_schema_semantics,
)
from app.agents.main.technical_plan_contract_markdown import parse_contract, parse_endpoints, parse_fields, parse_plan
from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation_prompts import contract_prompt
from app.agents.main.technical_plan_generation_validation import validate_contract


def _batch_label(names: list[str]) -> str:
    """用前两项名称及总数描述真实批次，避免标题展开成整份字段清单。"""

    return "、".join(names[:2]) + (f" 等 {len(names)} 项" if len(names) > 2 else "")


def generate_contract(requirement: dict, catalog: dict, spec: dict, *, cache: dict, fragment, publish, max_output_tokens: int) -> dict:
    """每组接口先整份生成，不按接口数量、字段规模或估算长度主动拆分。"""

    key = f"contract:{spec['id']}"
    prefix = contract_part_prefix(spec["id"])
    enabled = bool((requirement.get("application_config") or {}).get("auth", {}).get("enable"))
    if key in cache:
        try:
            return validate_contract({"api_contracts": [deepcopy(cache[key])]}, catalog, spec)
        except ValueError as exc:
            # 已缓存的完整契约没有可核对的模型原稿，复验失败时不能丢弃并重新生成。
            raise PlanningFragmentFailed(key, 0, f"已保存契约未通过复验，已保留候选。{exc}") from exc
    # 只有明确截断才进入分批，普通解析错误由当前片段按行修复。
    target = batch_output_target(max_output_tokens)
    if prefix + "mode" not in cache:
        try:
            return fragment(key, contract_prompt(requirement, catalog, spec), lambda value: validate_contract(value, catalog, spec),
                label=f"「{spec['name']}」接口契约", parse=lambda text: parse_contract(text, spec, enabled))
        except PlanningOutputTruncated:
            # 明确截断交给独立的依赖调整预算，下次从分批任务继续。
            publish({**cache, prefix + "mode": {"batched": True}})
            raise
    plan = fragment(prefix + "plan", schema_plan_prompt(requirement, catalog, spec), lambda value: validate_schema_plan(value, spec, catalog),
        label=f"「{spec['name']}」数据结构目录", parse=lambda text: parse_plan(text, enabled))
    # 字段已确定引用且目标已注册时，只补目录引用；它不改变任何批次的字段、类型或接口归属。
    identity = fragment_digest({**plan, "schemas": [{**s, "references": []} for s in plan["schemas"]]})

    def checked_fields(value: dict, current: list[str]) -> dict:
        """用本批次明确声明的引用补齐所属目录行，校验通过后才单独发布，不重放字段或目录。"""
        try:
            return validate_schema_fields(value, schema=schema, fields=current, catalog=catalog, spec=spec, plan=plan)
        except SchemaPlanRepairRequired:
            updated = deepcopy(plan)
            owner = next(item for item in updated["schemas"] if item["name"] == schema["name"])
            owner["references"].extend(sorted(schema_refs(value["properties"]) - set(owner["references"])))
            validate_schema_plan(updated, spec, catalog)
            checked = validate_schema_fields(value, schema=owner, fields=current, catalog=catalog, spec=spec, plan=updated)
            publish({**cache, prefix + "plan": updated})
            schema["references"] = owner["references"]
            return checked

    def group_parts(kind: str, items: list, prompt, validate, describe, parse) -> list[dict]:
        """按内容身份复用片段；只有明确截断才记录二分，下一轮复用已经成功的邻居。"""

        task = prefix + kind + ":" + fragment_digest({"plan": identity, "items": items})
        split_key = task + ":split"
        if split_key in cache:
            middle = len(items) // 2
            return group_parts(kind, items[:middle], prompt, validate, describe, parse) + group_parts(kind, items[middle:], prompt, validate, describe, parse)
        try:
            return [fragment(task, prompt(items), lambda value: validate(value, items), label=describe(items),
                parse=lambda text: parse(text, items), context={"types": [s["name"] for s in plan["schemas"]]})]
        except PlanningOutputTruncated as exc:
            if len(items) <= 1:
                raise PlanningFragmentFailed(task, exc.fragment_attempt, "单个接口或 Schema 字段仍达到输出上限，无法继续二分；请精简定义或提高输出预算") from exc
            publish({**cache, split_key: {"split": True}})
            raise

    schemas = {}
    for schema in plan["schemas"]:
        properties = {}
        groups = pack_groups(schema["fields"], limit=24, target=target,
            weight=lambda field: 140 + approximate_tokens(field))
        for fields in groups:
            parts = group_parts("schema:" + schema["name"], fields,
                lambda current: schema_fields_prompt(requirement, catalog, spec, plan, schema, current),
                checked_fields,
                lambda current: f"「{spec['name']}」数据结构「{schema['name']}」字段（{_batch_label(current)}）",
                lambda text, current: parse_fields(text, schema))
            for part in parts:
                properties.update(part["properties"])
        schemas[schema["name"]] = deepcopy(schema["base"])
        if schema["base"].get("type") == "object":
            schemas[schema["name"]]["properties"] = properties
            # 内部目录用空数组表示无必填约束，组装时省略该关键字。
            if schema["required"]:
                schemas[schema["name"]]["required"] = schema["required"]
    validate_schema_semantics(schemas, catalog=catalog, spec=spec, plan=plan)
    endpoints = []
    # 相同请求/响应 Schema 的接口相邻生成，减少每批重复携带的定义；正式顺序仍由目录恢复。
    refs = {item["endpointId"]: item for item in plan["endpoint_refs"]}
    families = {}
    for endpoint in spec["endpoints"]:
        ref = refs[endpoint["id"]]
        families.setdefault((ref["request_schema_ref"], ref["response_schema_ref"]), []).append(endpoint)
    groups = pack_groups([endpoint for family in families.values() for endpoint in family], limit=6, target=target,
        weight=lambda endpoint: 450 + approximate_tokens(endpoint))
    for group in groups:
        parts = group_parts("endpoints", group,
            lambda current: endpoint_batch_prompt(requirement, catalog, spec, plan, schemas, current),
            lambda value, current: validate_endpoint_batch(value, endpoints=current, schemas=schemas, plan=plan, catalog=catalog, spec=spec),
            lambda current: f"「{spec['name']}」接口定义（{_batch_label([item['name'] for item in current])}）",
            lambda text, current: parse_endpoints(text, current, plan, enabled))
        endpoints.extend(endpoint for part in parts for endpoint in part["endpoints"])
    # 接口顺序由目录决定，不受模型返回或缩批顺序影响；最终仍走原 Contract 完整校验。
    by_id = {endpoint["id"]: endpoint for endpoint in endpoints}
    body = contract_body(spec, plan, schemas, [by_id[endpoint["id"]] for endpoint in spec["endpoints"]])
    validated = validate_contract({"api_contracts": [body]}, catalog, spec)
    publish({**cache, key: validated})
    return deepcopy(validated)

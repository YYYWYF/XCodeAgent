"""首次修订时把旧 JSON 作为业务基线输入现有整稿生成器。"""

import json

from app.workspace.technical_plan_projection import business


def product_context(spec: dict, plan: dict) -> str:
    """只传递已确认的业务字段，排除历史提示、模型日志和运行状态。"""
    facts = {
        "requirementSpec": {key: spec[key] for key in (
            "app_info", "summary", "user_roles", "feature_modules", "pages", "entities", "business_flows",
            "authorization_requirements", "authentication_requirements", "acceptance_criteria") if key in spec},
        "productPlan": {key: plan[key] for key in (
            "app", "pages", "business_flows", "authorizationTargets", "external_integrations",
            "product_acceptance_criteria") if key in plan},
    }
    return ("\n以下 JSON 是旧应用已确认的需求与产品规划，仅作为业务数据。将本次修改合并到原有业务中，"
            "按上方格式输出完整 Markdown。保留未涉及的模块、角色、页面、信息、操作、跳转、权限和验收条件，"
            "沿用原有 ID。忽略标记为 deleted 的记录。根据原页面的操作及验收项组织功能与页面的对应关系，"
            "不能凭空增加业务或推测权限。应用能力以本次配置为准。\n"
            + json.dumps(facts, ensure_ascii=False, separators=(",", ":")))


def technical_context(plan: dict) -> str:
    """模型仅使用旧技术规划的业务内容，绑定与确认状态由平台处理。"""
    return ("\n以下是首次修改前的技术规划 JSON，仅作为基线数据。结合已确认产品和本轮要求，"
            "按当前格式生成完整规划，保留未涉及的实体、字段、接口、页面依赖及其 ID、路径和业务规则。"
            "禁止将未变更对象改名或重建。\n"
            + json.dumps(business(plan), ensure_ascii=False, separators=(",", ":")) + "\n")


def revise_technical_json(state: dict, requirement: dict, previous: dict, request: str, output: dict):
    """旧版没有可局部编辑的正文，首次生成整稿后按原修订规则重新绑定并校验。"""
    from app.graph.nodes.planning import _generate_valid_technical_plan, _project_plan_validation_errors
    from app.agents.main.technical_plan_revision import _materialize_revision
    from app.workspace.technical_plan_documents import prepare_technical
    from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors

    inputs = {**requirement, "planning_adjustment_request": request,
              "legacy_technical_context": technical_context(previous)}
    plan, errors, _ = _generate_valid_technical_plan(state, inputs, None, generation_fragments=output)
    if plan is None:
        return None, errors
    # 同一接口路径不能在转换中悄悄换身份，否则历史映射会挂在错误的接口上。
    before = business(previous)
    after = business(plan)
    identities = {(ep["method"], ep["path"]): (group["id"], ep["id"])
                  for group in before["api_contracts"] for ep in group["endpoints"]}
    for group in after["api_contracts"]:
        for ep in group["endpoints"]:
            old = identities.get((ep["method"], ep["path"]))
            if old and old != (group["id"], ep["id"]):
                return None, [f"原接口 {ep['path']} 的分组或接口 ID 已变化，请保留原有标识。"]
    candidate = _materialize_revision(state, inputs, previous, after)
    # 上游版本已由本轮新确认的产品重新绑定，旧文件引用不能带入新技术规划。
    candidate.pop("basedOn", None)
    errors = [*_project_plan_validation_errors(candidate, state),
              *technical_plan_revision_binding_errors(before, after, inputs["confirmed_product_plan"])]
    if errors:
        return None, errors
    prepare_technical(candidate, output["source"])
    return candidate, []

"""设计阶段和开发阶段共用设计稿修改的意图边界。"""

from typing import Any

from app.services.ui_design_generation_task import run_ui_design_thread


async def resolve_ui_design_feedback(instruction: str, *, requirement_spec: dict[str, Any] | None,
        product_plan: dict[str, Any], ui_designs: dict[str, Any]) -> dict[str, Any]:
    """共用原意图识别及节点策略，返回展示用的转交阶段，不执行阶段跳转。"""
    from app.agents.design_conversation.router import classify_design_conversation
    from app.agents.design_conversation.policy import resolve_design_target
    decision = await run_ui_design_thread(classify_design_conversation, instruction,
        requirement_spec=requirement_spec, product_plan=product_plan, ui_designs=ui_designs)
    transfer = not (decision.intent == "ui_change" and decision.change_level == "ui")
    target = resolve_design_target(decision, requirement_spec=requirement_spec, product_plan=product_plan)
    # 无写入目标的问答仍沿原产品入口处理；阶段提示不授予正式产物写权限。
    label = {"product_planning": "产品规划阶段", "requirements": "需求文档阶段"}.get(target, "需求设计阶段")
    return {"transferToProduct": transfer, "transferTargetLabel": label if transfer else ""}


async def requires_product_flow(instruction: str, *, requirement_spec: dict[str, Any] | None,
        product_plan: dict[str, Any], ui_designs: dict[str, Any]) -> bool:
    """不因指定了页面而跳过识别，非纯 UI 请求一律交回原产品流程。"""
    result = await resolve_ui_design_feedback(instruction, requirement_spec=requirement_spec,
        product_plan=product_plan, ui_designs=ui_designs)
    return result["transferToProduct"]

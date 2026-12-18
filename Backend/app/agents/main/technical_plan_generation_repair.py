"""让首版技术规划沿二次修改流程修复完整 Markdown，包括尚不能编译的原稿。"""

import json
from typing import Callable

from app.agents.main.technical_plan_diagnostics import RepairInspection, WholePlanIssues
from app.agents.main.technical_plan_line_repair import RepairLocationError, RepairStopped
from app.agents.main.technical_plan_markdown_fields import unwrap_markdown
from app.agents.main.technical_plan_repair_scope import narrow_repair, repair_scope_errors
from app.agents.main.technical_plan_revision import revise_markdown
from app.services.run_workers import run_worker
from app.services.technical_planning_output import emit_technical_planning_activity
from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors
from app.workspace.technical_plan_tables import section_ranges


def _repair_request(requirement: dict, errors: list[str]) -> str:
    """补充产品视图之外的验收条件和公开能力，应用配置本身不发送给模型。"""
    config = requirement.get("application_config") or {}
    facts = {
        "功能需求": [{k: feature[k] for k in ("id", "name", "description", "acceptance") if k in feature}
                     for feature in requirement.get("features", [])],
        "登录": bool((config.get("auth") or {}).get("enable")),
        "权限": bool((config.get("authorization") or {}).get("enabled")),
    }
    restore = ""
    if any("缺少「接口 " in error for error in errors):
        restore = (
            "\n恢复接口表时，原有列表结构优先于新建列表的默认分页规则。先从原稿的参数和数据类型表选已有定义。"
            "原稿已有列表类型、未声明分页参数，且需求未要求改成分页时，直接引用该列表类型，"
            "不要改成 PageResult 或增加分页参数。错标题原表中无法解析的类型名应改为已有的正确名称。"
        )
    return (
        "请一次修正原稿的全部校验错误，行号仅用于诊断。"
        f"\n原始要求：{requirement.get('planning_adjustment_request') or '遵循已确认需求'}"
        f"\n只读需求与能力：{json.dumps(facts, ensure_ascii=False)}"
        f"{restore}"
    )


def repair_generated_plan(
    text: str, errors: list[str], *, requirement: dict, check: Callable[[str], dict],
    remember: Callable[[str], None], body_only: bool, attempts: int = 3,
    inspection: RepairInspection | None = None, model_output: str | None = None,
) -> tuple[dict, str]:
    """仅保留进入修复前的原稿，失败操作留在本次纠错上下文，成功后才交回生成流程。"""
    with run_worker():
        remember(model_output if model_output is not None else text)
    try:
        source, _ = unwrap_markdown(text)
        sections = section_ranges(source)
    except ValueError as exc:
        raise RepairLocationError(f"技术规划无法按章节编辑，已保留原稿。{exc}", 0) from exc
    if not sections or (len(sections) == 1 and source.strip().partition("\n")[2].strip() in {"", "无"}):
        raise RepairLocationError(f"技术规划缺少可编辑的正文，已保留原稿。{errors[0]}", 0)

    product = requirement["confirmed_product_plan"]
    baseline = {title: source[a:b] for title, (a, b) in sections.items()}
    original = inspection or RepairInspection(text, product)
    if inspection is None:
        errors = original.diagnostics(errors)

    # 用户主动重试时允许重做完整出错章节，未定位的章节保持逐字不变。
    targeted = requirement.get("technical_retry_section", False)
    identified = {name for name in baseline if any(
        f"「{name}」" in message or f"（{name} " in message for message in errors
    )}
    writable = identified if targeted else set()

    def binding_errors(pages: list[dict]) -> list[str]:
        """即使无关章节损坏，也不允许修复时把原有后端调用改成本地动作。"""
        return technical_plan_revision_binding_errors(
            {"pages": original.pages}, {"pages": pages}, product, generation_repair=True,
        )

    def evaluate(patched: dict) -> tuple[dict | None, list[str]]:
        """只允许完整校验通过的候选出站；失败时补充独立诊断并核对可读绑定。"""
        try:
            if writable:
                updated = patched["markdown"]
                ranges = section_ranges(updated)
                if (list(ranges) != list(baseline) or any(
                    updated[a:b] != baseline[name] for name, (a, b) in ranges.items() if name not in writable
                )):
                    return None, ["本次只允许修改指定章节，不能删除章节或改动其余原文。"]
            candidate = check(patched["markdown"])
        except ValueError as exc:
            issues = exc if isinstance(exc, WholePlanIssues) else WholePlanIssues(patched["markdown"], product, exc)
            return None, [*issues.errors, *binding_errors(issues.inspection.pages)]
        after = candidate["plan"] if body_only else candidate
        return candidate, [*binding_errors(after["pages"]), *repair_scope_errors(baseline, after)]

    def recheck(text: str) -> dict | None:
        """在内存试验保留原文的方案，仍需通过全部校验与业务绑定保护。"""
        result, issues = evaluate({"markdown": text})
        return None if issues else result

    request = _repair_request(requirement, errors)
    if body_only and ("分页(" in source or "标准回执" in source):
        request += (
            "\n首稿中响应体列的分页(列表项类型名)和标准回执由程序展开。"
            "保留未报错的简写，不要重复生成分页参数、分页容器或回执字段。"
        )
    if original.invalid_lists:
        request += (
            "\n以下数据类型节仍是尚未组装的字段列表：" + "、".join(sorted(original.invalid_lists))
            + "。按诊断修正列表，保留全部字段及约束。每个类型以 - 所属对象=类型名 起始，"
            "缩进两格逐项写 - 字段=字段名，字段下缩进四格写 - 类型=类型名 等属性。"
            "请求和共享字段必须写必填，纯响应字段可省略。程序会组装成标准表格。"
        )
    if writable:
        titles = "、".join(sorted(writable))
        emit_technical_planning_activity(f"正在重新生成出错章节：{titles}", retry=True)
        request += (f"\n上轮修复未通过。重新检查并重建以下章节的错误内容：{titles}。"
                    "其他章节只读。用 replace 提交本次完整更正，保持标题、有效字段、业务操作和约束。")
    output = {}
    candidate, failures = revise_markdown(
        requirement, {"markdown": source}, request, evaluate=evaluate,
        output=output, diagnostics=tuple(errors), attempts=attempts,
    )
    if candidate is None:
        detail = "；".join(dict.fromkeys([*errors, *failures]))
        stopped = RepairStopped(f"技术规划修复未通过，已保留原稿。{detail}", output["attempts"])
        stopped.isolated = bool(identified)
        stopped.advanced = bool(output.get("advanced"))
        raise stopped
    return narrow_repair(baseline, output["source"], candidate, recheck)

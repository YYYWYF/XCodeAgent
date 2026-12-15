"""让首版技术规划沿二次修改流程修复完整 Markdown，包括尚不能编译的原稿。"""

import json
from typing import Callable

from app.agents.main.technical_plan_line_errors import RowIssue, ScopedIssue
from app.agents.main.technical_plan_line_repair import RepairLocationError, RepairStopped
from app.agents.main.technical_plan_markdown_fields import unwrap_markdown
from app.agents.main.technical_plan_revision import revise_markdown
from app.services.run_workers import run_worker
from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors
from app.workspace.technical_plan_source import parse_source, preamble
from app.workspace.technical_plan_tables import section_ranges


def generation_diagnostic(error: ValueError) -> str:
    """保留校验器给出的章节和对象身份，帮助模型判断关联关系，不据此限定修改范围。"""
    issue = error.issue if isinstance(error, ScopedIssue) else error
    if isinstance(issue, RowIssue):
        identity = "、".join(f"{key}={value}" for key, value in issue.identity.items() if value)
        return f"{error}（{issue.title} {identity}）"
    return str(error)


def _repair_request(requirement: dict) -> str:
    """补充产品视图之外的验收条件和公开能力，应用配置本身不发送给模型。"""
    config = requirement.get("application_config") or {}
    facts = {
        "功能需求": [{k: feature[k] for k in ("id", "name", "description", "acceptance") if k in feature}
                     for feature in requirement.get("features", [])],
        "登录": bool((config.get("auth") or {}).get("enable")),
        "权限": bool((config.get("authorization") or {}).get("enabled")),
    }
    return (
        "阅读完整技术规划和所有校验错误，自行判断根因及修改范围。行号仅用于诊断，"
        "可以跨章节一次修改分组、接口、参数、类型及页面引用等关联内容。"
        "保留已确认的业务语义，不得通过删除功能消除错误。架构由平台提供，无需新增或修改。"
        f"\n原始要求：{requirement.get('planning_adjustment_request') or '按已确认需求生成技术规划'}"
        f"\n只读需求与能力：{json.dumps(facts, ensure_ascii=False)}"
    )


def repair_generated_plan(
    text: str, errors: list[str], *, requirement: dict, check: Callable[[str], dict],
    remember: Callable[[str], None], body_only: bool, attempts: int = 3,
) -> tuple[dict, str]:
    """仅保留进入修复前的原稿，失败操作留在本次纠错上下文，成功后才交回生成流程。"""
    with run_worker():
        remember(text)
    try:
        source, _ = unwrap_markdown(text)
        sections = section_ranges(source)
    except ValueError as exc:
        raise RepairLocationError(f"技术规划无法按章节编辑，已保留原稿。{exc}", 0) from exc
    if not sections or (len(sections) == 1 and source.strip().partition("\n")[2].strip() in {"", "无"}):
        raise RepairLocationError(f"技术规划缺少可编辑的正文，已保留原稿。{errors[0]}", 0)

    # 请求参数引用失效等错误会使原稿无法编译。仍可按章节编辑，修改后必须重新完整编译。
    prefix = preamble({}) if body_only else ""
    try:
        before = parse_source(source, prefix=prefix)
    except ValueError:
        before = None

    def evaluate(patched: dict) -> tuple[dict | None, list[str]]:
        """检查整批操作的最终结果，原稿能解析时沿用二次修改的业务动作保护。"""
        try:
            candidate = check(patched["markdown"])
        except ValueError as exc:
            return None, [generation_diagnostic(exc)]
        if before is None:
            return candidate, []
        after = candidate["plan"] if body_only else candidate
        return candidate, technical_plan_revision_binding_errors(
            before, after, requirement["confirmed_product_plan"],
        )

    output = {}
    candidate, failures = revise_markdown(
        requirement, {"markdown": source}, _repair_request(requirement), evaluate=evaluate,
        output=output, diagnostics=tuple(errors), attempts=attempts,
    )
    if candidate is None:
        detail = "；".join(dict.fromkeys([*errors, *failures]))
        raise RepairStopped(f"技术规划修复未通过，已保留原稿。{detail}", output["attempts"])
    return candidate, output["source"]

"""给需求纠错提供受限候选、只读诊断和局部核对工具。"""
from dataclasses import asdict
import json
import re
from pydantic import BaseModel, ConfigDict, Field

from app.services.prd_action_draft import binding_choices
from app.services.prd_catalog import ending
from app.services.prd_page_repair import coverage_evidence, reference_fixes
from app.services.prd_repair_draft import RepairDraft
from app.services.prd_repair_issues import diagnose


class ReadPrdLines(BaseModel):
    """按行读取当前需求工作副本，仅用于核对修改位置。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=1)
    count: int = Field(default=12, ge=1, le=40)


class ReadPrdIssues(BaseModel):
    """查看当前未解决问题及可选修复，编号只对应当前副本。"""

    model_config = ConfigDict(extra="forbid")


class ValidatePrd(BaseModel):
    """只读复验当前工作副本，不能提交、确认或自行指定内容。"""

    model_config = ConfigDict(extra="forbid")


class ApplyPrdFix(BaseModel):
    """选择给出的候选编号，仅在原文明确支持功能归属或本页展示内容时调用。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    choice: int = Field(ge=1)


def choices(draft: RepairDraft, issues: list[str]) -> list[tuple[int, str]]:
    """按当前原稿的稳定顺序生成候选，修订禁止重排操作。"""
    if draft.baseline:
        return []
    options = [(n, title) for n, values in binding_choices(draft.candidate, issues).items()
               for title in sorted(values)]
    rows = draft.candidate.splitlines()
    for issue in diagnose(draft.candidate, issues, first=True):
        if issue.kind != "页面信息" or not issue.line or not issue.page:
            continue
        # 单一功能页可提供页名中已有的列表或详情名称，模型仍须判断是否真的有展示要求。
        match = re.fullmatch(r"## 页面 `[a-z0-9_]+` ([\u3400-\u9fff]{1,20}(?:列表|明细|详情))页?", rows[issue.line-1])
        end = next((n for n in range(issue.line, len(rows)) if rows[n].startswith(("# ", "## "))), len(rows))
        headings = [n for n in range(issue.line, end) if rows[n].startswith("### 功能 ")]
        key = "display_" + issue.page
        if match and len(headings) == 1 and key not in draft.candidate:
            n = headings[0] + 1
            if n < end and not any(r.startswith("- 信息") for r in rows[n:end]):
                options.append((n, f"- 信息 `{key}` {match[1]}"))
    return options


def facts(draft: RepairDraft, issues: list[str]) -> str:
    """提供章节、对象及候选锚点；不要让模型重新拼接候选标题。"""
    problems = diagnose(draft.candidate, issues, first=not draft.baseline)
    rows = draft.candidate.splitlines()
    options = [f"候选 {i}：在 L{n+1} {rows[n][:120]} 前插入 {title}"
               for i, (n, title) in enumerate(choices(draft, issues), 1)]
    if not draft.baseline:
        for n, row in reference_fixes(draft.candidate, issues).items():
            options.append(f"可用 MarkdownEditBatch 仅将 L{n+1} 的错误引用修正为整行：{row}")
        for title, evidence in coverage_evidence(draft.candidate, issues).items():
            options.append(f"未承接功能：{title}，可核对的说明与验收原文：{json.dumps(evidence, ensure_ascii=False)}")
        if any(p.kind == "功能归属" for p in problems):
            options.append("没有合适候选时请用 MarkdownEditBatch。结合需求、业务流程与页面内容选择已有页面。"
                           "若原文明示展示区，在该页最后一个功能组之后插入上面的完整功能标题，"
                           "下一行写“- 信息 `新英文ID` 展示内容”。展示内容必须从该功能说明或验收项逐字连续摘取，"
                           "不要另加名称、标点或说明。不能把缺少的操作伪装成展示项，不能移动或重复原有按钮。")
    return "\n".join([json.dumps([asdict(p) for p in problems], ensure_ascii=False), *options])


def fix_batch(draft: RepairDraft, issues: list[str], args: dict) -> dict:
    """由程序构造唯一位置的插入，仍走同一范围保护和完整编译。"""
    idx = ApplyPrdFix.model_validate(args).choice
    options = choices(draft, issues)
    if idx > len(options):
        raise ValueError("候选编号无效，请重新查看当前诊断")
    n, title = options[idx-1]
    lines = draft.candidate.splitlines(keepends=True)
    # 加入必要上文以区分相同操作名，无法唯一匹配则拒绝。
    start = n
    while start and draft.candidate.count("".join(lines[start:n+1])) != 1:
        start -= 1
    original = "".join(lines[start:n+1])
    nl = ending(lines[n-1]) or "\n"
    return {"edits": [{"old_string": original, "new_string": "".join(lines[start:n]) + title + nl + lines[n]}]}

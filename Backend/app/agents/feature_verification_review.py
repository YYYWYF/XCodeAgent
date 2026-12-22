"""独立复核的合并规则，意见不一致时不能将疑点交给修复模型。"""

import re
from pathlib import Path

from app.services.development_review_files import current_review_file
from app.services.feature_unit_evidence import local_assertion
from app.services.feature_verification import Check, Report


def reconcile(first: Check, second: Check) -> None:
    """只有两轮指向同一处缺陷才保留修复定位，冲突始终交用户确认。"""
    first.needsReview = False
    for ref in second.evidence:
        if ref not in first.evidence:
            first.evidence.append(ref)
    if "conflict" in {first.status, second.status}:
        if first.status != "conflict" or (second.status == "conflict" and second.guidance):
            first.detail, first.guidance = second.detail, second.guidance
        first.status = "conflict"
    elif first.status != second.status:
        # 两次结论不一致，不能继续展示单方给出的确定性修复建议。
        first.guidance = None
        first.status = "review"
        first.detail = f"两次判断不一致。初审认为{first.detail.rstrip('。')}。复核认为{second.detail}"
    elif first.status == "failed":
        left, right = first.cause, second.cause
        if (left and right and left.path == right.path and left.sha256 == right.sha256
                and max(left.start, right.start) <= min(left.end, right.end)):
            return
        first.status = "review"
        first.guidance = None
        first.detail = "两次检查未能定位到同一处直接原因。" + first.detail
    elif first.status == "review" and not first.guidance:
        first.guidance = second.guidance
    first.cause = None
    first.unitAssertion = ""


def _unproven_method(root: Path, row: Check) -> str:
    """遇到模板服务的强制类型转换，要求被调用方法在实际实现证据中可见。"""
    service = "frontend/src/apis/service.ts"
    snippets = {}
    for ref in row.evidence:
        if not ref.path.startswith("frontend/src/apis/") or not current_review_file(root, ref.path):
            continue
        if ref.path not in snippets:
            snippets[ref.path] = (root / ref.path).read_text(encoding="utf-8").splitlines()
    for ref in row.evidence:
        if ref.path == service or ref.path not in snippets:
            continue
        lines = snippets[ref.path]
        content = "\n".join(lines)
        imported = re.search(r"""import\s+(\w+)\s+from\s+['"](?:@/apis/|\./)service['"]""", content)
        if not imported:
            continue
        aliases = re.findall(rf"\b(\w+)\s*=\s*{imported[1]}\s+as\b", content)
        cited = "\n".join(lines[ref.start - 1:ref.end])
        for alias in aliases:
            for name in re.findall(rf"\b{alias}\.(\w+)\s*(?:<[^;]+?>)?\(", cited):
                body = "\n".join(line for span in row.evidence if span.path == service
                                 for line in snippets.get(service, [])[span.start - 1:span.end])
                if not re.search(rf"(?m)^\s*(?:(?:async|public)\s+)*{name}\s*(?:<[^>]+>)?\s*[(=]", body):
                    return name
    return ""


def guard_finding(root: Path, report: Report, row: Check) -> None:
    """只核对单测边界和调用证据，业务问题及建议由模型独立判断。"""
    if row.unitAssertion and (not local_assertion(row) or len(report.criterionBuilds[row.id]) != 1):
        row.unitAssertion = ""
    if row.status == "passed":
        method = _unproven_method(root, row)
        if method:
            row.status = "review"
            row.detail = f"仅凭类型转换无法证明实际请求服务提供 {method} 方法。"

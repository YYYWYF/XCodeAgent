"""普通页面只省略明确声明适用步骤的纯参考目录。"""

import re

from app.agents.frontend.task_packet import PAGE

_START = re.compile(r"<!-- frontend-context:reference steps=([1-4](?:,[1-4]){0,3}) -->")
_END = "<!-- /frontend-context:reference -->"
_LINK = re.compile(r"- \[[^\]\r\n]+\]\(references/[a-z0-9-]+\.md\)")


def ordinary_page_step(scope):
    """返回可以精简的普通页面步骤，零表示必须使用完整视图。"""
    task = scope.current
    if (scope.task_level or not task or task["kind"] != PAGE or scope.step not in range(1, 5)
            or scope.retry.failures):
        return 0
    contract = task["implementation_contract"]
    return 0 if contract.get("approved_revision") or contract.get("repair_instructions") else scope.step


def project_core_reference_index(body, scope):
    """逐行校验全部区块，任一区块嵌套、残缺或混入正文均回退整份原文。"""
    step = ordinary_page_step(scope)
    if not step or "frontend-context:reference" not in body:
        return body, bool(not scope.task_level and scope.current and scope.current["kind"] == PAGE
                          and scope.step == 4)
    parts, steps, links = [], None, 0
    for line in body.splitlines(keepends=True):
        text = line.rstrip("\r\n")
        if steps is None:
            if match := _START.fullmatch(text):
                steps = match[1].split(",")
                if steps != sorted(set(steps)):
                    return body, True
                links = 0
            elif "frontend-context:reference" in text:
                return body, True
            else:
                parts.append(line)
                continue
        elif text == _END:
            if not links:
                return body, True
            # 保留结束行换行符，避免相邻正文粘连；不规范化 CRLF。
            parts.append(line if str(step) in steps else line[len(text):])
            steps = None
            continue
        elif text.strip():
            if not _LINK.fullmatch(text):
                return body, True
            links += 1
        if str(step) in steps:
            parts.append(line)
    return (body, True) if steps is not None else ("".join(parts), False)

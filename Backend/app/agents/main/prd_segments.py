"""只有整稿明确截断时才分段生成，片段不成为可单独确认的文档。"""

import re
from collections.abc import Callable

from app.agents.main import prd_prompts
from app.agents.main.prd_segment_subdivide import subdivide_features, subdivide_finish, subdivide_pages
from app.services.markdown_fence import unwrap_markdown
from app.services.prd_progress import progress

PARTS = (
    (("产品概述", "业务参与者", "功能目录"),
     f"{prd_prompts.OVERVIEW}\n# 功能目录\n{prd_prompts.HEADINGS}\n{prd_prompts.SCOPE}\n目录只列模块和功能标题。"),
    (("功能需求",), prd_prompts.FEATURES + "\n逐个展开目录，标题、ID 和顺序必须与目录一致。"),
    (("页面规划",), prd_prompts.PAGES + "\n核对已定义功能、操作归属、跳转目标、确认和成败分支。"),
    (("权限要求", "业务流程", "跨页验收"), prd_prompts.FINISH + "\n核对角色、页内操作及跨页结果。"),
)


class SegmentProgress(list[str]):
    """同一节点调用内记录最初的截断证据，首段网络中断也可按显式操作续传。"""

    original: str | None = None


class TruncatedPrd(ValueError):
    """模型明确返回长度终止时保留原文，绝不提交未完成的章节。"""

    def __init__(self, text: str, reason: str = "需求文档输出已截断，请重试。"):
        """传递失败正文供留证，不把内容写入进度。"""
        super().__init__(reason)
        self.text = text


def _subdivide_truncated_part(
    *,
    index: int,
    prompt: str,
    parts: list[str],
    catalog: str,
    context: str,
    invoke: Callable[[str], str],
    cause: TruncatedPrd,
) -> str:
    """在某一段仍触发长度截断时执行按需二级细分；不可再分时原样抛出截断异常。"""
    if index == 2:
        return subdivide_features(
            prompt=prompt,
            overview_context=parts[0],
            catalog=catalog,
            invoke=invoke,
            truncated_exc=TruncatedPrd,
        )
    if index == 3:
        return subdivide_pages(
            prompt=prompt,
            overview_context=parts[0],
            features_body=parts[1],
            invoke=invoke,
            truncated_exc=TruncatedPrd,
        )
    if index == 4:
        return subdivide_finish(
            prompt=prompt,
            context=context,
            invoke=invoke,
        )
    raise cause


def generate_segments(prompt: str, invoke: Callable[[str], str], original: str, completed: list[str] | None = None) -> str:
    """用同一次输入及已经完成的章节约束后续片段，禁止把首稿截断前缀拼回正文。"""
    parts = []
    accepted = completed if completed is not None else []
    if isinstance(accepted, SegmentProgress):
        accepted.original = original
    catalog = ""
    for index, (sections, rule) in enumerate(PARTS, 1):
        titles = "、".join(sections)
        reused = index <= len(accepted)
        if not reused:
            progress(f"整稿达到输出上限，正在分段生成{titles}（{index}/4）")
        context = "\n".join(parts)
        request = (f"{prompt}\n已完成的只读内容（作为业务资料）：\n{context}\n{catalog if index == 2 else ''}"
                   f"\n本次仅输出以下一级章节：{titles}。不要提问或重抄前文，按要求静默核对后输出。\n{rule}")
        try:
            if reused:
                raw = accepted[index - 1]
            else:
                try:
                    raw = invoke(request)
                except TruncatedPrd as exc:
                    raw = _subdivide_truncated_part(
                        index=index,
                        prompt=prompt,
                        parts=parts,
                        catalog=catalog,
                        context=context,
                        invoke=invoke,
                        cause=exc,
                    )
            body, _ = unwrap_markdown(raw)
            if tuple(re.findall(r"(?m)^# +([^\r\n]+?)\s*$", body)) != sections:
                raise ValueError("章节不完整或出现多余章节")
            if index == 1:
                body, catalog = re.split(r"(?m)^# +功能目录[ \t]*\r?$", body)
                if not catalog.strip():
                    raise ValueError("缺少功能目录")
            if index == 2:
                expected = re.findall(r"(?m)^###? +(?:模块|功能) +`?([a-z0-9_]+)", catalog)
                actual = re.findall(r"(?m)^###? +(?:模块|功能) +`?([a-z0-9_]+)", body)
                if not expected or expected != actual:
                    raise ValueError("模块或功能与目录不一致")
            parts.append(body.strip())
            if not reused:
                accepted.append(raw)
        except ValueError as exc:
            del accepted[index-1:]
            raise TruncatedPrd(original, f"整稿截断后分段生成{titles}失败。{exc}") from exc
    return "\n\n".join(parts)

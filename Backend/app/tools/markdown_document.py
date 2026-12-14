"""只编辑调用方提供的 Markdown 副本。模型不能指定文件路径或自行保存。"""

import re

from pydantic import BaseModel, ConfigDict, Field


class DocumentInput(BaseModel):
    """只接受声明的文本编辑参数，拒绝文件路径等额外输入。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class EditDocument(DocumentInput):
    """精确替换，只有显式要求才替换所有相同片段。"""

    old_string: str = Field(min_length=1, description="当前正文中能唯一定位的原文，保留空格和缩进。")
    new_string: str = Field(description="替换后的 Markdown 片段，删除时传空串，新增时保留相邻定位原文。")
    replace_all: bool = False

    def apply(self, text: str) -> str:
        """逐字替换唯一旧片段。新增时带相邻原文，删除时新串为空。仅全局替换时用 replace_all。"""
        old = self.old_string.replace("\r\n", "\n")
        new = self.new_string.replace("\r\n", "\n")
        if not old.strip() or "\r" in old or "\r" in new:
            raise ValueError("请提供非空白原文，换行使用 LF 或 CRLF。")
        if old == new:
            raise ValueError("新旧片段相同，请提交实际修改。")
        # 仅在匹配处兼容模型的 LF 与原文的 CRLF，保留其它位置的每个字符。
        pattern = re.compile(r"\r?\n".join(re.escape(line) for line in old.split("\n")))
        first = pattern.search(text)
        if not first:
            raise ValueError("未找到旧片段，请核对原稿、前序替换结果、空格和缩进。")
        if not self.replace_all and pattern.search(text, first.start() + 1):
            raise ValueError("旧片段匹配多处，请增加相邻原文或标识以唯一定位。")
        if first.group().strip() == text.strip():
            raise ValueError("不能替换整篇文档，请只修改相关片段。")

        def replacement(match: re.Match[str]) -> str:
            """按片段所在行的换行风格插入新行，末行无换行时参考上一行。"""
            if "\n" not in new:
                return new
            pos = text.find("\n", match.start())
            if pos < 0:
                pos = text.rfind("\n", 0, match.start())
            return new.replace("\n", "\r\n") if pos > 0 and text[pos - 1] == "\r" else new

        updated = pattern.sub(replacement, text, count=0 if self.replace_all else 1)
        if not updated.strip():
            raise ValueError("修改不能清空文档。")
        return updated


class MarkdownEditBatch(DocumentInput):
    """一次提交本次请求的全部 Markdown 替换操作，按 edits 顺序执行。"""

    edits: list[EditDocument] = Field(min_length=1)

    def apply(self, source: str) -> str:
        """每次从原稿建立独立副本，全部操作成功才交还整稿校验。"""
        text = source
        for index, edit in enumerate(self.edits, start=1):
            try:
                text = edit.apply(text)
            except ValueError as exc:
                raise ValueError(f"第 {index} 项修改失败：{exc}") from exc
        if text == source:
            raise ValueError("整批操作没有产生实际修改。")
        return text

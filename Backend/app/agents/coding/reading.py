"""二次修改专用的原生文件工具默认值和单次调用的定位信息。"""

from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from deepagents.middleware.filesystem import GrepSchema, ReadFileSchema
from pydantic import Field


class SourceRead(ReadFileSchema):
    """保留原生参数和行号语义，一次覆盖常规源码。"""

    offset: int = Field(default=0, ge=0, description="从第几行开始，首行的 offset 为 0。")
    limit: int = Field(default=600, gt=0, description="最多读取的行数。普通文件可省略，按需读取片段时指定。")


class SourceSearch(GrepSchema):
    """默认直接返回可定位的行，同时允许模型明确只查路径和数量。"""

    output_mode: Literal["content", "files_with_matches", "count"] = Field(
        default="content", description="默认展示命中行和相邻代码，也可只返回路径或计数。",
    )


DESCRIPTIONS = {
    "edit_file": "精确替换已读文件的一处唯一原文，或用 replace_all 统一替换所有相同原文。"
                 "同文件多处不同改动优先用 edit_file_batch。",
    "ls": "列出虚拟目录的可用条目。已知路径时直接读取。",
    "read_file": "读取虚拟绝对路径。默认取前 600 行，普通文件省略 limit。"
                 "返回实际可见行号。大文件按缺失区间读取，多个独立区间同轮发出。编辑前必须先读取。",
    "grep": "按字面文本搜索，支持限定文件、目录和 glob。默认返回命中行及附近源码，"
            "每次最多 25 处匹配。搜索不替代编辑前的 read_file。",
}


@dataclass
class Observation:
    """关联本次工具调用实际读取的项目文件和搜索命中，隔离同轮并发请求。"""

    source: Path | None = None
    offset: int = 0
    limit: int = 0
    version: bytes = b""
    written: Path | None = None
    edit_version: tuple[Path, int] | None = None
    receipt: str = ""
    invalidated: bool = False
    content_search: bool = False
    hits: dict[Path, set[int]] = field(default_factory=dict)


observation: ContextVar[Observation | None] = ContextVar("coding_observation", default=None)


def search_context(name: str, text: str, lines: set[int]) -> list[dict]:
    """合并邻近命中的上下各三行，沿用原生 grep 的行号格式，避免反复返回相同片段。"""
    source = text.split("\n")
    indexes = {i for n in lines for i in range(max(1, n - 3), min(len(source), n + 3) + 1)}
    return [
        {"path": name, "line": i, "text": ("> " if i in lines else "  ") + source[i - 1][:240]}
        for i in sorted(indexes)
    ]

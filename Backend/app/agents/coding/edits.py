"""二次修改专用的单文件多处精确替换和改后位置反馈。"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from langchain_core.tools import ToolException, tool
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from .files import CodingFiles

MAX_EDIT_LOCATIONS = 6


class Replacement(BaseModel):
    """一处基于同一份原文的替换，不能隐式开启全局替换。"""

    model_config = ConfigDict(extra="forbid")
    old_string: str = Field(description="原文件中唯一的、含原缩进的短片段，不带行号。")
    new_string: str = Field(description="对应的新内容，删除时传空字符串。")


@dataclass(frozen=True)
class Change:
    """保留原文坐标，便于一次拼接并计算写入后的行号。"""

    start: int
    old: str
    new: str
    index: int


def normalize_lines(value: str, newline: str) -> str:
    """将模型的换行转换为源文件使用的换行，不重排未编辑内容。"""
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)


def prepare_batch(source: str, edits: list[Replacement]) -> tuple[str, list[Change]]:
    """所有位置只查原始文本，全部唯一且互不重叠才构造新版本。"""
    if not edits:
        raise ToolException("本批未写入，请提供要修改的片段。")
    newline = "\r\n" if "\r\n" in source else "\n"
    changes = []
    for index, edit in enumerate(edits, 1):
        old = normalize_lines(edit.old_string, newline)
        new = normalize_lines(edit.new_string, newline)
        prefix = f"本批未写入，第 {index} 处"
        if not old or old == new:
            raise ToolException(prefix + "原文为空或内容没有变化。")
        start = source.find(old)
        if start < 0:
            raise ToolException(prefix + "未匹配。请核对原版的缩进、换行和内容，修正后整批重试。")
        again = source.find(old, start + 1)
        if again >= 0:
            first_line = source.count("\n", 0, start) + 1
            second_line = source.count("\n", 0, again) + 1
            raise ToolException(prefix + f"匹配多处（第 {first_line}、{second_line} 行等），请补充上下文。")
        changes.append(Change(start, old, new, index))

    changes.sort(key=lambda item: item.start)
    parts = []
    cursor = 0
    for i, change in enumerate(changes):
        if change.start < cursor:
            raise ToolException(
                f"本批未写入，第 {changes[i-1].index} 处和第 {change.index} 处重叠，请合并成一次替换。"
            )
        parts.extend((source[cursor:change.start], change.new))
        cursor = change.start + len(change.old)
    parts.append(source[cursor:])
    return "".join(parts), changes


def replacement_locations(source: str, old: str, new: str, count: int) -> str:
    """按原生替换的非重叠匹配顺序定位，限制全量替换时需要构造的位置数。"""
    changes = []
    cursor = 0
    for index in range(min(count, MAX_EDIT_LOCATIONS)):
        start = source.index(old, cursor)
        changes.append(Change(start, old, new, index + 1))
        cursor = start + len(old)
    return edit_locations(source, changes, count)


def edit_locations(source: str, changes: list[Change], count: int) -> str:
    """只返回改后位置，跳过未变的整行锚点。源码由最新读取结果统一提供。"""
    locations = []
    shift = 0
    for change in changes[:MAX_EDIT_LOCATIONS]:
        line = source.count("\n", 0, change.start) + 1 + shift
        shift += change.new.count("\n") - change.old.count("\n")
        old = change.old.splitlines(keepends=True)
        new = change.new.splitlines(keepends=True)
        common = 0
        while common < min(len(old), len(new)) and old[common] == new[common]:
            common += 1
        locations.append(f"第 {line + common} 行" + ("附近删除" if common == len(new) else ""))
    prefix = f"前 {MAX_EDIT_LOCATIONS} 处" if count > MAX_EDIT_LOCATIONS else ""
    return prefix + "变更位置为" + "、".join(dict.fromkeys(locations)) + "。"


def batch_tool(files: "CodingFiles"):
    """仅为本次二次修改创建批量工具，沿用原生编辑的文件后端。"""
    @tool
    def edit_file_batch(file_path: str, edits: list[Replacement]) -> str:
        """同一文件多处改动优先一次提交。每个 old_string 必须在已读的同一原版中唯一且互不重叠。
        相邻改动合并成一处，远处只给短锚点。任一处失败整批不提交，修正后重发整批。
        """
        return files.edit_batch(file_path, edits)

    return edit_file_batch

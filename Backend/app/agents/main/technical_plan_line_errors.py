"""技术规划的原文坐标只在解析时使用，不能成为执行索引的字段。"""

from contextlib import contextmanager


class PlanRow(dict):
    """保存 Markdown 解析器给出的原始行号，表格列仍按原字典读取。"""

    def __init__(self, cells: dict, number: int):
        """行号从一开始，已扣除程序插入的标题。"""
        super().__init__(cells)
        self.number = number


class TableIssue(ValueError):
    """保存已知的章节边界，缺表时附上预期表头，供局部修复定位。"""

    def __init__(self, message: str, title: str, *, columns: str = "", append: bool = False):
        """只在诊断中携带位置，不把错误信息写入正文。"""
        super().__init__(message)
        self.title, self.columns, self.append = title, columns, append


class PlanLineError(ValueError):
    """限定当前诊断可以修改的原文行，非连续冲突不能扩大为整个区间。"""

    def __init__(self, message: str, *numbers: int, duplicate: bool = False, route: str = ""):
        """排序去重后按原文顺序提交，重复记录才允许删行。"""
        self.numbers = tuple(sorted(set(numbers)))
        self.duplicate = duplicate
        self.route = route
        self.reason = message
        super().__init__(f"第 {'、'.join(map(str, self.numbers))} 行：{message}")


@contextmanager
def at_row(row: PlanRow):
    """在逐行编译处记录位置，不从业务文字猜测错误行。"""
    try:
        yield
    except PlanLineError:
        raise
    except ValueError as exc:
        raise PlanLineError(str(exc), row.number) from exc


def unique_rows(rows: list[PlanRow], *keys: str) -> list[PlanRow]:
    """用当前表内的原始行定位空标识和全部重复声明。"""
    positions = {}
    for row in rows:
        identity = tuple(row[key] for key in keys)
        if not all(identity):
            raise PlanLineError(f"{'/'.join(keys)}为空。", row.number)
        positions.setdefault(identity, []).append(row.number)
    for identity, lines in positions.items():
        if len(lines) > 1:
            message = (f"字段重复键：{'.'.join(identity)}。" if keys == ("所属对象", "字段")
                       else f"{'/'.join(keys)}重复：{'/'.join(identity)}。")
            raise PlanLineError(message, *lines, duplicate=True)
    return rows


class RowIssue(ValueError):
    """校验器已知的表格身份；与 Markdown 文本分离，不向业务数据添加行号字段。"""

    def __init__(self, message: str, identity: dict, *, title: str = "", duplicate: bool = False):
        """只对指定表格及精确相等的列值开放修改。"""
        super().__init__(message)
        self.title = title
        self.identity = identity
        self.duplicate = duplicate


class ScopedIssue(ValueError):
    """为分表校验的下标绑定实际所属实体、接口分组或页面。"""

    def __init__(self, section: str, issue: ValueError):
        """保留原始异常以读取结构化路径。"""
        self.section = section
        self.issue = issue
        super().__init__(f"「{section}」校验失败：{issue}")

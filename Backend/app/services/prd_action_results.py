"""首稿操作结果的边界判定。仅使用明确的确认标记和当前页面目录。"""

import re

from app.services.prd_catalog import Catalog, unique
from app.services.prd_inline import ARROW, CODE

_VERB = r"(?:进入|返回|打开|前往|跳转到|跳转至)"
NEGATIVE_CONFIRM = re.compile(r"(?:无需|不需要?|无须|不必|免于?)(?:再次|二次)?确认")
_CONDITION = re.compile(
    r"仅(?!供展示)|只有|才(?:需|要|弹|确认)|当(?!前)|如果|若|除非|否则|超过|大于|小于|达到|取决于|视情况|按需|[<>≤≥]"
    r"|时(?:需|须|要求|弹出|展示|[，,）)]|$)|情况下|例外|可选|不确认|无需|无须|不需要|免确认"
    r"|满\s*\d|超限|可跳过|可免|豁免|免[）)]?$"
)
_FALSE = re.compile(r"^(?:否|无|不需要|false|no|0)(?:[，,；;。.）)]|$)", re.I)
_EXPLICIT = re.compile(r"(?:需要?|须)(?:二次)?确认(?!的)|二次确认|确认覆盖")


class ConfirmationIssue(ValueError):
    """确认范围不明确时保留完整原稿，禁止提升成无条件确认。"""


def check_confirmation_scope(value: str, line: int) -> None:
    """移动确认标记前检查相邻说明，不能把条件句或否定值变成无条件确认。"""
    if _CONDITION.search(value) or NEGATIVE_CONFIRM.search(value) or _FALSE.match(value.lstrip("（( ")):
        raise ConfirmationIssue(f"L{line}: 确认条件存在限制或冲突，请明确本操作的确认范围")


def confirmation_note(value: str, line: int) -> str:
    """把完整提示留在所属动作中，保留弹窗展示和提交要求。"""
    check_confirmation_scope(value, line)
    return value if value.startswith(("（", "(")) else f"（{value}）"


def check_confirmation(text: str, line: int, *, explicit: bool, prior: bool) -> None:
    """区分否定、状态文案与真正的确认要求，拒绝正反冲突及含条件的确认。"""
    # 只屏蔽明确展示的状态值和提示文案，不能去掉被引号包围的业务要求。
    visible = re.sub(r'(?:显示|展示|提示|状态为|标记为)[“「"][^”」"\n]+[”」"]', "", text)
    negative = NEGATIVE_CONFIRM.search(visible)
    remainder = NEGATIVE_CONFIRM.sub("", visible)
    mentioned = _EXPLICIT.search(remainder)
    conditional = re.search(
        r"(?:只有|仅|若|如果|当(?!前)|超过|大于|小于|达到|[<>≤≥])[^，。；]{0,32}(?:才|时|则)"
        r"(?:需要?|须|弹出)?(?:二次)?确认", remainder)
    conflict = explicit and (_FALSE.match(visible) or re.search(r"时才(?:弹窗|弹出|确认)|可免确认|可跳过确认", visible))
    if (negative and (explicit or mentioned)) or conditional or conflict:
        raise ConfirmationIssue(f"L{line}: 确认条件存在限制或冲突，请明确本操作的确认范围")
    if not explicit and (mentioned or ("确认后" in remainder and not prior)):
        raise ValueError(f"L{line}: 需二次确认时请在 ID 后单独标明“需确认”")


def destination(value: str, catalog: Catalog) -> str:
    """只补唯一明确的目标，目标后附带的说明保留在同一跳转中。"""
    arrow = re.fullmatch(rf"(.+?)\s*{ARROW}\s*(.+)", value)
    if arrow:
        target = re.sub(rf"^\*\*({CODE})\*\*(?=[\s，。；（(]|$)", r"\1", arrow[2])
        if re.fullmatch(CODE, target):
            return arrow[1] + " → " + target if target != arrow[2] else value
    else:
        verb = re.fullmatch(_VERB + r"\s*(.+)", value)
        if not verb:
            return value
        target = verb[1]
    # 整个名称优先；不能把“统计页，或报销单”等多个去向截成一个。
    key = unique(catalog.pages, target)
    extra = ""
    if not key:
        base = re.split(r"[（(，,；;]", target, maxsplit=1)[0].rstrip("。.").removesuffix("并刷新")
        suffix = target[len(base):]
        if (re.search(r"或|跳转|前往|进入|返回|打开|" + ARROW, suffix)
                or any(name and name in suffix for name in catalog.pages.values())
                or set(re.findall(r"[a-zA-Z0-9_]+", suffix)) & catalog.pages.keys()):
            return value
        name = base.strip()
        key = unique(catalog.pages, name)
        if key and arrow:
            extra = suffix
    if not key:
        return value
    return (arrow[1] if arrow else value) + f" → `{key}`" + extra


def local_feedback(value: str) -> bool:
    """仅在没有跨页信号时接受本页控件、编辑状态、列表滚动或明确的状态值变化。"""
    if re.search(ARROW, value):
        return bool(re.fullmatch(r"[^。；]*状态(?:由|从)[\u3400-\u9fff]{1,16}\s*" + ARROW
                                 + r"\s*[\u3400-\u9fff]{1,16}[。.]?", value)
                    and not re.search(r"页面|跳转|进入|前往|返回|打开", value))
    if re.search(_VERB, value[2:]) or re.search(r"(?<!本)(?<!当前)页面", value):
        return False
    return bool(re.match(r"打开[^。；]*?(?:弹窗|对话框|提示框|抽屉|侧栏|侧边栏|浮层)", value)
                or re.fullmatch(r"进入.+(?:状态|阶段|流程|模式)[。.]?", value)
                or re.fullmatch(r"返回(?:当前|本)(?:页|页面|列表)(?:顶部|底部|原位置)[。.]?", value))


def unresolved_navigation(value: str) -> bool:
    """明确写出换页且没有可验证的目标时继续报错，禁止降级为普通成功提示。"""
    return bool(re.match(_VERB, value) or re.search(r"跳转(?:到|至)|(?:后|并)(?:进入|前往).{1,32}页", value))

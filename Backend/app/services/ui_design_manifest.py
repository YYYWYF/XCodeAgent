"""构造并校验不重复 ProductPlan 事实的 UI Manifest。"""

from __future__ import annotations

import hashlib
import re
from typing import Any


UI_MANIFEST_SCHEMA_VERSION = "ui-manifest.v3"

_STATIC_ATTRIBUTE_TEMPLATE = r"\b{attribute}\s*=\s*['\"]([^'\"]+)['\"]"
# 表达式绑定的 data-* 属性（如 data-information-item-id={item.itemId}、
# data-control-id={`${m.itemId}-display`}）。静态分析无法解析运行时表达式，
# 其值不会被 _attribute 提取，判为"缺失"。用于在缺失报错时给出定向修复提示。
_EXPR_ATTRIBUTE_TEMPLATE = r"\b{attribute}\s*=\s*\{{"
_INTERACTIVE_TAGS = {
    "a",
    "Button",
    "Checkbox",
    "DatePicker",
    "Input",
    "InputNumber",
    "Radio",
    "Radio.Button",
    "Radio.Group",
    "Segmented",
    "Select",
    "Switch",
    "TimePicker",
    "Upload",
}
_BUSINESS_DISPLAY_TAGS = {
    "Descriptions",
    "List",
    "ProDescriptions",
    "ProList",
    "ProTable",
    "Statistic",
    "Table",
}
# 装饰性/容器组件：既非业务交互控件也非业务展示组件，不承载 ProductPlan
# actionId 或 informationItemId。例如 Result（空状态/成功提示页）常带 onClick
# 做"返回"交互、Empty/Spin/Alert 是纯 UI 反馈，校验器不应把它们当作未绑定的
# 业务控件报错。这类标签完全豁免 unowned_interactions 与 unowned_displays 校验。
_DECORATIVE_TAGS = {
    "Alert",
    "Drawer",
    "Empty",
    "Modal",
    "Result",
    "Skeleton",
    "Spin",
}
# 表单项包装器：<Form.Item name="x"><Input/></Form.Item> 里的输入控件是表单提交
# action（提交按钮）的字段录入子控件，不是独立 action。要求每个字段各自绑定
# data-action-id 语义错误（它们不独立触发行为），标 data-preview-only 也错误
# （它们是真实产品 UI）。嵌在表单项包装器内的录入类控件（Input/Select/DatePicker
# 等）豁免 unowned_interactions；Button 不在豁免之列——Form.Item 里的按钮是真实的
# action 触发器（提交/取消），仍须绑定 data-action-id。
_FORM_FIELD_WRAPPER_TAGS = {
    "Form.Item",
    "ProForm.Item",
    "ProFormGroup",
    "ProFormDependency",
    "Space.Compact",
}
# 表单项内豁免的录入类控件：Button/a（链接触发器）不在其中，仍要求绑定 actionId。
_FORM_ENTRY_TAGS = _INTERACTIVE_TAGS - {"a", "Button"}
_LEGACY_PRODUCT_FACT_KEYS = {
    "description",
    "display_items",
    "menu_path",
    "name",
    "path",
    "preview_states",
    "responsive_targets",
    "role_variants",
    "route_path",
    "theme_variants",
    "controls",
}


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """从列表值中保留 JSON 对象项。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _attribute(attrs: str, name: str) -> str:
    """从 JSX 开始标签中读取静态字符串属性。"""

    match = re.search(_STATIC_ATTRIBUTE_TEMPLATE.format(attribute=re.escape(name)), attrs)
    return match.group(1).strip() if match else ""


_DATA_BINDING_ATTR_PREFIX_RE = re.compile(
    r"\bdata-(?:action-id|information-item-id|control-id|ui-effect|action-step-id|preview-only)\s*=\s*$"
)


def _expression_attribute_literals(attrs: str, name: str) -> list[str]:
    """提取 ``name={cond ? "a" : "b"}`` 或 ``name={"a"}`` 中的静态分支字符串字面量。

    仅读取三元表达式 `?` 之后分支内的字符串字面量（或单字面量表达式），绝不把条件判断中的
    比较字符串（如 `x === 'foo' ? 'a' : 'b'` 里的 `'foo'`）误认为产品 ID。
    """

    match = re.search(rf"\b{re.escape(name)}\s*=\s*\{{([^{{}}]+)\}}", attrs)
    if not match:
        return []
    expr = match.group(1).strip()
    if not expr:
        return []
    single = re.fullmatch(r"""(['"])([^'"]+)\1""", expr)
    if single:
        return [single.group(2).strip()]
    if "?" not in expr or ":" not in expr:
        return []
    # 只扫描最后一个顶层问号之后的分支字面量，跳过条件侧的比较常量。
    branches = expr.split("?", 1)[1]
    values: list[str] = []
    for part in branches.split(":"):
        candidate = part.strip()
        # 支持嵌套三元右侧的 `cond2 ? "b" : "c"` 形式。
        if "?" in candidate:
            candidate = candidate.split("?", 1)[1].strip()
        lit = re.fullmatch(r"""(['"])([^'"]+)\1""", candidate)
        if lit and lit.group(2).strip():
            values.append(lit.group(2).strip())
    return values
def _has_dynamic_binding(attrs: str, name: str) -> bool:
    """检测 JSX 开始标签中某属性是否以 ``name={{...}}`` 表达式形式绑定。

    静态分析无法解析运行时表达式的值，但识别到表达式绑定即可知道该标签已绑定
    该属性（值未知），不应再判为 unowned 或缺失。用于兼容 ``.map()`` 回调里
    ``data-information-item-id={m.itemId}`` 这种合理的 React 动态写法。
    """

    return bool(re.search(_EXPR_ATTRIBUTE_TEMPLATE.format(attribute=re.escape(name)), attrs))


# 从 .map() 数据源数组字面量里提取产品 id 字面量。key 为 "itemId" 或 "actionId"。
# 形如 ``const cards = [{ itemId: 'a', ... }, { itemId: 'b', ... }]`` → ['a', 'b']。
# 这是静态分析 ``<Tag data-information-item-id={m.itemId}>`` 绑定值的唯一可靠途径：
# 模型把多个 ProductPlan id 放进数组用 .map() 渲染时，id 仍以字面量形式存在于源码。
_MAP_SOURCE_ID_RE = r"{key}\s*:\s*['\"]([^'\"]+)['\"]"


def _extract_map_source_ids(code: str, key: str) -> list[str]:
    """从代码里所有 ``key: 'xxx'`` 字面量提取 id（去重保序）。

    用于解析 ``.map()`` 回调里 ``{m.itemId}`` 动态绑定的运行时值：模型把
    ProductPlan 的 itemId/actionId 写进数组字面量再循环渲染时，这些 id 仍以
    字符串字面量存在于源码，可静态提取后与 expected 集合精确匹配。
    """

    matches = re.findall(_MAP_SOURCE_ID_RE.format(key=re.escape(key)), code)
    seen: list[str] = []
    for value in matches:
        value = value.strip()
        if value and value not in seen:
            seen.append(value)
    return seen


def _expression_bound_hint(code: str, attribute: str) -> str:
    """当静态校验判"缺少"某 data-* 绑定时，检测代码里是否存在该属性的表达式绑定。

    存在则说明模型可能把 id 放进了 .map() 回调变量或模板字符串，静态校验解析
    不了运行时表达式，需要回喂模型改写字面量。未检测到则返回空串（不追加提示）。
    """

    if not re.search(_EXPR_ATTRIBUTE_TEMPLATE.format(attribute=re.escape(attribute)), code):
        return ""
    return (
        f" 检测到 `{attribute}={{...}}` 表达式绑定（如 .map() 回调变量或模板字符串）。"
        "静态校验会从 .map() 的数据源字面量提取 id 登记为已绑定，但若数据源为空或无法解析，"
        "该 id 会被判缺失。建议在表格列 render 里直接写死静态字符串字面量"
        f"（如 `{attribute}=\"<id>\"`），同一 action 跨行重复使用同一 id 即可，无需展开每行。"
    )


def _expected_ids(page: dict[str, Any], collection: str, key: str) -> list[str]:
    """按 ProductPlan 原顺序读取稳定产品 ID。"""

    return [
        str(item.get(key) or "").strip()
        for item in _dict_items(page.get(collection))
        if str(item.get(key) or "").strip()
    ]


# 属性表达式内是否含 JSX 标签（render props，如 submitter={{ render: () => [<Button/>] }}）。
# 命中才对 attrs 子串递归扫描，纯文本 attrs 不做无谓的二次解析。
_ATTR_INNER_JSX_RE = re.compile(r"<[A-Za-z/]")


def _jsx_opening_tags_with_lines(
    code: str, base_line: int = 1
) -> list[tuple[str, str, bool, bool, int]]:
    """扫描 JSX 标签并记录 1-based 行号，返回 ``(tag, attrs, self_closing, is_closing, line)``。

    - 普通开标签 ``<Tag ...>`` → ``(tag, attrs, False, False, line)``
    - 自闭合标签 ``<Tag .../>`` → ``(tag, attrs, True, False, line)``
    - 闭合标签 ``</Tag>`` → ``(tag, "", False, True, line)``

    属性表达式内的 JSX（render props，如 ``extra={<Button />}``）随父标签 attrs 被整体消费，
    这里对其递归扫描并保留对应行号偏移；当父标签为自闭合标签且属性里含嵌套 JSX 时，
    先按非自闭合入栈再在属性 JSX 结束后补一个闭合条目，使 ``<Result data-preview-only="true"
    extra={<Button />} />`` 这类写法也能正确继承父标签的祖先作用域。
    """

    tags: list[tuple[str, str, bool, bool, int]] = []
    index = 0
    length = len(code)
    while index < length:
        start = code.find("<", index)
        if start < 0 or start + 1 >= length:
            break
        line_no = base_line + code.count("\n", 0, start)
        # 闭合标签 </Tag> —— 提取标签名用于维护祖先栈
        if code[start + 1] == "/":
            close_match = re.match(r"\s*([A-Za-z][\w.]*)", code[start + 2 :])
            if close_match:
                tags.append((close_match.group(1), "", False, True, line_no))
                gt = code.find(">", start + 2)
                index = gt + 1 if gt >= 0 else start + 2
            else:
                index = start + 2
            continue
        if code[start + 1] in "!?":
            index = start + 2
            continue
        name_match = re.match(r"[A-Za-z][\w.]*", code[start + 1 :])
        if not name_match:
            index = start + 1
            continue
        tag = name_match.group(0)
        attrs_start = start + 1 + len(tag)
        # TS 泛型实参：<ProDescriptions<ProjectBasic> ...>。标签名后紧跟 `<`
        # 时不是非法字符，而是泛型参数列表——跳过到配平的 `>`，属性从其后
        # 开始。否则整个标签被丢弃（下方非法字符分支直接跳过），写在带泛型
        # 组件上的 data-information-item-id / data-action-id 全部漏登记，校验
        # 误报"缺少"。配平时把 `=>`（函数类型）的 `>` 排除在尖括号配平之外，
        # 并追踪 {} () [] 深度，避免 Record<string, { x: () => void }> 这类
        # 复合类型提前终止扫描。
        if attrs_start < length and code[attrs_start] == "<":
            angle = 0
            other_depth = 0
            scan = attrs_start
            while scan < length:
                ch = code[scan]
                if ch in "{([":
                    other_depth += 1
                elif ch in "})]":
                    other_depth = max(0, other_depth - 1)
                elif ch == "<" and other_depth == 0:
                    angle += 1
                elif ch == ">" and other_depth == 0:
                    # `=>` 的 `>` 不属于泛型配平。
                    if scan > attrs_start and code[scan - 1] == "=":
                        scan += 1
                        continue
                    angle -= 1
                    if angle == 0:
                        attrs_start = scan + 1
                        break
                scan += 1
            else:
                # 泛型未配平（截断代码）：按原逻辑跳过该标签。
                index = attrs_start + 1
                continue
        if attrs_start < length and not (
            code[attrs_start].isspace() or code[attrs_start] in "/>"
        ):
            index = attrs_start
            continue

        cursor = attrs_start
        brace_depth = 0
        quote = ""
        # 父标签自身属性：花括号表达式（事件回调 / render props）的主体置空，只保留
        # `{}` 骨架。表达式内的 data-* 标记属于嵌套 JSX（下方递归扫描会以独立标签
        # 登记），不剥离会被 _attribute 的首个匹配错误配对到父标签。
        own_attrs: list[str] = []
        brace_start = -1
        keep_expr = False
        while cursor < length:
            char = code[cursor]
            if quote:
                if char == "\\":
                    if not brace_depth:
                        own_attrs.append(code[cursor : cursor + 2])
                    cursor += 2
                    continue
                if char == quote:
                    quote = ""
                if not brace_depth:
                    own_attrs.append(char)
            elif char in {'"', "'", "`"}:
                quote = char
                if not brace_depth:
                    own_attrs.append(char)
            elif char == "{":
                if brace_depth == 0:
                    brace_start = cursor
                    keep_expr = bool(_DATA_BINDING_ATTR_PREFIX_RE.search("".join(own_attrs)))
                brace_depth += 1
                own_attrs.append(char)
            elif char == "}" and brace_depth:
                brace_depth -= 1
                if brace_depth == 0 and keep_expr and brace_start >= 0:
                    expr = code[brace_start + 1 : cursor]
                    if not _ATTR_INNER_JSX_RE.search(expr):
                        own_attrs.append(expr)
                    brace_start = -1
                    keep_expr = False
                own_attrs.append(char)
            elif char == ">" and brace_depth == 0:
                self_closing = cursor > attrs_start and code[cursor - 1] == "/"
                attrs = code[attrs_start:cursor]
                has_inner_jsx = bool(_ATTR_INNER_JSX_RE.search(attrs))
                # 自闭合标签属性里含 JSX（如 <Result data-preview-only="true" extra={<Button />} />）时，
                # 暂按非自闭合入栈，扫描完属性内 JSX 后立即闭合，确保内部子组件继承父标签作用域。
                tags.append(
                    (tag, "".join(own_attrs), self_closing and not has_inner_jsx, False, line_no)
                )
                if has_inner_jsx:
                    attrs_line = base_line + code.count("\n", 0, attrs_start)
                    tags.extend(_jsx_opening_tags_with_lines(attrs, base_line=attrs_line))
                    if self_closing:
                        end_line = base_line + code.count("\n", 0, cursor)
                        tags.append((tag, "", False, True, end_line))
                cursor += 1
                break
            elif not brace_depth:
                own_attrs.append(char)
            cursor += 1
        index = max(cursor, start + 1)
    return tags


def _jsx_opening_tags(code: str) -> list[tuple[str, str, bool, bool]]:
    """扫描 JSX 标签，返回 ``(tag, attrs, self_closing, is_closing)``。"""

    return [
        (tag, attrs, self_closing, is_closing)
        for tag, attrs, self_closing, is_closing, _ in _jsx_opening_tags_with_lines(code)
    ]


def _format_unowned_locator(tag: str, attrs: str, line_no: int) -> str:
    """生成带行号与可读属性的未绑定控件定位提示，帮助修复模型一步定位。"""

    hints: list[str] = []
    for attr in ("placeholder", "title", "aria-label", "name", "type"):
        value = _attribute(attrs, attr)
        if value:
            hints.append(f'{attr}="{value[:24]}"')
            if len(hints) >= 2:
                break
    suffix = f" {' '.join(hints)}" if hints else ""
    return f"L{line_no} <{tag}{suffix}>"


def inspect_ui_code_bindings(code: str) -> dict[str, Any]:
    """从 TSX 静态标记提取产品操作、信息项和未归属控件。

    维护 JSX 祖先栈：当业务展示组件（Statistic/Table 等）嵌套在已绑定
    ``data-information-item-id`` 或 ``data-preview-only="true"`` 的父容器内时，
    视为该信息项的子展示，不重复要求自身绑定。同理，嵌套在 ``Form.Item`` 等
    表单项包装器内的录入类控件（Input/Select/DatePicker 等）视为表单提交
    action 的字段子控件，豁免 unowned_interactions——其提交行为由表单内的
    提交按钮统一承载 data-action-id；Button/a 不豁免，仍须自行绑定。
    """

    actions: dict[str, list[str]] = {}
    interaction_effects: dict[str, str] = {}
    step_effects: dict[str, dict[str, str]] = {}
    information_items: dict[str, list[str]] = {}
    unowned_interactions: list[str] = []
    unowned_interaction_locations: list[str] = []
    unowned_displays: list[str] = []
    unowned_display_locations: list[str] = []
    duplicate_binding_locations: list[str] = []
    # 祖先栈：(tag_name, has_information_item_id, has_preview_only, is_form_field_wrapper, has_action_id)
    ancestor_stack: list[tuple[str, bool, bool, bool, bool]] = []
    # 延迟判定的 <Upload> 容器：[ancestor_depth, locator, satisfied_by_child]。
    # antd 的 <Upload> 通常仅作为触发器容器包裹 <Button data-action-id="...">；
    # 若子元素已声明绑定，闭合时不再误报外层 <Upload> 为未归属控件。
    pending_upload_wrappers: list[list[Any]] = []
    # 预提取 .map() 数据源里的产品 id 字面量：模型用 ``cards.map((m) =>
    # <Tag data-information-item-id={m.itemId}>)`` 渲染多个 ProductPlan 项时，
    # id 仍以字面量存在于数组定义，可静态解析后与 expected 精确匹配。
    source_item_ids = _extract_map_source_ids(code, "itemId")
    source_action_ids = _extract_map_source_ids(code, "actionId")
    for tag, attrs, self_closing, is_closing, line_no in _jsx_opening_tags_with_lines(code):
        if is_closing:
            # 从栈顶向下找最近的同名标签，弹出它及之上的所有标签
            for i in range(len(ancestor_stack) - 1, -1, -1):
                if ancestor_stack[i][0] == tag:
                    del ancestor_stack[i:]
                    while pending_upload_wrappers and pending_upload_wrappers[-1][0] >= i:
                        _depth, locator, satisfied = pending_upload_wrappers.pop()
                        if not satisfied:
                            unowned_interactions.append("Upload")
                            if len(unowned_interaction_locations) < 12:
                                unowned_interaction_locations.append(locator)
                    break
            continue
        action_id = _attribute(attrs, "data-action-id")
        information_item_id = _attribute(attrs, "data-information-item-id")
        # 同一个 JSX 标签上重复写多个 data-action-id 或 data-information-item-id 在 JSX 中非法且后续属性会被丢弃，
        # 显式标出精确行号指引模型拆成嵌套 <div>/<span> 承载。
        if (
            len(re.findall(r"\bdata-action-id\s*=", attrs)) > 1
            or len(re.findall(r"\bdata-information-item-id\s*=", attrs)) > 1
        ) and len(duplicate_binding_locations) < 12:
            duplicate_binding_locations.append(_format_unowned_locator(tag, attrs, line_no))
        control_id = _attribute(attrs, "data-control-id")
        interaction_effect = _attribute(attrs, "data-ui-effect")
        action_step_id = _attribute(attrs, "data-action-step-id")
        preview_only = _attribute(attrs, "data-preview-only").lower() == "true"
        # 动态表达式绑定（{m.itemId} 等）：静态分析取不到具体值，但标签已绑定该属性。
        # 把 .map() 数据源里提取到的 id 全部登记为已绑定（control_id 未知用占位），
        # 这样动态写法不再被判"缺失"或 unowned。无数据源时仅标记已绑定、不补 id。
        action_dynamic = _has_dynamic_binding(attrs, "data-action-id")
        item_dynamic = _has_dynamic_binding(attrs, "data-information-item-id")
        expr_action_ids = _expression_attribute_literals(attrs, "data-action-id") if action_dynamic and not action_id else []
        expr_item_ids = _expression_attribute_literals(attrs, "data-information-item-id") if item_dynamic and not information_item_id else []
        expr_control_ids = _expression_attribute_literals(attrs, "data-control-id") if not control_id else []
        expr_effects = _expression_attribute_literals(attrs, "data-ui-effect") if not interaction_effect else []
        if expr_action_ids:
            for idx, aid in enumerate(expr_action_ids):
                actions.setdefault(aid, [])
                cid = control_id or (expr_control_ids[idx] if idx < len(expr_control_ids) else (expr_control_ids[0] if expr_control_ids else ""))
                if cid and cid not in actions[aid]:
                    actions[aid].append(cid)
                eff = interaction_effect or (expr_effects[idx] if idx < len(expr_effects) else (expr_effects[0] if expr_effects else ""))
                if eff and aid not in interaction_effects:
                    interaction_effects[aid] = eff
                if eff and action_step_id:
                    step_effects.setdefault(aid, {})[action_step_id] = eff
        elif action_dynamic and not action_id:
            for source_id in source_action_ids:
                actions.setdefault(source_id, [])
                if not actions[source_id]:
                    actions[source_id].append("")
        if expr_item_ids:
            for idx, iid in enumerate(expr_item_ids):
                information_items.setdefault(iid, [])
                cid = control_id or (expr_control_ids[idx] if idx < len(expr_control_ids) else (expr_control_ids[0] if expr_control_ids else ""))
                if cid and cid not in information_items[iid]:
                    information_items[iid].append(cid)
        elif item_dynamic and not information_item_id:
            for source_id in source_item_ids:
                information_items.setdefault(source_id, [])
                if not information_items[source_id]:
                    information_items[source_id].append("")
        # 检查祖先链：只要有一个祖先绑定了 informationItemId 或 preview-only，
        # 当前展示组件就被视为该信息项的子展示，不单独要求绑定。
        ancestor_has_item = any(s[1] for s in ancestor_stack)
        ancestor_has_preview = any(s[2] for s in ancestor_stack)
        # 祖先链上有 Form.Item 等表单项包装器、或已有带 data-action-id 的复合筛选/表单容器时，
        # 内嵌的录入类控件是该 action 的字段子控件，豁免 unowned_interactions（Button/a 除外）。
        ancestor_has_form_field = any(s[3] for s in ancestor_stack)
        ancestor_has_action = any(s[4] for s in ancestor_stack)
        if action_id:
            actions.setdefault(action_id, [])
            if control_id and control_id not in actions[action_id]:
                actions[action_id].append(control_id)
            if interaction_effect and action_id not in interaction_effects:
                interaction_effects[action_id] = interaction_effect
            if interaction_effect and action_step_id:
                step_effects.setdefault(action_id, {})[action_step_id] = interaction_effect
        if information_item_id:
            information_items.setdefault(information_item_id, [])
            if control_id and control_id not in information_items[information_item_id]:
                information_items[information_item_id].append(control_id)
        decorative = tag in _DECORATIVE_TAGS
        interactive = tag in _INTERACTIVE_TAGS and not decorative
        # 表单项或已声明 action 容器内的录入类控件豁免；Button/a 仍须自行绑定或处 preview-only 容器内。
        form_entry_exempt = (
            (ancestor_has_form_field or ancestor_has_action) and tag in _FORM_ENTRY_TAGS
        )
        if (
            pending_upload_wrappers
            and (action_id or information_item_id or preview_only or action_dynamic or item_dynamic)
        ):
            for wrapper in pending_upload_wrappers:
                wrapper[2] = True
        if (
            interactive
            and not action_id
            and not information_item_id
            and not preview_only
            and not ancestor_has_preview
            and not action_dynamic
            and not item_dynamic
            and not form_entry_exempt
        ):
            if tag == "Upload" and not self_closing:
                pending_upload_wrappers.append([len(ancestor_stack), _format_unowned_locator(tag, attrs, line_no), False])
            else:
                unowned_interactions.append(tag)
                if len(unowned_interaction_locations) < 12:
                    unowned_interaction_locations.append(_format_unowned_locator(tag, attrs, line_no))
        if (
            tag in _BUSINESS_DISPLAY_TAGS
            and not decorative
            and not information_item_id
            and not preview_only
            and not ancestor_has_item
            and not ancestor_has_preview
            and not item_dynamic
        ):
            unowned_displays.append(tag)
            if len(unowned_display_locations) < 12:
                unowned_display_locations.append(_format_unowned_locator(tag, attrs, line_no))
        # 非自闭合标签入栈，供后续子组件检查祖先。
        # 动态绑定的标签同样视为已绑定 informationItemId / actionId，让内嵌子控件被正确识别。
        has_item = bool(information_item_id) or item_dynamic
        has_action = bool(action_id) or action_dynamic
        if not self_closing:
            ancestor_stack.append(
                (tag, has_item, preview_only, tag in _FORM_FIELD_WRAPPER_TAGS, has_action)
            )
    for _depth, locator, satisfied in pending_upload_wrappers:
        if not satisfied:
            unowned_interactions.append("Upload")
            if len(unowned_interaction_locations) < 12:
                unowned_interaction_locations.append(locator)

    # 补充扫描对象字面量里的 data-* 字符串键值：pro-components 的 submitter/
    # resetButtonProps/submitButtonProps 等配置以对象字面量形式传入（如
    # submitter={{ resetButtonProps: { 'data-action-id': 'xxx' } }}），这些绑定
    # 不在 JSX 标签属性里，_jsx_opening_tags 扫不到，导致校验永远报"缺少"，
    # 模型无论怎么修复都通不过（问题在校验器而非模型代码）。这里用正则从整个
    # 代码里提取这类键值对，合并到已识别集合，让配置式绑定也能通过事实边界校验。
    for key in re.findall(
        r"['\"]data-action-id['\"]\s*:\s*['\"]([^'\"]+)['\"]", code
    ):
        actions.setdefault(key.strip(), [])
    for key in re.findall(
        r"['\"]data-information-item-id['\"]\s*:\s*['\"]([^'\"]+)['\"]", code
    ):
        information_items.setdefault(key.strip(), [])
    # data-ui-effect 在对象字面量里（submitter 配置式绑定）也要登记，
    # 否则 interface 类型的 action 会报"缺少静态 data-ui-effect"。
    # 不要求 data-action-id 与 data-ui-effect 紧邻：pro-components 的
    # resetButtonProps/submitButtonProps 对象里属性顺序不固定，只要同一
    # 对象字面量块内同时出现二者即关联（用非贪婪跨属性匹配）。
    for action_id, effect in re.findall(
        r"['\"]data-action-id['\"]\s*:\s*['\"]([^'\"]+)['\"]"
        r"(?:[^{}]*?['\"]data-ui-effect['\"]\s*:\s*['\"]([^'\"]+)['\"])",
        code,
    ):
        interaction_effects.setdefault(action_id.strip(), effect.strip())
    # data-control-id 在对象字面量里通常与对应的 action/item id 成对出现；
    # 把它登记到对应 action/item 的 control 列表，避免"缺少 data-control-id"误报。
    for action_id, control_id in re.findall(
        r"['\"]data-action-id['\"]\s*:\s*['\"]([^'\"]+)['\"]\s*,\s*"
        r"['\"]data-control-id['\"]\s*:\s*['\"]([^'\"]+)['\"]",
        code,
    ):
        controls = actions.setdefault(action_id.strip(), [])
        cid = control_id.strip()
        if cid and cid not in controls:
            controls.append(cid)
    for item_id, control_id in re.findall(
        r"['\"]data-information-item-id['\"]\s*:\s*['\"]([^'\"]+)['\"]\s*,\s*"
        r"['\"]data-control-id['\"]\s*:\s*['\"]([^'\"]+)['\"]",
        code,
    ):
        controls = information_items.setdefault(item_id.strip(), [])
        cid = control_id.strip()
        if cid and cid not in controls:
            controls.append(cid)

    return {
        "actions": actions,
        "interaction_effects": interaction_effects,
        "step_effects": step_effects,
        "information_items": information_items,
        "unowned_interactions": sorted(set(unowned_interactions)),
        "unowned_interaction_locations": unowned_interaction_locations,
        "unowned_displays": sorted(set(unowned_displays)),
        "unowned_display_locations": unowned_display_locations,
        "duplicate_binding_locations": duplicate_binding_locations,
    }


def validate_ui_design_code(
    page: dict[str, Any],
    code: str,
    *,
    allow_missing: bool = False,
) -> list[str]:
    """校验 TSX 只视觉展开 ProductPlan 已声明的业务语义。

    ``allow_missing=True`` 时放宽 missing 检查：允许代码里缺少 ProductPlan 声明的
    actions / information_items。用于 UI 调整场景——用户可能主动要求删掉某个视觉
    板块（对应一个 information_item）或某个操作，此时 missing 是用户意图而非模型遗漏，
    不应触发修复循环把删掉的部分加回来。unknown（越界）检查始终保留。
    """

    inspection = inspect_ui_code_bindings(code)
    expected_actions = _expected_ids(page, "actions", "actionId")
    expected_items = _expected_ids(page, "information_items", "itemId")
    actual_actions = set(inspection["actions"])
    actual_items = set(inspection["information_items"])
    errors: list[str] = []
    if actual_actions != set(expected_actions):
        missing = sorted(set(expected_actions) - actual_actions)
        unknown = sorted(actual_actions - set(expected_actions))
        # 调整场景下用户可能主动删除某个操作，只有 missing 没有 unknown 时不报错。
        if not (allow_missing and missing and not unknown):
            message = (
                "业务操作标记必须与 ProductPlan actions 完全一致"
                f"（缺少：{missing or '无'}；越界：{unknown or '无'}）。"
            )
            if missing:
                message += _expression_bound_hint(code, "data-action-id")
            errors.append(message)
    if actual_items != set(expected_items):
        missing = sorted(set(expected_items) - actual_items)
        unknown = sorted(actual_items - set(expected_items))
        # 调整场景下用户可能主动删除某个信息板块，只有 missing 没有 unknown 时不报错。
        if not (allow_missing and missing and not unknown):
            message = (
                "业务信息标记必须与 ProductPlan information_items 完全一致"
                f"（缺少：{missing or '无'}；越界：{unknown or '无'}）。"
            )
            if missing:
                message += _expression_bound_hint(code, "data-information-item-id")
            errors.append(message)
    for kind, expected, actual in (
        ("action", expected_actions, inspection["actions"]),
        ("information item", expected_items, inspection["information_items"]),
    ):
        missing_controls = [item_id for item_id in expected if not actual.get(item_id)]
        # 调整场景下用户可能删除某些 item，它们自然没有 control-id，不应报错。
        if missing_controls and not allow_missing:
            message = f"以下 {kind} 缺少静态 data-control-id：{', '.join(missing_controls)}。"
            message += _expression_bound_hint(code, "data-control-id")
            errors.append(message)
    interface_actions = [
        str(action.get("actionId") or "").strip()
        for action in _dict_items(page.get("actions"))
        if isinstance(action.get("behavior"), dict)
        and action["behavior"].get("type") == "interface"
    ]
    # 调整场景下用户可能删除某些 action，只对代码里仍存在的 action 校验 effect。
    surviving_interface_actions = (
        [aid for aid in interface_actions if aid in actual_actions]
        if allow_missing
        else interface_actions
    )
    missing_effects = [
        action_id
        for action_id in surviving_interface_actions
        if not inspection["interaction_effects"].get(action_id)
    ]
    if missing_effects:
        errors.append(
            "以下界面行为缺少静态 data-ui-effect：" + "、".join(missing_effects) + "。"
        )
    missing_step_effects: list[str] = []
    for action in _dict_items(page.get("actions")):
        action_id = str(action.get("actionId") or "").strip()
        # 调整场景下用户可能删除某些 action，跳过已不存在的 action 的步骤校验。
        if allow_missing and action_id not in actual_actions:
            continue
        behavior = action.get("behavior") if isinstance(action.get("behavior"), dict) else {}
        if behavior.get("type") != "sequence":
            continue
        for step in _dict_items(behavior.get("steps")):
            step_id = str(step.get("stepId") or "").strip()
            if step.get("type") == "interface" and not inspection["step_effects"].get(action_id, {}).get(step_id):
                missing_step_effects.append(f"{action_id}/{step_id}")
    if missing_step_effects:
        errors.append(
            "以下组合界面步骤缺少静态 data-action-step-id 与 data-ui-effect："
            + "、".join(missing_step_effects)
            + "。"
        )
    if inspection.get("duplicate_binding_locations"):
        errors.append(
            "同一个 JSX 标签上不能重复书写多个 data-action-id 或 data-information-item-id（非法 JSX 且后面的属性会被忽略；位置："
            + "；".join(inspection["duplicate_binding_locations"])
            + "）。当同一个视觉元素承载多个操作（如单击+双击）或多个信息项时，请拆成嵌套的父/子 <div> 或 <span>，每个标签只挂一个 data-action-id 和一个 data-information-item-id。"
        )
    if inspection["unowned_interactions"]:
        locations = inspection.get("unowned_interaction_locations") or []
        location_hint = f"（未绑定位置：{'；'.join(locations)}）" if locations else ""
        message = (
            "以下交互控件没有绑定 ProductPlan actionId，也未标记 data-preview-only=\"true\"："
            + "、".join(inspection["unowned_interactions"])
            + location_hint
            + "。"
        )
        # 行为未明确的展示入口可绑定已有信息项，不能把这类入口误判成必须新增动作。
        if expected_items:
            message += (
                " 若该控件只是 ProductPlan 已声明、但后续行为未明确的展示入口，请绑定对应的 "
                "data-information-item-id 和独立 data-control-id，不要新增 actionId。当前可用信息项："
                + ", ".join(expected_items)
                + "。"
            )
        # error/empty 态 Result/Empty extra 里的重试按钮是高频遗漏：它属于评审
        # 工具，标 data-preview-only="true" 即可，不要为它发明 actionId。
        if "Button" in inspection["unowned_interactions"]:
            message += (
                " 若未绑定按钮是 error/empty 状态 Result/Empty 的 extra 里的"
                "重试/恢复按钮，或弹窗/抽屉 footer/extra 中的纯取消/关闭按钮，"
                "它们属于纯界面辅助控件，直接标 data-preview-only=\"true\"，"
                "不要新增 ProductPlan 之外的 actionId。"
            )
        errors.append(message)
    if inspection["unowned_displays"]:
        locations = inspection.get("unowned_display_locations") or []
        location_hint = f"（未绑定位置：{'；'.join(locations)}）" if locations else ""
        message = (
            "以下业务展示组件没有绑定 ProductPlan informationItemId，也未标记 "
            "data-preview-only=\"true\"："
            + "、".join(inspection["unowned_displays"])
            + location_hint
            + "。"
        )
        # render 辅助函数模式：展示组件写在 renderXxx() 函数体里，词法上不在
        # 已绑定容器的开闭标签之间，祖先豁免不生效。引导模型把绑定随组件写在
        # 函数返回的 JSX 上，而不是只写在调用处的 ProCard 上。
        if re.search(r"\{render[A-Z]\w*\(\)\}", code):
            message += (
                " 检测到 `{renderXxx()}` 辅助函数调用：静态分析按词法读取绑定，"
                "无法看穿函数调用。若这些展示组件写在 render 辅助函数里，请把 "
                "data-information-item-id 与 data-control-id 直接写在函数返回的"
                "业务展示组件（ProTable/Statistic/ProDescriptions 等）自身上，"
                "而不是只写在调用处的容器（如 ProCard）上。"
            )
        errors.append(message)
    return errors


def build_ui_page_manifest(
    page: dict[str, Any],
    *,
    page_key: str,
    code_path: str = "",
    code: str = "",
    status: str = "pending",
    template_id: str = "",
    template_source_path: str = "",
    screenshot_material_ids: tuple[str, ...] = (),
    error: str = "",
) -> dict[str, Any]:
    """从 ProductPlan 页面和真实 TSX 构造无重复产品事实的页面清单。"""

    inspection = inspect_ui_code_bindings(code) if code else {
        "actions": {},
        "interaction_effects": {},
        "step_effects": {},
        "information_items": {},
        "unowned_interactions": [],
        "unowned_displays": [],
    }
    errors = validate_ui_design_code(page, code) if code else []
    code_sha256 = hashlib.sha256(code.encode("utf-8")).hexdigest() if code else ""
    expected_actions = _expected_ids(page, "actions", "actionId")
    expected_items = _expected_ids(page, "information_items", "itemId")
    action_bindings_passed = set(inspection["actions"]) == set(expected_actions) and all(
        inspection["actions"].get(action_id) for action_id in expected_actions
    )
    information_bindings_passed = set(inspection["information_items"]) == set(
        expected_items
    ) and all(
        inspection["information_items"].get(item_id) for item_id in expected_items
    )
    no_unowned_business_ui = not inspection["unowned_interactions"] and not inspection[
        "unowned_displays"
    ]
    result: dict[str, Any] = {
        "pageId": str(page.get("pageId") or page.get("id") or "").strip(),
        "page_key": page_key,
        "preview_path": f"/page/{_preview_slug(page_key)}",
        "code_path": code_path,
        "status": status,
        "bindings": {
            "actions": [
                {
                    "actionId": action_id,
                    "controlIds": inspection["actions"].get(action_id, []),
                    **(
                        {"uiEffect": inspection["interaction_effects"][action_id]}
                        if inspection["interaction_effects"].get(action_id)
                        else {}
                    ),
                    **(
                        {
                            "stepEffects": [
                                {"stepId": step_id, "uiEffect": effect}
                                for step_id, effect in inspection["step_effects"].get(action_id, {}).items()
                            ]
                        }
                        if inspection["step_effects"].get(action_id)
                        else {}
                    ),
                }
                for action_id in expected_actions
            ],
            "information_items": [
                {
                    "informationItemId": item_id,
                    "controlIds": inspection["information_items"].get(item_id, []),
                }
                for item_id in expected_items
            ],
        },
        "verification": {
            "status": "passed" if code and not errors else ("failed" if code else "pending"),
            "code_sha256": code_sha256,
            "checks": [
                {
                    "id": "product-action-bindings",
                    "status": "passed" if action_bindings_passed else "failed",
                },
                {
                    "id": "product-information-bindings",
                    "status": "passed" if information_bindings_passed else "failed",
                },
                {
                    "id": "no-unowned-business-ui",
                    "status": "passed" if no_unowned_business_ui else "failed",
                },
            ],
            "errors": errors,
        },
    }
    if code:
        result["code"] = code
        result["code_sha256"] = code_sha256
    if template_id:
        result["template_id"] = template_id
    if template_source_path:
        result["template_source_path"] = template_source_path
    if screenshot_material_ids:
        result["screenshot_material_ids"] = list(screenshot_material_ids)
    if error:
        result["error"] = error[:500]
    return result


def _preview_slug(page_key: str) -> str:
    """把 PageKey 转为仅供设计预览使用的 kebab-case 路径。"""

    spaced = re.sub(r"(?<!^)(?=[A-Z])", "-", str(page_key or "page"))
    return re.sub(r"-+", "-", spaced).strip("-").lower() or "page"


def persisted_ui_manifest(ui_designs: dict[str, Any]) -> dict[str, Any]:
    """移除运行时源码和旧产品事实副本，生成正式落盘 UI Manifest。"""

    pages: list[dict[str, Any]] = []
    for page in _dict_items(ui_designs.get("pages")):
        cleaned = {
            key: value
            for key, value in page.items()
            if key not in _LEGACY_PRODUCT_FACT_KEYS and key != "code"
        }
        cleaned["bindings"] = {
            "actions": ui_action_bindings(page),
            "information_items": ui_information_bindings(page),
        }
        if not cleaned.get("preview_path") and page.get("route_path"):
            cleaned["preview_path"] = page.get("route_path")
        if "verification" not in cleaned:
            cleaned["verification"] = {
                "status": "legacy_unverified",
                "code_sha256": str(page.get("code_sha256") or ""),
                "checks": [],
                "errors": ["旧 UI Manifest 尚未按 ui-manifest.v3 重新校验。"],
            }
        pages.append(cleaned)
    return {
        "schema_version": UI_MANIFEST_SCHEMA_VERSION,
        "confirmation_status": ui_designs.get("confirmation_status"),
        "product_plan_sha256": ui_designs.get("product_plan_sha256"),
        "pages": pages,
    }


def ui_action_bindings(page: dict[str, Any]) -> list[dict[str, Any]]:
    """读取 v2 action 映射，并兼容旧 controls 数组。"""

    bindings = page.get("bindings") if isinstance(page.get("bindings"), dict) else {}
    actions = _dict_items(bindings.get("actions"))
    if actions:
        return actions
    return [
        {
            "actionId": str(control.get("actionId") or "").strip(),
            "controlIds": [str(control.get("controlId") or "").strip()],
            **(
                {"uiEffect": str(control.get("uiEffect") or control.get("localEffect") or "").strip()}
                if str(control.get("uiEffect") or control.get("localEffect") or "").strip()
                else {}
            ),
            **(
                {"stepEffects": _dict_items(control.get("stepEffects"))}
                if _dict_items(control.get("stepEffects"))
                else {}
            ),
        }
        for control in _dict_items(page.get("controls"))
        if str(control.get("actionId") or "").strip()
    ]


def ui_information_bindings(page: dict[str, Any]) -> list[dict[str, Any]]:
    """读取 v2 information item 映射，并兼容旧 display_items 数组。"""

    bindings = page.get("bindings") if isinstance(page.get("bindings"), dict) else {}
    items = _dict_items(bindings.get("information_items"))
    if items:
        return items
    return [
        {
            "informationItemId": str(item.get("informationItemId") or "").strip(),
            "controlIds": [str(item.get("controlId") or "").strip()],
        }
        for item in _dict_items(page.get("display_items"))
        if str(item.get("informationItemId") or "").strip()
    ]


def present_ui_pages(ui_designs: dict[str, Any], product_plan: dict[str, Any]) -> list[dict[str, Any]]:
    """仅为确认界面临时投影 ProductPlan 文案，不写回 UI Manifest。"""

    product_pages = {
        str(page.get("pageId") or "").strip(): page
        for page in _dict_items(product_plan.get("pages"))
    }
    return [
        {
            **page,
            "name": str(product_pages.get(str(page.get("pageId") or ""), {}).get("name") or page.get("pageId") or ""),
            "path": str(product_pages.get(str(page.get("pageId") or ""), {}).get("path") or ""),
            "description": str(product_pages.get(str(page.get("pageId") or ""), {}).get("description") or ""),
        }
        for page in _dict_items(ui_designs.get("pages"))
    ]

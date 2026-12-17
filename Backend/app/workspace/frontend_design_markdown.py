"""只归一化前端设计的 Markdown 表达，不推断工程事实。"""

import re

HEADER = "# Frontend Implementation Design"
FIELDS = {
    "Page": ("Files", "Dependencies", "Technical Decisions", "State and Data Flow", "Verification"),
    "Shared Module": ("Files", "Dependencies", "Consumers", "Contract"),
}
INTERNAL_FIELDS = ("Imports", "Exports", "Input Fingerprint")
TABLES = {
    "Files": ("Path", "Action", "Responsibility"),
    "Dependencies": ("Dependency",), "Imports": ("From", "To"),
    "Exports": ("Path", "Symbol"), "Consumers": ("Page",),
}
_ALIASES = {
    "Files": ("文件", "文件清单"), "Dependencies": ("依赖", "依赖关系"),
    "Imports": ("引用", "导入", "直接引用"), "Exports": ("导出", "公共导出"),
    "Consumers": ("消费者", "消费页面"), "Contract": ("契约", "模块契约"),
    "Technical Decisions": ("技术决策", "技术方案"),
    "State and Data Flow": ("状态与数据流", "状态和数据流"),
    "Verification": ("验证", "验证要求", "验收要求"), "Input Fingerprint": ("输入指纹",),
}
_COLUMNS = {
    "Path": ("path", "file", "文件", "路径", "文件路径"),
    "Action": ("action", "operation", "操作", "动作"),
    "Responsibility": ("responsibility", "description", "职责", "说明", "文件职责"),
    "Dependency": ("dependency", "dependencies", "依赖", "依赖项", "依赖标识"),
    "From": ("from", "source", "源文件", "来源", "引用方"),
    "To": ("to", "target", "目标", "目标文件", "被引用文件"),
    "Symbol": ("symbol", "export", "导出", "导出符号", "符号"),
    "Page": ("page", "pageid", "消费者", "页面", "页面id"),
}
_DEPENDENCY_NOTES = {"用途", "说明", "purpose", "description", "notes"}


def _label(value):
    """统一标题装饰与中英文括号，保留真实标识的大小写及路径。"""
    return re.sub(r"[\s_()（）/：:]+", "", value.strip(" `*#")).casefold()


def _field(value):
    """仅识别明确字段名及其双语写法，避免猜测任意正文。"""
    label = _label(value)
    for name, aliases in _ALIASES.items():
        names = (name, *aliases)
        if label in {_label(item) for item in names} or any(
            label in {_label(name + alias), _label(alias + name)} for alias in aliases
        ):
            return name
    return None


def _heading(line):
    """接受任意 ATX 层级、加粗或独立字段名，不把列表内容当标题。"""
    stripped = line.strip()
    match = re.match(r"^#{1,6}\s+(.+?)(?:\s+#+)?$", stripped)
    if match:
        return match[1].strip(" *")
    if stripped.startswith("**") and stripped.endswith("**"):
        return stripped.strip("* ")
    return stripped if _field(stripped) else None


def _section(title):
    """从中英文页面或公共模块标题读取明确身份，绝不根据正文补造 ID。"""
    match = re.fullmatch(r"(Page|页面|Shared\s+Module|公共模块|共享模块)\s*[:：]\s*(.+)", title, re.I)
    if not match:
        return None
    kind = "Page" if match[1].casefold() in {"page", "页面"} else "Shared Module"
    return kind, match[2].strip(" `")


def _empty(value):
    """识别显式空列表；不把未知文字当作空值吞掉。"""
    return value.strip().casefold() in {"", "none", "无", "暂无", "无变更", "无变化", "不适用", "n/a", "-", "—"}


def normalize_table(value, name):
    """移除表头、分隔行和单元格装饰，保留数据列数与重复行供强校验。"""
    if _empty(value):
        return "none"
    columns = TABLES[name]
    rows = []
    order = None
    width = len(columns)
    for line in value.splitlines():
        line = line.strip()
        if not line:
            continue
        cells = [cell.strip().strip("`").strip() for cell in line.removeprefix("|").removesuffix("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        # 只在各列均可明确识别时消费表头，可按列名确定性恢复顺序。
        found = [next((column for column in columns if _label(cell) in
                       {_label(alias) for alias in _COLUMNS[column]}), None) for cell in cells]
        # 仅在表头明确标记依赖身份与说明时，投影身份列供正式契约校验。
        dependency_with_note = (name == "Dependencies" and len(cells) == 2 and found.count("Dependency") == 1
                                and _label(cells[found.index(None)]) in _DEPENDENCY_NOTES)
        if dependency_with_note or (len(found) == len(columns) and set(found) == set(columns)):
            if rows or order is not None:
                raise ValueError(f"前端实施设计表格包含重复或中途表头：{name}。")
            order = [found.index(column) for column in columns]
            width = len(cells)
            continue
        if len(cells) != width:
            raise ValueError(f"前端实施设计表格列无效：{name}。")
        if order is not None:
            cells = [cells[index] for index in order]
        if not all(cells):
            raise ValueError(f"前端实施设计表格列无效：{name}。")
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows) or "none"


def normalize_sections(content):
    """解析可变排版并补齐字段空值；必需业务内容留给契约层判断。"""
    content = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = content.splitlines()
    if lines and re.fullmatch(r"(`{3,}|~{3,})(?:markdown|md)?\s*", lines[0], re.I):
        fence = re.match(r"[`~]+", lines[0])[0]
        if lines[-1].strip() == fence:
            lines = lines[1:-1]
    sections = {}
    current = None
    field = None
    field_depth = 0
    fence = None
    metadata = False
    in_global = False
    for line in lines:
        if metadata:
            if line.strip() == "-->":
                metadata, field = False, None
            else:
                sections[current][field].append(line)
            continue
        marker = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line)
        if fence:
            if not in_global:
                sections[current][field].append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker and in_global:
            fence = marker[1]
            continue
        if marker and current and field and field not in (*TABLES, *INTERNAL_FIELDS):
            fence = marker[1]
            sections[current][field].append(line)
            continue
        internal = re.fullmatch(r"<!-- frontend-design: (Imports|Exports|Input Fingerprint)", line.strip())
        if internal and current:
            field = internal[1]
            if field in sections[current]:
                raise ValueError(f"前端实施设计字段重复：{current[1]} / {field}。")
            sections[current][field] = []
            metadata = True
            continue
        title = _heading(line)
        depth = len(line.lstrip()) - len(line.lstrip().lstrip("#"))
        # 固定三级字段下的四级及更深标题只是正文，即使名称与平台字段相同。
        if (current and field and field not in (*TABLES, *INTERNAL_FIELDS) and field_depth == 3 and depth > 3
                and not any(name in sections[current] for name in ("Imports", "Exports"))):
            sections[current][field].append(line)
            continue
        identity = _section(title) if title else None
        if identity:
            if identity in sections:
                raise ValueError(f"前端实施设计章节重复：{identity[1]}。")
            current, field = identity, None
            in_global = False
            sections[current] = {}
            continue
        if title and _label(title) in {"globaldesign", "全局设计", "公共设计"}:
            current, field = None, None
            in_global = True
            continue
        if in_global:
            # 分组导语不参与冻结契约，分组下的结构化模块仍由正常章节入口解析。
            if internal or (title and _field(title)):
                raise ValueError("前端实施设计字段必须归属页面或公共模块。")
            continue
        if title and _field(title) and current:
            field = _field(title)
            field_depth = depth
            if field in sections[current]:
                raise ValueError(f"前端实施设计字段重复：{current[1]} / {field}。")
            if field not in (*FIELDS[current[0]], *INTERNAL_FIELDS):
                raise ValueError(f"前端实施设计字段不适用：{current[1]} / {field}。")
            sections[current][field] = []
        elif current and field:
            sections[current][field].append(line)
        elif current and line.strip():
            raise ValueError(f"前端实施设计存在无法归属的内容：{current[1]}。")
        elif line.strip() and not title and not _empty(line):
            raise ValueError("前端实施设计存在无法归属的内容。")
    if metadata:
        raise ValueError("前端实施设计内部元数据未闭合。")
    if not sections:
        raise ValueError("前端实施设计缺少可识别的页面或公共模块身份。")
    result = {}
    for identity, values in sections.items():
        fields = {name: "\n".join(values.get(name, [])).strip() for name in FIELDS[identity[0]]}
        fields.update({name: "\n".join(values[name]).strip() for name in INTERNAL_FIELDS if name in values})
        result[identity] = {name: normalize_table(value, name) if name in TABLES else value
                            for name, value in fields.items()}
    return result


def render_sections(sections):
    """用固定模板补齐标题、字段及表头；空表固定写 none。"""
    blocks = [HEADER, "## Global Design"]
    if not any(kind == "Shared Module" for kind, _ in sections):
        blocks.append("none")
    for (kind, identity), fields in sorted(sections.items(), key=lambda item: (item[0][0] != "Shared Module", item[0][1])):
        blocks.append(f"## {kind}: {identity}")
        for name in FIELDS[kind]:
            value = fields.get(name, "")
            if name in TABLES:
                value = normalize_table(value, name)
                if value != "none":
                    columns = TABLES[name]
                    value = "| " + " | ".join(columns) + " |\n| " + " | ".join("---" for _ in columns) + " |\n" + value
            blocks.append(f"### {name}\n{value or 'none'}")
        # 兼容旧设计的精确约束及平台指纹，不在 Markdown 展示中形成章节。
        for name in INTERNAL_FIELDS:
            if name in fields:
                value = normalize_table(fields[name], name) if name in TABLES else fields[name]
                if "<!--" in value or "-->" in value:
                    raise ValueError(f"前端实施设计内部元数据无效：{name}。")
                blocks.append(f"<!-- frontend-design: {name}\n{value}\n-->")
    return "\n\n".join(blocks) + "\n"

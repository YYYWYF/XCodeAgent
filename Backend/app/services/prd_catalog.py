"""仅供模型首稿使用的对象目录。保留显式标识，名称只能解析到唯一对象。"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from app.services.prd_inline import CODE, ID, empty_marker, identified_text, marker_label


def ending(row: str) -> str:
    """保留源行自己的换行符，包括文件末尾没有换行的情况。"""
    return row[len(row.rstrip("\r\n")):]


def unique(mapping: dict[str, str], value: str) -> str:
    """反引号明确指 ID，裸名称与其他对象的 ID 冲突时拒绝猜测。"""
    value = value.strip()
    if re.fullmatch(rf"`{ID}`", value):
        return value[1:-1] if value[1:-1] in mapping else ""
    keys = [key for key, label in mapping.items() if value == key or value == label]
    return keys[0] if len(keys) == 1 else ""


@dataclass
class Catalog:
    """首稿的局部符号表。分配前预留全篇已有 ID，前向引用也不能被新 ID 意外占用。"""

    reserved: set[str]
    modules: dict[str, str] = field(default_factory=dict)
    features: dict[str, str] = field(default_factory=dict)
    pages: dict[str, str] = field(default_factory=dict)
    roles: dict[str, str] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)

    def allocate(self, kind: str) -> str:
        """按文档顺序分配短 ID，已输出的正式文档再次处理时无需重新编号。"""
        while True:
            self.counts[kind] += 1
            key = f"{kind}_{self.counts[kind]}"
            if key not in self.reserved:
                self.reserved.add(key)
                return key


def _definition(line: str, prefix: str, kind: str, catalog: Catalog, names: dict[str, str]) -> str:
    """模块、功能、页面声明可只有中文名称。显式的损坏 ID 保留给诊断。"""
    value = line[len(prefix):].strip()
    ref = identified_text(value)
    if ref and ref[2]:
        key, name = ref[1:]
    elif re.match(r"^[\u3400-\u9fff]", value) and "`" not in value:
        name, key = value, catalog.allocate(kind)
        line = f"{prefix}`{key}` {name}" + ending(line)
    else:
        return line
    names[key] = name if key not in names else ""
    return line


def _participants(lines: list[str], rows: list[int], catalog: Catalog, generic: bool) -> None:
    """角色 ID 原样保留。仅无授权、确有用户操作且原文明示无角色区分时可提取通用用户。"""
    for n in rows:
        row = lines[n]
        value = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", row.strip())
        if generic and len(rows) == 1 and re.fullmatch(r"无(?:[：:，,]\s*未指定业务角色)?[。.]?", value):
            value = "`user` 用户：使用应用"
            lines[n] = "- " + value + ending(row)
        elif re.match(r"^- (?:参与者|角色) [\u3400-\u9fff]", row) and "`" not in value:
            value = f"`{catalog.allocate('role')}` " + value.split(" ", 1)[1]
            lines[n] = "- " + value + ending(row)
        role = identified_text(value)
        if role and role[2]:
            key, name = role[1], re.split(r"[：:\s]", role[2], maxsplit=1)[0]
            catalog.roles[key] = name if key not in catalog.roles else ""


def _entry(row: str, prefix: str, kind: str, catalog: Catalog) -> str:
    """给显式简写的验收、信息和步骤补 ID，不将普通业务清单当作验收。"""
    value = row[len(prefix):].strip()
    if not value or value.startswith(("`", "**")) or identified_text(value):
        return row
    return f"{prefix}`{catalog.allocate(kind)}` {value}" + ending(row)


def _simple_acceptance(lines: list[str], rows: list[int], catalog: Catalog) -> None:
    """单句只读或导航功能可逐字复用已声明的可观察结果。多段、写入、条件或占位说明绝不代填。"""
    block = []
    for n in [*rows, -1]:
        if n >= 0 and not lines[n].startswith("#"):
            block.append(n)
            continue
        if len(block) == 2:
            header, body = block
            text = lines[body].strip()
            if (lines[header].startswith("### 功能 ") and re.fullmatch(
                    r"(?:展示|显示|列出|[\u3400-\u9fff]{1,12}可(?:从[\u3400-\u9fff]+)?进入)[^。？！；：:]{2,80}。", text)
                    and not re.search(r"未指定|待定|待补|无要求|不限|如果|可能|例如|仅供|是否|删除|修改|写入", text)):
                nl = ending(lines[body]) or "\n"
                lines[body] += f"验收项{nl}- `{catalog.allocate('check')}` {text}{nl}"
        block = [n]


def _join_repeated_feature(lines: list[str], rows: list[int]) -> None:
    """同页重列同一功能时，只把单独的动作移回原段，不能跨越其他动作、复用或说明。"""
    first = {}
    for pos, n in enumerate(rows):
        heading = lines[n].strip()
        if heading.startswith("## "):
            first.clear()
        if not heading.startswith("### 功能 `"):
            continue
        if heading not in first:
            first[heading] = pos
            continue
        if pos+1 >= len(rows) or not re.match(r"^- (?:操作|跳转|业务操作|页面跳转) ", lines[rows[pos+1]]):
            continue
        if pos+2 < len(rows) and not lines[rows[pos+2]].startswith("#"):
            continue
        between = rows[first[heading]+1:pos]
        stop = next((i for i, k in enumerate(between) if lines[k].startswith("### ")), len(between))
        if not stop or not all(lines[k].startswith(("- 信息 ", "### 功能 ")) for k in between[stop:]):
            continue
        # 操作和信息各自的原有顺序不变。重复操作仍由严格解析器检出。
        lines[between[stop-1]] += lines[rows[pos+1]]
        lines[n] = lines[rows[pos+1]] = ""


def prepare_catalog(lines: list[str], *, generic: bool) -> Catalog:
    """先收齐定义，再解析页面引用，支持前向跳转及多个页面复用同一功能。"""
    text = "".join(lines)
    catalog = Catalog(set(re.findall(rf"(?<![\w]){ID}(?![\w])", text)))
    groups = defaultdict(list)
    section = ""
    for n, line in enumerate(lines):
        if line.startswith("# "):
            section = marker_label(line[2:])
        elif line.strip():
            groups[section].append(n)
    text_lines = lines.copy()
    # 只归一化首稿简写的顶层标记，缩进的有序步骤不得改变顺序或层级。
    for name in ("功能需求", "跨页验收", "页面规划", "权限要求"):
        for n in groups[name]:
            line = re.sub(r"^(?:[-*+]\s+)?(?:\d+[.)]|[+*])\s+(?=(?:验收|场景|信息|操作|跳转|页面访问|功能操作))", "- ", lines[n])
            if name == "页面规划":
                # 有序的结果项必须紧跟同组操作，跨空行、跳号或无父项时保留原文交给校验。
                effect = re.match(r"^(\d{1,3})[.)]\s+((?:成功后|失败后)[：:].+)", lines[n])
                if effect and n and re.match(rf"^{int(effect[1])-1}[.)]\s+操作 ", text_lines[n-1]):
                    line = "  - " + effect[2] + ending(lines[n])
                # 信息1、操作2、信息 1：属于结构编号。正文里的数字、时刻和阈值原样保留。
                line = re.sub(r"^- (信息|操作|跳转)(?:\d+\s+| *\d+[.：]\s*(?=[\u3400-\u9fff`]))", r"- \1 ", line)
            lines[n] = line
    permissions = groups["权限要求"]
    # 只有应用明确未启用授权且整节没有其他文字时，才视为无授权声明。
    if generic and len(permissions) == 1:
        n = permissions[0]
        if re.fullmatch(r"无明确限制[。.]?", lines[n].strip()):
            lines[n] = "无" + ending(lines[n])
    generic = (generic and len(permissions) == 1 and empty_marker(lines[permissions[0]].strip())
               and any(re.match(r"^(?:\d+[.)、] ?|- )?用户(?:进入|选择|填写|打开|点击|提交|查看|使用)",
                                lines[i].strip()) for i in groups["业务流程"]))
    _participants(lines, groups["业务参与者"], catalog, generic)
    for n in groups["功能需求"]:
        line = lines[n]
        if line.startswith("## 模块 "):
            lines[n] = _definition(line, "## 模块 ", "module", catalog, catalog.modules)
        elif line.startswith("### 功能 "):
            lines[n] = _definition(line, "### 功能 ", "feature", catalog, catalog.features)
        elif (n+1 < len(lines) and re.match(r"^- 验收[：: ]+\S", lines[n+1])
              and (marker := re.fullmatch(r"([^#\s\-].+[。；;])\s*验收项[：:]", line.rstrip()))):
            # 仅在后面紧跟明确的验收条目时拆开行尾标记，保留全部业务正文和原换行。
            nl = ending(line)
            lines[n] = marker[1] + nl + "验收项" + nl
        elif check := re.fullmatch(r"(?:[-*+]|\d+[.)])\s+验收(?:[：: ]+|(?=`))(.+)", line.rstrip()):
            # 简写标记后的整段都是业务内容，开头引用的角色或数值也必须保留。
            lines[n] = f"- `{catalog.allocate('check')}` {check[1]}" + ending(line)
    _simple_acceptance(lines, groups["功能需求"], catalog)
    # 跨页验收整节明确为纯文字列表时，按首稿中已有的顺序编号，绝不改写显式 ID。
    scenes = groups["跨页验收"]
    plain = all(re.match(r"^- [\u3400-\u9fff]", lines[i]) and
                not re.match(r"^- (?:无(?:跨页(?:场景|验收项?))?[。.]*\s*$|场景[：:]?\s*$|暂无|不适用|待定|待补|说明[：:]|示例[：:])", lines[i])
                for i in scenes)
    for n in scenes:
        scene = re.fullmatch(r"(?:[-*+]|\d+[.)])\s+场景(?:[：: ]+|(?=`))(.+)", lines[n].rstrip())
        if plain and not scene:
            scene = re.fullmatch(r"- (.+)", lines[n].rstrip())
        if scene:
            lines[n] = f"- `{catalog.allocate('scenario')}` {scene[1]}" + ending(lines[n])
    # 一行空的“信息”标签下只有一条子项时，保留原文展开，不能吞掉操作和子步骤。
    for n in groups["页面规划"]:
        if lines[n].rstrip() == "- 信息" and n+1 < len(lines):
            sub = re.fullmatch(r"  1\. ([\u3400-\u9fff].*)", lines[n+1].rstrip())
            tail = next((row for row in lines[n+2:] if row.strip()), "")
            if sub and (not tail or tail.startswith(("#", "- "))) and not re.match(
                    r"(?:操作|业务操作|组合操作|跳转|页面跳转|需确认|成功后|失败后)", sub[1]):
                lines[n] = "- 信息 " + sub[1] + ending(lines[n+1])
                lines[n+1] = ""
        line = lines[n]
        if line.startswith("## 页面 "):
            lines[n] = _definition(line, "## 页面 ", "page", catalog, catalog.pages)
        elif line.startswith("### "):
            name = line[4:].strip().removeprefix("功能 ").strip()
            key = unique(catalog.features, name)
            if key and catalog.features[key]:
                lines[n] = f"### 功能 `{key}` {catalog.features[key]}" + ending(line)
        elif line.startswith("- 信息 "):
            lines[n] = _entry(line, "- 信息 ", "info", catalog)
        elif match := re.match(r"^  \d+\. (业务操作|页面跳转) ", line):
            lines[n] = _entry(line, match[0], "step", catalog)
    _join_repeated_feature(lines, groups["页面规划"])
    return catalog

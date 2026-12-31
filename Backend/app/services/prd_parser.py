"""合并需求原稿的确定性解析。正文用于视图，统一索引只记录引用、约束和验收原文。"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from uuid import NAMESPACE_URL, uuid5

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

from app.services.prd_action_results import check_confirmation, check_confirmation_scope
from app.services.prd_format import CHAPTERS, chapter_label, grant_cell, permission_header
from app.services.prd_inline import ARROW, CODE, empty_marker, identified_text, implicit_acceptance, marker_label, navigation
from app.services.prd_repair import PrdFormatError

KINDS = {"业务操作": "business", "页面跳转": "navigation", "组合操作": "sequence"}


@dataclass
class ParsedPrd:
    """将视图所需的原文与索引分开，不持久化展示副本。"""

    summary: str = ""
    flows: list[str] = field(default_factory=list)
    roles: dict = field(default_factory=dict)
    modules: dict = field(default_factory=dict)
    module_notes: dict[str, str] = field(default_factory=dict)
    features: dict = field(default_factory=dict)
    pages: dict = field(default_factory=dict)
    rule_lines: dict = field(default_factory=dict)
    requirements: dict = field(default_factory=dict)
    product: dict = field(default_factory=dict)


def prose(nodes, lines, line):
    """按原文范围保留段落，阻断结构区域里无法归属的标题或列表。"""
    check(nodes and all(n.type == "paragraph" for n in nodes), line, "缺少说明或说明中存在未归属条目")
    return "\n".join(lines[nodes[0].map[0]:nodes[-1].map[1]]).strip()


def empty_section(nodes, *, cross=False):
    """无明确限制或跨页场景时只接受显式的无，避免把截断当作空清单。"""
    if len(nodes) == 1 and nodes[0].type in {"bullet_list", "ordered_list"} and len(nodes[0].children) == 1:
        nodes = nodes[0].children[0].children
    return len(nodes) == 1 and nodes[0].type == "paragraph" and empty_marker(inline(nodes[0]), cross=cross)


def check(condition, line, message, *, format_hint=""):
    """遇到无法解释的结构就停止，禁止用默认值补全文档。"""
    if not condition:
        if format_hint:
            raise PrdFormatError(line, message, format_hint)
        raise ValueError(f"L{line}: {message}")


def inline(node):
    """保留行内 Markdown、数字和标点，不把文本渲染成 HTML。"""
    check(node.children and node.children[0].type == "inline", (node.map or [0])[0]+1, "缺少行内正文")
    return node.children[0].content


def sections(nodes, level):
    """按实际标题层级切分，代码块内的同名文字不当作标题。"""
    points = [i for i, node in enumerate(nodes) if node.type == "heading" and node.tag == level]
    for i, end in zip(points, points[1:] + [len(nodes)]):
        yield nodes[i], nodes[i + 1:end]


def identity(heading, kind):
    """从约定的标题中取稳定标识，显示名称只保留在正文。"""
    fields = identified_text(inline(heading), (kind,))
    check(fields and fields[2], heading.map[0] + 1, f"{kind}标题或标识无效",
          format_hint=f"保持标题层级，标题内容写成 {kind} `原有标识` 名称。" if not fields else "")
    return fields[1], fields[2]


def source_ref(heading, body, lines):
    """定位到本份合并原稿，行号从 1 起，末尾不含空行。"""
    start = heading.map[0] + 1
    check(body, start, "章节为空")
    end = body[-1].map[1]
    while end > start and not lines[end - 1].strip():
        end -= 1
    return f"L{start}-L{end}"


def items(nodes, line):
    """要求结构化区域里的每一项都能归属，避免静默跳过异常列表。"""
    check(nodes, line, "缺少列表")
    for node in nodes:
        check(node.type in {"bullet_list", "ordered_list"}, node.map[0] + 1, "应为列表",
              format_hint="用减号和空格作为列表前缀，标识加反引号。" if node.type == "paragraph" else "")
        for item in node.children:
            check(item.children and item.children[0].type == "paragraph", item.map[0]+1, "空列表项")
            yield item, inline(item.children[0]), item.map[0] + 1


def entries(nodes, line, *, multiline=True):
    """按列表项原样保存验收原文，ID 在各自的所属清单中唯一。"""
    result = []
    for item, text, n in items(nodes, line):
        fields = identified_text(text, multiline=multiline)
        check(fields and fields[2] and len(item.children) == 1, n, "需要明确的 ID 和原文",
              format_hint="列表项写成 - `原有标识` 原文。" if not fields else "")
        _, key, detail = fields
        check(all(e["id"] != key for e in result), n, "同一清单内 ID 重复")
        result.append({"id": key, "text": detail})
    return result


def action(item, labels, page_names, step=False, prior_confirmation=False):
    """只从显式组合操作的有序子列表生成 steps，不根据动词猜顺序。"""
    text, line = inline(item.children[0]), item.map[0] + 1
    # 只认同一顶层业务操作段落的单条确认续行，不吞并其他操作或真正的子步骤。
    head, _, tail = text.partition("\n")
    note = re.fullmatch(r"需确认[：:][ \t]*(\S[^\n]*)", tail) if not step else None
    fields = identified_text(head, ("业务操作",)) if note else identified_text(text, tuple(KINDS))
    check(fields, line, "操作格式无效", format_hint="保留列表前缀，类型后写 `原有标识` 和说明。"
          "页面跳转的目标写成 → `页面标识`。")
    kind, key, description = fields
    if description.endswith("【孺牛联动】"):
        check(not step and kind in {"业务操作", "组合操作"}, line, "孺牛联动标记只能写在顶层业务操作或组合操作末尾")
        labels["runiu"] = True
        description = description.removesuffix("【孺牛联动】").rstrip()
    # 组合操作的含义由有序步骤给出，只有它可以省略展示名称。
    check(kind == "组合操作" or description.strip(), line, "操作缺少说明")
    result = {"stepId" if step else "actionId": key, "type": KINDS[kind]}
    nested = item.children[1:]
    if kind == "组合操作":
        if not step and len(nested) == 1 and nested[0].type == "bullet_list":
            start, end = nested[0].map
            raise PrdFormatError(start + 1, "组合操作缺少有序步骤", "子步骤按原顺序用缩进两格的 1. 2. 有序列表。", end=end)
        check(not step and len(nested) == 1 and nested[0].type == "ordered_list", line, "组合操作缺少有序步骤")
        labels["steps"] = [{} for _ in nested[0].children]
        steps = []
        for child, body in zip(nested[0].children, labels["steps"], strict=True):
            # 后续步骤可描述上一步确认后的结果，不为同一操作重复创建确认要求。
            confirmed = bool((steps and steps[-1].get("requiresConfirmation")) or
                             (not steps and description.startswith("需确认 ")))
            steps.append(action(child, body, page_names, True, confirmed))
        check(len({s["stepId"] for s in steps}) == len(steps) >= 2, line, "步骤不足或重复")
        result["steps"] = steps
    else:
        check(not nested, line, "非组合操作不能有子步骤")
    if kind == "页面跳转":
        result["targetPageId"], description = navigation(description, line, page_names)
        check(step or "成功后" not in description, line, "有先后依赖的跳转请写成组合操作")
    confirmation = re.match(r"(?:需确认|\*\*需确认\*\*)(?:\s*[:：]|\s+|$)|\*\*需确认\s*[:：]\*\*", description)
    if confirmation:
        result["requiresConfirmation"] = True
        description = description[confirmation.end():].strip()
    if note:
        check(not confirmation, line + 1, "重复的确认声明")
        # 明确写出“何时需确认”的完整规则随操作保留，不能只留下确认标记。
        if not re.fullmatch(r".+时(?:需要?|须)(?:二次)?确认(?:[，,；;。].*)?", note[1]):
            check_confirmation_scope(note[1], line + 1)
        result["requiresConfirmation"] = True
        description += "；" + note[1]
    check_confirmation(description, line, explicit=bool(confirmation or note), prior=prior_confirmation)
    check(kind == "组合操作" or description, line, "操作说明不能为空")
    labels["text"] = description
    return result


def page_content(body, feature_modules, page, page_names):
    """提取页面承接关系，区分页面自身的信息、复用信息和动作。"""
    coverage, actions, defined, reused = [], [], set(), set()
    for heading, children in sections(body, "h3"):
        line = heading.map[0] + 1
        fid, _ = identity(heading, "功能")
        check(fid in feature_modules, line, f"未定义功能 {fid}")
        check(all(c["featureId"] != fid for c in coverage), line, "页内功能重复")
        check(children, line, "功能缺少信息或操作")
        row = {"featureId": fid}
        for item, text, n in items(children, line):
            info = identified_text(text, ("信息", "复用信息"))
            if info:
                kind, key, value = info
                check(len(item.children) == 1 and key not in row.get("itemIds", []), n, "信息项层级错误或重复")
                check(kind == "复用信息" or key not in defined, n, "信息项重复定义")
                if kind == "信息":
                    check(value, n, "信息项缺少说明")
                    page["items"][key] = value
                (defined if kind == "信息" else reused).add(key)
                row.setdefault("itemIds", []).append(key)
            else:
                label = {"feature": fid}
                obj = action(item, label, page_names)
                page["actions"][obj["actionId"]] = label
                check(all(a["actionId"] != obj["actionId"] for a in actions), n, "页内操作 ID 重复")
                actions.append(obj)
                row.setdefault("actionIds", []).append(obj["actionId"])
        coverage.append(row)
    check(coverage and reused <= defined, body[0].map[0] + 1, "页面没有承接或复用信息未定义")
    return coverage, actions


def permission_table(nodes):
    """允许权限表前后有说明段落，直接返回原始表格节点以保留规则行号。"""
    table = None
    for node in nodes:
        line = node.map[0] + 1
        if node.type == "table":
            check(table is None, line, "存在多张权限表，请将所有权限规则写在同一张表内")
            table = node
            continue
        check(node.type == "paragraph", line, "权限表外只能写说明段落，请将权限规则写入表内")
        # 空行可能把后续规则断成普通段落，不能把这些行当作说明跳过。
        for number, text in enumerate(inline(node).splitlines(), line):
            check(not empty_marker(text), number, "没有权限限制时请单独写“无”")
            check("|" not in text and not re.search(CODE + r"\s*" + ARROW, text), number, "请将权限规则写入同一张权限表")
    check(table is not None, nodes[0].map[0] + 1, "缺少权限表，没有权限限制时请单独写“无”")
    return table


def permissions(nodes, roles, features, pages, rule_lines, lines):
    """权限必须指向唯一目标，组合操作以顶层 ID 绑定。"""
    if empty_section(nodes):
        return [], {}
    table = permission_table(nodes)
    # Markdown 表格解析器会截掉超出表头的列。权限列只接受 ID 和约定分隔符，先核对原始行。
    for n in range(*table.map):
        cells = lines[n].strip().removeprefix("|").removesuffix("|").split("|")
        check(len(cells) == 3 and all(cell.strip() for cell in cells), n + 1, "权限表应有三个非空列")
    headers = [permission_header(inline(c)) for c in table.children[0].children[0].children]
    columns = ("受控类型", "功能或页面ID", "默认授权角色ID")
    check(set(headers) == set(columns) and len(headers) == len(columns), table.map[0] + 1, "权限表列不匹配")
    check(len(table.children) == 2, table.map[0] + 1, "权限表没有规则")
    rules, targets = [], {}
    for row in table.children[1].children:
        permission_row(row, headers, roles, features, pages, rule_lines, rules, targets)
    return rules, targets


def permission_grants(role_cell, roles, line):
    """授权角色只依赖已声明的参与者，可在页面结构损坏时单独核对。"""
    role_cell = grant_cell(role_cell)
    allowed = [item.strip("`") for item in re.findall(CODE, role_cell)]
    if not re.fullmatch(CODE + r"(?:\s*[,，、]\s*" + CODE + r")*", role_cell):
        check(False, line, "授权列只能填写获授权的角色 ID")
    check(set(allowed) <= roles and len(set(allowed)) == len(allowed), line, "引用未知角色或重复角色")
    return allowed


def permission_row(row, headers, roles, features, pages, rule_lines, rules, targets):
    """单条规则的引用及授权校验可供严格编译与独立诊断共同调用。"""
    columns = ("受控类型", "功能或页面ID", "默认授权角色ID")
    line = row.map[0] + 1
    kind, subject, role_cell = (inline(row.children[headers.index(key)]) for key in columns)
    ref = re.fullmatch(rf"({CODE})(?:\s*{ARROW}\s*({CODE}))?", subject)
    check(ref and kind in {"页面访问", "功能操作", "功能"}, line, "受控类型或对象无效")
    key, binding = ref[1].strip("`"), (ref[2] or "").strip("`")
    page = kind == "页面访问"
    check(key in (pages if page else features) and not (page and binding), line, "权限对象无法定位")
    # 功能只用于查找候选操作。先确定受控目标，显式和省略操作 ID 的写法才能统一判重。
    if page:
        target = {"pageId": key}
        target_id = key
    else:
        matches = [(pid, aid) for pid, p in pages.items() for c in p["coverage"]
                   if c["featureId"] == key for aid in c.get("actionIds", [])
                   if not binding or aid == binding]
        check(len(matches) == 1, line, f"{key} 的权限无法唯一绑定，请明确指定功能 ID → 顶层操作 ID")
        pid, aid = matches[0]
        target = {"pageId": pid, "actionId": aid, "mode": "hidden"}
        target_id = f"{pid}/{aid}"
    scope = "page" if page else "operation"
    rid = str(uuid5(NAMESPACE_URL, f"xcodeagent/prd/{scope}/{target_id}"))
    check(rid not in rule_lines, line, "权限规则重复")
    allowed = permission_grants(role_cell, roles, line)
    rule_lines[rid] = line
    rules.append({"ruleId": rid, "type": scope, "pageId" if page else "featureId": key,
                  "defaultGrantedRoleIds": allowed})
    targets.setdefault("pageRules" if page else "operationRules", []).append({"ruleId": rid, **target})


def feature_body(heading, nodes, lines):
    """在单个功能内验证验收项和正文，诊断时不依赖其它功能成功。"""
    line = heading.map[0] + 1
    # 没有空行时，Markdown 会把单独一行的“验收项”并入前一段，只认段尾的完整标记行。
    markers = []
    for i, node in enumerate(nodes):
        if node.type != "paragraph" and node.tag != "h4":
            continue
        paragraph = [marker_label(part) for part in inline(node).split("\n")]
        if "验收项" in paragraph:
            check(paragraph.index("验收项") == len(paragraph) - 1, node.map[0] + 1, "验收项标记重复或位置错误")
            markers.append(i)
    if markers:
        check(len(markers) == 1, line, "需要唯一的验收项列表")
        end, start = nodes[markers[0]].map[1] - 1, markers[0] + 1
    else:
        # 只有纯段落说明和唯一尾列表时才允许缺省标记，不能将其他清单或损坏的标记吞入说明。
        check(implicit_acceptance(nodes), line, "需要唯一的验收项列表")
        end, start = nodes[-1].map[0], len(nodes) - 1
    description = "\n".join(lines[heading.map[1]:end]).strip()
    check(description, line, "功能说明不能为空")
    return description, entries(nodes[start:], line)


def parse_prd(text: str) -> ParsedPrd:
    """从一级章节、二级模块或页面、三级功能提取正文及原始行号。"""
    lines = text.splitlines()
    tree = SyntaxTreeNode(MarkdownIt().enable("table").parse(text.removeprefix("\ufeff")))
    nodes = tree.children
    doc = ParsedPrd()
    check(nodes and nodes[0].tag == "h1", 1, "需求正文应以一级标题“# 产品概述”开头")
    groups = {}
    expected = CHAPTERS
    for heading, body in sections(nodes, "h1"):
        title = chapter_label(inline(heading))
        check(title in expected, heading.map[0] + 1, f"需求文档包含未约定的一级标题“{title}”")
        check(title not in groups, heading.map[0] + 1, f"一级标题“{title}”重复")
        if title in {"功能需求", "页面规划"}:
            check(body and body[0].type == "heading" and body[0].tag == "h2",
                  heading.map[0] + 1, "首个模块或页面必须使用二级标题")
            for child in body:
                if child.type == "heading":
                    marker = title == "功能需求" and child.tag == "h4" and marker_label(inline(child)) == "验收项"
                    check(child.tag in {"h2", "h3"} or marker, child.map[0] + 1, "标题层级不正确")
        groups[title] = body
    check(set(groups) == expected, 1, f"缺少一级标题 {sorted(expected - set(groups))}")
    for name, body in groups.items():
        check(body, 1, f"{name} 不能为空")
        if name not in {"功能需求", "页面规划"}:
            check(all(n.type != "heading" for n in body), body[0].map[0]+1, f"{name} 中出现错误层级的标题")
    doc.summary = "\n".join(lines[groups["产品概述"][0].map[0]:groups["产品概述"][-1].map[1]]).strip()
    for node in groups["业务流程"]:
        parts = node.children if node.type in {"ordered_list", "bullet_list"} else [node]
        for child in parts:
            value = "\n".join(lines[child.map[0]:child.map[1]]).strip()
            doc.flows.append(re.sub(r"^(?:\d+[.)]|[-+*])\s+", "", value))
    people = entries(groups["业务参与者"], 1, multiline=False)
    doc.roles = {r["id"]: r["text"] for r in people}
    req = {"roles": [{"id": r["id"]} for r in people], "modules": [], "features": [], "pages": []}
    feature_modules, pages = {}, {}
    for module, body in sections(groups["功能需求"], "h2"):
        mid, module_name = identity(module, "模块")
        check({"id": mid} not in req["modules"], module.map[0] + 1, "模块重复")
        first = next((i for i, node in enumerate(body) if node.tag == "h3"), len(body))
        if first:
            doc.module_notes[mid] = prose(body[:first], lines, module.map[0]+1)
        doc.modules[mid] = module_name
        req["modules"].append({"id": mid})
        for heading, nodes in sections(body, "h3"):
            description, acceptance = feature_body(heading, nodes, lines)
            fid, feature_name = identity(heading, "功能")
            check(fid not in feature_modules, heading.map[0]+1, "功能 ID 重复")
            feature_modules[fid] = mid
            doc.features[fid] = (feature_name, description)
            req["features"].append({"id": fid, "moduleId": mid, "sourceRef": source_ref(heading, nodes, lines),
                                    "acceptance": acceptance})
        check(mid in feature_modules.values(), module.map[0] + 1, "空模块")
    # 先收集所有页面，支持向后引用，同时把目标错误定位到具体操作或组合步骤。
    page_sections = [(identity(h, "页面"), h, body) for h, body in sections(groups["页面规划"], "h2")]
    page_names = {pid: name for (pid, name), _, _ in page_sections}
    for (pid, page_name), heading, body in page_sections:
        line = heading.map[0] + 1
        check(pid not in pages and body, line, "页面重复或为空")
        first = next((i for i, n in enumerate(body) if n.tag == "h3"), len(body))
        goal = re.sub(r"^(?:(?:页面目标|\*\*页面目标\*\*)\s*[:：]|\*\*页面目标\s*[:：]\*\*)",
                      "", prose(body[:first], lines, line)).strip()
        check(goal, line, "页面目标不能为空")
        doc.pages[pid] = {"name": page_name, "goal": goal, "items": {}, "actions": {}}
        coverage, actions = page_content(body, feature_modules, doc.pages[pid], page_names)
        # 页面沿用一个主模块供菜单等下游分组。其余功能通过覆盖关系保留各自的模块归属。
        primary_module = feature_modules[coverage[0]["featureId"]]
        req["pages"].append({"pageId": pid, "moduleId": primary_module, "path": "/" + pid.replace("_", "-")})
        pages[pid] = {"pageId": pid, "sourceRef": source_ref(heading, body, lines),
                      "actions": actions, "coverage": coverage}
    covered = {c["featureId"] for p in pages.values() for c in p["coverage"]}
    check(pages and covered == set(feature_modules), 1, f"未承接功能 {sorted(set(feature_modules) - covered)}")
    req["permissionRules"], targets = permissions(
        groups["权限要求"], {r["id"] for r in people}, feature_modules, pages, doc.rule_lines, lines)
    for field_name in ("pageRules", "operationRules"):
        targets.setdefault(field_name, [])
    plan = {"pages": list(pages.values()), "authorizationTargets": targets,
            "productAcceptance": [] if empty_section(groups["跨页验收"], cross=True) else entries(groups["跨页验收"], len(lines))}
    doc.requirements, doc.product = req, plan
    return doc

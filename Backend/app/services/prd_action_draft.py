"""将模型明确表达的操作结果展开到正式操作结构，不从普通描述猜测业务分支。"""

import re

from app.services.prd_action_results import (
    NEGATIVE_CONFIRM, check_confirmation_scope, confirmation_note, destination, local_feedback, unresolved_navigation,
)
from app.services.prd_catalog import Catalog, ending, unique
from app.services.prd_inline import ARROW, CODE, identified_text, marker_label
from app.services.prd_page_repair import coverage_evidence, missing_features

TOP = re.compile(rf"^- (业务操作|组合操作|页面跳转) ({CODE}) (.+)")
NAV = re.compile(rf"^- 页面跳转 ({CODE}) (.+?)\s*{ARROW}\s*({CODE})\s*$")
CHILD = re.compile(r"^ {2,4}- (成功后|失败后|需确认|需要?二次确认)(?:[：:]\s*(.+))?$")
NO_CONFIRM = re.compile(r"^ {2,4}- (" + NEGATIVE_CONFIRM.pattern + r"[。.]?)$")


def _expand(lines: list[str], n: int, catalog: Catalog) -> None:
    """明确的保存与跳转生成两个有序步骤，失败结果保留在业务步骤，确认作用于整个操作。"""
    head = re.fullmatch(r"- (操作|跳转|业务操作|页面跳转|组合操作) (.+)", lines[n].rstrip())
    if not head:
        return
    kind, value = head.groups()
    value = value.strip()
    ref = identified_text(value)
    if ref:
        _, key, detail = ref
    elif value.startswith(("`", "**")) or re.match(r"^[a-z][a-zA-Z0-9_-]*(?=\s|[:：]|$)", value):
        return
    else:
        key, detail = catalog.allocate("act"), value
    tail = ending(lines[n])
    if kind in {"页面跳转", "跳转"}:
        target = destination(detail, catalog)
        if kind == "跳转" or not ref or target != detail:
            lines[n] = f"- 页面跳转 `{key}` {target}" + tail
        return
    if kind == "组合操作":
        if not ref:
            lines[n] = f"- 组合操作 `{key}` {detail}" + tail
        return
    options = {}
    j = n+1
    while j < len(lines):
        row = lines[j].rstrip()
        if negative := NO_CONFIRM.fullmatch(row):
            if "无需确认" in options:
                return
            options["无需确认"] = negative[1]
            j += 1
            continue
        if not (child := CHILD.fullmatch(row)):
            break
        label = re.sub("需要?二次确认", "需确认", child[1])
        if label in options or (label != "需确认" and not child[2]):
            return
        options[label] = confirmation_note(child[2], j+1) if label == "需确认" and child[2] else child[2]
        j += 1
    # 单独的必填声明是当前动作的文字约束，不能把它误当组合步骤或另一个操作。
    if kind == "操作" and not options and j < len(lines) and not re.search(ARROW, detail):
        required = re.fullmatch(r"  - ([\u3400-\u9fff]{1,18}必填[。.]?)", lines[j].rstrip())
        if (required and not re.search("授权|权限|确认|操作|跳转|成功|失败", required[1])
                and (j+1 == len(lines) or not lines[j+1].startswith((" ", "\t")))):
            detail += "；" + required[1]
            j += 1
    if kind == "操作" and not options and j == n+1 and not re.search(ARROW, detail):
        # 只有描述整句为“进入唯一页面”时才是纯跳转，保留操作名以供权限和重复入口核对。
        title, sep, effect = detail.partition("：")
        if sep and not re.search(r"需确认|提交|保存|删除|校验|成功|失败|取消", title):
            target = destination(effect, catalog)
            if target != effect and not re.search(ARROW, effect):
                lines[n] = f"- 页面跳转 `{key}` {title}：{target}" + tail
                return
    if kind == "操作" and not options and re.search(ARROW, detail) and not local_feedback(detail):
        arrow_match = re.fullmatch(rf"(.+?)\s*{ARROW}\s*(.+)", detail)
        rhs = arrow_match[2].strip() if arrow_match else ""
        # 仅当箭头右侧是反引号 ID 或已规划页面名称时视作页面跳转；
        # 模型在普通业务操作说明中用 `→` 连接触发与结果时，转为中文逗号避免误判为残缺跳转。
        is_page_target = bool(rhs and (re.fullmatch(CODE, rhs) or unique(catalog.pages, rhs)))
        if is_page_target:
            if re.search(r"(?:进入|返回|打开|前往|查看|跳转)", detail) and not re.search(
                    r"提交|保存|删除|修改|审核|校验|成功|失败|取消", detail):
                lines[n] = f"- 页面跳转 `{key}` " + destination(detail, catalog) + tail
            # 含副作用但未声明跳转条件的简写保留给校验，禁止丢掉目标。
            return
        if "`" in rhs or re.search(r"跳转|进入|前往|返回", detail):
            return
        detail = re.sub(rf"\s*{ARROW}\s*", "，", detail)
    if not options and kind == "业务操作" and ref:
        # 只转换明确的纯跳转，避免将执行保存或变更状态的业务操作降为导航。
        if (not re.search(r"提交|保存|删除|修改|并|审核|校验|确认", detail)
                and re.fullmatch(rf"(?:进入|返回|打开|前往)[\u3400-\u9fff]+(?:：(?:打开|进入|前往)[\u3400-\u9fff]+)?\s*{ARROW}\s*{CODE}", detail)):
            lines[n] = lines[n].replace("- 业务操作 ", "- 页面跳转 ", 1)
        return
    if not detail or (options and j < len(lines) and lines[j].startswith((" ", "\t"))):
        return
    # 联动标记属于顶层动作。先分离标记，再按普通业务操作吸收明确的成功、失败和确认说明。
    marker = "【孺牛联动】"
    if detail.count(marker) > 1:
        return
    runiu = f" {marker}" if marker in detail else ""
    detail = detail.replace(marker, "").strip()
    if note := options.get("需确认"):
        # 将确认弹窗的说明放回动作主行，失败和成功仍由原有步骤编译逻辑处理。
        detail = detail[:-1] + note + detail[-1] if detail.endswith(("。", ".")) else detail + note
    # “操作名：二次确认后执行”是明确前置条件，句中的条件、否定或后置提示不能强制提升。
    positive = re.match(r"^(?:[^，。：:；]{1,24}[：:]\s*)?(?:用户)?(?:二次确认后|弹出二次确认[，,；;]确认后|(?:需要?)?确认后(?:执行|将|进行|提交|完成))", detail)
    if not positive and "确认后" in detail:
        before_confirm = detail.split("确认后", 1)[0]
        if (not re.search(r"不|无|免|仅|当|如|若|条件|可能|取消|失败|需确认", before_confirm)
                and re.search(r"(?:打开|进入)[^，。；]{0,24}弹窗[，,；;]\s*$", before_confirm)):
            positive = True
    if not positive and not re.search(r"不|无|免|仅|当|如|若|条件|可能|取消|失败|需确认", detail):
        positive = re.fullmatch(r"[^，。：:；]{1,24}[：:]\s*发起[\u3400-\u9fff]{1,20}并进行(?:二次)?确认[。.]?", detail)
    if not positive:
        positive = re.fullmatch(r"[^，。：:；]{1,24}[：:]\s*(?:需要?|须)(?:二次)?确认[。.]?", detail)
    if positive and re.search(r"[：:]", detail):
        check_confirmation_scope(re.split(r"[：:]", detail, maxsplit=1)[0], n+1)
    needs = "需确认 " if "需确认" in options or detail.startswith("需确认 ") or positive else ""
    detail = detail.removeprefix("需确认 ")
    if not detail:
        return
    if "无需确认" in options:
        detail += ("" if detail.endswith(("。", "；")) else "；") + options["无需确认"]
    effect = detail
    if "失败后" in options:
        effect += ("" if effect.endswith(("。", "，", "；")) else "，") + "失败后" + options["失败后"]
    success = options.get("成功后")
    if success:
        # 明确的状态值变化不能因状态值和某页同名而变成页面跳转。
        feedback = local_feedback(success)
        target = success if feedback and re.search(ARROW, success) else destination(success, catalog)
        local = feedback and target == success
        if not local and re.search(ARROW, target):
            if needs:
                # 顶层保留完整条件及确认标记，首个业务步骤不重复要求确认。
                effect = re.sub(r"(^|[：:])(?:用户)?(?:弹出二次确认[，,；;])?(?:需要?)?(?:二次)?确认后", r"\1", effect, count=1)
                effect = re.sub(r"^([^，。：:；]{1,24})[：:]\s*(?:需要?|须)(?:二次)?确认(?=[，。；]|$)", r"\1", effect)
                # 顶层已明确二次确认，首步仍保留执行角色，避免重复标记。
                effect = re.sub(r"([：:])([\u3400-\u9fff]{1,10}员)确认后(?=提交|执行|批准|完成)", r"\1\2", effect, count=1)
                if positive and re.search(r"并进行(?:二次)?确认[。.]?$", detail):
                    effect = re.sub(r"并进行(?:二次)?确认", "", detail, count=1) + effect[len(detail):]
                if success.startswith("刷新"):
                    effect = re.sub(r"并在(?:用户)?(?:二次)?确认后(?=刷新)", "并", effect, count=1)
            rows = [f"- 组合操作 `{key}` {needs}{detail}{runiu}",
                    f"  1. 业务操作 `{catalog.allocate('step')}` {effect}",
                    f"  2. 页面跳转 `{catalog.allocate('step')}` 成功后{target}"]
            lines[n:j] = [(tail or "\n").join(rows) + ending(lines[j-1])]
            return
        if not local and unresolved_navigation(success):
            return
        effect += ("" if effect.endswith(("。", "，", "；")) else "，") + "成功后" + success
    lines[n:j] = [f"- 业务操作 `{key}` {needs}{effect}{runiu}" + ending(lines[j-1])]


def _deduplicate(lines: list[str], indexes: list[int]) -> None:
    """仅消除同一页指向同一目标的冗余导航。两个入口包含不同条件时保留原有诊断。"""
    seen = {}
    for n in indexes:
        nav = NAV.fullmatch(lines[n].rstrip())
        if not nav or re.search(r"需确认|成功|失败|仅|如果|当|取消|不|禁止|并|必须|需|[0-9]", nav[2]):
            continue
        key = nav[1], nav[3]
        if key in seen:
            prior, label = seen[key]
            same_target = nav[2].partition("：")[2].rstrip("。.") == label.rstrip("。.")
            if label == nav[2] or same_target or re.fullmatch(re.escape(label) + r"：(?:进入|打开|前往)[\u3400-\u9fff]+", nav[2]):
                lines[prior] = ""
            elif re.fullmatch(re.escape(nav[2]) + r"：(?:进入|打开|前往)[\u3400-\u9fff]+", label):
                lines[n] = ""
                continue
        seen[key] = (n, nav[2])


def _exact_chain(lines: list[str], start: int, choices: list[tuple[int, str]], bound: set[str]) -> bool:
    """多个动作连续漏标题时，只接受每个动作与未承接功能一一对应的完整后缀。"""
    options = dict(choices)
    for i in range(start, len(lines)):
        if lines[i].startswith("#"):
            break
        if not lines[i].startswith("- "):
            continue
        key = options.get(i)
        action = TOP.match(lines[i])
        if (not key or key in bound or not action or action[2].strip("`") != key
                or sum(fid == key for _, fid in choices) != 1):
            return False
    return True


def _coverage(lines: list[str], catalog: Catalog) -> None:
    """只补唯一未承接功能对应的独立末尾操作，禁止复制操作或让原功能失去全部承接。"""
    bound, candidates = set(), []
    section, owner, items = "", "", 0
    for n, line in enumerate(lines):
        if line.startswith("# "):
            section = marker_label(line[2:])
        if section != "页面规划":
            continue
        if line.startswith("##"):
            ref = identified_text(line[4:].strip(), ("功能",)) if line.startswith("### ") else None
            owner, items = ref[1] if ref else "", 0
            bound.add(owner)
        elif owner and line.startswith("- "):
            match = TOP.match(line)
            if items and match and match[1] != "页面跳转":
                detail = match[3].removeprefix("需确认 ")
                # 多个相邻动作必须同时命中功能 ID 和完整名称，不能只靠 ID 推测归属。
                direct = match[2].strip("`")
                name = catalog.features.get(direct, "")
                if name and detail.startswith("确认" + name + "："):
                    detail = detail.removeprefix("确认")
                names = [key for key, name in catalog.features.items() if name and len(name) >= 2 and
                         re.fullmatch(re.escape(name) + r"(?:信息)?(?:[：:，,。、及].*)?", detail)]
                if len(names) == 1:
                    candidates.append((n, names[0]))
            items += 1
    for n, key in candidates:
        if key in bound or sum(fid == key for _, fid in candidates) != 1:
            continue
        following = next((i for i in range(n+1, len(lines)) if lines[i].startswith(("#", "- "))), None)
        if following is not None and lines[following].startswith("- "):
            # 当前与后续动作必须都能独立绑定，且此段前面已有展示信息。
            if not _exact_chain(lines, n, candidates, bound):
                continue
        newline = ending(lines[n]) or "\n"
        lines[n] = f"### 功能 `{key}` {catalog.features[key]}" + newline + lines[n]


def _shared_state(lines: list[str], catalog: Catalog) -> None:
    """独立的状态流转功能仅复用唯一实际显示且被多项操作更新的状态，不新建动作和授权。"""
    bound, pages = set(), []
    section = ""
    for n, line in enumerate(lines):
        if line.startswith("# "):
            section = marker_label(line[2:])
        if section != "页面规划":
            continue
        if line.startswith("## 页面 "):
            pages.append([])
        elif pages:
            pages[-1].append(n)
            if line.startswith("### "):
                link = identified_text(line[4:].strip(), ("功能",))
                if link:
                    bound.add(link[1])
    unbound = set(catalog.features) - bound
    if len(unbound) != 1:
        return
    key = next(iter(unbound))
    name = catalog.features[key]
    state = re.fullmatch(r"(.{1,20}状态)(?:流转|变更|转换)", name)
    if not state:
        return
    matches = []
    for page in pages:
        actions, info = set(), []
        for n in page:
            item = identified_text(lines[n].removeprefix("- ").strip(), ("信息",))
            if item and (state[1] in item[2] or "当前状态" in item[2]):
                info.append(item[1])
            op = TOP.match(lines[n])
            if not op or op[1] == "页面跳转" or re.search(r"不能|不得|禁止|无需|失败|如果|未进入", op[3]):
                continue
            # “工单进入已派单状态”与“更新工单状态”都明确了对象和状态变化。
            entity = re.escape(state[1][:-2])
            if (re.search(r"(?:更新|变更|改变)" + re.escape(state[1]), op[3])
                    or re.search(r"将[\u3400-\u9fff]{1,12}状态" + entity + r"[\u3400-\u9fff]{1,8}为[\u3400-\u9fff]{1,12}状态", op[3])
                    or re.search(entity + r"[^，。；]{0,12}进入[\u3400-\u9fff]{1,12}状态", op[3])):
                actions.add(op[2])
        if len(actions) >= 2 and len(info) == 1:
            matches.append((page[-1], info[0]))
    if len(matches) == 1:
        n, item_id = matches[0]
        nl = ending(lines[n]) or "\n"
        lines[n] += f"### 功能 `{key}` {name}{nl}- 复用信息 `{item_id}`{nl}"


def _page_scoped(lines: list[str]) -> bool:
    """若每条权限只引用显式页面、操作 ID，补功能标题不会改变授权资源键和获权角色。"""
    in_rules = False
    found = False
    for line in lines:
        if line.startswith("# "):
            in_rules = marker_label(line[2:]) == "权限要求"
        elif in_rules and line.strip():
            if not re.fullmatch(rf"[-*+] (?:页面访问 {CODE}|操作 {CODE}\s*{ARROW}\s*{CODE})[:：]\s*[^|]+", line.strip()):
                return False
            found = True
    return found


def _attach_results(lines: list[str], catalog: Catalog) -> None:
    """同一页面的操作被写到相邻功能下时，只按唯一同名功能和完整的结果对恢复归属。"""
    page, owner, positions = "", "", []
    for n, row in enumerate(lines):
        if row.startswith(("# ", "## ")):
            page, owner, positions = row.startswith("## 页面 "), "", []
        elif page and row.startswith("### "):
            ref = identified_text(row[4:].strip(), ("功能",))
            owner = ref[2] if ref else ""
        elif page and row.startswith("- 操作 "):
            positions.append(n)
        elif (owner and row.startswith("- 成功后：") and n+1 < len(lines) and lines[n+1].startswith("- 失败后：")
              and list(catalog.features.values()).count(owner) == 1):
            matches = [i for i in positions if re.match(rf"^- 操作 {CODE} {re.escape(owner)}[：:]", lines[i])]
            if len(matches) != 1:
                continue
            action = matches[0]
            between = [r for r in lines[action+1:n] if r.strip()]
            # 允许跨过纯展示段，但不能跨过另一项操作、引用或改变原有动作顺序。
            if any(not r.startswith(("### 功能 ", "- 信息 ")) for r in between):
                continue
            if any(r.startswith("### ") for r in between):
                previous = next((r for r in reversed(lines[:action]) if r.strip()), "")
                if not previous.startswith("- 信息 "):
                    continue
            action_line, lines[action] = lines[action], ""
            lines[n] = action_line + "  " + row
            lines[n+1] = "  " + lines[n+1]


def expand_actions(lines: list[str], catalog: Catalog) -> list[str]:
    """先展开声明，再按页面核对。修订、手动编辑、授权不明确的已有动作不在此处重排。"""
    if _page_scoped(lines) or re.search(r"(?m)^# 权限要求\s+无[。.]?\s*(?:^# |\Z)", "".join(lines)):
        _attach_results(lines, catalog)
        lines = "".join(lines).splitlines(keepends=True)
    section = ""
    positions = []
    for n, line in enumerate(lines):
        if line.startswith("# "):
            section = marker_label(line[2:])
        elif section == "页面规划":
            if line.startswith("- "):
                positions.append(n)
    # 先按文档顺序分配，删除的子行用偏移量抵消。
    offset = 0
    for index in positions:
        before = len(lines)
        _expand(lines, index-offset, catalog)
        offset += before-len(lines)
    lines = "".join(lines).splitlines(keepends=True)
    unrestricted = re.search(r"(?m)^# 权限要求\s+无[。.]?\s*(?:^# |\Z)", "".join(lines))
    if unrestricted:
        boundaries = [n for n, row in enumerate(lines) if row.startswith(("# ", "## "))]
        for start, stop in zip(boundaries, boundaries[1:]):
            if lines[start].startswith("## 页面 "):
                _deduplicate(lines, list(range(start+1, stop)))
    if unrestricted or _page_scoped(lines):
        _coverage(lines, catalog)
        lines = "".join(lines).splitlines(keepends=True)
        _shared_state(lines, catalog)
    return "".join(lines).splitlines(keepends=True)


def binding_choices(text: str, issues: list[str]) -> dict[int, set[str]]:
    """只在同页提供原文支持的已有功能标题，不能自动改归属。"""
    missing = missing_features(issues)
    if not missing or not re.search(r"(?m)^# 权限要求\s+无[。.]?\s*(?:^# |\Z)", text):
        return {}
    evidence = coverage_evidence(text, issues)
    lines = text.splitlines()
    section, names, choices = "", {}, {}
    has_item = False
    for n, line in enumerate(lines):
        if line.startswith("# "):
            section = marker_label(line[2:])
        elif section == "功能需求" and line.startswith("### "):
            entry = identified_text(line[4:].strip(), ("功能",))
            if entry:
                names[entry[1]] = entry[2]
        elif section == "页面规划":
            if line.startswith("#"):
                has_item = False
            if line.startswith("- 信息 "):
                has_item = True
            match = TOP.match(line)
            if not has_item or not match or match[1] == "页面跳转":
                continue
            following = next((s for s in lines[n+1:] if s.startswith(("#", "- "))), "")
            if following.startswith("- ") or re.search(r"不允许|不支持|禁止|不能|无需", match[3]):
                continue
            # 动作和功能名称可能不同。若验收明确点名该按钮，交给模型判断，仍保留原页和动作。
            label = match[3].removeprefix("需确认 ").partition("：")[0]
            for key in missing:
                name = names.get(key, "")
                title = f"### 功能 `{key}` {name}"
                named = len(label) >= 2 and any(
                    re.search(rf"(?:点击|单击|选择)“{re.escape(label)}”", value)
                    and not re.search(r"不允许|不支持|禁止|不能|无需", value) for value in evidence.get(title, []))
                # “信息清空”和“清空信息”仅在标识也恰好前后换序时作为候选交给模型。
                parts = key.split("_")
                swapped = (len(parts) > 1 and len(name) >= 4
                           and match[2].strip("`") == "_".join([parts[-1], *parts[:-1]])
                           and label == name[-2:] + name[:-2])
                if len(name) >= 2 and (name in match[3] or swapped or named) and list(names.values()).count(name) == 1:
                    choices.setdefault(n, set()).add(title)
    return choices


def duplicate_proposal(text: str) -> tuple[str, str] | None:
    """只为同页同 ID、同名、同确认条件的两个普通动作构造无损合并候选，供模型判别语义。"""
    lines = text.splitlines(keepends=True)
    if not (_page_scoped(lines) or re.search(r"(?m)^# 权限要求\s+无[。.]?\s*(?:^# |\Z)", text)):
        return None
    page, owner, items = "", "", 0
    seen = {}
    for n, line in enumerate(lines):
        if line.startswith(("# ", "## ")):
            page = line.strip() if line.startswith("## 页面 ") else ""
            owner, items = "", 0
        elif page and line.startswith("### "):
            ref = identified_text(line[4:].strip(), ("功能",))
            owner, items = ref[2] if ref else "", 0
        elif page and owner and line.startswith("- 信息 "):
            items += 1
        elif page and owner and (row := TOP.match(line)) and row[1] == "业务操作":
            detail = row[3].removeprefix("需确认 ")
            title, sep, _ = detail.partition("：")
            if not sep or not title or re.search(r"【孺牛联动】|禁止|不得|只有|除非|仅|不允许|无需|[0-9]", detail):
                continue
            key = (page, row[2], title, row[3].startswith("需确认 "))
            if key in seen and owner == title:
                earlier, previous = seen[key]
                if any(ln.startswith((" ", "\t")) for ln in lines[earlier+1:n] if ln.strip()):
                    continue
                # 只删除重复的结构标记，两个业务描述按原顺序保留，权限和角色行完全不动。
                lines[earlier] = ""
                if previous.removeprefix("需确认 ").rstrip("。") != detail.rstrip("。"):
                    lines[n] = line[:row.start(3)] + previous.rstrip("。") + "。" + detail + ending(line)
                return "".join(lines), f"{page}\n{previous}\n{row[3]}"
            if items:
                seen[key] = n, row[3]
    return None

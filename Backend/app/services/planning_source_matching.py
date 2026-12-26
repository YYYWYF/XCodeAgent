"""技术规划第三步的来源匹配和第四步的契约预览，不提交确认、不执行数据库变更。"""

import re
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from pydantic import Field, TypeAdapter, ValidationError

from app.services.data_sources import public_catalog
from app.services.planning_composition import suggest_rules
from app.services.planning_contracts import preview
from app.services.planning_tables import catalog
from app.services.technical_planning_inputs import (
    InputModel, Resource, RULE_HEADINGS, SourceUnavailable, check_sources, evidence, planning_operation_path,
)
from app.workspace.planning_input_documents import planning_capabilities


@dataclass(frozen=True)
class _Candidate:
    """仅展示业务名称和说明，服务端自行保留完整资源引用。"""

    label: str
    description: str
    ref: dict
    display_name: str = ""


class _Selection(InputModel):
    """资源引用只允许使用当前目录的编号，说明与数据使用规则单独校验。"""

    kind: Literal["table", "join", "external"]
    refs: list[str] = Field(max_length=12)
    reason: str = Field(default="", max_length=500)
    usageRules: str = Field(min_length=1, max_length=2000)


class _CompositionSelection(InputModel):
    """选源阶段只确定编排依赖，完整逻辑由独立的编排调用生成。"""

    kind: Literal["compose"]
    refs: list[str] = Field(max_length=12)
    reason: str = Field(min_length=1, max_length=500)


class _Question(InputModel):
    """候选缺失或有歧义时，保留待用户解决的问题。"""

    question: str = Field(min_length=1, max_length=2000)


_ANSWER = TypeAdapter(_Selection | _CompositionSelection | _Question)


@dataclass(frozen=True)
class _Request:
    """复用单项编排和预览逻辑，批量生成不接收表结构变更。"""

    target: str
    source: dict
    feedback: str
    proposal: None = None
    previous: None = None


def _has_rules(source: dict) -> bool:
    """空模板不算已有的编排规则。"""
    return any(line.strip() and line.strip() not in RULE_HEADINGS for line in source.get("rules", "").splitlines())


def needs_match(source: dict | None) -> bool:
    """仅补全未选择的资源，保留手选表、具体操作和用户已填写的纯计算规则。"""
    if not source:
        return True
    if source["kind"] == "table":
        return not source.get("tables")
    if source["kind"] == "external":
        return not source.get("operationId")
    return not (source.get("tables") or source.get("operations") or _has_rules(source))


def _terms(text: str) -> set[str]:
    """从中文相邻字和英文标识提取检索词，只用于压缩较大的摘要目录。"""
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower()
    return set(re.findall(r"[a-z0-9]+", words)) | set(re.findall(r"(?=([一-鿿]{2}))", words))


def _shortlist(entries: list[_Candidate], name: str, purpose: str, preferred: tuple = ()) -> list[_Candidate]:
    """分开限制表与操作的候选数，避免大量操作挤掉本次编排需要的数据表。"""
    if len(entries) <= 40:
        return entries
    target, context = _terms(name), _terms(purpose)

    def relevance(entry: _Candidate) -> int:
        """接口名与资源名重合时优先，其次考虑说明和需求中的业务词。"""
        terms = _terms(entry.label)
        return 3 * len(target & terms) + len(context & (terms | _terms(entry.description)))

    return sorted(entries, key=lambda entry: (entry.ref in preferred, relevance(entry)), reverse=True)[:40]


def _candidates(workspace: str, data: dict, source: dict, allowed: set[str],
                target: str, purpose: str, preferred: tuple = ()) -> dict[str, _Candidate]:
    """只读索引和已登记的表目录，不遍历外部 API 详情或获取完整数据库结构。"""
    tables, operations = [], []
    sid = source.get("sourceId")
    directory_id = source.get("directoryId")
    include_db = bool(allowed & {"table", "compose"})
    include_api = bool(allowed & {"external", "compose"})
    if include_db and data["builtin"] and (not sid or sid == "application-database"):
        # 模拟表以当前应用实际挂载为准，不依赖创建连接目录时的旧快照。
        _, names = catalog(workspace, "application-database")
        tables.extend(_Candidate(name, (desc or "")[:120], {"sourceId": "application-database", "table": name})
                      for name, desc in names.items())
    if include_api or (include_db and not data["builtin"]):
        for entry in public_catalog(workspace).sources:
            if sid and entry.id != sid:
                continue
            if entry.type == "database":
                if include_db and not data["builtin"] and entry.mode != "builtin":
                    tables.extend(_Candidate(t.table, t.description[:120], {"sourceId": entry.id, "table": t.table})
                                  for t in entry.managed_tables)
                continue
            if not include_api or (data["frontendOnly"] and entry.id != data["backendSourceId"]):
                continue
            if entry.runiu_related_key and (not data["runiu"] or data["frontendOnly"] or "external" not in allowed):
                continue
            if data.get("runiuRequired") and not entry.runiu_related_key:
                continue
            for directory in entry.directories:
                if not directory.id or (directory_id and directory_id != directory.id):
                    continue
                for op in directory.operations:
                    if not op.id:
                        continue
                    # 不投影域名、连接信息、鉴权头、样例及路径中的查询值。
                    path = planning_operation_path(op.path)
                    label = (f"孺牛 API / {op.name[:80]}" if entry.runiu_related_key else
                             f"{entry.name[:48]} / {directory.name[:48]} / {op.name[:80]} · {op.method} {path[:120]}")
                    ref = {"sourceId": entry.id, "directoryId": directory.id, "operationId": op.id}
                    operations.append(_Candidate(label, op.description[:120], ref, f"{entry.name} / {op.name}"))
    return {f"{prefix}{i}": entry for prefix, group in (("T", tables), ("A", operations))
            for i, entry in enumerate(_shortlist(group, target, purpose, preferred), 1)}


def _resolve(answer: _Selection | _CompositionSelection, choices: dict[str, _Candidate], allowed: set[str]) -> dict:
    """严格核对编号与来源类型，外部接口只接受单一操作，编排可组合多项。"""
    refs = answer.refs
    if answer.kind not in allowed or len(set(refs)) != len(refs) or any(key not in choices for key in refs):
        raise ValueError("AI 选择了无效或重复的资源，请重新匹配。")
    tables = [choices[key].ref for key in refs if key.startswith("T")]
    operations = [choices[key].ref for key in refs if key.startswith("A")]
    if len(tables) > 6 or len(operations) > 6:
        raise ValueError("AI 匹配了过多资源，请手动缩小选择范围。")
    if answer.kind == "external":
        if tables or len(operations) != 1:
            raise ValueError("外部 API 来源必须对应一个已登记的接口。")
        return Resource(kind="external", **operations[0]).model_dump()
    # join 仅用于选源决策，后续按同一数据库的多张表绑定，无需业务编排规则。
    if answer.kind in {"table", "join"}:
        if operations or not tables:
            raise ValueError("数据库来源只允许选择已有数据表。")
        if (answer.kind == "join") != (len(tables) > 1):
            raise ValueError("单表操作和多表联查的表数量不符，请重新匹配。")
        return Resource(kind="table", tables=tables).model_dump()
    return Resource(kind="compose", tables=tables, operations=operations).model_dump()


def _resource_copy(message: str, choices: dict[str, _Candidate]) -> str:
    """将用户提示中的候选编号换成资源名称，保留正文中的字段名和补充说明。"""
    def replace_ref(match: re.Match[str]) -> str:
        """只替换本轮候选，去掉紧随编号且与资源名重复的括号。"""
        candidate = choices.get(match["ref"])
        if candidate is None:
            return match[0]
        description = candidate.description.strip()
        name = candidate.display_name or (description if 0 < len(description) <= 24 else candidate.label)
        if match["label"] and match["label"].strip() not in {candidate.label, name, description}:
            return name + match["suffix"]
        return name

    return re.sub(
        r"(?<![A-Za-z0-9_])(?P<ref>[TA][1-9][0-9]*)(?![A-Za-z0-9_])"
        r"(?P<suffix>[ \t]*[（(](?P<label>[^（）()\n]+)[）)])?",
        replace_ref,
        message,
    )


def match_source(workspace: str, data: dict, items: list[dict], source: dict | None, feedback: str,
                 *, previous: dict | None = None) -> dict:
    """让选源 Agent 按编号核对当前接口所需的候选结构。"""
    from app.agents.main.planning_contract_prompt import resource_markdown
    from app.agents.main.planning_source_agent import recommend_source
    from app.agents.main.planning_source_prompt import match_prompt
    from app.services.planning_composition import composition_resources

    kind = (source or {}).get("kind")
    allowed = {"external"} if data["frontendOnly"] else {kind} if kind else {"table", "external", "compose"}
    if data.get("runiuRequired"):
        allowed = {"external"}
    if "table" in allowed:
        allowed.add("join")
    item = items[0]
    # 修订只标注当前目录内可访问的资源，不向模型暴露连接标识或把原方案当作已核实证据。
    preferred = ()
    if previous:
        preferred = (*previous["tables"], *previous["operations"])
        if previous["kind"] == "external":
            preferred = ({key: previous[key] for key in ("sourceId", "directoryId", "operationId")},)
    choices = _candidates(workspace, data, source or {}, allowed, item["name"], item["purpose"] + " " + feedback, preferred)
    if previous:
        refs = [ref for ref, entry in choices.items() if entry.ref in preferred]
        previous_kind = "join" if previous["kind"] == "table" and len(previous["tables"]) > 1 else previous["kind"]
        prior = f"原编排逻辑：{previous['rules']}" if previous_kind == "compose" else f"原数据使用规则：{previous['usageRules']}"
        feedback = (f"当前来源类型：{previous_kind}\n当前可用资源编号：{'、'.join(refs) or '无'}"
                    f"\n{prior}\n用户修改意见：{feedback.strip()}")
    if not choices and "compose" not in allowed:
        missing = ("请先登记当前业务操作需要的孺牛 API。" if data.get("runiuRequired") else
                   "请先配置可用的外部 API。" if allowed == {"external"} else
                   "当前没有可选表，请登记已有表或新建表。")
        return {"source": source, "question": missing}
    rows = [{"编号": key, "类型": "数据表" if key.startswith("T") else "外部 API",
             "资源": entry.label, "说明": entry.description} for key, entry in choices.items()]
    inspected: set[str] = set()
    results: dict[str, str] = {}
    read_lock = Lock()

    def read_source_structure(ref: str) -> str:
        """读取当前候选编号对应的脱敏结构。ref 填 T1 或 A1 一类的编号。"""
        if ref not in choices:
            return "该编号不在本轮候选中，请使用候选目录中的编号。"
        # Agent 可并发调用工具，锁保护单轮预算和缓存，避免重复读取同一结构。
        with read_lock:
            if ref in results:
                return results[ref]
            if len(results) >= 16:
                return "本次最多核对 16 个来源，请依据已读结构推荐或说明缺少的资料。"
            candidate = choices[ref].ref
            resource = (Resource(kind="table", tables=[candidate]) if ref.startswith("T")
                        else Resource(kind="external", **candidate))
            try:
                records = evidence(workspace, {**data, "items": items[:1], "sources": [resource.model_dump()]})
                structure = resource_markdown(composition_resources(records), suggest_names=False)
            except SourceUnavailable as exc:
                structure = str(exc)
            else:
                inspected.add(ref)
            results[ref] = f"候选编号 {ref}\n\n{structure}"
            return results[ref]

    prompt = match_prompt(items, data.get("pages", []), "、".join(sorted(allowed)), rows, feedback)
    raw = recommend_source(prompt, read_source_structure)
    try:
        answer = _ANSWER.validate_json(raw.removeprefix("```json").removeprefix("```").removesuffix("```"))
    except ValidationError:
        raise ValueError("AI 选源结果格式无效，请重新匹配。") from None
    if isinstance(answer, _Question):
        return {"source": source, "question": _resource_copy(answer.question, choices)}
    matched = _resolve(answer, choices, allowed)
    unread = [ref for ref in answer.refs if ref not in inspected]
    if unread:
        labels = _resource_copy("、".join(unread), choices)
        return {"source": source, "question": f"未能核对「{labels}」的结构，请检查来源定义后重新推荐。"}
    # 只有已核对的匹配结果才携带使用规则，候选编号不进入确认清单。
    if isinstance(answer, _Selection):
        matched["usageRules"] = _resource_copy(answer.usageRules, choices)
    return {"source": Resource.model_validate(matched).model_dump(), "reason": _resource_copy(answer.reason, choices)}


def run_item(state: dict, config: dict, target: str, source: dict | None, *,
             match_only: bool, drafts: dict, feedback: str = "") -> dict:
    """逐项复用选源、规则和契约能力，追问留给当前接口，未确认草稿仅参与冲突检查。"""
    data = {**state["technical_planning_inputs"], **planning_capabilities(config)}
    items = [item for item in data["items"] if item["name"] == target]
    if not items:
        raise ValueError("接口清单已变化，请重新选择。")
    from app.services.planning_runiu_mapping import requires_runiu

    data["runiuRequired"] = requires_runiu(state.get("product_plan") or {}, items)
    choice = Resource.model_validate(source).model_dump() if source else None
    if data["frontendOnly"] and not data["backendSourceId"]:
        return {"source": choice, "question": "请先在技术配置中绑定后端接口域。"}
    if data["frontendOnly"] and choice and choice["kind"] != "external":
        return {"source": choice, "question": "纯前端工程只支持绑定域内的外部 API，请重新选择。"}
    reason = ""
    revising = bool(match_only and feedback.strip() and choice)
    previous_rules = choice["rules"] if revising and choice else ""
    requires_match = revising or needs_match(choice)
    if requires_match:
        # 只选类型还没有绑定具体资源，自动选源按工程能力比较所有适用来源。
        result = match_source(state["workspace"], data, items, None, feedback, previous=choice if revising else None)
        if result.get("question"):
            return {**result, "source": choice, "problemKind": "unmatched"}
        choice = result["source"]
        reason = result.get("reason", "")
    if choice["kind"] == "table" and choice["sourceId"]:
        if any(t["sourceId"] != choice["sourceId"] for t in choice["tables"]):
            return {"source": choice, "question": "所选表不属于当前数据库，请重新选择。"}
        choice["sourceId"] = ""
    try:
        check_sources(items[:1], [choice], frontend_only=data["frontendOnly"],
                      backend_source_id=data["backendSourceId"], drafting_rules=True)
        if match_only and not requires_match and (choice["kind"] != "compose" or _has_rules(choice)):
            evidence(state["workspace"], {**data, "items": items[:1], "sources": [choice]})
    except ValueError as exc:
        return {"source": choice, "question": str(exc)}

    # 不把同批预览写入正在审阅的清单。正式结果优先，冲突检查沿用单项契约逻辑。
    data["contracts"] = {**drafts, **data.get("contracts", {})}
    scoped = {**state, "technical_planning_inputs": data}
    request = _Request(target, choice, feedback)
    try:
        if choice["kind"] == "compose" and not _has_rules(choice):
            # 仅在依赖已选定后起草逻辑。修订时旧正文只供参考，不能跳过生成或确认。
            if match_only and state.get("report_composition"):
                state["report_composition"](target)
            rule_request = _Request(target, {**choice, "rules": previous_rules}, feedback)
            result = suggest_rules(scoped, rule_request, config)
            if result.get("question"):
                return {"source": choice, "question": result["question"]}
            choice["rules"] = result["rules"]
        if match_only:
            return {"source": choice, **({"reason": reason} if reason else {})}
        return preview(scoped, request, config)
    except SourceUnavailable as exc:
        return {"source": choice, "question": str(exc)}

"""契约生成前的来源缺口、业务澄清和逐字段推断授权。"""

import re
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, ValidationError, model_validator

from app.services.technical_planning_inputs import InputModel

Answer = Annotated[str, Field(min_length=1, max_length=500)]
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-zA-Z0-9]{0,99}$")]
MARKER = "【推断生成】"


class Gap(InputModel):
    """只有明确列出的业务字段才可由用户授权推断。"""

    requirement: Answer
    reason: Answer
    suggestion: Answer
    fields: list[FieldName] = Field(default_factory=list, max_length=24)


class Question(InputModel):
    """同一业务口径只询问一次，支持单选、多选和自行补充。"""

    question: Answer
    evidence: Answer
    options: list[Answer] = Field(default_factory=list, max_length=8)
    multiple: bool = False


class InventoryImpact(InputModel):
    """变更建议以页面和接口的组合定位，移除页面引用不等于删除共享接口。"""

    action: Literal["update", "add", "remove"]
    pageId: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=128)
    purpose: str = Field(default="", max_length=2000)


class Conflict(InputModel):
    """一轮只处理同一类取舍，避免用户同时批准相互依赖的变更。"""

    kind: Literal["source", "request", "revision_source"]
    question: Answer
    requirement: Answer | None = None
    change: Answer | None = None
    evidence: Answer
    proposal: Answer
    impacts: list[InventoryImpact] = Field(default_factory=list, max_length=160)

    @model_validator(mode="after")
    def check_basis(self) -> "Conflict":
        """仅修订来源缺口使用本次变更，禁止把用户意见标成正式需求。"""
        if self.kind == "revision_source":
            if not self.change or not self.change.strip() or self.requirement is not None:
                raise ValueError("revision_source 必须填写 change，不能填写 requirement。请重新核对当前字段，已有来源但取值口径不明时应返回 questions。")
        elif not self.requirement or not self.requirement.strip() or self.change is not None:
            raise ValueError("请提供原需求依据 requirement，不填写 change。")
        return self

    def check_inventory(self, data: dict) -> None:
        """影响仅供审阅，禁止模型伪造现有接口或将一个页面的移除扩大到其他页面。"""
        pages = {page["pageId"] for page in data.get("pages", [])}
        existing = {(row["pageId"], row["name"]) for row in data["items"]}
        seen, purposes = set(), {}
        for impact in self.impacts:
            key = (impact.pageId, impact.name)
            invalid_target = key in existing if impact.action == "add" else key not in existing
            if impact.pageId not in pages or key in seen or invalid_target:
                raise ValueError("请按清单中的页面和接口逐项列出变更，每个引用仅列一次。")
            seen.add(key)
            if impact.action != "remove" and (
                    not impact.purpose.strip() or purposes.setdefault(impact.name, impact.purpose) != impact.purpose):
                raise ValueError("请补齐调整后的功能描述，共用接口的描述必须一致。")
        # 功能描述属于同一个接口，补全仍引用它的其他页面，移除某个引用不会连带移除其他页面。
        for row in data["items"]:
            name = row["name"]
            if (row["pageId"], name) in seen or name not in purposes or purposes[name] == row["purpose"]:
                continue
            self.impacts.append(InventoryImpact(action="update", pageId=row["pageId"], name=name,
                                                purpose=purposes[name]))
        if len(self.impacts) > 160:
            raise ValueError("接口变更建议超过清单上限。")


class Problems(InputModel):
    """模型一次性列出缺口与疑问，正常契约仍走 Markdown 编译。"""

    conflict: Conflict | None = None
    gaps: list[Gap] = Field(default_factory=list, max_length=24)
    questions: list[Question] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def check_content(self) -> "Problems":
        """空的问题集合不能替代完整契约。"""
        # 同一轮可以同时有明确冲突和待澄清口径。推断授权另行处理，不能借冲突决策代替。
        if self.conflict and self.gaps:
            raise ValueError("请先列出明确冲突和待澄清问题，暂不申请字段推断。")
        if not self.conflict and not self.gaps and not self.questions:
            raise ValueError("未提供具体问题。")
        return self


class Decisions(InputModel):
    """未完成的回答可暂存，继续生成时才要求完整。"""

    mode: Literal["", "supplement", "infer", "adjust", "keep", "revise", "explain"] = ""
    answers: list[Annotated[list[Answer], Field(max_length=9)]] = Field(default_factory=list, max_length=24)
    note: str = Field(default="", max_length=2000)


def uuid4_hex() -> str:
    """为本轮问题分配独立标识，避免跨轮次复用答案。"""
    return uuid4().hex


class Review(InputModel):
    """问题与当前来源、用途及用户已确认的上一轮回答共同暂存。"""

    id: str = Field(default_factory=uuid4_hex)
    problems: Problems
    decisions: Decisions = Field(default_factory=Decisions)
    stamp: str
    feedback: str = Field(default="", max_length=4000)
    history: str = Field(default="", max_length=16000)
    inferred: list[FieldName] = Field(default_factory=list, max_length=120)

    def resolve(self, decisions: Decisions, frontend_only: bool) -> tuple[str, set[str]]:
        """核对缺口处理方式和全部回答，将授权限定在本次列出的字段。"""
        gaps, questions = self.problems.gaps, self.problems.questions
        fields = set(self.inferred)
        lines = [self.history]
        conflict = self.problems.conflict
        if conflict:
            # 冲突决策和普通回答分开记录，回答不能授权修改需求或替代补充来源。
            if decisions.mode != "explain" or not decisions.note.strip():
                raise ValueError("请补充新的处理意见，或先完成来源调整或需求修订。")
            if conflict.kind == "revision_source":
                lines.append(f"本次变更（非原需求）：{conflict.change}")
            lines.extend(["待核对：" + conflict.question,
                          "本轮意见（取代冲突的旧意见，仍须遵循已确认需求）：" + decisions.note])
        elif gaps and decisions.mode not in {"infer", "adjust"}:
            raise ValueError("请先补充来源，或明确选择缺口处理方式。")
        elif not gaps and decisions.mode:
            raise ValueError("当前没有可处理的数据缺口。")
        if decisions.mode == "infer":
            if frontend_only or any(not gap.fields for gap in gaps):
                raise ValueError("请补充真实来源或调整需求，当前缺口无法通过字段推断解决。")
            for gap in gaps:
                fields.update(gap.fields)
                lines.append(f"同意推断 {', '.join(gap.fields)}（{gap.requirement}，{gap.reason}）")
        if decisions.mode == "adjust":
            if not decisions.note:
                raise ValueError("请填写调整后的需求。")
            lines.append("按本次意见重新分析缺口：" + "、".join(g.requirement for g in gaps))
        if len(questions) != len(decisions.answers):
            raise ValueError("请回答全部字段问题。")
        for question, answers in zip(questions, decisions.answers, strict=True):
            if not answers or len(answers) > (9 if question.multiple else 1):
                raise ValueError("请核对回答：" + question.question)
            lines.append(f"{question.question} → {'、'.join(answers)}")
        if decisions.note and not conflict:
            lines.append("本次补充：" + decisions.note)
        history = "\n".join(filter(None, lines))
        if len(history) > 16000 or len(fields) > 120:
            raise ValueError("本次澄清内容过长，请精简回答或重新分析。")
        return history, fields


_ERROR_ONLY_GAP_KEYWORDS = (
    "错误码", "错误响应", "错误信息", "错误结构", "错误体", "错误提示", "错误字段",
    "失败响应", "失败信息", "失败提示", "失败状态", "异常响应", "异常信息",
    "http 状态码", "http状态码", "状态码", "error_code", "error code", "error response", "status code",
)


def _is_error_definition_gap(gap: dict) -> bool:
    """判断单条缺口是否仅因外部 API 未提供错误响应或错误码定义而触发。"""
    if not isinstance(gap, dict) or gap.get("fields"):
        return False
    combined = " ".join(
        str(gap.get(key) or "") for key in ("requirement", "reason", "suggestion")
    ).casefold()
    return any(keyword in combined for keyword in _ERROR_ONLY_GAP_KEYWORDS)


def is_error_definition_only_problems(problems: dict | None) -> bool:
    """判断问题集合是否仅包含纯前端外部 API 缺少错误信息定义类的缺口。"""
    if not isinstance(problems, dict):
        return False
    review = problems.get("review")
    inner = review.get("problems") if isinstance(review, dict) else None
    if not isinstance(inner, dict) or inner.get("conflict"):
        return False
    gaps = inner.get("gaps") or []
    questions = inner.get("questions") or []
    return bool(gaps) and not questions and all(_is_error_definition_gap(gap) for gap in gaps)


def read_problems(raw: str, stamp: str, feedback: str, history: str, fields: set[str]) -> dict | None:
    """解析问题并绑定本次依据，不给未解决的问题分配契约确认标识。"""
    body = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    if re.match(r"^问题[:：]", body):
        # 单个自然语言追问仍须回答后才能继续生成。
        question = body[3:503].strip() or "请补充当前接口缺少的业务信息。"
        problems = Problems(questions=[Question(question=question, evidence="请根据接口用途和已选来源确认。")])
    elif body.startswith("{"):
        try:
            problems = Problems.model_validate_json(body)
        except ValidationError as exc:
            # 将冲突依据的具体校验原因交给原有纠错轮次，不回显模型原文。
            for issue in exc.errors(include_input=False):
                if issue["loc"] == ("conflict",) and issue["type"] == "value_error":
                    raise ValueError(str(issue["ctx"]["error"])) from exc
            raise ValueError("AI 返回的问题格式不完整，请重新生成。") from exc
        question = problems.conflict.question if problems.conflict else ("来源不足" if problems.gaps else "待澄清")
    else:
        return None
    review = Review(problems=problems, stamp=stamp, feedback=feedback, history=history, inferred=sorted(fields))
    return {"question": question, "review": review.model_dump()}


def check_inferred(group: dict, allowed: set[str]) -> None:
    """依据实际编译后的参数和对象字段核对推断范围，标记随字段说明进入正式正文。"""
    definitions = [(name, prop) for schema in group["schemas"].values()
                   for name, prop in schema.get("properties", {}).items()]
    definitions.extend((p["name"], p["schema"]) for p in group["endpoints"][0]["parameters"])
    marked = set()
    for name, prop in definitions:
        _, marker, reason = (prop.get("description") or "").partition(MARKER)
        if marker:
            if not reason.strip():
                raise ValueError(f"推断字段 {name} 缺少推断原因，请重新生成。")
            marked.add(name)
    if marked != allowed:
        raise ValueError("推断字段与已授权范围不一致，请重试。应标注：" + ("、".join(sorted(allowed)) or "无"))

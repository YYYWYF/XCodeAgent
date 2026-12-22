"""逐项校验模型给出的验收结论，只有有效证据才能支持通过或自动修复。"""

import re
from collections import Counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.feature_verification import Check, Evidence
from app.services.feature_verification_guidance import Guidance


class Finding(BaseModel):
    """一条结论严格对应一个本轮待验序号。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    index: int = Field(ge=1)
    status: Literal["implemented", "partial", "missing", "needs_runtime", "inconclusive", "conflict"]
    cause: str = Field(default="", description="missing 时用一条已提交的证据定位直接原因，不能用调用方代替。")
    unitAssertion: str = Field(default="", max_length=240, description="仅适用于 needs_runtime 的本地单元行为，写明输入和预期。")
    reason: str = Field(min_length=2, max_length=500)
    guidance: Guidance | None = Field(default=None, description="未通过、待确认、待验证时提供具体下一步。")
    evidence: list[str] = Field(max_length=12, description="只填已读行号，如 E1:23 或 E1:23-27，说明放在 reason。")

    @field_validator("guidance", mode="wrap")
    @classmethod
    def _check_guidance(cls, value, handler) -> Guidance | None:
        """建议格式错误时单独补写，不因展示字段丢弃已经取得的证据。"""
        try:
            return handler(value)
        except ValidationError:
            return None


class submit_verification(BaseModel):
    """一次可提交多条结论。每条独立记录，纠正时只提交尚未记录的序号。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    results: list[Finding] = Field(min_length=1)


def _evidence(value: str, refs: dict[str, Evidence]) -> Evidence:
    """只接受本批已读片段内的行号，错误提示只回显合法编号和已知路径。"""
    match = re.fullmatch(r"(E[0-9]{1,9}):([0-9]{1,9})(?:-([0-9]{1,9}))?", value)
    if not match:
        raise ValueError("证据格式错误，无法定位到已读源码行。")
    key = match[1]
    ref = refs.get(key)
    if not ref:
        raise ValueError(f"{key} 不在本批已读片段中。")
    start, end = int(match[2]), int(match[3] or match[2])
    if not ref.start <= start <= end <= ref.end:
        raise ValueError(
            f"{value} 超出已读范围。{key} 对应 {ref.path}，本次只读到第 {ref.start}–{ref.end} 行。"
        )
    return ref.model_copy(update={"start": start, "end": end})


def _record(row: Check, item: Finding, refs: dict[str, Evidence], limited: bool,
            review_ids: frozenset[str]) -> None:
    """一条结论内的所有引用均须有效，目录裁剪和修复授权存疑仍保留人工核对。"""
    if not item.reason.strip():
        raise ValueError("模型未说明核验原因。")
    evidence = [_evidence(value, refs) for value in item.evidence]
    if not evidence and item.status not in {"inconclusive", "conflict"}:
        raise ValueError("该结论缺少已读源码行号。")
    if item.cause and (item.status != "missing" or item.cause not in item.evidence):
        raise ValueError("cause 必须是 missing 本项证据中的直接缺陷行号。")
    if item.unitAssertion and item.status != "needs_runtime":
        raise ValueError("只有需要运行才能确定的本地行为才可提供单测断言。")
    status = {"implemented": "passed", "missing": "failed", "conflict": "conflict"}.get(item.status, "review")
    detail = item.reason.strip()
    if limited and status == "failed":
        status = "review"
        detail = "源码目录未完整列出，无法排除其他实现。" + detail
    if status == "passed" and row.id in review_ids:
        status = "review"
        detail = "修复过程中需要人工确认。源码复验结果为：" + detail
    row.status, row.detail, row.evidence = status, detail, evidence
    # 降级后原结论的修复建议不再适用，改由模型依据最终状态补充。
    row.guidance = None if item.status == "implemented" or (limited and item.status == "missing") else item.guidance
    row.cause = _evidence(item.cause, refs) if item.cause and status == "failed" else None
    row.unitAssertion = item.unitAssertion.strip()
    # 高风险通过项也要独立取证，不能只复核缺失项而漏掉不可达的业务链路。
    critical = re.search(r"本人|他人|其他人|权限|越权|隔离|持久|重新进入|状态.{0,10}切换|切换.{0,10}状态|"
                         r"删除成功|保存成功|相同.{0,12}(?:排|先|前|后)|仅限|不得|禁止", row.title)
    row.needsReview = (status in {"failed", "conflict"} or item.status == "partial"
                       or (status == "passed" and (bool(critical) or any(
                           ref.path.startswith(("backend/", "frontend/src/apis/")) for ref in evidence))))


def accept_findings(
    args: dict, pending: dict[int, Check], refs: dict[str, Evidence], limited: bool,
    review_ids: frozenset[str], problems: dict[int, str],
) -> str:
    """先核对工具外层，再逐条执行同一份 Finding 校验，避免单项格式错误撤销其他有效结果。"""
    results = args.get("results")
    if set(args) != {"results"} or not isinstance(results, list) or not results:
        return f"请用非空 results 数组提交结论。待提交序号 {list(pending)}。"

    # 同次对一个序号给出多个结论时不任选其一，也不允许后续调用覆盖已记录的结论。
    counts = Counter(item["index"] for item in results if isinstance(item, dict)
                     and type(item.get("index")) is int)
    accepted, errors = [], {}
    invalid_index = False
    for raw in results:
        index = raw.get("index") if isinstance(raw, dict) else None
        if type(index) is not int or index not in pending:
            invalid_index = True
            continue
        if counts[index] > 1:
            errors[index] = "同一序号重复提交，无法确定采用哪条结论。"
            continue
        try:
            item = Finding.model_validate(raw)
            _record(pending[index], item, refs, limited, review_ids)
        except ValidationError as error:
            # 仅提示协议字段，不把模型原文或任意额外字段写入报告。
            field = error.errors(include_input=False)[0]["loc"][0]
            label = field if field in Finding.model_fields else "提交"
            errors[index] = f"{label} 字段不符合要求。"
        except ValueError as error:
            errors[index] = str(error)
        else:
            pending.pop(index)
            problems.pop(index, None)
            accepted.append(index)
    problems.update(errors)
    feedback = [f"本次已记录序号 {accepted}。"] if accepted else []
    if invalid_index:
        feedback.append("已忽略无效或已记录的序号。")
    feedback.extend(f"第 {index} 项：{reason}" for index, reason in errors.items())
    if errors:
        # 纠正指令只发给模型，用户看到的报告只保留具体原因。
        feedback.append("每项只交一条结论。核对文件编号，证据只填行首标记如 E1:23 或 E1:23-27，"
                        "说明放在 reason。没有证据时用 inconclusive。")
    feedback.append(f"只需提交剩余序号 {list(pending)}。" if pending else "本批已全部记录。")
    return "\n".join(feedback)

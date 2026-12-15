"""技术规划的公开正文与执行活动沿当前 Graph custom stream 实时发送。"""

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Literal
from uuid import uuid4

from langgraph.config import get_stream_writer
from pydantic import BaseModel, ConfigDict, Field, ValidationError


OUTPUT_EVENT = "technical-planning.output"
PlanningStep = Literal["generate", "validate", "repair"]


class TechnicalPlanningOutput(BaseModel):
    """只允许展示正文和有界活动摘要，不发送模型推理或工具原始参数。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["text", "activity", "retry"]
    text: str = Field(min_length=1)
    id: str | None = None
    status: Literal["running", "completed", "failed"] | None = None
    step: PlanningStep | None = None
    detail: str | None = Field(default=None, max_length=4000)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def emit_technical_planning_activity(
    text: str, *, call_id: str | None = None,
    status: Literal["running", "completed", "failed"] = "running",
    retry: bool = False, step: PlanningStep | None = None, detail: str | None = None,
) -> str:
    """在真实操作边界发送轻量进度；纯函数或离线测试中没有 Graph 时不发送。"""

    identity = call_id or uuid4().hex
    payload = TechnicalPlanningOutput(
        kind="retry" if retry else "activity", text=text[:800], id=identity, status=status,
        step=step, detail=detail[:3999] + "…" if detail and len(detail) > 4000 else detail,
    )
    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return identity
    writer({"type": OUTPUT_EVENT, **payload.model_dump(exclude_none=True)})
    return identity


def validation_detail(error: BaseException) -> str:
    """只显示校验位置和原因，避免把 Pydantic 的原始输入带进过程记录。"""
    issue = getattr(error, "issue", error)
    if isinstance(issue, ValidationError):
        return "\n".join(
            f"{'.'.join(map(str, item['loc']))} {item['msg']}".strip()
            for item in issue.errors(include_input=False)
        )
    return str(error) if isinstance(error, ValueError) else "校验执行异常。"


@contextmanager
def planning_step(step: PlanningStep, label: str) -> Iterator[list[str]]:
    """一次真实操作对应一个活动。校验既可抛出异常，也可返回多条业务诊断。"""
    verb = {"generate": "生成", "validate": "校验", "repair": "修复"}[step]
    identity = emit_technical_planning_activity(f"正在{verb}{label}", step=step, retry=step == "repair")
    errors: list[str] = []
    try:
        yield errors
    except Exception as exc:
        emit_technical_planning_activity(
            f"{label}{verb}{'未通过' if step == 'validate' else '失败'}", call_id=identity, step=step,
            status="failed", detail=validation_detail(exc) if step == "validate" else None,
        )
        raise
    success = "通过" if step == "validate" else "完成"
    emit_technical_planning_activity(
        f"{label}{verb}{'未通过' if errors else success}", call_id=identity, step=step,
        status="failed" if errors else "completed", detail="\n".join(errors) if errors else None,
    )

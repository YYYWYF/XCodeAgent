"""执行一次单 Unit Candidate Generation Session，不负责重试、调度或校验编排。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.model_operations import model_operation, unit_planning_operation
from app.agents.main.unit_task_prompt import build_unit_generation_prompt
from app.agents.main.unit_task_output import backend_batch_system_prompt
from app.agents.messages import extract_candidate_text
from app.agents.model_factory import create_chat_model
from app.config import Settings
from app.observability.dag_instrumentation import record_session_prompt
from app.services.backend_module_batches import BatchPrefixes, generate_backend_batches
from app.services.frozen_contract_catalog import FormalContractSourceRef
from app.services.frozen_contract_reader import FrozenContractReader
from app.services.frozen_contract_store import FrozenContractStore
from app.services.planning_issues import ValidationIssue
from app.services.retry_guidance import retry_guidance_prompt
from app.services.unit_candidate_parser import (
    RawUnitCandidateParseError,
    parse_raw_unit_candidate,
)
from app.services.unit_generation_contracts import (
    AttemptIdentity,
    UnitAttemptJob,
    UnitGenerationAttemptResult,
)
from app.services.unit_generation_tool_session import (
    ContractToolSession,
    UnitGenerationPlatformError,
    model_turn_limit_issue,
)
from app.services.unit_task_manifest import BACKEND_MODULE_PREFIX
from app.services.unit_model_failure import (
    UnitModelFailure,
    classify_unit_model_failure,
    unit_session_timeout_failure,
)


InfrastructureStage = Literal["model_setup", "model_invoke", "unit_session"]


class UnitGenerationInfrastructureError(RuntimeError):
    """标记 Unit generation 的模型配置或传输层失败，供外层终止 PlanningRun。"""

    def __init__(
        self,
        *,
        identity: AttemptIdentity,
        stage: InfrastructureStage,
        cause: Exception,
        failure: UnitModelFailure | None = None,
    ) -> None:
        """保留 Attempt 和失败阶段，同时通过异常链保留原始基础设施异常。"""

        self.category = "infrastructure"
        self.identity = identity
        self.stage = stage
        self.cause_type = type(cause).__name__
        self.failure = failure or (
            unit_session_timeout_failure()
            if stage == "unit_session"
            else classify_unit_model_failure(cause, stage=stage)
        )
        super().__init__(
            f"Unit generation infrastructure failure at {stage}: "
            f"attempt_id={identity.attempt_id}, cause={self.cause_type}"
        )


def _generation_metadata(
    response: object,
    *,
    settings: Settings,
    job: UnitAttemptJob,
    model_turns: int,
    reader: FrozenContractReader | None,
) -> dict[str, object]:
    """记录非判定性调用元数据，不生成 Candidate status 或校验结论。"""

    metadata: dict[str, object] = {
        "model": settings.model_api_name,
        "model_max_tokens": job.policy.model_max_tokens,
        "model_max_retries": job.policy.model_max_retries,
        "model_turns": model_turns,
    }
    if reader is not None:
        metadata["contract_reads"] = reader.read_count
        metadata["contract_bytes"] = reader.accumulated_bytes
    response_metadata = getattr(response, "response_metadata", None)
    if isinstance(response_metadata, dict):
        finish_reason = response_metadata.get("finish_reason")
        if isinstance(finish_reason, str) and finish_reason:
            metadata["finish_reason"] = finish_reason
    return metadata


def _truncated_output_issue(unit_id: str) -> ValidationIssue:
    """把 provider 明示的长度截断归因成当前 Unit 的可重试内容失败。"""

    return ValidationIssue(
        code="UNIT_CANDIDATE_OUTPUT_TRUNCATED",
        level="unit",
        category="generation",
        unit_ids=(unit_id,),
        task_ids=(),
        retry_unit_ids=(unit_id,),
        retryable=True,
        message="模型输出因长度限制被截断，不能作为完整 Unit Candidate。",
        details={"finish_reason": "length"},
    )


async def generate_unit_candidate_once(
    job: UnitAttemptJob,
    *,
    global_feedback: Sequence[ValidationIssue] = (),
    local_feedback: Sequence[ValidationIssue] = (),
    unit_kind_rules: Sequence[str] = (),
    settings: Settings | None = None,
    frozen_contract_store: FrozenContractStore | None = None,
    formal_source_refs: Sequence[FormalContractSourceRef] | None = None,
    batch_prefixes: BatchPrefixes | None = None,
    workspace: Path | None = None,
) -> UnitGenerationAttemptResult:
    """按 Unit 类型调度后端分批生成或原有单会话生成。"""

    job = UnitAttemptJob.model_validate(job)
    if job.context.unit_id.startswith(BACKEND_MODULE_PREFIX):
        return await generate_backend_batches(
            job, generate=_generate_session, bindings=formal_source_refs, store=frozen_contract_store,
            prefixes=batch_prefixes if batch_prefixes is not None else {},
            workspace=workspace,
            global_feedback=global_feedback, local_feedback=local_feedback,
            unit_kind_rules=unit_kind_rules, settings=settings,
        )
    return await _generate_session(
        job, global_feedback=global_feedback, local_feedback=local_feedback,
        unit_kind_rules=unit_kind_rules, settings=settings, frozen_contract_store=frozen_contract_store,
    )


async def _generate_session(
    job: UnitAttemptJob,
    *,
    global_feedback: Sequence[ValidationIssue] = (),
    local_feedback: Sequence[ValidationIssue] = (),
    unit_kind_rules: Sequence[str] = (),
    settings: Settings | None = None,
    frozen_contract_store: FrozenContractStore | None = None,
) -> UnitGenerationAttemptResult:
    """为一个已分配 Attempt 执行有界 Model/Reader 多轮并只返回一个最终结果。

    Bootstrap 只根据职责清单和后端目录规划，不创建 Reader 或绑定契约读取工具。
    其他 Unit 的 Store 由 PlanningRun 调用链显式绑定；每个带 Store 的调用创建独立 Reader，平台先有界预读
    当前 Unit 的职责合同，预读与模型补读共用原预算。模型可在
    ``model_turn_limit`` 内零次或多次调用唯一的冻结合同读取工具，所有 turn 仍共享
    当前 Attempt 身份和 Session timeout。预算耗尽、无效 ToolCall、截断或最终解析失败
    均是 Unit 内容失败；Store/catalog 损坏是 platform fatal；成功结果仍交给 Local Validator。
    未传 Store 仅保留既有直接调用的单轮兼容行为，不开放任何工具。
    """

    frozen_job = UnitAttemptJob.model_validate(job)
    # 元数据只依赖平台分配的轮次和校验反馈，不改变原来的重试与调度逻辑。
    repairing = bool(global_feedback or local_feedback) or (
        frozen_job.identity.generation_round > 1 or frozen_job.identity.attempt_in_round > 1
    )
    business_operation = unit_planning_operation(frozen_job.context, repairing=repairing)
    active_settings = settings or Settings.from_env()
    # Bootstrap 不依赖契约正文，提示词投影和工具绑定使用同一开关。
    contract_tool_enabled = (
        frozen_contract_store is not None and frozen_job.context.unit_id != "backend:bootstrap"
    )
    prompt = build_unit_generation_prompt(
        frozen_job.context,
        global_feedback=global_feedback,
        latest_local_feedback=local_feedback,
        unit_kind_rules=unit_kind_rules,
        contract_tool_enabled=contract_tool_enabled,
    )
    prompt += retry_guidance_prompt(target="prepare_build_tasks",
                                    rules="只处理当前批次的职责，依据最新工程和正式合同重新规划。")
    tool_session = (
        ContractToolSession(
            frozen_job,
            frozen_contract_store=frozen_contract_store,
            prompt=prompt,
        )
        if contract_tool_enabled
        else None
    )

    try:
        model = create_chat_model(
            active_settings,
            max_tokens_override=frozen_job.policy.model_max_tokens,
            max_retries_override=frozen_job.policy.model_max_retries,
            timeout_seconds_override=frozen_job.policy.request_timeout,
        )
        runnable = (
            model.bind_tools(list(tool_session.tools))
            if tool_session is not None and tool_session.tools
            else model
        )
    except Exception as exc:
        raise UnitGenerationInfrastructureError(
            identity=frozen_job.identity,
            stage="model_setup",
            cause=exc,
        ) from exc

    model_turns = 0
    response: object
    raw_response = ""
    session_issue: ValidationIssue | None = None
    try:
        async with asyncio.timeout(frozen_job.policy.unit_session_timeout) as session_deadline:
            while model_turns < frozen_job.policy.model_turn_limit:
                model_input = tool_session.messages if tool_session is not None else prompt
                if tool_session is None and frozen_job.context.unit_id.startswith(BACKEND_MODULE_PREFIX):
                    model_input = [SystemMessage(content=backend_batch_system_prompt(frozen_job.context)), HumanMessage(content=prompt)]
                if model_turns == 0:
                    record_session_prompt(model_input)
                try:
                    with model_operation(business_operation, business_stage="planning"):
                        response = await runnable.ainvoke(model_input)
                except Exception as exc:
                    raise UnitGenerationInfrastructureError(
                        identity=frozen_job.identity,
                        stage="model_invoke",
                        cause=exc,
                    ) from exc
                model_turns += 1
                response_content = getattr(response, "content", "")
                raw_response = extract_candidate_text(response_content) or ""
                metadata = _generation_metadata(
                    response,
                    settings=active_settings,
                    job=frozen_job,
                    model_turns=model_turns,
                    reader=(tool_session.reader if tool_session is not None else None),
                )
                if metadata.get("finish_reason") == "length":
                    session_issue = _truncated_output_issue(frozen_job.context.unit_id)
                    break
                if tool_session is None:
                    break
                tool_turn = tool_session.accept(response)
                if tool_turn.issue is not None:
                    session_issue = tool_turn.issue
                    break
                if not tool_turn.requested:
                    break
                if model_turns == frozen_job.policy.model_turn_limit:
                    session_issue = model_turn_limit_issue(
                        unit_id=frozen_job.context.unit_id,
                        model_turn_limit=frozen_job.policy.model_turn_limit,
                    )
                    break
    except UnitGenerationInfrastructureError:
        raise
    except TimeoutError as exc:
        if not session_deadline.expired():
            raise
        raise UnitGenerationInfrastructureError(
            identity=frozen_job.identity,
            stage="unit_session",
            cause=exc,
        ) from exc

    generation_metadata = _generation_metadata(
        response,
        settings=active_settings,
        job=frozen_job,
        model_turns=model_turns,
        reader=(tool_session.reader if tool_session is not None else None),
    )
    if tool_session is not None:
        generation_metadata.update(
            prefetched_contract_reads=tool_session.prefetched_reads,
            prefetched_contract_bytes=tool_session.prefetched_bytes,
        )
    if session_issue is not None:
        tasks = []
        validation_issues: Sequence[ValidationIssue] = (session_issue,)
    else:
        try:
            tasks = parse_raw_unit_candidate(
                raw_response,
                unit_id=frozen_job.context.unit_id,
                task_identity_context=frozen_job.context,
                parse_metadata=generation_metadata,
            )
            validation_issues = ()
        except RawUnitCandidateParseError as exc:
            # Parser 保证失败时不返回部分任务；外层 Scheduler 决定是否安排下一 Local attempt。
            tasks = []
            validation_issues = exc.issues

    return UnitGenerationAttemptResult(
        identity=frozen_job.identity,
        input_fingerprint=frozen_job.context.input_fingerprint,
        raw_response=raw_response,
        tasks=tasks,
        validation_issues=validation_issues,
        generation_metadata=generation_metadata,
    )

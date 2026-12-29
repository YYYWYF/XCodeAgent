"""一期埋点上传对象；字段存在性由调用方决定。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.observability.frontend_context_models import TelemetryFrontendContext


class OptionalTelemetryModel(BaseModel):
    """禁止拼错字段，同时允许合同中的每个字段省略。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class TelemetryProducer(OptionalTelemetryModel):
    """描述事实发生时的采集进程。"""

    source: Literal["frontend", "backend", "worker"] | None = None
    environment: Literal["development", "test", "production"] | None = None
    platform: Literal["macos", "windows", "linux"] | None = None
    xcodeagent_version: str | None = None


class TelemetryIdentity(OptionalTelemetryModel):
    """关联应用、对话与执行身份。"""

    user_id: str | None = None
    project_id: str | None = None
    conversation_id: str | None = None
    thread_id: str | None = None
    run_id: str | None = None
    operation_id: str | None = None
    workflow_scope: str | None = None


class TelemetryTarget(OptionalTelemetryModel):
    """描述当前开发目标。"""

    type: Literal["application", "page", "endpoint", "entity"] | None = None
    id: str | None = None
    api_contract_id: str | None = None


Count = Annotated[int, Field(ge=0)]


class TelemetryContextExtra(OptionalTelemetryModel):
    """关联 Build 实例、真实任务及仅用于统计的执行尝试。"""

    frontend_design_action: Literal["generate", "reuse", "skip"] | None = None
    planning_run_id: str | None = None
    planning_action: Literal["generate", "regenerate", "confirm", "blocked", "reuse"] | None = None
    unit_id: str | None = None
    generation_round: Count | None = None
    attempt_in_round: Count | None = None
    build_run_id: str | None = None
    task_plan_sha256: str | None = None
    task_id: str | None = None
    task_ids: list[str] | None = None
    attempt_id: str | None = None
    task_owner: str | None = None
    task_kind: str | None = None
    experiment_tag: str | None = None
    scenario_id: str | None = None
    retry: bool | None = None
    repair: bool | None = None
    repair_round: Count | None = None
    model_round: Count | None = None
    callback_run_id: str | None = None
    callback_parent_run_id: str | None = None
    agent_trace_file: str | None = None
    step_id: str | None = None
    tool_call_id: str | None = None
    failure_category: str | None = None
    tool_argument_fingerprint: str | None = None
    frontend_active_task_id: str | None = None
    frontend_active_step_id: str | None = None
    task_dependency_ids: list[str] | None = None
    repair_close_reason: Literal[
        "additional_evidence", "unresolved_evidence", "invalid_result", "model_error", "result_recovered",
        "verified_diff_pending_retest", "unauthorized_diff"
    ] | None = None


class TelemetryMetrics(OptionalTelemetryModel):
    """仅保存量化指标，不接收文本或任意扩展对象。"""

    project_plan_chars: Count | None = None
    project_plan_bytes: Count | None = None
    workspace_context_chars: Count | None = None
    workspace_context_bytes: Count | None = None
    task_context_chars: Count | None = None
    task_context_bytes: Count | None = None
    initial_prompt_chars: Count | None = None
    system_prompt_bytes: Count | None = None
    skills_prompt_bytes: Count | None = None
    engineering_prompt_bytes: Count | None = None
    prompt_source_injections: Count | None = None
    initial_prompt_bytes: Count | None = None
    contract_reads: Count | None = None
    contract_bytes: Count | None = None
    from_step: Count | None = None
    to_step: Count | None = None
    dependency_wait_ms: Count | None = None
    dependency_ready_offset_ms: Count | None = None
    ready_wait_ms: Count | None = None
    tool_permission_denied: bool | None = None
    duplicate_read: bool | None = None
    duplicate_read_kind: Literal["exact", "covered", "new_range", "new_revision"] | None = None
    frontend_read_repeated_covered_count: Count | None = None
    frontend_step_edit_count: Count | None = None
    frontend_step_repeated_edit_count: Count | None = None
    frontend_step_no_change_edit_count: Count | None = None
    frontend_step_revert_count: Count | None = None
    tool_argument_bytes: Count | None = None
    tool_result_bytes: Count | None = None
    planned_tasks: Count | None = None
    completed_tasks: Count | None = None
    first_completed_tasks: Count | None = None
    acceptance_passed: Count | None = None
    acceptance_failed: Count | None = None
    model_spans: Count | None = None
    tool_spans: Count | None = None
    node_spans: Count | None = None
    quality_gate_passed: bool | None = None


class TelemetryContext(OptionalTelemetryModel):
    """描述业务阶段、节点、模式和目标。"""

    business_stage: str | None = None
    business_operation: str | None = None
    extra: TelemetryContextExtra | None = None
    node_name: str | None = None
    mode: Literal["ultra", "pro", "fast"] | None = None
    target: TelemetryTarget | None = None


class TelemetryError(OptionalTelemetryModel):
    """只承载调用方已脱敏的错误摘要。"""

    layer: Literal["model", "tool", "validation", "transport", "system"] | None = None
    code: str | None = None
    message: str | None = None


class TelemetryActiveInterval(OptionalTelemetryModel):
    """描述一段实际有效执行时间。"""

    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: int | None = None


class TelemetryInjectedToolResult(OptionalTelemetryModel):
    """记录单个工具结果在供应商请求中的序列化大小。"""

    tool_call_id: str
    bytes: Count


class TelemetryModelUsage(OptionalTelemetryModel):
    """描述一次模型调用的用量和流式耗时。"""

    provider: str | None = None
    name: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_source: Literal["provider", "estimated", "unavailable"] | None = None
    usage_status: Literal["complete", "partial", "unavailable"] | None = None
    ttft_ms: int | None = None
    output_duration_ms: int | None = None
    model_transport: Literal["direct", "transmit"] | None = None
    stream_observation_source: Literal["transmit_sse", "direct_openai", "direct_anthropic", "direct_sdk", "unavailable"] | None = None
    stream_observation_status: Literal["multiple_client_attempts", "sdk_attempts_hidden", "raw_protocol_unavailable"] | None = None
    streaming: bool | None = None
    transport_attempt_count: Count | None = None
    raw_first_chunk_ms: Count | None = None
    raw_first_effective_delta_ms: Count | None = None
    raw_first_content_delta_ms: Count | None = None
    raw_first_reasoning_delta_ms: Count | None = None
    raw_first_tool_call_delta_ms: Count | None = None
    raw_first_tool_arguments_delta_ms: Count | None = None
    raw_last_effective_delta_ms: Count | None = None
    raw_chunk_count: Count | None = None
    raw_effective_chunk_count: Count | None = None
    raw_tool_arguments_chunk_count: Count | None = None
    raw_max_tool_arguments_delta_bytes: Count | None = None
    first_delta_type: Literal["content", "reasoning", "tool_call", "mixed", "unknown"] | None = None
    callback_chunk_count: Count | None = None
    callback_effective_chunk_count: Count | None = None
    callback_last_effective_delta_ms: Count | None = None
    callback_first_chunk_ms: Count | None = None
    transport_start_ms: Count | None = None
    transport_headers_received_ms: Count | None = None
    transport_end_ms: Count | None = None
    raw_last_content_delta_ms: Count | None = None
    callback_first_content_delta_ms: Count | None = None
    callback_last_content_delta_ms: Count | None = None
    callback_content_chunk_count: Count | None = None
    raw_content_chunk_count: Count | None = None
    raw_last_reasoning_delta_ms: Count | None = None
    callback_first_reasoning_delta_ms: Count | None = None
    callback_last_reasoning_delta_ms: Count | None = None
    callback_reasoning_chunk_count: Count | None = None
    raw_reasoning_chunk_count: Count | None = None
    raw_last_tool_call_delta_ms: Count | None = None
    callback_first_tool_call_delta_ms: Count | None = None
    callback_last_tool_call_delta_ms: Count | None = None
    callback_tool_call_chunk_count: Count | None = None
    raw_tool_call_chunk_count: Count | None = None
    raw_last_tool_arguments_delta_ms: Count | None = None
    callback_first_tool_arguments_delta_ms: Count | None = None
    callback_last_tool_arguments_delta_ms: Count | None = None
    callback_tool_arguments_chunk_count: Count | None = None
    cached_write_input_tokens: Count | None = None
    uncached_input_tokens: Count | None = None
    requested_temperature: float | None = None
    requested_max_output_tokens: Count | None = None
    request_message_count: Count | None = None
    request_message_bytes: Count | None = None
    request_system_bytes: Count | None = None
    request_history_bytes: Count | None = None
    request_tool_message_bytes: Count | None = None
    request_tool_schema_bytes: Count | None = None
    requested_thinking_mode: Literal["enabled", "disabled", "adaptive"] | None = None
    requested_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    request_prefix_fingerprint: str | None = None
    context_change: Literal["initial", "append", "changed", "unchanged", "trimmed"] | None = None
    cache_usage_status: Literal["complete", "partial", "unavailable"] | None = None
    request_tool_results: list[TelemetryInjectedToolResult] | None = None
    tool_call_ids: list[str] | None = None
    finish_reason: str | None = None
    reasoning_tokens: Count | None = None
    cached_input_tokens: Count | None = None
    frontend_context: TelemetryFrontendContext | None = None


class ExecutionTraceData(OptionalTelemetryModel):
    """描述 workflow、node、model 或 tool 的执行片段。"""

    trace_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    span_kind: Literal["workflow", "node", "model", "tool"] | None = None
    run_name: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: int | None = None
    status: Literal["completed", "failed", "cancelled", "interrupted", "awaiting_user", "denied"] | None = None
    start_offset_ms: Count | None = None
    end_offset_ms: Count | None = None
    active_intervals: list[TelemetryActiveInterval] | None = None
    model: TelemetryModelUsage | None = None
    metrics: TelemetryMetrics | None = None
    error: TelemetryError | None = None


class TelemetryEventPayload(OptionalTelemetryModel):
    """容纳一期业务事件的可选 payload 字段并集。"""

    creation_source: str | None = None
    conversation_type: Literal["regular", "temporary"] | None = None
    turn_kind: Literal["request", "clarification_answer", "confirmation", "feedback"] | None = None
    version_key: str | None = None
    completed_page_count: Count | None = None
    new_page_count: Count | None = None
    completed_api_count: Count | None = None
    new_api_count: Count | None = None
    version_duration_ms: Count | None = None
    repo_id: str | None = None
    commit_sha: str | None = None
    generated_lines: int | None = None
    written_lines: int | None = None
    committed_lines: int | None = None
    measurement_method: str | None = None
    code_inclusion_rate: float | None = None
    scope: Literal["operation", "workflow"] | None = None
    failed_span_id: str | None = None
    error: TelemetryError | None = None


class TelemetryEventData(OptionalTelemetryModel):
    """描述业务事实事件及其适用的 payload。"""

    event_name: str | None = None
    payload: TelemetryEventPayload | None = None


class TelemetryRecordBase(OptionalTelemetryModel):
    """定义 Trace 与业务事件共享的记录外层。"""

    record_id: str | None = None
    occurred_at: str | None = None
    producer: TelemetryProducer | None = None
    identity: TelemetryIdentity | None = None
    context: TelemetryContext | None = None


class ExecutionTraceRecord(TelemetryRecordBase):
    """一期执行 Trace；类型由发送入口补齐。"""

    type: Literal["execution_trace"] | None = None
    data: ExecutionTraceData | None = None


class TelemetryEventRecord(TelemetryRecordBase):
    """一期业务事实事件；类型由发送入口补齐。"""

    type: Literal["telemetry_event"] | None = None
    data: TelemetryEventData | None = None


class TelemetryBatch(OptionalTelemetryModel):
    """一期批次外层；传输元信息由发送器补齐。"""

    schema_version: Literal[1] | None = None
    batch_id: str | None = None
    sent_at: str | None = None
    records: list[ExecutionTraceRecord | TelemetryEventRecord] | None = None

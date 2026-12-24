"""前端上下文统计的严格子合同，沿用统一埋点管道。"""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

Count = Annotated[int, Field(ge=0)]


class _FrontendContextContract(BaseModel):
    """只接受声明的结构化统计字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)


FrontendContextCategory = Literal[
    "system_instructions", "core_documents", "task_contract", "platform_state", "history_assistant",
    "history_tool_result", "history_summary", "framework_extras", "tool_schema", "history_other",
    "protocol_or_unclassified",
]
FrontendProjectionReason = Literal[
    "cross_page", "same_source_duplicate", "line_number", "platform_state", "completed_page",
    "stale_source", "unused_tool_result", "step_projection", "conservative_fallback",
]
FrontendProjectionBlock = Literal[
    "unknown_receipt", "invalid_pair", "unknown_metadata", "independent_content",
    "missing_committed_boundary", "active_related_failure", "unknown_failure_scope",
    "invalid_version_chain", "required_source_unavailable", "mixed_exchange",
    "provider_protocol", "projection_fallback", "active_source_dependency",
]


class TelemetryContextCategory(_FrontendContextContract):
    """仅承载互斥来源的本地估算量，不接受正文和自由标签。"""

    bytes: Count
    estimated_tokens: Count | None = None


class TelemetryContextSource(TelemetryContextCategory):
    """二级来源只解释父项，不参与一级分类合计。"""

    parent: FrontendContextCategory


class TelemetryToolSource(TelemetryContextCategory):
    """只记录已知工具名称及构造来源，不接收描述、参数或任意工具标签。"""

    name: Literal["read_file", "write_file", "edit_file", "delete_file", "grep", "code_graph_context",
                  "advance_frontend_step", "complete_frontend_task", "unknown"]
    source: Literal["filesystem", "frontend_control", "frontend_graph", "frontend_delete", "unknown"]


class TelemetryFrontendProjection(_FrontendContextContract):
    """记录同边界裁剪与保守回退，不将估算视作供应商用量。"""

    profile: Literal["observe_only", "deterministic", "history", "step_view"]
    before_estimated_tokens: Count | None = None
    after_estimated_tokens: Count | None = None
    removed_groups: Count
    reason_counts: dict[FrontendProjectionReason, Count]
    conservative_fallback_count: Count
    restore_reads: Count
    reused_reads: Count
    expected_missing_count: Count
    expected_missing_resolved_count: Count
    isolated_failure_count: Count
    candidates: Count | None = None
    removed_kind_counts: dict[Literal["write_arguments", "stale_read", "duplicate_read", "other",
                                      "completed_page_successor", "same_step_stale_read",
                                      "same_step_stale_write", "redundant_step_control"], Count] | None = None
    blocked_reason_counts: dict[FrontendProjectionBlock, Count] | None = None
    blocked_estimated_tokens: dict[FrontendProjectionBlock, Count | None] | None = None
    elapsed_ms: Annotated[float, Field(ge=0)] | None = None
    context_rebuild_count: Count = 0
    context_rebuild_reason: Literal["step_boundary", "round_budget", "provider_budget"] | None = None
    retired_tool_call_count: Count = 0


class TelemetryFrontendContext(_FrontendContextContract):
    """前端最终 Agent 请求的有限统计合同；SDK 转换差异保持未知。"""

    version: Literal[1]
    boundary: Literal["agent_final_request"]
    measurement: Literal["estimated"]
    counter_method: Literal["existing_local_counter_json_fragments"]
    coverage_status: Literal["partial", "complete", "unavailable"]
    estimated_total_input_tokens: Count | None = None
    classified_estimated_tokens: Count | None = None
    unclassified_estimated_tokens: Count | None = None
    estimation_difference: int | None = None
    categories: dict[FrontendContextCategory, TelemetryContextCategory]
    sources: dict[Literal[
        "engineering_standards", "template_agents", "assistant_content", "write_arguments", "tool_arguments",
        "target_source", "dependency_source", "confirmed_design", "skill_reference", "grep", "code_graph",
        "tool_error", "other_tool_result",
    ], TelemetryContextSource] | None = None
    projection: TelemetryFrontendProjection
    tool_sources: list[TelemetryToolSource] | None = None
    tool_count: Count | None = None
    system_sources: dict[Literal["build_and_model_profile", "filesystem", "skills", "memory", "unknown"], TelemetryContextCategory] | None = None



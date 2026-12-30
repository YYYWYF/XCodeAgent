from operator import add
from typing import Annotated, Any, Literal, TypedDict

from app.domain.application_planning_interaction import PlanningConversationTarget


class ProjectState(TypedDict, total=False):
    request: str
    project_id: str
    workspace: str
    workspace_path: str
    editor_mode: str
    workflow_scope: str
    application_name: str
    active_thread_id: str
    active_run_id: str
    owner_session_id: str
    observability: dict[str, Any]
    change_id: str
    completed_development_analysis: bool
    change_target: dict[str, Any]
    element_context: dict[str, Any]
    lifecycle: dict[str, Any]
    formal_revision: dict[str, Any]
    awaiting_initial_request: bool
    lifecycle_interaction_submission: dict[str, Any]
    selected_skill_names: list[str]
    phase: str
    resume_from: str
    retry_source_run_id: str
    build_retry_task_ids: list[str]
    build_task_repair_id: str
    resume_execution_run_id: str
    workflow_action: str
    request_complexity: str
    complexity_reason: str
    complexity_decision: dict[str, Any]
    conversation_intent: str
    conversation_response: str
    application_config_prerequisite: dict[str, Any]
    application_config_cached_decision: dict[str, Any]
    application_config_resume: str
    product_conversation_result: dict[str, Any]
    change_impact_enabled: bool
    change_impact_analysis: dict[str, Any]
    change_impact_context: dict[str, Any]
    change_impact_code_scan_required: bool
    change_impact_code_scan: dict[str, Any]
    revision_impact: dict[str, Any]
    revision_continuation: dict[str, Any]
    revision_build_entries: dict[str, Any]
    revision_source_handoff_complete: bool
    revision_draft: dict[str, Any]
    revision_interaction: dict[str, Any]
    document_review: dict[str, Any]
    design_change_submission: bool
    design_revision_intent: dict[str, Any]
    # 新修订中尚未生成本轮草稿的产物，只以正式文档作为首次输入。
    formal_revision_pending_artifacts: list[str]
    design_change_request: str
    design_conversation_target: PlanningConversationTarget | None
    design_change_target: str
    design_change_reason: str
    design_change_affected_page_ids: list[str]
    design_change_generation_target: str
    design_change_generation_request: str
    design_change_existing_artifacts: dict[str, bool]
    design_interaction_origin: str
    design_interaction_context: dict[str, Any]
    product_stage_conversation: bool
    application_planning_interaction: dict[str, Any]
    planning_stage_handoff: dict[str, Any]
    planning_scope_id: str
    # 需求修订会清空下游进度，单独保留已确认选型的作用域，不存储配置值。
    technical_configuration_scope: str
    technical_planning_step: int
    technical_planning_inputs: dict[str, Any]
    technical_planning_setup_id: str
    technical_contract_revision: dict[str, str]
    technical_planning_reached_step: int
    technical_planning_visited_step: int
    technical_planning_review_return: dict[str, Any]
    planning_development_entered: bool
    application_planning_review_route: str
    requirement_revision_id: str
    direct_modification_scope: str
    direct_modification_confidence: float
    direct_modification_reason: str
    direct_modification_summary: str
    direct_modification_confirm_scope: bool
    direct_modification_approved_paths: list[str]
    direct_repair_approved_paths: list[str]
    direct_coding_answers: list[dict[str, str]]
    direct_modification_handoff_decision: str
    direct_modification_target_paths: list[str]
    direct_modification_resume_node: str
    direct_modification_result: dict[str, Any]
    direct_stage_results: dict[str, dict[str, Any]]
    direct_code_change_sets: list[dict[str, Any]]
    unit_test_generation_enabled: bool
    integration_repair_enabled: bool
    requirement_spec: dict[str, Any]
    # 只在明确继续失败的需求节点时绑定本轮和来源运行，不在状态里保存原文。
    prd_repair_retry: dict[str, str]
    prd_review_notes: dict[str, str]
    # 跨迭代增量合并产物：带 _change_status 标记的"展示版"RequirementSpec。
    # 仅供前端做"本次变更 vs 未变更内容"分区展示，不参与生成/确认/配置决策。
    requirement_spec_diff: dict[str, Any]
    # 一次需求修订的修改前草稿；澄清期间冻结，仅用于差异展示与防丢失合并。
    requirement_spec_baseline: dict[str, Any]
    # 直接修订澄清只保存当前内存事务；答案不能被当作文档确认。
    requirement_changeset_context: dict[str, Any]
    # 同一 ChangeSet 已完成并校验的产品候选，交给原联合确认节点提交草稿。
    requirement_revision_product_candidate: dict[str, Any]
    reviewed_prd_sha256: str
    requirements_confirmed: bool
    requirements_clarification_round: int
    edited_requirement_spec: dict[str, Any]
    requirement_spec_feedback: str
    requirement_spec_path: str
    requirement_spec_json_path: str
    product_plan: dict[str, Any]
    product_plan_path: str
    product_plan_json_path: str
    clarification: dict[str, Any]
    technical_plan: dict[str, Any]
    technical_plan_source_sha256: str
    # 仅供本轮变更审阅的修改前快照，不参与生成、确认或配置决策。
    technical_plan_baseline: dict[str, Any]
    # 基线来源标记：`resumed` 表示沿用 state 中的本轮规划，空串表示按磁盘/交接记录重算。
    technical_plan_baseline_origin: str
    technical_plan_json_path: str
    application_planning_recovery_boundary: dict[str, Any]
    technical_plan_candidate: dict[str, Any]
    technical_plan_candidate_markdown: str
    technical_plan_resource_review: dict[str, Any] | None
    technical_plan_candidate_sha256: str
    # 带本轮 `_change_status` 的展示版候选：只用于确认界面分区，绝不校验 / 落盘。
    technical_plan_candidate_diff: dict[str, Any]
    # 确认界面读取的当前展示版技术规划（同样只用于展示）。
    technical_plan_diff: dict[str, Any]
    technical_plan_repair_candidate: dict[str, Any]
    technical_plan_repair_errors: list[str]
    # 已经确认失败过的候选内容摘要：防止同一份计划被反复"确认→失败→再确认"打转。
    technical_plan_failed_confirm_sha256: list[str]
    # 当前技术生成的内部片段摘要；正文由唯一候选目录保存，不进入公开状态。
    technical_plan_generation_input_sha256: str
    technical_retry_next: str
    technical_retry_active: str
    # 失败审阅门确认重试后，记录待交接的原生成 Run；只供当前事务内部消费。
    technical_plan_repair_source_run_id: str
    project_plan: dict[str, Any]
    pages: list[dict[str, Any]]
    frontend_pages: list[dict[str, Any]]
    pending_project_plan: dict[str, Any]
    project_plan_path: str
    project_plan_json_path: str
    detail_selection: dict[str, Any]
    page_selection: dict[str, Any]
    selectedPageId: str
    selected_api_contract_id: str
    selected_endpoint_id: str
    selected_entity_id: str
    entity_test_entry_id: str
    detail_target_type: str
    page_template: dict[str, Any]
    data_source_spec_draft: dict[str, Any]
    detail_plans: list[dict[str, Any]]
    development_readiness: dict[str, Any]
    api_design_gate_action: dict[str, Any]
    api_design_readiness: dict[str, Any]
    application_planning_confirmation: dict[str, Any]
    template_reconcile_pending: bool
    template_start_pending: bool
    template_preparation: dict[str, Any] | None
    template_bootstrap: dict[str, Any]
    ui_designs: dict[str, Any]
    ui_design_action: dict[str, Any]
    workspace_snapshot_summary: dict[str, Any]
    workspace_snapshot_path: str
    workspace_snapshot_hash: str
    workspace_revision: str
    workspace_scan_progress: dict[str, Any]
    code_graph_index: dict[str, Any]
    build_execution_scope: dict[str, str]
    last_persisted_build_execution_scope: dict[str, str] | None
    build_task_plan_persisted: bool
    pending_build_task_plan_path: str
    pending_build_task_plan_persisted: bool
    execution_resource_claims: list[dict[str, Any]]
    build_execution_slice: dict[str, Any]
    build_context: dict[str, Any]
    database_change_plan: dict[str, Any]
    database_approval_requests: list[dict[str, Any]]
    build_task_plan: dict[str, Any]
    build_task_plan_confirmation: dict[str, Any]
    planning_run_id: str
    draft_digest: str
    build_task_plan_path: str
    verification_decision: str
    review_verification_id: str
    build_run_id: str
    # 单测可以另起一次运行，完成登记必须引用阶段入口核验过的原构建执行。
    completed_build_execution_id: str
    build_run_plan_path: str
    build_run_plan_sha256: str
    retry_failed_tasks: bool
    build_units: dict[str, dict[str, Any]]
    unit_graph: dict[str, Any]
    task_registry: dict[str, dict[str, Any]]
    task_graph: dict[str, Any]
    execution_history: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    ready_tasks: list[dict[str, Any]]
    pending_build_results: list[dict[str, Any]]
    build_results: list[dict[str, Any]]
    build_summary: dict[str, Any]
    deletion_digest: str
    confirm_related_deletion: bool
    # 删除节点清理掉了哪些页面产物；未声明的键会被 TypedDict State 丢弃。
    deleted_page_result: dict[str, Any]
    # 接口删除同样保存独立的完成结果，跨测试线程由服务端 checkpoint 交接。
    deleted_endpoint_result: dict[str, Any]
    authorization_bootstrap_result: dict[str, Any]
    builtin_authorization_bootstrap_result: dict[str, Any]
    platform_projection_evidence: dict[str, Any]
    route_projection_evidence: dict[str, Any]
    build_events: Annotated[list[str], add]
    test_target: dict[str, Any]
    test_phase_confirmation: dict[str, Any]
    review_phase_confirmation: dict[str, Any]
    development_review_files: list[str]
    code_review_mode: str
    code_review_result: dict[str, Any]
    code_review_retry: dict[str, Any]
    code_review_report_path: str
    code_review_next_action: str
    code_review_repair_confirmation: dict[str, Any]
    acceptance_phase_confirmation: dict[str, Any]
    code_review_repair_status: str
    code_review_repair_result: dict[str, Any]
    code_review_build_results: list[dict[str, Any]]
    code_review_repair_iteration: int
    code_review_max_repair_iterations: int
    code_review_events: Annotated[list[str], add]
    test_generation_input_code_changes: dict[str, Any]
    test_generation_input_code_change_sets: list[dict[str, Any]]
    unit_test_generation_context: dict[str, Any]
    unit_test_generation: dict[str, Any]
    unit_test_affected_layers: list[str]
    unit_test_mapping_path: str | None
    unit_test_code_change_sets: list[dict[str, Any]]
    unit_test_generation_code_change_sets: list[dict[str, Any]]
    unit_test_decision: str
    unit_test_build_code_changes: dict[str, Any]
    unit_test_build_code_change_sets: list[dict[str, Any]]
    unit_test_build_diff_captured: bool
    unit_test_results: list[dict[str, Any]]
    unit_test_report: dict[str, Any]
    unit_test_report_path: str
    unit_test_quality_gate_passed: bool
    unit_test_next_action: str
    unit_test_gate_passed: bool
    unit_test_repair_enabled: bool
    unit_test_repair_task_plan: dict[str, Any]
    unit_test_repair_task_plan_path: str
    unit_test_repair_iteration: int
    unit_test_max_repair_iterations: int
    unit_test_repair_attempts: dict[str, int]
    unit_test_repair_charged_checks: list[str]
    frontend_performance_decision: str
    frontend_performance_test_enabled: bool
    integration_build_checks_completed: bool
    integration_build_results: list[dict[str, Any]]
    test_results: list[dict[str, Any]]
    test_events: Annotated[list[str], add]
    test_report: dict[str, Any]
    test_report_path: str
    test_report_json_path: str
    quality_gate_passed: bool
    needs_revision: bool
    revision_requests: list[dict[str, Any]]
    repair_task_plan: dict[str, Any]
    repair_task_plan_path: str
    repair_tasks: list[dict[str, Any]]
    repair_iteration: int
    max_repair_iterations: int
    integration_next_action: str
    small_task_tasks: list[dict[str, Any]]
    small_task_results: list[dict[str, Any]]
    small_task_code_change_sets: list[dict[str, Any]]
    small_task_handoff: dict[str, Any]
    small_task_handoff_submission: dict[str, Any]
    small_task_route: str
    repair_return_node: str
    small_task_max_concurrency: int
    code_changes: dict[str, Any]
    code_change_sets: Annotated[list[dict[str, Any]], add]
    preview_url: str
    launch_result: dict[str, Any]
    acceptance_request: dict[str, Any]
    acceptance_decision: str
    accepted: bool
    status: str
    message: str
    error: str
    timeline: Annotated[list[str], add]

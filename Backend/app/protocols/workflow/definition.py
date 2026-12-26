"""主工作流运行层与映射层共享的稳定协议元数据。"""

from __future__ import annotations

from typing import Any

from app.domain.build_task_repair import MAX_BUILD_TASK_ADVICE_LENGTH
from app.services.unit_test_repair_budget import UNIT_TEST_REPAIRS_PER_CHECK

WORKFLOW_EVENT_PROTOCOL = "devagentstudio.workflow.event.v1"
PROCESS_EVENT_NAME = "agent-process"
PROCESS_DETAIL_LIMIT = 24_000

WORKFLOW_NODE_LABELS = {
    "design_intent_analysis": "设计变更意图分析",
    "design_chat_response": "设计对话回复",
    "requirements": "需求文档",
    "product_planning": "产品规划",
    "ui_confirmation": "UI 设计",
    "planning_stage_entry": "进入计划阶段",
    "technical_planning": "技术规划",
    "technical_planning_begin": "技术规划事务开始",
    "technical_planning_generate": "生成技术规划候选",
    "technical_planning_commit": "提交技术规划文档",
    "technical_planning_confirm": "确认技术规划",
    "technical_planning_review": "审阅技术规划",
    "template_reconcile": "更新应用模板",
    "application_revision": "正式产物二次修改",
    "api_design_readiness_gate": "API 设计前置检查",
    "development_readiness_gate": "开发前置检查",
    "delete_development_page": "删除页面产物",
    "delete_development_endpoint": "删除接口产物",
    "entity_source_binding": "实体数据源绑定",
    "project_planning": "技术规划调整",
    "inspect_workspace": "扫描工作区代码",
    "prepare_build_tasks": "生成开发任务计划",
    "authorization_bootstrap": "权限数据库初始化",
    "builtin_authorization_bootstrap": "Builtin 权限表与数据初始化",
    "build": "代码生成与构建协调",
    "feature_verification": "页面功能验收",
    "unit_test": "开发阶段单元测试",
    "unit_test_repair": "单元测试局部修复",
    "test_phase_confirmation": "开发完成与测试阶段确认",
    "integration_test": "集成测试与质量门禁",
    "small_task_repair": "局部修复任务",
    "review_phase_confirmation": "测试完成与审查阶段确认",
    "code_review": "前后端代码审查",
    "acceptance_phase_confirmation": "验收阶段确认",
    "launch_project": "启动本地预览",
    "acceptance_review": "用户验收",
    "acceptance": "用户验收",
    "finalize_project": "完成项目",
    "handle_failure": "失败处理",
}

# 仅用于可视化层的兜底预测；实际节点路由始终以 LangGraph 为准。
WORKFLOW_STATIC_NEXT_NODES = {
    "design_intent_analysis": ["requirements", "product_planning", "ui_confirmation"],
    "api_design_readiness_gate": ["inspect_workspace"],
    "development_readiness_gate": ["inspect_workspace"],
    "entity_source_binding": [],
    "project_planning": ["api_design_readiness_gate"],
    "requirements": ["product_planning"],
    "product_planning": ["ui_confirmation"],
    "ui_confirmation": ["planning_stage_entry"],
    "planning_stage_entry": ["planning_stage_entry", "technical_planning_begin"],
    "technical_planning_begin": ["technical_planning_generate"],
    "technical_planning_commit": ["technical_planning_review"],
    "technical_planning": ["template_reconcile"],
    "template_reconcile": [],
    "application_revision": ["api_design_readiness_gate"],
    "inspect_workspace": ["prepare_build_tasks"],
    "prepare_build_tasks": ["authorization_bootstrap", "builtin_authorization_bootstrap", "build", "handle_failure"],
    "authorization_bootstrap": ["build", "handle_failure"],
    "builtin_authorization_bootstrap": ["build", "handle_failure"],
    "build": ["feature_verification", "unit_test"],
    "feature_verification": ["unit_test"],
    "unit_test": ["unit_test_repair", "test_phase_confirmation"],
    "unit_test_repair": ["unit_test"],
    "test_phase_confirmation": ["integration_test"],
    "integration_test": ["review_phase_confirmation", "small_task_repair"],
    "review_phase_confirmation": ["code_review"],
    "code_review": ["acceptance_phase_confirmation", "handle_failure"],
    "acceptance_phase_confirmation": ["acceptance"],
    "small_task_repair": ["integration_test"],
    # 验收子图内部节点仍通过稳定的 nodeName 公开启动进度，下一节点是
    # acceptance_review；主图门面 acceptance 再负责交回 finalize_project。
    "launch_project": ["acceptance_review"],
    "acceptance_review": [],
    "acceptance": ["finalize_project"],
}

WORKFLOW_ARTIFACT_FIELDS = (
    "requirement_spec_path",
    "requirement_spec_json_path",
    "product_plan_path",
    "product_plan_json_path",
    "technical_plan_json_path",
    "project_plan_path",
    "project_plan_json_path",
    "build_task_plan_path",
    "unit_test_report_path",
    "unit_test_repair_task_plan_path",
    "test_report_path",
    "repair_task_plan_path",
)


def workflow_capabilities() -> dict[str, Any]:
    """描述公开的 `/workflow/run` 请求和事件契约。"""

    return {
        "name": "workflow-run",
        "endpoint": "/workflow/run",
        "transport": "ag-ui-sse",
        "pageDevelopment": {
            "requestField": "forwardedProps.pageDevelopment",
            "fields": ["pageId", "apiContractId", "endpointId", "action", "deletionDigest", "confirmRelatedDeletion", "planningRunId", "draftDigest", "revisionInstruction", "unitTestDecision", "verificationDecision", "reviewVerificationId", "taskId", "sourceRunId", "retryAdvice"],
            "deletionSteps": ["analysis", "cleanup", "verification"],
            "retryAdvice": {"actions": ["retry_task", "verify"], "optional": True,
                            "maxLength": MAX_BUILD_TASK_ADVICE_LENGTH, "scope": "current-model-retry-attempt",
                            "verification": {"decision": "run", "requirement": "failed-or-existing-report-rerun"}},
            "targets": ["page", "endpoint"],
            "actions": ["delete", "restart", "generate", "continue_generation", "continue_build", "retry_task", "retry_failed_tasks", "verify", "unit_test", "confirm", "regenerate", "revise", "redevelop"],
            "authority": "current-workspace-artifacts",
            "confirmation": "explicit-confirm-then-build",
            "unitTestDecisions": ["run", "skip"],
            "verificationDecisions": ["run", "skip"],
            "runningState": "current-process-memory-only",
            "abandonEndpoint": "/page-artifacts/run",
        },
        "applicationPlanningInteraction": {
            "requestField": "forwardedProps.applicationPlanningInteraction",
            "retryAdvice": {"field": "retryAdvice", "optional": True, "maxLength": MAX_BUILD_TASK_ADVICE_LENGTH,
                            "scope": "technical-planning-model-failure-retry-only"},
        },
        "technicalPlanningOutput": {
            "customEventName": "technical-planning.output", "kinds": ["text", "activity", "retry"],
            "steps": ["generate", "validate", "repair"], "validationDetailField": "detail",
            "identityFields": ["runId", "threadId"], "reasoningIncluded": False,
            "storage": "current-client-run-only",
        },
        "eventStorage": {
            "stateDelta": "changed-presentation-fields-only",
            "graphStateAuthority": "checkpoint",
            "documentsInEvents": "summary-only",
            "retains": ["sequence", "node", "attempt", "status", "message", "diagnostics"],
        },
        "storage": {
            "workflowStateField": "state", "duplicateResult": False,
            "resumeRequestField": "forwardedProps.resumeReference",
            "resumeAuthority": "backend-checkpoint", "materialAddressing": "sha256",
            "missingDevelopmentCheckpoint": "restart-recorded-node-from-current-artifacts",
            "artifactReadEndpoint": "/workflow-artifacts/run", "historicalCompatibility": False,
        },
        "unitTestRepairBudget": {
            "scope": "check-id", "maxRepairsPerCheck": UNIT_TEST_REPAIRS_PER_CHECK,
            "attemptsField": "unitTestRepairAttempts",
            "sharedWithIntegrationTests": False,
        },
        "backendStartupCheck": {
            "id": "backend_startup", "name": "后端启动检查",
            "after": "backend_build", "event": "integration_test.checks",
            "requiredWhenApplicable": True, "timeoutSeconds": 60,
            "stabilitySeconds": 3, "temporaryPort": True,
            "cleanupAfterCheck": True, "repairOwner": "backend",
        },
        "workflowActions": {
            "requestField": "forwardedProps.workflowAction",
            "retryAdvice": {"requestField": "forwardedProps.retryAdvice", "actions": ["retry_code_review"],
                            "optional": True, "maxLength": MAX_BUILD_TASK_ADVICE_LENGTH,
                            "targetAuthority": "server-state.codeReviewRetry.target"},
            "values": {
                "start_testing": (
                    "用户从应用产物栏明确开始全应用测试；重新校验所有页面和接口完成状态，"
                    "以新 Thread/Run 读取磁盘进入 integration_test，不依赖开发聊天或旧 checkpoint。"
                ),
                "retry_failed_tasks": (
                    "旧失败恢复入口已停用；请刷新当前 Recovery Incident，"
                    "执行服务端签发的恢复动作。"
                ),
                "retry_code_review": (
                    "仅在 codeReviewRetry.available=true 时恢复失败的审查扫描或修复模型请求；"
                    "修复重试复用原问题快照和失败前轮次。"
                ),
                "build_task_plan_confirmation": (
                    "通过 clarificationAnswers 提交只读 Build 任务计划的 confirm/regenerate 动作；"
                    "abandon 走 plan control。"
                ),
                "test_phase_confirmation": (
                    "通过 clarificationAnswers.test_phase_confirmation 提交结构化 confirm 动作；"
                    "确认后恢复 test_phase_confirmation 并进入 integration_test。"
                ),
                "review_phase_confirmation": (
                    "通过 clarificationAnswers.review_phase_confirmation 提交 confirm 与 full/diff 审查模式；"
                    "确认后恢复 review_phase_confirmation 并进入 code_review。"
                ),
                "code_review_repair_confirmation": (
                    "通过 clarificationAnswers.code_review_repair_confirmation 提交结构化 repair_all 动作；"
                    "确认后恢复 code_review 子图并执行受限代码修复。"
                ),
                "acceptance_phase_confirmation": (
                    "通过 clarificationAnswers.acceptance_phase_confirmation 提交结构化 confirm 动作；"
                    "确认后恢复验收阶段确认并进入 acceptance 子图。"
                ),
                "start_revision": (
                    "批准当前 lifecycle 绑定的 workbench_plan_revision impact 后，"
                    "固定进入隔离正式草稿节点。"
                ),
                "start_technical_revision": (
                    "批准 workbench_plan_revision impact 后恢复原 planning checkpoint 的 technical_planning 节点，重新生成 TechnicalPlan。"
                ),
                "submit_revision_interaction": (
                    "提交绑定 changeId、lifecycle revision、interaction、artifact 和 draft hash "
                    "的 confirm/save/revise/discard 动作；客户端不能指定 Graph 节点。"
                ),
                "continue_revision_build": (
                    "消费任一 formal revision 的 TechnicalPlan 确认后签发的一次性 token，"
                    "application 目标直接进入工作区扫描，page/endpoint 目标先经过 API 字段映射门禁；"
                    "target、入口和构建范围均由 lifecycle 决定；token 绑定 application/change/thread/"
                    "TechnicalPlan hash/lifecycle revision/target；独立 application_planning 分支直接创建开发 execution，"
                    "主 Workflow 分支如携带有效来源 execution 则执行原子替换。"
                ),
            },
            "clientNodeSelectionAllowed": False,
        },
        "runCancellation": {
            "requestField": "forwardedProps.cancelRunId",
            "statuses": [
                "cancelled",
                "pending_confirmation",
                "not_running",
                "cancel_timeout",
            ],
            "semantics": "等待 server Task、同步 Agent/工具收尾和命令退出；超时不宣告停止，普通 Pause 的 authoritative PendingPlan 优先。",
            "waitTimeoutSeconds": 30,
        },
        "pendingOwnership": {
            "requestField": "forwardedProps.sessionId",
            "storageField": "draft_identity.owner_session_id",
            "workflowStorageField": "draft_identity.workflow_run_id",
            "refreshField": "extensions.planningRefresh.ownerSessionId",
            "semantics": "页面对话拥有 PendingPlan；PendingPlan 文件是刷新投影唯一 authority，同一对话可跨多个 Workflow Run，Regenerate 继承原 owner。",
            "draftIdentity": {
                "storageField": "draft_identity",
                "requestFields": ["planningRunId", "draftDigest"],
                "semantics": "服务端签发并精确绑定当前 PendingPlan；客户端不得自行构造或改写。",
            },
        },
        "planControl": {
            "requestField": "forwardedProps.planControlAction",
            "actions": ["stop", "end", "abandon"],
            "abandonIdentityFields": ["planningRunId", "draftDigest"],
            "abandonSemantics": "删除精确匹配的 PendingPlan，结束对应 Workflow execution；不取消 active Scheduler。",
            "endSemantics": "按精确 workspace/runId 停止全部相关工作后释放资源，超时保留锁；结束后不再提供原任务继续入口。",
            "stopSemantics": "保留当前 execution 的 thread/session 持有校验，只暂停并保留恢复所需的 lifecycle 记录。",
        },
        "clarificationModes": {
            "api_design_required": {
                "answerField": "clarificationAnswers.api_design_gate",
                "actions": ["refresh"],
                "semantics": "show-target-endpoint-mappings-on-first-entry-for-view-or-edit; refresh-rechecks-all-required-independent-mappings-and-continues-immediately-on-success",
            },
            "build_task_plan_confirmation": {
                "answerField": "clarificationAnswers.build_task_plan_confirmation",
                "actions": ["confirm", "regenerate"],
                "identityFields": ["planningRunId", "draftDigest"],
                "semantics": "confirm 精确提升 PendingPlan 为 FormalPlan；regenerate 精确消费旧 PendingPlan 后创建新 PlanningRun。",
            },
            "confirmed_baseline_error": {
                "code": "confirmed_baseline_invalid",
                "artifact": ".devagentstudio/plans/build-task-plan.json",
                "issueCode": "CONFIRMED_BASELINE_INVALID",
                "level": "pre_generation",
                "category": "platform",
                "retryable": False,
                "automaticRouting": False,
                "recovery": "人工修复并验证正式 ConfirmedPlan 后重新发起规划；回复不能豁免校验。",
            },
            "unit_test_confirmation": {
                "answerField": "clarificationAnswers.unit_test_confirmation",
                "answer": {"selected": ["run"], "values": ["run", "skip"]},
                "lifecycleInteraction": "unit_test_confirmation",
            },
            "frontend_performance_confirmation": {
                "answerField": "clarificationAnswers.frontend_performance_confirmation",
                "answer": {"selected": ["run"], "values": ["run", "skip"]},
                "lifecycleInteraction": "frontend_performance_confirmation",
            },
            "test_phase_confirmation": {
                "applicationGate": {
                    "field": "lifecycle.testEntryGate",
                    "requires": "全部页面和接口分别完成初次 Build 与开发阶段单元测试门禁",
                    "errorCode": "development_artifacts_incomplete",
                    "entitiesIncluded": False,
                },
                "answerField": "clarificationAnswers.test_phase_confirmation",
                "answer": {"action": "confirm"},
                "testTarget": {
                    "type": "page|endpoint|data_source|application",
                    "id": "稳定目标 ID",
                    "label": "显示名称",
                },
            },
            "review_phase_confirmation": {
                "answerField": "clarificationAnswers.review_phase_confirmation",
                "answer": {"action": "confirm", "reviewMode": "full|diff"},
                "lifecycleInteraction": "review_phase_confirmation",
            },
            "code_review_repair_confirmation": {
                "answerField": "clarificationAnswers.code_review_repair_confirmation",
                "answer": {"action": "repair_all"},
                "lifecycleInteraction": "code_review_repair_confirmation",
            },
            "acceptance_phase_confirmation": {
                "answerField": "clarificationAnswers.acceptance_phase_confirmation",
                "answer": {"action": "confirm"},
                "lifecycleInteraction": "acceptance_phase_confirmation",
            },
        },
        "skillSelection": {
            "requestField": "forwardedProps.selectedSkillNames",
            "stateField": "selectedSkillNames",
            "semantics": "selected-user-skills-are-force-loaded",
            "emptyBehavior": "all-enabled-user-skills-available-on-demand",
            "frontendBuiltinSkillsRetained": True,
            "forcedAgents": [
                "frontend",
                "data_source",
                "database",
                "repair_planner",
                "small_task",
                "workspace_assistant",
            ],
            "directChatModelNodesLoadSkills": False,
            "maxPromptBytes": 65536,
            "errors": [
                "invalid_selected_skills",
                "selected_skill_unavailable",
                "selected_skill_conflict",
                "selected_skills_context_too_large",
            ],
        },
        "eventProtocol": {
            "version": WORKFLOW_EVENT_PROTOCOL,
            "lifecycleProjection": {
                "customEventName": "application-lifecycle",
                "semantics": "emitted-immediately-after-persisted-revision",
                "mergeKey": "revision",
            },
            "developmentProcess": {
                "customEventName": "development-process",
                "nodes": ["prepare_build_tasks", "build", "feature_verification"],
                "statuses": ["running", "cleared"],
                "fields": ["runId", "nodeName", "attempt", "scope", "message", "summary", "rows"],
                "featureVerification": {"optionalFields": ["elapsedMs", "repairRound"],
                    "rowFields": ["id", "title", "status", "detail", "evidence"],
                    "optionalRowFields": ["unitAssertion", "guidance"],
                    "guidance": {"title": "string", "items": [{"label": "string", "text": "string"}]},
                    "rowStatuses": ["pending", "running", "repairing", "rechecking", "passed", "failed", "review", "conflict"]},
                "persistence": "client-memory-only-until-node-exits",
            },
            "eventTypes": [
                "workflow.run.started",
                "workflow.node.started",
                "workflow.node.progress",
                "workflow.node.completed",
                "code_review.scan",
                "code_review.repair",
                "code_review.build_checks",
                "agent-process",
                "development-process",
                "workflow.run.finished",
                "workflow.run.failed",
                "application-revision",
            ],
            "codeReviewScan": {
                "event": "code_review.scan",
                "stateField": "codeReviewScan",
                "fields": {
                    "status": "running",
                    "currentFile": "workspace-relative authorized source path",
                },
                "persistence": "ephemeral-run-state-only",
            },
            "revisionProjection": {
                "impactMode": "revision_impact_confirmation",
                "draftMode": "revision_draft_confirmation",
                "continuationField": "revisionContinuation",
                "completionEvent": "application-revision",
            },
            "agentProcess": {
                "name": PROCESS_EVENT_NAME,
                "optionalFields": {
                    "nodeName": "Stable workflow node name.",
                    "attempt": "One-based execution attempt; omitted by legacy sessions.",
                    "iterationKind": (
                        "initial_build|initial_unit_test|initial_unit_repair|initial_test|"
                        "repair_build|unit_retest|unit_repair_retest|retest|initial"
                    ),
                    "buildExecutionSlice": (
                        "Build-task snapshot attached to the matching build attempt; running "
                        "tasks may carry ephemeral activeToolActivity."
                    ),
                    "dagGeneration": (
                        "Compact prepare-build-tasks snapshot containing ordered generation "
                        "stages, bounded discriminated stage outputs, compatibility task/artifact "
                        "aliases, counts, and safe artifact labels."
                    ),
                    "workspaceInspection": (
                        "Safe inspect-workspace summary containing bounded counts, detected "
                        "stack, relative project roots and entrypoints, cache status, CRG node "
                        "and relation distributions, symbol previews, and warnings."
                    ),
                    "workspaceInspectionProgress": (
                        "Running bounded code-review-graph progress with stage, message, and "
                        "file/symbol/relation counters."
                    ),
                    "checks": {
                        "description": "Incremental unit-test or integration-test check snapshot.",
                        "item": {
                            "id": "stable check identifier",
                            "name": "display name",
                            "status": "running|passed|skipped|failed",
                            "required": "boolean",
                            "advisory": "boolean; advisory checks never block the quality gate",
                            "evidence": "brief sanitized evidence",
                            "activeToolActivity": (
                                "optional ephemeral latest sanitized file-tool activity for a "
                                "running frontend_test_generation or backend_test_generation check; "
                                "same callId is updated through running/completed/failed and cleared "
                                "when the generation check settles"
                            ),
                            "passed_tests": "optional non-negative integer for unit-test checks",
                            "total_tests": "optional non-negative integer for unit-test checks",
                            "performanceScores": (
                                "optional 0-100 Lighthouse category scores for "
                                "frontend_performance"
                            ),
                            "performanceMetrics": (
                                "optional Lighthouse core metrics (fcp/lcp/tbt/cls/si) for "
                                "frontend_performance"
                            ),
                            "reportPath": "optional absolute HTML report path",
                        },
                    }
                },
            },
        },
        "scan": {
            "node": "inspect_workspace",
            "label": "扫描工作区代码",
            "progressEvent": "workspace_inspection.progress",
            "fallback": "workspace_search",
        },
        "phases": [
            {"id": node_id, "label": label}
            for node_id, label in WORKFLOW_NODE_LABELS.items()
        ],
    }

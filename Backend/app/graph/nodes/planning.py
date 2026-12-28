
from app.branding import WORKSPACE_ARTIFACT_DIR
import json
import logging

from copy import deepcopy
from pathlib import Path
from typing import Any

from langgraph.config import get_stream_writer

from app.agents.main.document_sync import sync_project_plan_from_markdown
from app.agents.main.technical_plan_editor import TechnicalPlanCandidateError
from app.services.technical_planning_output import emit_technical_planning_activity, planning_step, validation_detail
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed, dependency_repair_key
from app.agents.main.technical_plan_line_repair import RepairLocationError
from app.agents.main.technical_plan_language import validate_technical_plan_chinese_prose
from app.agents.main.planner import (
    plan_project_with_chat_model,
    revise_project_plan_with_chat_model,
)
from app.graph.nodes.confirmation import user_confirmed_text
from app.graph.nodes.common import workspace_from_state
from app.graph.state import ProjectState
from app.services.generated_document_inclusion import write_generated_documents
from app.services.api_contract_validation import (
    validate_api_contract_consistency,
)
from app.services.project_plan import (
    apply_project_plan_datasource_policy,
    apply_project_plan_feedback,
    TECHNICAL_PLAN_ARTIFACT_TYPE,
    validate_technical_plan_api_contracts,
    validate_project_plan_datasource_policy,
)
from app.services.authorization_deliverability import (
    authorization_deliverability_errors,
    authorization_deliverability_report,
)
from app.services.application_lifecycle import load_application_lifecycle
from app.services.application_config import read_application_config
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from app.services.entity_table_binding import bind_plan_entity_tables
from app.services.entity_display_language import validate_entity_display_language
from app.services.data_source_policy import workspace_uses_builtin_database
from app.services.product_plan import (
    deleted_page_ids_from_spec,
    require_current_product_plan,
)
from app.services.page_dependencies import (
    close_page_action_endpoint_dependencies,
    validate_project_plan_dependencies,
)
from app.services.page_implementation_contract import (
    attach_page_implementation_contracts,
    materialize_technical_plan_runtime,
    validate_page_implementation_contracts,
)
from app.tools.ask_user import AskUserQuestion, build_ask_user_payload
from app.workspace.plan_documents import (
    edited_project_plan_markdown,
    project_plan_json_path,
    project_plan_markdown_path,
    technical_plan_json_path,
    commit_technical_plan_document,
    current_technical_plan_json_path,
    write_project_plan_document,
)

logger = logging.getLogger("uvicorn.error")
_TECHNICAL_PLAN_GENERATION_ATTEMPTS = 3


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """过滤列表中的字典项，供规划节点读取当前契约集合。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _planning_token_callback(token: str) -> None:
    """将规划模型流式 token 转发到 LangGraph custom stream。"""

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "llm.token", "token": token, "node": "project_planning"})


def _planning_phase(state: ProjectState) -> str:
    """区分创建流程的开发技术规划与主工作流项目计划阶段。"""

    return (
        "technical_planning"
        if state.get("workflow_scope") == "application_planning"
        else "project_planning"
    )


def _is_workbench_technical_plan_revision(state: ProjectState) -> bool:
    """从服务端 lifecycle 判定当前节点是否属于工作台 TechnicalPlan 正式修订。"""

    workspace = workspace_from_state(state)
    if not workspace:
        return False
    lifecycle = load_application_lifecycle(workspace)
    active = lifecycle.active_formal_revision if lifecycle is not None else None
    return bool(
        active is not None
        and active.formal_branch.value == "workbench_plan_revision"
    )


def _application_planning_interaction(state: ProjectState) -> dict[str, Any]:
    """读取当前创建规划的结构化 TechnicalPlan 动作。"""

    value = state.get("application_planning_interaction")
    return value if isinstance(value, dict) and value else {}


def _planning_request(state: ProjectState, interaction: dict[str, Any]) -> str:
    """选择技术规划请求，创建流程只使用结构化交互提供的文本。"""

    if state.get("workflow_scope") == "application_planning" and interaction:
        return str(interaction.get("request") or "").strip()
    return str(state.get("request") or "")


def _technical_ui_manifest(value: object) -> dict:
    """移除 UI TSX 正文，只向技术规划模型提供路径、哈希和控件索引。"""

    designs = value if isinstance(value, dict) else {}
    pages = designs.get("pages") if isinstance(designs.get("pages"), list) else []
    return {
        "schema_version": designs.get("schema_version"),
        "confirmation_status": designs.get("confirmation_status"),
        "product_plan_sha256": designs.get("product_plan_sha256"),
        "pages": [
            {
                key: page.get(key)
                for key in (
                    "pageId",
                    "page_key",
                    "preview_path",
                    "code_path",
                    "code_sha256",
                    "bindings",
                    "verification",
                    "status",
                )
                if page.get(key) is not None
            }
            for page in pages
            if isinstance(page, dict)
        ],
    }


def _technical_planning_requirement_spec(
    state: ProjectState,
    requirement_spec: dict,
) -> dict:
    """注入已确认 ProductPlan，并从技术规划输入中移除需求实体。"""

    if state.get("workflow_scope") != "application_planning":
        return requirement_spec
    product_plan = state.get("product_plan")
    if (
        not isinstance(product_plan, dict)
        or product_plan.get("confirmation_status") != "confirmed"
    ):
        raise ValueError("TechnicalPlan 必须基于已确认 ProductPlan 生成。")
    technical_input = {
        key: value
        for key, value in requirement_spec.items()
        if key != "entities"
    }
    application_file = Path(workspace_from_state(state)) / WORKSPACE_ARTIFACT_DIR / "application.json"
    try:
        application_config = json.loads(application_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("TechnicalPlan 缺少有效 application.json。") from exc
    return {
        **technical_input,
        "pages": product_plan.get("pages", requirement_spec.get("pages", [])),
        "confirmed_product_plan": product_plan,
        "technical_plan_generation_mode": "whole",
        "technical_plan_generation_workspace": workspace_from_state(state),
        "application_config": application_config,
    }


def _attach_technical_plan_contracts(
    state: ProjectState,
    plan: dict,
) -> dict:
    """为当前 TechnicalPlan 写入上游哈希；实现契约只在运行时编译。"""

    if state.get("workflow_scope") != "application_planning":
        return plan
    product_plan = state.get("product_plan")
    ui_designs = state.get("ui_designs") or {}
    if not isinstance(product_plan, dict):
        raise ValueError("TechnicalPlan 缺少 ProductPlan 输入。")
    closed_plan = {
        **plan,
        "pages": close_page_action_endpoint_dependencies(
            [page for page in plan.get("pages", []) if isinstance(page, dict)],
            [
                contract
                for contract in plan.get("api_contracts", [])
                if isinstance(contract, dict)
            ],
        ),
    }
    bound_plan = bind_plan_entity_tables(
        closed_plan, read_application_config(workspace_from_state(state)),
    )
    return attach_page_implementation_contracts(bound_plan, product_plan, ui_designs)


def _technical_plan_contract_errors(
    state: ProjectState,
    plan: dict,
) -> list[str]:
    """校验 TechnicalPlan 页面实现契约，并保留错误供模型自动修复。"""

    if state.get("workflow_scope") != "application_planning":
        return []
    product_plan = state.get("product_plan")
    ui_designs = state.get("ui_designs") or {}
    if not isinstance(product_plan, dict):
        return ["TechnicalPlan 缺少 ProductPlan 输入。"]
    requirement_spec = state.get("requirement_spec")
    errors = validate_page_implementation_contracts(plan, product_plan, ui_designs)
    if isinstance(requirement_spec, dict):
        report = authorization_deliverability_report(
            plan.get("authorization_manifest"),
            requirement_spec,
            product_plan,
            (
                plan.get("api_contracts")
                if isinstance(plan.get("api_contracts"), list)
                else []
            ),
            plan.get("pages") if isinstance(plan.get("pages"), list) else [],
            (
                plan.get("page_implementation_contracts")
                if isinstance(plan.get("page_implementation_contracts"), list)
                else []
            ),
            application_config=read_application_config(workspace_from_state(state)),
        )
        errors.extend(authorization_deliverability_errors(report))
    return errors


def _planning_artifact_fields(
    state: ProjectState,
    plan: dict,
    project_plan_path: str,
) -> dict:
    """原文已提交，复用同一份结果，避免重新排版覆盖。"""

    if state.get("workflow_scope") != "application_planning":
        return {}
    from app.workspace.technical_plan_documents import read_technical
    document = read_technical(Path(project_plan_path))
    return {
        "technical_plan": document.plan,
        "technical_plan_source_sha256": document.digest,
        "technical_plan_json_path": project_plan_path,
        "project_plan_path": project_plan_path,
    }


def _planning_confirmation_payload(state: ProjectState, plan: dict) -> dict:
    """按业务范围返回产品可见或开发可见的计划确认载荷。"""

    if state.get("workflow_scope") == "application_planning":
        return _technical_plan_confirmation_payload(plan)
    return _project_plan_confirmation_payload(plan)


def _technical_plan_confirmation_payload(technical_plan: dict) -> dict:
    """构造只面向开发审核的 TechnicalPlan 确认载荷。"""

    payload = build_ask_user_payload(
        [
            AskUserQuestion(
                header="技术规划确认",
                question=(
                    "请由开发角色确认技术架构、数据来源、API、Schema、详细设计和页面 endpoint 引用。"
                    "正确时回复“确认技术规划，继续”；需要调整时直接写出技术修改意见。"
                ),
                type="text",
                placeholder="例如：确认技术规划，继续 / 为订单列表补充分页接口。",
            )
        ]
    )
    payload["mode"] = "technical_plan_confirmation"
    payload["message"] = "请由开发角色确认技术规划后再进入工作区。"
    payload["plan_summary"] = technical_plan.get("artifact_type", "technical-plan")
    return payload


def _planning_confirmed_payload(state: ProjectState, plan: dict) -> dict:
    """按业务范围返回计划已确认载荷。"""

    if state.get("workflow_scope") == "application_planning":
        return {
            "mode": "technical_plan_confirmation",
            "status": "clear",
            "question_schema": "gemini_cli.ask_user.v1",
            "questions": [],
            "assumptions": [],
            "message": "技术规划已由开发角色确认，可以进入工作区。",
            "plan_summary": plan.get("artifact_type", "technical-plan"),
        }
    return _project_plan_confirmed_payload(plan)


def project_planning(state: ProjectState) -> dict:
    """生成或确认 ProjectPlan/TechnicalPlan。"""

    phase = _planning_phase(state)
    interaction = _application_planning_interaction(state)
    application_planning_scope = state.get("workflow_scope") == "application_planning"
    request = _planning_request(state, interaction)
    action = str(interaction.get("action") or "")
    if state.get("workflow_scope") == "application_planning":
        requirement_spec = state.get("requirement_spec")
        if not isinstance(requirement_spec, dict):
            raise ValueError("TechnicalPlan 必须读取已确认的 RequirementSpec。")
        product_plan = require_current_product_plan(
            state.get("product_plan"), requirement_spec,
            # 本轮删除的页面只作为清理依据保留，内容取自上一轮，不按交付标准校验。
            deleted_page_ids=deleted_page_ids_from_spec(
                requirement_spec, state.get("requirement_spec_diff")
            ),
        )
        if product_plan.get("confirmation_status") != "confirmed":
            raise ValueError("TechnicalPlan 必须基于已确认 ProductPlan 生成。")
    existing_plan = (
        state.get("technical_plan")
        if state.get("workflow_scope") == "application_planning"
        else state.get("project_plan")
    )
    workbench_revision = _is_workbench_technical_plan_revision(state)
    if workbench_revision and not (
        isinstance(existing_plan, dict) and bool(existing_plan)
    ):
        raise ValueError(
            "workbench_plan_revision 缺少当前正式 TechnicalPlan baseline，拒绝从零重新生成。"
        )
    repair_seed = state.get("technical_plan_repair_candidate")
    repair_errors = state.get("technical_plan_repair_errors")
    clarification = state.get("clarification")
    resume_failed_candidate = (
        phase == "technical_planning"
        and action == "revise"
        and isinstance(clarification, dict)
        and clarification.get("mode") == "technical_plan_generation_error"
        and isinstance(repair_seed, dict)
        and bool(repair_seed)
    )
    if resume_failed_candidate:
        # 外部“重新生成”继续修复服务端 checkpoint 中的失败候选，不从零重复生成。
        existing_plan = repair_seed
    if isinstance(existing_plan, dict):
        from app.services.template_reconcile.desired import is_frontend_only_workspace

        existing_plan = apply_project_plan_datasource_policy(
            existing_plan,
            frontend_only=is_frontend_only_workspace(workspace_from_state(state)),
        )
    if (
        isinstance(existing_plan, dict)
        and existing_plan.get("confirmation_status") == "pending_user_confirmation"
        and not _has_explicit_user_submission(state)
    ):
        pending_errors: list[str] = []
        if phase == "technical_planning":
            existing_plan = _attach_technical_plan_contracts(state, existing_plan)
            pending_errors = _project_plan_validation_errors(
                existing_plan,
                state,
            )
        return {
            "phase": phase,
            "status": "requires_user_input",
            "project_plan": existing_plan,
            **(
                {"technical_plan": existing_plan}
                if phase == "technical_planning"
                else {}
            ),
            "project_plan_path": state.get("project_plan_path", ""),
            "project_plan_json_path": state.get("project_plan_json_path", ""),
            "technical_plan_json_path": state.get("technical_plan_json_path", ""),
            "clarification": (
                _project_plan_dependency_error_payload(pending_errors)
                if pending_errors
                else _planning_confirmation_payload(state, existing_plan)
            ),
            "timeline": [phase],
        }
    if existing_plan and (
        action == "confirm"
        if application_planning_scope
        else _user_confirmed_project_plan(request)
    ):
        edited_markdown = (
            None
            if phase == "technical_planning"
            else edited_project_plan_markdown(state, existing_plan)
        )
        synchronized_plan = (
            sync_project_plan_from_markdown(
                existing_plan,
                state.get("requirement_spec", {}),
                edited_markdown,
            )
            if edited_markdown is not None
            else existing_plan
        )
        project_plan = {
            **apply_project_plan_feedback(
                synchronized_plan,
                request,
            ),
            "confirmation_status": "confirmed",
        }
        project_plan = _attach_technical_plan_contracts(state, project_plan)
        validation_errors = _project_plan_validation_errors(
            project_plan,
            state,
        )
        if phase == "technical_planning":
            # 确认只发布已审阅的原稿，校验失败时仍停在原门，不让模型代替用户改稿。
            if validation_errors:
                return {"phase": phase, "status": "requires_user_input",
                        "clarification": _project_plan_dependency_error_payload(validation_errors)}
            from app.graph.nodes.technical_plan_edit import current_technical_draft
            original = current_technical_draft(state)
            path = commit_technical_plan_document(state, project_plan, expected_source=original.digest,
                                                  expected_plan=original.plan)
            return {"phase": phase, "status": "completed", "project_plan": project_plan,
                    "project_plan_json_path": path, **_planning_artifact_fields(state, project_plan, path),
                    "clarification": _planning_confirmed_payload(state, project_plan), "timeline": [phase]}
        if validation_errors:
            repaired_plan, remaining_errors = _repair_project_plan_validation_errors(
                project_plan,
                validation_errors,
                state=state,
                repair_attempts=_TECHNICAL_PLAN_GENERATION_ATTEMPTS,
            )
            repaired_path = write_generated_documents(
                state, [project_plan_markdown_path(state)],
                write_project_plan_document, state, repaired_plan,
            )
            return {
                "phase": phase,
                "status": "requires_user_input",
                "project_plan": repaired_plan,
                "project_plan_path": repaired_path,
                "project_plan_json_path": _project_plan_json_path_for_state(state),
                **_planning_artifact_fields(state, repaired_plan, repaired_path),
                "clarification": (
                    _project_plan_dependency_error_payload(remaining_errors)
                    if remaining_errors
                    else _planning_confirmation_payload(state, repaired_plan)
                ),
                "timeline": [phase],
            }
        # 完整提交当前产物，确认后的数据源类型和实现边界保持一致。
        project_plan_path = write_project_plan_document(state, project_plan)
        return {
            "phase": phase,
            "status": "completed",
            "project_plan": project_plan,
            "project_plan_path": project_plan_path,
            "project_plan_json_path": _project_plan_json_path_for_state(state),
            **_planning_artifact_fields(state, project_plan, project_plan_path),
            "clarification": _planning_confirmed_payload(state, project_plan),
            "technical_plan_repair_candidate": {},
            "technical_plan_repair_errors": [],
            "timeline": [phase],
        }

    requirement_spec = state["requirement_spec"]
    requirement_spec = _technical_planning_requirement_spec(state, requirement_spec)
    if existing_plan and request:
        requirement_spec = {
            **requirement_spec,
            "planning_adjustment_request": request,
        }
        if phase == "technical_planning" and not resume_failed_candidate:
            logger.info(
                "technical_plan_revision_generation baseline_present=true "
                "adjustment_present=true"
            )
    if phase == "technical_planning":
        generation_fragments = {}
        if existing_plan and not resume_failed_candidate:
            from app.workspace.technical_plan_documents import read_technical
            source = read_technical(current_technical_plan_json_path(state)).text
            if source:
                generation_fragments["source"] = source
                requirement_spec["technical_plan_repair_source"] = source
            else:
                from app.agents.main.legacy_planning import technical_context
                requirement_spec["legacy_technical_context"] = technical_context(existing_plan)
                existing_plan = None
        project_plan, validation_errors, failed_candidate = (
            _generate_valid_technical_plan(
                state,
                requirement_spec,
                existing_plan if isinstance(existing_plan, dict) else None,
                initial_errors=(
                    [str(error) for error in repair_errors]
                    if resume_failed_candidate and isinstance(repair_errors, list)
                    else None
                ),
                generation_fragments=generation_fragments,
            )
        )
        if project_plan is None:
            return {
                "phase": phase,
                "status": "requires_user_input",
                "clarification": _technical_plan_generation_error_payload(
                    validation_errors
                ),
                "technical_plan_repair_candidate": failed_candidate or {},
                "technical_plan_repair_errors": validation_errors[:12],
                "technical_plan_generation_input_sha256": generation_fragments.get("input_sha256", ""),
                "timeline": [phase],
            }
    else:
        project_plan = plan_project_with_chat_model(
            requirement_spec,
            **({"existing_plan": existing_plan} if existing_plan else {}),
            on_token=_planning_token_callback,
        )
        project_plan = apply_project_plan_feedback(
            project_plan,
            request,
        )
        project_plan = _attach_technical_plan_contracts(state, project_plan)
        project_plan["confirmation_status"] = "pending_user_confirmation"
        validation_errors = _project_plan_validation_errors(
            project_plan,
            state,
        )
        if validation_errors:
            project_plan, validation_errors = _repair_project_plan_validation_errors(
                project_plan,
                validation_errors,
                state=state,
                repair_attempts=1,
            )
    project_plan_path = commit_technical_plan_document(
        state, project_plan, text=generation_fragments["source"],
    ) if phase == "technical_planning" else write_generated_documents(
        state, [project_plan_markdown_path(state)],
        write_project_plan_document, state, project_plan,
    )
    if phase == "technical_planning" and workspace_from_state(state):
        TechnicalPlanFragmentStore(workspace_from_state(state)).clear(generation_fragments.get("input_sha256", ""))
    clarification = (
        _project_plan_dependency_error_payload(validation_errors)
        if validation_errors
        else _planning_confirmation_payload(state, project_plan)
    )

    return {
        "phase": phase,
        "status": "requires_user_input",
        "project_plan": project_plan,
        "project_plan_path": project_plan_path,
        "project_plan_json_path": _project_plan_json_path_for_state(state),
        **_planning_artifact_fields(state, project_plan, project_plan_path),
        "clarification": clarification,
        "technical_plan_repair_candidate": {},
        "technical_plan_repair_errors": [],
        "technical_plan_generation_input_sha256": "",
        "timeline": [phase],
    }


def _project_plan_json_path_for_state(state: ProjectState) -> str:
    if state.get("workflow_scope") == "application_planning":
        return str(
            state.get("technical_plan_json_path") or technical_plan_json_path(state)
        )
    return str(state.get("project_plan_json_path") or project_plan_json_path(state))


def _project_plan_confirmation_payload(project_plan: dict) -> dict:
    payload = build_ask_user_payload(
        [
            AskUserQuestion(
                header="计划确认",
                question=(
                    "请确认已生成的项目规划书是否正确。"
                    "如果正确，请回复“正确，继续”；"
                    "如果需要调整，请直接写出要修改的架构、API、页面、数据源、权限或验收标准。"
                ),
                type="text",
                placeholder="例如：正确，继续 / 需要增加库存盘点页面和盘点记录数据源。",
            )
        ]
    )
    payload["mode"] = "project_plan_confirmation"
    payload["message"] = "请确认项目计划后再继续页面/接口细节设计。"
    payload["plan_summary"] = project_plan.get("app", {}).get("name", "未命名应用")
    return payload


def _project_plan_dependency_error_payload(errors: list[str]) -> dict:
    """要求用户修订 ProjectPlan 中无法自动修复的依赖或 API 契约缺口。"""

    error_summary = _project_plan_dependency_error_summary(errors)
    payload = build_ask_user_payload(
        [
            AskUserQuestion(
                header="计划一致性校验",
                question=(
                    "系统已自动尝试修复项目计划中的页面依赖和 API 契约，但仍有无法安全推断的问题。"
                    f"{error_summary}"
                    "请补充业务决策后，我会重新生成项目计划；无需手动编辑 JSON。"
                ),
                type="text",
                placeholder="例如：为入职表单补充 create endpoint，并修正页面路由。",
            )
        ]
    )
    payload["mode"] = "project_plan_dependency_validation_error"
    payload["message"] = "项目计划自动修复后仍未通过一致性校验，页面设计未开始。"
    payload["errors"] = errors
    return payload


def _technical_plan_generation_error_payload(errors: list[str]) -> dict:
    """技术规划校验失败后保留诊断，不把未通过的原稿写入正式产物。"""

    return {
        "mode": "technical_plan_generation_error",
        "status": "requires_user_input",
        "message": "技术规划自动修复后仍未通过校验。",
        "errors": [str(error).strip() for error in errors if str(error).strip()][:8],
        "questions": [],
    }


def _project_plan_dependency_error_summary(errors: list[str]) -> str:
    """把计划一致性错误压缩成用户可见的简短问题清单。"""

    visible_errors = [str(error).strip() for error in errors if str(error).strip()][:5]
    if not visible_errors:
        return ""
    return "当前剩余问题：" + "；".join(visible_errors) + "。"


def _project_plan_validation_errors(
    project_plan: dict,
    state: ProjectState | None = None,
) -> list[str]:
    """汇总 ProjectPlan 通用错误及创建流程的 TechnicalPlan 页面契约错误。"""

    from app.services.template_reconcile.desired import is_frontend_only_workspace

    frontend_only = bool(state and is_frontend_only_workspace(workspace_from_state(state)))
    content_errors = []
    if project_plan.get("artifact_type") == TECHNICAL_PLAN_ARTIFACT_TYPE:
        from app.services.technical_plan_changeset import revision_document
        from app.services.technical_plan_content_changes import technical_plan_content_errors

        content_errors = technical_plan_content_errors(
            project_plan,
            state.get("product_plan") if state else None,
            frontend_only=frontend_only,
        )
        if content_errors:
            return content_errors
        # 删除记录只供开发清理与展示，完整业务校验必须针对最终存活内容。
        project_plan = {**project_plan, **revision_document(project_plan)}
    validation_plan = project_plan
    if (
        state is not None
        and state.get("workflow_scope") == "application_planning"
        and project_plan.get("artifact_type") == TECHNICAL_PLAN_ARTIFACT_TYPE
        and isinstance(state.get("requirement_spec"), dict)
        and isinstance(state.get("product_plan"), dict)
    ):
        validation_plan = materialize_technical_plan_runtime(
            project_plan,
            state["requirement_spec"],
            state["product_plan"],
            state.get("ui_designs") or {},
        )
    errors = [
        *validate_project_plan_dependencies(validation_plan),
        *validate_api_contract_consistency(validation_plan),
        *validate_project_plan_datasource_policy(validation_plan, frontend_only=frontend_only),
        *validate_entity_display_language(project_plan, builtin=bool(
            state and workspace_from_state(state)
            and workspace_uses_builtin_database(workspace_from_state(state))
        )),
    ]
    # 确认前核对接口、字段引用和分页规则。
    if (
        state is not None
        and state.get("workflow_scope") == "application_planning"
        and project_plan.get("artifact_type") == TECHNICAL_PLAN_ARTIFACT_TYPE
        and isinstance(state.get("requirement_spec"), dict)
    ):
        errors.extend(validate_technical_plan_chinese_prose(project_plan))
        errors.extend(
            validate_technical_plan_api_contracts(project_plan)
        )
        # 4E 必须读取运行时物化的 PageImplementationContract；正式 TechnicalPlan 不持久化该派生字段。
        errors.extend(_technical_plan_contract_errors(state, validation_plan))
    return list(dict.fromkeys(str(error).strip() for error in errors if str(error).strip()))


def _repair_technical_plan_candidate(
    state: ProjectState,
    requirement_spec: dict,
    errors: list[str],
    fragments: dict,
    *,
    attempts: int = _TECHNICAL_PLAN_GENERATION_ATTEMPTS,
) -> dict:
    """最终业务校验返回全部诊断，复用完整原稿上的二次修改和纠错流程。"""
    from app.agents.main import planner
    from app.agents.main.technical_plan_diagnostics import WholePlanIssues
    from app.agents.main.technical_plan_generation_repair import repair_generated_plan
    from app.agents.main.technical_plan_line_repair import retain
    from app.agents.main.technical_plan_whole import validate_source
    from app.workspace.technical_plan_documents import prepare_technical
    from app.workspace.technical_plan_source import parse_source, preamble

    source = fragments.get("source") or requirement_spec.get("technical_plan_repair_source")
    if not source:
        raise ValueError(f"缺少可定位的技术规划原文，已停止自动修复。{errors[0]}")
    product = requirement_spec["confirmed_product_plan"]
    enabled = bool((requirement_spec.get("application_config") or {}).get("auth", {}).get("enable"))

    def with_architecture(text: str, plan: dict) -> str:
        """若首轮在平台填充架构前失败，补上平台表头，保留模型正文的所有原始字符。"""
        newline = "\r\n" if "\r\n" in text else "\n"
        placeholder = preamble({}).replace("\n", newline)
        if text.startswith(placeholder):
            return preamble(plan["architecture"]).replace("\n", newline) + text[len(placeholder):]
        return text

    def check(text: str) -> dict:
        """按生成时的规则重编译整篇，再运行完整业务校验及正文一致性检查。"""
        parsed = parse_source(text)
        validate_source(parsed, product, enabled)
        plan = planner._materialize_technical_plan_candidate(requirement_spec, parsed)
        plan = apply_project_plan_feedback(plan, requirement_spec.get("planning_adjustment_request", ""))
        plan = _attach_technical_plan_contracts(state, plan)
        plan["confirmation_status"] = "pending_user_confirmation"
        diagnostics = _project_plan_validation_errors(plan, state)
        if diagnostics:
            # 独立错误保持分项，便于下一轮识别已解决的问题。
            raise WholePlanIssues(text, product, diagnostics)
        prepare_technical(plan, with_architecture(text, plan))
        return plan

    def remember(text: str) -> None:
        """与生成片段共用输入指纹，失败续修仍读取这一版原文。"""
        retain(fragments, requirement_spec.get("technical_plan_generation_workspace", ""), "final", text)
        fragments["source"] = text

    plan, text = repair_generated_plan(
        source, errors, requirement=requirement_spec, check=check, remember=remember,
        body_only=False, attempts=attempts,
    )
    remember(with_architecture(text, plan))
    return plan


def _generate_valid_technical_plan(
    state: ProjectState,
    requirement_spec: dict,
    existing_plan: dict | None,
    *,
    initial_errors: list[str] | None = None,
    generation_fragments: dict[str, Any] | None = None,
) -> tuple[dict | None, list[str], dict | None]:
    """生成只执行一次。完整输出的诊断走定点修复，明确截断才允许拆分。"""
    current_plan = deepcopy(existing_plan)
    fragments = generation_fragments if generation_fragments is not None else {}
    remaining_errors = list(initial_errors or [])
    base_feedback = str(requirement_spec.get("planning_adjustment_request") or "").strip()
    dependency_repairs: dict[str, int] = {}
    while True:
        try:
            if not current_plan or (base_feedback and not remaining_errors):
                current_plan = plan_project_with_chat_model(
                    requirement_spec,
                    **({"existing_plan": current_plan} if current_plan else {}),
                    on_token=_planning_token_callback,
                    generation_fragments=fragments,
                )
                current_plan = apply_project_plan_feedback(current_plan, base_feedback)
            elif remaining_errors and current_plan.get("artifact_type") != TECHNICAL_PLAN_ARTIFACT_TYPE:
                break
            with planning_step("validate", "业务规则及字段引用") as errors:
                current_plan = _attach_technical_plan_contracts(state, current_plan)
                current_plan["confirmation_status"] = "pending_user_confirmation"
                remaining_errors = _project_plan_validation_errors(current_plan, state)
                errors.extend(remaining_errors)
                if not remaining_errors:
                    if fragments.get("source"):
                        from app.workspace.technical_plan_documents import prepare_technical
                        prepare_technical(current_plan, fragments["source"])
                    return current_plan, [], None
        except PlanningFragmentFailed as exc:
            fragments["unlocated"] = exc.unlocated
            if exc.exhausted:
                fragments["repair_progress"] = exc.advanced
                fragments["repair_isolated"] = exc.isolated
            return None, [str(exc)], current_plan
        except (TypeError, ValueError) as exc:
            remaining_errors = [str(exc)]
            repair_key = dependency_repair_key(exc)
            if repair_key is not None:
                count = dependency_repairs.get(repair_key, 0) + 1
                dependency_repairs[repair_key] = count
                if count < _TECHNICAL_PLAN_GENERATION_ATTEMPTS:
                    continue
                return None, remaining_errors, current_plan
            if isinstance(exc, TechnicalPlanCandidateError):
                # 候选在进入业务校验前就可能被平台拒绝，也要在修复前给出本次诊断。
                emit_technical_planning_activity(
                    "技术规划候选校验未通过", step="validate", status="failed",
                    detail=validation_detail(exc.__cause__ or exc),
                )
                current_plan = exc.candidate
            if not current_plan:
                return None, remaining_errors, None
        break
    try:
        return _repair_technical_plan_candidate(state, requirement_spec, remaining_errors, fragments), [], None
    except (TypeError, ValueError) as exc:
        fragments["unlocated"] = isinstance(exc, RepairLocationError)
        if hasattr(exc, "advanced"):
            fragments["repair_progress"] = exc.advanced
            fragments["repair_isolated"] = exc.isolated and not fragments["unlocated"]
        return None, [str(exc)], current_plan


def _repair_technical_plan_validation_errors(
    state: ProjectState,
    project_plan: dict,
    errors: list[str],
    *,
    repair_attempts: int,
) -> tuple[dict, list[str]]:
    """保留已确认上游上下文，对 TechnicalPlan 执行有界生成、编译和复验循环。"""

    requirement_spec = state.get("requirement_spec")
    if not isinstance(requirement_spec, dict):
        return project_plan, ["TechnicalPlan 必须读取已确认的 RequirementSpec。"]
    technical_requirement = _technical_planning_requirement_spec(
        state,
        requirement_spec,
    )
    # 确认动作本身不是修改意见，沿用技术事务已冻结的业务要求及其既有优先级。
    from app.graph.nodes.application_technical_planning import _technical_request

    original_request = _technical_request(state)
    technical_requirement = {
        **technical_requirement,
        "planning_adjustment_request": original_request,
    }
    if not errors or repair_attempts <= 0:
        return project_plan, errors
    try:
        repaired = _repair_technical_plan_candidate(
            state, technical_requirement, errors, {"source": state.get("technical_plan_candidate_markdown")},
            attempts=repair_attempts,
        )
        return repaired, []
    except (TypeError, ValueError) as exc:
        return project_plan, [str(exc)]


def _repair_project_plan_validation_errors(
    project_plan: dict,
    errors: list[str],
    *,
    state: ProjectState | None = None,
    repair_attempts: int = 1,
) -> tuple[dict, list[str]]:
    """按流程类型把确定性错误回灌给规划模型，并限制自动修订次数。"""

    if state is not None and state.get("workflow_scope") == "application_planning":
        return _repair_technical_plan_validation_errors(
            state,
            project_plan,
            errors,
            repair_attempts=repair_attempts,
        )

    feedback = (
        "系统计划一致性校验失败，请在本次重新生成中完整修复以下问题：\n"
        + "\n".join(f"- {error}" for error in errors)
    )
    repaired = revise_project_plan_with_chat_model(
        project_plan,
        feedback,
        on_token=_planning_token_callback,
    )
    repaired["confirmation_status"] = "pending_user_confirmation"
    return repaired, _project_plan_validation_errors(repaired, state)


def _project_plan_confirmed_payload(project_plan: dict) -> dict:
    return {
        "mode": "project_plan_confirmation",
        "status": "clear",
        "question_schema": "gemini_cli.ask_user.v1",
        "questions": [],
        "assumptions": [],
        "message": "项目计划已由用户确认，可以继续后续流程。",
        "plan_summary": project_plan.get("app", {}).get("name", "未命名应用"),
    }


def _user_confirmed_project_plan(request: str) -> bool:
    return user_confirmed_text(
        request,
        positive_signals=("正确", "没问题", "继续", "可以继续", "无误", "确认"),
        negative_signals=(
            "不正确",
            "需要修改",
            "要修改",
            "请修改",
            "想修改",
            "修改一下",
            "去修改",
            "重新修改",
            "需要调整",
            "要调整",
            "请调整",
            "调整一下",
            "需要补充",
            "要补充",
            "请补充",
            "补充一下",
            "不对",
        ),
    )


def _has_explicit_user_submission(state: ProjectState) -> bool:
    """创建规划只接受原生中断恢复写入的计划交互。"""

    return state.get("workflow_scope") != "application_planning" or bool(
        state.get("application_planning_interaction")
    )

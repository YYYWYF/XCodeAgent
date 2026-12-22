
from app.branding import WORKSPACE_ARTIFACT_DIR
import json
import re
import logging
from copy import deepcopy
from pathlib import Path
from typing import Any

from langgraph.config import get_stream_writer

from app.agents.main.document_sync import sync_requirement_spec_from_markdown
from app.agents.main.requirements_analyzer import (
    MAX_REQUIREMENT_CLARIFICATION_ROUNDS,
    analyze_requirements_with_chat_model,
)
from app.graph.nodes.common import workspace_from_state
from app.graph.nodes.confirmation import (
    extract_confirmation_answer,
    user_confirmed_text,
    user_requested_changes_text,
)
from app.graph.state import ProjectState
from app.services.generated_document_inclusion import write_generated_documents
from app.services.data_source_policy import (
    apply_authoritative_datasource_type,
    datasource_type_from_artifact,
)
from app.services.requirement_spec import (
    apply_requirement_spec_editor_changes,
    validate_authorization_requirements,
    validate_requirement_spec_confirmation_readiness,
)
from app.services.requirement_spec_carryover import read_requirement_spec_carryover
from app.services.requirement_spec_merger import (
    merge_requirement_spec,
    prune_unbased_deleted_pages,
    strip_change_status,
)
from app.tools.ask_user import (
    clear_clarification,
)
from app.workspace.spec_documents import (
    confirmed_requirement_spec_json_path,
    edited_requirement_spec_markdown,
    load_requirement_spec_json,
    requirement_spec_draft_json_path,
    requirement_spec_draft_markdown_path,
    requirement_spec_markdown_path,
    synchronize_requirement_spec_markdown_datasource_types,
    workflow_artifact_root,
    workspace_root,
    write_confirmed_requirement_spec_document,
    write_requirement_spec_draft_document,
)

logger = logging.getLogger("uvicorn.error")


def _clarification_round(state: dict) -> int:
    """读取并限制当前 RequirementSpec 已完成的澄清轮数。"""

    try:
        value = int(state.get("requirements_clarification_round", 0) or 0)
    except (TypeError, ValueError):
        value = 0
    return max(0, min(value, MAX_REQUIREMENT_CLARIFICATION_ROUNDS))


def _llm_token_callback(token: str) -> None:
    """将 LLM 流式 token 转发到 LangGraph custom stream。"""

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "llm.token", "token": token, "node": "requirements"})


def formal_requirement_baseline(state: ProjectState) -> dict[str, Any]:
    """读取本迭代正式需求基线，不把上一次待确认草稿当作删除依据。"""

    workspace = workspace_from_state(state)
    if workspace:
        carried = read_requirement_spec_carryover(workspace)
        if isinstance(carried, dict):
            return carried
    formal_path = confirmed_requirement_spec_json_path(state)
    if formal_path.is_file():
        loaded = load_requirement_spec_json(formal_path)
        if isinstance(loaded, dict):
            return loaded
    return {}


def prepare_requirement_spec_confirmation(
    state: ProjectState,
    existing_spec: dict[str, Any],
    *,
    datasource_type: str,
) -> tuple[dict[str, Any], str | None]:
    """同步并校验待确认 RequirementSpec，只返回内存候选，不提前写入正式文件。"""

    editor_changes = state.get("edited_requirement_spec")
    current_document_path = str(state.get("requirement_spec_path") or "").strip()
    has_current_document = (
        bool(current_document_path) and Path(current_document_path).is_file()
    )
    if isinstance(editor_changes, dict) and editor_changes:
        synchronized_spec = apply_requirement_spec_editor_changes(
            existing_spec,
            editor_changes,
            datasource_type=datasource_type,
        )
        edited_markdown = None
    else:
        # 用户可以直接编辑右侧草稿 Markdown；确认时只读取当前状态指向的文件，
        # 避免误读工作区里上一版正式文档。
        edited_markdown = (
            edited_requirement_spec_markdown(state, existing_spec)
            if has_current_document
            else None
        )
        synchronized_spec = (
            sync_requirement_spec_from_markdown(
                existing_spec,
                edited_markdown,
                datasource_type=datasource_type,
            )
            if edited_markdown is not None
            else existing_spec
        )
        synchronized_spec = apply_authoritative_datasource_type(
            synchronized_spec,
            datasource_type,
        )
    spec = {
        **synchronized_spec,
        "clarification_questions": [],
        "clarification_status": "clear",
        "confirmation_status": "confirmed",
    }
    pages_before_pruning = deepcopy(spec.get("pages"))
    # 审阅 diff 保留“本次删除”，正式确认只清理基线中真实存在的页面。
    spec = prune_unbased_deleted_pages(spec, formal_requirement_baseline(state))
    confirmed_markdown: str | None = None
    markdown_path = requirement_spec_markdown_path(state)
    if (
        not (isinstance(editor_changes, dict) and editor_changes)
        and has_current_document
        and markdown_path.is_file()
    ):
        markdown_content = markdown_path.read_text(encoding="utf-8")
        synchronized_markdown = synchronize_requirement_spec_markdown_datasource_types(
            markdown_content,
            spec,
        )
        confirmed_markdown = synchronized_markdown
    if spec.get("pages") != pages_before_pruning:
        # 页面集合发生变化时重新渲染，避免旧 Markdown 把撤回页面带回正式文档。
        confirmed_markdown = None
    readiness_errors = validate_requirement_spec_confirmation_readiness(spec)
    if readiness_errors:
        raise ValueError("确认前需求文档完整性校验失败：" + "；".join(readiness_errors))
    authorization_errors = validate_authorization_requirements(spec)
    if authorization_errors:
        raise ValueError("确认前权限需求校验失败：" + "；".join(authorization_errors))
    return spec, confirmed_markdown


def confirm_requirement_spec_artifact(
    state: ProjectState,
    existing_spec: dict[str, Any],
    *,
    datasource_type: str,
) -> dict:
    """兼容非联合流程的 RequirementSpec 正式写入入口。"""

    spec, confirmed_markdown = prepare_requirement_spec_confirmation(
        state,
        existing_spec,
        datasource_type=datasource_type,
    )
    spec_path = write_confirmed_requirement_spec_document(
        state,
        spec,
        markdown=confirmed_markdown,
    )
    return {
        "phase": "requirements",
        "status": "completed",
        "requirement_spec": spec,
        # 确认时 spec 内容不变，沿用本轮已合并出的 diff（带 _change_status 标记），
        # 让前端在确认后仍能做"本次变更 vs 未变更内容"分区显示。
        "requirement_spec_diff": state.get("requirement_spec_diff") or {},
        "requirements_confirmed": True,
        "requirements_clarification_round": 0,
        "requirement_spec_path": spec_path,
        "requirement_spec_json_path": str(confirmed_requirement_spec_json_path(state)),
        "edited_requirement_spec": {},
        "requirement_spec_feedback": "",
        "clarification": _requirement_spec_confirmed_payload(spec),
        "timeline": ["requirements"],
    }


def requirements(state: ProjectState) -> dict:
    """在需求入口联合生成 Markdown 和两个业务索引，澄清和确认仍走原审阅门。"""
    from app.graph.nodes.merged_prd import generate_document

    return generate_document(state)


def _authorization_requested_by_requirement(spec: dict[str, Any]) -> bool:
    """判断 RequirementSpec 是否包含需要继续澄清的页面或操作授权规则。"""

    authorization = spec.get("authorization_requirements")
    if not isinstance(authorization, dict):
        return False
    return any(
        isinstance(authorization.get(field_name), list) and bool(authorization[field_name])
        for field_name in ("restrictedPages", "restrictedOperations")
    )


def _requirement_spec_draft_payload(
    spec: dict,
    *,
    clarification_limit_reached: bool = False,
) -> dict:
    """构造已完成澄清的草稿载荷，联合确认由 ProductPlan 生成完成后统一处理。"""

    payload = clear_clarification(spec)
    payload["mode"] = "requirement_document_draft"
    payload["message"] = "需求和页面规划已从同一份原文提取，正在准备联合审阅。"
    if clarification_limit_reached:
        payload["clarification_limit_reached"] = True
    payload["spec_summary"] = spec.get("app_info", {}).get("name", "未命名应用")
    return payload


def _authorization_validation_clarification(
    clarification: dict,
    spec: dict,
    errors: list[str],
    answered_question_ids: set[str] | None = None,
) -> dict:
    """把权限候选缺口转换为一次聚焦的业务澄清，不暴露结构字段错误。"""

    if any("DATA_AUTHORIZATION_NOT_SUPPORTED" in error for error in errors):
        issues = spec.get("authorization_capability_issues")
        issues = issues if isinstance(issues, list) else []
        issue_refs = [
            ref
            for issue in issues
            if isinstance(issue, dict)
            for ref in issue.get("sourceRefs", [])
            if isinstance(ref, str) and ref.strip()
        ]
        return {
            "mode": "authorization_capability_not_supported",
            "status": "requires_user_input",
            "questions": [],
            "message": "当前第一阶段不支持数据权限。请移除该授权要求，或将其明确改写为不承担授权语义的固定业务查询后重新生成需求文档。",
            "capabilityIssues": [
                {
                    "code": "DATA_AUTHORIZATION_NOT_SUPPORTED",
                    "capability": "data_authorization",
                    "sourceRefs": issue_refs,
                }
            ],
        }

    question = _next_authorization_business_question(
        spec,
        answered_question_ids=answered_question_ids or set(),
    )
    if question is None:
        # 只在候选形状异常等极少数情况使用兜底问题，仍然只要求业务说明。
        question = {
            "id": "authorization_business_review",
            "header": "权限业务梳理",
            "dimension": "权限业务梳理",
            "question": (
                "请先用业务语言说明需要控制的页面、操作或数据范围；"
                "如果没有对应的权限控制，请明确回答“无”。"
            ),
            "type": "text",
        }
    existing_questions = clarification.get("questions")
    questions = (
        [item for item in existing_questions if isinstance(item, dict)]
        if isinstance(existing_questions, list)
        else []
    )
    if not any(item.get("id") == question["id"] for item in questions):
        questions.append(question)
    return {
        **clarification,
        "mode": "ask_user_question",
        "status": "requires_user_input",
        "questions": questions,
        "message": "请先完成权限业务梳理，再确认需求文档。",
    }


def _next_authorization_business_question(
    spec: dict,
    *,
    answered_question_ids: set[str] | None = None,
) -> dict | None:
    """按页面和操作顺序返回一个权限业务梳理问题。"""

    authorization = spec.get("authorization_requirements")
    if not isinstance(authorization, dict) or not _authorization_requested_by_requirement(spec):
        return None
    answered_question_ids = answered_question_ids or set()

    restricted_pages = authorization.get("restrictedPages")
    if (
        "authorization_page_business" not in answered_question_ids
        and isinstance(restricted_pages, list)
        and any(
            not isinstance(item, dict)
            or not str(item.get("name") or "").strip()
            or not str(item.get("description") or "").strip()
            for item in restricted_pages
        )
    ):
        return {
            "id": "authorization_page_business",
            "header": "权限业务梳理 1/2",
            "dimension": "受控页面业务含义",
            "question": (
                "第 1 步，请说明哪些业务页面或业务对象需要限制访问，以及限制的业务原因。"
                "如果不需要页面级权限控制，请回答“无”。"
            ),
            "type": "text",
        }

    restricted_operations = authorization.get("restrictedOperations")
    if (
        "authorization_operation_business" not in answered_question_ids
        and isinstance(restricted_operations, list)
        and any(
            not isinstance(item, dict)
            or not str(item.get("name") or "").strip()
            or not str(item.get("description") or "").strip()
            for item in restricted_operations
        )
    ):
        return {
            "id": "authorization_operation_business",
            "header": "权限业务梳理 2/2",
            "dimension": "受控操作业务含义",
            "question": (
                "第 2 步，请说明哪些业务操作需要授权，以及为什么需要限制。"
                "如果不需要操作级权限控制，请回答“无”。"
            ),
            "type": "text",
        }

    roles = spec.get("user_roles")
    roles = roles if isinstance(roles, list) else []
    role_options = [
        {
            "label": str(role.get("name") or role.get("id") or "未命名角色"),
            "value": str(role.get("id") or "").strip(),
        }
        for role in roles
        if isinstance(role, dict) and str(role.get("id") or "").strip()
    ]
    if not role_options and "authorization_business_roles" not in answered_question_ids:
        return {
            "id": "authorization_business_roles",
            "header": "业务角色梳理",
            "dimension": "业务参与者",
            "question": (
                "需求中尚未识别出业务角色。请先说明应用有哪些业务参与者及其职责。"
            ),
            "type": "text",
        }
    for field_name, label in (
        ("restrictedPages", "受控页面"),
        ("restrictedOperations", "受控操作"),
    ):
        items = authorization.get(field_name)
        items = items if isinstance(items, list) else []
        for item in items:
            if not isinstance(item, dict) or item.get("defaultGrantedRoleIds"):
                continue
            rule_id = str(item.get("ruleId") or "").strip()
            if not rule_id:
                continue
            question_id = f"authorization_default_grants_{rule_id}"
            if question_id in answered_question_ids:
                continue
            return {
                "id": question_id,
                "header": "默认角色授权",
                "dimension": label,
                "question": f"首次初始化时，哪些业务角色默认拥有“{item.get('name') or label}”权限？可多选。",
                "type": "choice",
                "multiSelect": True,
                "allowOther": False,
                "options": role_options,
            }

    return None


_AUTHORIZATION_BUSINESS_QUESTION_TARGETS = {
    "authorization_page_business": {
        "field": "restrictedPages",
        "fallback_name": "受控业务页面",
    },
    "authorization_operation_business": {
        "field": "restrictedOperations",
        "fallback_name": "受控业务操作",
    },
}


def _authorization_answer_text(value: object) -> str:
    """把权限澄清卡的结构化回答还原为一段业务说明文本。"""

    if isinstance(value, list):
        return "、".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, dict):
        selected = value.get("selected")
        other = str(value.get("other") or "").strip()
        selected_text = _authorization_answer_text(selected)
        return "；".join(
            item
            for item in (
                f"已选：{selected_text}" if selected_text else "",
                f"其他补充：{other}" if other else "",
            )
            if item
        )
    return str(value or "").strip()


def _authorization_answer_values(value: object) -> list[str]:
    """提取选择题的稳定选项值，供角色选择与默认授权关系写回。"""

    if isinstance(value, dict):
        return _authorization_answer_values(value.get("selected"))
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or "").strip()
    return [text] if text else []


def _is_explicit_no_authorization_answer(value: str) -> bool:
    """识别权限澄清协议约定的否定回答，不解释自由业务语言。"""

    normalized = value.replace(" ", "").replace("已选：", "")
    return normalized in {
        "无",
        "暂无",
        "没有",
        "不需要",
        "无需",
        "否",
        "不用",
    }


def _authorization_candidate_is_complete(field: str, value: object) -> bool:
    """判断一个权限候选是否已经具备需求阶段的业务语义。"""

    if not isinstance(value, dict):
        return False
    return bool(
        str(value.get("name") or "").strip()
        and str(value.get("description") or "").strip()
    )


def _apply_authorization_business_answers(
    spec: dict,
    interaction: dict,
) -> set[str]:
    """按稳定问题 ID 合并权限澄清回答，保留用户原话而不解析业务关键词。"""

    answers = interaction.get("answers") if isinstance(interaction, dict) else None
    authorization = spec.get("authorization_requirements")
    if not isinstance(answers, dict) or not isinstance(authorization, dict):
        return set()
    if not _authorization_requested_by_requirement(spec):
        return set()

    updated_authorization = deepcopy(authorization)
    answered_question_ids: set[str] = set()
    for question_id, target in _AUTHORIZATION_BUSINESS_QUESTION_TARGETS.items():
        if question_id not in answers:
            continue
        answer_text = _authorization_answer_text(answers.get(question_id))
        if not answer_text:
            continue
        answered_question_ids.add(question_id)
        field = str(target["field"])
        if _is_explicit_no_authorization_answer(answer_text):
            updated_authorization[field] = []
            continue

        raw_items = updated_authorization.get(field)
        items = raw_items if isinstance(raw_items, list) else []
        complete_items = [
            deepcopy(item)
            for item in items
            if _authorization_candidate_is_complete(field, item)
        ]
        if complete_items:
            source_ref = f"用户权限澄清回答：{answer_text}"
            for item in complete_items:
                source_refs = item.get("sourceRefs")
                if not isinstance(source_refs, list):
                    source_refs = []
                if source_ref not in source_refs:
                    source_refs.append(source_ref)
                item["sourceRefs"] = source_refs
            updated_authorization[field] = complete_items
            continue

        seed_item = next(
            (item for item in items if isinstance(item, dict)),
            {},
        )
        source_ref = f"用户权限澄清回答：{answer_text}"
        source_refs = (
            [
                str(item).strip()
                for item in seed_item.get("sourceRefs", [])
                if str(item).strip()
            ]
            if isinstance(seed_item.get("sourceRefs"), list)
            else []
        )
        if source_ref not in source_refs:
            source_refs.append(source_ref)

        fallback_item = {
            "ruleId": str(seed_item.get("ruleId") or "").strip(),
            "name": str(seed_item.get("name") or target["fallback_name"]).strip(),
            "description": str(seed_item.get("description") or answer_text).strip(),
            "rationale": str(seed_item.get("rationale") or answer_text).strip(),
            "sourceRefs": source_refs,
        }
        updated_authorization[field] = [fallback_item]

    for question_id, answer in answers.items():
        if not str(question_id).startswith("authorization_default_grants_"):
            continue
        rule_id = str(question_id).removeprefix("authorization_default_grants_")
        selected_role_ids = _authorization_answer_values(answer)
        if not selected_role_ids:
            continue
        for field_name in ("restrictedPages", "restrictedOperations"):
            items = updated_authorization.get(field_name)
            if not isinstance(items, list):
                continue
            for item in items:
                if (
                    isinstance(item, dict)
                    and str(item.get("ruleId") or "").strip() == rule_id
                ):
                    item["defaultGrantedRoleIds"] = selected_role_ids
                    answered_question_ids.add(str(question_id))

    if answered_question_ids:
        spec["authorization_requirements"] = updated_authorization
    return answered_question_ids


def _remove_answered_authorization_questions(
    clarification: dict,
    answered_question_ids: set[str],
    spec: dict,
) -> dict:
    """从下一轮问题中移除本轮已回答的权限维度，避免原生中断重复展示。"""

    if not answered_question_ids:
        return clarification
    questions = clarification.get("questions")
    if not isinstance(questions, list):
        return clarification
    remaining = [
        item
        for item in questions
        if not isinstance(item, dict) or item.get("id") not in answered_question_ids
    ]
    if remaining:
        return {
            **clarification,
            "questions": remaining,
            "status": "requires_user_input",
        }
    return clear_clarification(spec)


def _requirement_spec_confirmed_payload(spec: dict) -> dict:
    return {
        "mode": "requirement_document_confirmation",
        "status": "clear",
        "question_schema": "gemini_cli.ask_user.v1",
        "questions": [],
        "assumptions": [],
        "message": "需求文档已确认，可以继续后续规划。",
        "spec_summary": spec.get("app_info", {}).get("name", "未命名应用"),
    }


def _user_confirmed_requirement_spec(request: str) -> bool:
    if user_requested_changes_text(request):
        return False
    return user_confirmed_text(
        request,
        positive_signals=(
            "正确",
            "没问题",
            "继续规划",
            "可以继续",
            "无误",
            "确认",
            "好的",
            "好",
            "OK",
            "ok",
        ),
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
            "不好",
        ),
    )


def _application_planning_interaction(state: ProjectState) -> dict:
    """读取当前创建规划的结构化动作，其他 workflow 不走该分支。"""

    value = state.get("application_planning_interaction")
    return value if isinstance(value, dict) and value else {}


def _request_for_requirement_node(
    state: ProjectState,
    interaction: dict,
) -> str:
    """为需求节点选择结构化交互中的明确请求，避免用阶段文本猜动作。"""

    from app.services.retry_guidance import retry_guidance_prompt
    if state.get("workflow_scope") == "application_planning" and interaction:
        if interaction.get("action") == "answer":
            from app.services.requirement_clarification import requirement_clarification_request

            # 需求分析统一在模型边界展开全部问答，不能依赖调用方把选择题压成纯文本。
            spec = state.get("requirement_spec") or {}
            resume_request = str(interaction.get("request") or "").strip()
            # 协议生成的恢复信封只携带当前答案；嵌套转发会截断草稿中累计的原始修改和历史答案。
            # 自由文本补充仍保留，结构化答案由下方统一展开，避免同一答案重复进入模型。
            generated_resume_envelope = (
                "原始需求：" in resume_request and "用户补充确认：" in resume_request
            )
            # 联合修订的冻结请求才是本次迭代事实源；旧 spec.source_request 只描述应用最初创建需求。
            changeset_context = state.get("requirement_changeset_context") or {}
            original_request = str(
                changeset_context.get("request")
                or spec.get("source_request")
                or state.get("request")
                or ""
            )
            return requirement_clarification_request(
                original_request,
                state.get("clarification") or {},
                interaction.get("answers") or {},
                "" if generated_resume_envelope else resume_request,
            ) + retry_guidance_prompt(target="requirements")
        return (str(interaction.get("request") or "").strip()) + retry_guidance_prompt(target="requirements")
    return str(state.get("request") or "") + retry_guidance_prompt(target="requirements")


def _has_application_planning_revision_context(state: ProjectState) -> bool:
    """判断创建规划 checkpoint 是否带有尚未消费的修订上下文。"""

    return any(
        bool(state.get(field))
        for field in (
            "design_change_submission",
            "design_change_request",
            "design_change_generation_target",
            "design_change_generation_request",
            "design_interaction_origin",
        )
    )


def _has_design_revision_for_node(state: ProjectState, node_name: str) -> bool:
    """判断服务端确认过的自由输入修订是否正等待指定产物节点消费。"""

    return (
        state.get("design_change_submission") is True
        and state.get("design_change_generation_target") == node_name
        and bool(str(state.get("design_change_generation_request") or "").strip())
    )


def _confirmed_requirement_spec_update(
    state: ProjectState,
    spec: dict,
) -> dict:
    """构造已确认需求的早退状态，不触发文档重写或模型分析。"""

    datasource_type = datasource_type_from_artifact(spec, fallback="database")
    confirmed_spec = apply_authoritative_datasource_type(spec, datasource_type)
    return {
        "phase": "requirements",
        "status": "completed",
        "requirement_spec": confirmed_spec,
        "requirements_confirmed": True,
        "requirements_clarification_round": 0,
        "requirement_spec_path": str(state.get("requirement_spec_path") or ""),
        "requirement_spec_json_path": str(
            state.get("requirement_spec_json_path") or ""
        ),
        "clarification": _requirement_spec_confirmed_payload(confirmed_spec),
        "timeline": ["requirements"],
    }


def _has_explicit_user_submission(state: ProjectState) -> bool:
    """创建规划只接受原生中断恢复写入的显式交互，其他调用保持原行为。"""

    return state.get("workflow_scope") != "application_planning" or bool(
        state.get("application_planning_interaction")
    )


def _requirement_revision_requested(request: str) -> bool:
    """只根据本轮确认答案判断是否需要修订需求。"""

    return user_requested_changes_text(request)


def _requirement_analysis_request(
    request: str,
    existing_spec: dict | None,
    interaction: dict | None = None,
    *,
    application_planning_scope: bool = False,
) -> str:
    """把本轮待确认文档上的修改性意见提升为需求修订请求。"""

    if application_planning_scope:
        # application_planning 的分支已由审阅门明确给出，原文不能再经过关键词分类。
        return request
    revision_feedback = extract_confirmation_answer(request).strip() or request
    if (
        not isinstance(existing_spec, dict)
        or existing_spec.get("confirmation_status") != "pending_user_confirmation"
        or not user_requested_changes_text(request)
    ):
        return request
    return "\n".join(
        [
            "用户正在审核已生成的需求文档，并提出了以下修改意见。",
            "请基于现有 RequirementSpec 和这段最新意见重新生成完整需求文档。",
            "最新修改意见优先覆盖冲突的旧需求；不要把本次意见当作确认通过。",
            "",
            "用户修改意见：",
            revision_feedback,
        ]
    )


def _should_suppress_repeat_clarification(
    existing_spec: dict | None,
    clarification: dict,
) -> bool:
    if not isinstance(existing_spec, dict):
        return False
    if existing_spec.get("confirmation_status") != "pending_user_input":
        return False
    if clarification.get("status") != "requires_user_input":
        return False

    questions = clarification.get("questions")
    if not isinstance(questions, list) or not questions:
        return False

    return all(_is_optional_additive_question(question) for question in questions)


def _apply_menus_root_path_to_pages(spec: dict, state: ProjectState) -> None:
    """从 application.json 读取 menus.rootPath 并拼接到所有页面路由前。

    必须**幂等**：模型会看到上一轮的 RequirementSpec，于是常把已带前缀的路径
    （`/page/welcome-home`）原样吐回来；无条件再拼一次就成了 `/page/page/welcome-home`，
    且每轮多叠一层。判据用 `root_path + "/"` 而不是 `startswith(root_path)` ——
    否则 rootPath=`/page` 会把合法路径 `/page-something` 误判成已带前缀。
    """
    try:
        app_file = workspace_root(state) / WORKSPACE_ARTIFACT_DIR / "application.json"
        if not app_file.is_file():
            return
        app_config = json.loads(app_file.read_text(encoding="utf-8"))
        root_path = str(
            (app_config.get("menus") or {}).get("rootPath", "") or "/"
        ).strip()
        menus_enabled = bool((app_config.get("menus") or {}).get("enable"))
    except Exception:
        return

    app_info = spec.get("app_info") if isinstance(spec.get("app_info"), dict) else {}
    app_info["menu_enabled"] = menus_enabled
    if not root_path or root_path == "/":
        spec["app_info"] = app_info
        return
    root_path = root_path.rstrip("/")
    app_info["route_root_path"] = root_path
    spec["app_info"] = app_info
    for page in spec.get("pages", []):
        if isinstance(page, dict) and page.get("path"):
            page_path = str(page["path"]).strip()
            if menus_enabled and page_path == "/":
                page["path"] = root_path + _menu_home_leaf_path(page)
            elif page_path == root_path or page_path.startswith(root_path + "/"):
                # 已经带前缀：原样保留，避免每轮重复叠加。
                page["path"] = page_path
            elif page_path.startswith("/"):
                page["path"] = root_path + page_path
            else:
                page["path"] = root_path + "/" + page_path


def _menu_home_leaf_path(page: dict) -> str:
    """为启用菜单时的首页类页面生成非根路径的叶子路由。"""

    page_id = str(page.get("pageId") or page.get("id") or "").strip()
    route = re.sub(r"[^a-zA-Z0-9_-]+", "-", page_id or "home").strip("-_")
    route = route.replace("_", "-").lower() or "home"
    if route.endswith("-page") and route != "dashboard-page":
        route = route[: -len("-page")] or route
    if route in {"dashboard", "dashboard-page", "home", "index"}:
        route = "home"
    return f"/{route}"


def _is_optional_additive_question(question: object) -> bool:
    if not isinstance(question, dict):
        return False
    text = "".join(
        str(question.get(key) or "")
        for key in ("id", "header", "dimension", "question")
    )
    normalized = text.replace(" ", "")
    additive_markers = ("其他", "更多", "还有", "补充", "是否还", "是否有")
    requirement_dimensions = ("角色", "页面", "菜单", "功能", "模块", "验收")
    return any(marker in normalized for marker in additive_markers) and any(
        dimension in normalized for dimension in requirement_dimensions
    )


def _without_technical_datasource_questions(clarification: dict, spec: dict) -> dict:
    """移除产品需求阶段误生成的数据源技术问题，并在无产品问题时直接清空澄清。"""

    questions = clarification.get("questions")
    if not isinstance(questions, list):
        return clarification
    filtered = [
        question for question in questions if not _is_datasource_question(question)
    ]
    if not filtered:
        return clear_clarification(spec)
    return {**clarification, "questions": filtered}


def _without_non_substantive_completeness_questions(
    clarification: dict,
    spec: dict,
) -> dict:
    """忽略模型发出的泛化完整性确认，让正式产物确认卡承担确认职责。"""

    questions = clarification.get("questions")
    if not isinstance(questions, list):
        return clarification
    filtered = [
        question
        for question in questions
        if not _is_non_substantive_completeness_question(question)
    ]
    if not filtered:
        return clear_clarification(spec)
    return {**clarification, "questions": filtered}


def _is_non_substantive_completeness_question(question: object) -> bool:
    """识别“需求是否完整/无需进一步澄清”这类没有新增信息的问题。"""

    if not isinstance(question, dict):
        return False
    text = "".join(
        str(question.get(key) or "")
        for key in ("id", "header", "dimension", "question")
    )
    normalized = re.sub(r"[\s\u3000，。！？；：、,.!?;:]+", "", text).lower()
    generic_markers = (
        "请确认需求已完整无需进一步澄清",
        "请确认需求是否完整无需进一步澄清",
        "需求已完整无需进一步澄清",
        "需求是否完整无需进一步澄清",
        "无需进一步澄清",
        "不需要进一步澄清",
        "是否还需要进一步澄清",
        "是否还需要澄清",
    )
    return any(marker in normalized for marker in generic_markers)


def _is_datasource_question(question: object) -> bool:
    """识别数据源、数据库、存储与持久化类技术澄清问题。"""

    if not isinstance(question, dict):
        return False
    text = "".join(
        str(question.get(key) or "")
        for key in ("id", "header", "dimension", "question")
    ).replace(" ", "")
    return any(marker in text for marker in ("数据源", "数据库", "存储方式", "持久化"))

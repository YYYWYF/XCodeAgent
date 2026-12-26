from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Literal

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.model_operations import observe_model_operation
from app.agents.messages import _coerce_content_text
from app.agents.model_factory import create_chat_model
from app.agents.tool_activity_stream import (
    ToolActivityCallback,
    invoke_agent_with_tool_activity,
)
from app.agents.workspace_assistant.agent import workspace_assistant_prompt
from app.config import Settings
from app.domain.application_revision import (
    EarliestRevisionArtifact,
    FormalRevisionBranch,
    RevisionType,
)
from app.services.direct_modification import (
    validated_direct_scope_denial_paths,
)
from app.services.revision_routing import enforce_revision_routing
from app.utils.model_output import extract_json_object

ConversationIntent = Literal[
    "casual_chat",
    "workspace_question",
    "clarification",
    "implementation_fix",
    "formal_revision",
]
DirectModificationScope = Literal[
    "respond",
    "read_only",
    "direct",
    "formal_revision",
    "clarification",
]

_MAX_CONVERSATION_SUMMARY_CHARS = 4_000
_MAX_WORKSPACE_ROUTING_CONTEXT_CHARS = 16_000
_CASUAL_RESPONSE_KEY_PATTERN = re.compile(r'"response"\s*:\s*"')


@dataclass(frozen=True)
class DirectModificationDecision:
    """保存自由对话路由和目标路径的规范化结果。"""

    intent: ConversationIntent
    scope: DirectModificationScope
    confidence: float
    reason: str
    clarification_question: str
    response: str = ""
    target_paths: tuple[str, ...] = ()
    formal_branch: FormalRevisionBranch | None = None
    revision_type: RevisionType | None = None
    earliest_artifact: EarliestRevisionArtifact | None = None
    affected_artifact_keys: tuple[str, ...] = ()
    affected_resource_keys: tuple[str, ...] = ()
    clarified_requirements: tuple[str, ...] = ()


def _direct_modification_classifier_prompt(
    *,
    user_request: str,
    conversation_summary: str,
    workspace_snapshot: dict[str, Any] | None = None,
    frontend_only: bool = False,
) -> str:
    """构造自由对话、只读问答和工作区变更的统一分类 Prompt。"""

    target = (workspace_snapshot or {}).get("currentTarget")
    # 同一意图分类器只判断用户要做什么，写入哪种产物由会话绑定的目标决定。
    artifact_notice = (
        "当前对象是 currentTarget.pageId 对应页面的 UI 设计稿，页名以 currentTarget.pageName 为准。这里的 implementation_fix "
        "仅表示修改这张设计稿，不修改应用源码。比如‘我想把背景改成红色’属于本页设计稿调整。"
        "澄清和确认内容应写明本页设计稿，candidatePaths 必须为空。"
        "若明确要求改应用源码，请提示在‘修改页面’中操作。业务或契约变化仍走 formal_revision。\n\n"
        if isinstance(target, dict) and target.get("artifact") == "ui-design" else ""
    )
    if isinstance(target, dict) and target.get("artifact") == "api-contract":
        artifact_notice = (
            "当前对象是 currentTarget.apiContractId 和 endpointId 唯一确定的已确认 API 契约。"
            "按 currentTarget 中的名称、方法、路径和字段理解指代，回答或澄清时只讨论这个接口。"
            "修改参数、请求体、响应字段、错误码或契约说明属于 formal_revision，"
            "选 technical_contract_change / workbench_plan_revision / technical-plan，理由写明接口和变更。"
            "只询问现有契约时选 workspace_question。不得选 implementation_fix，candidatePaths 必须为空。"
            "若明确只想改实现代码，请提示从接口概览的「修改」进入。\n\n"
        )
    frontend_only_notice = (
        "Engineering Mode Constraint: This application is FRONTEND-ONLY (only frontend/ exists; "
        "there is NO local backend/ directory; APIs proxy to an external backend configured via "
        "frontend/.env BACKEND_URL). This workspace has no editable backend. Ask for clarification "
        "if the request requires changes to the external backend itself.\n\n"
        if frontend_only
        else ""
    )
    return (
        f"{frontend_only_notice}"
        "Route one message in an application-development workbench. Return exactly one JSON object "
        "and no Markdown. Classify by the user's requested outcome, not isolated keywords. "
        "You are conservative about write authorization, not about collecting implementation details: when "
        "the user's requested change and expected outcome are clear, route it to the matching workflow even if "
        "page paths, components, API details, visual tokens, or recommendation logic are not provided. The "
        "downstream workflow owns requirements clarification when a product change is clear but formal design "
        "details are missing, as well as design completion, implementation planning, and source-file discovery.\n\n"
        "Intents:\n"
        "- casual_chat: greetings, identity questions, general conversation, explanations, or general "
        "knowledge that does not require inspecting the current workspace. Examples: '你是谁', '解释一下 "
        "什么是 REST API', '帮我梳理一下这个概念'.\n"
        "- workspace_question: read-only questions that require inspecting or explaining the current "
        "workspace, code, configuration, documentation, or architecture. Examples: '订单列表页面在哪个 "
        "文件', '项目现在用的是什么状态管理', '检查登录接口的调用链，但不要修改代码'.\n"
        "- implementation_fix: a localized code-level correction where confirmed product and technical "
        "semantics remain unchanged. This includes small changes to an existing page's UI appearance, "
        "layout, spacing, copy, responsive behavior, or browser interaction. Route these UI-only requests "
        "to implementation_fix and execute them in the current workbench; do not send them back to any design "
        "stage. Examples: '订单页的提交按钮点了没反应，修一下', '修复头像加载失败的前端报错', "
        "'订单卡片改成双列', '详情页换成深色视觉', '把表格间距调大', '接口已经确定，只把空值校验补上'.\n"
        "- formal_revision: a change to confirmed product or technical semantics. It must include "
        "formalBranch, revisionType, earliestArtifact and affected keys. A clear product request does not "
        "become clarification merely because implementation details are missing. Examples: '新增一个页面', "
        "'订单管理增加批量归档', '接口增加筛选字段'. "
        "For a new object with no existing ID, affectedArtifactKeys and affectedResourceKeys may be empty; "
        "never invent IDs or source paths.\n"
        "- clarification: use only when neither the business object/action nor the desired outcome can be "
        "identified. Do not use it to ask for a route, component list, implementation approach, or visual "
        "recommendation that the downstream workflow can determine. Examples: '帮我改一下', '这里有问题，"
        "处理下', '优化一下' (with no object, behavior, or expected result).\n\n"
        "A frontend/backend label by itself is not a requested change. If the user only says something like "
        "'前端需求', '改一下前端', or '后端要改', without identifying what existing page/feature/API "
        "should change or what outcome they want, route to clarification. Ask for the concrete change or "
        "expected behavior before starting implementation. Do not turn the layer label into a "
        "generic frontend/backend task. File paths and component names remain optional when the requested "
        "change itself is clear.\n\n"
        "Formal branches and revision types:\n"
        "- design_stage_revision only for requirement_scope_change or product_behavior_change; "
        "earliestArtifact is requirement-spec or product-plan. Existing-page UI-only changes are never "
        "design_stage_revision and never use ui-design as earliestArtifact.\n"
        "- workbench_plan_revision for technical_contract_change"
        + (
            "; earliestArtifact is technical-plan.\n"
            if frontend_only
            else ", endpoint_implementation_change, or data_source_change; earliestArtifact is technical-plan.\n"
        )
        + "Formal examples (choose the earliest semantic layer; do not ask for source paths):\n"
        "- requirement_scope_change -> design_stage_revision / requirement-spec: '新增一个客户管理页面', "
        "'增加供应商管理模块', '支持管理员角色'. Even without a route, component, or recommendation, "
        "route here and let the requirements workflow fill them in.\n"
        "- product_behavior_change -> design_stage_revision / product-plan: '订单支持批量归档', "
        "'审批通过后通知申请人', '增加导出订单操作'.\n"
        "- existing-page UI-only -> implementation_fix: '订单卡片改成双列', "
        "'详情页换成深色视觉', '把表格间距调大'. These are immediate small edits, not a design-stage "
        "revision. A new page, new behavior, or new data field is not UI-only.\n"
        "- technical_contract_change -> workbench_plan_revision / technical-plan: '列表接口增加状态和"
        "时间筛选参数', '响应里增加 total 字段'.\n"
        + (
            "\n"
            if frontend_only
            else (
                "- endpoint_implementation_change -> workbench_plan_revision / technical-plan: '删除改成软删除', "
                "'给订单接口增加审计记录'.\n"
                "- data_source_change -> workbench_plan_revision / technical-plan: '把 mock 数据换成 MySQL', "
                "'订单列表改从真实数据库读取'.\n\n"
            )
        )
        + "Write reason and clarificationQuestion in Simplified Chinese. The clarification question "
        "must state what concrete information the user should add. Never classify an identity question such "
        "as '你是谁' as a workspace change.\n\n"
        "For implementation_fix, also return clarifiedRequirements as an array of 1 to 6 concise items for "
        "the pre-execution user review. Restate only the user's requested outcome, target, and explicit "
        "constraints; split distinct requirements into separate items, one short sentence per item, and do "
        "not write a long paragraph, preamble, code path, owner label, or implementation proposal. Do not "
        "invent missing details or change the user's scope. Return unnumbered strings because the UI adds "
        "the numbering. Use the user's language. For every other route, return an empty array.\n\n"
        "When the current request contains an original user request followed by a latest user supplement, "
        "treat them as one continuation. The latest supplement is authoritative; a concrete path or directory "
        "provided there is already answered, so do not ask the same clarification again.\n\n"
        "下面可能包含上一轮缓存的有界工作区上下文；它只用于辅助本次路由分类，不要求输出额外的"
        "影响范围证据。请结合已有页面、组件、路由和 API，"
        "但必须先判断用户请求是否改变了已确认的产品、设计或技术语义；其中既有页面 UI-only "
        "微调不算设计语义变化。改变页面的存在或范围、角色、"
        "模块、流程、操作、验收规则或正式契约的存在、范围、生命周期或业务含义，属于 formal_revision。"
        "去掉、移除、取消、下线、删除等口语表达应按实际语义理解；不能因为可以通过编辑或删除源文件实现，"
        "就把语义变更降级为 implementation_fix。既有页面的 UI 视觉、布局、间距、文案、响应式和交互微调"
        "都属于 implementation_fix，应由当前工作台立即执行，不得回退到 UI 设计阶段。"
        "只有在已确认产品/技术语义保持不变时，才使用 implementation_fix，例如修复按钮无响应、渲染错误"
        "或已确认交互的代码实现。如果产品/技术语义已经明确，"
        "即使没有页面路径、组件、接口细节或推荐逻辑，也必须选择对应 formal_revision；这些细节由后续 "
        "workflow 通过澄清和设计节点补齐。只有连业务对象、动作或期望结果都无法识别时，才使用 clarification。"
        "此时也不要猜测代码路径。工作区上下文只是局部证据，未在上下文中出现不代表文件或符号不存在。\n\n"
        "分类优先级：产品或技术语义变化 -> formal_revision；既有页面 UI-only 小改动 -> implementation_fix；"
        "应用名称、主题、登录或权限能力开关由独立配置前置流程处理；即使同一句含配置指令，也必须"
        "按剩余完整业务需求选择主路由。‘只有管理员可以查看’是业务访问限制，必须进入需求修订；"
        "‘开启登录，并新增员工管理页’仍是新增页面的正式修订。"
        "目标或结果不明确 -> clarification；只读检查或解释 -> workspace_question。"
        "UI-only 小改动本身不是 formal_revision。\n\n"
        "关键反例：‘用户请求新增一个页面，但未指定页面路径、组件和推荐逻辑’不能回答“无法安全执行”，"
        "也不能进入 clarification；应路由为 formal_revision/design_stage_revision/requirement-spec，"
        "并让后续需求节点补齐页面目标和实现细节。formal_revision 不需要猜测 candidatePaths，缺少既有路径时留空即可。\n\n"
        "For implementation_fix, give candidatePaths only for known project-relative files within "
        "the application's source roots (frontend/ or backend/ where present), including tests and configuration. Never "
        "propose a path outside these two directories, an absolute path, a broad glob, a lockfile, secret file, "
        "installed dependency, generated output, migration, schema, or .devagentstudio artifact. The backend "
        "will reject any out-of-scope target before execution.\n\n"
        "For formal_revision, keep clarificationQuestion and questions empty: the next step is the formal "
        "revision confirmation, not a request for detailed design. For implementation_fix, do not ask for "
        "file paths or implementation details that the execution Agent can discover from bounded workspace "
        "context, but require the user's desired change or expected outcome to be concrete first.\n\n"
        "For casual_chat, answer the user's message directly in response. The response must be in the "
        "user's language, concise, natural, and ready to display as the final assistant message. Do not "
        "describe this routing decision, ask for modification details, or claim workspace inspection. "
        "Place response before the routing fields so the answer can be streamed as soon as it is available. "
        "For every other intent, response must be an empty string.\n\n"
        "Return this shape:\n"
        '{"response":"final answer only for casual_chat",'
        '"route":"casual_chat|workspace_question|clarification|implementation_fix|formal_revision",'
        '"formalBranch":"design_stage_revision|workbench_plan_revision|null",'
        '"revisionType":"requirement_scope_change|product_behavior_change|technical_contract_change|endpoint_implementation_change|data_source_change|null",'
        '"earliestArtifact":"requirement-spec|product-plan|technical-plan|null",'
        '"confidence":0.0,"reason":"short reason",'
        '"clarificationQuestion":"question when clarification is needed",'
        '"clarifiedRequirements":[],'
        '"candidatePaths":["precise/relative/path"],'
        '"affectedArtifactKeys":[],"affectedResourceKeys":[],"questions":[]}\n\n'
        f"{artifact_notice}"
        f"Bounded workspace scan context:\n{_workspace_routing_context(workspace_snapshot)}\n\n"
        f"Bounded quick-chat summary:\n{conversation_summary or '(empty)'}\n\n"
        f"Current user request:\n{user_request}"
    )


@observe_model_operation("classify_workbench_intent", business_stage="conversation")
def classify_direct_modification_intent(
    *,
    user_request: str,
    conversation_summary: str = "",
    workspace_snapshot: dict[str, Any] | None = None,
    on_response_delta: Callable[[str], None] | None = None,
    frontend_only: bool = False,
) -> DirectModificationDecision:
    """调用配置模型判断消息应直接回答、只读检查、局部修改或转正式流程。"""

    if not user_request.strip():
        return _clarification_fallback("用户没有提供可执行的修改需求。")
    # 模型准备和调用异常保留原类型交给执行边界记录失败，不能伪装成需求不明确。
    model = create_chat_model(Settings.from_env())
    messages = [
        SystemMessage(
            content=(
                "You are a workbench intent router. Be conservative only about write authorization; "
                "route clear product intent even when design details are missing. Output JSON only. "
                "All human-readable routing fields must use Simplified Chinese."
            )
        ),
        HumanMessage(
            content=_direct_modification_classifier_prompt(
                user_request=user_request.strip(),
                conversation_summary=conversation_summary[
                    -_MAX_CONVERSATION_SUMMARY_CHARS:
                ],
                workspace_snapshot=workspace_snapshot,
                frontend_only=frontend_only,
            )
        ),
    ]
    if on_response_delta is None or not callable(getattr(model, "stream", None)):
        response = model.invoke(messages)
        text = _coerce_content_text(getattr(response, "content", "")) or ""
    else:
        text = _stream_classifier_response(model, messages, on_response_delta)
    return _normalize_direct_modification_decision(
        extract_json_object(text) or {},
        user_request=user_request,
        target=(workspace_snapshot or {}).get("currentTarget"),
    )


def _workspace_routing_context(snapshot: dict[str, Any] | None) -> str:
    """把扫描快照压缩为分类所需的页面、组件、路由和工程结构事实。"""

    if not isinstance(snapshot, dict) or not snapshot:
        return "(workspace scan unavailable)"
    frontend = snapshot.get("frontend")
    frontend = frontend if isinstance(frontend, dict) else {}
    backend = snapshot.get("backend")
    backend = backend if isinstance(backend, dict) else {}
    code_graph = snapshot.get("code_graph")
    code_graph = code_graph if isinstance(code_graph, dict) else {}
    context = {
        # 将会话目标置于可能很长的扫描清单之前，避免截断时丢失页面和产物身份。
        "currentTarget": snapshot.get("currentTarget"),
        "workspaceRevision": str(snapshot.get("workspace_revision") or "")[:160],
        "techStack": _bounded_routing_items(snapshot.get("tech_stack"), limit=30),
        "projectRoots": _bounded_routing_items(snapshot.get("project_roots"), limit=30),
        "entrypoints": _bounded_routing_items(snapshot.get("entrypoints"), limit=50),
        "highValueFiles": _bounded_routing_items(
            snapshot.get("high_value_files"), limit=100
        ),
        "buildCommands": _bounded_routing_items(
            snapshot.get("build_commands"), limit=30
        ),
        "testCommands": _bounded_routing_items(snapshot.get("test_commands"), limit=30),
        "frontend": {
            "pages": _bounded_routing_items(frontend.get("pages"), limit=200),
            "components": _bounded_routing_items(frontend.get("components"), limit=200),
            "apiClients": _bounded_routing_items(
                frontend.get("api_clients"), limit=100
            ),
        },
        "backend": {
            "apiRoutes": _bounded_routing_items(backend.get("api_routes"), limit=100),
            "models": _bounded_routing_items(backend.get("models"), limit=100),
        },
        "sharedContracts": _bounded_routing_items(
            snapshot.get("shared_contracts"),
            limit=100,
        ),
        "codeGraph": {
            "available": bool(code_graph.get("available")),
            "languages": _bounded_routing_items(code_graph.get("languages"), limit=20),
            "sampleSymbols": _bounded_routing_items(
                code_graph.get("sampleSymbols"),
                limit=100,
            ),
        },
        "currentElement": (
            snapshot.get("currentElement")
            if isinstance(snapshot.get("currentElement"), dict)
            else None
        ),
    }
    encoded = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return encoded[:_MAX_WORKSPACE_ROUTING_CONTEXT_CHARS]


def _bounded_routing_items(value: Any, *, limit: int) -> list[Any]:
    """裁剪扫描列表中的字段和值，避免分类上下文随仓库规模无界增长。"""

    if not isinstance(value, list):
        return []
    result: list[Any] = []
    for item in value[:limit]:
        if isinstance(item, dict):
            result.append(
                {
                    str(key)[:100]: str(field_value)[:500]
                    for key, field_value in list(item.items())[:20]
                }
            )
        else:
            result.append(str(item)[:500])
    return result


def _normalize_direct_modification_decision(
    payload: dict[str, Any],
    *,
    user_request: str = "",
    target: dict[str, Any] | None = None,
) -> DirectModificationDecision:
    """校验模型分类结果，并对低置信度结果执行安全降级。"""

    raw_route = str(payload.get("route") or "").strip()
    raw_target_paths = tuple(
        _safe_target_paths(payload.get("candidatePaths") or payload.get("targetPaths"))
    )
    raw_scope_denial_paths = validated_direct_scope_denial_paths(
        raw_target_paths,
    )
    if raw_route == "implementation_fix" and raw_scope_denial_paths:
        return DirectModificationDecision(
            intent="implementation_fix",
            scope="direct",
            confidence=0.0,
            reason="修改目标超出 frontend/ 和 backend/ 可写目录。",
            clarification_question="",
            target_paths=raw_target_paths,
        )
    # 共用正式修订校验器要求提供归属字段，普通对话不再由模型选择技术层。
    routing_payload = {**payload, "owner": "none"}
    try:
        routed = enforce_revision_routing(
            routing_payload,
            user_request=user_request,
            target=target,
        )
        candidate = routed.candidate
    except (TypeError, ValueError):
        return _clarification_fallback("模型没有返回符合当前二次修改合同的路由。")
    intent = candidate.route.value
    confidence = candidate.confidence
    reason = candidate.reason
    clarification_question = _chinese_clarification_question(
        payload.get("clarificationQuestion")
        or payload.get("clarification_question")
        or "请补充要修改的功能、页面、组件或接口，以及期望结果。"
    )
    response = str(payload.get("response") or payload.get("answer") or "").strip()
    target_paths = tuple(_safe_target_paths(candidate.candidate_paths))
    clarified_requirements = _normalize_clarified_requirements(
        payload.get("clarifiedRequirements")
    )
    if (
        raw_route == "implementation_fix"
        and intent == "clarification"
        and validated_direct_scope_denial_paths(target_paths)
    ):
        # 即使低置信度规则把写入候选降级为澄清，越出两棵可写目录仍应明确拒绝。
        intent = "implementation_fix"
        reason = "修改目标超出 frontend/ 和 backend/ 可写目录。"
    if intent == "clarification":
        return DirectModificationDecision(
            intent="clarification",
            scope="clarification",
            confidence=confidence,
            reason=reason,
            clarification_question=clarification_question,
            response="",
            target_paths=target_paths,
        )
    scope_by_intent = {
        "casual_chat": "respond",
        "workspace_question": "read_only",
        "implementation_fix": "direct",
        "formal_revision": "formal_revision",
    }
    return DirectModificationDecision(
        intent=intent,  # type: ignore[arg-type]
        scope=scope_by_intent[intent],  # type: ignore[arg-type]
        confidence=confidence,
        reason=reason,
        clarification_question=clarification_question,
        response=response if intent == "casual_chat" else "",
        target_paths=target_paths,
        clarified_requirements=(
            clarified_requirements if intent == "implementation_fix" else ()
        ),
        formal_branch=candidate.formal_branch,
        revision_type=candidate.revision_type,
        earliest_artifact=candidate.earliest_artifact,
        affected_artifact_keys=tuple(candidate.affected_artifact_keys),
        affected_resource_keys=tuple(candidate.affected_resource_keys),
    )


def _normalize_clarified_requirements(value: Any) -> tuple[str, ...]:
    """清理模型生成的逐条需求复述，限制条数和单项长度。"""

    if not isinstance(value, list):
        return ()
    items: list[str] = []
    seen: set[str] = set()
    for item in value[:6]:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split()).strip()
        if not text:
            continue
        text = text[:240].rstrip()
        if text and text not in seen:
            items.append(text)
            seen.add(text)
    return tuple(items)


def _chinese_clarification_question(value: Any) -> str:
    """保留模型生成的中文澄清问题，并将非中文结果降级为稳定中文提示。"""

    question = str(value or "").strip()
    if question and any("\u4e00" <= char <= "\u9fff" for char in question):
        return question
    return "请说明您想修改的具体内容，并补充修改位置和预期效果。"


def _clarification_fallback(reason: str) -> DirectModificationDecision:
    """在分类不可用时返回不修改代码的澄清结果。"""

    return DirectModificationDecision(
        intent="clarification",
        scope="clarification",
        confidence=0.0,
        reason=reason,
        clarification_question="请补充要修改的功能、页面、组件或接口，以及期望结果。",
    )


def _stream_classifier_response(
    model: Any,
    messages: list[SystemMessage | HumanMessage],
    on_response_delta: Callable[[str], None],
) -> str:
    """流式读取分类 JSON，并只转发其中可展示的 casual_chat 回复字段。"""

    accumulated = ""
    emitted_length = 0
    for chunk in model.stream(messages):
        token = _coerce_content_text(getattr(chunk, "content", chunk)) or ""
        if not token:
            continue
        accumulated += token
        response_prefix = _partial_json_response_value(accumulated)
        if len(response_prefix) <= emitted_length:
            continue
        on_response_delta(response_prefix[emitted_length:])
        emitted_length = len(response_prefix)
    return accumulated


def _partial_json_response_value(text: str) -> str:
    """从不完整 JSON 中安全提取 response 字符串的当前可解析前缀。"""

    match = _CASUAL_RESPONSE_KEY_PATTERN.search(text)
    if not match:
        return ""
    raw = text[match.end() :]
    escaped = False
    for index, character in enumerate(raw):
        if character == '"' and not escaped:
            decoded = _decode_json_string_prefix(raw[:index])
            if decoded is not None:
                return decoded
            break
        if character == "\\" and not escaped:
            escaped = True
        else:
            escaped = False
    return _decode_json_string_prefix(raw) or ""


def _decode_json_string_prefix(raw: str) -> str | None:
    """把可能仍在生成中的 JSON 字符串前缀转换为普通文本。"""

    candidate = raw
    while candidate:
        try:
            value = json.loads(f'"{candidate}"')
            return value if isinstance(value, str) else None
        except json.JSONDecodeError:
            if not candidate.endswith("\\"):
                return None
            candidate = candidate[:-1]
    return ""


def _safe_target_paths(value: Any) -> list[str]:
    """裁剪分类器给出的写入目标，保留越界路径供确定性预检明确拒绝。"""

    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value[:100]:
        path = str(item or "").strip().replace("\\", "/")
        parts = [part for part in path.split("/") if part]
        lowered = path.casefold()
        if (
            not parts
            or any(part == ".env" or part.startswith(".env.") for part in parts)
            or ".devagentstudio/" in lowered
        ):
            continue
        if path not in result:
            result.append(path[:1_000])
    return result


@observe_model_operation("answer_conversation", business_stage="conversation")
def answer_casual_conversation(
    *, user_request: str, conversation_summary: str = ""
) -> str:
    """使用无工具 ChatModel 回答身份、常规交流和通用知识问题。"""

    model = create_chat_model(Settings.from_env())
    response = model.invoke(
        [
            SystemMessage(
                content=(
                    "You are DevAgent Studio, an AI application-development assistant inside a desktop "
                    "workbench. Answer normal conversation and general questions naturally. You do not "
                    "have workspace evidence in this mode, so never claim that you inspected or changed "
                    "files. Reply in the user's language and keep the answer concise unless detail is requested."
                )
            ),
            HumanMessage(
                content=(
                    f"Bounded conversation summary:\n{conversation_summary[-4_000:] or '(empty)'}\n\n"
                    f"Current user message:\n{user_request.strip()}"
                )
            ),
        ]
    )
    return (_coerce_content_text(getattr(response, "content", "")) or "").strip()


@observe_model_operation("answer_workspace_question", business_stage="conversation")
def answer_workspace_question(
    *,
    user_request: str,
    conversation_summary: str,
    workspace: str | None,
    selected_skill_names: list[str] | None,
    on_tool_activity: ToolActivityCallback | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> str:
    """调用只读 Workspace Assistant 基于当前工程证据回答问题。"""

    from app.agents import create_agent_bundle

    return invoke_agent_with_tool_activity(
        create_agent_bundle(workspace, selected_skill_names).workspace_assistant,
        {
            "messages": [
                {
                    "role": "user",
                    "content": workspace_assistant_prompt(
                        request=user_request,
                        conversation_summary=conversation_summary,
                    ),
                }
            ]
        },
        workspace=workspace,
        on_tool_activity=on_tool_activity,
        on_text_delta=on_text_delta,
    )

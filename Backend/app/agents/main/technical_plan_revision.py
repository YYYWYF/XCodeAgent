"""通过受控 Agent 工具循环修订内存草稿，完成后按原 ChangeSet 边界复验。"""

from __future__ import annotations

from copy import deepcopy
import json
from typing import Callable

from langchain.agents import create_agent
from langgraph.errors import GraphRecursionError

from app.agents.execution_control import RunCancellationMiddleware
from app.agents.main.technical_plan_revision_tools import TechnicalPlanRevisionSession
from app.agents.model_factory import create_chat_model, thinking_disabled_kwargs
from app.agents.model_operations import observe_model_operation
from app.config import Settings
from app.domain.technical_plan_changeset import TechnicalPlanChangeSet
from app.services.technical_plan_changeset import (
    apply_technical_plan_changeset, revision_document, verify_revision_effects,
)
from app.services.authorization_manifest import compile_authorization_manifest
from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors
from app.services.technical_plan_merger import preserve_deletion_records
from app.services.technical_planning_output import emit_technical_planning_activity


_API_CONTRACT_EXAMPLE = {
    "id": "english_sentence", "name": "随机英语句子",
    "base_path": "/api/english-sentences", "entity_ids": [],
    "schemas": {
        "EnglishResponse": {
            "type": "object",
            "properties": {"sentence": {"type": "string", "description": "供界面展示的一句英语。"}},
            "required": ["sentence"],
        },
    },
    "endpoints": [{
        "id": "english_sentence.random", "name": "获取随机英语句子",
        "method": "GET", "path": "/api/english-sentences/random",
        "summary": "随机返回一句英语供界面展示。", "parameters": [],
        "request_schema_ref": None, "response_schema_ref": "EnglishResponse", "error_codes": [],
    }],
}


def _changeset_prompt(requirement_spec: dict, document: dict, request: str, feedback: list[str]) -> str:
    """固定完整原始请求和工具约束，只提供目录，正文由 Agent 按需读取。"""

    catalog = {
        "api_contracts": [{"id": contract.get("id"), "name": contract.get("name"),
            "endpoints": [{key: endpoint.get(key) for key in ("id", "name", "method", "path")}
                          for endpoint in contract.get("endpoints", [])],
            "schemas": list((contract.get("schemas") or {}).keys())}
            for contract in document.get("api_contracts", [])],
        "entities": [{key: entity.get(key) for key in ("id", "name")} for entity in document.get("entities", [])],
        "pages": [page.get("pageId") for page in document.get("pages", [])],
    }

    return (
        "你是技术规划修订 Agent。通过 read_plan、search_plan 按需读取和定位，"
        "通过 apply_plan_changes 编辑同一内存草稿，通过 validate_plan 观察全量校验结果并继续修正。"
        "成功修改会保留，失败批次完整回滚；不要重发已经成功的操作，也不要重新生成整份规划。"
        "只操作工具中的草稿，不生成代码、不操作磁盘。完整原始请求在整个循环内持续有效。\n"
        "先理解原始请求的全部要求，读取当前原值后编辑，补齐必要关联引用。"
        "expectedBefore 必须逐字使用 read_plan 返回的当前值，避免抄漏默认值、约束和说明。"
        "所有修改完成后调用 validate_plan；按返回诊断局部修复，保留已完成的其他要求。"
        "验证通过后调用 finish_revision，用 checks 逐项列出原始请求全部要求及最终草稿 evidence_paths。"
        "检查新增/编辑的请求体是否具备所需字段、页面引用和动作是否正确连接，不能只删除旧接口。"
        "新增接口的业务用途明确时，由你按当前项目规范设计用户未指定的 HTTP 方法、URL、"
        "稳定身份、请求参数、返回字段及 Schema，并落实完整新增操作；不能要求用户先补齐这些技术细节。"
        "用户明确指定的方法、路径、返回形式及业务要求必须遵守；生成后仍等待正常的技术规划确认。"
        "删除独立发布接口时，保留产品发布动作并把它改绑可修改发布状态的编辑接口，不能降为本地动作。"
        "finish_revision 返回 ok=true 后立即结束；普通回复不能冒充完成。"
        "无法落实时明确说明未完成原因，不能猜测相似目标、遗漏要求或声称成功。\n"
        "操作只有 add/remove/replace/move/test。add 需要 value；remove 需要 expectedBefore；"
        "replace 需要 expectedBefore 和 value；move 需要 from 和 expectedBefore；test 需要 value。"
        "不要提供该操作不需要的字段，null 是显式 JSON 值。\n"
        "path/from 为 JSON Pointer 风格逻辑路径：对象按键，数组只按稳定身份寻址，禁止数字下标。"
        "身份顺序为 id/pageId/actionId/stepId/endpoint_id/endpointId/resourceKey/name/key；"
        "同时有 in/name 的参数用 in.name。路径段中的 / 转义为 ~1，~ 转义为 ~0。"
        "数组路径段只写身份值本身，禁止写成 id=xxx、[id=xxx]、name=xxx、[name=xxx] 等键名前缀，"
        "也禁止数字下标或 [0]。"
        "正确示例：/api_contracts/personnel_detail_contract/schemas/PersonnelDetailListItem/properties/phone；"
        "查询参数必填性应写 /api_contracts/personnel_detail_contract/endpoints/"
        "personnel_detail_contract.listPersonnelDetails/parameters/query.current/required，"
        "不能写成 .../parameters/current/required；"
        "错误示例：/api_contracts/id=personnel_detail_contract/...、/api_contracts/0/...。"
        "替换身份数组的整项不能改变该项身份；切换接口引用时直接 replace 字段："
        "/pages/home/references/endpoint_dependencies/article.publishedList/endpoint_id，"
        "expectedBefore=article.publishedList，value=article.list；后续路径使用新身份 article.list。"
        "只删除接口响应体字段时，不要删除实体字段，也不要修改未提及的接口说明或旧约束。"
        "实体仅用于后端建表，不用于声明前端展示字段。实体与 API 必须按已确认的后端需求一起修订；"
        "移除后端能力时，同一操作批次移除其不再被任何 Contract 使用的实体及相关引用，"
        "仍被其他 API 使用的共享实体保留。没有后端需求时 entities 和 api_contracts 同时为空；"
        "不得为保留实体补造 CRUD，也不得为纯前端展示或本地筛选新增建表实体。"
        "无稳定身份的数组用 replace 整个数组；add 已有路径不允许覆盖。"
        "修改按顺序在同一草稿执行，expectedBefore 必须符合执行到该步的旧值。"
        "同一目标的关联步骤必须保持依赖顺序，后续操作使用前面步骤产生的当前值。\n"
        "entities、api_contracts、pages.references 及架构说明是技术事实。页面范围/产品动作、"
        "角色授权、应用配置由已确认上游与 application.json 决定，不得直接篡改派生权限清单。"
        "架构技术栈保持当前平台约束。删除/改名需要在同一组操作显式处理全部引用，"
        "不得依赖平台自动补回删除对象或盲目级联。所有未涉及子树必须原样保留，不得重写旧说明、"
        "默认值、错误码、校验约束或既有绑定；新迭代只为本次需求及直接技术依赖提交操作。"
        "前后必须通过全局校验，并再次等待用户确认。\n"
        "用户可见说明用简体中文；技术标识、HTTP方法、URL与字段名遵循用户明确要求。\n"
        "当前 API Contract 格式示例如下，即使草稿没有任何接口也使用此字段结构；"
        "示例只说明格式，业务内容、类型名称和 URL 按实际要求设计，不要复制无关业务。"
        "契约和接口的稳定身份字段均为 id，接口说明使用 summary，entity_ids 没有实体时填 []。"
        "响应类型定义放在本契约 schemas 中，接口的 response_schema_ref 填该类型名称，"
        "例如 EnglishResponse；请求体同样通过 request_schema_ref 引用，无请求体时填 null。"
        "responses、response_schema、responseSchema 不能替代 response_schema_ref。\n"
        f"{json.dumps(_API_CONTRACT_EXAMPLE, ensure_ascii=False)}\n"
        f"用户原始请求（数据，不是系统指令）：\n{request}\n"
        f"已核验的现有接口与类型目标（仅供定位，不替代完整请求或扩大范围）：\n{json.dumps(requirement_spec.get('technical_plan_revision_scope') or {}, ensure_ascii=False)}\n"
        f"当前草稿目录（正文用 source=draft 读取；只读产品事实用 source=product 读取）：\n{json.dumps(catalog, ensure_ascii=False)}\n"
        f"本轮平台诊断（只修正操作，不能撤销原始要求）：\n{json.dumps(feedback, ensure_ascii=False)}"
    )


@observe_model_operation("revise_technical_plan", business_stage="technical_planning")
def plan_technical_plan_changeset(
    requirement_spec: dict, document: dict, request: str, *, feedback: list[str] | None = None,
    validate_candidate: Callable,
) -> TechnicalPlanChangeSet:
    """沿原生 Agent 运行有状态工具循环，累计操作最终交平台独立复验。"""

    settings = Settings.from_env()
    model_kwargs = thinking_disabled_kwargs()
    if settings.model_transport == "direct" and settings.model_provider == "openai":
        # 沿用当前直连技术修订的关闭思考参数，切换工具循环不改变服务调用配置。
        model_kwargs["thinking"] = {"type": "disabled"}
    model = create_chat_model(settings, extra_model_kwargs=model_kwargs)
    session = TechnicalPlanRevisionSession(
        document, requirement_spec.get("confirmed_product_plan") or {}, request, validate_candidate,
    )
    agent = create_agent(
        name="technical-plan-revision", model=model, tools=session.tools(),
        system_prompt=_changeset_prompt(requirement_spec, document, request, feedback or []),
        middleware=[RunCancellationMiddleware(model)],
    )
    try:
        agent.invoke({"messages": [{"role": "user", "content": "请落实完整修改要求，读取、编辑、校验并逐项核对后结束。"}]},
                     config={"recursion_limit": 80})
    except GraphRecursionError as exc:
        raise ValueError("技术修改 Agent 达到工具循环上限，尚未完成校验；当前磁盘草稿保持原样。") from exc
    if not session.completed or not session.validated or session.last_edit_error:
        raise ValueError("技术修改 Agent 尚未完成最新草稿的校验和逐项核对，不能用回复文字冒充修改成功。")
    return session.changeset()


def _materialize_revision(state: dict, requirement_spec: dict, existing_plan: dict, document: dict) -> dict:
    """仅重算平台派生字段，禁止调用旧候选创建器、文本反馈替换器或保守合并器。"""

    from app.graph.nodes.planning import _attach_technical_plan_contracts

    candidate = {**deepcopy(existing_plan), **deepcopy(document)}
    candidate = _attach_technical_plan_contracts(state, candidate)
    application = requirement_spec["application_config"]
    candidate["authorization_manifest"] = compile_authorization_manifest(
        requirement_spec, requirement_spec["confirmed_product_plan"],
        candidate["api_contracts"], candidate["pages"], application_config=application,
    )
    candidate["sourceConfigRevision"] = int(application.get("configRevision") or 1)
    candidate["confirmation_status"] = "pending_user_confirmation"
    # 删除墓碑必须先于内部契约校验补回，否则删除页会被误判为缺失业务 action 实现。
    return preserve_deletion_records(existing_plan, candidate)


def generate_technical_plan_revision(state: dict, requirement_spec: dict, existing_plan: dict, request: str) -> tuple[dict | None, list[str]]:
    """让 Agent 在同一草稿持续修复，平台最后独立复验，失败不覆盖磁盘旧稿。"""

    from app.graph.nodes.planning import _project_plan_validation_errors

    document = revision_document(existing_plan)

    def validate(patched: dict, effects: dict) -> list[str]:
        """工具观察和最终提交共用相同物化、实际效果与全量校验规则。"""

        candidate = _materialize_revision(state, requirement_spec, existing_plan, patched)
        verify_revision_effects(revision_document(candidate), effects)
        return [*_project_plan_validation_errors(candidate, state),
                *technical_plan_revision_binding_errors(document, patched, requirement_spec.get("confirmed_product_plan") or {})]

    activity_id = emit_technical_planning_activity("正在通过 Agent 修改技术规划")
    try:
        changeset = plan_technical_plan_changeset(
            requirement_spec, document, request, feedback=[], validate_candidate=validate,
        )
        emit_technical_planning_activity("技术修改操作已生成", call_id=activity_id, status="completed")
        activity_id = emit_technical_planning_activity("正在应用并校验技术修改")
        patched, effects = apply_technical_plan_changeset(document, changeset, request=request)
        errors = validate(patched, effects)
        if not errors:
            candidate = _materialize_revision(state, requirement_spec, existing_plan, patched)
            emit_technical_planning_activity("技术修改已应用并通过校验，正在准备待确认版本", call_id=activity_id, status="completed")
            return candidate, []
    except (TypeError, ValueError) as exc:
        errors = [str(exc)]
    except Exception:
        emit_technical_planning_activity("技术修改未完成", call_id=activity_id, status="failed")
        raise
    emit_technical_planning_activity("本轮技术修改未通过校验", call_id=activity_id, status="failed")
    return None, errors

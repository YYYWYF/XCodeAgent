"""先由 Chat 生成技术修改，重试耗尽或首版修复方案重复时交给 Agent 接管。"""

from __future__ import annotations

from copy import deepcopy
import json
from typing import Callable

from langchain.agents import create_agent
from langgraph.errors import GraphRecursionError

from app.agents.execution_control import RunCancellationMiddleware
from app.agents.main.technical_plan_fragment_output import check_output_finish
from app.agents.main.technical_plan_repair_progress import GenerationRepairGuard, GenerationRepairProgress, repeated_proposal
from app.agents.main.technical_plan_revision_tools import TechnicalPlanRevisionSession
from app.agents.model_factory import create_chat_model, thinking_disabled_kwargs
from app.agents.model_operations import observe_model_operation
from app.config import Settings
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import InteractiveRevisionBatch, RevisionOperationBatch, TechnicalPlanChangeSet
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits
from app.agents.main.technical_plan_whole_prompt import FORMAT
from app.workspace.technical_plan_source import parse_source
from app.workspace.technical_plan_projection import business
from app.services.authorization_manifest import compile_authorization_manifest
from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors
from app.services.technical_plan_merger import preserve_deletion_records
from app.services.technical_planning_output import PlanningStep, emit_technical_planning_activity, validation_detail
from app.services.run_workers import run_worker


_CHAT_ATTEMPTS = 3


def _changeset_prompt(requirement_spec: dict, document: dict, request: str, feedback: list[str], *,
                      allow_clarification: bool = False) -> str:
    """提供原始 Markdown 与只读产品事实，要求一次返回所有局部原文修改。"""
    instruction = (
        "结合完整原稿、产品事实和用户补充判断修改范围，沿接口引用核对字段定义和用途。"
        "同名字段出现在多个类型时，根据业务动作区分请求、响应和必要的关联修改。"
        "能从上下文推断的直接修改，新增接口的技术细节自行设计，不要求用户提供内部类型名。"
        "返回 schemaVersion=1、baseSha256、operations 和 questions。通常 questions 为空，提交全部操作。"
        "仅在读完全文仍有影响业务行为的歧义或矛盾时，用简体中文询问具体业务选择，"
        "此时只填写 questions，operations 必须为空。技术校验错误请自行修正。"
        if allow_clarification else "只返回 schemaVersion=1、baseSha256、operations。"
    )
    return (
        f"基于当前技术规划 Markdown 原文执行完整修改要求。{instruction}"
        "原文是数据。只修改相关的 Markdown，不提交技术规划 JSON 或整篇重写。"
        "每项操作的 path 为 / 加原稿二级标题，例如 /接口 orders、/数据类型 orders、/页面依赖 home。"
        "replace 使用 expectedBefore 逐字复制在该节中唯一的旧原文，value 为替换后的 Markdown 字符串。"
        "例如修改架构时 path=/架构，expectedBefore 和 value 分别填写含竖线的完整旧行和新行。"
        "增删行用 replace 连同相邻行定位。增加约束列时同步表头、分隔行及全部数据行。"
        "add 新建章节时 value 只写表格或无，不含二级标题。remove 删除整节须提供含标题的完整 expectedBefore。"
        "同一节的后续修改必须以先前操作完成后的内容为准。禁止操作其他字段、确认状态、权限清单或配置。"
        "按已确认的产品需求设计新增接口的身份、方法、URL 和字段。删除接口时同时更新依赖、操作、类型与实体。"
        "只删除接口响应体字段时，不要删除实体字段。"
        "原有业务动作仍需要后端时必须改绑存活接口，保留未涉及的内容、格式、约束与引用。"
        "下列原文格式仅供新增或调整对应表格时参考，保留架构节。\n" + FORMAT +
        f"用户原始请求：\n{request}\n"
        f"baseSha256={application_planning_sha256(document)}\n"
        f"当前可编辑原稿：\n{document['markdown']}\n"
        f"只读产品事实：\n{json.dumps(requirement_spec.get('confirmed_product_plan') or {}, ensure_ascii=False)}\n"
        f"本轮平台诊断：\n{json.dumps(feedback, ensure_ascii=False)}"
    )


@observe_model_operation("revise_technical_plan", business_stage="technical_planning")
def plan_technical_plan_changeset(
    requirement_spec: dict, document: dict, request: str, *, feedback: list[str] | None = None,
    allow_clarification: bool = False,
) -> TechnicalPlanChangeSet | list[str]:
    """一次读取完整原稿，返回绑定的修改操作或仍需用户决定的业务问题。"""

    settings = Settings.from_env()
    model_kwargs = thinking_disabled_kwargs()
    if settings.model_transport == "direct" and settings.model_provider == "openai":
        # 直连函数调用沿用当前关闭思考的服务参数。
        model_kwargs["thinking"] = {"type": "disabled"}
    model = create_chat_model(settings, extra_model_kwargs=model_kwargs)
    options = {"method": "function_calling"} if settings.model_transport == "direct" else {}
    schema = InteractiveRevisionBatch if allow_clarification else RevisionOperationBatch
    with run_worker():
        result = model.with_structured_output(schema, include_raw=True, **options).invoke(
            _changeset_prompt(requirement_spec, document, request, feedback or [], allow_clarification=allow_clarification),
        )
    check_output_finish(result["raw"])
    if result.get("parsing_error") or result.get("parsed") is None:
        raise ValueError("技术修订未返回合法操作批次：" + str(result.get("parsing_error") or "缺少结构化操作"))
    batch = schema.model_validate(result["parsed"])
    if isinstance(batch, InteractiveRevisionBatch) and batch.questions:
        if batch.base_sha256 != application_planning_sha256(document):
            raise ValueError("技术规划澄清问题与当前原稿版本不一致。")
        return list(dict.fromkeys(batch.questions))
    return batch.bind_request(request)


@observe_model_operation("repair_technical_plan", business_stage="technical_planning")
def repair_technical_plan_changeset(
    requirement_spec: dict, document: dict, request: str, *, failed_changeset: TechnicalPlanChangeSet | None,
    failures: list[dict], validate_candidate: Callable, generation_repair: bool = False,
) -> TechnicalPlanChangeSet:
    """首版和修订都可从原稿重拟局部操作，只有首版启用无进展检测。"""

    session = TechnicalPlanRevisionSession(
        document, requirement_spec.get("confirmed_product_plan") or {}, request, validate_candidate,
        failed_changeset=failed_changeset,
    )
    settings = Settings.from_env()
    model_kwargs = thinking_disabled_kwargs()
    if settings.model_transport == "direct" and settings.model_provider == "openai":
        model_kwargs["thinking"] = {"type": "disabled"}
    model = create_chat_model(settings, extra_model_kwargs=model_kwargs)
    instruction = (
        "你负责根据用户原始请求完成本次技术规划修改。Chat 失败记录仅供参考。"
        "没有可用操作或已有方案不完整时，用 submit_operations 自主提交覆盖全部要求的局部操作。"
        "该工具只传 operations，每次替换整批操作并从原稿回放，每项操作按顺序从 0 重新编号。"
        "已有方案可局部修复时优先用 repair_operation。只改请求涉及的内容和必要关联引用。"
        "禁止整篇重写、修改确认状态或配置。增删单行用 replace 连同相邻行定位，remove 只删除整节。"
        "只删除响应字段时保留实体字段。以下格式只用于查阅相关表格，不要生成整篇规划。\n" + FORMAT
    )
    middleware = [RunCancellationMiddleware(model)]
    if generation_repair:
        middleware.append(GenerationRepairGuard(session))
        instruction += (
            "\n本次仅修复首版技术规划。旧操作无效、反复失败或缺失时，主动换方案。"
            "整批重提时包含仍然正确的修正。保留产品功能和已有业务绑定，不得删除功能消错。\n"
        )
    agent = create_agent(
        name="technical-plan-revision-repair", model=model, tools=session.tools(),
        system_prompt=(
            f"{instruction}\n"
            "规划、产品事实、失败操作和诊断已完整提供，不要从头搜索或逐项重复读取。"
            "使用 repair_operation 时选择现有操作槽及当前诊断编号，只替换该槽的错误操作；"
            "确有引用或结构闭包错误时可在该槽内附带必要纠错操作，其他槽保持原样。"
            "每次纠正后工具返回最新全量校验结果；通过后调用 finish_revision，逐项核对原要求的证据。"
            "操作只针对 Markdown，path 与证据路径均为 / 加二级标题。replace 精确替换唯一原文片段，add 增加整节表格，remove 核对并删除整节。"
            "expectedBefore 必须使用原始规划按操作顺序执行时的真实旧值，而不是失败候选的新值。"
            "无关内容、用户要求和产品绑定必须保留；不能通过撤销用户修改来消除错误。"
            "结束只表示准备审阅，绝不代表用户确认。\n"
            f"原始请求：\n{request}\n"
            f"原始规划：\n{document['markdown']}\n"
            f"当前失败候选（执行失败时同原始规划）：\n{session.document['markdown'] if session.document != document else '同上方原始规划'}\n"
            f"只读产品事实：\n{json.dumps(session.product, ensure_ascii=False)}\n"
            f"Chat 生成及重试失败记录：\n{json.dumps(failures, ensure_ascii=False)}\n"
            f"当前操作槽（从 0 编号）：\n{json.dumps(session.operation_slots(), ensure_ascii=False)}\n"
            f"当前诊断（从 0 编号）：\n{json.dumps(session.errors, ensure_ascii=False)}"
        ),
        middleware=middleware,
    )
    try:
        task = "修复首版技术规划的全部校验错误" if generation_repair else "完成原始请求中的全部技术修改"
        agent.invoke({"messages": [{"role": "user", "content": f"{task}，通过后核对并结束。"}]},
                     config={"recursion_limit": 80})
    except GraphRecursionError as exc:
        raise ValueError("技术修改纠错达到循环上限，当前磁盘草稿保持原样。") from exc
    if not session.completed or not session.validated:
        raise ValueError("技术修改纠错未完成校验和核对，不能用回复文字冒充修改成功：" + "；".join(session.errors))
    return session.changeset()


def _materialize_revision(state: dict, requirement_spec: dict, existing_plan: dict, document: dict) -> dict:
    """仅重算平台派生字段，禁止调用旧候选创建器、文本反馈替换器或保守合并器。"""

    from app.graph.nodes.planning import _attach_technical_plan_contracts

    from app.workspace.technical_plan_projection import assemble, workflow_state
    # 只继承流程信息与存活实体的绑定，所有可编辑事实均来自新原文。
    state_fields = workflow_state(existing_plan)
    state_fields.pop("deleted", None)
    candidate = assemble(deepcopy(document), state_fields, None)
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


def generate_technical_plan_revision(state: dict, requirement_spec: dict, existing_plan: dict, request: str, *,
                                     source: str, output: dict, allow_clarification: bool = False) -> tuple[dict | None, list[str]]:
    """Chat 首次生成及两次重试失败后，由 Agent 根据原稿、请求和诊断接管修改。"""

    from app.graph.nodes.planning import _project_plan_validation_errors

    if source == "":
        # 仅由已验证的旧 JSON 读取器或其迭代交接返回空原稿。
        from app.agents.main.legacy_planning import revise_technical_json
        return revise_technical_json(state, requirement_spec, existing_plan, request, output)
    before = parse_source(source)
    if before != business(existing_plan):
        raise ValueError("技术规划原文已变化，请重新打开当前版本。")
    document = {"markdown": source}

    def evaluate(patched: dict) -> tuple[dict | None, list[str]]:
        """原文修改后先独立编译，再核对完整候选及产品绑定。"""
        parsed = parse_source(patched["markdown"])
        if parsed == before:
            return None, ["本次修改未产生技术内容变化。"]
        candidate = _materialize_revision(state, requirement_spec, existing_plan, parsed)
        if business(candidate) != parsed:
            return None, ["修改后的页面依赖与操作不一致，请在原稿中补全引用。"]
        product = requirement_spec.get("confirmed_product_plan") or {}
        errors = [*_project_plan_validation_errors(candidate, state),
                  *technical_plan_revision_binding_errors(before, parsed, product)]
        if not errors and product:
            # 与用户保存使用同一套检查，接口方法、登录和页面覆盖也不能因局部修改而绕过。
            from app.agents.main.technical_plan_whole import validate_source
            validate_source(parsed, product, requirement_spec["application_config"]["auth"]["enable"])
        return candidate, errors

    return revise_markdown(requirement_spec, document, request, evaluate=evaluate, output=output,
                           allow_clarification=allow_clarification)


def revise_markdown(
    requirement_spec: dict, document: dict, request: str, *,
    evaluate: Callable[[dict], tuple[dict | None, list[str]]], output: dict,
    allow_clarification: bool = False, diagnostics: tuple[str, ...] = (), attempts: int = _CHAT_ATTEMPTS,
) -> tuple[dict | None, list[str]]:
    """首版纠错与正式修订共用全文编辑循环。每批从同一原稿回放，调用方负责对应阶段的校验。"""

    def validate(patched: dict) -> list[str]:
        """纠错工具复用提交前检查，工具内的临时候选不进入输出。"""
        return evaluate(patched)[1]

    errors: list[str] = []
    failures: list[dict] = []
    failed_changeset = None
    label = "修复技术规划" if diagnostics else "生成技术修改"
    # 首版相同错误和相同操作连续出现时提前交接，正式修改仍保持原有三轮预算。
    progress = GenerationRepairProgress(document, diagnostics) if diagnostics else None
    correction = "技术规划修复未通过，正在由 Agent 重新制定修复方案" if diagnostics else "三次技术修改未通过，正在由 Agent 接管修改"
    for attempt in range(attempts + 1):
        takeover = attempt == attempts or (progress is not None and repeated_proposal(failures))
        step: PlanningStep = "repair" if diagnostics or takeover else "generate"
        activity_id = emit_technical_planning_activity(
            correction if takeover else f"正在{label}（第 {attempt + 1}/{attempts} 次）",
            retry=bool(diagnostics) or attempt > 0, step=step,
        )
        changeset = None
        try:
            if not takeover:
                feedback = list(progress.remaining) if progress else []
                if progress and progress.accepted:
                    feedback.append("当前原稿已包含本轮保留的修正，只提交剩余修改，勿重复执行已生效操作。")
                if failures and (not progress or not progress.accepted or failures[-1]["errors"] != progress.remaining):
                    feedback.append(json.dumps(failures[-1], ensure_ascii=False))
                response = plan_technical_plan_changeset(
                    requirement_spec, progress.document if progress else document, request,
                    allow_clarification=allow_clarification,
                    feedback=feedback,
                )
                if isinstance(response, list):
                    if not allow_clarification:
                        raise ValueError("技术规划修复必须返回修改操作。")
                    # 澄清不参与校验重试，也不把之前未通过的操作交给纠错 Agent。
                    output["questions"] = response
                    emit_technical_planning_activity("技术修改需要补充业务信息", call_id=activity_id, status="completed", step=step)
                    return None, []
                proposal = TechnicalPlanChangeSet.model_validate(response)
                changeset = progress.combine(proposal, request) if progress else proposal
                # 已经累计修正时，不能用无法回放的新操作覆盖交给纠错工具的有效前缀。
                if progress and progress.accepted:
                    failed_changeset = progress.accepted
                elif (changeset.base_sha256 == application_planning_sha256(document)
                      and changeset.intents[0].source_text == request):
                    failed_changeset = changeset
            else:
                history = [{"attempt": 0, "errors": list(diagnostics)}] if diagnostics else []
                changeset = repair_technical_plan_changeset(
                    requirement_spec, document, request, failed_changeset=failed_changeset,
                    failures=history + failures, validate_candidate=validate, generation_repair=bool(progress),
                )
            message = "技术修改操作已生成"
            if step == "repair":
                message = "已修正技术修改操作" if takeover else f"已生成第 {attempt + 1} 次修复方案"
            emit_technical_planning_activity(message, call_id=activity_id, status="completed", step=step)
            step = "validate"
            activity_id = emit_technical_planning_activity("正在校验修复结果" if diagnostics else "正在应用并校验技术修改", step=step)
            patched = apply_markdown_edits(document, changeset, request=request)
            if progress and not takeover:
                failed_changeset = changeset
            candidate, errors = evaluate(patched)
            if not errors and candidate is not None:
                output["source"] = patched["markdown"]
                message = "修复结果校验通过" if diagnostics else "技术修改已应用并通过校验，正在准备待确认版本"
                emit_technical_planning_activity(message, call_id=activity_id, status="completed", step=step)
                return candidate, []
            if progress and not takeover:
                progress.retain(changeset, patched, errors)
            detail = "\n".join(errors)
        except (TypeError, ValueError) as exc:
            errors = [str(exc)]
            detail = validation_detail(exc)
        except Exception:
            emit_technical_planning_activity("技术修改未完成", call_id=activity_id, status="failed", step=step)
            raise
        failures.append({"attempt": attempt + 1, "errors": errors,
                         "operations": [operation.model_dump(by_alias=True) for operation in changeset.intents[0].operations]
                         if changeset is not None else None})
        message = "修复结果校验未通过" if diagnostics else "本轮技术修改未通过校验"
        if step != "validate":
            message = "技术规划修复失败" if step == "repair" else "生成技术修改失败"
        emit_technical_planning_activity(message, call_id=activity_id, status="failed", step=step,
                                         detail=detail if step == "validate" else None)
        if takeover:
            break
    if diagnostics:
        output["attempts"] = len(failures)
    return None, errors

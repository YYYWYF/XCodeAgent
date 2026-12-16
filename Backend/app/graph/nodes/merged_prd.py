"""需求分析与产品规划共享原稿，保留原有澄清中断和联合确认门。"""

import json

from langgraph.config import get_stream_writer

from app.agents.main.merged_prd import TruncatedPrd, generate_prd, repair_prd_fragment
from app.agents.main.requirements_analyzer import MAX_REQUIREMENT_CLARIFICATION_ROUNDS
from app.services.application_config import read_application_config
from app.services.authorization_manifest import (
    compile_authorization_resources, validate_authorization_configuration_projection,
)
from app.services.generated_document_inclusion import write_generated_documents
from app.services.markdown_fence import unwrap_markdown
from app.services.prd_parser import parse_prd
from app.services.prd_projection import prd_review_diff
from app.services.prd_repair import PrdFormatError, PrdFragment
from app.services.prd_repair_draft import REJECTED_MESSAGE, RepairDraft, remember_failed_draft, take_repair_draft
from app.services.run_workers import is_run_cancelled_error
from app.services.requirement_materials import read_requirement_materials
from app.workspace.prd_documents import (
    LOCK, PENDING, PRD, PRODUCT, persist_prd, prepare_prd, read_prd, retain_rejected_prd, validate_prd_paths,
)
from app.workspace.spec_documents import workflow_artifact_root
from app.workspace.legacy_planning import legacy_product

MAX_PRD_REPAIRS = 3


def _repair_progress(line: int, attempt: int) -> None:
    """沿当前需求节点报告修复进度，不把原文或模型片段作为进度消息。"""
    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "requirements.repair.progress", "node_name": "requirements",
            "message": f"正在自动修复需求文档第 {line} 行的格式（{attempt}/{MAX_PRD_REPAIRS}）。"})


def _repair_generated_prd(draft: RepairDraft) -> str:
    """只诊断本次生成的原文，不把配置、磁盘基线或用户编辑的错误交给模型。"""
    feedback = ""
    attempts = 0
    while True:
        try:
            # 每次从头检查整份候选，下一处问题的位置以修复后的行号为准。
            parse_prd(draft.candidate)
            return draft.candidate
        except PrdFormatError as issue:
            if attempts >= MAX_PRD_REPAIRS:
                detail = f"；{feedback}" if feedback else ""
                raise ValueError(f"{issue}。已尝试自动修复 {attempts} 轮，仍未通过{detail}") from issue
            fragment = PrdFragment.locate(draft.candidate, issue)
        attempts += 1
        _repair_progress(fragment.issue.line, attempts)
        prompt = (f"上次片段未采用：{feedback}。\n" if feedback else "") + fragment.prompt()
        replacement = repair_prd_fragment(prompt)
        try:
            draft.candidate = fragment.apply(draft.candidate, replacement)
            feedback = ""
        except ValueError as exc:
            # 无效返回只提供拒绝原因；始终以最后一份安全候选为基础重新请求。
            feedback = str(exc)


def generate_document(state: dict) -> dict:
    """清晰需求、补充回答和修订都以当前原稿为基线，绝不在此节点确认。"""
    from app.graph.nodes.requirements import (
        _clarification_round, _llm_token_callback, _request_for_requirement_node, _requirement_spec_draft_payload,
    )
    root = workflow_artifact_root(state)
    interaction = state.get("application_planning_interaction") or {}
    old = state.get("requirement_spec") or {}
    if old.get("confirmation_status") == "pending_user_input":
        old = state.get("requirement_spec_baseline") or {}
    action = interaction.get("action")
    baseline_sha = old.get("sourceSha256", "")
    repair = take_repair_draft(root, state, baseline_sha) if not action else None
    revising = (action == "revise" or state.get("design_change_generation_target") in {"requirements", "product_planning"})
    request = _request_for_requirement_node(state, interaction)
    rounds = _clarification_round(state) if action == "answer" else 0
    if old.get("confirmation_status") == PENDING and not action and not revising and not repair:
        return {**read_prd(root / "drafts").fields(root / "drafts"), "phase": "requirements",
                "status": "requires_user_input", "requirements_confirmed": False,
                "clarification": _requirement_spec_draft_payload(old), "timeline": ["requirements"]}
    use_draft = old.get("confirmation_status") == PENDING or (action == "answer" and (root / "drafts" / PRODUCT).is_file())
    source_root = root / "drafts" if use_draft else root
    baseline = ""
    draft_path = root / "drafts" / PRD
    prior_draft = None
    legacy = None
    with LOCK:
        validate_prd_paths(source_root)
        if (source_root / PRODUCT).is_file():
            baseline = (source_root / PRD).read_bytes().decode("utf-8")
        elif not use_draft and legacy_product(root):
            legacy = read_prd(root)
            old = legacy.spec
        if (action == "revise" or baseline_sha) and not baseline.strip() and not legacy:
            raise ValueError("缺少当前需求原稿，不能执行局部修改。")
        # 从正式版开始修订时，也要保护模型工作期间新增或被用户改动的草稿。
        from_formal = bool(baseline or legacy) and not use_draft
        if from_formal:
            validate_prd_paths(root / "drafts")
            prior_draft = draft_path.read_bytes() if draft_path.is_file() else None
    capabilities = ""
    if (root / "application.json").is_file():
        config = read_application_config(root.parent)
        enabled = (config.get("authorization") or {}).get("enabled") is True
        capabilities = ("应用已启用页面与操作授权，只记录用户明确要求的限制。" if enabled else
                        "应用未启用资源授权。用户明确要求限制时先澄清冲突，仍需限制时保留权限规则，不能自行取消。")
        if (config.get("runiu") or {}).get("enabled") is True:
            capabilities += ("\n应用已启用孺牛。仅在用户明确要求联动的顶层业务操作或组合操作末尾添加【孺牛联动】。"
                             "保留用户明确提出的表单字段、类型及预期结果，不猜测关联 Key、接口路径或字段映射。")
        else:
            capabilities += "\n应用未启用孺牛，不添加【孺牛联动】标记。"
    if legacy:
        # 旧版只有两份结构化事实。单独传入，澄清时不把旧 JSON 追加到累计用户请求中。
        from app.agents.main.legacy_planning import product_context
        capabilities += product_context(legacy.spec, legacy.plan)
    if repair:
        text, clarification = repair.candidate, {}
    else:
        # 只读本次规划线程的候选，同批联合识别内容去重，用户原文与修订基线保持不变。
        images = read_requirement_materials(
            state.get("workspace", ""), state.get("active_thread_id", ""),
        ) if state.get("workflow_scope") == "application_planning" else []
        observations, seen = [], set()
        for image in images:
            key = json.dumps(image.recognition, ensure_ascii=False, sort_keys=True) if image.recognition else ""
            duplicate = bool(key and key in seen)
            if key:
                seen.add(key)
            observations.append({
                "name": image.name, "pageName": image.page_name, "observations": image.observations,
                **({} if duplicate else {"recognition": image.recognition}),
            })
        material_context = {"screenshot_observations": tuple(observations)} if observations else {}
        try:
            text, clarification = generate_prd(
                request, baseline, rounds, _llm_token_callback,
                allow_questions=rounds < MAX_REQUIREMENT_CLARIFICATION_ROUNDS, capabilities=capabilities,
                **material_context,
            )
        except TruncatedPrd as exc:
            retained = retain_rejected_prd(root, exc.text)
            raise ValueError(f"{exc} 已保留原稿 {retained.name}。") from exc
    common = {"phase": "requirements", "reviewed_prd_sha256": "", "prd_repair_retry": {},
              "status": "requires_user_input", "requirements_confirmed": False,
              "timeline": ["requirements"], "requirement_revision_product_candidate": {},
              "requirement_spec_baseline": old, "edited_requirement_spec": {}}
    if clarification:
        pending = {**old, "confirmation_status": "pending_user_input", "source_request": request,
                   "clarification_status": clarification["status"], "clarification_questions": clarification["questions"]}
        return {**common, "requirement_spec": pending, "clarification": clarification,
                "requirements_clarification_round": rounds + 1, "requirement_changeset_context": {"request": request}}
    draft = repair or RepairDraft(text, text, baseline_sha)
    try:
        # 仅首版模型整稿允许一层外围栏，失败时仍保留原始返回，手动编辑不重排。
        if not baseline_sha and draft.candidate == draft.original:
            draft.candidate, _ = unwrap_markdown(draft.original)
        try:
            bundle = prepare_prd(root, draft.candidate)
        except PrdFormatError:
            bundle = prepare_prd(root, _repair_generated_prd(draft))
    except Exception as exc:
        remember_failed_draft(root, state.get("active_thread_id", ""), state.get("active_run_id", ""), draft)
        if is_run_cancelled_error(exc):
            raise
        # 保留首次生成的原文；传输错误沿用工作流原有分类，不改写成解析异常。
        retain_rejected_prd(root, draft.original)
        if not isinstance(exc, ValueError):
            raise
        raise ValueError(f"{REJECTED_MESSAGE}{exc}") from exc
    # 插入格式标记等修复可能恰好撤销唯一编辑，不能把原稿当作新修订。
    if baseline and draft.original != baseline and bundle.text == baseline:
        raise ValueError("格式修复后需求原稿没有实际变化，请重新修改。")
    with LOCK:
        if from_formal:
            validate_prd_paths(root)
            validate_prd_paths(root / "drafts")
            latest = draft_path.read_bytes() if draft_path.is_file() else None
            changed = (read_prd(root).index["sourceSha256"] != legacy.index["sourceSha256"]
                       if legacy else (root / PRD).read_bytes() != baseline.encode("utf-8"))
            if latest != prior_draft or changed:
                raise ValueError("需求原稿或草稿已更新，请基于最新内容重新修改。")
        fields = write_generated_documents(state, [draft_path], persist_prd, root, bundle,
                                           expected_source=baseline_sha if use_draft else "")
    diff = prd_review_diff(old, bundle.spec)
    return {**common, **fields, "requirements_clarification_round": 0, "requirement_changeset_context": {},
            "requirement_spec_diff": diff, "clarification": _requirement_spec_draft_payload(bundle.spec)}


def review_document(state: dict) -> dict:
    """仅对已展示且与磁盘相符的草稿执行联合确认，编辑或配置冲突都留在原门。"""
    from app.graph.nodes.product_planning import _confirmation_payload, _confirmed_payload, _inherit_page_change_status
    root = workflow_artifact_root(state)
    draft = root / "drafts"
    action = (state.get("application_planning_interaction") or {}).get("action")
    with LOCK:
        current = read_prd(draft)
        # 有正式基线时始终对照它，连续修订不能让首次删掉的功能从变更提示中消失。
        previous = (read_prd(root).spec if (root / PRODUCT).is_file() or legacy_product(root)
                    else state.get("requirement_spec_baseline") or {})
        diff = prd_review_diff(previous, current.spec)
        changes = diff["prdChanges"]
        payload = _confirmation_payload(current.plan)
        if changes:
            payload["message"] += f" 本次有 {len(changes)} 处功能或验收变更，请核对变更清单。"
        fields = current.fields(draft)
        pending = {**fields, "phase": "product_planning", "status": "requires_user_input",
                   "requirements_confirmed": False, "clarification": payload, "timeline": ["product_planning"],
                   "requirement_spec_diff": diff, "edited_requirement_spec": {}, "reviewed_prd_sha256": "",
                   "product_plan": _inherit_page_change_status(current.plan, current.spec, diff)}
        source = current.spec["sourceSha256"]
        saved = json.loads((draft / PRODUCT).read_bytes())
        if saved.get("sourceSha256") != source:
            persist_prd(root, current, expected_source=source)
            payload["message"] = "原文已变化，已重新提取需求和产品规划。请审阅后确认。"
            return pending
        if action != "confirm":
            return pending
        edit = state.get("edited_requirement_spec") or {}
        if set(edit) - {"sourceSha256"}:
            raise ValueError("请先在需求原文中保存修改并审阅后再确认。")
        reviewed = edit.get("sourceSha256") or state.get("reviewed_prd_sha256") or (state.get("requirement_spec") or {}).get("sourceSha256")
        if reviewed != source:
            payload["message"] = "草稿与审阅版本不同，请核对最新内容并重新确认。"
            return pending
        try:
            config = read_application_config(root.parent) if (root / "application.json").is_file() else None
        except ValueError as exc:
            payload.update(message=f"应用配置校验失败。{exc}", errors=[str(exc)])
            return pending
        final = prepare_prd(root, current.text, confirmed=True, generated_at=saved["generated_at"])
        if final.index != {**current.index, "confirmation_status": "confirmed"}:
            updated = prepare_prd(root, current.text)
            persist_prd(root, updated, expected_source=source)
            payload["message"] = "页面或配置已变化，请重新审阅需求文档。"
            return {**pending, **updated.fields(draft)}
        try:
            if config is not None:
                errors = validate_authorization_configuration_projection(config, final.spec, final.plan)
                if final.index["permissionRules"] and not (config.get("authorization") or {}).get("enabled"):
                    errors.append("需求中存在授权限制，应用尚未启用资源授权。")
                if errors:
                    raise ValueError("；".join(errors))
                compile_authorization_resources(final.spec, final.plan, application_config=config)
            elif final.index["permissionRules"]:
                raise ValueError("缺少应用配置，无法核对权限。")
        except ValueError as exc:
            payload.update(message=f"需求文档无法确认。{exc}", errors=[str(exc)])
            return pending
        fields = persist_prd(root, final, promote=True, expected_source=source)
        return {**fields, "phase": "product_planning", "status": "completed",
                "requirements_confirmed": True, "clarification": _confirmed_payload(final.plan),
                "reviewed_prd_sha256": "", "edited_requirement_spec": {}, "requirement_spec_feedback": "",
                "timeline": ["product_planning"]}

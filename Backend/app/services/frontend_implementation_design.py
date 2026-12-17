"""在规划冻结前联合生成或复用当前页面的前端实施设计。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.main.frontend_design_prompt import FRONTEND_DESIGN_PROMPT
from app.agents.messages import extract_candidate_text
from app.agents.model_factory import create_chat_model
from app.agents.model_operations import model_operation
from app.config import Settings
from app.observability.dag_instrumentation import observe_frontend_design, record_session_prompt
from app.services.frontend_design_contracts import (
    api_dependency_paths, compile_design, design_source_path, public_contract_body, public_exports, table_rows,
)
from app.services.frontend_design_progress import current_design_progress
from app.services.page_identity import canonical_page_entry_path
from app.services.unit_generation_requirement_targets import scoped_formal_targets
from app.workspace.frontend_design_documents import (
    checked_pending_design, design_digest, parse_design, read_design, render_design,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class FrontendImplementationDesign:
    """传递本次候选原文、正式基线身份及已经过校验的当前切片。"""

    markdown: str
    binding: dict
    slices: dict


def _bounded_text(root, relative, limit):
    """读取固定职责文件，超限或不存在时不把额外源码发给设计模型。"""
    path = design_source_path(root, relative)
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except FileNotFoundError:
        return ""
    return raw[:limit].decode("utf-8", errors="ignore")


def _facts(context):
    """只投影当前页面的完整正式输入、全局页面摘要及已知模板事实。"""
    pages, endpoints = scoped_formal_targets(context.project_plan, context.scope)
    required = set(context.build_context["required_unit_ids"])
    pages = {key: page for key, page in pages.items() if f"page:{key}" in required}
    endpoint_ids = {endpoint for page in pages.values() for endpoint in page["requiredEndpointIds"]}
    endpoints = {key: endpoint for key, endpoint in endpoints.items() if key[1] in endpoint_ids}
    root = Path(context.workspace).resolve(strict=True)
    all_pages = context.project_plan.get("page_implementation_contracts", [])
    known_pages = {page["pageId"] for page in all_pages}
    ui = {item.get("pageId"): item for item in context.formal_state.get("ui_designs", {}).get("pages", [])}
    selected = {}
    for key, page in pages.items():
        entry = canonical_page_entry_path(key)
        ui_key = (ui.get(key) or {}).get("page_key") or Path(entry).parent.name
        if not isinstance(ui_key, str) or not ui_key.isascii() or not ui_key.replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"页面 {key} 的设计稿标识不合法。")
        ui_path = root / ".devagentstudio/ui-design/pages" / ui_key / "index.tsx"
        ui_text = ""
        if ui_path.resolve() == ui_path and ui_path.is_file():
            with ui_path.open("rb") as handle:
                ui_text = handle.read(60_000).decode("utf-8", errors="ignore")
        selected[key] = {"contract": page, "entry": entry, "ui": ui.get(key), "uiSource": ui_text}
    standards = Path(__file__).resolve().parents[1] / "builtin_skills/frontend-engineering-standards/SKILL.md"
    data = {
        "pages": selected,
        "apiContracts": [{"apiContractId": key[0], "endpoint": item} for key, item in sorted(endpoints.items())],
        "apiDependencyPaths": api_dependency_paths(endpoints),
        "apiDesigns": context.build_context.get("endpoint_designs", []),
        "template": context.build_context["template_context"],
        "engineeringStandards": standards.read_text(encoding="utf-8"),
        "agents": _bounded_text(root, "frontend/AGENTS.md", 20_000),
    }
    fingerprints = {page: design_digest(json.dumps({**data, "pages": {page: facts}}, ensure_ascii=False, sort_keys=True))
                    for page, facts in selected.items()}
    return root, data, fingerprints, known_pages, endpoints


def _existing_module_index(context):
    """从现有扫描索引挑选真实的前端公共模块和当前页面入口事实。"""
    from app.agents.frontend.task_packet import SHARED, _business_path

    snapshot = context.workspace_snapshot
    frontend = snapshot.get("frontend") or {}
    graph = snapshot.get("code_graph") or {}
    records = [*(frontend.get("components") or ()), *(graph.get("sampleSymbols") or ()),
               *(snapshot.get("high_value_files") or ())]
    result = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        path = record.get("path")
        if not isinstance(path, str):
            continue
        path = path.removeprefix("/")
        if _business_path("/" + path, SHARED):
            names = result.setdefault(path, set())
            if isinstance(name := record.get("name"), str):
                names.add(name)
        if len(result) >= 32:
            break
    return {path: sorted(names)[:12] for path, names in sorted(result.items())}


def _completion_matches(context, record, path):
    """使用完成任务的冻结模块契约及当前源码导出来证明模块可复用。"""
    from app.services.frontend_design_verification import module_exports, read_design_source, verify_frontend_design

    identity = f"page:{record['id']}::page" if record["entry"] else f"frontend:shared:{record['id']}::implementation"
    task = (context.confirmed_plan or {}).get("task_registry", {}).get(identity, {})
    previous = task.get("frontend_design", {})
    if task.get("status") not in {"completed", "already_satisfied"} or any(previous.get(key) != record[key] for key in
                                               ("exports", "required_imports", "dependencies")):
        return False
    old_text, new_text = previous.get("technical_decisions") or "", record["technical_decisions"]
    if (old_text != new_text if record["entry"] else public_contract_body(old_text) != public_contract_body(new_text)):
        return False
    root = Path(context.workspace).resolve()
    if record["entry"]:
        return not verify_frontend_design(previous, lambda source: read_design_source(root, source))
    owned = {item["path"] for item in record["files"]}
    if record["design_version"] == 2 and all(design_source_path(root, file).is_file() for file in owned):
        # 整体复用不会再运行实现任务，必须在这里重验实际可达图而不只查导出名。
        return not verify_frontend_design(record, lambda source: read_design_source(root, source))
    expected = {item["symbol"] for item in record["exports"] if item["path"] == path}
    if not expected:
        return not verify_frontend_design(previous, lambda source: read_design_source(root, source))
    return expected <= module_exports(root, path, owned)


def _page_api_keys(context, endpoints):
    """按已确认页面契约确定各自接口范围，不把同轮其他页面的 API 授权进来。"""
    return {page["pageId"]: {key for key in endpoints if key[1] in page["requiredEndpointIds"]}
            for page in context.project_plan.get("page_implementation_contracts", [])}


def _compile(context, text, base, fingerprints, known_pages, endpoints, *, correct_actions=False):
    """重验候选切片及文件状态，以当前工程事实计算设计绑定。"""
    from app.agents.frontend.task_packet import PAGE, SHARED, _business_path
    from app.services.template_state import load_template_state
    from app.services.unit_candidate_platform_rules import _is_platform_managed_path

    sections = parse_design(text)
    if any(sections.get(("Page", page), {}).get("Input Fingerprint") != value for page, value in fingerprints.items()):
        raise ValueError("当前页面的前端设计输入已变化。")
    state = load_template_state(context.workspace)
    managed = [item["target"] for key in ("installedArtifacts", "managedContributions")
               for item in state.get(key, {}).values() if isinstance(item.get("target"), str)]
    slices = compile_design(context.workspace, sections, page_ids=fingerprints, known_pages=known_pages,
                            api_keys=endpoints, managed_paths=managed, page_api_keys=_page_api_keys(context, endpoints))
    root = Path(context.workspace).resolve(strict=True)
    corrections = []
    for record in slices.values():
        actions_changed = False
        for file in record["files"]:
            path = file["path"]
            if _is_platform_managed_path(path) or not _business_path("/" + path, PAGE if record["entry"] else SHARED):
                raise ValueError(f"前端实施设计涉及平台受管文件：{path}。")
            exists = design_source_path(root, path).is_file()
            action = file["operation"]
            if exists == (action == "add"):
                if not correct_actions or action not in {"add", "modify"}:
                    raise ValueError(f"设计操作与真实文件状态不符：{path} / {action}。")
                # 仅纠正已通过路径和写入范围校验的候选文件，保持绑定草稿的严格复验。
                corrected = "modify" if exists else "add"
                file["operation"] = corrected
                corrections.append((path, action, exists, corrected))
                actions_changed = True
            if action == "reuse" and (not exists or not _completion_matches(context, record, path)):
                raise ValueError(f"缺少可核验的已完成实现及导出证据：{path}。")
        if actions_changed:
            key = ("Page" if record["entry"] else "Shared Module", record["id"])
            sections[key]["Files"] = "\n".join(
                f"| {file['path']} | {file['operation']} | {file['responsibility']} |" for file in record["files"]
            )
    if corrections:
        # 绑定修正后的 Markdown 原文，复验重排后的文档和章节大小上限。
        text = render_design(sections)
        parse_design(text)
        for path, action, exists, corrected in corrections:
            _LOGGER.warning("前端实施设计修正文件操作 path=%s original_action=%s file_exists=%s corrected_action=%s",
                            path, action, exists, corrected)
    return FrontendImplementationDesign(
        text, {"digest": design_digest(text), "base_digest": design_digest(base) if base is not None else None},
        slices,
    )


def read_recovery_frontend_design(context, source):
    """从既有恢复运行读取候选并复验当前设计输入及精确文件。"""
    text = read_design(context.workspace, recovery_run=source)
    if text is None:
        return None
    _, _, fingerprints, known_pages, endpoints = _facts(context)
    return _compile(context, text, read_design(context.workspace), fingerprints, known_pages, endpoints)


def read_pending_frontend_design(context, binding):
    """确认和修订只重验已绑定候选及新鲜输入，不调用模型。"""
    text = checked_pending_design(context.workspace, binding)
    _, _, fingerprints, known_pages, endpoints = _facts(context)
    base = read_design(context.workspace)
    checked = _compile(context, text, base, fingerprints, known_pages, endpoints)
    # 进程若在两个原子替换之间退出，明确确认同一草稿可完成原提交。
    return FrontendImplementationDesign(checked.markdown, binding, checked.slices)


def _merge(base_sections, changed, fingerprints):
    """只接受当前页面和真实依赖闭包内的模块修改，保护其他消费者契约。"""
    if any(identity not in fingerprints for kind, identity in changed if kind == "Page"):
        raise ValueError("前端设计增量包含其他页面。")
    merged = {**base_sections, **changed}
    needed = set()
    stack = [row[0] for page in fingerprints for row in table_rows(merged.get(("Page", page), {}).get("Dependencies", "none"), 1)]
    while stack:
        identity = stack.pop()
        if identity in needed or identity.startswith("api:"):
            continue
        needed.add(identity)
        stack.extend(row[0] for row in table_rows(merged.get(("Shared Module", identity), {}).get("Dependencies", "none"), 1))
    for kind, identity in changed:
        # 只采纳平台持有的输入指纹，模型回显不可用于任何页面或公共模块。
        merged[(kind, identity)] = {name: value for name, value in merged[(kind, identity)].items()
                                    if name != "Input Fingerprint"}
        if kind == "Page":
            merged[(kind, identity)]["Input Fingerprint"] = fingerprints[identity]
            continue
        if identity not in needed:
            raise ValueError(f"公共模块 {identity} 不属于当前页面的依赖闭包。")
        previous = base_sections.get((kind, identity))
        outsiders = {row[0] for row in table_rows(previous["Consumers"], 1)} - fingerprints.keys() if previous else set()
        current = merged[(kind, identity)]
        if outsiders and (set(public_exports(previous)) != set(public_exports(current))
                          or public_contract_body(previous["Contract"]) != public_contract_body(current["Contract"])
                          or not outsiders <= {row[0] for row in table_rows(current["Consumers"], 1)}):
            raise ValueError(f"公共模块 {identity} 的调整影响当前范围之外的消费者。")
    return merged


def _adapt_existing_actions(context, root, sections, fingerprints, known_pages, endpoints, *, changed=()):
    """回填正式依赖，按本轮真实文件及完成证据重算未修改设计的执行动作。"""
    candidate = compile_design(root, sections, page_ids=fingerprints, known_pages=known_pages, api_keys=endpoints,
                               page_api_keys=_page_api_keys(context, endpoints))
    for record in candidate.values():
        key = ("Page" if record["entry"] else "Shared Module", record["id"])
        if record["design_version"] == 2:
            sections[key] = {**sections[key], "Dependencies": "\n".join(f"| {dep} |" for dep in record["dependencies"]) or "none"}
        if key in changed:
            continue
        rows = []
        for item in record["files"]:
            path = item["path"]
            exists = design_source_path(root, path).is_file()
            action = "add"
            if exists:
                action = "reuse" if not record["entry"] and _completion_matches(context, record, path) else "modify"
            rows.append(f"| {path} | {action} | {item['responsibility']} |")
        sections[key] = {**sections[key], "Files": "\n".join(rows)}


def _model_design_fields(kind, fields):
    """给模型提供可读历史设计，不投影隐藏指纹或独立引用、导出表。"""
    visible = {name: value for name, value in fields.items() if name not in {"Input Fingerprint", "Imports", "Exports"}}
    if kind == "Shared Module" and "Exports" in fields:
        visible["Contract"] += "\n" + "\n".join(f"- 公开接口：`{path}` → `{symbol}`" for path, symbol in public_exports(fields))
    return visible


async def prepare_frontend_design(context, settings, policy):
    """在正式业务门禁之后异步准备唯一候选，有限重试格式问题。"""
    progress = current_design_progress()
    with observe_frontend_design() as observation:
        page_ids = [key for key in context.build_context["required_unit_ids"] if key.startswith("page:")]
        if not page_ids:
            return None
        root, data, fingerprints, known_pages, endpoints = _facts(context)
        base = read_design(root)
        binding = (context.confirmed_plan or {}).get("frontend_design_binding")
        if binding and base is None:
            raise ValueError("已确认任务关联的前端设计缺失，请恢复正式设计文件。")
        if binding and design_digest(base) != binding["digest"]:
            raise ValueError("正式前端设计与已确认任务的身份不一致，请恢复正式设计文件。")
        prior = parse_design(base) if base else {}
        if all(prior.get(("Page", key), {}).get("Input Fingerprint") == value for key, value in fingerprints.items()):
            if progress:
                progress.stage(1, "复用有效工程设计，无需调用模型")
                progress.stage(2, "正在校验已有设计与真实文件")
            reused = dict(prior)
            _adapt_existing_actions(context, root, reused, fingerprints, known_pages, endpoints)
            observation["frontend_design_action"] = "reuse"
            return _compile(context, render_design(reused), base, fingerprints, known_pages, endpoints)
        observation["frontend_design_action"] = "generate"
        data["pageSummaries"] = [{key: page[key] for key in ("pageId", "name", "summary", "purpose") if key in page}
                                 for page in context.project_plan.get("pages", [])][:120]
        data["entitySummaries"] = [{key: item[key] for key in ("id", "name", "description") if key in item}
                                   for item in context.project_plan.get("entities", [])][:80]
        data["existingDesign"] = [
            {"kind": kind, "id": key, "fields": _model_design_fields(kind, fields)}
            for (kind, key), fields in sorted(prior.items()) if kind == "Shared Module" or key in fingerprints
        ][:48]
        from app.agents.frontend.task_packet import SHARED, _business_path

        data["existingModuleIndex"] = _existing_module_index(context)
        paths = {item["entry"] for item in data["pages"].values()}
        for (kind, _), fields in prior.items():
            if kind == "Shared Module":
                paths.update(row[0] for row in table_rows(fields["Files"], 3)
                             if _business_path("/" + row[0], SHARED))
        # 先收录既有设计和本页源码，再按剩余预算纳入索引候选；不做全量源码扫描。
        relevant = list(dict.fromkeys([*sorted(paths), *data["existingModuleIndex"]]))
        data["existingSource"] = {path: _bounded_text(root, path, 4000) for path in relevant[:32]}
        model = create_chat_model(
            settings or Settings.from_env(),
            max_tokens_override=policy.model_max_tokens,
            max_retries_override=policy.model_max_retries,
            timeout_seconds_override=policy.request_timeout,
            extra_model_kwargs={"thinking": {"type": "disabled"}},
        )
        feedback = ""
        with model_operation("frontend_implementation_design", business_stage="planning"):
            async with asyncio.timeout(policy.unit_session_timeout):
                for attempt in range(4):
                    observation["retry"] = attempt > 0
                    messages = [SystemMessage(content=FRONTEND_DESIGN_PROMPT),
                                HumanMessage(content=json.dumps({**data, "validationFeedback": feedback}, ensure_ascii=False))]
                    if attempt == 0:
                        record_session_prompt(messages)
                    if progress:
                        progress.model_attempt(attempt)
                    reply = await model.ainvoke(messages, **({"config": {"callbacks": [progress]}} if progress else {}))
                    if progress:
                        progress.response(extract_candidate_text(reply.content))
                        progress.stage(2, "正在校验设计章节、文件和依赖")
                    try:
                        parsed = parse_design(extract_candidate_text(reply.content).strip())
                        # 模型回显旧表也不能选择历史执行规则；历史精确边只来自已绑定文档。
                        changed = {(kind, identity): _model_design_fields(kind, fields)
                                   for (kind, identity), fields in parsed.items()}
                        merged = _merge(prior, changed, fingerprints)
                        _adapt_existing_actions(context, root, merged, fingerprints, known_pages, endpoints, changed=changed)
                        return _compile(context, render_design(merged), base, fingerprints, known_pages, endpoints,
                                        correct_actions=True)
                    except ValueError as exc:
                        feedback = str(exc)
                        if progress:
                            progress.failed(exc, retrying=attempt < 3)
        raise ValueError(f"前端实施设计未通过校验：{feedback}")

"""在规划冻结前联合生成或复用当前页面的前端详细设计。"""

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
    api_dependency_paths, compile_design, design_dependency_closures, design_source_path, public_contract_body,
    public_exports, table_rows,
)
from app.services.frontend_design_progress import current_design_progress
from app.services.frontend_design_reuse import bind_source_proofs, check_shared_references, reuse_shared_contract
from app.services.frontend_design_sharing import formal_sharing_by_page, sharing_prompt_context
from app.services.page_identity import canonical_page_entry_path
from app.services.unit_generation_requirement_targets import scoped_formal_targets
from app.services.unit_generation_requirements_contracts import fail_requirement_input
from app.workspace.frontend_design_documents import (
    MAX_DESIGN_BYTES, checked_pending_design, design_digest, parse_design, read_design, render_design,
)

_LOGGER = logging.getLogger(__name__)
_API_CONFLICT_PREFIX = "正式 API 契约冲突："


@dataclass(frozen=True)
class FrontendImplementationDesign:
    """传递本次候选原文、正式基线身份及已经过校验的当前切片。"""

    markdown: str
    binding: dict
    slices: dict
    notes: tuple[str, ...] = ()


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
    """投影当前页面的完整正式输入、相关共享依据和已知模板事实。"""
    pages, endpoints = scoped_formal_targets(context.project_plan, {"type": "application", "targetId": "application"})
    required = {key.removeprefix("page:") for key in context.build_context["required_unit_ids"] if key.startswith("page:")}
    if context.scope["type"] == "page" and required != {context.scope["targetId"]}:
        fail_requirement_input("GENERATION_SCOPE_MISMATCH", "前端详细设计的页面范围与正式任务不一致。")
    if missing := required - pages.keys():
        fail_requirement_input("FORMAL_GENERATION_TARGET_MISSING", f"正式页面 API 映射缺失：{', '.join(sorted(missing))}。")
    page_api_keys = _page_api_keys(pages, endpoints)
    scoped_api_keys = {key for page in required for key in page_api_keys[page]}
    root = Path(context.workspace).resolve(strict=True)
    ui = {item.get("pageId"): item for item in context.formal_state.get("ui_designs", {}).get("pages", [])}
    selected = {}
    for key, page in pages.items():
        if key not in required:
            continue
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
        "apiContracts": [{"apiContractId": key[0], "endpoint": endpoints[key]} for key in sorted(scoped_api_keys)],
        "apiDependencyPaths": api_dependency_paths(scoped_api_keys),
        "apiDesigns": context.build_context.get("endpoint_designs", []),
        "template": context.build_context["template_context"],
        "engineeringStandards": standards.read_text(encoding="utf-8"),
        "agents": _bounded_text(root, "frontend/AGENTS.md", 20_000),
    }
    sharing = formal_sharing_by_page(context.formal_state["requirement_spec"], context.formal_state["product_plan"],
                                     context.project_plan, selected)
    fingerprints = {}
    for page, facts in selected.items():
        page_inputs = {**data, "pages": {page: facts}}
        if any(sharing[page].values()):
            page_inputs["sharingContext"] = sharing[page]
        # 正式依据参与冻结，旧设计摘要和传给模型的裁剪不影响确认或恢复。
        fingerprints[page] = design_digest(json.dumps(page_inputs, ensure_ascii=False, sort_keys=True))
    data["sharingContext"] = sharing
    return root, data, fingerprints, page_api_keys, endpoints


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


def _page_api_keys(pages, endpoints):
    """按正式页面契约解析 API 身份，区分空关联、缺失映射和已失效的引用。"""
    by_endpoint = {}
    for key in endpoints:
        by_endpoint.setdefault(key[1], []).append(key)
    result = {}
    for page_id, page in pages.items():
        required = page.get("requiredEndpointIds")
        if not isinstance(required, list) or any(not isinstance(item, str) or not item for item in required):
            fail_requirement_input("FORMAL_GENERATION_INPUT_INVALID", f"正式页面 {page_id} 的 API 映射缺失或无效。")
        keys = set()
        for endpoint_id in required:
            matches = by_endpoint.get(endpoint_id, ())
            if len(matches) != 1:
                fail_requirement_input("FORMAL_GENERATION_ENDPOINT_AMBIGUOUS",
                                       f"页面 {page_id} 的正式 API 契约冲突：Endpoint {endpoint_id} 缺失或无法唯一归属。")
            keys.add(matches[0])
        result[page_id] = keys
    return result


def _compile(context, text, base, fingerprints, page_api_keys, endpoints, *,
             sections=None, changed=(), correct_actions=False):
    """重验候选切片及文件状态，以当前工程事实计算设计绑定。"""
    from app.agents.frontend.task_packet import PAGE, SHARED, _business_path
    from app.services.template_state import load_template_state
    from app.services.unit_candidate_platform_rules import _is_platform_managed_path

    if sections is None:
        sections = parse_design(text)
    if any(sections.get(("Page", page), {}).get("Input Fingerprint") != value for page, value in fingerprints.items()):
        raise ValueError("当前页面的前端设计输入已变化。")
    if correct_actions:
        # 页面 API 由正式契约统一分配。仅去除候选中重复列出的正式身份，未知或越权引用仍交给编译器。
        for page in fingerprints:
            fields = sections["Page", page]
            rows = table_rows(fields.get("Dependencies", "none"), 1)
            formal = api_dependency_paths(page_api_keys[page])
            if any(key in formal for (key,) in rows):
                fields["Dependencies"] = "\n".join(f"| {key} |" for (key,) in rows if key not in formal) or "none"
    state = load_template_state(context.workspace)
    managed = [item["target"] for key in ("installedArtifacts", "managedContributions")
               for item in state.get(key, {}).values() if isinstance(item.get("target"), str)]
    slices = compile_design(context.workspace, sections, page_ids=fingerprints, api_keys=endpoints,
                            managed_paths=managed, page_api_keys=page_api_keys)
    root = Path(context.workspace).resolve(strict=True)
    if text is None:
        _adapt_existing_actions(context, root, sections, slices, changed=changed)
    registry = (context.confirmed_plan or {}).get("task_registry", {})
    index = _existing_module_index(context)
    corrections = []
    for unit, record in slices.items():
        # 无实施任务的完整只读模块在下方整体核验，不能把部分复用变成整模块免检。
        source_only = not record["entry"] and f"{unit}::implementation" not in registry and all(
            item["operation"] == "reuse" for item in record["files"])
        actions_changed = False
        unverified = []
        for file in record["files"]:
            path = file["path"]
            if _is_platform_managed_path(path) or not _business_path("/" + path, PAGE if record["entry"] else SHARED):
                raise ValueError(f"前端详细设计涉及平台受管文件：{path}。")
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
            if action == "reuse" and not source_only and not _completion_matches(context, record, path):
                unverified.append(path)
        if unverified:
            raise ValueError(f"缺少可核验的已完成实现及导出证据：{', '.join(unverified)}。"
                             "不能直接标为 reuse。需要本次交付的已有文件请声明 modify，保留无关实现。")
        check_shared_references(root, record, index)
        if actions_changed:
            key = ("Page" if record["entry"] else "Shared Module", record["id"])
            sections[key]["Files"] = "\n".join(
                f"| {file['path']} | {file['operation']} | {file['responsibility']} |" for file in record["files"]
            )
    bind_source_proofs(root, slices, registry)
    if text is None or corrections:
        # 完成校验后统一渲染并复验文档上限，再绑定候选原文。
        text = render_design(sections)
        parse_design(text)
        for path, action, exists, corrected in corrections:
            _LOGGER.warning("前端详细设计修正文件操作 path=%s original_action=%s file_exists=%s corrected_action=%s",
                            path, action, exists, corrected)
    return FrontendImplementationDesign(
        text, {"digest": design_digest(text), "base_digest": design_digest(base) if base is not None else None,
               "storage": "content_addressed"},
        slices,
    )


def read_recovery_frontend_design(context, source):
    """从既有恢复运行读取候选并复验当前设计输入及精确文件。"""
    text = read_design(context.workspace, recovery_run=source)
    if text is None:
        return None
    _, _, fingerprints, page_api_keys, endpoints = _facts(context)
    return _compile(context, text, read_design(context.workspace), fingerprints, page_api_keys, endpoints)


def read_pending_frontend_design(context, binding):
    """确认和修订只重验已绑定候选及新鲜输入，不调用模型。"""
    text = checked_pending_design(context.workspace, binding)
    _, _, fingerprints, page_api_keys, endpoints = _facts(context)
    base = read_design(context.workspace)
    checked = _compile(context, text, base, fingerprints, page_api_keys, endpoints)
    # 进程若在两个原子替换之间退出，明确确认同一草稿可完成原提交。
    return FrontendImplementationDesign(checked.markdown, binding, checked.slices)


def validate_frontend_design_candidate(context, candidate):
    """发布前按最新正式事实和文件状态重验内存候选及其绑定。"""
    _, _, fingerprints, page_api_keys, endpoints = _facts(context)
    checked = _compile(context, candidate.markdown, read_design(context.workspace),
                       fingerprints, page_api_keys, endpoints)
    if checked.binding != candidate.binding or checked.slices != candidate.slices:
        raise ValueError("前端详细设计的正式依据或文件状态已变化，请重新调整。")


class SharedModuleConflict(ValueError):
    """共享契约的调整会越过本次页面范围，需要模型先尝试保留原有模块。"""


def _protect_outside_consumers(baseline, merged, fingerprints):
    """核对范围外页面的传递依赖及公开接口，报告受影响的正式消费者。"""
    before = design_dependency_closures(baseline)
    after = design_dependency_closures(merged)
    for page in sorted(before.keys() - fingerprints.keys()):
        if removed := before[page] - after[page]:
            raise SharedModuleConflict(
                f"公共模块调整使范围外页面 {page} 失去依赖：{', '.join(sorted(removed))}。"
                "请保留原依赖链或一并规划相关页面。")
        for module in sorted(before[page] | after[page]):
            key = ("Shared Module", module)
            previous, current = baseline.get(key), merged[key]
            if previous and (previous["Contract"] != current.get("Contract")
                             or set(public_exports(previous)) != set(public_exports(current))
                             or set(table_rows(previous.get("Dependencies", "none"), 1))
                             != set(table_rows(current.get("Dependencies", "none"), 1))):
                raise SharedModuleConflict(
                    f"公共模块 {module} 的契约或依赖调整影响当前范围之外的页面 {page}。"
                    "请保留原契约或一并规划相关页面。")


def _merge(base_sections, changed, fingerprints):
    """用完整章节替换当前页面和可达模块，平台重新绑定正式输入。"""
    if any(identity not in fingerprints for kind, identity in changed if kind == "Page"):
        raise ValueError("前端设计增量包含当前范围之外的页面，请在支持联合规划的范围内提交。")
    merged = {**base_sections, **changed}
    after = design_dependency_closures(merged)
    needed = set().union(*(after.get(page, set()) for page in fingerprints))
    for kind, identity in changed:
        # 只采纳平台持有的输入指纹，模型回显不可用于任何页面或公共模块。
        merged[(kind, identity)] = {name: value for name, value in merged[(kind, identity)].items()
                                    if name != "Input Fingerprint"}
        if kind == "Page":
            merged[(kind, identity)]["Input Fingerprint"] = fingerprints[identity]
        elif identity not in needed:
            raise ValueError(f"公共模块 {identity} 不属于当前页面的依赖闭包。")
        elif previous := base_sections.get((kind, identity)):
            merged[(kind, identity)] = reuse_shared_contract(previous, merged[(kind, identity)])
    _protect_outside_consumers(base_sections, merged, fingerprints)
    return merged


def _adapt_existing_actions(context, root, sections, slices, *, changed):
    """按真实文件及完成证据重算未修改设计的执行动作，只同步 Files。"""
    for record in slices.values():
        key = ("Page" if record["entry"] else "Shared Module", record["id"])
        if key in changed:
            continue
        rows = []
        for item in record["files"]:
            path = item["path"]
            exists = design_source_path(root, path).is_file()
            action = "add"
            if exists:
                action = "reuse" if not record["entry"] and (
                    item["operation"] == "reuse" or _completion_matches(context, record, path)) else "modify"
            item["operation"] = action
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
        root, data, fingerprints, page_api_keys, endpoints = _facts(context)
        base = read_design(root)
        binding = (context.confirmed_plan or {}).get("frontend_design_binding")
        if binding and base is None:
            raise ValueError("已确认任务关联的前端设计缺失，请恢复正式设计文件。")
        if binding and design_digest(base) != binding["digest"]:
            raise ValueError("正式前端设计与已确认任务的身份不一致，请恢复正式设计文件。")
        prior = parse_design(base) if base else {}
        if missing := {page for kind, page in prior if kind == "Page"} - page_api_keys.keys():
            fail_requirement_input("FORMAL_GENERATION_TARGET_MISSING", f"正式页面 API 映射缺失：{', '.join(sorted(missing))}。")
        if all(prior.get(("Page", key), {}).get("Input Fingerprint") == value for key, value in fingerprints.items()):
            if progress:
                progress.stage(1, "正在校验已有设计与真实文件")
            try:
                candidate = _compile(context, None, base, fingerprints, page_api_keys, endpoints,
                                     sections={key: dict(fields) for key, fields in prior.items()})
            except ValueError as error:
                # 身份和正式输入已经核验；可读但无法再通过编译的设计交给原生成流程修正。
                data["validationFeedback"] = str(error)
            else:
                if progress:
                    progress.stage(2, "复用有效详细设计，无需调用模型")
                observation["frontend_design_action"] = "reuse"
                return candidate
        observation["frontend_design_action"] = "generate"
        return await _generate_design(context, settings, policy, root, data, fingerprints, page_api_keys,
                                      endpoints, base, prior, observation, progress)


_REVISION_GUIDANCE = """当前是待确认设计修订。按 revision.instruction 实施，分类摘要只是参考。
以 Pending 为编辑基线，保留此前的调整。只输出本轮涉及的页面或必要公共模块的完整章节。
页面私有组件、Hook 与纯函数都归本页。仅当要求明确或正式依据支持真实复用时才新增公共模块。
页面合并可移除尚未实现的私有文件；取消公共依赖时只改消费者章节，平台会核对模块是否仍有用途。
删除已有源码不受支持。不能改变正式业务行为、UI 要求或 API。
不得扩大页面范围，不得输出代码。涉及无法支持的删除、越范围修改或没有可应用变更时，
整轮仅输出一行「无法修订：具体原因」。"""


async def revise_frontend_design(context, pending_design, instruction, design_instruction, summary, settings, policy):
    """从待确认原文产生新候选，继续以正式设计和当前工程事实核验。"""
    root, data, fingerprints, page_api_keys, endpoints = _facts(context)
    base = read_design(root)
    if pending_design.binding.get("base_digest") != (design_digest(base) if base is not None else None):
        raise ValueError("正式前端设计已变化，请刷新后重试。")
    prior = parse_design(pending_design.markdown)
    formal = parse_design(base) if base else {}
    data["revision"] = {"instruction": instruction, "designInstruction": design_instruction, "summary": summary}
    data["pendingDesign"] = render_design({
        (kind, key): _model_design_fields(kind, fields)
        for (kind, key), fields in prior.items() if kind == "Shared Module" or key in fingerprints
    })
    with observe_frontend_design() as observation:
        observation["frontend_design_action"] = "revise"
        return await _generate_design(context, settings, policy, root, data, fingerprints, page_api_keys,
                                      endpoints, base, prior, observation, None, formal=formal)


def _revision_sections(root, prior, merged, formal, confirmed_plan):
    """仅清理失去全部消费者、从未正式规划或实现的待确认模块。"""
    before = set().union(*design_dependency_closures(prior).values())
    after = set().union(*design_dependency_closures(merged).values())
    # 无页面消费者的独立模块也可能引用待清理模块，沿这些边保护其完整闭包。
    registry = (confirmed_plan or {}).get("task_registry", {})
    modules = {key: fields for (kind, key), fields in merged.items() if kind == "Shared Module"}
    removable = {
        key for key in before - after
        if ("Shared Module", key) not in formal
        and f"frontend:shared:{key}::implementation" not in registry
        and not any(design_source_path(root, row[0]).exists() for row in table_rows(modules[key]["Files"], 3))
    }
    required = set(modules) - removable
    remaining = list(required)
    while remaining:
        key = remaining.pop()
        for (dependency,) in table_rows(modules[key].get("Dependencies", "none"), 1):
            if dependency in removable and dependency not in required:
                required.add(dependency)
                remaining.append(dependency)
    for key in removable - required:
        del merged[("Shared Module", key)]

    # 设计可撤销尚未执行的创建。真实源码只允许既有支持的文件操作。
    old_paths = {row[0] for fields in prior.values() for row in table_rows(fields["Files"], 3)}
    new_paths = {row[0] for fields in merged.values() for row in table_rows(fields["Files"], 3)}
    if existing := sorted(path for path in old_paths - new_paths if design_source_path(root, path).exists()):
        raise ValueError(f"当前规划不支持删除已有源码：{', '.join(existing)}。")
    return tuple(f"保留公共模块 {key}，其正式用途、现有实现或其他依赖仍需保留。"
                 for key in sorted((before - after) & required))


async def _generate_design(context, settings, policy, root, data, fingerprints, page_api_keys,
                           endpoints, base, prior, observation, progress, *, formal=None):
    """复用设计模型上下文、输出解析和有限校验重试。"""
    observation["frontend_design_action"] = "generate"
    data["sharingContext"] = sharing_prompt_context(data["sharingContext"], prior, context.confirmed_plan)
    data["pageSummaries"] = [{key: page[key] for key in ("pageId", "name", "summary", "purpose") if key in page}
                             for page in context.project_plan.get("pages", [])][:120]
    data["entitySummaries"] = [{key: item[key] for key in ("id", "name", "description") if key in item}
                               for item in context.project_plan.get("entities", [])][:80]
    data["existingDesign"] = [
        {"kind": kind, "id": key, "fields": _model_design_fields(kind, fields)}
        for (kind, key), fields in sorted(prior.items()) if kind == "Shared Module" or key in fingerprints
    ][:48]
    # 已完成状态帮助模型选择复用，当前文件和导出仍由原校验验证。
    registry = (context.confirmed_plan or {}).get("task_registry", {})
    for page, details in data["pages"].items():
        details["taskStatus"] = registry.get(f"page:{page}::page", {}).get("status")
    for module in data["existingDesign"]:
        if module["kind"] == "Shared Module":
            task = registry.get(f"frontend:shared:{module['id']}::implementation", {})
            if "status" in task:
                module["taskStatus"] = task["status"]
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
        extra_model_kwargs={"thinking": {"type": "disabled"}, "reasoning_effort": "none"},
    )
    feedback = data.pop("validationFeedback", "")
    attempts = 4
    with model_operation("frontend_implementation_design", business_stage="planning"):
        async with asyncio.timeout(policy.unit_session_timeout):
            for attempt in range(attempts):
                observation["retry"] = attempt > 0
                messages = [SystemMessage(content=FRONTEND_DESIGN_PROMPT + ("\n" + _REVISION_GUIDANCE if formal is not None else "")),
                            HumanMessage(content=json.dumps({**data, "validationFeedback": feedback}, ensure_ascii=False))]
                if attempt == 0:
                    record_session_prompt(messages)
                if progress:
                    progress.model_attempt(attempt)
                try:
                    reply = await model.ainvoke(messages, **({"config": {"callbacks": [progress]}} if progress else {}))
                except (OSError, ValueError) as exc:
                    raise ValueError("前端详细设计模型调用失败，请检查模型服务后重试。") from exc
                response = extract_candidate_text(reply.content).strip()
                if progress:
                    progress.response(response)
                    progress.stage(2, "正在校验设计章节、文件和依赖")
                # 契约冲突沿原规划阻断出口处理，只有上游正式修订可更新页面 API。
                if response.startswith(_API_CONFLICT_PREFIX) and "\n" not in response:
                    if reason := response.removeprefix(_API_CONFLICT_PREFIX).strip():
                        fail_requirement_input("FORMAL_GENERATION_INPUT_INVALID",
                                               f"{_API_CONFLICT_PREFIX}{reason}。请先修订并确认正式技术规划。")
                if formal is not None and response.startswith("无法修订：") and "\n" not in response:
                    raise ValueError(response)
                try:
                    parsed = parse_design(response)
                    # 模型回显旧表也不能选择历史执行规则；历史精确边只来自已绑定文档。
                    changed = {(kind, identity): _model_design_fields(kind, fields)
                               for (kind, identity), fields in parsed.items()}
                    merged = _merge(prior, changed, fingerprints)
                    if formal is not None:
                        # 分别校验正式范围外消费者和上一版 Pending 新增的消费者。
                        _protect_outside_consumers(formal, merged, fingerprints)
                        notes = _revision_sections(root, prior, merged, formal, context.confirmed_plan)
                        candidate = _compile(context, None, base, fingerprints, page_api_keys, endpoints,
                                             sections=merged, changed=merged,
                                             correct_actions=True)
                        if candidate.markdown == render_design(prior):
                            raise ValueError("前端详细设计未产生实际变化。")
                        return FrontendImplementationDesign(candidate.markdown, candidate.binding, candidate.slices, notes)
                    return _compile(context, None, base, fingerprints, page_api_keys, endpoints,
                                    sections=merged, changed=changed, correct_actions=True)
                except ValueError as exc:
                    retrying = attempt + 1 < attempts
                    if progress:
                        progress.failed(exc, retrying=retrying)
                    if not retrying:
                        if isinstance(exc, SharedModuleConflict):
                            raise
                        raise ValueError(f"前端详细设计自动修复未通过，请重试。{exc}") from exc
                    # 保留最近一次候选和已发现的问题，避免修正一处后又引入上一轮错误。
                    data["previousCandidate"] = response if len(response.encode("utf-8")) <= MAX_DESIGN_BYTES else ""
                    if feedback and feedback != str(exc):
                        data.setdefault("validationHistory", []).append(feedback)
                    feedback = str(exc)
                    if isinstance(exc, SharedModuleConflict):
                        feedback += "移除本次输出中冲突的公共模块章节，保留原依赖 ID。新增需求优先在当前页面实现。"

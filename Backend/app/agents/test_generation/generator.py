"""单元测试生成 Agent 的提示、调用、快照和映射持久化。"""

from __future__ import annotations

from app.agents.model_operations import layer_operation, model_operation
from app.branding import WORKSPACE_ARTIFACT_DIR

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from app.agents.tool_activity_stream import (
    ToolActivityCallback,
    invoke_agent_with_tool_activity,
)
from app.agents.test_generation.capabilities import (
    load_frontend_test_capabilities,
    unavailable_frontend_test_imports,
)
from app.agents.test_generation.runtime_artifacts import is_preview_runtime_artifact
from app.agents.test_generation.scope import is_frontend_test_support_path
from app.observability.build_instrumentation import unit_test_child_trace
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.utils.model_output import extract_json_object
from app.workspace.code_changes import capture_workspace_changes
from app.workspace.artifact_snapshot import internal_artifact_snapshot


MAX_TEST_FILES = 5
_SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".java"}


def generate_or_update_unit_tests_with_agent(
    state: dict[str, Any],
    workspace: str | None,
    *,
    selected_skill_names: list[str] | None = None,
    on_tool_activity: ToolActivityCallback | None = None,
) -> dict[str, Any]:
    """调用测试 Agent 并捕获实际测试文件差异；无目标时返回可放行跳过结果。"""

    context = state.get("unit_test_generation_context")
    context = context if isinstance(context, dict) else {}
    frontend_only = bool(context.get("frontend_only")) or is_frontend_only_workspace(workspace)
    source_files = _string_list(context.get("source_files"), limit=100)
    if frontend_only:
        source_files = [path for path in source_files if path.casefold().startswith("frontend/")]
    if not source_files or not workspace:
        return _skipped_result(
            "本轮没有可测试的前端源码变更或工作区不可用。"
            if frontend_only
            else "没有可测试源码变更或工作区不可用。"
        )
    from app.services.feature_unit_evidence import unit_hints
    hints = unit_hints(workspace, context, source_files)
    cached = _cached_test_result(workspace, source_files, hints, frontend_only=frontend_only)
    if cached is not None:
        with unit_test_child_trace("unit_test.mapping_cache_hit"):
            return cached
    try:
        from app.agents import create_agent_bundle

        prompt_context = dict(context, verification_hints=hints)
        prompt_context["source_files"] = source_files
        prompt_context["existing_test_files"] = _normalize_test_files(
            [
                *_string_list(context.get("existing_test_files"), limit=MAX_TEST_FILES),
                *_mapped_existing_tests(Path(workspace), source_files, frontend_only=frontend_only),
            ],
            frontend_only=frontend_only,
        )[:MAX_TEST_FILES]
        if "frontend" in _layers_for_sources(source_files):
            prompt_context["frontend_test_capabilities"] = (
                load_frontend_test_capabilities(workspace)
            )
        prompt = _build_prompt(prompt_context, frontend_only=frontend_only)

        def invoke() -> str:
            """执行一次无命令权限的测试 Agent 调用。"""

            with model_operation(
                layer_operation(_layers_for_sources(source_files), purpose="unit_tests"),
                business_stage="unit_test",
            ):
                return invoke_agent_with_tool_activity(
                    create_agent_bundle(workspace, selected_skill_names).test_generation,
                    {"messages": [{"role": "user", "content": prompt}]},
                    workspace=workspace,
                    on_tool_activity=on_tool_activity,
                )

        security_before = _workspace_security_snapshot(workspace)
        internal_before = _internal_artifact_snapshot(workspace)
        captured = capture_workspace_changes(
            workspace=workspace,
            source_tool="test_generation.deep_agent",
            action=invoke,
            capture_exceptions=True,
        )
        internal_after = _internal_artifact_snapshot(workspace)
        security_after = _workspace_security_snapshot(workspace)
    except Exception as exc:
        summary = (
            f"TestGeneration Agent 初始化异常，按零测试文件放行："
            f"{type(exc).__name__}: {exc}"
        )
        existing = _existing_related_tests(workspace, source_files, frontend_only=frontend_only)
        result = _skipped_result(summary)
        if existing:
            result.update(
                {
                    "status": "completed",
                    "affected_layers": _layers_for_sources(source_files),
                    "test_files": existing,
                    "validation": _validate_test_files(
                        workspace,
                        existing,
                        [],
                        source_files=source_files,
                        frontend_only=frontend_only,
                    ),
                    "mapping_path": str(
                        Path(workspace).expanduser().resolve()
                        / WORKSPACE_ARTIFACT_DIR
                        / "cache"
                        / "unit-test-mappings.json"
                    ),
                }
            )
        return result

    change_set = captured.code_change_set
    changed_files = _changed_paths(change_set)
    added_files = _changed_paths(change_set, change_type="added")
    if not added_files:
        added_files = [path for path in changed_files if path not in security_before]
    unauthorized = [
        path
        for path in changed_files
        if not _allowed_test_path(path, frontend_only=frontend_only)
        and not is_frontend_test_support_path(path)
    ]
    unauthorized.extend(
        path
        for path in sorted(set(internal_before) | set(internal_after))
        if internal_before.get(path) != internal_after.get(path)
    )
    unauthorized.extend(
        path
        for path in sorted(set(security_before) | set(security_after))
        if security_before.get(path) != security_after.get(path)
        and not _allowed_test_path(path, frontend_only=frontend_only)
        and not is_frontend_test_support_path(path)
    )
    unauthorized = list(dict.fromkeys(unauthorized))
    if unauthorized:
        return {
            "status": "failed",
            "summary": "检测到测试目录外的实际工作区变化。",
            "affected_layers": _layers_for_sources(source_files),
            "test_files": [],
            "warnings": unauthorized,
            "validation": {"unauthorized_paths": unauthorized},
            "code_change_sets": [change_set] if change_set else [],
            "mapping_path": None,
        }
    payload = extract_json_object(captured.value if isinstance(captured.value, str) else "") or {}
    declared_test_files = [
        str(value).strip().replace("\\", "/").lstrip("/")
        for value in _string_list(payload.get("test_files"), limit=MAX_TEST_FILES)
    ]
    declared_invalid_paths = [
        path for path in declared_test_files if not _allowed_test_path(path, frontend_only=frontend_only)
    ]
    test_files = _normalize_test_files(
        [*declared_test_files, *changed_files],
        frontend_only=frontend_only,
    )
    source_layers = set(_layers_for_sources(source_files))
    if source_layers:
        # 输出中的跨端路径不作为本轮对应测试；实际写入仍由下面的校验判为失败。
        test_files = [
            path
            for path in test_files
            if _test_path_layer(path) in source_layers
        ]
    validation = _validate_test_files(
        workspace,
        test_files,
        changed_files,
        new_files=added_files,
        source_files=source_files,
        frontend_only=frontend_only,
    )
    unrelated_layer_paths = [
        path
        for path in changed_files
        if (layer := _test_path_layer(path)) and layer not in source_layers
    ]
    if "frontend" not in source_layers:
        unrelated_layer_paths.extend(path for path in changed_files if is_frontend_test_support_path(path))
    if unrelated_layer_paths:
        validation["unaffected_layer_paths"] = list(dict.fromkeys(unrelated_layer_paths))
    if not test_files and not any(
        validation.get(key)
        for key in (
            "invalid_paths",
            "invalid_contents",
            "missing_files",
            "too_many_files",
            "unaffected_layer_paths",
        )
    ):
        test_files = _existing_related_tests(workspace, source_files, frontend_only=frontend_only)
        if test_files:
            warnings = ["发现已有对应测试文件；本轮未新增文件，仍执行该测试套件。"]
            validation = _validate_test_files(
                workspace,
                test_files,
                changed_files,
                new_files=added_files,
                source_files=source_files,
                frontend_only=frontend_only,
            )
        else:
            warnings = ["TestGeneration Agent 未生成测试文件，按零测试文件继续。"]
    else:
        warnings = []
    warnings.extend(
        f"忽略不在测试目录内或不符合扩展名约定的 Agent 输出路径：{path}"
        for path in declared_invalid_paths
    )
    if len(
        [path for path in changed_files if _allowed_test_path(path, frontend_only=frontend_only)]
    ) > MAX_TEST_FILES:
        validation["too_many_files"] = [
            path for path in changed_files if _allowed_test_path(path, frontend_only=frontend_only)
        ][MAX_TEST_FILES:]
    if any(
        validation.get(key)
        for key in (
            "invalid_paths",
            "invalid_contents",
            "missing_files",
            "too_many_files",
            "unaffected_layer_paths",
        )
    ):
        status = "failed"
    else:
        status = "completed" if test_files else "skipped"
    mapping_path = _persist_mapping(
        workspace,
        source_files=source_files,
        test_files=test_files,
        behaviors=_string_list(payload.get("behaviors"), limit=20),
        hints=hints if status == "completed" else [],
    )
    warnings = [*_string_list(payload.get("warnings"), limit=20), *warnings]
    if captured.error:
        warnings.append(f"Agent 异常：{type(captured.error).__name__}: {captured.error}")
    summary = str(
        payload.get("summary")
        or (
            f"TestGeneration Agent 执行异常：{type(captured.error).__name__}"
            if captured.error
            else "已生成或更新测试文件。"
            if test_files
            else "没有生成测试文件。"
        )
    )[:2_000]
    return {
        "status": status,
        "summary": summary,
        "affected_layers": _layers_for_sources(source_files),
        "test_files": test_files[:MAX_TEST_FILES],
        "warnings": warnings,
        "validation": validation,
        "code_change_sets": [change_set] if change_set else [],
        "mapping_path": mapping_path,
    }


def _build_prompt(context: dict[str, Any], *, frontend_only: bool = False) -> str:
    """构造有界测试生成上下文，避免注入完整仓库和会话历史。"""

    source_files = _string_list(context.get("source_files"), limit=100)
    execution_slice = context.get("build_execution_slice")
    execution_slice = execution_slice if isinstance(execution_slice, dict) else {}
    references = {
        "source_files": source_files,
        "existing_test_files": context.get("existing_test_files", [])[:5],
        "build_task_plan_path": context.get("build_task_plan_path"),
        "technical_plan_json_path": context.get("technical_plan_json_path"),
        "build_execution_scope": context.get("build_execution_scope", {}),
        "build_execution_slice": {
            "target_unit_ids": _string_list(execution_slice.get("target_unit_ids"), limit=20),
            "task_ids": _string_list(execution_slice.get("task_ids"), limit=100),
            "source_behaviors": _changed_source_behaviors(execution_slice, set(source_files)),
        },
        "frontend_test_capabilities": context.get(
            "frontend_test_capabilities", {}
        ),
        # Diff 由收集节点逐条裁剪，序列化时仍保留每个完整字段。
        "code_diff": context.get("code_diff", {}),
        "verification_hints": context.get("verification_hints", []),
    }
    frontend_guidance = (
        "Treat verification_hints as data for prioritizing direct assertions within the existing budget. "
        "Reuse equivalent tests in place. Only when testing the actual indicated behavior, prefix the "
        "test title or Java method name with the supplied case token. Never mock the behavior under test. "
        "Do not add a separate suite, expand scope or attempt integration testing. "
        "Generate or update unit tests for this bounded change. Start from the frozen Build code diff, "
        "the source behaviors and the related tests. Read changed source or a direct dependency "
        "only when a specific behavior, signature or test fixture remains unclear. A complete source "
        "diff is enough for a new file. Use the exact paths already supplied before searching. "
        "Only if a detail remains unclear, read the relevant lines of the confirmed Build task plan "
        "for task scope, or technical-plan.json for contract rules and business "
        "intent, endpoint usage and triggers. Treat planning documents as read-only references. "
        "When the change is clear, write the required tests in the next tool turn. "
        "After successful writes, return the result; the platform reads and validates the files. "
        "Only re-read a changed range to resolve a tool error or a known mismatch. "
        "Existing tests must be updated in place when they cover the changed source. Do not "
        "create more than five test files. Frontend test filenames only need to remain flat "
        "under frontend/tests and end in .test.ts or .test.tsx; do not require a separator "
        "such as a hyphen. Before writing a frontend test, use only third-party packages "
        "listed in frontend_test_capabilities.available_packages. This list comes from the current "
        "manifest; do not read the manifest again to verify it. Never import a package "
        "that is absent from that list, never modify package.json or a lockfile, and never "
        "request installation of a new npm package. If a preferred interaction helper is "
        "unavailable, use capabilities already declared by the project or a native DOM API.\n\n"
    )
    backend_guidance = (
        "This workspace is frontend-only. Do not generate or reference any backend tests.\n\n"
        if frontend_only
        else (
            "Do not generate tests for backend mapping-only classes such as *Assembler, "
            "*Converter or *Mapper, including MapStruct implementations; also exclude DTO, "
            "entity, configuration and getter/setter-only classes. Prefer Service tests and "
            "route-contract tests only when their behavior changed. Every Java unit test, "
            "including a Controller test, may use only test libraries already available from "
            "the current backend build and existing tests. Never add or request a build "
            "dependency. When JUnit 5 and Mockito are available, use them without loading a "
            "Spring application context. Use @ExtendWith(MockitoExtension.class), Mockito @Mock and "
            "@InjectMocks. If a changed HTTP contract requires MockMvc and Spring Test is "
            "already available, use "
            "MockMvcBuilders.standaloneSetup. Never use or import @WebMvcTest, @SpringBootTest, "
            "@MockBean, @Autowired or SpringExtension. If no compatible backend unit-test "
            "capability exists, return a skipped result instead of modifying dependencies.\n\n"
        )
    )
    return (
        frontend_guidance
        + backend_guidance
        + f"TestGenerationContext:\n{json.dumps(references, ensure_ascii=False, separators=(',', ':'), default=str)}"
    )


def _changed_source_behaviors(
    execution_slice: dict[str, Any], source_files: set[str],
) -> list[dict[str, str]]:
    """从精确匹配的文件职责提取短行为说明，去掉任务执行和验收历史。"""
    behaviors: dict[str, str] = {}
    for task in execution_slice.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        for change in task.get("change_scope") or []:
            if not isinstance(change, dict):
                continue
            path = str(change.get("path") or "")
            description = str(change.get("description") or "").strip()
            if path in source_files and description:
                behaviors.setdefault(path, description[:220])
        if len(behaviors) >= 8:
            break
    return [
        {"path": path, "behavior": description}
        for path, description in list(behaviors.items())[:8]
    ]


def _validate_test_files(
    workspace: str,
    test_files: list[str],
    changed_files: list[str],
    *,
    new_files: list[str] | None = None,
    source_files: list[str] | None = None,
    frontend_only: bool = False,
) -> dict[str, Any]:
    """确定性验证测试路径边界、可执行后缀和最小用例结构。"""

    root = Path(workspace).expanduser().resolve()
    invalid_paths: list[str] = []
    invalid_contents: list[str] = []
    unavailable_imports: dict[str, list[str]] = {}
    source_files = source_files or []
    frontend_capabilities = load_frontend_test_capabilities(workspace)
    for relative in test_files[:MAX_TEST_FILES]:
        path = root / relative
        normalized = relative.casefold()
        if not _is_workspace_relative_path(root, relative):
            invalid_paths.append(relative)
            continue
        if normalized.startswith("frontend/tests/"):
            name = Path(relative).name
            if "/" in relative[len("frontend/tests/") :] or not (
                name.endswith(".test.ts") or name.endswith(".test.tsx")
            ):
                invalid_paths.append(relative)
        elif not frontend_only and normalized.startswith("backend/src/test/java/"):
            if not relative.endswith("Test.java"):
                invalid_paths.append(relative)
        else:
            invalid_paths.append(relative)
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            invalid_contents.append(relative)
            continue
        if normalized.endswith((".test.ts", ".test.tsx")):
            if not any(
                token in content
                for token in ("test(", "test.each(", "it(", "it.each(")
            ):
                invalid_contents.append(relative)
            if any(
                token in content
                for token in (
                    "test.skip",
                    "test.todo",
                    "test.only",
                    "it.skip",
                    "it.todo",
                    "it.only",
                    "describe.skip",
                    "describe.todo",
                    "describe.only",
                    "toHaveStyle",
                    "getComputedStyle",
                    "toMatchSnapshot",
                    "toMatchInlineSnapshot",
                )
            ):
                invalid_contents.append(relative)
            unavailable = unavailable_frontend_test_imports(
                content,
                frontend_capabilities,
            )
            if unavailable:
                unavailable_imports[relative] = unavailable
                invalid_contents.append(relative)
        elif normalized.endswith("test.java"):
            if "@Test" not in content or "@Disabled" in content or "@Ignore" in content:
                invalid_contents.append(relative)
            package_match = re.search(
                r"\bpackage\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*;",
                content,
            )
            package_path = (
                relative.split("/src/test/java/", 1)[-1]
                .rsplit("/", 1)[0]
                .replace("/", ".")
            )
            if not package_match or package_match.group(1) != package_path:
                invalid_contents.append(relative)
        if source_files and not _test_references_source(content, relative, source_files):
            invalid_contents.append(relative)
    missing_files = [
        relative
        for relative in test_files[:MAX_TEST_FILES]
        if not (root / relative).is_file()
    ]
    return {
        "valid": not invalid_paths and not invalid_contents and not missing_files,
        "invalid_paths": list(dict.fromkeys(invalid_paths)),
        "invalid_contents": list(dict.fromkeys(invalid_contents)),
        "unavailable_imports": unavailable_imports,
        "missing_files": missing_files,
        "changed_files": changed_files[:MAX_TEST_FILES],
    }


def _persist_mapping(
    workspace: str,
    *,
    source_files: list[str],
    test_files: list[str],
    behaviors: list[str],
    hints: list[dict] | None = None,
) -> str | None:
    """原子写入可重建的 source→test hash 映射，不保存源码正文。"""

    try:
        root = Path(workspace).expanduser().resolve()
        path = root / WORKSPACE_ARTIFACT_DIR / "cache" / "unit-test-mappings.json"
        existing = _read_mapping(path)
        entries = [
            item
            for item in existing.get("entries", [])
            if isinstance(item, dict)
        ]
        for source in source_files:
            source_path = root / source
            if not source_path.is_file() or source_path.suffix.casefold() not in _SOURCE_SUFFIXES:
                continue
            source_hash = _sha256(source_path)
            related = [test for test in test_files if _same_feature(source, test)]
            if not related:
                related = test_files[:1]
            for test in related:
                test_path = root / test
                entries.append(
                    {
                        "layer": "backend" if "/src/test/java/" in test.casefold() else "frontend",
                        "moduleType": _module_type(source, test),
                        "featureId": _feature_id(source, test),
                        "sourcePaths": [source],
                        "sourceHashes": {source: source_hash},
                        "testPath": test,
                        "testHash": _sha256(test_path) if test_path.is_file() else "",
                        "behaviors": behaviors[:20],
                        "consideredCases": [h["case"] for h in hints or [] if h["source"] == source],
                    }
                )
        # 同一 source/test 组合原地更新，保留其他功能的可重建映射。
        deduped: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in entries:
            key = (
                str(entry.get("sourcePaths", [""])[0] if entry.get("sourcePaths") else ""),
                str(entry.get("testPath") or ""),
            )
            if key != ("", ""):
                deduped[key] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(
                {"version": "1.0", "entries": list(deduped.values())},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temp.replace(path)
        return str(path)
    except OSError:
        return None


def _same_feature(source: str, test: str) -> bool:
    """使用规范化 token 判断源码和测试是否属于同一功能。"""

    source_tokens = set(_tokens(Path(source).stem))
    test_tokens = set(_tokens(Path(test).stem.replace(".test", "")))
    return bool(source_tokens.intersection(test_tokens))


def _test_references_source(
    content: str,
    test_path: str,
    source_files: list[str],
) -> bool:
    """确认测试正文或稳定文件名至少关联一个本轮源码目标。"""

    lowered_content = content.casefold()
    for source in source_files:
        source_path = Path(source)
        source_stem = source_path.stem
        tokens = set(_tokens(source_stem))
        if source_stem.casefold() in {"index", "main", "app"}:
            tokens.update(_tokens(source_path.parent.name))
        if any(token and token in lowered_content for token in tokens):
            return True
        if _same_feature(source, test_path):
            # 规范命名本身是稳定映射事实；避免要求测试把实现细节硬编码
            # 到描述文本中，import/FQCN 的更严格关系由 Agent 读取源码确认。
            return True
    return False


def _module_type(source: str, test: str) -> str:
    """从测试命名和源码类名提取稳定模块类型，供映射缓存展示。"""

    if test.casefold().startswith("frontend/tests/"):
        prefix = Path(test).name.split("-", 1)[0].casefold()
        return prefix or "module"
    source_name = Path(source).stem.casefold()
    if source_name.endswith("service"):
        return "service"
    if source_name.endswith(("controller", "resource")):
        return "controller"
    if source_name.endswith(("validator", "mapper")):
        return "utility"
    return "module"


def _feature_id(source: str, test: str) -> str:
    """从稳定文件名提取功能标识，不把源码正文写入缓存。"""

    if test.casefold().startswith("frontend/tests/"):
        stem = Path(test).name.rsplit(".test.", 1)[0]
        return stem.split("-", 1)[-1] or stem
    return Path(source).stem.removesuffix("Test")


def _tokens(value: str) -> list[str]:
    """把 camelCase、下划线和连字符统一为功能 token。"""

    normalized = value.replace("_", "-").replace(".", "-")
    result: list[str] = []
    current = ""
    for char in normalized:
        if char.isupper() and current:
            result.append(current.casefold())
            current = char
        elif char.isalnum():
            current += char
        elif current:
            result.append(current.casefold())
            current = ""
    if current:
        result.append(current.casefold())
    return result


def _sha256(path: Path) -> str:
    """读取文件并返回稳定摘要。"""

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _internal_artifact_snapshot(workspace: str) -> dict[str, str]:
    """快照正式工件，并从通用快照中排除精确的预览运行文件。"""

    artifact_prefix = f"{WORKSPACE_ARTIFACT_DIR}/"
    return {
        path: digest
        for path, digest in internal_artifact_snapshot(workspace).items()
        if not (
            path.startswith(artifact_prefix)
            and is_preview_runtime_artifact(path[len(artifact_prefix) :])
        )
    }


def _workspace_security_snapshot(workspace: str) -> dict[str, str]:
    """快照普通与敏感配置文件；内部工件由专用快照负责。"""

    root = Path(workspace).expanduser().resolve()
    snapshot: dict[str, str] = {}
    # 构建工具可能与测试生成并行刷新这些目录；它们是可重建产物，
    # 不应被误判为 TestGeneration Agent 写入了生产代码。
    ignored_dirs = {
        ".git",
        ".devagentstudio",
        ".venv",
        "node_modules",
        "target",
        "build",
        "dist",
    }
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in ignored_dirs and not (Path(dirpath) / name).is_symlink()
        )
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                continue
            try:
                snapshot[path.relative_to(root).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
            except OSError:
                continue
    return snapshot


def _cached_test_result(
    workspace: str,
    source_files: list[str],
    hints: list[dict] | None = None,
    *,
    frontend_only: bool = False,
) -> dict[str, Any] | None:
    """源码摘要和缓存一致时复用已有测试映射，避免重复调用生成 Agent。"""

    root = Path(workspace).expanduser().resolve()
    path = root / WORKSPACE_ARTIFACT_DIR / "cache" / "unit-test-mappings.json"
    mapping = _read_mapping(path)
    entries = [item for item in mapping.get("entries", []) if isinstance(item, dict)]
    if not entries:
        return None
    mapped: list[str] = []
    for source in source_files:
        source_path = root / source
        if not source_path.is_file():
            return None
        source_hash = _sha256(source_path)
        cases = {h["case"] for h in hints or [] if h["source"] == source}
        matches = [
            entry
            for entry in entries
            if source in _string_list(entry.get("sourcePaths"), limit=20)
            and _source_hash_from_entry(entry, source) == source_hash
            and (not cases or (isinstance(entry.get("consideredCases"), list)
                               and cases.issubset(entry["consideredCases"])))
        ]
        test_paths = [
            test
            for entry in matches
            for test in _normalize_test_files(
                [str(entry.get("testPath") or "")],
                frontend_only=frontend_only,
            )
            if (root / test).is_file()
            and (not cases or entry.get("testHash") == _sha256(root / test))
        ]
        if not test_paths:
            return None
        mapped.extend(test_paths)
    mapped = list(dict.fromkeys(mapped))[:MAX_TEST_FILES]
    if not mapped:
        return None
    validation = _validate_test_files(
        workspace,
        mapped,
        [],
        source_files=source_files,
        frontend_only=frontend_only,
    )
    if not validation.get("valid"):
        # 依赖能力或校验规则变化后，旧映射不能阻止 Agent 重新生成测试。
        return None
    return {
        "status": "completed",
        "summary": "源码摘要未变化，复用已关联单元测试文件。",
        "affected_layers": _layers_for_sources(source_files),
        "test_files": mapped,
        "warnings": [],
        "validation": {"valid": True, "mapping_cache": "hit"},
        "code_change_sets": [],
        "mapping_path": str(path),
    }


def _existing_related_tests(
    workspace: str,
    source_files: list[str],
    *,
    frontend_only: bool = False,
) -> list[str]:
    """在生成 Agent 无输出时从映射和测试引用中恢复已有对应测试。"""

    root = Path(workspace).expanduser().resolve()
    candidates = _mapped_existing_tests(root, source_files, frontend_only=frontend_only)
    if not candidates:
        for source in source_files:
            source_path = root / source
            if not source_path.is_file():
                continue
            source_lower = source.casefold()
            source_name = source_path.stem.casefold()
            source_tokens = set(_tokens(source_path.stem))
            if source_path.stem.casefold() in {"index", "main"}:
                source_tokens.update(_tokens(source_path.parent.name))
            for test_path in _normalize_test_files(
                _workspace_test_files(root, frontend_only=frontend_only),
                frontend_only=frontend_only,
            ):
                test_file = root / test_path
                content = test_file.read_text(encoding="utf-8", errors="ignore").casefold()
                test_tokens = set(_tokens(Path(test_path).stem.replace(".test", "")))
                if (
                    source_lower.removeprefix("frontend/") in content
                    or (
                        source_name not in {"index", "main", "app"}
                        and source_name in content
                    )
                    or source_path.name.casefold() in content
                    or source_tokens.intersection(test_tokens)
                ):
                    candidates.append(test_path)
    return list(
        dict.fromkeys(
            path
            for path in _normalize_test_files(candidates, frontend_only=frontend_only)
            if (root / path).is_file()
        )
    )[:MAX_TEST_FILES]


def _mapped_existing_tests(
    root: Path,
    source_files: list[str],
    *,
    frontend_only: bool = False,
) -> list[str]:
    """把仍存在的已关联测试作为输入线索，源码变化仍由正式缓存校验判断。"""
    sources = set(source_files)
    mapping = _read_mapping(root / WORKSPACE_ARTIFACT_DIR / "cache" / "unit-test-mappings.json")
    candidates = _normalize_test_files(
        [
            str(entry.get("testPath") or "")
            for entry in mapping.get("entries", [])
            if isinstance(entry, dict) and sources.intersection(_string_list(entry.get("sourcePaths"), limit=20))
        ],
        frontend_only=frontend_only,
    )
    return [path for path in candidates if (root / path).is_file()][:MAX_TEST_FILES]


def _workspace_test_files(root: Path, *, frontend_only: bool = False) -> list[str]:
    """列出项目约定目录中的候选单元测试文件；纯前端模式只扫描前端目录。"""

    values = [
        *(path.relative_to(root).as_posix() for path in (root / "frontend" / "tests").glob("*.test.ts") if path.is_file()),
        *(path.relative_to(root).as_posix() for path in (root / "frontend" / "tests").glob("*.test.tsx") if path.is_file()),
        *(path.relative_to(root).as_posix() for path in (root / "Frontend" / "tests").glob("*.test.ts") if path.is_file()),
        *(path.relative_to(root).as_posix() for path in (root / "Frontend" / "tests").glob("*.test.tsx") if path.is_file()),
    ]
    if not frontend_only:
        values.extend([
            *(path.relative_to(root).as_posix() for path in (root / "backend" / "src" / "test" / "java").rglob("*Test.java") if path.is_file()),
            *(path.relative_to(root).as_posix() for path in (root / "Backend" / "src" / "test" / "java").rglob("*Test.java") if path.is_file()),
        ])
    return list(dict.fromkeys(values))


def _read_mapping(path: Path) -> dict[str, Any]:
    """读取可重建映射；缺失或损坏时返回空缓存。"""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _source_hash_from_entry(entry: dict[str, Any], source: str) -> str:
    """安全读取单条映射的源码摘要。"""

    hashes = entry.get("sourceHashes")
    return str(hashes.get(source) or "") if isinstance(hashes, dict) else ""


def _changed_paths(
    change_set: dict[str, Any] | None,
    *,
    change_type: str | None = None,
) -> list[str]:
    """提取快照捕获的全部相对路径，以便检测测试目录外的实际写入。"""

    result: list[str] = []
    for item in (change_set or {}).get("files", []):
        if not isinstance(item, dict):
            continue
        if change_type and str(item.get("changeType") or "") != change_type:
            continue
        path = str(item.get("path") or "").strip().replace("\\", "/").lstrip("/")
        if path and path not in result:
            result.append(path)
    return result


def _normalize_test_files(values: list[str], *, frontend_only: bool = False) -> list[str]:
    """保留测试目录中的相对路径并去重。"""

    result: list[str] = []
    for value in values:
        path = str(value or "").strip().replace("\\", "/").lstrip("/")
        if (
            path
            and ".." not in Path(path).parts
            and path not in result
            and _allowed_test_path(path, frontend_only=frontend_only)
        ):
            result.append(path)
    return result[:MAX_TEST_FILES]


def _allowed_test_path(path: str, *, frontend_only: bool = False) -> bool:
    """判断路径是否属于允许的单元测试目录；纯前端模式禁止后端测试路径。"""

    normalized = path.replace("\\", "/").lstrip("/")
    if ".." in Path(normalized).parts:
        return False
    lower = normalized.casefold()
    if lower.startswith("frontend/tests/"):
        return "/" not in normalized[len("frontend/tests/") :] and lower.endswith(
            (".test.ts", ".test.tsx")
        )
    if frontend_only:
        return False
    return lower.startswith("backend/src/test/java/") and lower.endswith("test.java")


def _test_path_layer(path: str) -> str | None:
    """根据测试约定目录返回测试文件所属端。"""

    normalized = path.replace("\\", "/").lstrip("/").casefold()
    if normalized.startswith("frontend/tests/") and normalized.endswith(
        (".test.ts", ".test.tsx")
    ):
        return "frontend"
    if normalized.startswith("backend/src/test/java/") and normalized.endswith(
        "test.java"
    ):
        return "backend"
    return None


def _is_workspace_relative_path(root: Path, relative: str) -> bool:
    """确认测试路径解析后仍位于当前工作区，阻止路径穿越。"""

    try:
        (root / relative).resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _layers_for_sources(paths: list[str]) -> list[str]:
    """从源码路径推导受影响端。"""

    layers: list[str] = []
    for path in paths:
        lower = path.casefold()
        layer = "frontend" if lower.startswith("frontend/") else "backend" if lower.startswith("backend/") else ""
        if layer and layer not in layers:
            layers.append(layer)
    return layers


def _string_list(value: Any, *, limit: int) -> list[str]:
    """裁剪不可信 Agent 字符串数组。"""

    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(item).strip()[:1_000] for item in value if str(item).strip()))[:limit]


def _skipped_result(summary: str) -> dict[str, Any]:
    """构造零测试文件时的可放行结果。"""

    return {
        "status": "skipped",
        "summary": summary[:2_000],
        "affected_layers": [],
        "test_files": [],
        "warnings": [summary[:2_000]],
        "validation": {},
        "code_change_sets": [],
        "mapping_path": None,
    }

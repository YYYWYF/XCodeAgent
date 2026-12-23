"""代码审查 Agent 调用、结果校验和安全归一化。"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path, PurePosixPath
from typing import Any

from app.agents.model_operations import model_operation
from app.agents.tool_activity_stream import ToolActivityCallback, invoke_agent_with_tool_activity
from app.agents.code_analyze.scope import (
    is_code_analyze_read_path,
    is_code_review_diff_path,
    normalize_virtual_path,
)
from app.services.builtin_skills import FRONTEND_CODE_SCAN_SKILL_NAME, resolve_builtin_skills_root
from app.services.development_review_files import current_review_file, reviewable_file_path
from app.utils.model_output import extract_json_object


logger = logging.getLogger(__name__)

MAX_REVIEW_ISSUES = 100
ALLOWED_REPAIR_ACTIONS = {"pnpm_install"}
REQUIRED_SKILLS = {
    "/.devagentstudio/builtin-skills/frontend-code-scan/SKILL.md": "frontend-code-scan",
    "/.devagentstudio/builtin-skills/backend-code-scan/SKILL.md": "backend-code-scan",
}
REQUIRED_SKILL_PATHS = {
    *REQUIRED_SKILLS,
    "/.devagentstudio/builtin-skills/backend-code-scan/references/rules-reference.md",
}
FRONTEND_ONLY_REQUIRED_SKILL_PATHS = {
    "/.devagentstudio/builtin-skills/frontend-code-scan/SKILL.md",
}


def analyze_workspace_code(
    state: dict[str, Any],
    workspace: str | None,
    *,
    on_tool_activity: ToolActivityCallback | None = None,
    review_mode: str = "full",
    review_files: list[str] | None = None,
) -> dict[str, Any]:
    """调用 CodeAnalyze Agent 并返回可投影的安全审查结果。"""

    if not workspace:
        raise ValueError("代码审查需要显式用户 workspaceRoot。")
    from app.agents import create_agent_bundle
    from app.services.template_reconcile.desired import is_frontend_only_workspace

    frontend_only = is_frontend_only_workspace(workspace)
    required_skill_paths = (
        FRONTEND_ONLY_REQUIRED_SKILL_PATHS if frontend_only else REQUIRED_SKILL_PATHS
    )
    selected_files = sorted(set(review_files or [])) if review_mode == "diff" else []
    if review_mode == "diff" and not selected_files:
        raise ValueError("Diff 审查没有可读取的开发阶段变动文件。")
    if review_mode == "diff" and any(
        reviewable_file_path(path) != path
        or not is_code_review_diff_path(path, frontend_only=frontend_only)
        or not current_review_file(workspace, path)
        for path in selected_files
    ):
        raise ValueError("Diff 审查文件清单包含不可读取的路径。")
    prompt = _build_prompt(
        state,
        review_mode=review_mode,
        review_files=selected_files,
        frontend_only=frontend_only,
    )
    from app.services.retry_guidance import current_retry_guidance, retry_guidance_prompt
    guidance = current_retry_guidance()
    if guidance and guidance.target == "code_review_scan":
        prompt += retry_guidance_prompt(target="code_review_scan", rules="扫描保持只读；建议不能授权修改代码或跳过问题。")
    if review_mode == "diff" or frontend_only:
        from app.agents.code_analyze.agent import create_code_analyze_agent
        from app.agents.model_factory import create_chat_model
        from app.config import Settings

        readable_files: frozenset[str] | None = None
        if review_mode == "diff":
            files = set(selected_files)
            if files.intersection({"frontend/package.json", "frontend/pnpm-lock.yaml"}):
                for companion in ("frontend/package.json", "frontend/pnpm-lock.yaml"):
                    if current_review_file(workspace, companion):
                        files.add(companion)
            readable_files = frozenset(files)
        agent = create_code_analyze_agent(
            create_chat_model(Settings.from_env()),
            workspace_root=workspace,
            allowed_files=readable_files,
            frontend_only=frontend_only,
        )
    else:
        agent = create_agent_bundle(workspace).code_analyze
    last_error: Exception | None = None
    raw: Any = None
    observed_skill_reads: set[str] = set()
    observed_source_reads: set[str] = set()
    for attempt in range(2):
        current_skill_reads: set[str] = set()
        current_source_reads: set[str] = set()

        def observe(activity: dict[str, Any]) -> None:
            """记录本次尝试的必需 Skill 读取，并转发非敏感工具活动。"""

            if (
                activity.get("tool") == "read_file"
                and activity.get("status") == "completed"
            ):
                path = str(activity.get("path") or "")
                if path in required_skill_paths:
                    current_skill_reads.add(path)
                if review_mode == "diff":
                    current_source_reads.add(normalize_virtual_path(path))
            if on_tool_activity:
                on_tool_activity(activity)

        try:
            with model_operation("review_changed_code" if review_mode == "diff" else "review_code", business_stage="code_review"):
                raw = invoke_agent_with_tool_activity(
                    agent,
                    {"messages": [{"role": "user", "content": prompt}]},
                    workspace=workspace,
                    on_tool_activity=observe,
                )
            observed_skill_reads = current_skill_reads
            observed_source_reads = current_source_reads
            break
        except Exception as exc:  # noqa: BLE001 - 仅 Agent 执行异常允许一次受控重试
            last_error = exc
            if attempt == 1:
                raise ValueError(f"CodeAnalyze Agent 审查失败：{last_error}") from last_error

    # 已完成扫描后的协议校验不得重新调用 Agent，避免因可归一化的结果格式造成整轮重复扫描。
    try:
        if not required_skill_paths <= observed_skill_reads:
            raise ValueError(
                "CodeAnalyze Agent 未读取前端扫描 Skill。"
                if frontend_only
                else "CodeAnalyze Agent 未读取完整的前后端扫描 Skill 和规则引用。"
            )
        if review_mode == "diff" and not set(selected_files) <= observed_source_reads:
            raise ValueError("CodeAnalyze Agent 未读取全部开发阶段变动文件。")
        payload = extract_json_object(raw if isinstance(raw, str) else "")
        if not isinstance(payload, dict):
            raise ValueError("CodeAnalyze Agent 返回的审查结果不是合法 JSON。")
        result = normalize_code_review_result(
            payload,
            workspace=workspace,
            allowed_issue_paths=set(selected_files) if review_mode == "diff" else None,
            frontend_only=frontend_only,
        )
        if review_mode == "diff":
            result["review_mode"] = "diff"
            result["review_files"] = selected_files
            result["review_file_count"] = len(selected_files)
            result["summary"] = f"Diff 审查完成，读取 {len(selected_files)} 个变动文件，发现 {result['issue_count']} 个问题。"
            for target in result["targets"]:
                side = target["side"]
                target["scanned_file_count"] = sum(
                    path.startswith("frontend/" if side == "frontend" else "backend/")
                    for path in selected_files
                )
        else:
            result["review_mode"] = "full"
        return result
    except Exception as exc:  # noqa: BLE001 - 节点统一投影安全错误摘要
        raise ValueError(f"CodeAnalyze Agent 审查失败：{exc}") from exc


def normalize_code_review_result(
    payload: dict[str, Any],
    *,
    workspace: str | None = None,
    allowed_issue_paths: set[str] | None = None,
    frontend_only: bool = False,
) -> dict[str, Any]:
    """校验 Agent 输出、裁剪敏感字段并限制问题数量。"""

    reported_status = str(payload.get("status") or "").strip().lower()
    frontend_scan_warning = _frontend_scan_warning()
    skill_requires_pnpm_install = _frontend_skill_requires_pnpm_install()
    allowed_sides = {"frontend"} if frontend_only else {"frontend", "backend"}
    issues: list[dict[str, Any]] = []
    normalized_issue_count = 0
    seen: set[tuple[str, str, str, int, str]] = set()
    seen_ids: set[str] = set()
    raw_issues = payload.get("issues", payload.get("findings"))
    if not isinstance(raw_issues, list):
        raw_issues = []
    for raw in raw_issues:
        if not isinstance(raw, dict):
            raise ValueError("审查问题必须是结构化对象。")
        side = str(raw.get("side") or "").strip().lower()
        # 前端 Skill 只有占位内容时不存在可执行规则，模型生成的前端问题属于无依据结果，必须丢弃。
        if side == "frontend" and frontend_scan_warning:
            continue
        file_path = _normalize_issue_path(
            raw.get("file", raw.get("filePath", raw.get("path"))),
            side=side,
            workspace=workspace,
            backend_root="backend" if allowed_issue_paths is not None else "backend/src/main/java",
        )
        expected_prefix = "frontend/" if side == "frontend" else (
            "backend/" if allowed_issue_paths is not None else "backend/src/main/java/"
        )
        # 模型可能在结果中声明工作区外、依赖目录或跨端文件；这些声明不再让
        # 整次扫描失败，只从公开问题中丢弃。真实文件读取仍受只读 Backend 限制。
        if (
            side not in allowed_sides
            or not file_path.startswith(expected_prefix)
            or not (
                is_code_review_diff_path(file_path, frontend_only=frontend_only)
                if allowed_issue_paths is not None
                else is_code_analyze_read_path(file_path, frontend_only=frontend_only)
            )
            or (allowed_issue_paths is not None and file_path not in allowed_issue_paths)
        ):
            continue
        severity = str(raw.get("severity") or "medium").strip().lower()
        if severity not in {"critical", "high", "medium", "low"}:
            severity = "medium"
        line = raw.get("line")
        line_number = (
            int(line)
            if isinstance(line, int) and not isinstance(line, bool) and line > 0
            else None
        )
        normalized = {
            "id": str(raw.get("id", raw.get("issue_id")) or "").strip()[:120],
            "side": side,
            "rule_id": str(raw.get("rule_id", raw.get("ruleId")) or "").strip()[:80] or None,
            "severity": severity,
            "title": _safe_review_text(raw.get("title") or "未命名问题", workspace)[:240],
            "summary": _safe_review_text(
                raw.get("summary") or "未提供问题说明。", workspace
            )[:800],
            "file": file_path,
            "line": line_number,
            "repair_actions": _normalize_repair_actions(
                raw.get("repair_actions", raw.get("repairActions")),
                side=side,
            ),
        }
        identity = (
            side,
            normalized["rule_id"] or "",
            file_path,
            line_number or 0,
            normalized["title"],
        )
        if identity in seen:
            continue
        seen.add(identity)
        normalized["id"] = normalized["id"] or _issue_id(identity)
        if normalized["id"] in seen_ids:
            normalized["id"] = _issue_id(identity)
        seen_ids.add(normalized["id"])
        normalized_issue_count += 1
        _enforce_skill_repair_actions(
            normalized, skill_requires_pnpm_install=skill_requires_pnpm_install
        )
        if len(issues) < MAX_REVIEW_ISSUES:
            issues.append(normalized)

    # 模型可能把“发现规范问题”表达为 failed/issues_found；只要至少一个问题已通过
    # 目录、端类型和字段校验，扫描本身就属于成功完成，不能阻断后续问题列表投影。
    if reported_status != "completed":
        if normalized_issue_count == 0:
            raise ValueError("审查结果 status 必须为 completed。")
        logger.warning(
            "CodeAnalyze Agent 返回非 completed 状态 %r，但包含 %d 个有效问题；已归一为 completed。",
            reported_status,
            normalized_issue_count,
        )

    targets = _normalize_targets(
        payload.get("targets", payload.get("scanTargets")),
        workspace=workspace,
        frontend_scan_warning=frontend_scan_warning,
        backend_root="backend" if allowed_issue_paths is not None else "backend/src/main/java",
        frontend_only=frontend_only,
    )
    loaded = _normalize_loaded_skills(
        payload.get("loaded_skills", payload.get("loadedSkills"))
    )
    expected_skills = {"frontend-code-scan"} if frontend_only else {"frontend-code-scan", "backend-code-scan"}
    if set(loaded) != expected_skills:
        raise ValueError(
            "审查结果缺少前端扫描 Skill。"
            if frontend_only
            else "审查结果缺少前后端扫描 Skill。"
        )
    summary = _safe_review_text(
        payload.get("summary") or ("前端代码审查完成。" if frontend_only else "前后端代码审查完成。"),
        workspace,
    )[:2_000]
    if frontend_scan_warning:
        summary = (
            f"代码审查完成，共发现 {normalized_issue_count} 个{'前端' if frontend_only else '后端'}问题；"
            f"{frontend_scan_warning}"
            if normalized_issue_count
            else f"代码审查完成，未发现需要处理的问题；{frontend_scan_warning}"
        )
    return {
        "status": "completed",
        "summary": summary,
        "issue_count": normalized_issue_count,
        "truncated": bool(payload.get("truncated", payload.get("isTruncated")))
        or normalized_issue_count > MAX_REVIEW_ISSUES,
        "loaded_skills": loaded,
        "targets": targets,
        "issues": issues,
    }


def _build_prompt(
    state: dict[str, Any],
    *,
    review_mode: str = "full",
    review_files: list[str] | None = None,
    frontend_only: bool = False,
) -> str:
    """构造只包含目标和当前工作区边界的审查提示。"""

    target = state.get("build_execution_scope")
    target = target if isinstance(target, dict) else {}
    if frontend_only:
        if review_mode == "diff":
            return (
                "开始审查前端代码（当前为纯前端工程，无本地后端目录）。严格先读取 frontend-code-scan Skill。\n"
                "本次仅允许读取下列开发阶段已完成模块的前端目标文件，以及 frontend-code-scan/SKILL.md。"
                "必须逐个读取每个目标文件的当前完整内容，文件超过单次读取限制时继续分段读取直到结尾。"
                "不得读取或搜索其他项目文件，也不得读取后端 Skill。\n"
                "按前端 Skill 的适用规则审查；问题位置仅限清单中的前端文件。"
                "如果 package.json 或 pnpm-lock.yaml 只变动一个，可以读取另一文件辅助判断，"
                "但不得报告未列入清单的文件问题。\n"
                f"当前构建目标：{json.dumps(target, ensure_ascii=False)}\n"
                "status 必须为 completed；发现问题只写入 issues。loaded_skills 仅包含 frontend-code-scan。"
                "targets 仅包含前端一项（side=frontend，root=frontend）。"
                "只返回约定 JSON，不修改任何文件。\n"
                + "\n".join(f"- /{path}" for path in review_files or [])
            )
        return (
            "开始审查前端代码（当前为纯前端工程，无本地后端目录）。严格先读取 frontend-code-scan Skill。\n"
            "允许的最大范围为 frontend/**（必须排除所有 node_modules 和敏感文件）；其他用户目录与后端 Skill 禁止读取。\n"
            f"当前构建目标：{json.dumps(target, ensure_ascii=False)}\n"
            "当前端 Skill 的修复方案要求执行 pnpm i/pnpm install 时，对应 issue 必须设置 "
            'repair_actions=["pnpm_install"]；否则设置空数组。不得声明其他修复动作。\n'
            "只要扫描执行完成，status 必须始终为 completed；发现规范问题只写入 issues，"
            "不得把 status 写成 failed、issues_found 或 non_compliant。\n"
            "loaded_skills 仅包含 frontend-code-scan；targets 仅包含前端一项（side=frontend，root=frontend）。\n"
            "只返回约定 JSON，不修改任何文件。"
        )
    if review_mode == "diff":
        return (
            "开始审查前后端代码。严格先读取两个扫描 Skill 和后端规则引用。\n"
            "本次仅允许读取下列开发阶段已完成模块的目标文件，以及三个必需 Skill 文件。"
            "必须逐个读取每个目标文件的当前完整内容，文件超过单次读取限制时继续分段读取直到结尾；"
            "包括清单中的后端 pom.xml、资源和配置文件。不得读取或搜索其他项目文件。\n"
            "前端 Skill 没有适用规则时仍须读取清单中的前端文件，但不得编造前端规则问题。"
            "按两个 Skill 的适用规则审查；问题位置仅限清单中的文件。"
            "如果 package.json 或 pnpm-lock.yaml 只变动一个，可以读取另一文件辅助判断，"
            "但不得报告未列入清单的文件问题。\n"
            f"当前构建目标：{json.dumps(target, ensure_ascii=False)}\n"
            "status 必须为 completed；发现问题只写入 issues。targets 使用 side、root、status、"
            "scanned_file_count 和可选 warning，前端 root 为 frontend，后端 root 为 backend。"
            "只返回约定 JSON，不修改任何文件。\n"
            + "\n".join(f"- /{path}" for path in review_files or [])
        )
    base = (
        "开始审查前后端代码。严格先读取两个扫描 Skill 和后端规则引用。\n"
        "允许的最大范围为 frontend/**（必须排除所有 node_modules 和敏感文件）与 "
        "backend/src/main/java/**；其他用户目录禁止读取。\n"
        "执行后端规则扫描；当前端 Skill 存在具体规则时，按规则读取并扫描 frontend 下的项目文件。\n"
        f"当前构建目标：{json.dumps(target, ensure_ascii=False)}\n"
        "前端 Skill 当前可能没有具体规则；没有具体规则时不得生成任何前端问题，"
        "不得读取 frontend 项目文件，只报告扫描目标、0 个扫描文件和规则未配置 warning。\n"
        "当前端 Skill 的修复方案要求执行 pnpm i/pnpm install 时，对应 issue 必须设置 "
        'repair_actions=["pnpm_install"]；否则设置空数组。不得声明其他修复动作。\n'
        "只要扫描执行完成，status 必须始终为 completed；发现规范问题只写入 issues，"
        "不得把 status 写成 failed、issues_found 或 non_compliant。\n"
        "targets 必须为数组，每项使用 side、root、status、scanned_file_count 和可选 warning。\n"
        "只返回约定 JSON，不修改任何文件。"
    )
    return base


def _normalize_targets(
    value: Any,
    *,
    workspace: str | None = None,
    frontend_scan_warning: str | None = None,
    backend_root: str = "backend/src/main/java",
    frontend_only: bool = False,
) -> list[dict[str, Any]]:
    """归一化扫描目标并拒绝第三方目录；纯前端模式只保留前端目标。"""

    raw_targets: dict[str, dict[str, Any]] = {}
    target_items = _target_items(value)
    expected_roots = {"frontend": "frontend"} if frontend_only else {"frontend": "frontend", "backend": backend_root}
    if target_items:
        for raw in target_items:
            if not isinstance(raw, dict):
                continue
            side = str(raw.get("side") or "").strip().lower()
            expected = expected_roots.get(side)
            root = _normalize_target_root(raw, expected=expected, workspace=workspace)
            if not expected or root != expected:
                # 越界目标仅是模型输出声明，不代表底层工具实际读取成功；忽略该项，
                # 后续仍按固定安全根生成规范化目标，不再把审查整体标记失败。
                continue
            status = str(raw.get("status") or "completed").strip().lower()
            if status not in {"completed", "skipped"}:
                status = "completed"
            count = raw.get(
                "scanned_file_count",
                raw.get(
                    "scannedFileCount",
                    raw.get("files_scanned", raw.get("file_count", 0)),
                ),
            )
            if side in raw_targets:
                raise ValueError("审查结果重复声明扫描目标。")
            raw_targets[side] = {
                "side": side,
                "root": root,
                "status": status,
                "scanned_file_count": (
                    max(0, int(count))
                    if isinstance(count, int) and not isinstance(count, bool)
                    else 0
                ),
                "warning": _safe_review_text(raw.get("warning") or "", workspace)[:500]
                or None,
            }

    workspace_path = Path(workspace).resolve() if workspace else None
    targets: list[dict[str, Any]] = []
    target_pairs = (("frontend", "frontend"),) if frontend_only else (("frontend", "frontend"), ("backend", backend_root))
    for side, root in target_pairs:
        target = raw_targets.get(
            side,
            {
                "side": side,
                "root": root,
                "status": "completed",
                "scanned_file_count": 0,
                "warning": None,
            },
        )
        root_exists = bool(workspace_path and (workspace_path / root).is_dir())
        if not root_exists:
            target = {
                **target,
                "status": "skipped",
                "scanned_file_count": 0,
                "warning": "扫描目录不存在，已跳过。",
            }
        elif side == "frontend" and frontend_scan_warning:
            # 占位 Skill 的确定性 warning 优先于模型文案，避免展示不存在的前端规则或问题。
            target = {**target, "warning": frontend_scan_warning}
        targets.append(target)
    return targets


def _normalize_target_root(
    value: dict[str, Any],
    *,
    expected: str | None,
    workspace: str | None,
) -> str:
    """归一化模型常见的目标根目录字段；未声明时使用端类型对应的固定安全根。"""

    declared_root = value.get("root")
    if declared_root is None:
        declared_root = value.get("scan_root", value.get("scanRoot"))
    if declared_root is None:
        return expected or ""
    normalized = _normalize_review_path(declared_root, workspace=workspace)
    # 模型有时会把固定根目录写成根下 glob/子路径；将其收敛到端类型的
    # canonical root 仍不扩大读取范围，同时避免把安全目录误报为越权目标。
    if expected and (normalized == expected or normalized.startswith(f"{expected}/")):
        return expected
    return normalized


def _target_items(value: Any) -> list[dict[str, Any]]:
    """兼容模型常见的目标数组和按端分组对象，并裁掉构建目标等非扫描字段。"""

    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []

    items: list[dict[str, Any]] = []
    for side, root in (("frontend", "frontend"), ("backend", "backend/src/main/java")):
        side_value = value.get(side)
        if isinstance(side_value, dict):
            items.append({"root": root, **side_value, "side": side})
            continue
        count_key = f"{side}_files_scanned"
        if count_key in value:
            items.append(
                {
                    "side": side,
                    "root": root,
                    "scanned_file_count": value.get(count_key),
                }
            )
    return items


def _normalize_loaded_skills(value: Any) -> list[str]:
    """把 Skill 名称、Skill 文件对象和规则引用路径归一为两个授权 Skill 名称。"""

    if not isinstance(value, list):
        return []
    loaded: set[str] = set()
    for item in value:
        declared_name = ""
        declared_path = ""
        if isinstance(item, str):
            declared_path = item.strip()
        elif isinstance(item, dict):
            declared_name = str(item.get("name") or "").strip()
            declared_path = str(item.get("path") or "").strip()
            _validate_declared_rule_references(item.get("references"))
        else:
            raise ValueError("审查结果包含未授权的扫描 Skill。")

        name_from_path = _skill_name_from_declaration(declared_path) if declared_path else None
        if declared_name and _is_authorized_rules_reference_alias(declared_name):
            if not declared_path or name_from_path is not None:
                raise ValueError("审查结果包含未授权的扫描 Skill。")
            continue
        if (
            not declared_name
            and declared_path
            and _is_authorized_rules_reference_alias(declared_path)
        ):
            # 模型有时把规则引用直接放在 loaded_skills 数组中；它不是第三个 Skill，
            # 但只允许精确的后端规则文件别名，不能放宽其它路径。
            continue
        if declared_name and declared_name not in {"frontend-code-scan", "backend-code-scan"}:
            raise ValueError("审查结果包含未授权的扫描 Skill。")
        if declared_path and name_from_path is False:
            raise ValueError("审查结果包含未授权的扫描 Skill。")
        if declared_name and isinstance(name_from_path, str) and declared_name != name_from_path:
            raise ValueError("审查结果中的 Skill 名称与路径不匹配。")

        effective_name = declared_name or (name_from_path if isinstance(name_from_path, str) else "")
        if effective_name:
            loaded.add(effective_name)
        elif declared_path and name_from_path is None:
            # 后端规则引用是授权必需文件，但不是第三个 Skill。
            continue
        else:
            raise ValueError("审查结果包含未授权的扫描 Skill。")
    return sorted(loaded)


def _validate_declared_rule_references(value: Any) -> None:
    """校验 Skill 对象中的 references 只能声明唯一授权的后端规则文件。"""

    if value is None:
        return
    references = value if isinstance(value, list) else [value]
    if not references:
        return
    for reference in references:
        if not isinstance(reference, str) or not _is_authorized_rules_reference_alias(reference):
            raise ValueError("审查结果包含未授权的扫描 Skill 规则引用。")


def _skill_name_from_declaration(value: str) -> str | bool | None:
    """解析模型声明的内置 Skill 相对路径；False 表示越权，None 表示授权规则引用。"""

    path = value.strip().replace("\\", "/").lstrip("/")
    builtin_prefix = ".devagentstudio/builtin-skills/"
    if path.startswith(builtin_prefix):
        path = path[len(builtin_prefix) :]
    declarations: dict[str, str | None] = {
        "frontend-code-scan": "frontend-code-scan",
        "backend-code-scan": "backend-code-scan",
        "frontend-code-scan/SKILL.md": "frontend-code-scan",
        "backend-code-scan/SKILL.md": "backend-code-scan",
        "backend-code-scan/references/rules-reference.md": None,
    }
    return declarations[path] if path in declarations else False


def _is_authorized_rules_reference_alias(value: str) -> bool:
    """判断模型输出是否只是唯一授权的后端规则引用别名。"""

    path = value.strip().replace("\\", "/").lstrip("/")
    return path in {
        "rules-reference.md",
        "rules-reference",
        "references/rules-reference.md",
        "backend-code-scan/rules-reference",
        "backend-code-scan/references/rules-reference.md",
        ".devagentstudio/builtin-skills/backend-code-scan/references/rules-reference.md",
    }


def _normalize_review_path(value: Any, *, workspace: str | None) -> str:
    """把安全的工作区路径表示归一为相对路径，并拒绝真实越界与目录穿越。"""

    raw_path = str(value or "").strip().replace("\\", "/")
    if len(raw_path) >= 2 and raw_path[0] == raw_path[-1] == "`":
        raw_path = raw_path[1:-1].strip()
    if not raw_path or (len(raw_path) > 1 and raw_path[1] == ":"):
        return ""

    # DeepAgent 文件工具使用 `/frontend/...` 形式的虚拟路径；结果中安全地转为相对路径。
    virtual_roots = ("frontend", "backend/src/main/java")
    if any(
        raw_path == f"/{root}" or raw_path.startswith(f"/{root}/")
        for root in virtual_roots
    ):
        raw_path = raw_path[1:]
    elif raw_path.startswith("/"):
        if not workspace:
            return ""
        try:
            workspace_path = Path(workspace).resolve()
            raw_path = Path(raw_path).resolve().relative_to(workspace_path).as_posix()
        except (OSError, RuntimeError, ValueError):
            return ""

    path = PurePosixPath(raw_path)
    normalized = str(path)
    if normalized in {"", "."} or ".." in path.parts:
        return ""
    return normalized


def _normalize_issue_path(
    value: Any,
    *,
    side: str,
    workspace: str | None,
    backend_root: str = "backend/src/main/java",
) -> str:
    """将扫描根相对的问题路径补全为安全的工作区相对路径。"""

    raw_path = str(value or "").strip().replace("\\", "/")
    normalized = _normalize_review_path(raw_path, workspace=workspace)
    if not normalized:
        return ""
    # 已声明任一固定工作区根时保持原路径，交由端类型校验拒绝跨端问题。
    if any(
        normalized == root or normalized.startswith(f"{root}/")
        for root in ("frontend", "backend")
    ):
        return normalized
    # 绝对路径只允许由 _normalize_review_path 证明位于真实工作区内；不能把
    # `/package.json` 等工作区根文件误解释成 frontend 下的文件。
    if raw_path.startswith("/") or (len(raw_path) > 1 and raw_path[1] == ":"):
        return normalized
    relative_path = PurePosixPath(normalized)
    if ".." in relative_path.parts:
        return ""
    root = {
        "frontend": "frontend",
        "backend": backend_root,
    }.get(side)
    return f"{root}/{normalized}" if root else normalized


def _normalize_repair_actions(value: Any, *, side: str) -> list[str]:
    """归一化 Skill 驱动的有限修复动作，并拒绝模型扩展命令权限。"""

    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("审查问题 repair_actions 必须为数组。")
    actions = list(
        dict.fromkeys(str(item or "").strip() for item in value if str(item or "").strip())
    )
    if any(action not in ALLOWED_REPAIR_ACTIONS for action in actions):
        raise ValueError("审查问题包含未授权的修复动作。")
    if actions and side != "frontend":
        raise ValueError("后端审查问题不能声明前端修复动作。")
    return actions


def _frontend_skill_requires_pnpm_install() -> bool:
    """确定性判断前端扫描 Skill 的修复方案是否要求执行 pnpm install。

    模型偶尔会漏标 repair_actions，这里以 Skill 文档原文为权威来源补全：
    当修复方案明确出现 pnpm i / pnpm install 指令时，视为需要该动作。
    """

    try:
        skill_path = resolve_builtin_skills_root() / FRONTEND_CODE_SCAN_SKILL_NAME / "SKILL.md"
        content = skill_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    body = content.split("---", 2)[-1]
    return ("pnpm install" in body.lower()) or ("pnpm i" in body.lower())


def _enforce_skill_repair_actions(
    issue: dict[str, Any], *, skill_requires_pnpm_install: bool
) -> None:
    """当 Skill 确定性要求 pnpm install 且问题指向锁文件依赖版本风险时补全动作。

    模型可能漏标 repair_actions，导致修复 Agent 选用无 pnpm 工具的变体，
    无法重生成 pnpm-lock.yaml。这里以 Skill 文档为权威，对指向 pnpm-lock.yaml
    的前端依赖版本风险问题强制补 pnpm_install，保证修复链路获得正确授权。
    """

    if not skill_requires_pnpm_install:
        return
    if issue.get("side") != "frontend":
        return
    if "pnpm_install" in (issue.get("repair_actions") or []):
        return
    file_path = str(issue.get("file") or "")
    title = str(issue.get("title") or "")
    summary = str(issue.get("summary") or "")
    touches_lockfile = file_path.endswith("pnpm-lock.yaml") or "pnpm-lock.yaml" in summary
    is_dependency_risk = any(
        token in (title + summary).lower()
        for token in ("版本", "version", "依赖", "depend", "form-data", "axios")
    )
    if touches_lockfile and is_dependency_risk:
        issue["repair_actions"] = ["pnpm_install"]



def _frontend_scan_warning() -> str | None:
    """根据前端内置 Skill 当前内容确定性标记“规则尚未配置”提示。"""

    try:
        skill_path = resolve_builtin_skills_root() / FRONTEND_CODE_SCAN_SKILL_NAME / "SKILL.md"
        content = skill_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return "前端扫描规则文件不可读。"
    body = content.split("---", 2)[-1].strip()
    if not body or "后续补充具体扫描规则" in body:
        return "当前未配置扫描规则。"
    return None


def _safe_review_text(value: Any, workspace: str | None) -> str:
    """裁剪审查文案中的宿主机路径，避免摘要和说明泄露绝对路径。"""

    text = str(value or "").strip()
    if workspace:
        try:
            text = text.replace(str(Path(workspace).resolve()), "[workspace]")
        except (OSError, RuntimeError):
            pass
    return re.sub(
        r"(?<![\w])(?:[A-Za-z]:[\\/]|/(?!/))[^\s,;()]+",
        "[path]",
        text,
    )


def _issue_id(identity: tuple[str, str, str, int, str]) -> str:
    """生成不依赖宿主路径的稳定问题标识。"""

    import hashlib

    return hashlib.sha1("|".join(map(str, identity)).encode("utf-8")).hexdigest()[:16]

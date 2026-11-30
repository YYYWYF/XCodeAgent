"""严格解析单 Unit 的模型候选正文，不执行归一化、校验编排或重试。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, NoReturn

from app.services.planning_issues import ValidationIssue
from app.services.unit_candidate_envelope import select_unit_candidate_envelope
from app.services.unit_candidate_id_binding import bind_missing_task_ids
from app.services.unit_generation_contracts import UnitGenerationContext
from app.services.unit_task_manifest import BACKEND_MODULE_PREFIX
from app.utils.model_output import extract_json_root_object_with_repair


class _DuplicateJsonKey(ValueError):
    """标记 JSON object 中会被标准解码器覆盖的重复字段。"""

    def __init__(self, key: str) -> None:
        """保存重复字段名，供外层转换为结构化问题。"""

        self.key = key
        super().__init__(f"duplicate JSON key: {key}")


class _InvalidJsonConstant(ValueError):
    """标记 Python JSON 解码器默认接受的非标准数值常量。"""

    def __init__(self, value: str) -> None:
        """保存非法常量，供外层生成不包含原始正文的诊断详情。"""

        self.value = value
        super().__init__(f"invalid JSON constant: {value}")


class RawUnitCandidateParseError(ValueError):
    """携带严格解析产生的结构化 Unit generation 问题。"""

    def __init__(self, issues: Sequence[ValidationIssue]) -> None:
        """冻结并重新验证全部问题，禁止调用方误用未校验的部分结果。"""

        self.issues = tuple(ValidationIssue.model_validate(issue) for issue in issues)
        super().__init__("；".join(issue.message for issue in self.issues))


def _strict_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """构造 JSON object，并在字段覆盖发生前拒绝重复键。"""

    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey(key)
        result[key] = value
    return result


def _reject_json_constant(value: str) -> NoReturn:
    """拒绝 JSON 标准之外的 NaN 与 Infinity 常量。"""

    raise _InvalidJsonConstant(value)


def _generation_issue(
    code: str,
    message: str,
    *,
    unit_id: str,
    task_ids: Sequence[str] = (),
    **details: Any,
) -> ValidationIssue:
    """把原始模型结构错误归因到当前 Unit，并声明可进行本 Unit 内容重试。"""

    return ValidationIssue(
        code=code,
        level="unit",
        category="generation",
        unit_ids=(unit_id,),
        task_ids=tuple(task_ids),
        retry_unit_ids=(unit_id,),
        retryable=True,
        message=message,
        details=details,
    )


def parse_unit_task_envelope(
    raw_text: str,
    *,
    unit_id: str,
    parse_metadata: dict[str, object] | None = None,
) -> list[Any]:
    """按统一 JSON 规则解析任务信封，保留待绑定的原始任务字段。"""

    if not isinstance(raw_text, str):
        raise RawUnitCandidateParseError(
            [
                _generation_issue(
                    "RAW_CANDIDATE_TEXT_TYPE_INVALID",
                    "Unit Candidate 原始响应必须是字符串。",
                    unit_id=unit_id,
                    actual_type=type(raw_text).__name__,
                )
            ]
        )

    # 定位阶段只保留原始切片，重复字段、非法数值及任务结构仍由下方原路径检查。
    envelope = select_unit_candidate_envelope(raw_text)
    candidate_text = envelope.text if envelope is not None else raw_text
    wrapper_chars = (
        envelope.prefix_chars + envelope.suffix_chars if envelope is not None else 0
    )
    if parse_metadata is not None:
        parse_metadata.update(
            candidate_response_format="invalid_json",
            candidate_wrapper_chars=wrapper_chars,
        )
    try:
        document = json.loads(
            candidate_text,
            object_pairs_hook=_strict_json_object,
            parse_constant=_reject_json_constant,
        )
    except json.JSONDecodeError as exc:
        # 严格解析失败时，先尝试一次受控语法修复（json_repair），处理模型在
        # JSON 字符串值内未转义双引号等常见语法错误（如 description 含
        # "hello world" 未转义）。修复成功则继续走后续结构校验；修复失败
        # 再报原始语法错误，保持 fail-closed 语义。
        repaired = extract_json_root_object_with_repair(candidate_text)
        if repaired is None:
            raise RawUnitCandidateParseError(
                [
                    _generation_issue(
                        "RAW_CANDIDATE_JSON_MALFORMED",
                        "Unit Candidate 原始响应不是完整且合法的 JSON。",
                        unit_id=unit_id,
                        line=exc.lineno,
                        column=exc.colno,
                        position=exc.pos,
                    )
                ]
            ) from exc
        document = repaired
        response_format = "repaired_json"
    except _DuplicateJsonKey as exc:
        raise RawUnitCandidateParseError(
            [
                _generation_issue(
                    "RAW_CANDIDATE_JSON_KEY_DUPLICATE",
                    "Unit Candidate JSON object 不得包含重复字段。",
                    unit_id=unit_id,
                    key=exc.key,
                )
            ]
        ) from exc
    except _InvalidJsonConstant as exc:
        raise RawUnitCandidateParseError(
            [
                _generation_issue(
                    "RAW_CANDIDATE_JSON_CONSTANT_INVALID",
                    "Unit Candidate 原始响应包含非标准 JSON 数值。",
                    unit_id=unit_id,
                    value=exc.value,
                )
            ]
        ) from exc

    else:
        response_format = "extracted_json" if wrapper_chars else "direct_json"
    if parse_metadata is not None:
        parse_metadata["candidate_response_format"] = response_format

    if not isinstance(document, dict):
        raise RawUnitCandidateParseError(
            [
                _generation_issue(
                    "RAW_CANDIDATE_ENVELOPE_TYPE_INVALID",
                    "Unit Candidate 顶层必须是 JSON object。",
                    unit_id=unit_id,
                    actual_type=type(document).__name__,
                )
            ]
        )

    envelope_issues: list[ValidationIssue] = []
    if "tasks" not in document:
        envelope_issues.append(
            _generation_issue(
                "RAW_CANDIDATE_TASKS_MISSING",
                "Unit Candidate 顶层缺少必需的 tasks 字段。",
                unit_id=unit_id,
            )
        )
    unsupported_keys = sorted(key for key in document if key != "tasks")
    if unsupported_keys:
        envelope_issues.append(
            _generation_issue(
                "RAW_CANDIDATE_ENVELOPE_UNSUPPORTED",
                "Unit Candidate 顶层只允许 tasks 字段。",
                unit_id=unit_id,
                unsupported_keys=unsupported_keys,
            )
        )
    if envelope_issues:
        raise RawUnitCandidateParseError(envelope_issues)

    raw_tasks = document["tasks"]
    if not isinstance(raw_tasks, list):
        raise RawUnitCandidateParseError(
            [
                _generation_issue(
                    "RAW_CANDIDATE_TASKS_TYPE_INVALID",
                    "Unit Candidate tasks 必须是 JSON array。",
                    unit_id=unit_id,
                    actual_type=type(raw_tasks).__name__,
                )
            ]
        )

    return raw_tasks


def parse_raw_unit_candidate(
    raw_text: str,
    *,
    unit_id: str,
    task_identity_context: UnitGenerationContext | None = None,
    parse_metadata: dict[str, object] | None = None,
) -> list[dict[str, Any]]:
    """解析完整任务信封，按冻结职责绑定身份并校验任务 ID。"""

    raw_tasks = parse_unit_task_envelope(raw_text, unit_id=unit_id, parse_metadata=parse_metadata)
    if task_identity_context is not None and unit_id.startswith(BACKEND_MODULE_PREFIX):
        from app.services.backend_module_candidate import BackendModuleCandidateError, materialize_backend_candidate

        if task_identity_context.unit_id != unit_id:
            raise ValueError("后端模块 Context 与 Parser Unit 不一致。")
        try:
            raw_tasks = materialize_backend_candidate(task_identity_context, raw_tasks)
        except BackendModuleCandidateError as exc:
            raise RawUnitCandidateParseError([
                _generation_issue(
                    "BACKEND_MODULE_CANDIDATE_INVALID", problem["message"], unit_id=unit_id,
                    task_ids=(problem["task_id"],),
                    **{key: value for key, value in problem.items() if key not in {"message", "task_id"}},
                ) for problem in exc.problems
            ]) from exc
        except ValueError as exc:
            raise RawUnitCandidateParseError([
                _generation_issue("BACKEND_MODULE_CANDIDATE_INVALID", str(exc), unit_id=unit_id)
            ]) from exc
    elif task_identity_context is not None and all(isinstance(task, dict) for task in raw_tasks):
        if task_identity_context.unit_id != unit_id:
            raise ValueError("任务身份绑定 Context 与 Parser Unit 不一致。")
        raw_tasks, binding_issues = bind_missing_task_ids(task_identity_context, raw_tasks)
        if binding_issues:
            raise RawUnitCandidateParseError(binding_issues)

    task_issues: list[ValidationIssue] = []
    task_ids: set[str] = set()
    for index, task in enumerate(raw_tasks):
        if not isinstance(task, dict):
            task_issues.append(
                _generation_issue(
                    "RAW_CANDIDATE_TASK_TYPE_INVALID",
                    f"Unit Candidate tasks[{index}] 必须是 JSON object。",
                    unit_id=unit_id,
                    index=index,
                    actual_type=type(task).__name__,
                )
            )
            continue

        if "id" not in task or task["id"] == "":
            task_issues.append(
                _generation_issue(
                    "RAW_CANDIDATE_TASK_ID_MISSING",
                    f"Unit Candidate tasks[{index}] 缺少非空 Task ID。",
                    unit_id=unit_id,
                    index=index,
                )
            )
            continue
        task_id = task["id"]
        if not isinstance(task_id, str):
            task_issues.append(
                _generation_issue(
                    "RAW_CANDIDATE_TASK_ID_TYPE_INVALID",
                    f"Unit Candidate tasks[{index}].id 必须是字符串。",
                    unit_id=unit_id,
                    index=index,
                    actual_type=type(task_id).__name__,
                )
            )
            continue
        if not task_id.strip() or task_id != task_id.strip():
            task_issues.append(
                _generation_issue(
                    "RAW_CANDIDATE_TASK_ID_INVALID",
                    f"Unit Candidate tasks[{index}].id 必须是无首尾空白的非空身份。",
                    unit_id=unit_id,
                    index=index,
                    actual_id=task_id,
                )
            )
            continue
        if task_id in task_ids:
            task_issues.append(
                _generation_issue(
                    "RAW_CANDIDATE_TASK_ID_DUPLICATE",
                    f"Unit Candidate 包含重复 Task ID：{task_id}。",
                    unit_id=unit_id,
                    task_ids=(task_id,),
                    duplicate_id=task_id,
                    index=index,
                )
            )
            continue
        task_ids.add(task_id)

    if task_issues:
        raise RawUnitCandidateParseError(task_issues)
    return raw_tasks

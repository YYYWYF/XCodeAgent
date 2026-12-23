"""从真实 Build 边界生成标识、耗时和大小统计。"""

from asyncio import CancelledError
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
import os
from threading import Lock
from time import monotonic_ns
from typing import Any
from uuid import uuid4

from langgraph.config import get_config

from app.agents.model_business_context import current_model_context
from app.observability import telemetry
from app.observability.model_request_observation import observation_digest, safe_tool_id, serialized_size
from app.services.workspace_process_registry import workspace_process_registry

_agent_tasks = ContextVar("telemetry_agent_tasks", default=None)
_detail_file = ContextVar("agent_trace_file", default=None)
_scope = ContextVar("build_telemetry_span", default=None)
_SUCCESS = {"completed", "already_satisfied"}


@dataclass
class BuildTrace:
    """共享同次调度的身份和已产生的子 Span 数量。"""

    identity: dict
    extra: dict
    trace_id: str = field(default_factory=lambda: uuid4().hex)
    spans: Counter = field(default_factory=Counter)
    planned_ids: set[str] | None = None
    first_completed: set[str] = field(default_factory=set)
    lock: Lock = field(default_factory=Lock)
    business_stage: str = "build"
    workspace: str | None = None
    started: int = field(default_factory=monotonic_ns)
    model_contexts: dict = field(default_factory=dict)
    ready_at: dict = field(default_factory=dict)
    pending_at: dict = field(default_factory=dict)
    steps: dict = field(default_factory=dict)


@dataclass
class Span:
    """保存单个调用边界的最小元数据。"""

    trace: BuildTrace
    name: str
    kind: str
    parent: str | None = None
    extra: dict = field(default_factory=dict)
    operation: str | None = None
    span_id: str = field(default_factory=lambda: uuid4().hex)
    started: int = field(default_factory=monotonic_ns)
    node_name: str = "build"
    started_at: str | None = None
    facts: dict = field(default_factory=dict)


def _start(name, kind, extra=None):
    """继承当前协程或任务线程的父片段，不修改模型服务上下文。"""
    try:
        parent = _scope.get()
        if parent is None:
            return None
        operation = current_model_context({}).get("business_operation") or parent.operation
        identity = dict(parent.extra)
        batch = _agent_tasks.get()
        if batch is not None:
            identity.update(task_id=None, attempt_id=None, task_ids=batch or None)
        identity.update(extra or {})
        if detail_file := _detail_file.get():
            identity["agent_trace_file"] = detail_file
        with parent.trace.lock:
            step = parent.trace.steps.get(identity.get("attempt_id"))
        if step is not None:
            identity["step_id"] = step
        return Span(parent.trace, name, kind, parent.span_id, identity, operation,
                    node_name=parent.node_name,
                    started_at=_check_span_time() if parent.started_at else None)
    except Exception:
        return None


def finish(span, status, *, metrics=None, model=None, timed=True, ended_ns=None):
    """终态只发送结构化统计，任何观测失败留在此边界。"""
    try:
        if span is None:
            return
        trace = span.trace
        if span.parent is not None:
            with trace.lock:
                trace.spans[span.kind] += 1
        end = monotonic_ns() if ended_ns is None else ended_ns
        metrics = {**span.facts, **(metrics or {})} if span.facts else metrics
        telemetry.publish({
            "producer": {"source": "backend"},
            "identity": trace.identity,
            "context": {
                "business_stage": trace.business_stage, "business_operation": span.operation,
                "node_name": span.node_name, "extra": {**trace.extra, **span.extra},
            },
            "data": {
                "trace_id": trace.trace_id, "span_id": span.span_id,
                "parent_span_id": span.parent, "span_kind": span.kind, "run_name": span.name,
                "duration_ms": (end - span.started) // 1_000_000 if timed else None,
                "start_offset_ms": (span.started - trace.started) // 1_000_000 if timed else None,
                "end_offset_ms": (end - trace.started) // 1_000_000 if timed else None,
                "status": status, "metrics": metrics, "model": model,
                **({"started_at": span.started_at, "ended_at": _check_span_time()} if span.started_at else {}),
            },
        }, workspace=trace.workspace)
    except Exception:
        pass


def _acceptance(results):
    """统计有明确终态的验收证据，跳过、警告和缺失证据保持未知。"""
    passed = failed = 0
    for result in results:
        evidence = result.get("acceptance_status") or {}
        values = set(evidence.values())
        if values & {"failed", "blocked"}:
            failed += 1
        elif ("passed" in values and "warning" not in values
              and (result.get("acceptance_evidence") or
                   (result.get("business_acceptance_summary") or {}).get("total", 1))):
            passed += 1
    return {"acceptance_passed": passed, "acceptance_failed": failed}


def _build_result(span, result):
    """从最终执行切片统计原始 DAG 任务和验收结果。"""
    trace = span.trace
    metrics = {
        "model_spans": trace.spans["model_started"],
        "tool_spans": trace.spans["tool"],
        "node_spans": trace.spans["node"],
    }
    if trace.planned_ids is not None:
        planned = trace.planned_ids
        final_tasks = result.get("tasks")
        results = [item for item in result.get("build_results", []) if item.get("task_id") in planned]
        metrics.update(
            _acceptance(results),
            planned_tasks=len(planned),
            first_completed_tasks=len(trace.first_completed & planned),
            completed_tasks=sum(task.get("id") in planned and task.get("status") in _SUCCESS
                                for task in final_tasks) if final_tasks is not None else None,
        )
    status = result.get("status")
    if _is_cancelled(span) or "scheduler:cancelled" in result.get("build_events", []):
        return "cancelled", metrics
    return ("awaiting_user" if status == "requires_user_input" else
            "completed" if status == "completed" else "failed"), metrics


def _is_cancelled(span):
    """复用工作流已登记的停止事实，涵盖同步线程的普通异常。"""
    try:
        run_id = span.trace.identity.get("run_id")
        return bool(run_id and workspace_process_registry.is_run_cancelled(run_id))
    except Exception:
        return False


def _exception_status(error):
    """将真实异常分类，避免记录异常消息或堆栈。"""
    return "cancelled" if isinstance(error, (CancelledError, KeyboardInterrupt, GeneratorExit)) else "failed"


def observe_build(action):
    """覆盖整个调度调用，以单调时钟计算墙钟而非相加并发任务。"""
    @wraps(action)
    def observe(state, *args, **kwargs):
        """在关闭时原样调用，并在启用时于执行前建立隔离的根片段。"""
        if not telemetry.enabled():
            return action(state, *args, **kwargs)
        try:
            try:
                metadata = get_config().get("metadata", {})
            except RuntimeError:
                metadata = {}
            trace = BuildTrace(
                {"project_id": state.get("project_id") or metadata.get("project_id"),
                 "run_id": state.get("active_run_id") or metadata.get("run_id"),
                 "thread_id": state.get("active_thread_id") or metadata.get("thread_id"),
                 "operation_id": state.get("operation_id") or metadata.get("operation_id")},
                {"experiment_tag": os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT", "default"),
                 "scenario_id": os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_SCENARIO", "default")},
                workspace=state.get("workspace") or state.get("workspace_path"),
            )
            for key in ("build_run_id", "build_run_plan_sha256"):
                if state.get(key):
                    bind_key = "task_plan_sha256" if key == "build_run_plan_sha256" else key
                    trace.extra[bind_key] = state[key]
            span = Span(trace, "build", "workflow")
            token = _scope.set(span)
        except Exception:
            return action(state, *args, **kwargs)
        try:
            result = action(state, *args, **kwargs)
        except BaseException as error:
            finish(span, "cancelled" if _is_cancelled(span) else _exception_status(error))
            raise
        else:
            try:
                status, metrics = _build_result(span, result)
                finish(span, status, metrics=metrics)
            except Exception:
                pass
            return result
        finally:
            _scope.reset(token)

    return observe


def bind_build_run(binding, plan=None):
    """采用调度器已创建或恢复的真绑定，供此调用的所有子片段继承。"""
    span = _scope.get()
    if span is not None:
        try:
            span.trace.extra.update(build_run_id=binding["build_run_id"],
                                    task_plan_sha256=binding["build_run_plan_sha256"])
            confirmed = plan.get("confirmed_from") if isinstance(plan, dict) else None
            if isinstance(confirmed, dict) and isinstance(run_id := confirmed.get("planning_run_id"), str) and run_id:
                span.trace.extra["planning_run_id"] = run_id
        except Exception:
            pass


def bind_build_tasks(tasks, task_ids):
    """锁定首次执行切片的原始 DAG 任务，避免终态裁剪改变统计分母。"""
    span = _scope.get()
    if span is not None:
        try:
            selected = set(task_ids)
            span.trace.planned_ids = {
                task["id"] for task in tasks if task["id"] in selected and task.get("kind") != "repair"
            }
        except Exception:
            pass


def current_build_attempt_identity() -> dict[str, str]:
    """读取当前观测片段的 BuildRun 和任务尝试标识，供本地明细关联。"""
    span = _scope.get()
    if span is None:
        return {}
    return {
        key: value
        for key, value in (
            ("buildRunId", span.trace.extra.get("build_run_id")),
            ("attemptId", span.extra.get("attempt_id")),
        )
        if isinstance(value, str) and value
    }


def _task_status(results):
    """把业务结果映射为统计终态，审批暂停独立保留。"""
    statuses = {result.get("status") for result in results}
    if statuses and statuses <= _SUCCESS:
        return "completed"
    if statuses & {"approval_required", "requires_confirmation", "requires_user_input"} or any(
        result.get("failure_category") == "database_approval_required" for result in results
    ):
        return "awaiting_user"
    return "failed"


@contextmanager
def bind_agent_tasks(tasks):
    """批次仅记录真实任务列表，不把整批模型或工具成本归给其中一个任务。"""
    if _scope.get() is None or len(tasks) <= 1:
        yield
        return
    task_ids = [safe_tool_id(task.get("id")) for task in tasks] if len(tasks) <= 48 else []
    if None in task_ids:
        task_ids = []
    token = _agent_tasks.set(task_ids)
    try:
        yield
    finally:
        _agent_tasks.reset(token)


@contextmanager
def bind_agent_trace_file(directory, filename):
    """向量化片段传播现有详细日志相对路径，独立于详细事件写入。"""
    if _scope.get() is None:
        yield
        return
    token = _detail_file.set(f".devagentstudio/runtime/{directory}/{filename}")
    try:
        yield
    finally:
        _detail_file.reset(token)


def record_ready_tasks(pending, ready):
    """在调度器过滤文件冲突和当前容量前登记依赖已满足的时间。"""
    span = _scope.get()
    if span is None:
        return
    try:
        now = monotonic_ns()
        with span.trace.lock:
            for task in pending:
                span.trace.pending_at.setdefault(task["id"], now)
            for task in ready:
                span.trace.ready_at.setdefault(task["id"], now)
    except Exception:
        pass


def record_frontend_fact(event, identity, fields):
    """从业务事件获取固定步骤、文件变更和权限事实，只记录安全的枚举及计数。"""
    parent = _scope.get()
    if parent is None:
        return
    try:
        if event == "frontend_step_transition":
            with parent.trace.lock:
                attempt = parent.extra.get("attempt_id")
                if attempt is not None:
                    parent.trace.steps[attempt] = identity["step_id"] if fields.get("to_step") else None
        elif event == "frontend_tool_permission" and parent.kind == "tool":
            parent.facts.update(
                tool_permission_denied=fields.get("permission_decision") in {"denied", "blocked"},
                duplicate_read=fields.get("duplicate_read") if fields.get("tool_name") == "read_file" else None,
                duplicate_read_kind=fields.get("duplicate_read_kind"),
                frontend_read_repeated_covered_count=fields.get("frontend_read_repeated_covered_count"),
            )
            parent.extra["step_id"] = identity["step_id"]
            return
        elif event != "frontend_file_mutation":
            return
        span = _start(event, "node", identity)
        metrics = {key: fields[key] for key in (
            "frontend_step_edit_count", "frontend_step_no_change_edit_count", "frontend_step_revert_count",
            "frontend_step_repeated_edit_count", "from_step", "to_step",
        ) if key in fields}
        finish(span, "completed", metrics=metrics)
    except Exception:
        pass


def observe_task(action):
    """为每次真实执行分配独立统计 attempt_id。"""
    @wraps(action)
    def observe(state, task, *args, **kwargs):
        """返回原任务结果，包括业务失败和暂停。"""
        if _scope.get() is None:
            return action(state, task, *args, **kwargs)
        try:
            span = _start("task_attempt", "node", {
                "task_id": task.get("id"), "task_owner": task.get("owner"),
                "attempt_id": uuid4().hex, "retry": bool(task.get("retry_count")),
                "task_kind": next((item.get("kind") for item in task.get("deliverables", ())
                                   if item.get("kind") == "frontend.shared_module"), task.get("kind")),
                "repair": task.get("kind") == "repair",
            })
            if span is not None:
                dependencies = task.get("dependencies") or []
                if len(dependencies) <= 48 and all(isinstance(dep, str) and len(dep) <= 96 for dep in dependencies):
                    span.extra["task_dependency_ids"] = list(dependencies)
                with span.trace.lock:
                    ready = span.trace.ready_at.pop(task.get("id"), None)
                    pending = span.trace.pending_at.pop(task.get("id"), None)
                if ready is not None:
                    if pending is not None:
                        span.facts["dependency_wait_ms"] = (ready - pending) // 1_000_000
                    span.facts["dependency_ready_offset_ms"] = (ready - span.trace.started) // 1_000_000
                    span.facts["ready_wait_ms"] = max(0, (span.started - ready) // 1_000_000)
        except Exception:
            span = None
        if span is None:
            return action(state, task, *args, **kwargs)
        with activate(span):
            result = action(state, task, *args, **kwargs)
            try:
                status = "cancelled" if _is_cancelled(span) else _task_status(result[0])
                category = next((safe_tool_id(item.get("failure_category")) for item in result[0]
                                 if item.get("failure_category")), None)
                if category is not None:
                    span.extra["failure_category"] = category
                if status == "completed" and not span.extra["retry"]:
                    with span.trace.lock:
                        span.trace.first_completed.add(span.extra["task_id"])
                finish(span, status, metrics=_acceptance(result[0]))
            except Exception:
                pass
            return result

    return observe


@contextmanager
def activate(span):
    """绑定子片段并在业务异常或取消时记录终态后继续传播。"""
    token = _scope.set(span)
    try:
        yield
    except BaseException as error:
        finish(span, "cancelled" if _is_cancelled(span) else _exception_status(error))
        raise
    finally:
        _scope.reset(token)


@dataclass
class IntegrationRepairObservation:
    """由实际节点或任务设置终态和固定原因枚举，不保存诊断正文。"""

    status: str = "completed"
    reason: str | None = None
    quality_gate_passed: bool | None = None


@contextmanager
def integration_repair_trace(
    node_name: str, *, state: dict[str, Any] | None = None, task_id: str | None = None,
    repair_round: int | None = None, business_stage: str = "integration_test",
) -> Iterator[IntegrationRepairObservation]:
    """沿用现有模型和工具回调，以 Run ID 和独立尝试 ID 关联集成修复。"""
    observation = IntegrationRepairObservation()
    if not telemetry.enabled():
        yield observation
        return
    from langchain_core.runnables.config import ensure_config
    from app.services.run_workers import current_run_id

    state = state or {}
    config = ensure_config()
    metadata = config.get("metadata", {})
    context = current_model_context(metadata)
    attempt = uuid4().hex
    extra = {key: value for key, value in {
        "repair_round": repair_round, "task_id": task_id,
        "attempt_id": attempt if task_id or node_name in {"repair_planning", "generate_unit_tests"} else None,
    }.items() if value is not None}
    parent = _scope.get()
    if parent is not None and parent.trace.business_stage == business_stage:
        span = _start(node_name, "node", extra)
        span.node_name = node_name
    else:
        identity = {key: value for key, value in {
            "run_id": state.get("active_run_id") or current_run_id() or metadata.get("run_id"),
            "thread_id": state.get("active_thread_id") or config.get("configurable", {}).get("thread_id"),
            "project_id": state.get("project_id") or metadata.get("project_id"),
            "operation_id": state.get("operation_id") or metadata.get("operation_id"),
        }.items() if isinstance(value, str) and value}
        span = Span(
            BuildTrace(identity, {}, business_stage=business_stage,
                       workspace=state.get("workspace") or state.get("workspace_path")), node_name, "node",
            extra=extra, operation=context.get("business_operation"),
            node_name=node_name, started_at=_check_span_time(),
        )
    with activate(span):
        try:
            yield observation
        finally:
            if observation.reason:
                span.extra["repair_close_reason"] = observation.reason
        metrics = (
            {"quality_gate_passed": observation.quality_gate_passed}
            if observation.quality_gate_passed is not None else None
        )
        finish(span, "cancelled" if _is_cancelled(span) else observation.status, metrics=metrics)


def _check_span_time() -> str:
    """提供可用于合并并行区间的 UTC 毫秒边界。"""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@contextmanager
def unit_test_child_trace(name: str, *, kind: str = "node") -> Iterator[IntegrationRepairObservation]:
    """仅在开发单测已启用 Trace 时记录子动作，避免混入其他命令及缓存。"""
    observation = IntegrationRepairObservation()
    parent = _scope.get()
    if parent is None or parent.trace.business_stage != "unit_test":
        yield observation
        return
    span = _start(name, kind)
    with activate(span):
        yield observation
        finish(span, "cancelled" if _is_cancelled(span) else observation.status)


def observe_validation(action, *args, **kwargs):
    """读取现有验证器返回的检查状态，保留返回值及异常。"""
    span = _start("validation", "node")
    if span is None:
        return action(*args, **kwargs)
    with activate(span):
        result = action(*args, **kwargs)
        try:
            metrics = _acceptance(result)
            finish(span, "failed" if metrics["acceptance_failed"] else "completed", metrics=metrics)
        except Exception:
            pass
        return result


def observe_repair(action, *args, **kwargs):
    """保留原修复决策对象，让 RepairPlanner 模型耗用继承修复标记。"""
    span = _start("repair_planning", "node", {"repair": True})
    if span is None:
        return action(*args, **kwargs)
    with activate(span):
        result = action(*args, **kwargs)
        try:
            statuses = {"terminal_failure": "failed", "requires_user_confirmation": "awaiting_user"}
            finish(span, statuses.get(result.get("decision"), "completed"))
        except Exception:
            pass
        return result


def utf8_size(text):
    """计算实际 UTF-8 体积，限制临时编码缓冲区大小。"""
    return sum(len(text[offset:offset + 8192].encode("utf-8"))
               for offset in range(0, len(text), 8192))


def record_agent_invocation(fields):
    """沿用当前 Build 身份写入安全终态统计，不重复记录模型或任务耗时。"""
    category = safe_tool_id(fields.get("failure_category"))
    span = _start("frontend_invocation_result", "node", {
        "failure_category": category,
        **({"task_id": fields["task_id"]} if fields.get("task_id") else {}),
    })
    finish(span, "failed" if category else "completed", timed=False)


def record_prompt(prompt, *, task_context, project_plan=None, workspace_context=None):
    """只统计已拼接的真实文本，不二次序列化或保存内容。"""
    span = _start("initial_prompt", "node")
    if span is None:
        return
    try:
        metrics = {}
        for name, text in (("initial_prompt", prompt), ("task_context", task_context),
                           ("project_plan", project_plan), ("workspace_context", workspace_context)):
            if text is not None:
                metrics[f"{name}_chars"] = len(text)
                metrics[f"{name}_bytes"] = utf8_size(text)
        finish(span, "completed", metrics=metrics, timed=False)
    except Exception:
        pass


def record_prompt_sources(name, *, system=None, skills=None, engineering=None):
    """按已装配的独立来源统计文本，避免重新生成或解析 Prompt。"""
    span = _start(name, "node")
    if span is None:
        return
    try:
        sources = (("system_prompt", system), ("skills_prompt", skills), ("engineering_prompt", engineering))
        metrics = {f"{source}_bytes": utf8_size(content) for source, content in sources if content}
        if metrics:
            metrics["prompt_source_injections"] = len(metrics)
            finish(span, "completed", metrics=metrics, timed=False)
    except Exception:
        pass


def start_model():
    """捕获模型调用开始时的 Build 归属。"""
    span = _start("model_inference", "model")
    if span is not None:
        with span.trace.lock:
            span.trace.spans["model_started"] += 1
            if attempt := span.extra.get("attempt_id"):
                span.trace.spans[attempt] += 1
                span.extra["model_round"] = span.trace.spans[attempt]
    return span


def start_tool(request):
    """从实际调用读取工具名，拒绝记录工具参数。"""
    try:
        if _scope.get() is not None:
            call = request.tool_call
            span = _start(call["name"], "tool", {"tool_call_id": safe_tool_id(call.get("id"))})
            if span is not None:
                try:
                    args = call.get("args")
                    if args is not None:
                        digest = observation_digest()
                        span.facts["tool_argument_bytes"] = serialized_size(args, digest)
                        span.extra["tool_argument_fingerprint"] = digest.hexdigest()
                except Exception:
                    pass
            return span
    except Exception:
        pass
    return None


def finish_tool(span, result):
    """统计工具返回的文本或文本块，其他返回形态保留未知。"""
    if span is None:
        return
    status = "completed"
    try:
        status = "failed" if getattr(result, "status", None) == "error" else "completed"
        content = getattr(result, "content", None)
        size = None
        if isinstance(content, str):
            size = utf8_size(content)
        elif isinstance(content, list):
            size = 0
            for part in content:
                text = part if isinstance(part, str) else part.get("text") if isinstance(part, dict) else None
                if not isinstance(text, str):
                    size = None
                    break
                size += utf8_size(text)
    except Exception:
        size = None
    finish(span, "denied" if span.facts.get("tool_permission_denied") else status,
           metrics={"tool_result_bytes": size})

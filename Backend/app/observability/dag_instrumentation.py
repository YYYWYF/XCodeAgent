"""异步 DAG 规划沿用 Build 的上下文、模型回调与统一提交管道。"""

from contextlib import contextmanager
from functools import wraps
import os

from langgraph.config import get_config

from app.observability import telemetry
from app.observability.build_instrumentation import (
    BuildTrace, IntegrationRepairObservation, Span, _check_span_time, _exception_status, _is_cancelled, _scope,
    _start, activate, finish, record_prompt,
)
from app.services.run_workers import is_run_cancelled_error


def _planning_span():
    """仅接受当前规划调用，避免独立运行服务时污染其它阶段。"""
    span = _scope.get()
    return span if span and span.trace.business_stage == "planning" else None


def _root(state):
    """优先采用工作流身份，缺失时从图运行配置补齐。"""
    try:
        config = get_config()
    except RuntimeError:
        config = {}
    metadata = config.get("metadata", {})
    identity = {
        "project_id": state.get("project_id") or metadata.get("project_id"),
        "run_id": state.get("active_run_id") or metadata.get("run_id"),
        "thread_id": state.get("active_thread_id") or metadata.get("thread_id")
        or config.get("configurable", {}).get("thread_id"),
        "operation_id": state.get("operation_id") or metadata.get("operation_id"),
    }
    trace = BuildTrace(identity, {
        "experiment_tag": os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT", "default"),
        "scenario_id": os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_SCENARIO", "default"),
        "planning_action": "blocked",
    }, business_stage="planning", workspace=state.get("workspace") or state.get("workspace_path"))
    return Span(trace, "prepare_build_tasks", "workflow",
                node_name="prepare_build_tasks", started_at=_check_span_time())


def planning_action(action):
    """由实际进入的分支标记动作，过期确认可以转为重生成。"""
    if span := _planning_span():
        span.trace.extra["planning_action"] = action


def bind_planning_run(planning_run_id):
    """只绑定服务端分配并验证的新身份，不使用请求中的旧草稿。"""
    if span := _planning_span():
        span.trace.extra["planning_run_id"] = planning_run_id


def _result_status(span, result):
    """区分新草稿、幂等回读、确认及未通过的前置门禁。"""
    extra = span.trace.extra
    if result.get("status") == "requires_user_input":
        if extra.get("planning_run_id"):
            if result.get("planning_run_id") != extra["planning_run_id"] or not result.get("pending_build_task_plan_persisted"):
                return "failed"
            return "awaiting_user"
        if extra["planning_action"] != "reuse":
            extra["planning_action"] = "blocked"
        return "awaiting_user"
    if extra["planning_action"] == "confirm" and result.get("status") == "completed":
        return "completed"
    return "failed"


def observe_dag_planning(action):
    """跨越整个异步入口，包括 Pending 写入和返回投影，异常时也核对开始次数。"""
    @wraps(action)
    async def observe(state, *args, **kwargs):
        """只执行一次业务调用，在所有退出路径恢复协程上下文。"""
        try:
            span = _root(state) if telemetry.enabled() else None
        except Exception:
            span = None
        if span is None:
            return await action(state, *args, **kwargs)
        token = _scope.set(span)
        status = "failed"
        try:
            result = await action(state, *args, **kwargs)
            try:
                status = _result_status(span, result)
            except Exception:
                pass
            return result
        except BaseException as error:
            status = "cancelled" if is_run_cancelled_error(error) else _exception_status(error)
            raise
        finally:
            _scope.reset(token)
            counts = span.trace.spans
            finish(span, "cancelled" if _is_cancelled(span) else status, metrics={
                "model_spans": counts["model_started"], "tool_spans": counts["tool"],
                "node_spans": counts["node"],
            })

    return observe


def observe_orchestration(action):
    """在创建并发 Worker 前绑定当前 PlanningRun 和编排父片段。"""
    @wraps(action)
    async def observe(inputs, *, planning_run_id, **kwargs):
        """让编排结束与后续持久化分别保留真实终态。"""
        bind_planning_run(planning_run_id)
        span = _start("plan_dag_sequential", "node") if _planning_span() else None
        if span is None:
            return await action(inputs, planning_run_id=planning_run_id, **kwargs)
        with activate(span):
            result = await action(inputs, planning_run_id=planning_run_id, **kwargs)
            finish(span, "completed")
            return result

    return observe


@contextmanager
def observe_frontend_design():
    """在原规划根下为设计生成、复用或跳过统一记录真实终态。"""
    span = _start("frontend_implementation_design", "node") if _planning_span() else None
    if span is None:
        yield {}
        return
    span.node_name = "frontend_implementation_design"
    with activate(span):
        span.extra["frontend_design_action"] = "skip"
        yield span.extra
        finish(span, "cancelled" if _is_cancelled(span) else "completed")


@contextmanager
def observe_unit_attempt(identity):
    """仅在当前 Worker 内继承尝试身份，默认失败，提交有效候选后才成功。"""
    if not _planning_span():
        yield None
        return
    span = _start("unit_attempt", "node", {
        "planning_run_id": identity.planning_run_id, "unit_id": identity.unit_id,
        "attempt_id": identity.attempt_id, "generation_round": identity.generation_round,
        "attempt_in_round": identity.attempt_in_round, "retry": identity.attempt_in_round > 1,
        "repair": identity.generation_round > 1,
    })
    if span is None:
        yield None
        return
    with activate(span):
        observation = IntegrationRepairObservation(status="failed")
        yield observation
        finish(span, "cancelled" if _is_cancelled(span) else observation.status)


def record_session_prompt(model_input):
    """只计算首次注入的消息正文，消息之间不添加虚构分隔符。"""
    if not _planning_span():
        return
    try:
        prompt = model_input if isinstance(model_input, str) else "".join(m.content for m in model_input)
        record_prompt(prompt, task_context=None)
    except Exception:
        pass


@contextmanager
def observe_contract_read(reader, *, tool_name=None):
    """取 Reader 已有计数的差值，即使后续读取或消息构造失败也保留已读成本。"""
    span = _start(tool_name or "contract_prefetch", "tool" if tool_name else "node") if _planning_span() else None
    if span is None:
        yield
        return
    try:
        reads, size = reader.read_count, reader.accumulated_bytes
    except Exception:
        reads = size = None
    status = "completed"
    try:
        yield
    except BaseException as error:
        status = _exception_status(error)
        raise
    finally:
        try:
            metrics = {"contract_reads": reader.read_count - reads,
                       "contract_bytes": reader.accumulated_bytes - size} if reads is not None else None
        except Exception:
            metrics = None
        finish(span, status, metrics=metrics)

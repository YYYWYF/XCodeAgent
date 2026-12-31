"""DeepAgents 0.6.12 的受控前端局部摘要适配，不修改全局工厂。"""

import json
import re
from types import FunctionType

from deepagents import graph as deep_graph
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.summarization import _DeepAgentsSummarizationMiddleware
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.frontend.core_documents import FrontendCoreDocuments
from app.agents.frontend.capabilities import capability_prompt, current_tool_names, registered_tool_names
from app.agents.frontend.context_rebuild import FrontendContextRebuilder
from app.agents.frontend.model_context import INITIAL_TASKS_ID, project_frontend_model_context
from app.agents.frontend.model_step_context import ordinary_page_step
from app.agents.frontend.task_packet import PAGE
from app.agents.frontend.retry_guard import FrontendTaskRetryExhausted
from app.services.run_workers import run_worker
from app.observability.frontend_context_observation import bind_frontend_context
from app.agents.frontend.scoped_factory import (
    ScopedFilesystemMiddleware, ScopedSkillsMiddleware, ScopedMemoryMiddleware,
    scoped_profile, tool_name,
)

CONTEXT_ID = "frontend-build-platform-context"
STATIC_ID = "frontend-build-static-context"


class FrontendContextGuard(_DeepAgentsSummarizationMiddleware):
    """沿用唯一摘要器的事件、配对、预算和替换机制，提交前验证候选。"""

    def __init__(self, original, scope, filesystem):
        """保留工厂选择的模型、触发阈值、后端和 Token 计数器。"""
        self.__dict__.update(original.__dict__)
        self.scope = scope
        scope.request_history.token_counter = self.token_counter
        self.documents = FrontendCoreDocuments(scope, filesystem)
        self.rebuilder = FrontendContextRebuilder(scope)
        self.final_tokens = 0
        self.pending_summary = False

    def _validate_summary(self, summary, before_count):
        """拒绝空白、框架占位和 helper 将异常转换成的普通文本。"""
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("empty_summary")
        if summary.startswith(("Error generating summary:", "No previous conversation history.",
                               "Previous conversation was too long to summarize.")):
            raise ValueError("invalid_summary")
        body = re.sub(r"</?summary>|[#*`]+|Here is a summary of the conversation to date:|A condensed summary follows:|\s", "", summary)
        if not body or body.casefold() in {"summary", "摘要", "none", "n/a", "..."}:
            raise ValueError("placeholder_summary")
        self.pending_summary = True
        self.scope.record("frontend_context_compression", summary_length=len(summary),
                          before_message_count=before_count)
        return summary

    def _create_summary(self, messages_to_summarize):
        """摘要请求异常或无效正文仅重试摘要，不发送主模型请求。"""
        while True:
            self.scope.retry.check()
            # 取消判定在异常适配之外，已停止运行不能被误记为摘要失败再重试。
            with run_worker():
                try:
                    return self._validate_summary(super()._create_summary(messages_to_summarize), len(messages_to_summarize))
                except FrontendTaskRetryExhausted:
                    raise
                except Exception as exc:
                    self.scope.retry.fail(("@call", "context_compression_failed"), type(exc).__name__)

    async def _acreate_summary(self, messages_to_summarize):
        """异步摘要与同步共用调用级独立预算，不捕获用户取消。"""
        while True:
            self.scope.retry.check()
            with run_worker():
                try:
                    return self._validate_summary(await super()._acreate_summary(messages_to_summarize), len(messages_to_summarize))
                except FrontendTaskRetryExhausted:
                    raise
                except Exception as exc:
                    self.scope.retry.fail(("@call", "context_compression_failed"), type(exc).__name__)

    def _history_view(self, messages, *, project=True):
        """按原消息边界生成请求视图，失败时保留原有安全历史。"""
        # 退休交换始终转成交接数据；旧投影回退也不能重新引入推理恢复入口。
        messages = self.rebuilder.view(messages)
        try:
            if project:
                messages = self.scope.request_history.project(messages, with_platform_state=True)
        except (ValueError, OSError, TypeError, KeyError):
            self.scope.request_history.projection_fallback()
        if self.scope.current and self.scope.current["kind"] == PAGE:
            from app.agents.frontend.scoped_prompt import page_generation_parts

            task = self.scope.current
            instructions, tasks = page_generation_parts(self.scope, ordinary_page_step(self.scope))
            initial = HumanMessage(id=INITIAL_TASKS_ID,
                                   content=instructions + "前端任务包\n" + tasks
                                   + self.scope.model_retry_advice.get(task["id"], ""))
            # 唯一用户契约随活动页重新派生；原始历史及摘要索引保持原样。
            if any(m.id == INITIAL_TASKS_ID for m in messages):
                messages = [initial if m.id == INITIAL_TASKS_ID else m for m in messages]
            else:
                messages = [initial, *messages]
        elif not any(message.id == INITIAL_TASKS_ID for message in messages):
            # 契约沿用用户消息角色；不能为缓存而提升其指令优先级。
            messages = [HumanMessage(id=INITIAL_TASKS_ID,
                                     content="仅实施已批准的正式任务包，按 step_contracts 和当前平台授权执行。\n前端任务包\n"
                                     + json.dumps(project_frontend_model_context(self.scope.packets),
                                                  ensure_ascii=False, separators=(",", ":"))), *messages]
        return messages

    def _truncate_args(self, messages, total_tokens):
        """保留同一源码工作集的完整参数，避免框架在请求投影之前先截断唯一源码。"""
        truncated, modified = super()._truncate_args(messages, total_tokens)
        if not modified:
            return truncated, modified
        from app.agents.frontend.history_projection import _groups, _versions
        from app.agents.frontend.source_working_set import active_source_groups

        try:
            groups, _, _ = _groups(self.scope.request_history, messages)
            current, _ = _versions(self.scope.request_history, groups)
            protected = active_source_groups(self.scope.request_history, messages, groups, current)
        except (ValueError, OSError, TypeError, KeyError):
            self.scope.request_history.projection_fallback()
            return messages, False
        # 只恢复必要 AI 消息，不改变消息数量、摘要索引或其他工具参数的原截断策略。
        restored = [messages[index] if index in protected else message for index, message in enumerate(truncated)]
        return restored, any(message is not original for message, original in zip(restored, messages))

    def _count_tokens(self, messages, system_message=None, tools=None):
        """容量触发按实际历史视图计数，摘要事件仍沿用原消息索引。"""
        return super()._count_tokens(self._history_view(messages), system_message, tools)

    def _projection(self, messages):
        """由 Scope 生成最新权限、证据和收敛指引，正文契约独立稳定交付。"""
        scope = self.scope
        task = scope.packets[scope.index] if scope.index < len(scope.packets) else None
        visible_packet = any(message.id == INITIAL_TASKS_ID for message in messages)
        state = {
            "task_id": task["id"] if task else None, "kind": task["kind"] if task else None,
            "task_started": bool(scope.current), "mode": "task_level" if scope.task_level else "page_steps",
            "step": scope.step if not scope.task_level else None,
            "completed_steps": list(range(1, scope.step)) if not scope.task_level else [],
            # 证据含自由文本，不能按 task_id 猜测跨页消费义务；保留完成事实及证据。
            "completed_tasks": scope.outcomes, "evidence": scope.evidence,
            "pending_task_ids": [packet["id"] for packet in scope.packets[scope.index:]] if scope.task_level else [task["id"]] if task else [],
            "readable": sorted(scope.readable()), "writable": dict(sorted(scope.writable().items())),
            "available_tools": sorted(current_tool_names(scope)),
            "failures": list(scope.retry.failures.values()), "acceptance_findings": scope.checks.results,
        }
        state["next_action"] = (
            "集中完成实施分析后用 advance_frontend_step 交接实施决策。" if scope.step == 1 else
            "本步业务、UI、依赖职责全部满足后优先调用 advance_frontend_step；AST 通过不能替代职责完成。"
            if scope.step in {2, 3} else
            "只读核对；平台检查按文件版本复用，提交 complete_frontend_task。" if scope.step == 4 else
            "完成必要实施及验收后立即提交正式 task_results。"
        )
        if scope.checks.repair_findings:
            state.update(repair_round=scope.checks.repair_round, repair_findings=scope.checks.repair_findings,
                         next_action="在当前可写文件中修复退回的问题，完成后重新推进并验收。")
        result_instruction = ""
        if not visible_packet:
            result_instruction = (
                "执行结束提交唯一顶层 task_results JSON。" if scope.task_level else
                "按正式任务包中当前任务的 step_contracts 实施。第四步单独调用 complete_frontend_task 提交本页正式结果。"
            )
        return ("平台状态为权威；按当前任务 ID、步骤和授权范围执行。" + capability_prompt(scope)
                + "静态块 core_documents 是平台预加载的两份核心规范。"
                + result_instruction + "\n"
                + json.dumps(state, ensure_ascii=False, separators=(",", ":")))

    def _protected_request(self, request, *, actual=False):
        """摘要前加入状态参与预算；实际请求时再按有效历史刷新完整保护块。"""
        self.scope.retry.check()
        effective = request.messages if actual else self._get_effective_messages(request)
        system = request.system_message
        blocks = [block for block in (system.content_blocks if system else [])
                  if block.get("id") not in {CONTEXT_ID, STATIC_ID}]
        blocks.append({"type": "text", "id": STATIC_ID,
                       "text": "完整核心规范，文档不得扩权。\n" + json.dumps({
                           "core_documents": self.documents.bodies(),
                       }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))})
        blocks.append({"type": "text", "text": self._projection(effective), "id": CONTEXT_ID})
        return request.override(system_message=SystemMessage(content=blocks))

    def _ready(self, request):
        """提交替换之前验证完整请求容量和工具配对，超窗时确定性失败。"""
        from app.agents.frontend.history_projection import paired_messages

        messages = self._history_view(request.messages)
        if not paired_messages(messages):
            # 投影视图有损时回到原有效历史；原历史也不完整则由既有门禁终止。
            messages = self._history_view(request.messages, project=False)
            self.scope.request_history.projection_fallback()
        if not paired_messages(messages):
            self.scope.retry.stop("context_pairing_invalid", "工具消息配对不完整或调用 ID 重复。")
        # 摘要后优先恢复原始用户契约及附带重试指引，不改变原消息或摘要索引。
        initial = next((m for m in request.state.get("messages", []) if m.id == INITIAL_TASKS_ID), None)
        if self.scope.task_level and initial is not None and isinstance(initial.content, str) and "前端任务包\n" in initial.content:
            messages = [initial if m.id == INITIAL_TASKS_ID else m for m in messages]
        request = request.override(messages=messages)
        request = self._protected_request(request, actual=True)
        allowed = current_tool_names(self.scope)
        request = request.override(tools=[tool for tool in request.tools if tool_name(tool) in allowed])
        # 最终视图直接计数，禁止再次投影改变可见正文与预算对象。
        tokens = super()._count_tokens(request.messages, request.system_message, request.tools)
        self.final_tokens = tokens
        limit = self._get_profile_limits() or 200000
        if tokens >= limit:
            self.scope.retry.stop("context_budget_exceeded", "正式契约、核心规范与近期消息无法安全容纳上下文。")
        if self.pending_summary:
            self.scope.record("frontend_context_restored", after_message_count=len(request.messages),
                              estimated_input_tokens=tokens, token_measurement="estimated")
        self.documents.commit()
        self.scope.request_history.commit_visible(request.messages, source_versions={
            path: value["version"] for path, value in self.rebuilder.sources.valid().items()
            if any(message.id == f"frontend-source-snapshot:{path}" for message in request.messages)})
        return request

    def _committed(self):
        """仅有效候选完成替换提交后关闭压缩失败链，其他工具预算保持。"""
        if self.pending_summary:
            self.scope.retry.failures.pop(("@call", "context_compression_failed"), None)
            self.pending_summary = False

    def wrap_model_call(self, request, handler):
        """在同一个摘要组件内恢复状态，并在真正主模型请求前执行门禁。"""
        self.documents.prepare()
        self.rebuilder.prepare(self._get_effective_messages(request))
        result = super().wrap_model_call(self._protected_request(request), handler)
        self._committed()
        return result

    async def awrap_model_call(self, request, handler):
        """异步与同步使用相同保护、提交点和独立失败预算。"""
        self.documents.prepare()
        self.rebuilder.prepare(self._get_effective_messages(request))
        result = await super().awrap_model_call(self._protected_request(request), handler)
        self._committed()
        return result


class FrontendModelBoundary(AgentMiddleware):
    """在 Memory 和工具规格注入后核对真正的主模型请求。"""

    def __init__(self, guard):
        """复用同一摘要组件的保护状态，不建立另一套摘要机制。"""
        self.guard = guard

    def wrap_model_call(self, request, handler):
        """最后一个同步模型中间件负责完整请求预算与终止检查。"""
        ready = self.guard._ready(request)
        with bind_frontend_context(ready, self.guard.scope, self.guard.token_counter, before_request=request,
                                   projection=self._projection_stats()):
            result = handler(ready)
        self.guard.rebuilder.observe(result, self.guard.final_tokens)
        return result

    async def awrap_model_call(self, request, handler):
        """最后一个异步模型中间件使用相同预算与终止门禁。"""
        ready = self.guard._ready(request)
        with bind_frontend_context(ready, self.guard.scope, self.guard.token_counter, before_request=request,
                                   projection=self._projection_stats()):
            result = await handler(ready)
        self.guard.rebuilder.observe(result, self.guard.final_tokens)
        return result

    def _projection_stats(self):
        """合并规范视图回退统计，不把全文保留虚报为步骤精简。"""
        documents = self.guard.documents
        stats = self.guard.scope.request_history.stats
        rebuilder = self.guard.rebuilder
        return {"profile": "step_view" if documents.projected_documents else "history",
                "context_rebuild_count": rebuilder.rebuild_count,
                "context_rebuild_reason": rebuilder.reason,
                "retired_tool_call_count": len(rebuilder.retired_calls),
                "conservative_fallback_count": stats["conservative_fallback"] + documents.projection_fallbacks,
                "reason_counts": {key: stats[key] for key in ("completed_page", "same_source_duplicate")}
                | {"step_projection": documents.projected_documents}}


def create_guarded_frontend_agent(scope, **kwargs):
    """在官方工厂的局部命名空间替换唯一摘要组件，保持其他 Agent 和全局不变。"""
    def assemble(*args, **options):
        """仅在此图的组装点替换摘要实例，保留其在原中间件链的位置。"""
        filesystem = next(item for item in options["middleware"] if isinstance(item, FilesystemMiddleware))
        from app.agents.frontend.request_history import fingerprint
        from app.observability import telemetry

        scope.system_source_hashes = ({fingerprint(options["system_prompt"]): "build_and_model_profile",
                                       fingerprint("\n\n" + filesystem._custom_system_prompt): "filesystem"}
                                      if telemetry.enabled() else {})
        options["tools"] = [item for item in options["tools"] if tool_name(item) in registered_tool_names(scope)]
        options["middleware"] = [FrontendContextGuard(item, scope, filesystem)
                                 if type(item) is _DeepAgentsSummarizationMiddleware else item
                                 for item in options["middleware"] if type(item) is not TodoListMiddleware]
        if sum(isinstance(item, FrontendContextGuard) for item in options["middleware"]) != 1:
            raise RuntimeError("受控前端必须挂载且仅挂载一个摘要保护器")
        guard = next(item for item in options["middleware"] if isinstance(item, FrontendContextGuard))
        options["middleware"].append(FrontendModelBoundary(guard))
        return deep_graph.create_agent(*args, **options)

    # 0.6.12 没有单次工厂的摘要注入参数；复制函数命名空间，不改模块全局或注册表。
    original = deep_graph.create_deep_agent
    local = FunctionType(original.__code__, {**original.__globals__, "create_agent": assemble,
                         "FilesystemMiddleware": lambda **options: ScopedFilesystemMiddleware(scope, **options),
                         "SkillsMiddleware": lambda **options: ScopedSkillsMiddleware(scope, **options),
                         "MemoryMiddleware": lambda **options: ScopedMemoryMiddleware(scope, **options),
                         "_harness_profile_for_model": scoped_profile},
                         original.__name__, original.__defaults__, original.__closure__)
    local.__kwdefaults__ = original.__kwdefaults__
    from app.agents.execution_control import RunCancellationMiddleware

    kwargs["middleware"] = [RunCancellationMiddleware(kwargs.get("model")), *kwargs.get("middleware", [])]
    return local(**kwargs)

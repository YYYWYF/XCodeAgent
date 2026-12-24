"""串行执行前端工具并在真实调用边界核对任务或步骤授权。"""

from pathlib import Path
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.frontend.capabilities import require_tool

from app.agents.frontend.file_backend import FILE_ACCESS
from app.agents.frontend.execution_scope import (
    FrontendTaskExecutionScope,
    _CONTROL,
    _OPERATIONS,
)
from app.workspace.virtual_paths import is_host_workspace_virtual_path

from app.services.run_workers import run_worker


class FrontendExecutionMiddleware(AgentMiddleware):
    """覆盖 Agent 的所有工具入口并隔离步骤切换与普通调用。"""

    def __init__(self, scope: FrontendTaskExecutionScope):
        """绑定本次调用的授权状态。"""
        self.scope = scope

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        """在上一工具批次及其回调结束后，启动下一页或走正常终止边。"""
        with run_worker(), self.scope.lock:
            self.scope.retry.check()
            if self.scope.task_level:
                return None
            if self.scope.index == len(self.scope.packets) and self.scope.completed_reports:
                return {"jump_to": "end"}
            self.scope.activate_next_page()
        return None

    async def abefore_model(self, state, runtime):
        """异步图复用同一顺序及终止决策。"""
        return self.before_model(state, runtime)

    @hook_config(can_jump_to=["model"])
    def after_model(self, state, runtime):
        """模型只用文字声称推进或完成时有界纠正，不生成伪造的正式回执。"""
        if self.scope.task_level or not self.scope.current:
            return None
        message = state.get("messages", [])[-1]
        if (not isinstance(message, AIMessage) or message.tool_calls or not isinstance(message.content, str)
                or not any(name in message.content for name in _CONTROL)):
            return None
        feedback = self.scope.retry.fail((self.scope.retry.identity(), "control_call_missing", self.scope.step),
                                         "文字陈述没有产生真实控制工具调用。")
        return {"jump_to": "model", "messages": [HumanMessage(content=(
            "平台协议纠正：当前步骤未推进，也未提交结果。请真实调用当前获准的控制工具；"
            "职责未完成则继续必要操作，不得仅文字声称调用。剩余纠正次数：" + str(feedback["remaining_retries"])))]}

    async def aafter_model(self, state, runtime):
        """异步入口复用同一控制协议纠正预算。"""
        return self.after_model(state, runtime)

    def _permission(self, request) -> tuple[str, Path | None]:
        """控制工具必须单独调用，避免同一并发批次使用切换后的权限。"""
        name = request.tool_call["name"]
        require_tool(self.scope, name)
        if name in _CONTROL:
            if self.scope.task_level:
                raise ValueError("API 模块不提供步骤控制工具")
            messages = request.state.get("messages", [])
            calls = getattr(messages[-1], "tool_calls", []) if messages else []
            if len(calls) != 1 or calls[0]["id"] != request.tool_call["id"]:
                raise ValueError("步骤控制工具必须单独调用")
            return "", None
        if name == "execute":
            raise ValueError("前端 Build 不允许执行 Shell 命令")
        if name == "code_graph_context":
            return "", None  # 独立工具本身在执行前作最终裁决。
        args = request.tool_call["args"]
        return self.scope.authorize(
            name, args.get("path" if name == "grep" else "file_path")
        )

    def _denied(self, request, reason: str, path: str = "") -> ToolMessage:
        """用工具错误反馈拒绝决定，保留原始工具调用 ID。"""
        name = request.tool_call["name"]
        raw_path = request.tool_call["args"].get(
            "path" if name == "grep" else "file_path"
        )
        if (
            not path
            and isinstance(raw_path, str)
            and len(raw_path) <= 1024
            and raw_path.startswith("/")
            and not is_host_workspace_virtual_path(self.scope.root, raw_path)
        ):
            path = raw_path
        self.scope.record(
            "frontend_tool_permission",
            tool_name=name,
            virtual_path=path,
            operation=_OPERATIONS.get(name, name),
            permission_decision="denied", source="agent",
            permission_denial_reason=reason,
        )
        return self.scope.retry.process(request, ToolMessage(
            content=reason,
            status="error",
            name=name,
            tool_call_id=request.tool_call["id"],
        ), denied=True)

    def wrap_tool_call(self, request, handler):
        """串行校验同步工具及其完整执行。"""
        with self.scope.lock:
            self.scope.retry.check()
            identity, step = self.scope.retry.identity(), self.scope.step
            path = ""
            try:
                path, physical, version = self._prepare(request)
                reused = self.scope.request_history.reuse_read(request, path, physical, version) if request.tool_call["name"] == "read_file" else None
                if reused is not None:
                    return self._reused(request, path, reused, identity, step)
                token = FILE_ACCESS.set((self.scope, path))
                try:
                    result = handler(request)
                finally:
                    self.scope.retry.missing_candidate = None
                    FILE_ACCESS.reset(token)
                return self._processed(request, path, physical, version, result, identity, step)
            except (ValueError, PermissionError) as exc:
                return self._denied(request, str(exc), path)

    async def awrap_tool_call(self, request, handler):
        """异步工具沿用步骤授权，并等待当前命令结束后再执行下一项。"""
        async with self.scope.async_lock:
            self.scope.retry.check()
            identity, step = self.scope.retry.identity(), self.scope.step
            path = ""
            try:
                path, physical, version = self._prepare(request)
                reused = self.scope.request_history.reuse_read(request, path, physical, version) if request.tool_call["name"] == "read_file" else None
                if reused is not None:
                    return self._reused(request, path, reused, identity, step)
                token = FILE_ACCESS.set((self.scope, path))
                try:
                    result = await handler(request)
                finally:
                    self.scope.retry.missing_candidate = None
                    FILE_ACCESS.reset(token)
                return self._processed(request, path, physical, version, result, identity, step)
            except (ValueError, PermissionError) as exc:
                return self._denied(request, str(exc), path)

    def _prepare(self, request):
        """先验证授权，再采集读取或写入前版本；新文件明确登记不存在。"""
        path, physical = self._permission(request)
        self.scope.mutation_notice = None
        self.scope.retry.missing_read = None
        version = (
            self.scope.reads.version(physical)
            if request.tool_call["name"] in {"read_file", "write_file", "edit_file"}
            else None
        )
        if (physical is not None and version is None and request.tool_call["name"] == "read_file"
                and self.scope.retry.may_be_new(path)):
            self.scope.retry.missing_candidate = path
        if physical is not None and version is None and request.tool_call["name"] in {"write_file", "edit_file"}:
            try:
                physical.stat()
            except FileNotFoundError:
                version = ("absent",)
        return path, physical, version

    def _processed(self, request, path, physical, version, result, identity, step):
        """失败分类完成后绑定可信回执，推进失败不会产生可裁剪边界。"""
        result = self.scope.retry.process(request, self._finish(request, path, physical, version, result),
                                          identity=identity, step=step)
        self.scope.retry.missing_read = None
        receipt = self.scope.request_history.observe(request, result, identity, step, path, physical, version)
        self.scope.retry.resolve_creation(receipt)
        return result

    def _reused(self, request, path, result, identity, step):
        """复用仍记录授权观测并沿用既有读失败链的成功处理。"""
        self.scope.record("frontend_tool_permission", tool_name="read_file", virtual_path=path,
                          operation="read", permission_decision="allowed", source="agent", reused_context=True)
        return self.scope.retry.process(request, result, identity=identity, step=step)

    def _finish(self, request, path, physical, version, result):
        """补充权限观测与读写统计，保持读取正文的兼容行为。"""
        name = request.tool_call["name"]
        fields = {"duplicate_read": False}
        if (
            name == "read_file"
            and isinstance(result, ToolMessage)
            and result.status == "success"
        ):
            if isinstance(result.content, str):
                fields.update(
                    self.scope.reads.observe(
                        path,
                        physical,
                        version,
                        request.tool_call["args"],
                        result.content,
                        self.scope.step,
                    )
                )
        if name not in _CONTROL | {"execute", "code_graph_context"}:
            self.scope.record(
                "frontend_tool_permission",
                tool_name=name,
                virtual_path=path,
                operation=_OPERATIONS.get(name, name),
                permission_decision="allowed", source="agent",
                **fields
            )
        return self._mutation_feedback(result)

    def _mutation_feedback(self, result):
        """保留原成功消息，用简短文字及可选字段报告无变化与版本回退。"""
        notice = self.scope.mutation_notice
        if (
            not notice
            or not isinstance(result, ToolMessage)
            or result.status != "success"
        ):
            return result
        metadata = {key: value for key, value in notice.items() if key not in {"warn_revert", "content_sha256", "before_version"}}
        content = result.content
        if notice["no_change"]:
            content += "\n文件内容完全相同，已跳过落盘。复用已满足的实现；本步职责全部完成时优先推进或提交结果，不做等价改写。"
        if notice["warn_revert"]:
            content += "\n该文件在本步骤回到既有版本，请按确定的方案继续。"
        return result.model_copy(
            update={
                "content": content,
                "additional_kwargs": {**result.additional_kwargs, **metadata},
            }
        )

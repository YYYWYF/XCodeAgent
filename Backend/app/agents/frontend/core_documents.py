"""在受控模型请求前交付两份精确授权的工程规范。"""

import re

from deepagents.backends import CompositeBackend, FilesystemBackend
from deepagents.backends.utils import EMPTY_CONTENT_WARNING, check_empty_content, format_content_with_line_numbers
from deepagents.middleware.filesystem import NUM_CHARS_PER_TOKEN, _check_fs_permission

from app.agents.frontend.execution_scope import (
    FRONTEND_ENGINEERING_DOC, FRONTEND_TEMPLATE_AGENTS_DOC, scoped_physical_path,
)
from app.agents.frontend.file_backend import FILE_ACCESS
from app.agents.frontend.retry_guard import FrontendTaskRetryExhausted
from app.observability.build_instrumentation import record_prompt_sources
from app.services.run_workers import RunCancelledError
from app.agents.frontend.model_step_context import ordinary_page_step, project_core_reference_index

CORE_DOCUMENTS = (FRONTEND_ENGINEERING_DOC, FRONTEND_TEMPLATE_AGENTS_DOC)
CORE_READ_ARGS = {"offset": 0, "limit": 2000}


class CoreDocumentReadError(ValueError):
    """携带可以安全返回给用户的规范读取诊断。"""


def _core_document_read_error(content, args: dict) -> str:
    """按 DeepAgents 0.6.12 的 Tab 行号确认正文非空且到达末尾。"""
    if not isinstance(content, str) or not content.strip() or EMPTY_CONTENT_WARNING in content:
        return "核心文档正文为空或不是文本"
    if "[Output was truncated" in content:
        return "核心文档正文被输出长度限制截断"
    if args.get("offset", 0) != 0:
        return "核心文档必须从首行完整读取"
    # 长行的十进制续行号仍归属同一源文件行。
    lines = re.findall(r"^ *(\d+)(?:\.\d+)?\t", content, re.MULTILINE)
    if not lines or int(lines[0]) != 1:
        return "核心文档读取结果不符合 DeepAgents 0.6.12 的 Tab 行号格式"
    if int(lines[-1]) >= args.get("limit", CORE_READ_ARGS["limit"]):
        return "核心文档返回范围达到读取上限，无法确认已到末尾"
    return ""


class FrontendCoreDocuments:
    """沿用同一文件中间件的虚拟路由、授权与读取边界。"""

    def __init__(self, scope, filesystem):
        """绑定实际模型工具使用的文件中间件。"""
        self.scope = scope
        self.filesystem = filesystem
        self.pending = {}
        self.projection_fallbacks = 0
        self.projected_documents = 0
        self._views = scope.core_document_views

    def _physical(self, path):
        """通过工具实际使用的路由解析路径，并拒绝链接或非文件挂载。"""
        backend, key = self.filesystem.backend, path
        while isinstance(backend, CompositeBackend):
            backend, key = backend._get_backend_and_key(key)
        if not isinstance(backend, FilesystemBackend):
            raise CoreDocumentReadError("核心文档未映射到已授权的文件系统")
        return scoped_physical_path(backend.cwd, key)

    def _load(self, path):
        """读取单个精确路径，校验完整交付；同版本才使用已交付的缓存。"""
        scope = self.scope
        scope.authorize("read_file", path, restore_core=True)
        if _check_fs_permission(self.filesystem._permissions, "read", path) == "deny":
            raise CoreDocumentReadError("核心文档读取未获授权")
        physical = self._physical(path)
        version = scope.reads.version(physical)
        if version is None or not version[1]:
            raise CoreDocumentReadError("核心文档缺失或无法确认文件身份")
        cached = scope.core_docs_body.get(path)
        if cached and cached[0] == version:
            return physical, version, cached[1], True, cached[2]

        token = FILE_ACCESS.set((scope, path))
        try:
            result = self.filesystem.backend.read(path, **CORE_READ_ARGS)
        finally:
            FILE_ACCESS.reset(token)
        if result.error or not result.file_data or result.file_data.get("encoding", "utf-8") != "utf-8":
            raise CoreDocumentReadError("核心文档读取失败或无法确认是 UTF-8 文本")
        content = result.file_data["content"]
        if check_empty_content(content):
            raise CoreDocumentReadError("核心文档正文为空")
        if len(content.splitlines()) >= CORE_READ_ARGS["limit"]:
            raise CoreDocumentReadError("核心文档返回范围达到读取上限，无法确认已到末尾")
        body = format_content_with_line_numbers(content, start_line=1)
        limit = self.filesystem._tool_token_limit_before_evict
        if limit and len(body) >= NUM_CHARS_PER_TOKEN * limit:
            raise CoreDocumentReadError("核心文档正文超过工具输出长度限制")
        if error := _core_document_read_error(body, CORE_READ_ARGS):
            raise CoreDocumentReadError(error)
        if scope.reads.version(self._physical(path)) != version:
            raise CoreDocumentReadError("核心文档在读取期间变化")
        return physical, version, body, False, content

    def prepare(self):
        """激活任务后验证两份规范，任一失败时阻止模型实施。"""
        scope = self.scope
        current = scope.current
        if current is None:
            scope.retry.stop("core_context_missing", "缺少活动任务，无法准备核心规范。")
        self.pending = {}
        for path in CORE_DOCUMENTS:
            try:
                self.pending[path] = self._load(path)
            except (FrontendTaskRetryExhausted, RunCancelledError):
                raise
            except (ValueError, OSError, RuntimeError) as exc:
                # 只保留安全的文件诊断，避免把后端异常中的宿主路径透传。
                reason = str(exc) if isinstance(exc, CoreDocumentReadError) else "核心文档不可读或路径不安全"
                self.pending.clear()
                scope.record("frontend_tool_permission", tool_name="read_file", virtual_path=path,
                             operation="read", source="platform", permission_decision="denied")
                scope.retry.stop("core_document_read_failed", f"{path}：{reason}")

    def bodies(self):
        """仅派生当前步骤的纯参考目录，完整原文与版本始终留在校验缓存。"""
        bodies = {}
        self.projection_fallbacks = self.projected_documents = 0
        for path in CORE_DOCUMENTS:
            raw = self.pending[path][4]
            # 仅在当前已授权、已复验的文档上复用；正文或适用步骤变化即重算。
            key = (self.pending[path][1], raw, self.scope.step, ordinary_page_step(self.scope))
            if path not in self._views or self._views[path][0] != key:
                self._views[path] = (key, project_core_reference_index(raw, self.scope))
            body, fallback = self._views[path][1]
            bodies[path] = body
            self.projection_fallbacks += int(fallback)
            self.projected_documents += int(body != raw)
        return bodies

    def commit(self):
        """在实际模型请求通过上下文门禁后登记，正文不进入读取观测。"""
        scope = self.scope
        if all(path in self.pending for path in CORE_DOCUMENTS):
            bodies = self.bodies()
            record_prompt_sources(
                "core_document_injection",
                skills=bodies[CORE_DOCUMENTS[0]],
                engineering=bodies[CORE_DOCUMENTS[1]],
            )
        for path, (physical, version, body, reused, raw) in self.pending.items():
            key = (scope.current["id"], path)
            if reused and key in scope.core_docs_read:
                continue  # 同一任务、同一版本只登记一次。
            fields = scope.reads.observe(path, physical, version, CORE_READ_ARGS, body, scope.step)
            scope.core_docs_body[path] = (version, body, raw)
            scope.core_docs_read.add(key)
            scope.record("frontend_tool_permission", tool_name="read_file", virtual_path=path,
                         operation="read", source="platform", permission_decision="allowed",
                         reused_context=reused, **fields)
        self.pending.clear()

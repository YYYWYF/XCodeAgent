"""前端步骤内的精确读写与文件修改观测。"""

from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path

from deepagents.backends.protocol import ReadResult, WriteResult
from deepagents.middleware.filesystem import DEFAULT_READ_LIMIT, DEFAULT_READ_OFFSET

from app.agents.auto_dedup_backend import (
    _blocked_script_error,
    _blocked_script_extension,
    repair_write_policy,
)
from app.agents.guarded_files import GuardedFilesystemBackend
from app.services.frontend_repair_execution import approved_edit_error, pending_creation, record_approved_write

FILE_ACCESS: ContextVar[tuple[object, str] | None] = ContextVar("frontend_build_file", default=None)


class FrontendScopedFilesystemBackend(GuardedFilesystemBackend):
    """仅在原工具权限和步骤锁内比较并提交候选内容。"""

    def __init__(self, scope):
        """绑定此次 Agent 的工作区和动态授权。"""
        super().__init__(root_dir=scope.root, virtual_mode=True)
        self.scope = scope

    def _resolve_path(self, file_path: str) -> Path:
        """在物理访问前再次核对实际工具持有的路径授权。"""
        if FILE_ACCESS.get() != (self.scope, file_path):
            raise PermissionError("前端 Build 文件访问未获授权")
        return self.scope.physical_path(file_path)

    def read(self, file_path: str, offset: int = DEFAULT_READ_OFFSET, limit: int = DEFAULT_READ_LIMIT) -> ReadResult:
        """在真实读取入口提供明确的缺失证据，不将其他文件访问错误归为预期。"""
        if self.scope.retry.missing_candidate == file_path:
            path = self._resolve_path(file_path)
            try:
                path.lstat()
            except FileNotFoundError:
                error = f"File '{file_path}' not found"
                self.scope.retry.missing_read = (self.scope.retry.identity(), file_path, f"Error: {error}")
                return ReadResult(error=error)
            except OSError as exc:
                return ReadResult(error=f"Error reading file '{file_path}': {exc}")
        return super().read(file_path, offset=offset, limit=limit)

    def write(self, file_path: str, content: str) -> WriteResult:
        """沿用受限创建权限；已有文件进入同描述符的比较和写入。"""
        from app.agents.frontend.task_packet import API
        from app.services.business_acceptance_verifiers.typescript_ast import TypeScriptAstError, _parse_source

        if _blocked_script_extension(file_path):
            return WriteResult(error=_blocked_script_error(file_path))
        path = self._resolve_path(file_path)
        policy = repair_write_policy(self.cwd, file_path, path)
        if policy == "denied":
            return WriteResult(error="该文件不在当前修复的授权范围内。")
        # API 和页面申请的新增文件始终排他创建，已批准修改的文件不能在丢失后重建。
        create = pending_creation(file_path)
        if policy == "create_only" or self.scope.task_level or create or not path.exists():
            if not create and (error := approved_edit_error(file_path, self.scope.root, None)):
                return WriteResult(error=error)
            api = self.scope.task_level and self.scope.current["kind"] == API
            if api:
                try:
                    _parse_source(file_path, content)
                except TypeScriptAstError:
                    return WriteResult(error="API 模块有 TypeScript 语法错误，尚未创建文件。请修正后重新写入。")
            result = super().write(file_path, content) if policy == "create_only" else self._create(
                file_path, path, content,
            )
            if not result.error:
                digest = sha256(content.encode("utf-8")).hexdigest()
                record_approved_write(file_path, self.scope.root, digest)
                if api and policy == "normal":
                    self.scope.api_creation = {"path": file_path, "sha256": digest}
                self.scope.note_mutation(file_path, None, digest)
                self.scope.mutation_notice["before_version"] = ("absent",)
            return result
        result = self._update(file_path, path, content=content)
        return WriteResult(path=result.path, error=result.error)

    def _edit_error(self, file_path: str, original: bytes, content: str) -> str:
        """用本次读取的原文核对编辑候选，失败时向 Agent 返回需保留的具体符号。"""
        from app.agents.frontend.task_packet import API, SERVICE
        from app.services.frontend_api_preservation import api_surface, preservation_error

        if error := approved_edit_error(file_path, self.scope.root, original):
            return error
        if not self.scope.task_level:
            return ""
        task = self.scope.current
        if task["kind"] != API:
            return ""
        others = task["implementation_contract"]["allowed_existing_endpoints"]
        path = file_path.lstrip("/")
        try:
            after = api_surface(path, content, others, SERVICE[1:])
            # 仅放行派发时已确认归属、此刻仍是相同字节的损坏版本。候选仍须通过解析。
            if self.scope.api_recovery_digest and self.scope.api_recovery_digest == sha256(original).hexdigest():
                return ""
            before = api_surface(path, original.decode("utf-8"), others, SERVICE[1:])
        except ValueError:
            return "无法解析 API 模块以核对原有导出，请检查语法后重新提交完整修改。"
        return preservation_error(before, after)

    def _record_update(self, file_path, original, candidate, path_version):
        """记录前端文件写回前后的版本与摘要。"""
        digest = sha256(candidate).hexdigest()
        if original != candidate:
            record_approved_write(file_path, self.scope.root, digest, path_version)
        self.scope.note_mutation(file_path, sha256(original).hexdigest(), digest)
        self.scope.mutation_notice["before_version"] = path_version

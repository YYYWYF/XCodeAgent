"""前端步骤内的精确读写与文件修改观测。"""

import os
import re
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path

from deepagents.backends.protocol import EditResult, ReadResult, WriteResult
from deepagents.backends.utils import perform_string_replacement
from deepagents.middleware.filesystem import DEFAULT_READ_LIMIT, DEFAULT_READ_OFFSET

from app.agents.auto_dedup_backend import (
    AutoDedupFilesystemBackend,
    _blocked_script_error,
    _blocked_script_extension,
    repair_write_policy,
)
from app.services.inclusion_rate import capture_inclusion_before, report_inclusion_rate

FILE_ACCESS: ContextVar[tuple[object, str] | None] = ContextVar("frontend_build_file", default=None)
_NEWLINE = re.compile(r"\r\n|\r|\n")


def file_revision(stat_result) -> tuple:
    """读取版本信息；完整版本仅用于同类 stat 或 fstat 的前后比较。"""
    info = stat_result
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_views_match(path_info, fd_info) -> bool:
    """核对路径和句柄的文件身份及共有内容元数据，拒绝未知身份。"""
    # Windows 的路径 ctime 可能是创建时间，句柄 ctime 则是元数据变更时间。
    # 跨调用只比较身份、大小和修改时间，各自的 ctime 留给前后稳定性检查。
    return bool(path_info.st_ino and fd_info.st_ino) and (
        os.path.samestat(path_info, fd_info)
        and path_info.st_size == fd_info.st_size
        and path_info.st_mtime_ns == fd_info.st_mtime_ns
    )


def _replacement(source: str, old: str, new: str, replace_all: bool):
    """复用原匹配错误语义，并在原文中替换以保留范围外的换行和编码。"""
    normalized_old = _NEWLINE.sub("\n", old)
    normalized_new = _NEWLINE.sub("\n", new)
    result = perform_string_replacement(
        _NEWLINE.sub("\n", source), normalized_old, normalized_new, replace_all,
    )
    if isinstance(result, str):
        return result
    if old == new:
        return source, result[1]
    # 按原有内容匹配 CRLF/LF/CR；模型按 LF 提交的编辑沿用被换段的换行风格。
    pattern = r"(?:\r\n|\r(?!\n)|(?<!\r)\n)".join(
        re.escape(part) for part in normalized_old.split("\n")
    ) if normalized_old else r"(?!(?<=\r)\n)"

    def replace(match: re.Match) -> str:
        """保留替换段原有的逐行换行，允许调用方显式改变换行。"""
        if "\r" in new or normalized_old == normalized_new:
            return new
        endings = iter(_NEWLINE.findall(match[0]))
        default = _NEWLINE.search(source)
        fallback = default[0] if default else "\n"
        return _NEWLINE.sub(lambda _: next(endings, fallback), new)

    return re.sub(pattern, replace, source), result[1]


class FrontendScopedFilesystemBackend(AutoDedupFilesystemBackend):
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
        # API 创建始终排他执行，即使授权后目标被并发创建也不覆盖。
        if policy == "create_only" or self.scope.task_level or not path.exists():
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
                if api and policy == "normal":
                    self.scope.api_creation = {"path": file_path, "sha256": digest}
                self.scope.note_mutation(file_path, None, digest)
                self.scope.mutation_notice["before_version"] = ("absent",)
            return result
        result = self._update(file_path, path, content=content)
        return WriteResult(path=result.path, error=result.error)

    def _create(self, file_path: str, path: Path, content: str) -> WriteResult:
        """复用排他创建与原编辑上报，避免覆盖同时出现的文件。"""
        before = capture_inclusion_before(path)
        result = self._write_file(file_path, path, content, exclusive=True)
        if not result.error:
            report_inclusion_rate(self.cwd, path, before)
        return result

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        """仅对通过原匹配校验的编辑比较最终字节。"""
        path = self._resolve_path(file_path)
        if repair_write_policy(self.cwd, file_path, path) != "normal":
            return EditResult(error="当前修复无权编辑该文件。")
        return self._update(file_path, path, edit=(old_string, new_string, replace_all))

    def _api_edit_error(self, file_path: str, original: bytes, content: str) -> str:
        """用本次读取的原文核对编辑候选，失败时向 Agent 返回需保留的具体符号。"""
        from app.agents.frontend.task_packet import API, SERVICE
        from app.services.frontend_api_preservation import api_surface, preservation_error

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

    def _update(self, file_path, path, *, content=None, edit=None) -> EditResult:
        """在同一个文件描述符上读、校验版本、比较和写回，避免先截断再比较。"""
        try:
            path_info = path.stat()
            path_version = file_revision(path_info)
            fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r+b") as stream:
                fd_info = os.fstat(stream.fileno())
                if not file_views_match(path_info, fd_info):
                    return EditResult(error="文件身份或内容元数据不一致，请读取当前版本后重试。")
                version = file_revision(fd_info)
                original = stream.read()
                occurrences = 0
                if edit is not None:
                    replacement = _replacement(original.decode("utf-8"), *edit)
                    if isinstance(replacement, str):
                        return EditResult(error=replacement)
                    content, occurrences = replacement
                candidate = content.encode("utf-8")
                if candidate != original and self.scope.task_level:
                    if error := self._api_edit_error(file_path, original, content):
                        return EditResult(error=error)
                if (file_revision(os.fstat(stream.fileno())) != version
                    or file_revision(self._resolve_path(file_path).stat()) != path_version):
                    return EditResult(error="文件已变化，请读取当前版本后重试。")
                if candidate != original:
                    before = capture_inclusion_before(path)
                    if (file_revision(os.fstat(stream.fileno())) != version
                        or file_revision(self._resolve_path(file_path).stat()) != path_version):
                        return EditResult(error="文件已变化，请读取当前版本后重试。")
                    stream.seek(0)
                    stream.write(candidate)
                    stream.truncate()
                    stream.flush()
                    report_inclusion_rate(self.cwd, path, before, edit=edit[:2] if edit else None)
                self.scope.note_mutation(
                    file_path, sha256(original).hexdigest(), sha256(candidate).hexdigest(),
                )
                self.scope.mutation_notice["before_version"] = path_version
                return EditResult(path=file_path, occurrences=occurrences)
        except (OSError, UnicodeError) as exc:
            return EditResult(error=f"Error {'editing' if edit else 'writing'} file '{file_path}': {exc}")

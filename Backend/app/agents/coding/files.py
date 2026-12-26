"""给 Deep Agents 原生文件工具提供按次隔离的项目访问权限和版本保护。"""

from collections.abc import Callable
from hashlib import sha256
import ntpath
import os
from pathlib import Path, PureWindowsPath
from threading import RLock

from deepagents.backends.protocol import (
    BackendProtocol, EditResult, GlobResult, GrepResult, LsResult, ReadResult, WriteResult,
)
from deepagents.backends.utils import (
    _glob_search_files, grep_matches_from_files, perform_string_replacement, slice_read_response,
)
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.tools import ToolException, tool

from app.services.builtin_skills import BUILTIN_SKILLS_VIRTUAL_ROOT
from app.services.direct_modification import APPLICATION_ROOTS, coding_path_allowed
from app.services.inclusion_rate import capture_inclusion_before, report_inclusion_rate
from app.services.run_workers import RunCancelledError, current_run_id
from app.services.user_skill_runtime import USER_SKILLS_VIRTUAL_ROOT
from app.services.workspace_process_registry import workspace_process_registry
from app.workspace.workspace import DEFAULT_IGNORED_DIRS

from .edits import Replacement, edit_locations, normalize_lines, prepare_batch, replacement_locations
from .reading import DESCRIPTIONS, SourceRead, SourceSearch, observation, search_context


def _reserved_name(name: str) -> bool:
    """同时识别 Windows 设备名和保留字符，兼顾 Python 3.12 与 3.14。"""
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved() or any(c in name for c in '<>"|')


class CodingFiles(BackendProtocol):
    """每次运行独立保存读版本、授权路径和写入进度，不在 Agent 缓存中共享。"""

    def __init__(self, root: Path, roots: frozenset[str], repair_paths: list[str] | None,
                 *, write_guard: Callable[[str], bool] | None = None):
        """初始化项目目录与更窄的返修文件范围。"""
        self.root = root.resolve(strict=True)
        self.run_id = current_run_id()
        self.roots = roots
        self.repair = None if repair_paths is None else frozenset(repair_paths)
        self.write_guard = write_guard
        self.skills: BackendProtocol | None = None
        self.seen: dict[Path, bytes] = {}
        self.edit_versions: dict[Path, int] = {}
        self.documents: dict[Path, str] = {}
        self.written: set[str] = set()
        self.lock = RLock()
        self.directories = {
            child.name.casefold(): child.name for child in self.root.iterdir()
            if child.name.casefold() in APPLICATION_ROOTS and child.is_dir()
            and not child.is_symlink() and not child.is_junction()
        }

    def require_active(self) -> None:
        """长搜索或等待文件锁结束后再次核对原始运行是否已取消。"""
        if self.run_id and workspace_process_registry.is_run_cancelled(self.run_id):
            raise RunCancelledError("二次修改已停止，拒绝继续操作文件。")

    def resolve(self, value: str, *, write: bool = False, directory: bool = False) -> Path:
        """只接受项目虚拟路径，逐级拒绝链接、Windows 设备路径和越界目录。"""
        path = value.removeprefix("/").removesuffix("/") if directory else value.removeprefix("/")
        if directory and path in {"", "."}:
            return self.root
        parts = path.split("/")
        if parts[0].casefold() == "workspace":
            raise ToolException("应用根目录是 /，请去掉 /workspace 前缀，直接使用 /frontend 或 /backend 下的路径。")
        allowed = self.roots if write else APPLICATION_ROOTS
        candidate = path + "/file" if directory else path
        if (not coding_path_allowed(candidate, allowed_roots=allowed)
                or any(not part or part.casefold() in DEFAULT_IGNORED_DIRS or _reserved_name(part) for part in parts)
                or PureWindowsPath(path).drive or parts[0].casefold() not in self.directories):
            raise ToolException("路径不属于可用项目源码，或文件受保护。")
        parts[0] = self.directories[parts[0].casefold()]
        target = self.root
        for part in parts:
            target /= part
            if target.is_symlink() or target.is_junction():
                raise ToolException("禁止访问链接目录或文件。")
        if not target.resolve().is_relative_to(self.root):
            raise ToolException("路径超出工作区。")
        if target.exists() and not directory and (not target.is_file() or target.stat().st_nlink != 1):
            raise ToolException("只支持单一普通文件。")
        if write:
            relative = target.relative_to(self.root).as_posix()
            # 以磁盘目录大小写统一检查新建、编辑、批量编辑和删除，保留任务的目录与通配符授权。
            if self.write_guard is not None and not self.write_guard(relative):
                raise ToolException("文件超出本次修复的 allowedPaths，请先申请确认。")
            if self.repair is not None and relative not in self.repair:
                raise ToolException("超出本轮返修文件，请先申请确认精确路径。")
            if not target.exists() and target.suffix.casefold() in {".sh", ".ps1", ".bat", ".cmd", ".bash", ".py", ".exe"}:
                raise ToolException("禁止创建临时执行脚本。")
        return target

    def sources(self, path: str):
        """遍历源文件时先剪掉依赖、构建产物、敏感文件和链接。"""
        base = self.resolve(path, directory=True)
        if base.is_file():
            yield self.resolve(path)
            return
        for cwd, dirs, files in os.walk(base, followlinks=False):
            self.require_active()
            relative = Path(cwd).relative_to(self.root)
            valid = []
            for name in sorted(dirs):
                try:
                    self.resolve((relative / name).as_posix(), directory=True)
                except (OSError, ToolException):
                    continue
                valid.append(name)
            dirs[:] = valid
            for name in sorted(files):
                try:
                    yield self.resolve((relative / name).as_posix())
                except (OSError, ToolException):
                    continue

    def read_bytes(self, path: Path) -> bytes:
        """限量读取 UTF-8 源码，避免二进制与超大文件进入上下文。"""
        if not path.is_file() or path.stat().st_size > 2_000_000:
            raise ToolException("文件不存在或过大，请检查路径。")
        data = path.read_bytes()
        if b"\0" in data:
            raise ToolException("不支持二进制文件。")
        return data

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        """从同一份内容计算版本和分页，行号和缩进由原生 read_file 格式化。"""
        self.require_active()
        if self.skills and file_path.startswith((BUILTIN_SKILLS_VIRTUAL_ROOT, USER_SKILLS_VIRTUAL_ROOT)):
            return self.skills.read(file_path, offset=offset, limit=limit)
        with self.lock:
            path = self.resolve(file_path)
            raw, version = self._versioned_bytes(path)
            text = raw.decode("utf-8-sig")
            window = slice_read_response({"content": text, "encoding": "utf-8"}, offset, limit)
            if isinstance(window, ReadResult):
                return window
            self.seen[path] = version
            if view := observation.get():
                # 仅供本轮按实际读取范围投影，不能用内存副本替代下一次读盘或写前校验。
                self.documents[path] = text
                view.source, view.offset, view.limit, view.version = path, offset, limit, self.seen[path]
            return ReadResult(file_data={"content": window, "encoding": "utf-8"})

    def ls(self, path: str) -> LsResult:
        """仅向原生目录工具返回允许访问的条目。"""
        self.require_active()
        base = self.resolve(path, directory=True)
        entries = []
        for entry in sorted(base.iterdir()):
            name = entry.relative_to(self.root).as_posix()
            try:
                self.resolve(name, directory=entry.is_dir())
            except (OSError, ToolException):
                continue
            entries.append({"path": "/" + name, "is_dir": entry.is_dir()})
            if len(entries) >= 100:
                break
        return LsResult(entries=entries)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        """在经过权限过滤的虚拟文件索引上使用 Deep Agents 的 glob 语义。"""
        base = path or "/"
        paths = {"/" + p.relative_to(self.root).as_posix(): {"modified_at": ""}
                 for p in self.sources(base)}
        names = _glob_search_files(paths, pattern, base).splitlines()
        return GlobResult(matches=[{"path": name, "is_dir": False} for name in names[:50] if name in paths])

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None) -> GrepResult:
        """逐个提交可读文件给原生匹配器，避免全量加载工程或扫描受限目录。"""
        if not pattern.strip():
            return GrepResult(error="请提供搜索文本。")
        matches = []
        view = observation.get()
        remaining = 25
        for entry in self.sources(path or "/"):
            try:
                data = self.read_bytes(entry).decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            except (OSError, UnicodeDecodeError, ToolException):
                continue
            name = "/" + entry.relative_to(self.root).as_posix()
            result = grep_matches_from_files({name: {"content": data, "encoding": "utf-8"}}, pattern, glob=glob)
            found = (result.matches or [])[:remaining]
            if not found:
                continue
            lines = {match["line"] for match in found}
            if view is not None:
                view.hits[entry] = lines
            if view and view.content_search:
                matches.extend(search_context(name, data, lines))
            else:
                matches.extend({**match, "text": match["text"][:200]} for match in found)
            remaining -= len(found)
            if not remaining:
                break
        return GrepResult(matches=matches)

    def _advance_version(self, path: Path) -> None:
        """锁内按实际变更顺序更新回执版本，即使内容改回原样也不复用旧回执。"""
        number = self.edit_versions.get(path, 0) + 1
        self.edit_versions[path] = number
        if (view := observation.get()) and view.edit_version:
            view.edit_version = (path, number)

    def _external_change(self, path: Path) -> None:
        """发现外部变更时撤销旧读取和旧回执，等待成功读取新版本。"""
        self.seen.pop(path, None)
        self.documents.pop(path, None)
        self._advance_version(path)

    def _versioned_bytes(self, path: Path) -> tuple[bytes, bytes]:
        """读写共用版本比对，文件被外部移走或已不可读时也不能沿用旧源码。"""
        try:
            raw = self.read_bytes(path)
        except (ToolException, OSError):
            if path in self.seen:
                self._external_change(path)
            raise
        version = sha256(raw).digest()
        if self.seen.get(path) != version:
            self._external_change(path)
        return raw, version

    def _current(self, file_path: str) -> tuple[Path, bytes]:
        """在写锁内校验读取版本，拒绝未读或被外部修改的文件。"""
        self.require_active()
        path = self.resolve(file_path, write=True)
        if view := observation.get():
            view.edit_version = (path, self.edit_versions.get(path, 0))
        raw, version = self._versioned_bytes(path)
        if self.seen.get(path) != version:
            raise ToolException("请先 read_file 读取当前版本，文件可能已被其他人修改。")
        return path, raw

    def _record(self, path: Path, before: str | None, updated: bytes | None) -> None:
        """仅记录已落盘的变化，允许后续编辑沿用本轮刚写入的版本。"""
        self._advance_version(path)
        if view := observation.get():
            view.written = path
        if updated is None:
            self.seen.pop(path, None)
            self.documents.pop(path, None)
        else:
            self.seen[path] = sha256(updated).digest()
            if path in self.documents:
                self.documents[path] = updated.decode("utf-8-sig")
        self.written.add(path.relative_to(self.root).as_posix())
        report_inclusion_rate(self.root, path, before)

    def write(self, file_path: str, content: str) -> WriteResult:
        """原生 write_file 只允许排他新建，不能覆盖现有文件。"""
        with self.lock:
            self.require_active()
            path = self.resolve(file_path, write=True)
            updated = content.encode("utf-8")
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb") as stream:
                    stream.write(updated)
            except FileExistsError:
                return WriteResult(error="文件已存在，请先 read_file 再用 edit_file 修改。")
            self._record(path, None, updated)
            return WriteResult(path=file_path)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        """使用原生替换及诊断，仅由本层核对文件版本并保留原始换行。"""
        with self.lock:
            path, raw = self._current(file_path)
            if not old_string:
                return EditResult(error="原文不能为空。")
            newline = "\r\n" if b"\r\n" in raw else "\n"
            old = normalize_lines(old_string, newline)
            new = normalize_lines(new_string, newline)
            source = raw.decode("utf-8")
            result = perform_string_replacement(source, old, new, replace_all)
            if isinstance(result, str):
                # 保留原生匹配诊断和重试建议，省去模型刚提交的整段原文。
                return EditResult(error=result.replace(f"'{old}'", "old_string"))
            content, occurrences = result
            receipt = replacement_locations(source, old, new, occurrences)
            try:
                self._commit_edit(path, raw, content.encode("utf-8"))
            except ToolException as exc:
                return EditResult(error=str(exc))
            if view := observation.get():
                view.receipt = receipt
            return EditResult(path=file_path, occurrences=occurrences)

    def edit_batch(self, file_path: str, edits: list[Replacement]) -> str:
        """在同一把写锁内完成版本检查、整批预检和一次提交，保留原始 BOM。"""
        with self.lock:
            path, raw = self._current(file_path)
            source = raw.decode("utf-8-sig")
            content, changes = prepare_batch(source, edits)
            locations = edit_locations(source, changes, len(changes))
            encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
            self._commit_edit(path, raw, content.encode(encoding))
            return f"{file_path} 已修改 {len(changes)} 处。{locations}"

    def _commit_edit(self, path: Path, raw: bytes, updated: bytes) -> None:
        """单处和批量替换都在写入前重新验证取消状态、路径、句柄身份和字节。"""
        if updated == raw:
            raise ToolException("内容没有变化。")
        before = capture_inclusion_before(path)
        self.require_active()
        with path.open("r+b") as stream:
            info = os.fstat(stream.fileno())
            if not info.st_ino or not os.path.samestat(info, path.stat()) or stream.read() != raw:
                self._external_change(path)
                raise ToolException("文件版本发生变化，请重新读取。")
            stream.seek(0)
            stream.write(updated)
            stream.truncate()
        self._record(path, before, updated)


def coding_filesystem(files: CodingFiles, skills: BackendProtocol) -> FilesystemMiddleware:
    """直接挂载六个原生工具，不开放自由命令或向项目写入上下文缓存。"""
    files.skills = skills
    middleware = FilesystemMiddleware(
        backend=files, tool_token_limit_before_evict=None, human_message_token_limit_before_evict=None,
        custom_tool_descriptions=DESCRIPTIONS,
    )
    allowed = {"ls", "glob", "grep", "read_file", "write_file", "edit_file"}
    middleware.tools = [item for item in middleware.tools if item.name in allowed]
    # 只覆盖本实例的参数说明，实际调用仍由原生工具负责校验和执行。
    for item in middleware.tools:
        if item.name == "read_file":
            item.args_schema = SourceRead
        elif item.name == "grep":
            item.args_schema = SourceSearch
    return middleware


def delete_tool(files: CodingFiles):
    """保留原生工具未提供的受控删除能力。"""

    @tool
    def delete_file(file_path: str) -> str:
        """用户明确要求删除时，删除已读取的单个源码文件。"""
        with files.lock:
            path, _ = files._current(file_path)
            before = capture_inclusion_before(path)
            path.unlink()
            files._record(path, before, None)
            return f"已删除 {file_path}"

    return delete_file

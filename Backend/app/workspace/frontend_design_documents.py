"""前端详细设计 Markdown 的限定格式、候选文件和正式发布。"""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import os
import re
from pathlib import Path
from stat import S_ISREG
import tempfile

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.workspace.frontend_design_markdown import normalize_sections, render_sections

MAX_DESIGN_BYTES = 256_000
MAX_SECTION_CHARS = 12_000


def design_digest(content: str) -> str:
    """根据真实 UTF-8 内容计算文档身份。"""
    return sha256(content.encode("utf-8")).hexdigest()


def parse_design(content: str) -> dict[tuple[str, str], dict[str, str]]:
    """有界归一化模型 Markdown；工程内容在编译契约层独立校验。"""
    if len(content.encode("utf-8")) > MAX_DESIGN_BYTES:
        raise ValueError("前端详细设计超过文档上限。")
    sections = normalize_sections(content)
    for (_, identity), fields in sections.items():
        if sum(len(value) for value in fields.values()) > MAX_SECTION_CHARS:
            raise ValueError(f"前端详细设计章节超过上限：{identity}。")
    return sections


def render_design(sections: dict[tuple[str, str], dict[str, str]]) -> str:
    """按稳定的章节身份和字段顺序写出完整候选 Markdown。"""
    return render_sections(sections)


def _design_path(workspace: str | Path, *, pending: bool = False,
                 binding: dict | None = None, recovery_run: str | None = None) -> Path:
    """拒绝元数据目录或设计文件中的链接和目录重定向。"""
    root = Path(workspace).resolve(strict=True)
    relative = WORKSPACE_ARTIFACT_DIR / ("drafts/plans/frontend-design.pending.md" if pending else "plans/frontend-design.md")
    if pending:
        if binding is None:
            from app.workspace.task_documents import load_pending_build_task_plan

            plan = load_pending_build_task_plan({"workspace": str(root)})
            binding = (plan or {}).get("frontend_design_binding") or {}
        if binding.get("storage") == "content_addressed":
            digest = binding.get("digest")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("前端详细设计候选摘要无效。")
            relative = WORKSPACE_ARTIFACT_DIR / "drafts/plans/frontend-design" / f"{digest}.md"
        elif "storage" in binding:
            raise ValueError("前端详细设计候选存储方式无效。")
    if recovery_run is not None:
        relative = WORKSPACE_ARTIFACT_DIR / "runtime/planning-recovery" / f"frontend-design-{design_digest(recovery_run)}.md"
    target = root / relative
    if target.resolve() != target or any(path.is_symlink() for path in (target, *target.parents) if path.is_relative_to(root)):
        raise ValueError("前端详细设计路径包含链接或目录重定向。")
    return target


def read_design(workspace: str | Path, *, pending: bool = False,
                binding: dict | None = None, recovery_run: str | None = None) -> str | None:
    """有界读取设计字节，保留原始换行以复验摘要。"""
    path = _design_path(workspace, pending=pending, binding=binding, recovery_run=recovery_run)
    from app.agents.frontend.file_backend import file_revision, file_views_match

    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if not S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("前端详细设计必须是工作区内的普通文件。")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not file_views_match(before, opened):
            raise ValueError("前端详细设计在打开时发生变化。")
        raw = handle.read(MAX_DESIGN_BYTES + 1)
        if file_revision(opened) != file_revision(os.fstat(handle.fileno())):
            raise ValueError("前端详细设计在读取时发生变化。")
    if file_revision(before) != file_revision(path.lstat()) or path.resolve() != path:
        raise ValueError("前端详细设计在读取时发生变化。")
    if len(raw) > MAX_DESIGN_BYTES:
        raise ValueError("前端详细设计超过文档上限。")
    return raw.decode("utf-8")


def checked_pending_design(workspace: str | Path, binding: dict) -> str:
    """按草稿绑定校验候选，同时防止覆盖确认期间变化的正式设计。"""
    content = read_design(workspace, pending=True, binding=binding)
    formal = read_design(workspace)
    if (content is None or design_digest(content) != binding.get("digest")
            or (design_digest(formal) if formal is not None else None) not in {binding.get("base_digest"), binding.get("digest")}):
        raise ValueError("前端详细设计候选或正式基线已变化，请重新生成任务。")
    return content


def _replace(path: Path, content: str | None) -> None:
    """关闭临时文件后进行同目录原子替换，兼容 Windows 的共享限制。"""
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def replace_design_on_commit(workspace: str | Path, content: str, *, pending: bool = False):
    """与既有计划锁共同提交 Markdown 和计划，计划写入失败时恢复原文。"""
    path = _design_path(workspace, pending=pending)
    previous = read_design(workspace, pending=pending)
    if previous != content:
        _replace(path, content)
    try:
        yield
    except BaseException:
        if previous != content:
            _replace(path, previous)
        raise


def write_pending_design_candidate(workspace: str | Path, content: str, binding: dict) -> None:
    """先保存按内容寻址的候选，旧 Pending 仍指向自己的原文。"""
    if binding.get("storage") != "content_addressed" or design_digest(content) != binding.get("digest"):
        raise ValueError("前端设计候选必须使用已校验的内容摘要。")
    if read_design(workspace, pending=True, binding=binding) != content:
        _replace(_design_path(workspace, pending=True, binding=binding), content)


def remove_pending_design(workspace: str | Path, binding: dict | None) -> None:
    """仅清理当前草稿实际绑定的候选文档。"""
    if binding:
        content = read_design(workspace, pending=True, binding=binding)
        if content is not None and design_digest(content) == binding.get("digest"):
            _replace(_design_path(workspace, pending=True, binding=binding), None)


def write_recovery_design(workspace: str | Path, workflow_run_id: str, content: str | None) -> None:
    """保存本次 Workflow 可恢复的 Markdown 原文，不写可确认草稿。"""
    _replace(_design_path(workspace, recovery_run=workflow_run_id), content)

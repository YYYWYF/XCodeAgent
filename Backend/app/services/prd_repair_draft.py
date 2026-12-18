"""需求生成失败时保留当前修复进度，只在同一规划会话显式继续时交回。"""

from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
import json
import logging
from hashlib import sha256
from threading import Lock
from typing import Literal

from app.domain.execution_recovery import DurableExecutionRecord
from app.workspace.prd_documents import REJECTED_PRD, _replace, read_rejected_prd, validate_prd_paths

REJECTED_MESSAGE = f"需求文档解析失败，已保留原稿 {Path(REJECTED_PRD).name}。"


@dataclass
class RepairDraft:
    """保留原始证据和每轮已核对的候选，禁止把修复结果当成已确认文档。"""

    original: str
    candidate: str
    baseline: str
    feedback: str = ""
    strategy: Literal["segments", "regenerate", "repair", "section"] = "repair"
    inputs: str = ""
    progressed: bool = False
    exhausted: bool = False
    attempted: str = ""
    section: str = ""
    parts: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def _checkpoint(root: Path) -> Path:
    """一个应用只保存与当前失败原稿配套的记录，拒绝链接及 Windows 目录联接。"""
    path = root / "runtime" / "prd-repair.json"
    validate_prd_paths(root)
    if path.resolve() != root.parent.resolve() / path.relative_to(root.parent) or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("需求修复记录不在当前应用内。")
    return path


def _restore(root: Path, thread: str, run: str, text: str, baseline: str) -> RepairDraft | None:
    """仅还原同次失败的已核对副本和分段，文件被编辑或版本变化时不得复用。"""
    path = _checkpoint(root)
    if not path.is_file():
        return None
    record = json.loads(path.read_bytes())
    if (record.get("thread"), record.get("run")) != (thread, run):
        return None
    data = record["draft"]
    if (record["source"] != sha256(text.encode()).hexdigest() or data["baseline"] != baseline
            or record["digest"] != sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()):
        raise ValueError("需求修复稿或原有草稿已变化，请重新提交需求。")
    return RepairDraft(original=text, **data)


def clear_repair(root: Path, thread: str, run: str) -> None:
    """仅在同次恢复完成后清掉该次的临时记录，不触碰其它会话及失败原文。"""
    if not run:
        return
    try:
        with _lock:
            path = _checkpoint(root)
            if path.is_file():
                record = json.loads(path.read_bytes())
                if (record.get("thread"), record.get("run")) == (thread, run):
                    path.unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError):
        # 草稿已联合写入，清理临时文件失败不能把成功伪装成一次待重试的失败。
        logging.getLogger(__name__).warning("未能清理该次需求修复临时记录")


# 正常生成只使用节点内存。仅失败时短暂保留工作副本，不把全文放进工作流状态或发往前端。
_failed: OrderedDict[tuple[Path, str, str], RepairDraft] = OrderedDict()
_lock = Lock()


def remember_failed_draft(root: Path, thread: str, run: str, draft: RepairDraft) -> None:
    """按工作区、线程和运行隔离失败稿；限制进程内长期保留的文档数量。"""
    if thread and run:
        with _lock:
            # 关闭临时文件句柄后原子替换。运行信息独立存放，绝不成为可确认稿。
            data = asdict(draft)
            original = data.pop("original")
            payload = {"thread": thread, "run": run, "draft": data, "source": sha256(original.encode()).hexdigest(),
                       "digest": sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()}
            _replace(_checkpoint(root), json.dumps(payload, ensure_ascii=False).encode())
            _failed[root, thread, run] = draft
            while len(_failed) > 16:
                _failed.popitem(last=False)


def prepare_repair_retry(root: Path, thread: str, run: str, source: DurableExecutionRecord | None,
                         baseline: str) -> bool:
    """优先使用同次失败的内存稿。进程重启后，只取该次需求解析失败时保存的原稿。"""
    with _lock:
        draft = _failed.get((root, thread, run))
        if draft:
            # 在创建下一次运行之前拒绝过期修复，避免丢失原先的失败现场。
            if draft.baseline != baseline:
                raise ValueError("需求文档已更新，不能用上次失败的原稿覆盖。")
            return True
    # 检查点决定能否继续。进程重启时另行核对失败现场，不能复用其他运行的工作副本。
    if source and (source.run_id != run or source.thread_id != thread or not source.ended_at
                   or Path(source.workspace).resolve() != root.parent or source.execution_kind != "application_planning"
                   or source.current_node != "requirements"):
        return False
    checkpoint = _checkpoint(root)
    if checkpoint.is_file():
        record = json.loads(checkpoint.read_bytes())
        if (record.get("thread"), record.get("run")) == (thread, run):
            if source:
                raw = read_rejected_prd(root, source.started_at, source.ended_at)
            else:
                validate_prd_paths(root / "drafts")
                raw = (root / "drafts" / REJECTED_PRD).read_bytes().decode("utf-8")
            restored = _restore(root, thread, run, raw, baseline)
            if restored:
                with _lock:
                    _failed[root, thread, run] = restored
                return True
    if not source or not source.failure or not (source.failure.diagnostic_message or "").startswith(REJECTED_MESSAGE):
        return False
    text = read_rejected_prd(root, source.started_at, source.ended_at)
    detail = (source.failure.diagnostic_message or "").removeprefix(REJECTED_MESSAGE)
    draft = RepairDraft(text, text, baseline, detail[:800])
    if detail.startswith("重试将重新分段生成。"):
        draft.strategy = "segments"
    elif detail.startswith("重试将重新生成"):
        draft.strategy = "regenerate"
    with _lock:
        _failed[root, thread, run] = draft
    return True


def take_repair_draft(root: Path, state: dict, baseline: str) -> RepairDraft | None:
    """只消费当前继续运行指定的原稿，缺失时绝不悄悄发起整篇生成。"""
    retry = state.get("prd_repair_retry") or {}
    if not retry or retry.get("run") != state.get("active_run_id"):
        return None
    with _lock:
        key = root, state["active_thread_id"], retry["source"]
        draft = _failed.get(key)
        if not draft or draft.baseline != baseline:
            raise ValueError("需求修复稿或原有草稿已变化，未重新生成整篇文档。")
        return _failed.pop(key)

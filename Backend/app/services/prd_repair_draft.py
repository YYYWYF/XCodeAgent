"""需求生成失败时保留当前修复进度，只在同一规划会话显式继续时交回。"""

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from app.domain.execution_recovery import DurableExecutionRecord
from app.workspace.prd_documents import REJECTED_PRD, read_rejected_prd

REJECTED_MESSAGE = f"需求文档解析失败，已保留原稿 {Path(REJECTED_PRD).name}。"


@dataclass
class RepairDraft:
    """保留原始证据和每轮已核对的候选，禁止把修复结果当成已确认文档。"""

    original: str
    candidate: str
    baseline: str


# 正常生成只使用节点内存。仅失败时短暂保留工作副本，不把全文放进工作流状态或发往前端。
_failed: OrderedDict[tuple[Path, str, str], RepairDraft] = OrderedDict()
_lock = Lock()


def remember_failed_draft(root: Path, thread: str, run: str, draft: RepairDraft) -> None:
    """按工作区、线程和运行隔离失败稿；限制进程内长期保留的文档数量。"""
    if thread and run:
        with _lock:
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
    if (not source or source.run_id != run or source.thread_id != thread or not source.ended_at
            or Path(source.workspace).resolve() != root.parent or source.execution_kind != "application_planning"
            or source.current_node != "requirements" or not source.failure
            or not (source.failure.diagnostic_message or "").startswith(REJECTED_MESSAGE)):
        return False
    text = read_rejected_prd(root, source.started_at, source.ended_at)
    remember_failed_draft(root, thread, run, RepairDraft(text, text, baseline))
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

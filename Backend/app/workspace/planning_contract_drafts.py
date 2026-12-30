"""按应用规划线程暂存第三步的选源、第四步的契约预览和可继续的批次。"""

import json
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Iterator, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.planning_contract_questions import Review
from app.services.technical_planning_inputs import Resource
from app.workspace.planning_input_documents import LOCK, _json_bytes, _read_object
from app.workspace.prd_documents import _replace


# 与规划线程锁一致，单进程内跟踪实际仍在运行的同步调用。客户端断开不代表模型已经退出。
_ACTIVE: set[str] = set()


class DraftEntry(BaseModel):
    """记录一项结果。执行标识和业务依据仅供后端判断恢复资格。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["queued", "running", "interrupted", "matched", "ready", "question", "failed"]
    source: Resource | None = None
    contract: dict | None = None
    question: str = ""
    questionId: str = ""
    review: Review | None = None
    replaceSource: bool = False
    revisionBase: str = ""
    problemKind: Literal["unmatched", "gap", "clarify", "conflict", ""] = ""
    reason: str = ""
    matchId: str = ""
    sourceConfirmed: bool = False
    proposal: dict | None = None
    changes: list[dict] = Field(default_factory=list)
    revision: bool = False
    requirementAddition: str = Field(default="", max_length=1000)
    error: str = ""
    draftId: str = ""
    execution: str = ""
    purpose: str
    pages: list[dict]

    @model_validator(mode="after")
    def validate_result(self) -> "DraftEntry":
        """拒绝缺少预览依据的记录，损坏的工作区数据不能被误判为可确认。"""
        if self.review and self.status != "question":
            raise ValueError("未完成澄清的接口不能同时生成契约。")
        if self.status == "ready":
            if (not self.source or not self.draftId or not self.contract
                    or not isinstance(self.contract.get("group"), dict)
                    or not self.contract.get("markdown") or not self.contract.get("fingerprint")):
                raise ValueError("暂存契约不完整。")
        elif self.contract or self.draftId:
            raise ValueError("当前状态不能包含待确认的契约。")
        return self

    def question_key(self) -> str:
        """结构化问答沿用审阅轮次，纯文本追问使用独立的轮次标识。"""
        return self.review.id if self.review else self.questionId

    def view(self) -> dict:
        """返回界面所需字段，省去内部执行标识、重复的用途和空引用。"""
        view = self.model_dump(exclude={"purpose", "pages", "execution", "revisionBase"}, exclude_defaults=True)
        if self.status == "question":
            view["questionId"] = self.question_key()
        if self.review:
            view["review"] = self.review.model_dump(exclude={"stamp", "history", "inferred"})
        if self.execution:
            view["status"] = "running"
        return view


class DraftBatch(BaseModel):
    """同一线程只调度当前批次，其他已生成的结果可继续审阅。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    project: str
    batchId: str = ""
    mode: Literal["generate", "match"] = "generate"
    order: list[str] = Field(default_factory=list, max_length=160)
    entries: dict[str, DraftEntry] = Field(default_factory=dict, max_length=160)

    def view(self, target: str | None = None) -> dict:
        """首次恢复返回完整记录，循环处理时只返回当前项增量。"""
        entries = self.entries if target is None else {target: self.entries[target]}
        return {"batchId": self.batchId, "mode": self.mode, "order": self.order,
                "entries": {name: row.view() for name, row in entries.items()}}

    def remove(self, targets: set[str]) -> None:
        """已确认项只保留队列里的名称，部分确认不改变本批已处理数量。"""
        for name in targets:
            self.entries.pop(name, None)

    def reconcile(self, inputs: dict) -> None:
        """依据当前清单恢复结果。已落盘的确认优先，失效结果不得继续提交。"""
        contexts = item_contexts(inputs)
        confirmed = set(inputs.get("contracts", {}))
        self.remove({name for name, row in self.entries.items()
                     if name not in contexts or row.revision != (name in confirmed)})
        self.order = [name for name in dict.fromkeys(self.order) if name in self.entries or name in confirmed]
        # 有已确认基线的接口也可能正在推荐修订来源，只有当前草稿已经清理才算结束。
        if not self.order or all(name in confirmed and name not in self.entries for name in self.order):
            self.order = []
            self.batchId = ""
        for name, entry in self.entries.items():
            if entry.execution not in _ACTIVE:
                # 首次生成被中断时需要续跑。手动修订只登记执行标识，异常退出后仍能看到上一版。
                if entry.status == "running":
                    entry.status = "interrupted"
                entry.execution = ""
            if (entry.purpose, entry.pages) != contexts[name]:
                purpose, pages = contexts[name]
                self.entries[name] = DraftEntry(
                    status="question", questionId=uuid4().hex, source=entry.source, purpose=purpose, pages=pages, revision=entry.revision,
                    question="接口需求或所属页面已变化，请核对来源并重新生成。",
                )


def revision_base(state: dict, name: str) -> str:
    """记录本次修订的正式来源、正文及业务需求，防止旧草稿覆盖后续修订。"""
    from app.agents.main.planning_requirement_contract import requirement_context

    data = state["technical_planning_inputs"]
    items = [item for item in data["items"] if item["name"] == name]
    sources = [ref for item, ref in zip(data["items"], data.get("sources", [])) if item["name"] == name]
    baseline = [sources, data.get("contracts", {}).get(name), requirement_context(state, items)]
    return sha256(json.dumps(baseline, sort_keys=True).encode()).hexdigest()


def item_contexts(inputs: dict) -> dict[str, tuple[str, list[dict]]]:
    """按接口名归并跨页场景，保留影响契约和指纹的首屏、触发条件及操作绑定。"""
    result: dict[str, tuple[str, list[dict]]] = {}
    for item in inputs.get("items", []):
        _, pages = result.setdefault(item["name"], (item["purpose"], []))
        pages.append({key: value for key, value in item.items() if key not in {"name", "purpose"}})
    return result


def _path(workspace: str) -> Path:
    """固定在工作区缓存目录，拒绝软链接、Windows 目录联接及非普通文件。"""
    path = Path(workspace).resolve(strict=True)
    for part in (*WORKSPACE_ARTIFACT_DIR.parts, "cache", "planning-contract-drafts.json"):
        path = path / part
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("技术规划缓存不能使用链接。")
    if path.exists() and not path.is_file():
        raise ValueError("技术规划缓存不是普通文件。")
    return path


@contextmanager
def batch_store(state: dict, *, write: bool = False, inputs: dict | None = None) -> Iterator[DraftBatch]:
    """在同一把工作区锁内读改写，按线程隔离。模型调用不持有文件锁。"""
    thread = state.get("active_thread_id")
    project = state.get("project_id") or ""
    if not thread:
        raise ValueError("缺少当前规划线程，无法恢复契约预览。")
    # 两个步骤各自保存顺序和结果，返回选源时不能替换暂停中的契约批次。
    mode = state.get("planning_batch_mode", "generate")
    thread = json.dumps([thread, mode], ensure_ascii=False)
    with LOCK:
        path = _path(state["workspace"])
        records = _read_object(path) if path.is_file() else {}
        try:
            batch = DraftBatch.model_validate(records[thread]) if thread in records else DraftBatch(project=project, mode=mode)
        except ValidationError:
            raise ValueError("契约暂存记录已损坏，无法恢复本批次。") from None
        if batch.project != project or batch.mode != mode:
            raise ValueError("契约暂存记录不属于当前应用。")
        batch.reconcile(state["technical_planning_inputs"] if inputs is None else inputs)
        yield batch
        if write:
            if batch.entries:
                records[thread] = batch.model_dump(exclude_defaults=True)
            else:
                records.pop(thread, None)
            if records:
                _replace(path, _json_bytes(records))
            else:
                path.unlink(missing_ok=True)


@contextmanager
def execution_id() -> Iterator[str]:
    """登记同步工作线程的真实生命周期，进程重启后磁盘上遗留的运行项可安全重试。"""
    token = uuid4().hex
    with LOCK:
        _ACTIVE.add(token)
    try:
        yield token
    finally:
        with LOCK:
            _ACTIVE.discard(token)


def read_selections(state: dict, requested: dict[str, str]) -> dict[str, dict]:
    """一次只读核对整组用户审阅过的草稿，不能凭接口名称确认其他版本。"""
    selected = {}
    with batch_store(state) as batch:
        for name, draft_id in requested.items():
            row = batch.entries.get(name)
            if (not row or row.execution or row.status != "ready" or not row.contract or not row.source
                    or not draft_id or row.draftId != draft_id):
                raise ValueError(f"「{name}」契约版本已变化或无法保存，请刷新进度后重试。")
            if row.revisionBase and row.revisionBase != revision_base(state, name):
                raise ValueError(f"「{name}」的需求、原契约或来源已变化，请重新生成。")
            selected[name] = {"source": row.source.model_dump(), "contract": row.contract}
            if row.replaceSource:
                if not row.revision or not row.revisionBase:
                    raise ValueError("更换数据来源后的契约缺少修订依据。")
                selected[name]["replaceSource"] = True
    return selected


def clear_confirmed(state: dict, targets: set[str]) -> None:
    """仅在确认文件提交成功后清理本次选中的记录。"""
    if state.get("active_thread_id") and _path(state["workspace"]).is_file():
        with batch_store(state, write=True) as batch:
            batch.remove(targets)


def reconcile_drafts(state: dict, inputs: dict) -> None:
    """上游清单实际变更后立即同步，避免下次新增同名接口时捡回旧草稿。"""
    if state.get("active_thread_id") and _path(state["workspace"]).is_file():
        for mode in ("generate", "match"):
            with batch_store({**state, "planning_batch_mode": mode}, write=True, inputs=inputs):
                pass

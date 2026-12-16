"""首版自动修复的临时进展、重复方案交接和 Agent 循环检测，不改变磁盘原稿或用户修订。"""

from collections import Counter
import re
from typing import TYPE_CHECKING

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage

from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import RevisionOperationBatch, TechnicalPlanChangeSet

if TYPE_CHECKING:
    from app.agents.main.technical_plan_revision_tools import TechnicalPlanRevisionSession


def _issues(errors: list[str]) -> Counter[str]:
    """插入章节可令后续行号移动，同一原因仍按出现次数比较。"""
    return Counter(re.sub(r"第 [0-9、]+ 行", "原文行", error) for error in errors)


def repeated_proposal(failures: list[dict]) -> bool:
    """相邻两次提交同一批操作且诊断不变时，提前交给可重拟方案的 Agent。"""
    if len(failures) < 2:
        return False
    previous, last = failures[-2:]
    return last["operations"] == previous["operations"] and _issues(last["errors"]) == _issues(previous["errors"])


class GenerationRepairGuard(AgentMiddleware):
    """按完整工具轮观察首版纠错，避免将同批工具调用或首次补读计为多次失败。"""

    def __init__(self, session: "TechnicalPlanRevisionSession"):
        """保留本轮会话的诊断历史，用户重试时重新计数。"""
        self.session = session
        self.reads: set[tuple[str, str]] = set()
        self.best: Counter[str] | None = None
        self.explored = False
        self.stalled = 0

    def _observe(self) -> None:
        """只用已消除且未引入新问题的诊断重置进度，避免换个错法或换路径一直续期。"""
        state = _issues(self.session.errors)
        paths = {(source, path) for source, path, _ in self.session.seen_reads}
        if self.best is None or state < self.best:
            self.best = state
            self.stalled = 0
            self.explored = False
            self.reads.update(paths)
            return

        # 新方案可能暴露下一层错误，每个进度阶段允许探索一次，但不清零之前的失败。
        # 原文已完整提供，最多给三个不同位置的首次补读留出空间，同路径换内容不再豁免。
        useful_read = state == self.best and len(self.reads) < 3 and paths - self.reads
        if state != self.best and not self.explored:
            self.explored = True
        elif not useful_read:
            self.stalled += 1
        self.reads.update(paths)

    def wrap_model_call(self, request, handler):
        """按完整工具轮核对进展，提示换方案后仍无进展就停止。"""
        session = self.session
        self._observe()
        if self.stalled >= 3:
            reason = "；".join(session.errors) or "已校验通过但未完成证据核对"
            raise ValueError(f"技术规划纠错连续 3 轮没有进展，已提前停止。当前诊断：{reason}")
        if self.stalled:
            hint = ("校验已经通过，请立即用 finish_revision 核对真实章节并结束。" if session.validated else
                    "当前诊断反复出现。请换一种修法，用 submit_operations 从初始原稿重提完整局部操作，保留已修正内容。")
            request = request.override(system_message=SystemMessage(content=request.system_message.content + "\n" + hint))
        return handler(request)


class GenerationRepairProgress:
    """保留已经减少独立诊断且没有引入新问题的完整操作前缀。"""

    def __init__(self, document: dict, diagnostics: tuple[str, ...]):
        """绑定不可变的最初原稿以及当前展示给模型的工作副本。"""
        self.document = document
        self.remaining = list(diagnostics)
        self.accepted: TechnicalPlanChangeSet | None = None

    def combine(self, changeset: TechnicalPlanChangeSet, request: str) -> TechnicalPlanChangeSet:
        """先核对工作副本身份，再合并为可从最初原稿独立回放的有序操作。"""
        intent = changeset.intents[0]
        if changeset.base_sha256 != application_planning_sha256(self.document) or intent.source_text != request:
            raise ValueError("技术规划原稿或请求已变化，请根据最新原稿修改。")
        if self.accepted is None:
            return changeset
        return RevisionOperationBatch(
            schemaVersion=1, baseSha256=self.accepted.base_sha256,
            operations=[*self.accepted.intents[0].operations, *intent.operations],
        ).bind_request(request)

    def retain(self, changeset: TechnicalPlanChangeSet, patched: dict, errors: list[str]) -> None:
        """只推进严格缩小的诊断集合，执行失败、等量替换错误和丢失绑定均不推进。"""
        if errors and _issues(errors) < _issues(self.remaining):
            self.accepted = changeset
            self.document = patched
            self.remaining = list(errors)

"""一次前端 Build Agent 调用独享的任务或步骤授权。"""

import asyncio
from contextlib import contextmanager
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from threading import RLock
from typing import Any

from langchain_core.tools import tool

from app.agents.frontend.capabilities import require_tool

from app.agents.frontend.read_ledger import FrontendReadLedger
from app.agents.frontend.request_history import FrontendRequestHistory
from app.agents.frontend.retry_guard import FrontendRetryGuard
from app.agents.frontend.step_checks import FrontendStepChecks
from app.agents.frontend.task_packet import API, PAGE, SERVICE, SHARED, virtual_file
from app.observability.build_instrumentation import record_frontend_fact
from app.services.agent_memory_runtime import AGENT_MEMORY_VIRTUAL_PATH
from app.services.builtin_skills import BUILTIN_SKILLS_VIRTUAL_ROOT, FRONTEND_ENGINEERING_SKILL_NAME
from app.services.build_result_coordinator import task_report_condition_error
from app.services.user_skill_runtime import USER_SKILLS_VIRTUAL_ROOT
from app.services.run_workers import current_run_id
from app.workspace.virtual_paths import is_host_workspace_virtual_path

_CONTROL = {"advance_frontend_step", "complete_frontend_task"}
_OPERATIONS = {"read_file": "read", "write_file": "write", "edit_file": "write",
               "delete_file": "delete", "grep": "search"}
_SKILL_ROOTS = (BUILTIN_SKILLS_VIRTUAL_ROOT, USER_SKILLS_VIRTUAL_ROOT)
FRONTEND_ENGINEERING_DOC = f"{BUILTIN_SKILLS_VIRTUAL_ROOT}{FRONTEND_ENGINEERING_SKILL_NAME}/SKILL.md"
FRONTEND_TEMPLATE_AGENTS_DOC = "/frontend/AGENTS.md"
FRONTEND_CORE_DOCS = frozenset({FRONTEND_ENGINEERING_DOC, FRONTEND_TEMPLATE_AGENTS_DOC})


def scoped_physical_path(root: Path, path: str) -> Path:
    """校验虚拟路径映射、目录链接和普通文件身份，允许尚未创建的目标。"""
    if is_host_workspace_virtual_path(root, path):
        raise ValueError("不能使用宿主工作区绝对路径")
    current = root
    parts = path[1:].split("/")
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if index < len(parts) - 1:
            is_junction = getattr(current, "is_junction", None)
            if S_ISDIR(info.st_mode) and not (is_junction and is_junction()):
                continue
        elif S_ISREG(info.st_mode) and info.st_nlink == 1:
            continue
        raise ValueError("目标必须是工作区内无链接的普通文件")
    if current.resolve() != current:
        raise ValueError("目标路径映射与授权路径不一致")
    return current


class FrontendTaskExecutionScope:
    """持有任务顺序、有限步骤、文件授权以及本轮访问记录。"""

    def __init__(self, workspace: str, packets: list[dict],
                 trace: Callable[..., None] | None = None):
        """绑定工作区、已编译任务与可选追踪。"""
        self.root = Path(workspace).resolve(strict=True)
        if any(packet["kind"] in {API, SHARED} for packet in packets) and len(packets) != 1:
            raise ValueError("轻量模块必须使用独立任务作用域")
        self.packets = packets
        self.trace = trace
        self.index = 0
        self.step = 0
        self.outcomes: dict[str, str] = {}
        self.completed_reports: dict[str, dict] = {}
        self.evidence: dict[str, list[str | dict]] = {}
        self.task_level = len(packets) == 1 and packets[0]["kind"] in {API, SHARED}
        self.active = False
        self.run_id = current_run_id() or None
        self.reads = FrontendReadLedger()
        self.request_history = FrontendRequestHistory(self)
        self.core_docs_read: set[tuple[str, str]] = set()
        self.page_prompt_cache: tuple[tuple[str, bool], str] | None = None
        self.core_document_views = {}
        self.core_docs_body: dict[str, tuple[tuple, str, str]] = {}
        self.model_retry_advice: dict[str, str] = {}
        self.retry = FrontendRetryGuard(self)
        self.revisions: dict[tuple[int, str], deque] = {}
        self.revert_warned: set[tuple[int, str]] = set()
        self.mutation_notice: dict | None = None
        self.api_creation: dict[str, str] | None = None
        self.api_recovery_digest: str | None = None
        self.graph_queries: set[str] = set()
        self.lock = RLock()
        self.async_lock = asyncio.Lock()
        self.checks = FrontendStepChecks(self)

    @property
    def current(self) -> dict | None:
        """返回活动任务，任务之间无活动授权。"""
        return self.packets[self.index] if self.step or self.active else None

    @contextmanager
    def task_context(self):
        """首次调用模型前激活 API 授权，任何退出路径均撤销并释放执行缓存。"""
        if self.active or self.step:
            raise ValueError("前端任务上下文不可重复激活")
        self.active = self.task_level
        try:
            yield self
        finally:
            self.active = False
            self.step = 0
            self.checks.clear()
            self.reads.clear()
            self.request_history.clear()
            self.core_docs_read.clear()
            self.core_docs_body.clear()
            self.page_prompt_cache = None
            self.core_document_views.clear()
            self.model_retry_advice.clear()
            self.graph_queries.clear()
            self.revisions.clear()
            self.revert_warned.clear()
            self.mutation_notice = None

    def record(self, event: str, *, observation=None, **fields: Any) -> None:
        """追踪步骤身份与权限决策，避免记录源码和模型提交的证据正文。"""
        active = self.current or (self.packets[self.index] if self.index < len(self.packets) else {})
        step_id = f"step_{self.step}" if self.step else None
        record_frontend_fact(event, {"task_id": active.get("id"), "step_id": step_id,
                                     "task_kind": active.get("kind")},
                             {**fields, **observation} if observation else fields)
        if self.trace:
            try:
                self.trace(event, run_id=self.run_id, task_id=active.get("id"), unit_id=active.get("unit_id"),
                           task_kind=active.get("kind"), step_id=f"step_{self.step}" if self.step else None,
                           **fields)
            except Exception:
                pass  # 观测失败不能改变执行结果。

    def note_mutation(self, path: str, before: str | None, after: str) -> None:
        """记录当前步骤有界版本序列，只对真实回退发送一次提示。"""
        key = (self.step, path)
        changed = before != after
        history = self.revisions.setdefault(key, deque(maxlen=3))
        reverted = False
        repeated = changed and len(history) > 1 and history[-1] == before
        if changed:
            self.reads.invalidate(path)
            if not history or history[-1] != before:
                history.clear()
                history.append(before)
            history.append(after)
            reverted = len(history) == 3 and history[0] == history[2]
        warning = reverted and key not in self.revert_warned
        if warning:
            self.revert_warned.add(key)
        self.mutation_notice = {"changed": changed, "no_change": not changed,
                                "revert_detected": reverted, "warn_revert": warning,
                                "content_sha256": after}
        self.record("frontend_file_mutation", virtual_path=path,
                    observation={"frontend_step_repeated_edit_count": int(repeated)},
                    frontend_step_edit_count=int(changed),
                    frontend_step_no_change_edit_count=int(not changed),
                    frontend_step_revert_count=int(reverted))

    def activate_next_page(self) -> None:
        """在工具批次结束后的模型边界，激活尚未启动的下一项页面任务。"""
        with self.lock:
            self.retry.check()
            if self.task_level or self.step != 0 or self.active or self.index >= len(self.packets):
                return
            task = self.packets[self.index]
            if task["kind"] != PAGE:
                return
            self.step = 1
            self.evidence[task["id"]] = []
            self.reads.clear()
            self.graph_queries.clear()
            self.record(
                "frontend_step_transition", step_transition="begin_frontend_task", previous_step=0,
                from_step=0, to_step=1, source="platform", reason=None, evidence_ids=[],
            )

    def transition(self, name: str, arguments: dict) -> dict:
        """接受当前页面相邻推进和第四步结果，仅由平台决定是否退回第三步。"""
        with self.lock:
            self.retry.check()
            task_id = arguments.get("task_id")
            if self.index >= len(self.packets) or task_id != self.packets[self.index]["id"]:
                raise ValueError("任务 ID 与当前派发顺序不匹配")
            if self.task_level:
                raise ValueError("当前任务的步骤推进来源未获授权")
            previous = self.step
            findings = []
            if name == "advance_frontend_step" and 1 <= previous < 4:
                evidence = arguments.get("completion_evidence")
                if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 1000:
                    raise ValueError("请提供 1 至 1000 字的步骤记录")
                if self.current["kind"] == PAGE and previous in {2, 3}:
                    findings = self.checks.run(structure_only=previous == 2)
                    failed = [item for item in findings if item["status"] == "failed"
                              and item["rule_id"] == "FE-PAGE-STRUCTURE"]
                    if failed and not arguments.get("defer_to_repair"):
                        return {"step": f"step_{previous}", "acceptance_failures": failed[:10]}
                self.evidence[task_id].append(evidence)
                self.checks.repair_findings = []
                self.step += 1
            elif name == "complete_frontend_task" and previous == 4:
                for field in ("status", "summary", "failure_category", "failure_reason"):
                    if field in arguments and not isinstance(arguments[field], str):
                        raise ValueError(f"{field} 必须是文本")
                error = task_report_condition_error(arguments)
                if error:
                    raise ValueError(error)
                status = arguments["status"].strip()
                change = arguments.get("change_request")
                if change is not None:
                    descriptions = change.values() if isinstance(change, dict) else (change,)
                    if not any(isinstance(value, str) and value.strip() for value in descriptions):
                        raise ValueError("change_request 必须包含所需调整的具体说明。")
                if self.current["kind"] == PAGE:
                    findings = [*self.checks.final(), *self.checks.design_findings()]
                    failed = [item for item in findings if item["status"] == "failed"
                              and item["rule_id"] in {"FE-PAGE-STRUCTURE", "FE-DESIGN-CONSISTENCY"}]
                    if correction := self.checks.reopen(arguments, failed):
                        return correction
                    if failed and not change:
                        # 用实际检查证据交给修复规划，避免把额度耗尽误判为控制工具故障。
                        status = "failed"
                        reason = "；".join(f"{item['rule_id']} {item['message']}" for item in failed[:10])
                        detail = arguments.get("failure_reason") or ""
                        arguments = {**arguments, "status": status, "summary": "页面验收未通过",
                                     "failure_category": "acceptance_verification_failed",
                                     "failure_reason": f"{reason}。{detail}".strip()}
                self.completed_reports[task_id] = {
                    key: value.strip() if isinstance(value, str) else deepcopy(value)
                    for key, value in arguments.items()
                }
                self.outcomes[task_id] = status
            else:
                raise ValueError("当前步骤不允许该状态切换")
            self.record(
                "frontend_step_transition", step_transition=name, previous_step=previous,
                from_step=previous, to_step=self.step if name != "complete_frontend_task" else 0,
                source="agent", reason=None, evidence_ids=[],
            )
            # 保留 AST 的真实发现，告警不要求 Agent 自报失败。
            warnings = [item for item in findings if item["status"] in {"failed", "not_evaluable"}
                        and not (item["rule_id"] == "FE-PAGE-STRUCTURE" and item["status"] == "failed")]
            warning_result = {"ast_warnings": warnings[:10]} if warnings else {}
            if name == "complete_frontend_task":
                self.step = 0
                self.checks.clear()
                self.reads.clear()
                self.graph_queries.clear()
                self.revisions.clear()
                self.revert_warned.clear()
                self.mutation_notice = None
                self.index += 1
                return {"task_id": task_id, "status": status, **warning_result}
            return {"step": f"step_{self.step}", "readable_files": sorted(self.readable()),
                    "writable_files": sorted(self.writable()),
                    **warning_result}

    def readable(self) -> set[str]:
        """从当前任务精确目标及既有依赖授权计算读取范围，页面继续受步骤限制。"""
        task = self.current
        if task is None:
            return set()
        readable = set(task["target_files"])
        contract = task["implementation_contract"]
        readable.update(contract.get("design_read_paths", ()))
        if task["kind"] == SHARED and self.task_level:
            readable.update(module["path"] for module in contract["api_dependencies"])
        if task["kind"] == API and self.task_level:
            readable.add(SERVICE)
        if task["kind"] == PAGE:
            if self.step in {1, 2} and contract.get("confirmed_design"):
                readable.add(contract["confirmed_design"])
            if self.step in {1, 3, 4}:
                readable.update(module["path"] for module in contract["api_dependencies"])
            if self.step in {1, 3}:
                readable.update(contract.get("type_and_constant_files", []))
                readable.update(contract.get("template_read_dependencies", []))
        return readable

    def writable(self) -> dict[str, str]:
        """API 按任务声明开放操作，页面仅在实现和定向修正步骤开放。"""
        if self.current is None or (not self.task_level and self.step not in {2, 3}):
            return {}
        return {item["path"]: item["operation"] for item in self.current["change_scope"]
                if item["operation"] != "read"}

    def physical_path(self, path: str) -> Path:
        """按当前工作区根解析已通过虚拟路径检查的文件。"""
        return scoped_physical_path(self.root, path)

    def authorize(self, name: str, raw_path: Any, *, restore_core: bool = False) -> tuple[str, Path | None]:
        """在工具执行前校验精确路径和操作；默认拒绝未登记的工具。"""
        self.retry.check()
        if self.current is None:
            raise ValueError("没有活动的前端任务上下文")
        require_tool(self, name)
        if name not in _OPERATIONS:
            raise ValueError("此工具在前端 Build 中不可用，请使用精确文件路径")
        if not isinstance(raw_path, str) or not raw_path.startswith("/"):
            raise ValueError("工具只接受工作区虚拟绝对文件路径")
        path = virtual_file(raw_path)
        if path not in FRONTEND_CORE_DOCS and path.casefold() in {doc.casefold() for doc in FRONTEND_CORE_DOCS}:
            raise ValueError("核心文档必须使用精确虚拟路径及大小写")
        if path in FRONTEND_CORE_DOCS:
            if name != "read_file":
                raise ValueError("核心文档仅允许 read_file 精确只读")
            delivered = (self.current["id"], path) in self.core_docs_read
            restoring = restore_core and delivered
            if delivered and not restoring:
                raise ValueError("本任务已读取该规范，请复用已读取内容")
            if not self.task_level and self.step != 1 and not restoring:
                raise ValueError("页面核心文档仅允许在 Step 1 读取")
            return path, (self.physical_path(path) if path == FRONTEND_TEMPLATE_AGENTS_DOC else None)
        scope_label = "任务" if self.task_level else "步骤"
        if name == "read_file" and self.step < 4 and (
            path == AGENT_MEMORY_VIRTUAL_PATH or path.startswith(_SKILL_ROOTS)
        ):
            return path, None
        if name in {"read_file", "grep"}:
            if path not in self.readable() or (name == "grep" and not path.startswith("/frontend/")):
                raise ValueError(f"文件不在当前{scope_label}的读取范围")
        else:
            operation = self.writable().get(path)
            if (operation != "delete" if name == "delete_file" else
                operation not in {"add", "modify", "write"}):
                raise ValueError(f"文件操作未获当前{scope_label}授权")
        physical = self.physical_path(path)
        if name == "write_file" and physical.exists() and self.current["kind"] in {API, SHARED}:
            raise ValueError("已有模块必须使用 edit_file 增量修改")
        return path, physical

    def control_tools(self) -> list:
        """提供步骤推进和正式完成工具，启动由模型边界负责。"""
        if self.task_level:
            return []

        @tool
        def advance_frontend_step(task_id: str, completion_evidence: str, defer_to_repair: bool = False) -> dict:
            """进入下一步；验收失败时原地修正，无法修正可标记交给 Repair。"""
            return self.transition("advance_frontend_step", {
                "task_id": task_id, "completion_evidence": completion_evidence,
                "defer_to_repair": defer_to_repair,
            })

        @tool
        def complete_frontend_task(
            task_id: str, status: str, summary: str, failure_category: str | None = None,
            failure_reason: str | None = None, change_request: dict[str, Any] | str | None = None,
        ) -> dict:
            """提交第四步结果。失败必须提供分类和原因，契约或计划冲突还须说明具体变更。"""
            fields = {"task_id": task_id, "status": status, "summary": summary,
                      "failure_category": failure_category, "failure_reason": failure_reason,
                      "change_request": change_request}
            return self.transition("complete_frontend_task", {
                key: value for key, value in fields.items() if value is not None
            })

        return [advance_frontend_step, complete_frontend_task]

    def code_graph_tool(self):
        """提供按 API 任务范围或页面 Step 1 范围构建符号视图的工具。"""
        from app.agents.frontend.scoped_code_graph import create_scoped_code_graph_tool

        return create_scoped_code_graph_tool(self)

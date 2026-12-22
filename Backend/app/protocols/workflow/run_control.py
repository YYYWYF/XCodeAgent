"""管理当前进程内活跃主工作流的注册与取消。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from threading import Lock
from typing import Any, AsyncIterator, Iterator, Literal, NoReturn

from ag_ui.core import (
    CustomEvent,
    RunFinishedEvent,
    RunErrorEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    StateSnapshotEvent,
)
from ag_ui.encoder import EventEncoder

from app.error_reporting.design import capture_identity, report
from app.persistence.execution_recovery import get_execution
from app.services.preview_runtime_guard import maintenance_lock, require_no_maintenance

from app.services.application_lifecycle import (
    ApplicationLifecycleConflictError,
    application_lifecycle_payload,
    end_workbench_execution,
    load_application_lifecycle,
    stop_workbench_execution,
)
from app.services.build_task_plan_lifecycle import (
    AbandonPendingResult,
    abandon_pending_build_task_plan,
)
from app.services.planning_refresh_recovery import resolve_planning_refresh_state
from app.services.workspace_process_registry import workspace_process_registry
from app.services.run_workers import active_worker_runs, wait_run_workers
from app.workspace.task_documents import build_task_plan_lifecycle_lock

WorkflowCancellationStatus = Literal[
    "cancelled",
    "pending_confirmation",
    "not_running",
    "cancel_timeout",
]
PlanControlTargetStatus = Literal[
    "active",
    "already_ended",
    "stale_target",
    "ownership_conflict",
    "unresolved",
]
PlanControlErrorStatus = Literal[
    "invalid_request",
    "stale_target",
    "ownership_conflict",
    "failed",
]


class PlanControlError(RuntimeError):
    """表示计划控制请求在 Backend 权威边界上被拒绝。"""

    def __init__(
        self,
        *,
        status: PlanControlErrorStatus,
        code: str,
        message: str,
    ) -> None:
        """保存稳定错误码和可安全展示的业务信息。"""

        self.status = status
        self.code = code
        super().__init__(message)


class WorkflowRunAlreadyActiveError(RuntimeError):
    """表示同一 Backend 进程内已有相同 runId 的活跃 owner。"""

    code = "WORKFLOW_RUN_ALREADY_ACTIVE"

    def __init__(self, run_id: str) -> None:
        """记录冲突 runId，并生成稳定的诊断信息。"""

        self.run_id = run_id
        super().__init__(f"Workflow run is already active: runId={run_id}")


class WorkflowRunRegistry:
    """当前进程内正在流式运行的主工作流任务注册表。

    该实现专门匹配单进程桌面后端；如果改为多 Worker 部署，必须替换成
    跨进程共享的取消协调机制。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._tasks: dict[str, tuple[str, asyncio.Task[Any]]] = {}
        self._run_threads: dict[str, str] = {}
        self._deleting_threads: set[tuple[str, str]] = set()
        self._deleting_workspaces: set[str] = set()
        self._deleting_application_ids: dict[str, str] = {}

    def register(
        self,
        run_id: str,
        task: asyncio.Task[Any],
        *,
        workspace: str | None = None,
        maintenance_thread_id: str = "",
        thread_id: str = "",
    ) -> None:
        """按规范工作区登记运行，并拒绝删除栅栏之后启动的新任务。"""

        workspace_key = _workspace_key(workspace)
        with maintenance_lock, self._lock:
            if workspace_key:
                require_no_maintenance(workspace_key, maintenance_thread_id)
            if workspace_key and workspace_key in self._deleting_workspaces:
                raise RuntimeError("当前应用正在删除，不能启动新的运行。")
            if (workspace_key, thread_id) in self._deleting_threads:
                raise RuntimeError("当前会话正在删除，不能启动新的运行。")
            if run_id in active_worker_runs():
                raise WorkflowRunAlreadyActiveError(run_id)
            existing = self._tasks.get(run_id)
            if existing is not None:
                _existing_workspace, existing_task = existing
                if not existing_task.done():
                    raise WorkflowRunAlreadyActiveError(run_id)
                # 已结束但尚未进入 finally 清理的登记只属于内存垃圾，允许替换。
                self._tasks.pop(run_id, None)
            self._tasks[run_id] = (workspace_key, task)
            self._run_threads[run_id] = thread_id
            workspace_process_registry.allow_run(run_id)

    def workspace_active_runs(self, workspace: str) -> list[str]:
        """返回真实在运行的任务，供维护入口原子检查。"""
        key = _workspace_key(workspace)
        with self._lock:
            return list({run_id for run_id, (root, task) in self._tasks.items() if root == key and not task.done()} | active_worker_runs(key))

    def unregister(self, run_id: str, task: asyncio.Task[Any] | None = None) -> None:
        """仅移除仍指向同一 asyncio task 的运行登记。"""

        with self._lock:
            current = self._tasks.get(run_id)
            if current is not None and (task is None or current[1] is task):
                self._tasks.pop(run_id, None)
                self._run_threads.pop(run_id, None)

    def begin_thread_deletion(self, workspace: str, thread_id: str) -> None:
        """阻止目标会话线程再启动运行，直到删除完成或失败回滚。"""

        with self._lock:
            self._deleting_threads.add((_workspace_key(workspace), thread_id))

    def end_thread_deletion(self, workspace: str, thread_id: str) -> None:
        """删除准备失败时解除目标会话线程的运行栅栏。"""

        with self._lock:
            self._deleting_threads.discard((_workspace_key(workspace), thread_id))

    async def cancel_thread(
        self, workspace: str, thread_id: str, *,
        run_ids: tuple[str, ...] = (), timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """等待目标会话的协程、同步线程和命令退出，不影响其它会话。"""

        workspace_key = _workspace_key(workspace)
        current_task = asyncio.current_task()
        with self._lock:
            registered = {
                run_id
                for run_id, (root, task) in self._tasks.items()
                if root == workspace_key
                and self._run_threads.get(run_id) == thread_id
                and task is not current_task
            }
        # lifecycle 仍持有的 Run 必须参与等待，即使外层协程已经注销或只剩后台线程。
        requested = sorted(registered | set(run_ids))
        outcomes = await asyncio.gather(*(
            self.cancel_and_wait(
                run_id, workspace=workspace, ending=True, timeout_seconds=timeout_seconds,
            ) for run_id in requested
        ))
        remaining = [run_id for run_id, status in zip(requested, outcomes)
                     if status not in {"cancelled", "not_running"}]
        remaining_processes = [pid for run_id in requested
                               for pid in workspace_process_registry.active_run_processes(run_id)]
        return {
            "requestedRunIds": requested,
            "remainingRunIds": remaining,
            "remainingProcessIds": remaining_processes,
        }

    def cancel(self, run_id: str) -> bool:
        """向指定运行发出 asyncio 取消请求。"""

        with self._lock:
            entry = self._tasks.get(run_id)
        task = entry[1] if entry is not None else None
        if task and not task.done():
            workspace_process_registry.cancel_run(run_id)
        return bool(task and not task.done() and task.cancel())

    async def cancel_and_wait(
        self,
        run_id: str,
        *,
        timeout_seconds: float = 30.0,
        workspace: str | None = None,
        ending: bool = False,
    ) -> WorkflowCancellationStatus:
        """取消指定运行并等待终态；已提交 Pending 时让正常确认生命周期胜出。"""

        with self._lock:
            entry = self._tasks.get(run_id)
        requested_workspace = _workspace_key(workspace)
        if requested_workspace and (
            (entry is not None and entry[0] != requested_workspace)
            or (run_id in active_worker_runs() and run_id not in active_worker_runs(requested_workspace))
        ):
            # 相同 ID 的其它工作区不能被克隆项目里的旧执行登记取消。
            return "cancel_timeout"
        task = entry[1] if entry is not None else None
        workspace_key = (
            entry[0]
            if entry is not None and entry[0]
            else _workspace_key(workspace)
        )
        if not ending and _pending_confirmation_for_run(workspace_key, run_id) is not None:
            return "pending_confirmation"
        had_work = (task is not None and not task.done()) or run_id in active_worker_runs(workspace_key)
        # 即使外层 Task 已注销，也要封锁迟到节点并等待仍在运行的同步 Agent。
        workspace_process_registry.cancel_run(run_id)
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout_seconds)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task], timeout=max(0.0, deadline - asyncio.get_running_loop().time()))
        processes = await asyncio.to_thread(
            workspace_process_registry.wait_run_processes, run_id,
            min(5.0, max(0.0, deadline - asyncio.get_running_loop().time())),
        )
        drained = await asyncio.to_thread(
            wait_run_workers, run_id, max(0.0, deadline - asyncio.get_running_loop().time()),
        )
        if not drained or processes or (task is not None and not task.done()):
            if not ending and workspace_key:
                from app.services.stopped_run_cleanup import continue_stopped_run_cleanup

                # 控制等待预算到期不终止收口；迟到模型返回后由后台自动释放旧占用。
                continue_stopped_run_cleanup(workspace_key, run_id, task)
            return "cancel_timeout"
        if not ending and _pending_confirmation_for_run(workspace_key, run_id) is not None:
            return "pending_confirmation"
        if workspace_key:
            if not ending:
                from app.services.stopped_run_cleanup import finish_stopped_run

                await finish_stopped_run(workspace_key, run_id, task)
            source = await get_execution(workspace_key, run_id)
            if source is not None and getattr(source, "workflow_scope", None) == "conversation":
                from app.domain.execution_recovery import DurableExecutionStatus
                from app.persistence.execution_recovery import reconcile_interrupted_execution_status
                from app.protocols.workflow.lifecycle import stop_workflow_lifecycle

                # 二次修改只在真实线程与命令全部退出后落盘主动暂停；停服窗口仍保留 interrupted。
                await reconcile_interrupted_execution_status(workspace=workspace_key, run_id=run_id,
                    status=DurableExecutionStatus.CANCELLED)
                stop_workflow_lifecycle(workspace_key, run_id=run_id, phase=source.current_node)
        return "cancelled" if had_work else "not_running"

    def is_active(self, run_id: str, *, workspace: str | None = None) -> bool:
        """判断指定 Workflow 是否仍由当前 Backend 进程真实持有。"""

        workspace_key = _workspace_key(workspace)
        with self._lock:
            entry = self._tasks.get(run_id)
        return (
            entry is not None and not entry[1].done()
            and (not workspace_key or entry[0] == workspace_key)
        ) or run_id in active_worker_runs(workspace_key)

    def active_run_ids(self, workspace: str | None = None, *, thread_id: str | None = None) -> set[str]:
        """返回当前进程仍活跃且属于目标 workspace 的 Workflow runId。"""

        workspace_key = _workspace_key(workspace)
        with self._lock:
            entries = list(self._tasks.items())
            threads = dict(self._run_threads)
        return {
            run_id
            for run_id, (entry_workspace, task) in entries
            if not task.done() and (not workspace_key or entry_workspace == workspace_key)
            and (thread_id is None or threads.get(run_id) == thread_id)
        } | {run_id for run_id in active_worker_runs(workspace_key)
             if thread_id is None or threads.get(run_id) == thread_id}

    def begin_workspace_deletion(
        self,
        workspace: str,
        *,
        application_id: str | None = None,
    ) -> None:
        """建立工作区删除栅栏，并按需绑定发起稳定应用身份。"""

        workspace_key = _workspace_key(workspace)
        if not workspace_key:
            raise ValueError("删除应用必须提供有效的 workspaceRoot。")
        with self._lock:
            current_application_id = self._deleting_application_ids.get(workspace_key)
            if (
                current_application_id is not None
                and application_id is not None
                and current_application_id != application_id
            ):
                raise RuntimeError("工作区已有其他应用删除事务正在进行。")
            self._deleting_workspaces.add(workspace_key)
            if application_id is not None:
                self._deleting_application_ids[workspace_key] = application_id

    def end_workspace_deletion(self, workspace: str) -> None:
        """解除目标工作区删除栅栏及其绑定的应用身份。"""

        with self._lock:
            workspace_key = _workspace_key(workspace)
            self._deleting_workspaces.discard(workspace_key)
            self._deleting_application_ids.pop(workspace_key, None)

    def workspace_deletion_application_id(self, workspace: str) -> str | None:
        """返回当前删除事务绑定的应用标识；无绑定事务时返回空。"""

        with self._lock:
            return self._deleting_application_ids.get(_workspace_key(workspace))

    async def cancel_workspace(
        self,
        workspace: str,
        *,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """取消指定工作区任务并有限等待，超时任务交由删除协议拒绝后续清理。"""

        workspace_key = _workspace_key(workspace)
        current_task = asyncio.current_task()
        with self._lock:
            entries = [
                (run_id, task)
                for run_id, (registered_workspace, task) in self._tasks.items()
                if registered_workspace == workspace_key and task is not current_task
            ]
        requested_run_ids = [run_id for run_id, task in entries if not task.done()]
        for _run_id, task in entries:
            if not task.done():
                workspace_process_registry.cancel_run(_run_id)
                task.cancel()
        if entries:
            await asyncio.wait(
                [task for _run_id, task in entries],
                timeout=max(0.0, timeout_seconds),
            )
        with self._lock:
            remaining_run_ids = [
                run_id
                for run_id, (registered_workspace, task) in self._tasks.items()
                if registered_workspace == workspace_key
                and task is not current_task
                and not task.done()
            ]
        return {
            "requestedRunIds": requested_run_ids,
            "cancelledCount": len(requested_run_ids),
            "remainingRunIds": remaining_run_ids,
        }

    def is_workspace_deleting(self, workspace: str) -> bool:
        """返回指定工作区是否已经进入删除栅栏。"""

        with self._lock:
            return _workspace_key(workspace) in self._deleting_workspaces


workflow_run_registry = WorkflowRunRegistry()


def _workspace_key(workspace: str | None) -> str:
    """把显式工作区规范化为跨平台稳定的运行登记键。"""

    if not workspace or not str(workspace).strip():
        return ""
    resolved = Path(str(workspace)).expanduser().resolve(strict=False)
    return os.path.normcase(str(resolved))


def _pending_confirmation_for_run(
    workspace: str,
    run_id: str,
) -> dict[str, Any] | None:
    """只在有效 PendingPlan 精确归属于目标 Workflow 时返回权威确认投影。"""

    if not workspace:
        return None
    try:
        refresh = resolve_planning_refresh_state(
            workspace,
        )
    except (OSError, TypeError, ValueError):
        return None
    if (
        refresh.get("source") == "pending_plan"
        and refresh.get("status") == "awaiting_confirmation"
        and refresh.get("workflowRunId") == run_id
    ):
        return refresh
    return None


def _assert_execution_control_owner(
    workspace: str,
    target_run_id: str,
    thread_id: str,
) -> None:
    """拒绝其它 AG-UI thread 直接停止或结束当前活动 execution。"""

    if not workspace or not target_run_id or not thread_id:
        return
    lifecycle = load_application_lifecycle(workspace)
    execution = lifecycle.active_executions.get(target_run_id) if lifecycle else None
    if execution is not None and execution.thread_id != thread_id:
        raise ApplicationLifecycleConflictError(
            "当前 Workflow 由其他会话持有，不能执行停止或结束操作。"
        )


def _assert_pending_control_owner(
    workspace: str,
    target_run_id: str,
    owner_session_id: str | None,
) -> None:
    """拒绝非 Pending owner 会话直接 Abandon 当前确认草稿。"""

    normalized_owner = str(owner_session_id or "").strip()
    if not normalized_owner:
        return
    pending = _pending_confirmation_for_run(workspace, target_run_id)
    if pending is not None and pending.get("ownerSessionId") != normalized_owner:
        raise ApplicationLifecycleConflictError(
            "当前 Pending Build DAG 属于其他会话，不能执行放弃操作。"
        )


def build_workflow_cancellation_ag_ui_stream(
    *,
    thread_id: str,
    run_id: str,
    target_run_id: str,
    workspace: str = "",
    accept: str | None = None,
) -> AsyncIterator[str]:
    """通过正常的 AG-UI 事件流确认主工作流取消请求。"""

    encoder = EventEncoder(accept or "text/event-stream")
    message_id = f"cancel:{run_id}"

    async def stream() -> AsyncIterator[str]:
        _assert_execution_control_owner(workspace, target_run_id, thread_id)
        status = await workflow_run_registry.cancel_and_wait(
            target_run_id,
            **({"workspace": workspace} if workspace else {}),
        )
        message = {
            "cancelled": "Workflow 已停止。",
            "pending_confirmation": (
                "Build DAG 已生成，当前进入待确认状态，请选择确认、重新生成或放弃。"
            ),
            "not_running": "目标 Workflow 已结束，无需停止。",
            "cancel_timeout": "正在等待本次后台工作退出，退出后会自动释放占用，无需重复点击暂停。",
        }[status]
        lifecycle = (
            _planning_lifecycle_payload(workspace)
            if status == "pending_confirmation" and workspace
            else None
        )
        planning_refresh = (
            dict((lifecycle.get("extensions") or {}).get("planningRefresh") or {})
            if lifecycle is not None
            else _pending_confirmation_for_run(workspace, target_run_id) or {}
        )
        result = {
            "status": status,
            "targetRunId": target_run_id,
            "message": message,
            **(
                {"planningRefresh": planning_refresh}
                if status == "pending_confirmation"
                else {}
            ),
        }

        yield encoder.encode(RunStartedEvent(threadId=thread_id, runId=run_id))
        yield encoder.encode(TextMessageStartEvent(messageId=message_id, role="assistant"))
        if lifecycle is not None:
            # Pending 已成为权威结果时广播正常 lifecycle，不能只返回取消控制文案。
            yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle))
        yield encoder.encode(TextMessageContentEvent(messageId=message_id, delta=message))
        yield encoder.encode(TextMessageEndEvent(messageId=message_id))
        yield encoder.encode(
            RunFinishedEvent(
                threadId=thread_id,
                runId=run_id,
                result={"workflowRunControl": result},
            )
        )

    return stream()


def _raise_plan_control_error(
    *,
    status: PlanControlErrorStatus,
    code: str,
    message: str,
) -> NoReturn:
    """用稳定的业务错误码终止当前计划控制执行。"""

    raise PlanControlError(status=status, code=code, message=message)


def _assert_durable_control_target(
    *,
    workspace: str,
    target_run_id: str,
    durable_execution: Any,
) -> None:
    """校验 Durable Execution 的工作区、类型和精确 runId 身份。"""

    if str(getattr(durable_execution, "execution_kind", "")).strip() != "workbench":
        _raise_plan_control_error(
            status="ownership_conflict",
            code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
            message="目标运行不属于当前工作台计划，不能执行该控制动作。",
        )
    durable_workspace = str(getattr(durable_execution, "workspace", "")).strip()
    if (
        not durable_workspace
        or _workspace_key(durable_workspace) != _workspace_key(workspace)
    ):
        _raise_plan_control_error(
            status="ownership_conflict",
            code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
            message="目标运行不属于当前工作区，不能执行该控制动作。",
        )
    durable_run_id = str(getattr(durable_execution, "run_id", "")).strip()
    if durable_run_id != target_run_id:
        _raise_plan_control_error(
            status="ownership_conflict",
            code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
            message="目标运行身份校验失败，不能执行该控制动作。",
        )


def _assert_durable_control_owner(
    *,
    workspace: str,
    target_run_id: str,
    thread_id: str,
    owner_session_id: str | None,
    durable_execution: Any,
) -> None:
    """校验 Stop 所需的 Durable Execution 工作区、线程和会话归属。"""

    _assert_durable_control_target(
        workspace=workspace,
        target_run_id=target_run_id,
        durable_execution=durable_execution,
    )
    durable_thread_id = str(getattr(durable_execution, "thread_id", "")).strip()
    if durable_thread_id != thread_id:
        _raise_plan_control_error(
            status="ownership_conflict",
            code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
            message="目标运行由其他 thread 持有，不能执行该控制动作。",
        )
    durable_owner_session_id = str(
        getattr(durable_execution, "owner_session_id", "") or ""
    ).strip()
    if (
        owner_session_id
        and durable_owner_session_id
        and owner_session_id != durable_owner_session_id
    ):
        _raise_plan_control_error(
            status="ownership_conflict",
            code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
            message="目标运行由其他会话持有，不能执行该控制动作。",
        )


async def _resolve_plan_control_target(
    *,
    workspace: str,
    target_run_id: str,
    thread_id: str,
    owner_session_id: str | None,
    enforce_ownership: bool = True,
) -> tuple[PlanControlTargetStatus, Any | None, Any | None]:
    """依据当前 lifecycle 和 Durable Execution 解析计划控制目标。

    Stop 必须保持原始 thread/session 的恢复权；End 是终止性清理，只按当前
    workspace 与精确 target runId 收口，因此由调用方显式关闭 ownership 校验。
    """

    if not str(workspace or "").strip():
        _raise_plan_control_error(
            status="invalid_request",
            code="PLAN_CONTROL_WORKSPACE_MISSING",
            message="计划控制动作缺少工作区身份。",
        )
    if not str(target_run_id or "").strip():
        _raise_plan_control_error(
            status="invalid_request",
            code="PLAN_CONTROL_TARGET_MISSING",
            message="计划控制动作缺少目标 runId。",
        )
    if not str(thread_id or "").strip():
        _raise_plan_control_error(
            status="invalid_request",
            code="PLAN_CONTROL_THREAD_MISSING",
            message="计划控制动作缺少当前 AG-UI threadId。",
        )

    try:
        lifecycle = load_application_lifecycle(workspace)
    except Exception as exc:
        raise PlanControlError(
            status="failed",
            code="PLAN_CONTROL_LIFECYCLE_UNAVAILABLE",
            message="无法读取当前计划生命周期，请刷新后重试。",
        ) from exc
    try:
        durable_execution = await get_execution(workspace, target_run_id)
    except Exception as exc:
        raise PlanControlError(
            status="failed",
            code="PLAN_CONTROL_IDENTITY_UNAVAILABLE",
            message="无法验证目标计划的持有关系，请刷新后重试。",
        ) from exc

    active_execution = (
        lifecycle.active_executions.get(target_run_id)
        if lifecycle is not None
        else None
    )
    if active_execution is not None:
        if durable_execution is not None:
            if enforce_ownership:
                _assert_durable_control_owner(
                    workspace=workspace,
                    target_run_id=target_run_id,
                    thread_id=thread_id,
                    owner_session_id=owner_session_id,
                    durable_execution=durable_execution,
                )
            else:
                _assert_durable_control_target(
                    workspace=workspace,
                    target_run_id=target_run_id,
                    durable_execution=durable_execution,
                )
        if enforce_ownership:
            active_thread_id = str(getattr(active_execution, "thread_id", "")).strip()
            if active_thread_id != thread_id:
                _raise_plan_control_error(
                    status="ownership_conflict",
                    code="PLAN_CONTROL_OWNERSHIP_CONFLICT",
                    message="目标运行由其他 thread 持有，不能执行该控制动作。",
                )
        return "active", lifecycle, active_execution

    if durable_execution is not None:
        if enforce_ownership:
            _assert_durable_control_owner(
                workspace=workspace,
                target_run_id=target_run_id,
                thread_id=thread_id,
                owner_session_id=owner_session_id,
                durable_execution=durable_execution,
            )
        else:
            _assert_durable_control_target(
                workspace=workspace,
                target_run_id=target_run_id,
                durable_execution=durable_execution,
            )
        # lifecycle 已没有该 execution，Durable Execution 用来证明这是同一合法目标。
        return "already_ended", lifecycle, None

    if lifecycle is None:
        # 当前投影缺失时不能自行宣布目标已结束；End 仍交给原子 service 做最终写入校验，
        # Stop 则在无法验证时由控制层直接 fail closed。
        return "unresolved", None, None
    _raise_plan_control_error(
        status="stale_target",
        code="PLAN_CONTROL_STALE_TARGET",
        message="目标计划已变化或已结束，请刷新后重试。",
    )


def _safe_plan_control_lifecycle_payload(workspace: str) -> dict[str, Any] | None:
    """尽力读取失败响应中的当前生命周期，不让诊断再次打断 AG-UI 流。"""

    if not str(workspace or "").strip():
        return None
    try:
        return _planning_lifecycle_payload(workspace)
    except Exception:
        return None


def _plan_control_message(action: str, status: str) -> str:
    """根据计划控制结果生成稳定的用户提示。"""

    if action == "end" and status == "ended":
        return "任务已结束，相关后台执行已停止。"
    if action == "end" and status == "already_ended":
        return "计划已经结束，当前工作区已处于自由输入状态。"
    if action == "stop" and status == "already_stopped":
        return "计划执行已经暂停，可继续执行、调整计划或结束。"
    return "计划执行已暂停，可继续执行、调整计划或结束。"


async def _execute_workbench_plan_control(
    *,
    action: str,
    workspace: str,
    target_run_id: str,
    thread_id: str,
    owner_session_id: str | None,
) -> tuple[str, dict[str, Any] | None, str]:
    """完成一次经过身份校验的 Workbench stop 或 end 原子控制。"""

    target_status, lifecycle, execution = await _resolve_plan_control_target(
        workspace=workspace,
        target_run_id=target_run_id,
        thread_id=thread_id,
        owner_session_id=owner_session_id,
        enforce_ownership=action != "end",
    )
    if action == "end":
        if target_status == "already_ended":
            return (
                "already_ended",
                _planning_lifecycle_payload(workspace),
                _plan_control_message(action, "already_ended"),
            )
        # 即使外层已注销，也先封锁尚在线程池队列里的迟到节点，再等待全部真实工作。
        cancellation = await workflow_run_registry.cancel_and_wait(
            target_run_id, workspace=workspace, ending=True,
        )
        if cancellation not in {"cancelled", "not_running"}:
            raise PlanControlError(
                status="failed",
                code="PLAN_CONTROL_RUN_STOP_FAILED",
                message="尚未确认当前运行停止，工作区未释放，请重试结束计划。",
            )
        try:
            end_workbench_execution(
                workspace,
                run_id=target_run_id,
            )
        except ApplicationLifecycleConflictError as exc:
            # 另一个 End 可能刚刚完成；重新解析仍只接受同一 workspace/runId。
            retry_status, _, _ = await _resolve_plan_control_target(
                workspace=workspace,
                target_run_id=target_run_id,
                thread_id=thread_id,
                owner_session_id=owner_session_id,
                enforce_ownership=False,
            )
            if retry_status == "already_ended":
                return (
                    "already_ended",
                    _planning_lifecycle_payload(workspace),
                    _plan_control_message(action, "already_ended"),
                )
            if retry_status in {"stale_target", "unresolved"}:
                raise PlanControlError(
                    status="stale_target",
                    code="PLAN_CONTROL_STALE_TARGET",
                    message="目标计划已变化或已结束，请刷新后重试。",
                ) from exc
            raise
        return (
            "ended",
            # End 后同步重算 Pending 行动权，避免前端继续保留旧 GET 的应用占用。
            _planning_lifecycle_payload(workspace),
            _plan_control_message(action, "ended"),
        )

    if target_status == "already_ended":
        raise PlanControlError(
            status="stale_target",
            code="PLAN_CONTROL_STALE_TARGET",
            message="目标计划已结束，不能再暂停。",
        )
    if target_status == "unresolved":
        raise PlanControlError(
            status="stale_target",
            code="PLAN_CONTROL_STALE_TARGET",
            message="目标计划无法在当前生命周期中确认，请刷新后重试。",
        )
    if str(getattr(execution, "status", "")) == "stopped":
        return (
            "already_stopped",
            application_lifecycle_payload(lifecycle) if lifecycle is not None else None,
            _plan_control_message(action, "already_stopped"),
        )
    try:
        updated_lifecycle = stop_workbench_execution(
            workspace,
            run_id=target_run_id,
        )
    except ApplicationLifecycleConflictError as exc:
        retry_status, _, _ = await _resolve_plan_control_target(
            workspace=workspace,
            target_run_id=target_run_id,
            thread_id=thread_id,
            owner_session_id=owner_session_id,
        )
        if retry_status in {"stale_target", "already_ended", "unresolved"}:
            raise PlanControlError(
                status="stale_target",
                code="PLAN_CONTROL_STALE_TARGET",
                message="目标计划已变化或已结束，请刷新后重试。",
            ) from exc
        raise
    return (
        "stopped",
        application_lifecycle_payload(updated_lifecycle),
        _plan_control_message(action, "stopped"),
    )


def _build_plan_control_workflow(
    *,
    action: str,
    status: str,
    target_run_id: str,
    thread_id: str,
    run_id: str,
    message: str,
    lifecycle: dict[str, Any] | None,
) -> dict[str, Any]:
    """构造成功计划控制的统一 workflow、state 和 result 投影。"""

    control_result = {
        "action": action,
        "status": status,
        "targetRunId": target_run_id,
        "message": message,
    }
    return {
        "runId": run_id,
        "threadId": thread_id,
        "summary": {
            "status": "completed",
            "phase": "plan_control",
            "message": message,
            "planControl": control_result,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "events": [],
        "state": {
            "status": "completed",
            "phase": "plan_control",
            "planControl": control_result,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "result": {
            "status": status,
            "phase": "plan_control",
            "planControl": control_result,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
    }


def _build_plan_control_success_frames(
    *,
    encoder: EventEncoder,
    thread_id: str,
    run_id: str,
    message_id: str,
    workflow: dict[str, Any],
    message: str,
    lifecycle: dict[str, Any] | None,
) -> Iterator[str]:
    """编码成功控制的生命周期事件，调用方已先发送 RUN_STARTED。"""

    if lifecycle is not None:
        # 控制动作写入成功后广播权威 lifecycle，所有工作台区域共享同一 revision。
        yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle))
    yield encoder.encode(CustomEvent(name="workflow-run", value=workflow))
    yield encoder.encode(StateSnapshotEvent(snapshot={"workflow": workflow}))
    yield encoder.encode(TextMessageContentEvent(messageId=message_id, delta=message))
    yield encoder.encode(TextMessageEndEvent(messageId=message_id))
    yield encoder.encode(
        RunFinishedEvent(
            threadId=thread_id,
            runId=run_id,
            result={"workflow": workflow},
        )
    )


def _build_plan_control_error_frames(
    *,
    encoder: EventEncoder,
    action: str,
    workspace: str,
    target_run_id: str,
    thread_id: str,
    run_id: str,
    message_id: str,
    error: Exception,
) -> Iterator[str]:
    """把计划控制业务错误编码为完整的 AG-UI failed lifecycle。"""

    if isinstance(error, PlanControlError):
        status = error.status
        code = error.code
        message = str(error)
    elif isinstance(error, ApplicationLifecycleConflictError):
        status = "failed"
        code = "PLAN_CONTROL_LIFECYCLE_CONFLICT"
        message = "当前计划状态已变化，请刷新后重试。"
    else:
        status = "failed"
        code = "PLAN_CONTROL_FAILED"
        message = "计划控制未能完成，请刷新当前计划后重试。"
    lifecycle = _safe_plan_control_lifecycle_payload(workspace)
    if status == "failed":
        context = capture_identity({"workspace": workspace, "lifecycle": lifecycle}, None,
                                   thread_id=thread_id, run_id=run_id)
        report(context, "workflow-run", exc=error, action=action, code=code, message=message)
    control_error = {
        "action": action,
        "status": status,
        "targetRunId": target_run_id,
        "code": code,
        "message": message,
    }
    error_payload = {
        "type": type(error).__name__,
        "code": code,
        "message": message,
    }
    workflow = {
        "runId": run_id,
        "threadId": thread_id,
        "summary": {
            "status": "failed",
            "phase": "plan_control",
            "message": message,
            "error": error_payload,
            "planControl": control_error,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "events": [],
        "state": {
            "status": "failed",
            "phase": "plan_control",
            "error": error_payload,
            "planControl": control_error,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "result": {
            "status": status,
            "phase": "plan_control",
            "error": error_payload,
            "planControl": control_error,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
    }
    if lifecycle is not None:
        # 失败也广播当前权威快照，前端不能根据点击顺序猜测是否仍在执行。
        yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle))
    yield encoder.encode(CustomEvent(name="workflow-run", value=workflow))
    yield encoder.encode(StateSnapshotEvent(snapshot={"workflow": workflow}))
    yield encoder.encode(TextMessageContentEvent(messageId=message_id, delta=message))
    yield encoder.encode(TextMessageEndEvent(messageId=message_id))
    yield encoder.encode(RunErrorEvent(message=message, code=code))


def build_workflow_plan_control_ag_ui_stream(
    *,
    action: str,
    workspace: str,
    target_run_id: str,
    planning_run_id: str = "",
    draft_digest: str = "",
    thread_id: str,
    run_id: str,
    owner_session_id: str | None = None,
    accept: str | None = None,
) -> AsyncIterator[str]:
    """通过主 AG-UI 端点执行不启动 Graph 的计划控制动作。"""

    encoder = EventEncoder(accept or "text/event-stream")
    message_id = f"plan-control:{run_id}"

    async def stream() -> AsyncIterator[str]:
        yield encoder.encode(RunStartedEvent(threadId=thread_id, runId=run_id))
        yield encoder.encode(TextMessageStartEvent(messageId=message_id, role="assistant"))
        try:
            if action not in {"stop", "end", "abandon"}:
                _raise_plan_control_error(
                    status="invalid_request",
                    code="PLAN_CONTROL_INVALID_ACTION",
                    message=f"不支持的计划控制动作：{action}",
                )
            if action == "abandon":
                if not target_run_id:
                    _raise_plan_control_error(
                        status="invalid_request",
                        code="PLAN_CONTROL_TARGET_MISSING",
                        message="计划控制动作缺少目标 runId。",
                    )
                with build_task_plan_lifecycle_lock(workspace):
                    if workflow_run_registry.is_workspace_deleting(workspace):
                        raise ApplicationLifecycleConflictError(
                            "当前应用正在删除，不能放弃 Pending Build DAG。"
                        )
                    _assert_pending_control_owner(workspace, target_run_id, owner_session_id)
                    result = abandon_pending_build_task_plan(
                        {"workspace": workspace},
                        planning_run_id=planning_run_id,
                        draft_digest=draft_digest,
                    )
                    lifecycle = _planning_lifecycle_payload(workspace)
                for frame in _build_abandon_frames(
                    encoder=encoder,
                    thread_id=thread_id,
                    run_id=run_id,
                    message_id=message_id,
                    result=result,
                    lifecycle=lifecycle,
                ):
                    yield frame
                return
            status, lifecycle, message = await _execute_workbench_plan_control(
                action=action,
                workspace=workspace,
                target_run_id=target_run_id,
                thread_id=thread_id,
                owner_session_id=owner_session_id,
            )
            workflow = _build_plan_control_workflow(
                action=action,
                status=status,
                target_run_id=target_run_id,
                thread_id=thread_id,
                run_id=run_id,
                message=message,
                lifecycle=lifecycle,
            )
            for frame in _build_plan_control_success_frames(
                encoder=encoder,
                thread_id=thread_id,
                run_id=run_id,
                message_id=message_id,
                workflow=workflow,
                message=message,
                lifecycle=lifecycle,
            ):
                yield frame
        except Exception as error:
            for frame in _build_plan_control_error_frames(
                encoder=encoder,
                action=action,
                workspace=workspace,
                target_run_id=target_run_id,
                thread_id=thread_id,
                run_id=run_id,
                message_id=message_id,
                error=error,
            ):
                yield frame

    return stream()


def _planning_lifecycle_payload(workspace: str) -> dict[str, Any] | None:
    """读取当前 lifecycle，并附加不落盘的 authoritative Planning refresh 投影。"""

    lifecycle = load_application_lifecycle(workspace)
    if lifecycle is None:
        return None
    payload = application_lifecycle_payload(lifecycle)
    payload["extensions"] = {
        **dict(payload.get("extensions") or {}),
        "planningRefresh": resolve_planning_refresh_state(
            workspace,
        ),
    }
    return payload


def _build_abandon_frames(
    *,
    encoder: EventEncoder,
    thread_id: str,
    run_id: str,
    message_id: str,
    result: AbandonPendingResult,
    lifecycle: dict[str, Any] | None,
) -> Iterator[str]:
    """把 Pending Abandon 结果编码成 AG-UI 生命周期，不触发 Graph 或取消。"""

    messages = {
        "abandoned": "当前待确认计划已放弃。",
        "already_abandoned": "该 Pending Build DAG 已经被放弃，请刷新查看当前状态。",
        "already_confirmed": "该 Build DAG 已经确认，不能再放弃。",
        "no_pending": "当前没有可放弃的 Pending Build DAG。",
        "stale_draft": "待放弃的 Build DAG 已变化，请刷新后基于当前版本操作。",
    }
    message = messages[result.status]
    public_result = {
        "status": result.status,
        "message": message,
        "errors": list(result.errors),
        **(
            {
                "planningRunId": result.draft_identity.planning_run_id,
                "draftDigest": result.draft_identity.draft_digest,
            }
            if result.draft_identity is not None
            else {}
        ),
    }
    workflow_status = (
        "completed"
        if result.status in {"abandoned", "no_pending"}
        else "requires_user_input"
    )
    workflow = {
        "runId": run_id,
        "threadId": thread_id,
        "summary": {
            "status": workflow_status,
            "phase": "build_task_plan_abandon",
            "message": message,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "events": [],
        "state": {
            "status": workflow_status,
            "phase": "build_task_plan_abandon",
            "buildTaskPlanAbandon": public_result,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
        "result": {
            "status": workflow_status,
            "phase": "build_task_plan_abandon",
            "buildTaskPlanAbandon": public_result,
            **({"lifecycle": lifecycle} if lifecycle is not None else {}),
        },
    }
    if lifecycle is not None:
        # Abandon 成功或拒绝后都先广播 Backend 当前事实，前端不能按点击顺序猜测状态。
        yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle))
    yield encoder.encode(CustomEvent(name="workflow-run", value=workflow))
    yield encoder.encode(StateSnapshotEvent(snapshot={"workflow": workflow}))
    yield encoder.encode(TextMessageContentEvent(messageId=message_id, delta=message))
    yield encoder.encode(TextMessageEndEvent(messageId=message_id))
    yield encoder.encode(
        RunFinishedEvent(
            threadId=thread_id,
            runId=run_id,
            result={"workflow": workflow},
        )
    )

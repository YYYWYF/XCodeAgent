"""节点调试只交接当前 Thread 的空闲资源占用，不验证旧 Run 恢复资格。"""

from app.domain.application_lifecycle import ApplicationLifecycle, WorkbenchExecutionStatus


def node_debug_replacement(
    lifecycle: ApplicationLifecycle, *, thread_id: str, owner_session_id: str | None,
) -> str | None:
    """在生命周期写锁内选择当前 Thread 的空闲登记，沿用原运行状态和会话归属限制。"""

    from app.services.application_lifecycle import ApplicationLifecycleConflictError

    executions = [item for item in lifecycle.active_executions.values() if item.thread_id == thread_id]
    if not executions:
        return None
    current = max(executions, key=lambda item: item.updated_at)
    if current.owner_session_id and current.owner_session_id != owner_session_id:
        raise ApplicationLifecycleConflictError("当前工作流 Thread 属于其他会话，不能启动节点调试。")
    if current.status in {WorkbenchExecutionStatus.RUNNING, WorkbenchExecutionStatus.STOPPING}:
        raise ApplicationLifecycleConflictError("当前工作流仍在运行或退出，暂不能启动节点调试。")
    return current.run_id

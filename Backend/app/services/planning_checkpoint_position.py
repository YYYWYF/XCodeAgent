"""按原生任务及 Graph 已有边读取规划位置，不用业务状态名称猜测流程结束。"""

from typing import Any

from langgraph.graph import END


def planning_graph_successor(graph: Any, node: str, values: dict[str, Any]) -> str:
    """调用编译图原有的确定性路由或固定边，不另维护恢复专用的节点关系表。"""
    builder = graph.builder
    for branch in builder.branches.get(node, {}).values():
        destination = branch.path.invoke(values)
        target = branch.ends[destination] if branch.ends else destination
        return "completed" if target == END else target
    for source, target in builder.edges:
        if source == node:
            return "completed" if target == END else target
    return ""


async def planning_checkpoint_node(graph: Any, snapshot: Any, *, running: bool) -> str:
    """统一读取与继续的位置：未完成任务原地继续，已完成任务沿保存的调度结果交接。"""
    values = snapshot.values
    tasks = snapshot.tasks
    pending = snapshot.next
    if pending:
        node = pending[0]
    elif tasks:
        task = tasks[0]
        if task.error or task.result is None:
            node = task.name
        else:
            # get_state 已合并节点产出，但下一 superstep 尚未提交时 next 可能为空。
            # 原生 pending writes 中的 branch:to 已是 Graph 做出的决定，直接沿用。
            saved = await graph.checkpointer.aget_tuple(snapshot.config)
            targets = [channel.removeprefix("branch:to:")
                       for task_id, channel, _value in saved.pending_writes
                       if task_id == task.id and channel.startswith("branch:to:")]
            node = targets[0] if targets else planning_graph_successor(graph, task.name, values)
            # Command 节点未提交路由时仍回到该节点，不能把缺失的交接当成全图完成。
            node = node or task.name
    else:
        # 没有待执行节点，也没有尚待交接的任务，才是 Graph 本轮真正结束。
        node = "completed"
    if node == "workflow_entry":
        node = planning_graph_successor(graph, node, values)
    if not running and node in {"technical_planning_generate", "technical_planning_commit"}:
        # 已存候选沿原生成节点的路由进入提交；已落成审阅稿沿原提交节点进入确认。
        if values.get("technical_plan_candidate"):
            node = planning_graph_successor(graph, "technical_planning_generate", values)
        elif values.get("phase") == "technical_planning" and values.get("technical_plan"):
            node = planning_graph_successor(graph, "technical_planning_commit", values)
    return node

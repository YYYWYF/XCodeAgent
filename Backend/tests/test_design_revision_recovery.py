"""正式修订从来源 Thread checkpoint 冻结输入，不使用生命周期批准窗口。"""
import json
import tempfile
import unittest
from pathlib import Path
from langgraph.graph import StateGraph, START, END
from app.graph.state import ProjectState
from app.persistence.checkpoints import workflow_checkpointer, close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import _prepare_start_design_revision_payload, _build_start_design_revision_error_stream
from app.protocols.workflow.request import workflow_run_inputs


class DesignRevisionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """真实 SQLite 保存来源卡，技术和设计分支均允许旧元数据不可读。"""

    async def test_source_checkpoint_supplies_formal_revision_facts(self):
        """请求、目标和分支取来源现场；客户端版本和 lifecycle 不参与入场。"""
        for branch, artifact, node in [("design_stage_revision", "requirement-spec", "design_intent_analysis"),
                                       ("workbench_plan_revision", "technical-plan", "technical_planning_begin")]:
            with self.subTest(branch=branch), tempfile.TemporaryDirectory() as workspace:
                root = Path(workspace) / ".devagentstudio"
                root.mkdir()
                metadata = root / "application-lifecycle.json"
                metadata.write_text("不可读取的生命周期")
                saver = await workflow_checkpointer(workspace=workspace)
                graph_builder = StateGraph(ProjectState)
                # 来源对话已经产生的影响确认卡，生成逻辑不属于本次入场测试。
                def source(state):
                    """保持实际来源卡事实，交由 Graph 自身提交 checkpoint。"""
                    return {}
                graph_builder.add_node("source", source)
                graph_builder.add_edge(START, "source")
                graph_builder.add_edge("source", END)
                graph = graph_builder.compile(checkpointer=saver)
                await graph.ainvoke({"workspace": workspace, "request": "蛋糕列表增加排序", "change_target": {"type": "application"},
                    "revision_impact": {"interactionId": "impact", "formalBranch": branch, "earliestArtifact": artifact}},
                    {"configurable": {"thread_id": "source-thread"}})
                try:
                    prepared, state = await _prepare_start_design_revision_payload({"forwardedProps": {"workspaceRoot": workspace}},
                        {"source": "conversation_handoff", "sourceThreadId": "source-thread", "sourceRunId": "source-run",
                         "formalBranch": branch, "target": {"type": "application"}, "request": "蛋糕列表增加排序",
                         "confirmedImpact": {"interactionId": "impact"}})
                    inputs = workflow_run_inputs(prepared, server_state=state)
                    self.assertEqual(inputs["resume_from"], node)
                    self.assertEqual(inputs["resume_values"]["formal_revision"]["request"], "蛋糕列表增加排序")
                    self.assertIs(inputs["resume_values"]["revision_source_handoff_complete"], False)
                    self.assertEqual(metadata.read_text(), "不可读取的生命周期")
                    self.assertNotIn("lifecycle", inputs["resume_values"])
                finally:
                    await close_workflow_checkpointer_for_workspace(workspace=workspace)

    async def test_failed_handoff_keeps_complete_ag_ui_lifecycle(self):
        """原影响确认卡失效的业务失败仍完整发布，不伪装为网络断线。"""
        frames = [frame async for frame in _build_start_design_revision_error_stream(
            payload={"threadId": "thread", "runId": "rejected"}, error=ValueError("当前确认卡已变化"),
            action="start_design_revision", accept="text/event-stream")]
        events = [json.loads(line[6:]) for frame in frames for line in frame.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        failed = next(event["value"] for event in events if event.get("name") == "workflow-run")
        self.assertEqual(failed["summary"]["status"], "failed")

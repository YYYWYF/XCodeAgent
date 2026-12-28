from __future__ import annotations

import asyncio
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.graph.application_planning_interrupts import (
    planning_stage_entry,
    requirement_document_review,
    requirements_review,
    route_planning_stage_entry,
    route_requirements_review,
)
from app.graph.state import ProjectState
from app.protocols.application_planning_interrupt import (
    project_application_planning_interrupt,
)
from app.protocols.workflow import build_workflow_ag_ui_stream


@asynccontextmanager
async def _planning_workspace():
    """临时目录释放前关闭 AG-UI 工作区持有的 Windows SQLite 句柄。"""
    from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace

    with TemporaryDirectory() as workspace:
        try:
            yield workspace
        finally:
            await close_workflow_checkpointer_for_workspace(workspace=workspace)


def _requirement_document_fixture(state: ProjectState) -> dict:
    """构造可联合确认的最小需求文档节点，用于验证真实 interrupt 往返。"""

    interaction = state.get("application_planning_interaction")
    if isinstance(interaction, dict) and interaction.get("action") == "confirm":
        return {
            "phase": "product_planning",
            "status": "completed",
            "requirement_spec": {"confirmation_status": "confirmed"},
            "product_plan": {"confirmation_status": "confirmed"},
            "clarification": {"status": "clear"},
        }
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "requirement_spec": {
            "confirmation_status": "pending_user_confirmation",
            "name": "任务中心",
        },
        "product_plan": {
            "confirmation_status": "pending_user_confirmation",
            "name": "任务中心产品规划",
        },
        "clarification": {
            "status": "requires_user_input",
            "mode": "requirement_document_confirmation",
        },
    }


def _route_requirement_document_fixture(state: ProjectState) -> str:
    """联合确认完成时结束测试图，否则进入需求文档审阅中断。"""

    return "completed" if state.get("status") == "completed" else "review"


def _design_intent_fixture(state: ProjectState) -> dict:
    """模拟一次需求文档修订，并生成可再次确认的新联合文档版本。"""

    request = str(state.get("request") or "修订需求")
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "requirement_spec": {
            "confirmation_status": "pending_user_confirmation",
            "name": request,
        },
        "product_plan": {
            "confirmation_status": "pending_user_confirmation",
            "name": f"{request}产品规划",
        },
        "clarification": {
            "status": "requires_user_input",
            "mode": "requirement_document_confirmation",
        },
        "application_planning_interaction": {},
    }


def _interrupt_test_graph():
    """构建只包含联合需求文档与原生审阅门的最小测试 Graph。"""

    builder = StateGraph(ProjectState)
    builder.add_node("product_planning", _requirement_document_fixture)
    builder.add_node("requirement_document_review", requirement_document_review)
    builder.add_node("design_intent_analysis", _design_intent_fixture)
    builder.add_node("requirements", _design_intent_fixture)
    builder.add_edge(START, "product_planning")
    builder.add_conditional_edges(
        "product_planning",
        _route_requirement_document_fixture,
        {"review": "requirement_document_review", "completed": END},
    )
    builder.add_edge("design_intent_analysis", "requirement_document_review")
    builder.add_edge("requirements", "requirement_document_review")
    return builder.compile(checkpointer=InMemorySaver())


def _counting_interrupt_test_graph(
    downstream_count: list[int],
    downstream_entered: asyncio.Event,
    release_downstream: asyncio.Event,
):
    """构造带真实异步下游副作用的中断 Graph，用于验证恢复串行化。"""

    async def counting_product_planning(state: ProjectState) -> dict:
        """在确认恢复时计数并等待测试释放，制造可观测的并发窗口。"""

        interaction = state.get("application_planning_interaction")
        if isinstance(interaction, dict) and interaction.get("action") == "confirm":
            downstream_count[0] += 1
            downstream_entered.set()
            await release_downstream.wait()
            return {
                "phase": "product_planning",
                "status": "completed",
                "requirement_spec": {"confirmation_status": "confirmed"},
                "product_plan": {"confirmation_status": "confirmed"},
                "clarification": {"status": "clear"},
            }
        return _requirement_document_fixture(state)

    builder = StateGraph(ProjectState)
    builder.add_node("product_planning", counting_product_planning)
    builder.add_node("requirement_document_review", requirement_document_review)
    builder.add_node("design_intent_analysis", _design_intent_fixture)
    builder.add_node("requirements", _design_intent_fixture)
    builder.add_edge(START, "product_planning")
    builder.add_conditional_edges(
        "product_planning",
        _route_requirement_document_fixture,
        {"review": "requirement_document_review", "completed": END},
    )
    builder.add_edge("design_intent_analysis", "requirement_document_review")
    builder.add_edge("requirements", "requirement_document_review")
    return builder.compile(checkpointer=InMemorySaver())


def _planning_stage_entry_test_graph():
    """构建入口门与技术规划占位节点，验证失败后可在同一 checkpoint 重试。"""

    def technical_planning_fixture(state: ProjectState) -> dict:
        """记录成功进入计划阶段后的运行身份，并结束测试图。"""

        return {
            "phase": "technical_planning",
            "status": "completed",
            "clarification": {"status": "clear"},
        }

    builder = StateGraph(ProjectState)
    builder.add_node("planning_stage_entry", planning_stage_entry)
    builder.add_node("technical_planning_begin", technical_planning_fixture)
    builder.add_node("design_intent_analysis", _design_intent_fixture)
    builder.add_edge(START, "planning_stage_entry")
    builder.add_conditional_edges(
        "planning_stage_entry",
        route_planning_stage_entry,
        {
            "planning_stage_entry": "planning_stage_entry",
            "technical_planning_begin": "technical_planning_begin",
            "design_intent_analysis": "design_intent_analysis",
        },
    )
    builder.add_edge("technical_planning_begin", END)
    return builder.compile(checkpointer=InMemorySaver())


def _resume_payload(
    *,
    thread_id: str,
    run_id: str,
    workspace: str,
    pending: dict,
    gate_id: str | None = None,
    action: str = "confirm",
    request: str = "正确，继续规划",
):
    """构造创建规划审阅恢复请求，避免并发测试重复拼接传输载荷。"""

    return {
        "threadId": thread_id,
        "runId": run_id,
        "message": request,
        "forwardedProps": {
            "workspaceRoot": workspace,
            "workflowScope": "application_planning",
            "editorMode": "frontend",
            "applicationPlanningInteraction": {
                "gateId": gate_id or pending["gateId"],
                "artifact": pending["artifact"],
                "artifactRevision": pending["artifactRevision"],
                "action": action,
                "request": request,
            },
        },
    }


class ApplicationPlanningInterruptTests(unittest.IsolatedAsyncioTestCase):
    """验证创建规划原生中断、恢复和过期提交保护。"""

    async def test_requirement_answer_persists_review_route(self) -> None:
        """需求回答恢复后必须把服务端后继写入真实 Graph State。"""

        def completed_requirements(state: ProjectState) -> dict:
            """记录需求节点已收到恢复后的交互。"""

            return {"status": "completed"}

        builder = StateGraph(ProjectState)
        builder.add_node("requirements_review", requirements_review)
        builder.add_node("requirements", completed_requirements)
        builder.add_edge(START, "requirements_review")
        builder.add_conditional_edges(
            "requirements_review",
            route_requirements_review,
            {"requirements": "requirements"},
        )
        graph = builder.compile(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "requirement-answer-route"}}
        _ = [
            chunk
            async for chunk in graph.astream(
                {
                    "requirement_spec": {"confirmation_status": "pending_user_input"},
                    "clarification": {
                        "mode": "ask_user_question",
                        "status": "requires_user_input",
                        "questions": [{"id": "target_users"}],
                    },
                },
                config=config,
                stream_mode="updates",
            )
        ]
        pending = (await graph.aget_state(config)).tasks[0].interrupts[0].value

        _ = [
            chunk
            async for chunk in graph.astream(
                Command(
                    resume={
                        "gate_id": pending["gateId"],
                        "artifact": pending["artifact"],
                        "artifact_revision": pending["artifactRevision"],
                        "action": "answer",
                        "answers": {"target_users": "内部员工"},
                    }
                ),
                config=config,
                stream_mode="updates",
            )
        ]

        completed = await graph.aget_state(config)
        self.assertEqual(completed.values["application_planning_review_route"], "requirements")
        self.assertEqual(completed.values["status"], "completed")
        self.assertFalse(completed.tasks)

    async def test_confirm_resumes_exact_pending_review(self) -> None:
        """正确 gateId 和产物摘要应恢复原任务并完成确认。"""

        graph = _interrupt_test_graph()
        config = {"configurable": {"thread_id": "planning-confirm"}}
        _ = [
            chunk
            async for chunk in graph.astream({"request": "原始业务提问"}, config=config, stream_mode="updates")
        ]
        snapshot = await graph.aget_state(config)
        projected = project_application_planning_interrupt(
            dict(snapshot.values),
            snapshot,
        )
        pending = projected["application_planning_interrupt"]

        _ = [
            chunk
            async for chunk in graph.astream(
                Command(
                    resume={
                        "gate_id": pending["gateId"],
                        "artifact": pending["artifact"],
                        "artifact_revision": pending["artifactRevision"],
                        "action": "confirm",
                        "request": "正确，继续规划",
                    }
                ),
                config=config,
                stream_mode="updates",
            )
        ]

        completed = await graph.aget_state(config)
        self.assertEqual(completed.values["status"], "completed")
        self.assertEqual(completed.values["request"], "原始业务提问")
        self.assertEqual(
            completed.values["requirement_spec"]["confirmation_status"],
            "confirmed",
        )
        self.assertFalse(completed.tasks)

    async def test_stale_gate_is_rejected(self) -> None:
        """旧确认卡不能恢复已经变化的正式产物。"""

        graph = _interrupt_test_graph()
        config = {"configurable": {"thread_id": "planning-stale"}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]
        snapshot = await graph.aget_state(config)
        pending = snapshot.tasks[0].interrupts[0].value

        with self.assertRaisesRegex(ValueError, "已经过期"):
            _ = [
                chunk
                async for chunk in graph.astream(
                    Command(
                        resume={
                            "gate_id": "requirement_spec:stale",
                            "artifact": pending["artifact"],
                            "artifact_revision": pending["artifactRevision"],
                            "action": "confirm",
                            "request": "正确，继续规划",
                        }
                    ),
                    config=config,
                    stream_mode="updates",
                )
            ]

    async def test_design_change_does_not_reintroduce_authorization_configuration_state(
        self,
    ) -> None:
        """设计变更不再创建已移除的权限配置追问状态。"""

        graph = _interrupt_test_graph()
        config = {"configurable": {"thread_id": "planning-design-change-auth-reset"}}
        _ = [
            chunk
            async for chunk in graph.astream(
                {},
                config=config,
                stream_mode="updates",
            )
        ]
        snapshot = await graph.aget_state(config)
        pending = snapshot.tasks[0].interrupts[0].value

        _ = [
            chunk
            async for chunk in graph.astream(
                Command(
                    resume={
                        "gateId": pending["gateId"],
                        "artifact": pending["artifact"],
                        "artifactRevision": pending["artifactRevision"],
                        "action": "design_change",
                        "request": "我想添加登录功能",
                        "conversationTarget": "requirements",
                    }
                ),
                config=config,
                stream_mode="updates",
            )
        ]

        updated = await graph.aget_state(config)
        self.assertNotIn("authorization_config_conflict", updated.values)
        self.assertEqual(updated.values["design_conversation_target"], "requirements")

    async def test_same_artifact_can_be_revised_twice_before_confirmation(self) -> None:
        """同一产物连续二次修订时应生成新门禁，并只确认最后一个版本。"""

        graph = _interrupt_test_graph()
        config = {"configurable": {"thread_id": "planning-revise-twice"}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]

        revisions: list[dict] = []
        for request in ("增加审批角色", "审批角色改为财务复核员"):
            snapshot = await graph.aget_state(config)
            pending = snapshot.tasks[0].interrupts[0].value
            revisions.append(pending)
            _ = [
                chunk
                async for chunk in graph.astream(
                    Command(
                        resume={
                            "gateId": pending["gateId"],
                            "artifact": pending["artifact"],
                            "artifactRevision": pending["artifactRevision"],
                            "action": "revise",
                            "request": request,
                        }
                    ),
                    config=config,
                    stream_mode="updates",
                )
            ]

        latest = await graph.aget_state(config)
        latest_pending = latest.tasks[0].interrupts[0].value
        self.assertNotEqual(revisions[0]["gateId"], revisions[1]["gateId"])
        self.assertNotEqual(revisions[1]["gateId"], latest_pending["gateId"])
        self.assertEqual(
            latest.values["requirement_spec"]["name"],
            "审批角色改为财务复核员",
        )

        _ = [
            chunk
            async for chunk in graph.astream(
                Command(
                    resume={
                        "gateId": latest_pending["gateId"],
                        "artifact": latest_pending["artifact"],
                        "artifactRevision": latest_pending["artifactRevision"],
                        "action": "confirm",
                        "request": "确认，继续规划",
                    }
                ),
                config=config,
                stream_mode="updates",
            )
        ]

        completed = await graph.aget_state(config)
        self.assertEqual(completed.values["status"], "completed")
        self.assertFalse(completed.tasks)

    async def test_snapshot_projects_interrupt_as_confirmation_state(self) -> None:
        """冷启动恢复必须从 checkpoint interrupt 重建确认卡和等待状态。"""

        graph = _interrupt_test_graph()
        config = {"configurable": {"thread_id": "planning-recovery"}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]
        snapshot = await graph.aget_state(config)

        projected = project_application_planning_interrupt(
            dict(snapshot.values),
            snapshot,
        )

        self.assertEqual(projected["status"], "requires_user_input")
        self.assertEqual(projected["phase"], "requirement_document")
        self.assertEqual(
            projected["application_planning_interrupt"]["artifact"],
            "requirement_document",
        )

    async def test_ag_ui_runtime_uses_command_resume(self) -> None:
        """AG-UI 新 run 必须用 Command 恢复同一 thread，而不是重建 Graph 输入。"""

        graph = _interrupt_test_graph()
        thread_id = "planning-ag-ui-resume"
        config = {"configurable": {"thread_id": thread_id}}
        _ = [
            chunk
            async for chunk in graph.astream(
                {"resume_from": "product_planning"},
                config=config,
                stream_mode="updates",
            )
        ]
        snapshot = await graph.aget_state(config)
        pending = snapshot.tasks[0].interrupts[0].value

        async with _planning_workspace() as workspace:
            stream = build_workflow_ag_ui_stream(
                graph=graph,
                payload={
                    "threadId": thread_id,
                    "runId": "planning-ag-ui-run",
                    "message": "正确，继续规划",
                    "forwardedProps": {
                        "workspaceRoot": workspace,
                        "workflowScope": "application_planning",
                        "editorMode": "frontend",
                        "applicationPlanningInteraction": {
                            "gateId": pending["gateId"],
                            "artifact": pending["artifact"],
                            "artifactRevision": pending["artifactRevision"],
                            "action": "confirm",
                            "request": "正确，继续规划",
                        },
                    },
                },
            )
            frames = [frame async for frame in stream]

        completed = await graph.aget_state(config)
        self.assertTrue(frames)
        self.assertEqual(completed.values["status"], "completed")
        self.assertFalse(completed.tasks)

    async def test_existing_checkpoint_without_action_is_snapshot_only(self) -> None:
        """无 interaction/resume 的已有 planning checkpoint 只能读取，不能重跑 START。"""

        graph = _interrupt_test_graph()
        thread_id = "planning-snapshot-only"
        config = {"configurable": {"thread_id": thread_id}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]
        before = await graph.aget_state(config)

        class CountingGraph:
            """代理真实测试图并记录 runtime 是否错误调用 astream。"""

            def __init__(self) -> None:
                self.stream_calls = 0

            async def aget_state(self, graph_config):
                """读取底层真实 checkpoint。"""

                return await graph.aget_state(graph_config)

            async def astream(self, initial_state, *, config, stream_mode):
                """记录写运行；snapshot-only 场景不应进入这里。"""

                self.stream_calls += 1
                async for item in graph.astream(
                    initial_state,
                    config=config,
                    stream_mode=stream_mode,
                ):
                    yield item

        counting_graph = CountingGraph()
        async with _planning_workspace() as workspace:
            frames = [
                frame
                async for frame in build_workflow_ag_ui_stream(
                    graph=counting_graph,
                    payload={
                        "threadId": thread_id,
                        "runId": "planning-snapshot-run",
                        "message": "读取当前规划状态",
                        "forwardedProps": {
                            "workspaceRoot": workspace,
                            "workflowScope": "application_planning",
                            "editorMode": "frontend",
                        },
                    },
                )
            ]

        after = await graph.aget_state(config)
        self.assertEqual(counting_graph.stream_calls, 0)
        self.assertEqual(after.values, before.values)
        self.assertTrue(any('"type":"RUN_FINISHED"' in frame for frame in frames))
        self.assertFalse(any('"type":"RUN_ERROR"' in frame for frame in frames))

    async def test_template_failure_allows_reopening_a_completed_planning_step(self) -> None:
        """模板准备失败后，按选中步骤重签确认门，保留原清单并撤下确认回执。"""
        from app.graph.application_planning_workflow import build_application_planning_graph
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
        from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
        from app.services.application_config.repository import ApplicationConfigRepository
        from tests.test_merged_prd import setup_workspace

        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        thread_id = "edit-planning-after-template-failure"
        config = {"configurable": {"thread_id": thread_id}}
        async with _planning_workspace() as directory:
            workspace = str(Path(directory).resolve())
            setup_workspace(workspace)
            revision = ApplicationConfigRepository(workspace).load()["configRevision"]
            inputs = {"revision": revision, "items": [{"pageId": "products", "name": "查询商品", "purpose": "查询商品"}]}
            await graph.aupdate_state(config, {
                "workspace": workspace, "project_id": "app", "active_run_id": "confirmed-plan",
                "active_thread_id": thread_id, "technical_planning_step": 4, "technical_planning_inputs": inputs,
                "template_bootstrap": {"status": "failed", "error": "生成失败"},
                "application_planning_confirmation": {"confirmedAt": "2026-12-16T00:00:00Z"},
            }, as_node="template_reconcile")
            payload = {"threadId": thread_id, "runId": "edit-step", "forwardedProps": {
                "applicationPlanningRecovery": {"action": "edit_step", "workspaceRoot": workspace,
                    "applicationId": "app", "step": 2, "sourceRunId": "confirmed-plan"},
            }}
            frames = "".join([frame async for frame in build_application_page_planning_ag_ui_stream(
                graph=graph, payload=payload,
            )])
            snapshot = await graph.aget_state(config)
            gate = application_planning_interrupt_from_snapshot(snapshot)
            self.assertIsNotNone(gate, frames)
            self.assertEqual(gate["clarification"]["technicalPlanningStep"], 2)
            self.assertEqual(gate["clarification"]["technicalPlanningReachedStep"], 5)
            self.assertEqual(gate["clarification"]["planningInputs"], inputs)
            self.assertFalse(snapshot.values["template_bootstrap"])
            self.assertFalse(snapshot.values["application_planning_confirmation"])
            payload["runId"] = "return-to-review"
            payload["forwardedProps"]["applicationPlanningRecovery"].update(
                step=5, sourceRunId=snapshot.values["active_run_id"], gateId=gate["gateId"],
            )
            frames = "".join([frame async for frame in build_application_page_planning_ag_ui_stream(
                graph=graph, payload=payload,
            )])
            restored = await graph.aget_state(config)
            self.assertIsNone(application_planning_interrupt_from_snapshot(restored), frames)
            self.assertEqual(restored.values["technical_planning_inputs"], inputs)
            self.assertEqual(restored.values["template_bootstrap"]["error"], "生成失败")
            self.assertTrue(restored.values["application_planning_confirmation"])

    async def test_planning_entry_can_retry_after_valid_gate_action_is_rejected(self) -> None:
        """已签发的步骤门可跨展示投影变更恢复，真正过期的门仍不可重放。"""
        from unittest.mock import patch

        from app.graph.application_planning_interrupts import application_planning_review_payload
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
        from app.services.application_config.repository import ApplicationConfigRepository
        from tests.test_merged_prd import setup_workspace

        graph = _planning_stage_entry_test_graph()
        thread_id = "planning-entry-retry"
        config = {"configurable": {"thread_id": thread_id}}

        def payload_before_projection_change(state, node_name):
            """模拟当前步骤的确认卡在展示字段更新前已经签发。"""
            payload = application_planning_review_payload(state, node_name)
            if node_name == "planning_stage_entry" and state.get("technical_planning_step") == 1:
                payload["gateId"] += "-issued"
                payload["artifactRevision"] = "issued-revision"
            return payload

        async def submit(workspace, pending, action, run, answers=None):
            """沿现有 Workflow AG-UI 动作恢复中断。"""
            payload = _resume_payload(thread_id=thread_id, run_id=run, workspace=workspace,
                                      pending=pending, action=action)
            payload["forwardedProps"]["applicationPlanningInteraction"]["answers"] = answers or {}
            return "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])

        async def configure(workspace, pending, action, **values):
            """沿产品 AG-UI 路由操作当前技术配置，只传步骤门身份。"""
            return "".join([frame async for frame in build_application_page_planning_ag_ui_stream(
                graph=graph, payload={"threadId": thread_id, "runId": f"config-{action}", "forwardedProps": {
                    "technicalPlanningConfiguration": {"workspaceRoot": workspace, "applicationId": "app",
                        "gateId": pending["gateId"], "action": action, **values},
                }},
            )])

        async with _planning_workspace() as directory:
            workspace = str(Path(directory).resolve())
            setup_workspace(workspace)
            repository = ApplicationConfigRepository(workspace)
            current = repository.load()
            current.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            from app.services.application_config.schema import normalize_application_configuration
            repository.save(normalize_application_configuration(current))
            await graph.ainvoke({"workspace": workspace, "project_id": "app", "active_run_id": "initial",
                                 "ui_designs": {"confirmation_status": "skipped"}}, config)
            original = (await graph.aget_state(config)).tasks[0].interrupts[0].value
            rejected = await submit(workspace, original, "confirm", "invalid-enter")
            self.assertIn("只允许 action=enter_planning", rejected)
            with patch("app.graph.application_planning_interrupts.application_planning_review_payload",
                       side_effect=payload_before_projection_change):
                accepted = await submit(workspace, original, "enter_planning", "enter")
            self.assertNotIn('"type":"RUN_ERROR"', accepted)

            from app.services.data_sources import mutate_catalog

            mutate_catalog(
                workspace,
                action="create",
                source={"type": "external_api", "id": "ext-step1", "name": "示例域", "baseUrl": "http://localhost:8000"},
            )
            for step in range(1, 5):
                snapshot = await graph.aget_state(config)
                gate = snapshot.tasks[0].interrupts[0].value
                self.assertEqual(gate["clarification"]["technicalPlanningStep"], step)
                self.assertNotEqual(snapshot.values["phase"], "technical_planning")
                confirmation = {"step": step, **({"configurationChanged": True} if step == 1 else {})}
                if step == 1:
                    response = await configure(workspace, gate, "save", configRevision=1,
                                               values={"projectType": "frontend", "backendSourceId": "ext-step1", "menuRootPath": "/portal"})
                    self.assertIn('"completed"', response)
                    self.assertNotIn('"privateKey"', response)
                    self.assertEqual(repository.load()["engineering"], {
                        "type": "frontend", "backendSourceId": "ext-step1", "backendUrl": "http://localhost:8000",
                    })
                    self.assertEqual(repository.load()["menus"]["rootPath"], "/portal")
                    # 切回默认前后端（不传 projectType）时从 application.json 移除 engineering，且确认步骤仍正常通过。
                    revision_after_frontend = repository.load()["configRevision"]
                    default_resp = await configure(workspace, gate, "save", configRevision=revision_after_frontend,
                                                   values={"backendSourceId": "", "menuRootPath": "/page"})
                    self.assertIn('"completed"', default_resp)
                    self.assertNotIn("engineering", repository.load())
                    self.assertEqual(repository.load()["menus"]["rootPath"], "/page")
                if step == 2:
                    blocked = await configure(workspace, gate, "readBatch")
                    self.assertIn("请在当前技术规划步骤操作", blocked)
                    confirmation["items"] = [{"pageId": "independent", "name": "查询", "purpose": "查询列表"}]
                    stale = await submit(workspace, original, "enter_planning", "stale")
                    self.assertIn("已经过期", stale)
                if step == 3:
                    self.assertEqual(gate["clarification"]["planningInputs"]["items"][0]["name"], "查询")
                    # 浏览早先步骤可读取配置、生成清单建议，但不得切换挂起门或提前准备规划。
                    self.assertIn('"completed"', await configure(workspace, gate, "read"))
                    with patch("app.agents.main.planning_sources.suggest_inventory", return_value=[]):
                        self.assertIn('"completed"', await configure(workspace, gate, "inventory"))
                    self.assertIn("请在当前技术规划步骤操作", await configure(workspace, gate, "prepare"))
                    after_view = await graph.aget_state(config)
                    self.assertEqual(after_view.tasks[0].interrupts[0].value["gateId"], gate["gateId"])
                    self.assertEqual(after_view.values["technical_planning_step"], 3)
                    rules = "按关键词查询列表，无匹配时返回空列表。"
                    confirmation.update(sources=[{"kind": "compose", "rules": rules}], usage="")
                    blocked = await configure(workspace, gate, "startBatch", mode="generate", targets=[{"target": "查询"}])
                    self.assertIn("请在当前技术规划步骤操作", blocked)
                if step == 4:
                    from app.services.planning_contracts import parse_contract_markdown, scope
                    from app.services.technical_planning_inputs import Resource
                    from app.workspace.technical_plan_source import render_single_contract

                    source = Resource(kind="compose", rules=rules).model_dump()
                    _, _, stamp = scope(gate["clarification"]["planningInputs"], "查询", source, str(workspace))
                    auth = {"required": False}
                    endpoint = {"id": "todo.query", "name": "查询", "method": "GET", "path": "/api/todos",
                                "summary": "查询列表", "authentication": auth, "parameters": [], "error_codes": [],
                                "request_schema_ref": None, "response_schema_ref": "Result"}
                    group = {"id": "todo", "name": "待办", "base_path": "/api/todos", "entity_ids": [],
                             "authentication": auth, "endpoints": [endpoint], "schemas": {
                                 "Result": {"type": "object", "properties": {"title": {"type": "string"}}, "required": []}}}
                    markdown = render_single_contract(group)
                    record = {**parse_contract_markdown(markdown, "查询", False), "fingerprint": stamp}
                    # 通过独立 AG-UI 动作生成草稿，只有显式工作流确认才更新清单与步骤门。
                    from app.workspace.planning_contract_drafts import batch_store

                    state = {**snapshot.values, "active_thread_id": thread_id}
                    started = await configure(workspace, gate, "startBatch", mode="generate",
                                              targets=[{"target": "查询", "source": source}])
                    self.assertIn('"completed"', started)
                    with batch_store(state) as batch:
                        batch_id = batch.batchId
                    with patch("app.services.planning_contract_batches.run_item",
                               return_value={"contract": record, "source": source}) as model:
                        generated = await configure(workspace, gate, "processBatchItem", target="查询", batchId=batch_id)
                        for event in ("RUN_STARTED", "technical-planning-configuration", "STATE_SNAPSHOT", "RUN_FINISHED"):
                            self.assertIn(event, generated)
                        self.assertIn('"ready"', generated)
                        restored = await configure(workspace, gate, "readBatch")
                        self.assertIn('"ready"', restored)
                        model.assert_called_once()
                    with batch_store(state) as batch:
                        selection = {"target": "查询", "draftId": batch.entries["查询"].draftId}
                    self.assertNotIn("查询", state["technical_planning_inputs"]["contracts"])
                    result = await submit(workspace, gate, "confirm_planning_step", "confirm-selected",
                                          {"technicalPlanningStep": {"step": 4, "selections": [selection], "usage": ""}})
                    self.assertNotIn('"type":"RUN_ERROR"', result)
                    gate = (await graph.aget_state(config)).tasks[0].interrupts[0].value
                    self.assertEqual(gate["clarification"]["technicalPlanningStep"], 4)
                    self.assertIn("查询", gate["clarification"]["planningInputs"]["contracts"])
                    discarded = await submit(workspace, gate, "confirm_planning_step", "discard-api",
                                             {"technicalPlanningStep": {"step": 4, "discardContract": "查询"}})
                    self.assertNotIn('"type":"RUN_ERROR"', discarded)
                    gate = (await graph.aget_state(config)).tasks[0].interrupts[0].value
                    planning = gate["clarification"]
                    self.assertEqual(planning["technicalPlanningStep"], 4)
                    self.assertNotIn("查询", planning["planningInputs"]["contracts"])
                    self.assertEqual(planning["planningInputs"]["sources"][0]["rules"], rules)
                    # 放弃后可使用保留的来源重新确认契约，仍停留在本步骤。
                    await submit(workspace, gate, "confirm_planning_step", "confirm-api",
                                 {"technicalPlanningStep": {**confirmation, "sources": [source], "usage": "", "target": "查询", "contract": record}})
                    gate = (await graph.aget_state(config)).tasks[0].interrupts[0].value
                    self.assertEqual(gate["clarification"]["technicalPlanningStep"], 4)
                    self.assertIn("查询", gate["clarification"]["planningInputs"]["contracts"])
                    self.assertEqual(gate["clarification"]["planningInputs"]["sources"][0]["kind"], "compose")
                    self.assertEqual(gate["clarification"]["planningInputs"]["sources"][0]["rules"], rules)
                    response = await configure(workspace, gate, "prepare")
                    self.assertIn('"completed"', response)
                result = await submit(workspace, gate, "confirm_planning_step", f"step-{step}",
                                      {"technicalPlanningStep": confirmation})
                self.assertNotIn('"type":"RUN_ERROR"', result)
            completed = await graph.aget_state(config)
            self.assertEqual(completed.values["status"], "completed")
            self.assertEqual(completed.values["active_run_id"], "step-4")
            self.assertNotIn("note", completed.values["technical_planning_inputs"])
            self.assertFalse(completed.tasks)

    async def test_frontend_only_keeps_full_planning_steps(self) -> None:
        """纯前端工程在第 1 步保存后仍完整经过步骤 2、3、4，与前后端模式保持一致。"""
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
        from app.services.application_config.repository import ApplicationConfigRepository
        from app.services.application_config.schema import normalize_application_configuration
        from app.services.planning_contracts import parse_contract_markdown, scope
        from app.workspace.technical_plan_source import render_single_contract
        from app.services.technical_planning_inputs import Resource
        from tests.test_merged_prd import setup_workspace

        graph = _planning_stage_entry_test_graph()
        thread_id = "planning-entry-frontend-only"
        config = {"configurable": {"thread_id": thread_id}}

        async def submit(workspace, pending, action, run, answers=None):
            """沿现有 Workflow AG-UI 动作恢复中断。"""
            payload = _resume_payload(thread_id=thread_id, run_id=run, workspace=workspace,
                                      pending=pending, action=action)
            payload["forwardedProps"]["applicationPlanningInteraction"]["answers"] = answers or {}
            return "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])

        async def configure(workspace, pending, action, **values):
            """沿产品 AG-UI 路由操作当前技术配置，只传步骤门身份。"""
            return "".join([frame async for frame in build_application_page_planning_ag_ui_stream(
                graph=graph, payload={"threadId": thread_id, "runId": f"fe-config-{action}", "forwardedProps": {
                    "technicalPlanningConfiguration": {"workspaceRoot": workspace, "applicationId": "app",
                        "gateId": pending["gateId"], "action": action, **values},
                }},
            )])

        async with _planning_workspace() as directory:
            workspace = str(Path(directory).resolve())
            setup_workspace(workspace)
            repository = ApplicationConfigRepository(workspace)
            current = repository.load()
            current.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            repository.save(normalize_application_configuration(current))
            await graph.ainvoke({"workspace": workspace, "project_id": "app", "active_run_id": "initial",
                                 "ui_designs": {"confirmation_status": "skipped"}}, config)
            original = (await graph.aget_state(config)).tasks[0].interrupts[0].value
            self.assertNotIn('"type":"RUN_ERROR"', await submit(workspace, original, "enter_planning", "enter"))

            from unittest.mock import patch

            external_source = {
                "kind": "external",
                "sourceId": "ext-mall",
                "directoryId": "dir-default",
                "operationId": "op-products",
            }
            external_op = {
                "sourceName": "商品服务",
                "operation": {"name": "商品列表", "method": "GET", "path": "/products"},
                "fields": [
                    {"section": "response_body", "path": "product_name", "type": "string", "required": True, "description": "商品名称"},
                ],
            }
            from app.services.data_sources import mutate_catalog

            mutate_catalog(
                workspace,
                action="create",
                source={"type": "external_api", "id": "ext-mall", "name": "商品服务", "baseUrl": "http://api.example.com"},
            )
            with patch("app.services.api_design.load_external_operation", return_value=external_op):
                for step in range(1, 5):
                    snapshot = await graph.aget_state(config)
                    gate = snapshot.tasks[0].interrupts[0].value
                    self.assertEqual(gate["clarification"]["technicalPlanningStep"], step)
                    confirmation = {"step": step, **({"configurationChanged": True} if step == 1 else {})}
                    if step == 1:
                        response = await configure(workspace, gate, "save", configRevision=1,
                                                   values={"projectType": "frontend", "backendSourceId": "ext-mall", "menuRootPath": "/page"})
                        self.assertIn('"completed"', response)
                        self.assertEqual(repository.load()["engineering"], {
                            "type": "frontend", "backendSourceId": "ext-mall", "backendUrl": "http://api.example.com",
                        })
                    elif step == 2:
                        self.assertTrue(gate["clarification"]["planningInputs"]["frontendOnly"])
                        self.assertNotIn("frontend", gate["clarification"]["planningInputs"])
                        confirmation["items"] = [{"pageId": "independent", "name": "查询商品", "purpose": "分页查询商品"}]
                    elif step == 3:
                        self.assertTrue(gate["clarification"]["planningInputs"]["frontendOnly"])
                        self.assertEqual(gate["clarification"]["planningInputs"]["items"][0]["name"], "查询商品")
                        confirmation.update(sources=[external_source], usage="")
                        source = Resource.model_validate(external_source).model_dump()
                        _, _, stamp = scope(
                            gate["clarification"]["planningInputs"], "查询商品", source, str(workspace),
                            frontend_only=True,
                        )
                        auth = {"required": False}
                        endpoint = {"id": "products.get", "name": "查询商品", "method": "GET", "path": "/products",
                                    "summary": "分页查询商品", "authentication": auth, "parameters": [], "error_codes": [],
                                    "request_schema_ref": None, "response_schema_ref": "Result"}
                        group = {"id": "products", "name": "商品", "base_path": "/products", "entity_ids": [],
                                 "authentication": auth, "endpoints": [endpoint], "schemas": {
                                     "Result": {"type": "object", "properties": {"product_name": {"type": "string"}}, "required": []}}}
                        markdown = render_single_contract(group)
                        record = {**parse_contract_markdown(markdown, "查询商品", False), "fingerprint": stamp}
                        # 纯前端模式拒绝非外部 API 来源。
                        bad_result = await submit(workspace, gate, "confirm_planning_step", "fe-reject-compose",
                                                  {"technicalPlanningStep": {"step": 3, "sources": [{"kind": "compose"}],
                                                                             "usage": ""}})
                        self.assertIn("纯前端模式仅支持选择外部 API", bad_result)
                    elif step == 4:
                        await submit(workspace, gate, "confirm_planning_step", "fe-confirm-api",
                                     {"technicalPlanningStep": {**confirmation, "sources": [external_source], "usage": "", "target": "查询商品", "contract": record}})
                        gate = (await graph.aget_state(config)).tasks[0].interrupts[0].value
                        self.assertEqual(gate["clarification"]["technicalPlanningStep"], 4)
                        self.assertIn("查询商品", gate["clarification"]["planningInputs"]["contracts"])
                        self.assertEqual(gate["clarification"]["planningInputs"]["sources"][0]["kind"], "external")
                        self.assertIn('"completed"', await configure(workspace, gate, "prepare"))
                    result = await submit(workspace, gate, "confirm_planning_step", f"fe-step-{step}",
                                          {"technicalPlanningStep": confirmation})
                    self.assertNotIn('"type":"RUN_ERROR"', result)

            completed = await graph.aget_state(config)
            self.assertEqual(completed.values["status"], "completed")
            self.assertNotIn("note", completed.values["technical_planning_inputs"])
            self.assertNotIn("frontend", completed.values["technical_planning_inputs"])
            self.assertFalse(completed.tasks)

    async def test_confirm_database_before_inventory(self) -> None:
        """确认时注册，明确失败可重试，成功后重用绑定并锁定数据库类型。"""
        from unittest.mock import patch
        from app.services.application_config.repository import ApplicationConfigRepository
        from app.services.managed_database_client import ManagedDatabaseRegistrationError
        from app.services.technical_planning_configuration import (
            TechnicalConfiguration, save_technical_configuration, technical_configuration_view, validate_step_confirmation,
        )
        from tests.test_merged_prd import setup_workspace

        async with _planning_workspace() as directory:
            root = Path(directory).resolve()
            setup_workspace(str(root))
            repo = ApplicationConfigRepository(root)
            config = repo.load()
            config.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            from app.services.application_config.schema import normalize_application_configuration
            config = normalize_application_configuration(config)
            repo.save(config)
            state = {"workspace": str(root)}
            builtin = TechnicalConfiguration(useBuiltin=True)
            with self.assertRaisesRegex(ValueError, "数据库类型"):
                save_technical_configuration(root, config, builtin, {**state, "technical_planning_visited_step": 2})
            answers = {"technicalPlanningStep": {"step": 1, "configurationChanged": True}}
            with patch("app.services.managed_database_registration.ManagedDatabaseClient") as client:
                client.return_value.register.side_effect = [
                    ManagedDatabaseRegistrationError("失败"),
                    {"status": "REGISTERED", "datasourceKey": "abcdef123456", "datasourceId": 1},
                ]
                with self.assertRaisesRegex(ValueError, "注册失败"):
                    save_technical_configuration(root, config, builtin, state)
                with self.assertRaisesRegex(ValueError, "模拟数据库注册"):
                    validate_step_confirmation(state, 1, answers)
                saved = save_technical_configuration(root, repo.load(), builtin, state)
                validate_step_confirmation(state, 1, answers)
                self.assertTrue(technical_configuration_view(root, saved, state)["lockedCapabilities"]["database"])
                save_technical_configuration(root, saved, builtin, state)
                self.assertEqual(client.return_value.register.call_count, 2)
                with self.assertRaisesRegex(ValueError, "数据库类型"):
                    save_technical_configuration(root, saved, TechnicalConfiguration(), state)

    async def test_engineering_type_locks_after_plan_generation_and_iteration(self) -> None:
        """第四步生成规划后及发布/新迭代后，工程类型锁定不可切换，纯前端后端域仍可修改。"""
        from app.branding import WORKSPACE_ARTIFACT_DIR
        from app.services.application_config.repository import ApplicationConfigRepository
        from app.services.application_config.schema import normalize_application_configuration
        from app.services.technical_plan_carryover import write_technical_plan_carryover
        from app.services.technical_planning_configuration import (
            TechnicalConfiguration,
            is_engineering_type_locked,
            save_technical_configuration,
            technical_configuration_view,
        )
        from app.services.template_state import template_state_path
        from tests.test_merged_prd import setup_workspace

        async with _planning_workspace() as directory:
            root = Path(directory).resolve()
            setup_workspace(str(root))
            repository = ApplicationConfigRepository(root)
            current = repository.load()
            current.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            repository.save(normalize_application_configuration(current))

            from app.services.data_sources import mutate_catalog

            mutate_catalog(
                root,
                action="create",
                source={"type": "external_api", "id": "ext-a", "name": "域A", "baseUrl": "http://api.example.com"},
            )
            mutate_catalog(
                root,
                action="create",
                source={"type": "external_api", "id": "ext-b", "name": "域B", "baseUrl": "http://api2.example.com"},
            )

            # 1. 首轮生成规划前未锁定，可自由在默认前后端与纯前端间切换，并可调整页面根路由。
            config = repository.load()
            self.assertFalse(is_engineering_type_locked(root, {}))
            self.assertFalse(technical_configuration_view(root, config, {})["lockedCapabilities"]["engineering"])
            config = save_technical_configuration(
                root,
                config,
                TechnicalConfiguration(projectType="frontend", backendSourceId="ext-a", menuRootPath="/portal"),
                {},
            )
            self.assertEqual(config["engineering"], {
                "type": "frontend", "backendSourceId": "ext-a", "backendUrl": "http://api.example.com",
            })
            self.assertEqual(config["menus"]["rootPath"], "/portal")
            config = save_technical_configuration(root, config, TechnicalConfiguration(menuRootPath="/page"), {})
            self.assertNotIn("engineering", config)
            self.assertEqual(config["menus"]["rootPath"], "/page")
            config = save_technical_configuration(
                root,
                config,
                TechnicalConfiguration(projectType="frontend", backendSourceId="ext-a", menuRootPath="/page"),
                {},
            )

            # 2. 仅 checkpoint 存在已生成技术规划时立即锁定工程类型与页面根路由。
            state_with_plan = {"technical_plan": {"architecture": {"frontend": "React"}}}
            self.assertTrue(technical_configuration_view(root, config, state_with_plan)["lockedCapabilities"]["engineering"])
            with self.assertRaisesRegex(ValueError, "不允许修改工程类型"):
                save_technical_configuration(root, config, TechnicalConfiguration(), state_with_plan)
            with self.assertRaisesRegex(ValueError, "不允许修改页面根路由"):
                save_technical_configuration(
                    root,
                    config,
                    TechnicalConfiguration(projectType="frontend", backendSourceId="ext-a", menuRootPath="/locked"),
                    state_with_plan,
                )

            # 3. 第四步落盘草稿后回到第一步：禁止切换工程类型，但允许切换纯前端后端接口域。
            draft_path = root / WORKSPACE_ARTIFACT_DIR / "drafts" / "plans" / "technical-plan.json"
            draft_path.parent.mkdir(parents=True, exist_ok=True)
            draft_path.write_text('{"confirmation_status":"pending_user_confirmation"}\n', encoding="utf-8")
            self.assertTrue(technical_configuration_view(root, config, {})["lockedCapabilities"]["engineering"])
            with self.assertRaisesRegex(ValueError, "不允许修改工程类型"):
                save_technical_configuration(root, config, TechnicalConfiguration(), {})
            config = save_technical_configuration(
                root,
                config,
                TechnicalConfiguration(projectType="frontend", backendSourceId="ext-b", menuRootPath="/page"),
                {},
            )
            self.assertEqual(config["engineering"], {
                "type": "frontend", "backendSourceId": "ext-b", "backendUrl": "http://api2.example.com",
            })
            draft_path.unlink()

            # 4. 发起新迭代清空 drafts/plans 后，只要保留 carryover、template-state 或 AGENTS.md 仍锁定。
            from app.workspace.technical_plan_source import render_source

            carried_plan = {
                "architecture": {"frontend": "React", "backend": "Spring Boot", "data": "MySQL"},
                "entities": [], "api_contracts": [], "pages": [],
            }
            write_technical_plan_carryover(
                root, source_branch="v1_0", plan=carried_plan, markdown=render_source(carried_plan)
            )
            self.assertTrue(is_engineering_type_locked(root, {}))
            with self.assertRaisesRegex(ValueError, "不允许修改工程类型"):
                save_technical_configuration(root, config, TechnicalConfiguration(), {})
            write_technical_plan_carryover(root, source_branch="v1_0", plan=None)
            self.assertFalse(is_engineering_type_locked(root, {}))

            agents_path = root / WORKSPACE_ARTIFACT_DIR / "AGENTS.md"
            agents_path.write_text("# 迭代上下文\n", encoding="utf-8")
            self.assertTrue(is_engineering_type_locked(root, {}))
            agents_path.unlink()

            # 5. 物化模板（即便无后端扩展）后，前后端也不允许再切回纯前端。
            config = save_technical_configuration(root, config, TechnicalConfiguration(), {})
            tpl_state = template_state_path(root)
            tpl_state.parent.mkdir(parents=True, exist_ok=True)
            tpl_state.write_text(
                '{"schemaVersion":3,"templateRevision":"2026.12.15.2","requested":{},"effective":{},"installedArtifacts":{},"managedContributions":{}}\n',
                encoding="utf-8",
            )
            self.assertTrue(technical_configuration_view(root, config, {})["lockedCapabilities"]["engineering"])
            with self.assertRaisesRegex(ValueError, "不允许修改工程类型"):
                save_technical_configuration(
                    root,
                    config,
                    TechnicalConfiguration(projectType="frontend", backendSourceId="ext-a", menuRootPath="/page"),
                    {},
                )

    async def test_menu_root_path_syncs_product_and_ui_and_step3_enforces_bound_domain(self) -> None:
        """技术配置修改页面根路由后同步更新 product.json 与 ui-designs.json 摘要，纯前端步骤 3 拒绝跨接口域外部 API。"""
        import json
        from app.branding import WORKSPACE_ARTIFACT_DIR
        from app.services.application_config.repository import ApplicationConfigRepository
        from app.services.application_config.schema import normalize_application_configuration
        from app.services.data_sources import mutate_catalog
        from app.services.page_implementation_contract import _artifact_hash
        from app.services.technical_planning_configuration import (
            TechnicalConfiguration,
            save_technical_configuration,
        )
        from app.services.technical_planning_inputs import check_sources
        from app.workspace.prd_documents import persist_prd, prepare_prd, read_prd
        from tests.test_merged_prd import MARKDOWN, setup_workspace

        async with _planning_workspace() as directory:
            root = Path(directory).resolve()
            setup_workspace(str(root))
            repository = ApplicationConfigRepository(root)
            current = repository.load()
            current.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            repository.save(normalize_application_configuration(current))
            mutate_catalog(
                root,
                action="create",
                source={"type": "external_api", "id": "ext-bound", "name": "绑定域", "baseUrl": "https://bound.example.com"},
            )
            mutate_catalog(
                root,
                action="create",
                source={"type": "external_api", "id": "ext-other", "name": "其他域", "baseUrl": "https://other.example.com"},
            )
            artifact_dir = root / WORKSPACE_ARTIFACT_DIR
            persist_prd(artifact_dir, prepare_prd(artifact_dir, MARKDOWN, confirmed=True), promote=True)
            before_prd = read_prd(artifact_dir)
            ui_path = artifact_dir / "specs" / "ui-designs.json"
            ui_path.parent.mkdir(parents=True, exist_ok=True)
            ui_path.write_text(
                json.dumps({
                    "schema_version": "ui-manifest.v3",
                    "confirmation_status": "confirmed",
                    "product_plan_sha256": _artifact_hash(before_prd.plan),
                    "pages": [],
                }),
                encoding="utf-8",
            )

            save_technical_configuration(
                root,
                repository.load(),
                TechnicalConfiguration(projectType="frontend", backendSourceId="ext-bound", menuRootPath="/portal"),
                {},
            )
            after_prd = read_prd(artifact_dir)
            self.assertEqual(after_prd.index["menus"]["route_root_path"], "/portal")
            self.assertTrue(all(page["path"].startswith("/portal/") for page in after_prd.plan["pages"]))
            updated_ui = json.loads(ui_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_ui["product_plan_sha256"], _artifact_hash(after_prd.plan))

            # 纯前端步骤 3 仅允许引用已绑定的后端接口域下的外部 API。
            items = [{"pageId": "orders", "name": "查询新闻", "purpose": "获取列表"}]
            with self.assertRaisesRegex(ValueError, "已绑定后端接口域"):
                check_sources(
                    items,
                    [{"kind": "external", "sourceId": "ext-other", "directoryId": "d1", "operationId": "op1"}],
                    frontend_only=True,
                    backend_source_id="ext-bound",
                )
            check_sources(
                items,
                [{"kind": "external", "sourceId": "ext-bound", "directoryId": "d1", "operationId": "op1"}],
                frontend_only=True,
                backend_source_id="ext-bound",
            )

    async def test_stale_gate_fails_before_revision_started_projection(self) -> None:
        """旧修订 gate 必须在首个 workflow 投影前失败，不能伪造修订开始状态。"""

        graph = _interrupt_test_graph()
        thread_id = "planning-stale-runtime"
        config = {"configurable": {"thread_id": thread_id}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]
        snapshot = await graph.aget_state(config)
        pending = snapshot.tasks[0].interrupts[0].value

        async with _planning_workspace() as workspace:
            frames = [
                frame
                async for frame in build_workflow_ag_ui_stream(
                    graph=graph,
                    payload=_resume_payload(
                        thread_id=thread_id,
                        run_id="planning-stale-runtime-run",
                        workspace=workspace,
                        pending=pending,
                        gate_id="requirement_spec:stale",
                        action="revise",
                        request="增加审批角色",
                    ),
                )
            ]

        self.assertTrue(any('"type":"RUN_ERROR"' in frame for frame in frames))
        self.assertTrue(any("已经过期" in frame for frame in frames))
        self.assertFalse(any('"workflow.run.started"' in frame for frame in frames))
        self.assertFalse(any('"design_change_submission":true' in frame for frame in frames))
        current = await graph.aget_state(config)
        self.assertTrue(current.tasks)

    async def test_identical_resumes_are_serialized_and_only_one_reaches_downstream(
        self,
    ) -> None:
        """同一 thread 的相同恢复提交只允许一个进入真实下游节点。"""

        downstream_count = [0]
        downstream_entered = asyncio.Event()
        release_downstream = asyncio.Event()
        graph = _counting_interrupt_test_graph(
            downstream_count,
            downstream_entered,
            release_downstream,
        )
        thread_id = "planning-concurrent-resume"
        config = {"configurable": {"thread_id": thread_id}}
        _ = [
            chunk
            async for chunk in graph.astream({}, config=config, stream_mode="updates")
        ]
        snapshot = await graph.aget_state(config)
        pending = snapshot.tasks[0].interrupts[0].value

        async def collect(run_id: str, workspace: str) -> list[str]:
            """消费一次 AG-UI 流，供并发恢复测试等待完整生命周期。"""

            return [
                frame
                async for frame in build_workflow_ag_ui_stream(
                    graph=graph,
                    payload=_resume_payload(
                        thread_id=thread_id,
                        run_id=run_id,
                        workspace=workspace,
                        pending=pending,
                    ),
                )
            ]

        async with _planning_workspace() as workspace:
            first_task = asyncio.create_task(collect("planning-concurrent-1", workspace))
            await asyncio.wait_for(downstream_entered.wait(), timeout=5)
            second_task = asyncio.create_task(
                collect("planning-concurrent-2", workspace)
            )
            await asyncio.sleep(0)
            release_downstream.set()
            first_frames, second_frames = await asyncio.gather(
                first_task,
                second_task,
            )

        self.assertEqual(downstream_count[0], 1)
        self.assertFalse(any('"type":"RUN_ERROR"' in frame for frame in first_frames))
        self.assertTrue(any('"type":"RUN_ERROR"' in frame for frame in second_frames))
        self.assertTrue(
            any("没有可恢复的审阅中断" in frame or "已经过期" in frame for frame in second_frames)
        )
        completed = await graph.aget_state(config)
        self.assertEqual(completed.values["status"], "completed")
        self.assertFalse(completed.tasks)

    async def test_requirement_authorization_auto_detection_and_planning_propagation(self) -> None:
        """需求含权限规则时第一步透出能力信号、前后端自备库强制开启，且二三步注入角色与权限语义。"""
        import json
        from app.agents.main.planning_contract_prompt import contract_context
        from app.agents.main.planning_sources import _inventory_context
        from app.branding import WORKSPACE_ARTIFACT_DIR
        from app.services.application_config.repository import ApplicationConfigRepository
        from app.services.application_config.schema import normalize_application_configuration
        from app.services.data_sources import mutate_catalog
        from app.services.planning_contracts import _endpoint_authorization_context
        from app.services.technical_planning_configuration import (
            TechnicalConfiguration,
            check_planning_configuration,
            save_technical_configuration,
            technical_configuration_view,
        )
        from app.services.technical_planning_inputs import inventory
        from tests.test_merged_prd import setup_workspace

        spec = {
            "user_roles": [
                {"id": "admin", "name": "管理员", "description": "查看系统时间并维护配置"},
            ],
            "authorization_requirements": {
                "restrictedPages": [
                    {
                        "ruleId": "rule-page-time",
                        "name": "系统时间",
                        "description": "仅管理员可进入系统时间页面",
                        "targetPageId": "system_time",
                        "defaultGrantedRoleIds": ["admin"],
                        "sourceRefs": ["L10"],
                    }
                ],
                "restrictedOperations": [
                    {
                        "ruleId": "rule-op-refresh",
                        "name": "刷新时间",
                        "description": "仅管理员可手动刷新",
                        "defaultGrantedRoleIds": ["admin"],
                        "sourceRefs": ["L11"],
                    }
                ],
            },
        }
        product_plan = {
            "pages": [
                {
                    "pageId": "system_time",
                    "name": "系统时间",
                    "path": "/page/system-time",
                    "goal": "查看后端系统时间",
                    "actions": [
                        {
                            "actionId": "refresh_time",
                            "name": "刷新时间",
                            "description": "重新拉取系统时间",
                            "behavior": {"type": "business", "expectedResult": "更新当前时间"},
                            "requiresConfirmation": False,
                        }
                    ],
                }
            ],
            "authorizationTargets": {
                "pageRules": [{"ruleId": "rule-page-time", "pageId": "system_time"}],
                "operationRules": [
                    {
                        "ruleId": "rule-op-refresh",
                        "pageId": "system_time",
                        "actionId": "refresh_time",
                        "mode": "hidden",
                    }
                ],
            },
        }

        async with _planning_workspace() as directory:
            root = Path(directory).resolve()
            setup_workspace(str(root))
            repo = ApplicationConfigRepository(root)
            config = normalize_application_configuration(repo.load())
            config.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
            repo.save(config)

            # 无权限规则时返回 False。
            empty_view = technical_configuration_view(root, config, {"workspace": str(root)})
            self.assertEqual(
                empty_view["requirementCapabilities"],
                {"authorizationRequired": False, "pageRuleCount": 0, "operationRuleCount": 0},
            )

            # state 携带需求权限时返回 True 及准确计数。
            state = {"workspace": str(root), "requirement_spec": spec, "product_plan": product_plan}
            state_view = technical_configuration_view(root, config, state)
            self.assertEqual(
                state_view["requirementCapabilities"],
                {"authorizationRequired": True, "pageRuleCount": 1, "operationRuleCount": 1},
            )

            # state 缺失需求时回读磁盘 specs/product.json 同样识别权限规则。
            specs_dir = root / WORKSPACE_ARTIFACT_DIR / "specs"
            specs_dir.mkdir(parents=True, exist_ok=True)
            (specs_dir / "product.json").write_text(
                json.dumps({"authorizationTargets": product_plan["authorizationTargets"]}, ensure_ascii=False),
                encoding="utf-8",
            )
            disk_view = technical_configuration_view(root, config, {"workspace": str(root)})
            self.assertEqual(
                disk_view["requirementCapabilities"],
                {"authorizationRequired": True, "pageRuleCount": 1, "operationRuleCount": 1},
            )

            # 自备数据库前后端工程关闭权限控制时，第一步保存与放行均必须拦截。
            with self.assertRaisesRegex(ValueError, "开启权限控制"):
                save_technical_configuration(root, config, TechnicalConfiguration(useBuiltin=False), state)
            with self.assertRaisesRegex(ValueError, "开启权限控制"):
                check_planning_configuration(config, state, 1)

            # 纯前端工程即使需求包含权限规则，第一步保存与放行也不阻塞。
            mutate_catalog(
                root,
                action="create",
                source={
                    "type": "external_api",
                    "id": "ext-time",
                    "name": "时间服务",
                    "baseUrl": "http://127.0.0.1:9000",
                },
            )
            frontend_saved = save_technical_configuration(
                root,
                config,
                TechnicalConfiguration(projectType="frontend", backendSourceId="ext-time"),
                state,
            )
            self.assertEqual((frontend_saved.get("engineering") or {}).get("type"), "frontend")
            self.assertFalse(frontend_saved["auth"]["enable"])
            self.assertFalse(frontend_saved["authorization"]["enabled"])
            check_planning_configuration(frontend_saved, state, 1)

            # 切回前后端工程并开启一号通登录与权限控制后，自备数据库正常保存与放行。
            enabled_values = TechnicalConfiguration(
                useBuiltin=False,
                loginEnabled=True,
                authorizationEnabled=True,
                yht={
                    "clientId": "test-client",
                    "privateKey": "test-private",
                    "publicKey": "test-public",
                    "centerPublicKey": "test-center",
                },
                administratorSubjects=["00123456/张三"],
                authorizationApi={"baseUrl": "http://localhost/api", "viewId": "view-1"},
            )
            saved = save_technical_configuration(root, frontend_saved, enabled_values, state)
            self.assertTrue(saved["auth"]["enable"])
            self.assertTrue(saved["authorization"]["enabled"])
            check_planning_configuration(saved, state, 1)

            # 第二步：受控页面/操作接口在权限开启时自动默认 requiresLogin=True，确认拒绝公开访问。
            raw_items = [
                {
                    "pageId": "system_time",
                    "name": "获取系统时间",
                    "purpose": "获取后端系统当前时间",
                    "initialLoad": True,
                    "requiresLogin": None,
                    "trigger": "进入页面及点击刷新",
                    "bindings": [{"actionId": "refresh_time", "stepId": None}],
                }
            ]
            suggested = inventory(state, raw_items, login_enabled=True, authorization_enabled=True, confirm=False)
            self.assertTrue(suggested[0]["requiresLogin"])
            with self.assertRaisesRegex(ValueError, "登录后访问"):
                inventory(
                    state,
                    [{**raw_items[0], "requiresLogin": False}],
                    login_enabled=True,
                    authorization_enabled=True,
                    confirm=True,
                )
            confirmed = inventory(
                state,
                [{**raw_items[0], "requiresLogin": True}],
                login_enabled=True,
                authorization_enabled=True,
                confirm=True,
            )
            inv_prompt = _inventory_context(state, [], "", True, authorization_enabled=True)
            self.assertIn("应用权限控制：开启", inv_prompt)
            self.assertIn("角色与权限规则", inv_prompt)
            self.assertIn("管理员 (admin)", inv_prompt)

            # 第四步：单接口契约上下文包含访问与权限要求；纯前端不注入后端权限提示。
            matched_auth = _endpoint_authorization_context(state, confirmed, authorization_enabled=True)
            self.assertEqual(len(matched_auth), 2)
            ctx = {
                "target": "获取系统时间",
                "kind": "table",
                "items": confirmed,
                "pages": [{"pageId": "system_time", "name": "系统时间"}],
                "resources": [],
                "directory": [],
                "feedback": "",
                "history": "",
                "inferred": set(),
                "requiresLogin": True,
                "authorization": matched_auth,
                "usageRules": "按当前应用对应的时区返回时间。",
            }
            fullstack_prompt = contract_context(ctx, frontend_only=False)
            self.assertIn("## 访问与权限要求", fullstack_prompt)
            self.assertNotIn("按当前应用对应的时区返回时间。", fullstack_prompt)
            self.assertIn("需要登录：是", fullstack_prompt)
            self.assertIn("管理员 (admin)", fullstack_prompt)
            frontend_only_prompt = contract_context(ctx, frontend_only=True)
            self.assertNotIn("## 访问与权限要求", frontend_only_prompt)
            self.assertNotIn("按当前应用对应的时区返回时间。", frontend_only_prompt)

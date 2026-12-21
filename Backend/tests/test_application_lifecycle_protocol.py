from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.domain.application_lifecycle import (
    ApplicationLifecycle,
    ApplicationLifecycleStage,
    ApplicationLifecycleStatus,
    WorkbenchExecutionStatus,
)
from app.protocols.application_lifecycle import (
    application_lifecycle_capabilities,
    build_application_lifecycle_ag_ui_stream,
)
from app.persistence.checkpoints import close_workflow_checkpointer, workflow_checkpointer
from app.services.application_lifecycle import (
    application_lifecycle_path,
    create_application_lifecycle,
    start_workbench_execution,
    update_workbench_execution,
    write_application_lifecycle,
)
from app.services.preview_runtime_guard import claim_maintenance, release_maintenance
from app.workspace.task_documents import (
    load_pending_build_task_plan,
    write_pending_build_task_plan_atomic,
)


class ApplicationLifecycleProtocolTests(unittest.TestCase):
    """验证独立 lifecycle 端点保持完整 AG-UI 动作契约。"""

    def test_summary_get_skips_recovery_and_keeps_ag_ui_lifecycle(self) -> None:
        """首页识别阶段只读持久化 lifecycle，不扫描 checkpoint 或制造确认动作。"""
        with tempfile.TemporaryDirectory() as directory:
            write_application_lifecycle(directory, create_application_lifecycle(application_id="summary", application_name="摘要"))
            async def collect() -> str:
                """消费只读摘要的完整标准事件流。"""
                return "".join([frame async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "summary-thread", "runId": "summary-run", "forwardedProps": {"applicationLifecycle": {
                        "action": "get", "workspaceRoot": directory, "includeRecovery": False}}})])
            with patch("app.protocols.application_lifecycle._current_planning_refresh", AsyncMock(side_effect=AssertionError("不读规划"))), \
                    patch("app.protocols.application_lifecycle.resolve_execution_recovery_projection", AsyncMock(side_effect=AssertionError("不读恢复"))), \
                    patch("app.protocols.application_lifecycle.application_lifecycle_payload", side_effect=AssertionError("不计算资格或工作区指纹")):
                frames = asyncio.run(collect())
        self.assertIn('"type":"RUN_STARTED"', frames)
        self.assertIn('"type":"RUN_FINISHED"', frames)
        self.assertIn('"status":"completed"', frames)
        self.assertNotIn('"executionRecovery"', frames)

    def test_workspace_attach_reuses_projection_only_in_same_request(self) -> None:
        """首次打开只查一次恢复索引，后续读取要重新查询，不能缓存失败或放行错误校准。"""
        with tempfile.TemporaryDirectory() as directory:
            write_application_lifecycle(directory, create_application_lifecycle(application_id="entry", application_name="入口"))

            async def collect(action: str) -> str:
                """读取打开及重试的完整 AG-UI 回执。"""
                return "".join([frame async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "control", "runId": action, "forwardedProps": {"applicationLifecycle": {
                        "action": action, "workspaceRoot": directory}}})])

            with patch("app.services.execution_recovery_projection.list_recovery_projection_candidates",
                       AsyncMock(side_effect=[OSError("index unavailable"), []])) as query:
                first = asyncio.run(collect("workspace_attach"))
                self.assertIn('"workspaceReconciled":false', first)
                self.assertIn("RECOVERY_PROJECTION_READ_FAILED", first)
                self.assertIn('"type":"RUN_FINISHED"', first)
                query.assert_awaited_once()
                second = asyncio.run(collect("get"))
                self.assertNotIn("RECOVERY_PROJECTION_READ_FAILED", second)
                self.assertIn('"executionRecovery":', second)
                self.assertEqual(query.await_count, 2)

    def test_session_only_attach_keeps_identity_and_skips_workspace_scan(self) -> None:
        """已校准工作区仅执行本会话归属校准，完整投影仍随同一次回执返回。"""
        from app.protocols.application_lifecycle import ApplicationLifecycleAction
        with self.assertRaises(ValueError):
            ApplicationLifecycleAction(action="workspace_attach", workspaceRoot="/workspace", reconcileWorkspace=False)
        with self.assertRaises(ValueError):
            ApplicationLifecycleAction(action="get", workspaceRoot="/workspace", sessionId="owner", sessionThreadId="thread", includeRecovery=False)
        with tempfile.TemporaryDirectory() as directory:
            write_application_lifecycle(directory, create_application_lifecycle(application_id="scoped", application_name="会话"))
            async def collect() -> str:
                """读取校准后本会话的恢复投影。"""
                return "".join([frame async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "control", "runId": "read", "forwardedProps": {"applicationLifecycle": {
                        "action": "workspace_attach", "workspaceRoot": directory, "sessionId": "owner",
                        "sessionThreadId": "thread", "reconcileWorkspace": False}}})])
            with patch("app.protocols.application_lifecycle.reconcile_workspace_recovery", AsyncMock(side_effect=AssertionError("不重复扫描"))), \
                    patch("app.services.session_checkpoint_reconciliation.reconcile_session_checkpoint", AsyncMock(return_value=None)) as reconcile:
                frames = asyncio.run(collect())
                reconcile.assert_awaited_once_with(directory, session_id="owner", thread_id="thread")
        self.assertIn('"sessionDeferred":true', frames)
        self.assertIn('"sessionWorkflow":', frames)
        self.assertIn('"type":"RUN_FINISHED"', frames)

    def test_session_review_only_reads_upstream_documents_when_needed(self) -> None:
        """普通聊天不解析需求草稿，真正的规划审阅与待确认任务仍要严格核验。"""
        from app.domain.application_revision import ActiveFormalRevision
        from app.services.document_review_assets import project_document_review_availability
        from app.workspace.task_documents import build_task_plan_pending_json_path
        with tempfile.TemporaryDirectory(prefix="工作区 entry ") as directory:
            lifecycle = create_application_lifecycle(application_id="scoped", application_name="会话")
            write_application_lifecycle(directory, lifecycle)
            root = Path(directory) / ".devagentstudio"
            (root / "application.json").write_text('{"id":"scoped"}', encoding="utf-8")
            draft = root / "drafts" / "specs"
            draft.mkdir(parents=True, exist_ok=True)
            (draft / "product.md").write_bytes(b"# draft\r\n")
            (draft / "product.json").write_text("{}", encoding="utf-8")
            with patch("app.workspace.prd_documents.read_prd", side_effect=ValueError("需求索引不一致")) as read:
                self.assertIsNone(asyncio.run(project_document_review_availability(
                    directory, thread_id="chat", planning=False)))
                read.assert_not_called()
                blocked = {"status": "blocked", "message": "需求索引不一致"}
                self.assertEqual(asyncio.run(project_document_review_availability(
                    directory, thread_id="design", planning=True)), blocked)
                revision = ActiveFormalRevision(
                    changeId="revision", formalBranch="workbench_plan_revision", sourceThreadId="old-thread",
                    sourceRunId="old-run", request="补充技术说明", target={"type": "application"},
                    impactInteractionId="impact", planningThreadId="old-thread", status="awaiting_user",
                    currentArtifact="technical-plan",
                )
                with patch("app.services.document_review_assets.load_application_lifecycle",
                           return_value=lifecycle.model_copy(update={"active_formal_revision": revision})):
                    self.assertEqual(asyncio.run(project_document_review_availability(
                        directory, thread_id="chat", planning=False)), blocked)
                path = build_task_plan_pending_json_path({"workspace": directory})
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
                self.assertEqual(asyncio.run(project_document_review_availability(
                    directory, thread_id="chat", planning=False)), blocked)
                self.assertEqual(read.call_count, 3)

    def test_capabilities_publish_dedicated_endpoint(self) -> None:
        """能力元数据应发布语义明确的独立 AG-UI 地址。"""

        capability = application_lifecycle_capabilities()

        self.assertEqual(capability["endpoint"], "/application-lifecycle/run")
        self.assertEqual(capability["transport"], "ag-ui-sse")
        self.assertEqual(capability["stateSnapshotKey"], "applicationLifecycle")
        self.assertEqual(
            capability["actions"],
            [
                "create",
                "initialize_application",
                "get",
                "bootstrap_template_generation",
                "retry_bootstrap_template_generation",
                "workspace_attach",
                "prepare_document_review",
                "release_session_pending",
                "cleanup_session_failed_executions",
                "prepare_session_deletion",
                "clear_development_session",
                "skip_entity_development",
                "register_managed_database",
                "end_planning_execution",
            ],
        )

    def test_get_projection_failure_keeps_lifecycle_and_explicit_read_error(self) -> None:
        """外层 Recovery 读取异常仍完成 AG-UI GET，但绝不发布成功空候选。"""
        with tempfile.TemporaryDirectory() as directory:
            write_application_lifecycle(directory, create_application_lifecycle(
                application_id="app-projection-failure", application_name="读取失败测试"))
            async def collect() -> str:
                """读取规范 AG-UI 全生命周期并核对公开错误。"""
                return "".join([frame async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "get-thread", "runId": "get-run", "forwardedProps": {
                        "applicationLifecycle": {"action": "get", "workspaceRoot": directory}
                    }})])
            with patch("app.protocols.application_lifecycle.resolve_execution_recovery_projection",
                       new=AsyncMock(side_effect=OSError("unavailable"))):
                frames = asyncio.run(collect())
        self.assertIn("RECOVERY_PROJECTION_READ_FAILED", frames)
        self.assertIn('"exceptionType":"OSError"', frames)
        self.assertIn('"reason":"unavailable"', frames)
        self.assertIn('"diagnosticId":', frames)
        self.assertNotIn('"traceback":', frames)
        self.assertIn('"status":"completed"', frames)
        self.assertIn('"type":"RUN_FINISHED"', frames)

    def test_release_session_pending_requires_session_id(self) -> None:
        """Session Pending 收口动作缺少合法 sessionId 时必须由协议拒绝。"""

        with tempfile.TemporaryDirectory() as directory:
            stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "release-thread",
                    "runId": "release-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "release_session_pending",
                            "workspaceRoot": directory,
                        }
                    },
                }
            )

            async def collect() -> str:
                """消费缺少 Session 身份的失败事件流。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())

        self.assertIn("release_session_pending", frames)
        self.assertIn("sessionId", frames)
        self.assertIn('"status":"failed"', frames)

    def test_release_session_pending_returns_recomputed_refresh(self) -> None:
        """owner 匹配时 AG-UI 应返回 released 标记和最新 idle planningRefresh。"""

        with tempfile.TemporaryDirectory() as directory:
            state = {"workspace": directory}
            write_pending_build_task_plan_atomic(
                state,
                {
                    "schema_version": "build-dag.v4",
                    "status": "ready",
                    "task_graph": {"validation": {"is_valid": True, "errors": []}},
                },
                owner_session_id="session-release",
                planning_run_id="planning-release",
                workflow_run_id="workflow-release",
                base_confirmed_plan_digest=None,
                input_fingerprint="a" * 64,
                build_execution_scope={"type": "application", "targetId": "application"},
                created_at="2026-09-16T00:00:00Z",
                planning_provenance={
                    "schema_version": "planning-provenance.v2",
                    "review_task_ids": [],
                    "platform_task_ids": [],
                    "new_task_ids": [],
                    "reused_task_ids": [],
                },
            )
            pending = load_pending_build_task_plan(state)
            assert pending is not None
            lifecycle = ApplicationLifecycle.model_validate(
                {
                    "application": {"id": "app-release", "name": "收口测试"},
                    "updatedAt": "2026-09-16T00:00:00Z",
                    "revision": 1,
                    "initialization": {
                        "stage": "ready_for_workbench",
                        "status": "completed",
                    },
                    "activeRunId": "workflow-release",
                    "activeExecutions": {
                        "workflow-release": {
                            "scope": "application",
                            "targetId": "application",
                            "threadId": "thread-release",
                            "runId": "workflow-release",
                            "phase": "prepare_build_tasks",
                            "status": "awaiting_user",
                            "pendingInteraction": {
                                "id": "pending-release",
                                "type": "task_plan_confirmation",
                                "basedOnRevision": 1,
                                "payload": {"mode": "build_task_plan_confirmation"},
                                "artifactRefs": [],
                                "createdAt": "2026-09-16T00:00:00Z",
                            },
                            "startedAt": "2026-09-16T00:00:00Z",
                            "updatedAt": "2026-09-16T00:00:00Z",
                        }
                    },
                }
            )
            write_application_lifecycle(directory, lifecycle)
            stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "release-request-thread",
                    "runId": "release-request-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "release_session_pending",
                            "workspaceRoot": directory,
                            "sessionId": "session-release",
                        }
                    },
                }
            )

            async def collect() -> str:
                """消费 Session Pending 收口的完整 AG-UI 事件流。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())

        self.assertIn('"sessionPendingReleased":true', frames)
        self.assertIn('"source":"none"', frames)
        self.assertIn('"status":"completed"', frames)
        self.assertNotIn('"executionRecovery":', frames)

    def test_cleanup_session_failed_executions_removes_execution_after_explicit_action(self) -> None:
        """Session 删除后的独立 action 应移除 failed execution 并返回最新 lifecycle。"""

        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-cleanup",
                application_name="收口测试",
            )
            lifecycle = lifecycle.model_copy(update={

            })
            write_application_lifecycle(directory, lifecycle)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="cleanup-thread",
                run_id="cleanup-run",
                phase="prepare_build_tasks",
                owner_session_id="session-cleanup",
            )
            update_workbench_execution(
                directory,
                run_id="cleanup-run",
                phase="prepare_build_tasks",
                status=WorkbenchExecutionStatus.FAILED,
            )
            stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "cleanup-request-thread",
                    "runId": "cleanup-request-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "cleanup_session_failed_executions",
                            "workspaceRoot": directory,
                            "sessionId": "session-cleanup",
                        }
                    },
                }
            )

            async def collect() -> str:
                """消费 Session failed execution cleanup 的完整事件流。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())
            saved = json.loads(
                application_lifecycle_path(directory).read_text(encoding="utf-8")
            )

        self.assertIn("cleanup_session_failed_executions", frames)
        self.assertIn('"status":"completed"', frames)
        self.assertNotIn("cleanup-run", saved["activeExecutions"])

    def test_prepare_session_deletion_removes_owned_checkpoint_only(self) -> None:
        """删除准备收口 owner execution 与目标 checkpoint，保留其它会话线程。"""

        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-delete-session", application_name="会话删除测试"
            )
            lifecycle = lifecycle.model_copy(update={

            })
            write_application_lifecycle(directory, lifecycle)
            start_workbench_execution(
                directory, scope="page", target_id="orders", page_id="orders",
                thread_id="owned-thread", run_id="owned-run",
                phase="build", owner_session_id="session-owned",
            )
            start_workbench_execution(
                directory, scope="page", target_id="customers", page_id="customers",
                thread_id="other-thread", run_id="other-run",
                phase="build", owner_session_id="session-other",
            )

            async def collect() -> tuple[str, list[tuple[str]]]:
                """在同一事件循环里构造 checkpoint、执行删除并读取结果。"""

                saver = await workflow_checkpointer(workspace=directory)
                for thread_id in ("owned-thread", "other-thread"):
                    type_tag, blob = saver.serde.dumps_typed(
                        {"channel_values": {"workspace": directory}}
                    )
                    await saver.conn.execute(
                        "INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, type, checkpoint, metadata) VALUES (?, '', 'one', ?, ?, '{}')",
                        (thread_id, type_tag, blob),
                    )
                await saver.conn.commit()
                stream = build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "request-thread", "runId": "request-run",
                    "forwardedProps": {"applicationLifecycle": {
                        "action": "prepare_session_deletion", "workspaceRoot": directory,
                        "sessionId": "session-owned", "sessionThreadId": "owned-thread",
                    }},
                })
                frames = "".join([frame async for frame in stream])
                cursor = await saver.conn.execute("SELECT thread_id FROM checkpoints ORDER BY thread_id")
                rows = await cursor.fetchall()
                await cursor.close()
                await close_workflow_checkpointer()
                return frames, rows

            frames, rows = asyncio.run(collect())
            saved = json.loads(application_lifecycle_path(directory).read_text(encoding="utf-8"))

        self.assertIn('"status":"completed"', frames)
        self.assertNotIn("owned-run", saved["activeExecutions"])
        self.assertIn("other-run", saved["activeExecutions"])
        self.assertNotIn("orders", saved["resourceLocks"]["pages"])
        self.assertEqual(saved["resourceLocks"]["pages"]["customers"]["runId"], "other-run")
        self.assertEqual(rows, [("other-thread",)])

    def test_create_action_emits_complete_ag_ui_lifecycle(self) -> None:
        """独立端点创建状态时应发送事件、快照和完成事件。"""

        with tempfile.TemporaryDirectory() as directory:
            stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "lifecycle-thread",
                    "runId": "lifecycle-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "create",
                            "workspaceRoot": directory,
                            "application": {
                                "id": "app-1",
                                "appName": "任务中心",
                            },
                        }
                    },
                }
            )

            async def collect() -> str:
                """消费独立 lifecycle 事件流并合并文本。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())
            saved = json.loads(
                application_lifecycle_path(directory).read_text(encoding="utf-8")
            )

        self.assertIn("application-lifecycle", frames)
        self.assertIn("RUN_STARTED", frames)
        self.assertIn("STATE_SNAPSHOT", frames)
        self.assertIn("RUN_FINISHED", frames)
        self.assertNotIn('initialization', saved)

    def test_create_action_rejects_another_application_without_writing(self) -> None:
        """创建动作命中其他应用时应失败，并保持原生命周期文件不变。"""

        with tempfile.TemporaryDirectory() as directory:
            original_stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "lifecycle-thread",
                    "runId": "lifecycle-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "create",
                            "workspaceRoot": directory,
                            "application": {"id": "app-1", "appName": "原应用"},
                        }
                    },
                }
            )

            async def collect_original() -> None:
                """创建测试中的原始生命周期。"""

                [frame async for frame in original_stream]

            asyncio.run(collect_original())

            conflicting_stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "new-thread",
                    "runId": "new-run",
                    "forwardedProps": {
                        "applicationLifecycle": {
                            "action": "create",
                            "workspaceRoot": directory,
                            "application": {"id": "app-2", "appName": "新应用"},
                        }
                    },
                }
            )

            async def collect_conflict() -> str:
                """消费冲突创建结果，确认动作以失败事件结束。"""

                return "".join([frame async for frame in conflicting_stream])

            frames = asyncio.run(collect_conflict())
            saved = json.loads(
                application_lifecycle_path(directory).read_text(encoding="utf-8")
            )

        self.assertIn("当前工作区已属于另一个应用", frames)
        self.assertEqual(saved["application"]["id"], "app-1")

    def test_removed_template_generation_action_fails_pydantic_validation(self) -> None:
        """旧 Renderer 下载回传动作必须被当前协议拒绝。"""

        with tempfile.TemporaryDirectory() as directory:
            stream = build_application_lifecycle_ag_ui_stream(
                payload={
                    "threadId": "template-thread",
                    "runId": "template-run",
                    "forwardedProps": {"applicationLifecycle": {"action": "prepare_template_generation", "workspaceRoot": directory}},
                }
            )

            async def collect_removed_action() -> str:
                """消费被 Pydantic 拒绝的旧动作事件流。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect_removed_action())

        self.assertIn("validation error", frames)

    def test_get_action_never_runs_workspace_attach(self) -> None:
        """get 仅返回已持久化生命周期，不能隐式接管或修复 Workspace。"""

        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            write_application_lifecycle(directory, lifecycle)
            with patch(
                "app.protocols.application_lifecycle.template_mutation_coordinator.attach_workspace"
            ) as attach_workspace:
                stream = build_application_lifecycle_ag_ui_stream(
                    payload={
                        "threadId": "lifecycle-thread",
                        "runId": "lifecycle-run",
                        "forwardedProps": {
                            "applicationLifecycle": {
                                "action": "get",
                                "workspaceRoot": directory,
                            }
                        },
                    }
                )

                async def collect() -> str:
                    """消费只读 get 事件流。"""

                    return "".join([frame async for frame in stream])

                frames = asyncio.run(collect())
                saved_extensions = json.loads(
                    application_lifecycle_path(directory).read_text(encoding="utf-8")
                ).get("extensions", {})

        attach_workspace.assert_not_called()
        self.assertIn("已读取应用生命周期", frames)
        self.assertIn('"workbenchProgress":{}', frames)
        self.assertNotIn("workbenchProgress", saved_extensions)

    def test_get_action_is_not_blocked_by_preview_maintenance(self) -> None:
        """工作台只读恢复不应被隐藏页面的预览维护状态阻断。"""
        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            write_application_lifecycle(directory, lifecycle)
            claim_maintenance(directory, "preview-thread", "restart")
            try:
                stream = build_application_lifecycle_ag_ui_stream(
                    payload={
                        "threadId": "lifecycle-thread",
                        "runId": "lifecycle-run",
                        "forwardedProps": {
                            "applicationLifecycle": {
                                "action": "get",
                                "workspaceRoot": directory,
                            }
                        },
                    }
                )

                async def collect() -> str:
                    """消费维护期间的只读生命周期响应。"""
                    return "".join([frame async for frame in stream])

                frames = asyncio.run(collect())
            finally:
                release_maintenance(directory, "preview-thread")

        self.assertIn("已读取应用生命周期", frames)
        self.assertNotIn("当前应用正在进行预览服务维护", frames)

    def test_workspace_attach_is_not_blocked_by_preview_maintenance(self) -> None:
        """真实入口链路的 Workspace Attach 同样不能被预览维护阻断。"""
        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            write_application_lifecycle(directory, lifecycle)
            claim_maintenance(directory, "preview-thread", "restart")
            try:
                with patch(
                    "app.protocols.application_lifecycle.template_mutation_coordinator.attach_workspace",
                    return_value=SimpleNamespace(
                        action="preserved",
                        cleaned=False,
                        lifecycle_changed=False,
                    ),
                ):
                    stream = build_application_lifecycle_ag_ui_stream(
                        payload={
                            "threadId": "lifecycle-thread",
                            "runId": "lifecycle-run",
                            "forwardedProps": {
                                "applicationLifecycle": {
                                    "action": "workspace_attach",
                                    "workspaceRoot": directory,
                                }
                            },
                        }
                    )

                    async def collect() -> str:
                        """消费维护期间的 Workspace Attach 响应。"""
                        return "".join([frame async for frame in stream])

                    frames = asyncio.run(collect())
            finally:
                release_maintenance(directory, "preview-thread")

        self.assertIn("Workspace Attach 已完成", frames)
        self.assertNotIn("当前应用正在进行预览服务维护", frames)


if __name__ == "__main__":
    unittest.main()

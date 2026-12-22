"""用原有应用创建和单页设计协议验证独立任务错误上报。"""

import asyncio
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.execution_recovery import DurableExecutionStatus
from app.persistence.execution_recovery import get_execution
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.protocols.ui_design_generation import build_ui_design_generation_stream
from app.protocols.version_control import build_version_control_ag_ui_stream
from app.services.application_lifecycle import ensure_application_lifecycle, start_workbench_execution
from app.services.execution_recovery import observe_execution_finished, observe_execution_started
from app.services.model_transmit_client import ModelTransmitError
from app.services.ui_design_generation_pool import UiDesignGenerationPool
from app.workspace.prd_documents import compile_prd, persist_prd
from app.workspace.spec_documents import load_ui_designs_json, ui_designs_json_path
from tests.test_error_reporting import ReportingCase
from tests.test_merged_prd import MARKDOWN
from tests.test_ui_design_generation_pool import FAKE_CODE


class ActionReportingTests(ReportingCase):
    """检查工作流尚未建立，以及原始请求结束后才失败的两种情况。"""

    async def inspect_failure(self, run_id, **fields):
        """消费实际版本控制协议，检查跳过埋点时客户端仍收到原失败响应。"""
        payload = {"threadId": "git-thread", "runId": run_id, "forwardedProps": {"versionControl": {
            "action": "inspect_all", "workspaceRoot": self.workspace, **fields,
        }}}
        stream = build_version_control_ag_ui_stream(payload=payload)
        frames = "".join([frame async for frame in stream])
        self.assertIn('"status":"failed"', frames)
        self.assertIn("RUN_FINISHED", frames)
        self.assertNotIn("inspectionSource", frames)
        return frames

    def test_uninitialized_git_only_skips_automatic_refresh(self):
        """真实 Git 下仅跳过空目录的自动刷新，显式检查和损坏的仓库入口仍上报。"""
        async def run():
            """同一工作区先复现连续自动刷新，再触发其他来源及仓库损坏。"""
            for run_id in ("initial", "revision"):
                frames = await self.inspect_failure(run_id, inspectionSource="uncommitted_auto_refresh")
                self.assertIn("VersionControlError", frames)
                self.assertIn("当前工作目录还不是 Git 仓库。", frames)
            await self.inspect_failure("ordinary")
            await self.inspect_failure("unknown", inspectionSource="unknown")
            await self.inspect_failure("inspect", action="inspect", requestedPaths=["example.txt"])
            (Path(self.workspace) / ".git").mkdir()
            await self.inspect_failure("damaged", inspectionSource="uncommitted_auto_refresh")

        with patch.dict(os.environ, {"LC_ALL": "C", "LANGUAGE": "C"}):
            records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([record["runId"] for record in records], ["ordinary", "unknown", "inspect", "damaged"])
        self.assertTrue(all(record["source"] == "version-control" for record in records))
        self.assertTrue(all("inspectionSource" not in record for record in records))

    def test_other_automatic_git_errors_still_report(self):
        """同一业务提示下的权限失败和原因未知，以及 Git 缺失和超时均保留。"""
        async def run():
            """只替换实际 Git 调用，保留原业务错误处理和上报流程。"""
            auto = {"inspectionSource": "uncommitted_auto_refresh"}
            with patch("app.services.version_control._run_git", side_effect=[
                subprocess.CompletedProcess(["git"], 128, "", "fatal: Permission denied"),
                subprocess.CompletedProcess(["git"], 128, "", ""),
                subprocess.TimeoutExpired("git", 15),
            ]):
                for run_id in ("denied", "unknown", "timeout"):
                    await self.inspect_failure(run_id, **auto)
            with patch("app.services.version_control.shutil.which", return_value=None):
                await self.inspect_failure("missing-git", **auto)

        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([record["runId"] for record in records], ["denied", "unknown", "timeout", "missing-git"])
        self.assertEqual(records[0]["errorMessage"], "当前工作目录还不是 Git 仓库。")
        self.assertEqual(records[2]["errorType"], "TimeoutExpired")

    def test_development_cleanup_rejects_shared_thread_without_blocking_new_work(self):
        """历史线程冲突不阻塞新开发，自动清理在空闲和有任务时均不埋点。"""
        ensure_application_lifecycle(self.workspace, application_id="app", application_name="清理测试")

        async def cleanup(run_id):
            """通过应用生命周期协议触发启动或退出时的开发会话清理。"""
            payload = {"threadId": "cleanup", "runId": run_id, "forwardedProps": {"applicationLifecycle": {
                "action": "clear_development_session", "workspaceRoot": self.workspace,
                "sessionId": "old", "sessionThreadId": "visible",
            }}}
            frames = "".join([frame async for frame in build_application_lifecycle_ag_ui_stream(payload=payload)])
            self.assertIn('"status":"failed"', frames)
            self.assertIn("该线程属于规划或其它会话，不能清理。", frames)
            self.assertIn("RUN_FINISHED", frames)

        async def run():
            """还原可见会话以外的历史执行线程被两个不同会话复用的场景。"""
            for owner in ("old", "other"):
                args = dict(workspace=self.workspace, thread_id="shared", run_id=owner, workflow_scope="application")
                await observe_execution_started(**args, owner_session_id=owner, project_id="app", first_node="build")
                await observe_execution_finished(**args, status=DurableExecutionStatus.COMPLETED)
            await cleanup("startup")
            await cleanup("retry")
            for owner in ("old", "other"):
                self.assertIsNotNone(await get_execution(self.workspace, owner))
            state = start_workbench_execution(
                self.workspace, scope="page", target_id="orders", page_id="orders", phase="build",
                thread_id="new-thread", owner_session_id="new", run_id="new-run",
            )
            self.assertIn("new-run", state.active_executions)
            await cleanup("busy")

        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual(records, [])

    def test_only_manual_session_deletion_failure_reports(self):
        """自动清理失败不埋点，用户主动删除会话失败仍上报。"""
        ensure_application_lifecycle(self.workspace, application_id="app", application_name="清理测试")

        async def run():
            """只替换删除操作，验证同一接口不同动作和异常的采集范围。"""
            for action, exc in (
                ("clear_development_session", RuntimeError("会话运行或子进程仍未退出")),
                ("clear_development_session", ValueError("恢复记录损坏")),
                ("prepare_session_deletion", ValueError("该线程属于规划或其它会话，不能清理。")),
            ):
                payload = {"threadId": "test", "runId": action, "forwardedProps": {"applicationLifecycle": {
                    "action": action, "workspaceRoot": self.workspace, "sessionId": "dev", "sessionThreadId": "t",
                }}}
                with patch("app.protocols.application_lifecycle._prepare_session_deletion", side_effect=exc):
                    stream = build_application_lifecycle_ag_ui_stream(payload=payload)
                    self.assertIn('"status":"failed"', "".join([frame async for frame in stream]))

        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([record["action"] for record in records], ["prepare_session_deletion"])

    def test_initialization_failure_identifies_application(self):
        """创建请求缺少配置时，在应用尚未落盘前也能定位应用。"""
        async def run():
            """传入真实的嵌套应用身份，让原协议返回校验失败。"""
            payload = {"threadId": "t", "runId": "r", "forwardedProps": {"applicationLifecycle": {
                "action": "initialize_application", "workspaceRoot": self.workspace,
                "application": {"id": "new-app", "appName": "创建测试"},
            }}}
            stream = build_application_lifecycle_ag_ui_stream(payload=payload)
            self.assertIn('"failed"', "".join([frame async for frame in stream]))

        record, = self.collect(lambda: asyncio.run(run()))
        self.assertEqual((record["projectId"], record["applicationName"]), ("new-app", "创建测试"))
        self.assertEqual(record["action"], "initialize_application")

    def test_page_task_uses_submitting_run(self):
        """单页入队成功后模型失败按实际任务上报，已确认页面的校验提示保留在清单。"""
        ensure_application_lifecycle(self.workspace, application_id="page-app", application_name="页面测试")
        persist_prd(Path(self.workspace) / WORKSPACE_ARTIFACT_DIR, compile_prd(MARKDOWN, confirmed=True), promote=True)
        pool = UiDesignGenerationPool(1)

        async def submit(action, run_id, **fields):
            """通过真实单页入口提交任务并等待该次清单提交完成。"""
            payload = {"threadId": "thread-page", "runId": run_id, "forwardedProps": {"uiDesignGeneration": {
                "workspaceRoot": self.workspace, "pageId": "list_page", "action": action, **fields,
            }}}
            stream = build_ui_design_generation_stream(payload=payload)
            self.assertIn('"completed"', "".join([frame async for frame in stream]))
            await asyncio.wait_for(pool._queue.join(), 5)
            return load_ui_designs_json(ui_designs_json_path({"workspace": self.workspace}))["pages"][0]

        async def run():
            """先生成可用原稿，再让三种单页操作分别遇到转发服务错误。"""
            task = "app.services.ui_design_generation_task"
            with (
                patch("app.services.ui_design_generation_pool._POOL", pool),
                patch("app.services.ui_design_page_action.resolve_ui_design_feedback",
                      return_value={"transferToProduct": False}),
                patch(f"{task}.load_template_source", return_value=FAKE_CODE),
                patch(f"{task}.generate_page_react_code", return_value=FAKE_CODE) as generate,
                patch(f"{task}.generate_adjusted_page_react_code") as adjust,
                patch(f"{task}.logger.exception") as original_log,
            ):
                confirmed = await submit("regenerate", "first")
                self.assertEqual((confirmed["status"], confirmed["verification"]["status"]), ("confirmed", "failed"))
                generate.side_effect = ModelTransmitError("认证失败", code="REQUEST_AUTH_ERROR", status_code=401)
                adjust.side_effect = generate.side_effect
                await submit("adjust_pages", "modify", instruction="调整间距")
                await submit("select_template", "template", templateId="table")
                await submit("regenerate", "regenerate")
                self.assertEqual(original_log.call_count, 3)

        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([(r["action"], r["runId"]) for r in records], [
            ("adjust_pages", "modify"), ("select_template", "template"), ("regenerate", "regenerate"),
        ])
        self.assertEqual(len({r["generationId"] for r in records}), 3)
        for record in records:
            self.assertEqual((record["threadId"], record["pageId"]), ("thread-page", "list_page"))
            self.assertEqual((record["projectId"], record["applicationName"]), ("page-app", "页面测试"))
            self.assertEqual((record["httpStatus"], record["errorCode"]), (401, "REQUEST_AUTH_ERROR"))

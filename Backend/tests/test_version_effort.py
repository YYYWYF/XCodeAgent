"""覆盖版本发布门槛、真实 Git 推送边界和断点补报。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.protocols.version_publish import build_version_publish_ag_ui_stream
from app.services.application_lifecycle import ensure_application_lifecycle
from app.services.version_effort_reporter import VersionEffortReporter
from app.services.version_effort_store import (
    ApplicationVersion,
    VersionEffortInput,
    VersionEffortStore,
    read_application_version,
)
from app.services.version_publish import (
    VersionPublishError,
    VersionPublishRequest,
    publish_version,
    recover_version_effort_push,
)
from tests.test_repository_branch import _git, _repository


_REPO = "https://repository.invalid/project.git"
_EFFORT = {"studioPersonDays": "1.5", "baselinePersonDays": "5", "baselineMethod": "traditional"}


class VersionEffortTests(unittest.TestCase):
    """只用隔离临时仓库和 HTTP 模拟验证采集路径。"""

    def _set_version(self, workspace: Path, *, branch: str, published_sha: str = "",
                     include_branch_record: bool = True) -> None:
        """写入测试应用当前版本和正式身份。"""
        metadata = workspace / ".devagentstudio"
        metadata.mkdir(exist_ok=True)
        record = {"name": branch}
        if branch != "v1_0":
            record["baseBranch"] = "v1_0"
        if published_sha:
            record["gitRef"] = {"commitSha": published_sha}
        (metadata / "application.json").write_text(json.dumps({
            "schemaVersion": 6, "configRevision": 1, "branchName": branch,
            **({"branches": [record]} if include_branch_record else {}),
            "auth": {"enable": False}, "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "repoUrl": _REPO,
        }), encoding="utf-8")
        ensure_application_lifecycle(workspace, application_id="app-effort", application_name="耗时")

    def _request(self, workspace: Path, branch: str, effort: dict | None = None) -> VersionPublishRequest:
        """构造与弹窗相同的发布输入。"""
        return VersionPublishRequest(action="publish", workspaceRoot=str(workspace), repoUrl=_REPO,
                                     branchName=branch, description="发布测试", effort=effort)

    def _run(self, request: VersionPublishRequest, store: VersionEffortStore, notify: Mock) -> dict:
        """执行与确认提交按钮相同的 AG-UI 动作并检查生命周期完整。"""
        async def collect() -> str:
            """消费提交动作的完整事件流。"""
            return "".join([chunk async for chunk in build_version_publish_ag_ui_stream(
                payload={"forwardedProps": {"versionPublish": request.model_dump(by_alias=True, exclude_none=True)}},
                effort_store=store,
                notify_effort=notify,
            )])

        events = [json.loads(line[5:]) for line in asyncio.run(collect()).splitlines() if line.startswith("data:")]
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        return next(event["value"] for event in reversed(events) if event["type"] == "CUSTOM")

    def test_raw_number_format(self) -> None:
        """两个数值都接受半人天，原始精度不允许隐式舍入。"""
        for raw in ("0", "0.0", "1.25", "1.2", "1.50", "1e0", 1.5, "1000000000"):
            for key in ("studioPersonDays", "baselinePersonDays"):
                with self.subTest(raw=raw, key=key), self.assertRaises(ValidationError):
                    VersionEffortInput.model_validate({**_EFFORT, key: raw})
        for raw in ("0.5", "1", "1.0", "1.5", "999999999.5"):
            with self.subTest(raw=raw):
                VersionEffortInput.model_validate({**_EFFORT, "studioPersonDays": raw})
        with self.assertRaises(ValidationError):
            VersionEffortInput.model_validate({**_EFFORT, "baselineMethod": ""})

    def test_empty_branch_list_uses_only_the_configured_initial_branch(self) -> None:
        """空分支表可以读取首版，其他分支及不一致的分支表仍然拒绝发布。"""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self._set_version(workspace, branch="v1_0")
            path = workspace / ".devagentstudio" / "application.json"
            config = json.loads(path.read_text(encoding="utf-8"))
            config["branches"] = []
            path.write_text(json.dumps(config), encoding="utf-8")
            version = read_application_version(workspace, "v1_0")
            self.assertEqual(version.release_type, "initial")
            self.assertEqual(version.published_sha, "")
            with self.assertRaisesRegex(ValueError, "缺少该分支记录"):
                read_application_version(workspace, "v1_1", require_current=False)

            config["branches"] = [{"name": "v1_1", "baseBranch": "v1_0"}]
            path.write_text(json.dumps(config), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "缺少该分支记录"):
                read_application_version(workspace, "v1_0")

    def test_first_publish_requires_effort_and_retry_is_per_version(self) -> None:
        """真实推送失败时不排队，重启后重试使用已有草稿，迭代分支独立填写。"""
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = _repository(base / "耗时测试")
            remote = base / "remote.git"
            _git(base, "init", "--bare", "--quiet", str(remote))
            _git(workspace, "push", str(remote), "HEAD:refs/heads/v1_0")
            self._set_version(workspace, branch="v1_0", include_branch_record=False)
            path = base / "effort.sqlite3"
            store = VersionEffortStore(path)
            first_key = ("app-effort", "v1_0")
            notify = Mock()
            original_head = _git(workspace, "rev-parse", "HEAD")
            (workspace / "code.txt").write_text("first version\n", encoding="utf-8")
            log = workspace / ".devagentstudio" / "observability" / "baseline" / "events.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text("{}\n", encoding="utf-8")
            with (
                patch("app.services.version_publish.VersionEffortStore", return_value=store),
                self.assertRaisesRegex(VersionPublishError, "请填写"),
            ):
                publish_version(self._request(workspace, "v1_0"))
            invalid = self._run(self._request(workspace, "v1_0", {"studioPersonDays": "1.25"}), store, notify)
            self.assertEqual(invalid["status"], "failed")
            self.assertEqual(invalid["effortErrors"], {
                "studioPersonDays": "请输入以 0.5 递增的人天",
                "baselinePersonDays": "请输入耗时",
                "baselineMethod": "请选择开发方式",
            })
            self.assertEqual(original_head, _git(workspace, "rev-parse", "HEAD"))

            with patch("app.services.version_publish.build_authenticated_remote_url", return_value=str(base / "absent")):
                result = self._run(self._request(workspace, "v1_0", _EFFORT), store, notify)
                self.assertEqual(result["status"], "failed")
            store = VersionEffortStore(path)
            self.assertEqual(store.due(state="pending", limit=10), [])
            notify.assert_not_called()

            with patch("app.services.version_publish.build_authenticated_remote_url", return_value=str(remote)):
                changed = self._run(self._request(workspace, "v1_0", {**_EFFORT, "baselinePersonDays": "6"}), store, notify)
                self.assertEqual(changed["status"], "failed")
                self.assertEqual(changed["effortDraft"]["baselinePersonDays"], "5.0")
                notify.assert_not_called()
                result = self._run(self._request(workspace, "v1_0"), store, notify)
                self.assertEqual(result["effortSyncState"], "pending")
                self.assertEqual(_git(remote, "rev-parse", "refs/heads/v1_0"), result["commitSha"])
                published = _git(remote, "ls-tree", "-r", "--name-only", result["commitSha"]).splitlines()
                self.assertIn("code.txt", published)
                self.assertFalse(any(name.startswith(".devagentstudio/observability/") for name in published))
                self.assertTrue(log.is_file())
                notify.assert_called_once_with()
                first = store.read(first_key)
                self.assertTrue(first.published_at.endswith("+08:00"))
                self.assertEqual(first.release_type, "initial")
                publish_version(self._request(workspace, "v1_0", {"studioPersonDays": "1.25"}), effort_store=store)
                self.assertEqual(store.read(first_key).published_at, first.published_at)
                self.assertEqual(store.read(first_key).effort, first.effort)

                _git(workspace, "checkout", "-b", "v1_1")
                self._set_version(workspace, branch="v1_1")
                with self.assertRaisesRegex(VersionPublishError, "请填写"):
                    publish_version(self._request(workspace, "v1_1"), effort_store=store)
                publish_version(self._request(workspace, "v1_1", {**_EFFORT, "baselineMethod": "low_code"}),
                                effort_store=store)
                self.assertEqual(store.read(("app-effort", "v1_1")).release_type, "iteration")
                self.assertEqual(len(store.due(state="pending", limit=10)), 2)

    def test_recovery_requires_matching_remote_and_never_counts_an_existing_baseline(self) -> None:
        """只根据确认凭据或同一分支上的新提交恢复，初始基线不会单独触发上报。"""
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            workspace = _repository(base / "workspace")
            remote = base / "remote.git"
            _git(base, "init", "--bare", "--quiet", str(remote))
            _git(workspace, "push", str(remote), "HEAD:refs/heads/v1_0")
            self._set_version(workspace, branch="v1_0")
            version = read_application_version(workspace, "v1_0")
            store = VersionEffortStore(base / "effort.sqlite3")
            store.save_draft(version, workspace, VersionEffortInput.model_validate(_EFFORT))
            baseline = _git(workspace, "rev-parse", "HEAD")
            store.prepare_push(version.key, baseline, created_commit=False)
            with patch("app.services.version_publish.build_authenticated_remote_url", return_value=str(remote)):
                recover_version_effort_push(store, store.read(version.key))
                self.assertEqual(store.read(version.key).state, "pushing")
                (workspace / "code.txt").write_text("new change\n", encoding="utf-8")
                _git(workspace, "commit", "-am", "new change")
                candidate = _git(workspace, "rev-parse", "HEAD")
                store.prepare_push(version.key, candidate, created_commit=True)
                recover_version_effort_push(store, store.read(version.key))
                self.assertEqual(store.read(version.key).state, "pushing")
                _git(workspace, "push", str(remote), "HEAD:refs/heads/v1_0")
                recover_version_effort_push(store, store.read(version.key))
                self.assertEqual(store.read(version.key).state, "pending")

    def test_report_retry_keeps_beijing_time_and_requires_end_event(self) -> None:
        """不完整回执保留记录，重启后使用同一北京时间和载荷再次上报。"""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            version = ApplicationVersion("app-effort", "v1_0", "initial", _REPO, "")
            store = VersionEffortStore(workspace / "queue.sqlite3")
            store.save_draft(version, workspace, VersionEffortInput.model_validate(_EFFORT))
            store.prepare_push(version.key, "a" * 40, created_commit=True)
            store.confirm_push(version.key)
            sent = []
            settings = Settings(template_engine_base_url="https://template.invalid/engine",
                                version_effort_service_key="test-key")

            def respond(request: httpx.Request) -> httpx.Response:
                """验证只发送约定字段，首次模拟服务未返回运行结束事件。"""
                self.assertEqual(request.url.path, "/engine/v1/studio-version-efforts/run")
                self.assertEqual(request.headers["Authorization"], "Bearer test-key")
                body = json.loads(request.content)
                sent.append(body["forwardedProps"]["studioVersionEffort"])
                ids = {"runId": body["runId"], "threadId": body["threadId"]}
                events = [
                    {"type": "RUN_STARTED", **ids},
                    {"type": "CUSTOM", "name": "studio-version-effort", "value": {
                        **ids, "action": "record", "status": "completed", "outcome": "already_recorded",
                    }},
                ]
                if len(sent) == 2:
                    events.append({"type": "RUN_FINISHED", **ids})
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      text="".join("data: " + json.dumps(event) + "\n\n" for event in events))

            async def send_once(reporter: VersionEffortReporter) -> None:
                """执行一次队列处理，保持临时客户端可独立关闭。"""
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    await reporter.flush_once(client)

            without_key = Settings(template_engine_base_url="https://template.invalid/engine")
            asyncio.run(send_once(VersionEffortReporter(without_key, store)))
            self.assertEqual(store.read(version.key).state, "pending")
            self.assertEqual(sent, [])

            asyncio.run(send_once(VersionEffortReporter(settings, store)))
            self.assertEqual(store.read(version.key).state, "pending")
            with patch("app.services.version_effort_store.time.time", return_value=time.time() + 60):
                asyncio.run(send_once(VersionEffortReporter(settings, VersionEffortStore(store.path))))
            self.assertEqual(store.read(version.key).state, "recorded")
            self.assertEqual(sent[0], sent[1])
            self.assertEqual(set(sent[0]), {
                "action", "applicationId", "versionKey", "releaseType",
                "studioPersonDays", "baselinePersonDays", "baselineMethod", "publishedAt",
            })
            self.assertTrue(sent[0]["publishedAt"].endswith("+08:00"))

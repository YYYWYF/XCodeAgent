"""安全重命名当前未发布分支的后端服务与 AG-UI 协议回归测试。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.application_lifecycle import ApplicationIdentity, ApplicationLifecycle, utc_now
from app.domain.database_delivery import DatabaseDeliveries, DeliveredDatabase, DeliveryTable
from app.domain.development_artifacts import (
    DevelopmentArtifactProgress,
    DevelopmentArtifacts,
    EntityDevelopmentProgress,
)
from app.protocols.repository_branch import (
    build_repository_branch_ag_ui_stream,
    repository_branch_capabilities,
)
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_lifecycle import (
    load_application_lifecycle,
    write_application_lifecycle,
)
from app.services.git_branch import GitBranchError
from app.services.iteration_artifacts import (
    begin_iteration_round,
    read_iteration_artifacts,
    record_iteration_artifacts,
)
from app.services.repository_branch_rename import rename_workspace_branch


def _base_config(branch_name: str = "v1_0", *, repo_url: str = "", branches: list | None = None) -> dict:
    """构造可通过当前 schema 校验的最小 application.json 配置。"""
    return {
        "schemaVersion": 6,
        "configRevision": 1,
        "appName": "测试应用",
        "appIcon": "appstore",
        "senario": "描述",
        "repoUrl": repo_url,
        "branchName": branch_name,
        "terminal": "pc",
        "layout": "side",
        "theme": {"primaryColor": "#6366f1"},
        "datasource": {"type": "database", "db": {"useBuiltin": True}},
        "runiu": {"enabled": False},
        "env": {},
        "menus": {"rootPath": "/page", "items": []},
        "apis": [],
        "auth": {
            "enable": False,
            "yht": {
                "clientId": "",
                "privateKey": "",
                "publicKey": "",
                "centerPublicKey": "",
                "centerUri": "",
                "authorizeUri": "",
                "redirectUri": "",
                "endUrl": "",
                "logoutShareJs": "",
            },
        },
        "authorization": {"enabled": False, "initialAdministratorSubjects": []},
        "track": {"enabled": False},
        "apiTrack": {"enabled": False},
        **({"branches": branches} if branches is not None else {}),
    }


def _init_git_repo(root: Path, branch: str = "v1_0") -> None:
    """在临时目录创建真实本地 Git 仓库与指定分支，便于验证 git branch -m。"""
    subprocess.run(["git", "init", "-b", branch], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "tester"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=root, check=True, capture_output=True)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)


def _decode_sse(chunks: list[str]) -> list[dict]:
    """解析 AG-UI SSE 响应事件列表。"""
    events: list[dict] = []
    for raw in chunks:
        for line in raw.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


class RepositoryBranchRenameTests(unittest.IsolatedAsyncioTestCase):
    """验证设计阶段（无 .git）与开发未发布阶段（含 Git/DB/迭代元数据）的安全改名及全部拒改边界。"""

    def test_rename_before_bootstrap_without_git_syncs_config_and_iteration_round(self) -> None:
        """设计阶段尚未建 .git 仓库时也能安全改名，并同步 branches[] 与末轮 iteration-artifacts。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / WORKSPACE_ARTIFACT_DIR).mkdir(parents=True)
            repo = ApplicationConfigRepository(root)
            repo.save(
                _base_config(
                    "v1_0",
                    repo_url="https://gitee.com/demo/app.git",
                    branches=[{"name": "v1_0", "createdAt": 1000}],
                )
            )
            begin_iteration_round(root, "v1_0")
            record_iteration_artifacts(root, planned_page_ids=["home"], designed_page_ids=["home"])

            with patch(
                "app.services.repository_branch_rename.assert_remote_branch_available",
                return_value=["v1_0"],
            ) as check_remote:
                result = rename_workspace_branch(root, "v1_1")

            check_remote.assert_called_once_with("https://gitee.com/demo/app.git", "v1_1")
            self.assertEqual(result["previousBranchName"], "v1_0")
            self.assertEqual(result["branchName"], "v1_1")
            self.assertEqual(result["status"], "renamed")
            self.assertFalse(result["localBranchRenamed"])

            saved = repo.load()
            self.assertEqual(saved["branchName"], "v1_1")
            self.assertEqual(saved["configRevision"], 1)
            self.assertEqual(saved["branches"][0]["name"], "v1_1")
            rounds = read_iteration_artifacts(root)
            self.assertEqual(rounds[-1]["branch"], "v1_1")

    def test_rename_after_bootstrap_syncs_git_db_delivery_and_lifecycle_completed_branch(self) -> None:
        """模板物化后未发布分支改名应同步本地 Git 分支、backend/db 目录、交付历史与开发产物归属。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _init_git_repo(root, "v1_0")
            (root / WORKSPACE_ARTIFACT_DIR).mkdir(parents=True)
            repo = ApplicationConfigRepository(root)
            repo.save(
                _base_config(
                    "v1_0",
                    branches=[{"name": "v1_0", "createdAt": 1000}],
                )
            )

            # 写入本轮已交付的内置数据库脚本与历史快照
            db_old = root / "backend" / "db" / "v1_0"
            db_old.mkdir(parents=True)
            table_name = "12ab34cd56ef_orders"
            ddl_sql = (
                f"CREATE TABLE `{table_name}` (\n"
                "  `code` VARCHAR(128) NOT NULL COMMENT '编号',\n"
                "  PRIMARY KEY (`code`)\n"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='订单';"
            )
            (db_old / "create.sql").write_text(ddl_sql + "\n", encoding="utf-8")
            (db_old / "alter.sql").write_text("-- init\n", encoding="utf-8")
            deliveries = DatabaseDeliveries(
                versions=[
                    DeliveredDatabase(
                        branchName="v1_0",
                        baseBranchName=None,
                        datasourceKey="12ab34cd56ef",
                        tables=[DeliveryTable(name=table_name, sql=ddl_sql)],
                        createHash="a" * 64,
                        alterHash="b" * 64,
                    )
                ]
            )
            (root / WORKSPACE_ARTIFACT_DIR / "database-deliveries.json").write_text(
                deliveries.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )

            # 写入开发产物归属（本轮 v1_0 与历史 v0_9 混合，确保只更新 v1_0）
            lifecycle = ApplicationLifecycle(
                application=ApplicationIdentity(id="app-1", name="测试应用"),
                updatedAt=utc_now(),
                revision=1,
                developmentArtifacts=DevelopmentArtifacts(
                    pages={
                        "new_page": DevelopmentArtifactProgress(
                            initialDevelopmentStatus="completed",
                            completedAt=utc_now(),
                            completedRunId="run-1",
                            completedThreadId="thread-1",
                            completedBranchName="v1_0",
                        ),
                        "old_page": DevelopmentArtifactProgress(
                            initialDevelopmentStatus="completed",
                            completedAt=utc_now(),
                            completedRunId="run-0",
                            completedThreadId="thread-0",
                            completedBranchName="v0_9",
                        ),
                    },
                    entities={
                        "order": EntityDevelopmentProgress(
                            initialDevelopmentStatus="completed",
                            completedAt=utc_now(),
                            completedBranchName="v1_0",
                        )
                    },
                ),
            )
            write_application_lifecycle(root, lifecycle)

            result = rename_workspace_branch(root, "feature/v1_1")
            self.assertTrue(result["localBranchRenamed"])
            self.assertEqual(result["branchName"], "feature/v1_1")

            # 验证本地 Git 当前分支已更名
            head_branch = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(head_branch, "feature/v1_1")

            # 验证数据库交付目录与历史快照均已同步迁移
            self.assertFalse(db_old.exists())
            self.assertTrue((root / "backend" / "db" / "feature" / "v1_1" / "create.sql").is_file())
            updated_history = DatabaseDeliveries.model_validate_json(
                (root / WORKSPACE_ARTIFACT_DIR / "database-deliveries.json").read_text(encoding="utf-8")
            )
            self.assertEqual(updated_history.versions[-1].branchName, "feature/v1_1")

            # 验证仅本轮产物 completedBranchName 变为新分支名，历史 v0_9 保持不变
            loaded_lifecycle = load_application_lifecycle(root)
            assert loaded_lifecycle is not None
            self.assertEqual(loaded_lifecycle.development_artifacts.pages["new_page"].completed_branch_name, "feature/v1_1")
            self.assertEqual(loaded_lifecycle.development_artifacts.pages["old_page"].completed_branch_name, "v0_9")
            self.assertEqual(loaded_lifecycle.development_artifacts.entities["order"].completed_branch_name, "feature/v1_1")

    def test_rename_rejects_published_derived_and_remote_conflict_without_mutating(self) -> None:
        """已发布、已有子分支派生或远端冲突的分支均明确拒绝，且不改动本地仓库与配置。"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _init_git_repo(root, "v1_0")
            (root / WORKSPACE_ARTIFACT_DIR).mkdir(parents=True)
            repo = ApplicationConfigRepository(root)

            # 1. 已发布（带 gitRef.commitSha）
            repo.save(
                _base_config(
                    "v1_0",
                    branches=[{"name": "v1_0", "createdAt": 1000, "gitRef": {"commitSha": "1234567"}}],
                )
            )
            with self.assertRaisesRegex(GitBranchError, "已成功推送发布"):
                rename_workspace_branch(root, "v1_1")

            # 2. 已有后续子分支派生（baseBranch == v1_0）
            repo.save(
                _base_config(
                    "v1_0",
                    branches=[
                        {"name": "v1_0", "createdAt": 1000},
                        {"name": "v1_1", "createdAt": 2000, "baseBranch": "v1_0"},
                    ],
                )
            )
            with self.assertRaisesRegex(GitBranchError, "已有后续迭代分支派生"):
                rename_workspace_branch(root, "v1_2")

            # 3. 远端已被占用
            repo.save(
                _base_config(
                    "v1_0",
                    repo_url="https://gitee.com/demo/app.git",
                    branches=[{"name": "v1_0", "createdAt": 1000}],
                )
            )
            with patch(
                "app.services.repository_branch_rename.assert_remote_branch_available",
                side_effect=GitBranchError("分支 v1_1 已存在于码云仓库，请在左侧设置菜单中修改分支名。"),
            ):
                with self.assertRaisesRegex(GitBranchError, "已存在于码云仓库"):
                    rename_workspace_branch(root, "v1_1")

            # 确认三次被拒后本地配置与本地 Git 分支均纹丝未动
            self.assertEqual(repo.load()["branchName"], "v1_0")
            head_branch = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(head_branch, "v1_0")

    async def test_ag_ui_repository_branch_rename_stream_lifecycle(self) -> None:
        """`/repository-branch/run` 的 rename 动作遵循完整 AG-UI 生命周期并发布能力元数据。"""
        self.assertIn("rename", repository_branch_capabilities()["actions"])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / WORKSPACE_ARTIFACT_DIR).mkdir(parents=True)
            ApplicationConfigRepository(root).save(
                _base_config("v1_0", branches=[{"name": "v1_0", "createdAt": 1000}])
            )
            chunks: list[str] = []
            async for raw in build_repository_branch_ag_ui_stream(
                payload={
                    "forwardedProps": {
                        "repositoryBranch": {
                            "action": "rename",
                            "workspaceRoot": str(root),
                            "branchName": "v1_1",
                        }
                    }
                }
            ):
                chunks.append(raw)
            events = _decode_sse(chunks)
            self.assertEqual(events[0]["type"], "RUN_STARTED")
            self.assertEqual(events[-1]["type"], "RUN_FINISHED")
            custom = next(
                ev["value"]
                for ev in events
                if ev.get("type") == "CUSTOM" and ev.get("name") == "repository-branch"
            )
            self.assertEqual(custom["status"], "completed")
            self.assertEqual(custom["action"], "rename")
            self.assertEqual(custom["previousBranchName"], "v1_0")
            self.assertEqual(custom["branchName"], "v1_1")
            self.assertEqual(custom["branchStatus"], "renamed")

    def test_version_publish_formats_network_auth_and_not_found_errors_clearly(self) -> None:
        """推送失败错误按网络/认证/不存在分类提示，不再把 TLS 断连误报为远端分支分叉。"""
        from app.services.version_publish import _format_push_failure_message, _is_transient_network_push_error

        ssl_err = "fatal: unable to access 'https://github.com/demo/app.git/': LibreSSL SSL_connect: SSL_ERROR_SYSCALL"
        self.assertTrue(_is_transient_network_push_error(ssl_err))
        msg_ssl = _format_push_failure_message(ssl_err, "v1_0")
        self.assertIn("无法连接远程仓库", msg_ssl)
        self.assertNotIn("分叉", msg_ssl)

        auth_err = "fatal: unable to access 'https://github.com/demo/app.git/': The requested URL returned error: 403"
        self.assertFalse(_is_transient_network_push_error(auth_err))
        msg_auth = _format_push_failure_message(auth_err, "v1_0")
        self.assertIn("认证或推送权限校验失败", msg_auth)

        not_found = "remote: Repository not found.\nfatal: repository 'https://github.com/demo/app.git/' not found"
        self.assertIn("远程仓库不存在", _format_push_failure_message(not_found, "v1_0"))


if __name__ == "__main__":
    unittest.main()

"""创建事务只在成功时占用目标目录，失败保留用户数据。"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.services.application_creation import initialize_application


class ApplicationCreationTests(unittest.TestCase):
    """覆盖创建落盘边界、技术能力配置入口和 AG-UI 生命周期。"""

    def setUp(self):
        """使用独立目标和暂存根目录，避免触及真实应用。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.target = self.root / "project"
        self.configuration = {
            "schemaVersion": 6, "configRevision": 1, "appName": "创建测试",
            "auth": {"enable": False, "yht": {
                "clientId": "", "privateKey": "", "publicKey": "", "centerPublicKey": "",
                "centerUri": "", "authorizeUri": "", "redirectUri": "", "endUrl": "", "logoutShareJs": "",
            }},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "datasource": {"type": "none"},
        }

    def create(self):
        """调用生产创建事务，不替换真实配置和生命周期持久化。"""
        return initialize_application(
            str(self.target), application_id="application-test", application_name="创建测试",
            configuration=self.configuration, thread_id="thread-test",
        )

    def test_remote_conflict_keeps_target_and_registration_untouched(self) -> None:
        """后端创建前复检同名，不能占用目录或调用数据库注册。"""

        self.configuration.update(repoUrl="https://repository.invalid/project.git", branchName="v1_0")
        with patch("app.services.repository_branch.list_remote_branches", return_value=["v1_0", "v1_1"]):
            with self.assertRaisesRegex(ValueError, "已存在于码云仓库"):
                self.create()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_remote_query_failure_prevents_creation(self) -> None:
        """无法读取远端分支必须明确失败，不能按空仓库创建。"""

        from app.services.git_branch import GitBranchError

        self.configuration.update(repoUrl="https://repository.invalid/project.git", branchName="v1_0")
        with patch("app.services.repository_branch.list_remote_branches", side_effect=GitBranchError("远端鉴权失败")):
            with self.assertRaisesRegex(ValueError, "远端鉴权失败"):
                self.create()
        self.assertFalse(self.target.exists())

    def test_creation_does_not_accept_overwrite_authorization(self) -> None:
        """直接请求不能提供已移除的分支覆盖配置。"""

        self.configuration["branchOverwriteConfirmed"] = True
        with self.assertRaisesRegex(ValueError, "不接受分支覆盖授权"):
            self.create()
        self.assertFalse(self.target.exists())

    def test_no_repository_skips_remote_check(self) -> None:
        """未填写码云地址时仍允许只在本地创建，保留默认分支名。"""

        self.configuration.update(repoUrl="", branchName="v1_0")
        with patch("app.services.repository_branch.list_remote_branches") as remote:
            _, saved = self.create()
        remote.assert_not_called()
        self.assertEqual(saved["branchName"], "v1_0")

    def test_success_and_duplicate_receipt(self):
        """成功一次提交完整元数据，同身份重复请求复用成功结果。"""
        state, saved = self.create()
        self.assertEqual(state.application.id, "application-test")
        self.assertEqual(saved, self.configuration)
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), [".devagentstudio"])
        self.assertEqual(self.create()[0], state)
        self.assertEqual(list(self.root.glob("devagentstudio-create-*")), [])

    def test_existing_empty_target(self):
        """用户预先选择的空目录也可提交创建。"""
        self.target.mkdir()
        self.create()
        self.assertTrue((self.target / ".devagentstudio/application.json").is_file())

    def test_technical_capabilities_require_planning_configuration(self):
        """新建应用不再接收技术规划阶段提交的模拟库或已启用能力。"""
        for section, value in {
            "datasource": {"type": "database", "db": {"useBuiltin": True}},
            "managedDatabase": {"status": "REGISTERED", "datasourceKey": "12ab34cd56ef", "datasourceId": 2},
        }.items():
            with self.subTest(section=section), patch.dict(self.configuration, {section: value}):
                with self.assertRaisesRegex(ValueError, "请在技术配置中提交"):
                    self.create()
                self.assertFalse(self.target.exists())
        self.create()

    def test_commit_failure_restores_empty_target(self):
        """提交失败撤销本次创建的空目录，后续重试不被归属检查拦截。"""
        with patch.object(Path, "rename", side_effect=OSError("提交失败")):
            with self.assertRaisesRegex(OSError, "提交失败"):
                self.create()
        self.assertFalse(self.target.exists())
        self.create()

    def test_existing_user_files_are_preserved(self):
        """已有文件和已有应用仍受保护，不因失败重试规则而被覆盖。"""
        self.target.mkdir()
        user_file = self.target / "notes.txt"
        user_file.write_text("保留", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(user_file.read_text(encoding="utf-8"), "保留")

    def test_symlink_target_is_rejected(self):
        """目标符号链接不能把创建事务导向用户的其他目录。"""
        real = self.root / "real"
        real.mkdir()
        self.target.symlink_to(real, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(list(real.iterdir()), [])

    def test_ag_ui_failure_is_complete(self):
        """创建失败仍投射完整 AG-UI 终态，而不写入目标目录。"""
        async def collect():
            """收集生产协议流进行事件边界断言。"""
            return "".join([chunk async for chunk in build_application_lifecycle_ag_ui_stream(payload={
                "threadId": "thread-test", "runId": "run-test",
                "forwardedProps": {"applicationLifecycle": {
                    "action": "initialize_application", "workspaceRoot": str(self.target),
                    "application": {"id": "application-test", "appName": "创建测试"},
                    "configuration": self.configuration,
                }},
            })])
        with patch("app.services.application_creation.ensure_application_lifecycle", side_effect=ValueError("初始化失败")):
            stream = asyncio.run(collect())
        for event in ("RUN_STARTED", "TEXT_MESSAGE_START", "CUSTOM", "STATE_SNAPSHOT", "RUN_FINISHED"):
            self.assertIn(event, stream)
        self.assertIn('"failed"', stream)
        self.assertFalse(self.target.exists())

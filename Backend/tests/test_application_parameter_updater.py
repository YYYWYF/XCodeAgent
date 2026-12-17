"""参数文件定点更新的保真与故障验证。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.application_parameter_updater import ApplicationParameterUpdater, ParameterUpdateError
from app.services.application_parameter_updater import service


class ParameterUpdaterTests(unittest.TestCase):
    """覆盖无变化、精确写入、冲突和部分失败后直接重提。"""

    def setUp(self) -> None:
        """构造保留用户行和 CRLF 的前后端参数文件。"""

        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.env = self.root / "frontend/.env"
        self.yaml = self.root / "backend/src/main/resources/application-dev.yml"
        self.env.parent.mkdir(parents=True)
        self.yaml.parent.mkdir(parents=True)
        self.env.write_bytes(b'OTHER=value\r\nPUBLIC_APP_NAME="Before"\r\nPUBLIC_APP_ICON="old"\r\nPUBLIC_THEME_PRIMARY_COLOR="#000000"\r\nBACKEND_URL="http://127.0.0.1:8080"\r\nPUBLIC_YHT_CLIENT_ID="old"\r\nPUBLIC_YHT_AUTHORIZE_URI="old"\r\nPUBLIC_YHT_END_URL="old"\r\nPUBLIC_YHT_LOGOUT_SHARE_JS="old"\r\n')
        self.yaml.write_bytes(
            b'server:\r\n  port: 8080\r\nyht:\r\n  authentication:\r\n'
            b'    client-id: "old"\r\n    private-key: "old"\r\n    public-key: "old"\r\n    center-public-key: "old"\r\n    center-uri: "old"\r\n    authorize-uri: "old"\r\n    redirect-uri: "old"\r\n  api:\r\n    base-url: "old"\r\n    view-id: "old"\r\n'
        )
        self.config = {
            "appName": "After", "appIcon": "app", "theme": {"primaryColor": "#123456"},
            "auth": {"yht": {"clientId": "new", "privateKey": "secret-1", "publicKey": "pub", "centerPublicKey": "center", "centerUri": "http://center", "authorizeUri": "http://authorize", "redirectUri": "http://redirect", "endUrl": "http://end", "logoutShareJs": "http://logout"}},
            "authorization": {"api": {"baseUrl": "http://api", "viewId": "view"}},
        }
        self.updater = ApplicationParameterUpdater()

    def tearDown(self) -> None:
        """释放临时工程。"""

        self.temporary.cleanup()

    def test_full_paths_preserve_unmanaged_names_and_inline_comments(self) -> None:
        """同名叶子不影响其他树，CRLF 与行尾注释均保持原字节。"""
        other = (
            b'other:\r\n  client-id: user-client # keep\r\n  base-url: https://user.test\r\n'
            b'"yht.authentication.client-id": unrelated # keep literal key\r\n'
        )
        self.yaml.write_bytes(self.yaml.read_bytes().replace(b'client-id: "old"', b'client-id: "old" # managed comment') + other)
        plan = self.updater.update(self.root, self.config, login_applied=True, authorization_applied=True)
        self.assertTrue(self.yaml.read_bytes().endswith(other))
        self.assertIn(b'client-id: "new" # managed comment\r\n', self.yaml.read_bytes())
        self.assertIn('auth.yht.clientId', plan.changed_keys)
        self.assertIn('authorization.api.baseUrl', plan.changed_keys)

    def test_rejects_ambiguous_yaml_without_writing(self) -> None:
        """重复键、别名、流式映射、多行标量均不得猜测更新。"""
        original = self.yaml.read_bytes()
        cases = [
            original + b'other:\n  key: a\n  key: b\n',
            original + b'other: &a value\ncopy: *a\n',
            original.replace(b'client-id: "old"', b'client-id: |\r\n      old'),
            b'yht: {authentication: {client-id: old}}\n',
        ]
        for content in cases:
            with self.subTest(case=cases.index(content)):
                self.yaml.write_bytes(content)
                before = self.env.read_bytes()
                with self.assertRaisesRegex(ParameterUpdateError, 'CONFIG_TARGET_CONFLICT'):
                    self.updater.update(self.root, self.config, login_applied=True)
                self.assertEqual(self.env.read_bytes(), before)
                self.assertEqual(self.yaml.read_bytes(), content)

    def test_missing_path_does_not_create_nodes(self) -> None:
        """受管叶子缺失时停止，不新增结构。"""
        self.yaml.write_bytes(b'yht:\n  authentication:\n    client-id: "old"\n')
        before = self.yaml.read_bytes()
        with self.assertRaisesRegex(ParameterUpdateError, 'CONFIG_STRUCTURE_MISSING'):
            self.updater.update(self.root, self.config, login_applied=True)
        self.assertEqual(self.yaml.read_bytes(), before)

    def test_theme_only_keeps_backend(self) -> None:
        """未安装 Login 时只修改前端文件，并保持幂等。"""

        original = self.yaml.read_bytes()
        plan = self.updater.update(self.root, self.config, login_applied=False)
        self.assertEqual(plan.changed_files, ("frontend/.env",))
        self.assertEqual(self.yaml.read_bytes(), original)
        self.assertIn(b'OTHER=value\r\n', self.env.read_bytes())
        self.assertEqual(self.updater.update(self.root, self.config, login_applied=False).changed_files, ())

    def test_auth_leaves_preserve_yaml_and_secret(self) -> None:
        """多文件更新保留其他 YAML，结果不回显密钥。"""

        plan = self.updater.update(self.root, self.config, login_applied=True)
        self.assertEqual(plan.changed_files, ("frontend/.env", "backend/src/main/resources/application-dev.yml"))
        self.assertNotIn("secret-1", repr(plan))
        content = self.yaml.read_bytes()
        self.assertTrue(content.startswith(b'server:\r\n  port: 8080\r\n'))
        self.assertIn(b'    private-key: "secret-1"\r\n', content)
        self.assertEqual(self.updater.update(self.root, self.config, login_applied=True).changed_files, ())

    def test_update_without_fchmod_writes_both_files_without_journal(self) -> None:
        """模拟 Windows 无 fchmod，验证两个文件直接更新且不创建 journal。"""

        with patch.object(service, "os", wraps=os) as platform_os:
            del platform_os.fchmod
            self.updater.update(self.root, self.config, login_applied=True)

        self.assertIn(b'PUBLIC_APP_NAME="After"', self.env.read_bytes())
        self.assertIn(b'client-id: "new"', self.yaml.read_bytes())
        self.assertFalse((self.root / ".devagentstudio/runtime/application-parameter-update-journal.json").exists())

    def test_optional_login_address_can_be_empty(self) -> None:
        """用户清空可选地址时同时更新现有 env/YAML 叶子。"""

        self.config["auth"]["yht"]["authorizeUri"] = ""
        plan = self.updater.update(self.root, self.config, login_applied=True)
        self.assertIn(b'PUBLIC_YHT_AUTHORIZE_URI=""\r\n', self.env.read_bytes())
        self.assertIn(b'    authorize-uri: ""\r\n', self.yaml.read_bytes())

    def test_rejects_duplicates_invalid_yaml_and_symlink(self) -> None:
        """在写入前拒绝重复 Key、重复 auth、非法 YAML 和符号链接。"""

        original_env, original_yaml = self.env.read_bytes(), self.yaml.read_bytes()
        for target, content in (
            (self.env, b'PUBLIC_APP_NAME=x\nPUBLIC_APP_NAME=y\n'),
            (self.yaml, b'auth:\n  client-id: a\nauth:\n  client-id: b\n'),
            (self.yaml, b'auth: [\n'),
        ):
            with self.subTest(target=target, content=content):
                self.env.write_bytes(original_env)
                self.yaml.write_bytes(original_yaml)
                target.write_bytes(content)
                with self.assertRaises(ParameterUpdateError):
                    self.updater.update(self.root, self.config, login_applied=True)
        self.env.unlink()
        self.env.symlink_to(self.yaml)
        with self.assertRaises(ParameterUpdateError):
            self.updater.update(self.root, self.config, login_applied=False)

    def test_second_file_failure_keeps_first_write(self) -> None:
        """第二目标故障时保留已写入结果，并允许再次直接同步。"""

        before = self.env.read_bytes()
        original_replace = self.updater._replace

        def fail_backend(root: Path, relative: str, content: bytes) -> None:
            """只为第二个目标注入写入失败。"""

            if relative.startswith("backend/"):
                raise OSError("injected")
            original_replace(root, relative, content)

        with patch.object(self.updater, "_replace", side_effect=fail_backend):
            with self.assertRaisesRegex(ParameterUpdateError, "CONFIG_APPLY_FAILED"):
                self.updater.update(self.root, self.config, login_applied=True)
        self.assertNotEqual(self.env.read_bytes(), before)
        result = self.updater.update(self.root, self.config, login_applied=True)
        self.assertEqual(result.changed_files, ("backend/src/main/resources/application-dev.yml",))
        self.assertFalse((self.root / ".devagentstudio/runtime/application-parameter-update-journal.json").exists())

    def test_history_journal_is_ignored(self) -> None:
        """旧 journal 不读取、不删除，也不恢复旧内容。"""
        journal = self.root / ".devagentstudio/runtime/application-parameter-update-journal.json"
        journal.parent.mkdir(parents=True)
        journal.write_bytes(b"invalid historical journal")
        self.updater.update(self.root, self.config, login_applied=True)
        self.assertEqual(journal.read_bytes(), b"invalid historical journal")
        self.assertIn(b'PUBLIC_APP_NAME="After"', self.env.read_bytes())

    def test_updates_backend_url_by_engineering_type(self) -> None:
        """纯前端工程将 BACKEND_URL 更新为配置后端域，默认前后端（无 engineering 字段）回写默认 8080 地址。"""

        frontend_config = {
            **self.config,
            "engineering": {"type": "frontend", "backendSourceId": "ext-main", "backendUrl": "https://api.example.test:9443"},
        }
        plan = self.updater.update(self.root, frontend_config, login_applied=False)
        self.assertIn("engineering.backendUrl", plan.changed_keys)
        self.assertIn(b'BACKEND_URL="https://api.example.test:9443"\r\n', self.env.read_bytes())

        plan = self.updater.update(self.root, self.config, login_applied=False)
        self.assertEqual(plan.changed_keys, ("engineering.backendUrl",))
        self.assertIn(b'BACKEND_URL="http://127.0.0.1:8080"\r\n', self.env.read_bytes())

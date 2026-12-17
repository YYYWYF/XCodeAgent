from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.services.workspace_bootstrap.models import TemplateConfigError
from app.workspace.technical_plan_documents import persist_technical
from app.services.workspace_bootstrap.requested_config import compile_template_requested_config


class RequestedConfigTests(unittest.TestCase):
    """验证 application.json 到 Engine RequestedConfig 的唯一映射边界。"""

    def test_compiles_enabled_capabilities_from_application_config(self) -> None:
        """确认请求只读取 application.json 中已校验的能力开关。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, login=True, authorization=True)
            self.assertEqual(
                compile_template_requested_config(root, include_application_config=True)["capabilities"],
                {"login": {"enabled": True, "config": {}}, "authorization": {"enabled": True, "config": {}}},
            )
            self.assertEqual(
                compile_template_requested_config(root, include_application_config=True)["applicationConfig"],
                {
                    "appName": "订单中心",
                    "appIcon": "AppstoreOutlined",
                    "theme": {"primaryColor": "#6b3cf0"},
                    "backendUrl": "http://127.0.0.1:8080",
                    "auth": {
                        "enable": True,
                        "authnSource": "yst",
                        "yht": {
                            "clientId": "000",
                            "privateKey": "111",
                            "publicKey": "123",
                            "centerPublicKey": "456",
                            "centerUri": "", "authorizeUri": "", "redirectUri": "",
                            "endUrl": "", "logoutShareJs": "",
                        },
                    },
                    "authorization": {"api": {"baseUrl": "", "viewId": ""}},
                },
            )

    def test_reconcile_request_omits_application_config(self) -> None:
        """设置变更只能提示人工更新环境文件，后续 Reconcile 不得覆盖受管配置。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, login=True, authorization=False)
            requested = compile_template_requested_config(root)
            self.assertNotIn("applicationConfig", requested)

    def test_rejects_technical_plan_from_an_older_configuration_revision(self) -> None:
        """当前 application.json 已变化时，旧 TechnicalPlan 不得驱动模板请求。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, login=True, authorization=True)
            application_file = root / ".devagentstudio" / "application.json"
            application = json.loads(application_file.read_text(encoding="utf-8"))
            application["configRevision"] = 2
            application["authorization"]["enabled"] = False
            application["authorization"]["initialAdministratorSubjects"] = []
            application_file.write_text(json.dumps(application), encoding="utf-8")
            with self.assertRaisesRegex(TemplateConfigError, "过期 application.json"):
                compile_template_requested_config(root)

    def test_frontend_choice_projects_backend_url_while_keeping_capabilities(self) -> None:
        """纯前端工程保持同一套能力请求，并把后端域写入 applicationConfig.backendUrl。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, login=False, authorization=False)
            expected = compile_template_requested_config(root, include_application_config=True)
            self.assertEqual(expected["applicationConfig"]["backendUrl"], "http://127.0.0.1:8080")
            artifact_root = root / ".devagentstudio"
            config_file = artifact_root / "application.json"
            config = json.loads(config_file.read_bytes())
            config["engineering"] = {
                "type": "frontend",
                "backendSourceId": "ext-main",
                "backendUrl": "http://localhost:8000",
            }
            config_file.write_text(json.dumps(config), encoding="utf-8")
            frontend_requested = compile_template_requested_config(root, include_application_config=True)
            self.assertEqual(frontend_requested["capabilities"], expected["capabilities"])
            self.assertIs(frontend_requested["frontendOnly"], True)
            self.assertEqual(
                frontend_requested["applicationConfig"],
                {**expected["applicationConfig"], "backendUrl": "http://localhost:8000"},
            )
            reconcile_requested = compile_template_requested_config(root)
            self.assertNotIn("applicationConfig", reconcile_requested)
            self.assertNotIn("frontendOnly", reconcile_requested)
            (artifact_root / "plans/technical-plan.json").write_bytes(b"wrong version")
            with self.assertRaisesRegex(TemplateConfigError, "缺失或损坏"):
                compile_template_requested_config(root)

    def _write(self, root: Path, *, login: bool, authorization: bool) -> None:
        """写入最小且正式的 Application 与 confirmed TechnicalPlan fixture。"""

        devagentstudio = root / ".devagentstudio"
        (devagentstudio / "plans").mkdir(parents=True, exist_ok=True)
        (devagentstudio / "application.json").write_text(
            json.dumps({"schemaVersion": 6, "configRevision": 1, "appName": "订单中心", "appIcon": "AppstoreOutlined", "theme": {"primaryColor": "#6b3cf0"}, "datasource": {"type": "database"}, "auth": {"enable": login, "yht": {"clientId": "000", "privateKey": "111", "publicKey": "123", "centerPublicKey": "456"}}, "authorization": {"enabled": authorization, "api": {"baseUrl": "", "viewId": ""}, "initialAdministratorSubjects": ["ops@example.com"] if authorization else []}}),
            encoding="utf-8",
        )
        persist_technical(devagentstudio / "plans/technical-plan.json", {
            "artifact_type": "technical-plan", "architecture": {}, "confirmation_status": "confirmed",
            "sourceConfigRevision": 1, "authorization_manifest": {}, "entities": [], "api_contracts": [], "pages": [],
        })

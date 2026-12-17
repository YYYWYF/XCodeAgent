"""直接配置提交、请求互斥与工程事实核验测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pydantic import ValidationError

from app.protocols.application_config_operation import ApplicationConfigAction, _request_validation_message
from app.services.application_config_orchestrator import ApplicationConfigOperationError, ApplicationConfigOrchestrator


class ApplicationConfigOrchestratorTests(unittest.IsolatedAsyncioTestCase):
    """覆盖最新值覆盖、失败释放及业务续跑保护。"""

    def setUp(self) -> None:
        """创建不含 TemplateState 的当前配置工作区。"""

        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.config_path = self.root / ".devagentstudio/application.json"
        self.config_path.parent.mkdir()
        self.config_path.write_text(json.dumps({
            "schemaVersion": 6, "configRevision": 1,
            "appName": "原应用", "appIcon": "app", "theme": {"primaryColor": "#123456"},
            "auth": {"enable": False, "yht": {"clientId": "", "privateKey": "", "publicKey": "", "centerPublicKey": ""}},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "datasource": {"type": "database"},
        }, ensure_ascii=False), encoding="utf-8")
        self.service = ApplicationConfigOrchestrator(SimpleNamespace())

    def tearDown(self) -> None:
        """释放临时工作区。"""

        self.temporary.cleanup()

    def test_request_validation_message_exposes_only_invalid_field_path(self) -> None:
        """请求校验失败应定位字段，不得在错误正文中回显私钥内容。"""

        with self.assertRaises(ValidationError) as captured:
            ApplicationConfigAction.model_validate({
                "action": "apply",
                "workspaceRoot": str(self.root),
                "expectedConfigRevision": 1,
                "operationId": "operation-request-error",
                "changes": {"auth.yht.privateKey": "sensitive-secret-value"},
                "unexpected": True,
            })

        message = _request_validation_message(captured.exception)
        self.assertIn("unexpected", message)
        self.assertNotIn("sensitive-secret-value", message)

    async def test_latest_values_noop_and_history_ignored(self) -> None:
        """同值不递增，旧记录不阻断新值，局部提交保留无关字段。"""
        history = self.root / ".devagentstudio/runtime/application-config/old.json"
        history.parent.mkdir(parents=True)
        history.write_text("invalid old record", encoding="utf-8")
        first = await self.service.apply(self.root, changes={"appName": "新应用"})
        self.assertEqual(first["changedFiles"], [".devagentstudio/application.json"])
        second = await self.service.apply(self.root, changes={"appName": "新应用"})
        self.assertEqual(second["changedFiles"], [])
        await self.service.apply(self.root, changes={"repoUrl": "https://gitee.com/example/app.git"})
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["appName"], "新应用")
        self.assertEqual(saved["configRevision"], 3)
        self.assertEqual(list(history.parent.iterdir()), [history])
        for changes in ({"unknown": True}, {"repoUrl": "file:///tmp/app"}, {"auth.enable": "true"}):
            with self.assertRaises(ApplicationConfigOperationError):
                await self.service.apply(self.root, changes=changes)

    async def test_save_failure_releases_request_and_accepts_new_values(self) -> None:
        """写盘失败保持安全诊断，下一次可直接提交不同值。"""
        from unittest.mock import patch
        from app.services.application_config.repository import ApplicationConfigRepository
        with patch.object(ApplicationConfigRepository, "save", side_effect=OSError("synthetic-secret")):
            with self.assertRaises(ApplicationConfigOperationError) as captured:
                await self.service.apply(self.root, changes={"appName": "失败值"})
        self.assertEqual(captured.exception.failure_stage, "desired_save")
        self.assertNotIn("synthetic-secret", str(captured.exception))
        await self.service.apply(self.root, changes={"appName": "新值"})
        self.assertFalse((self.root / ".devagentstudio/runtime/application-config").exists())

    async def test_concurrent_request_rejected_without_waiting(self) -> None:
        """占用工作区时立即拒绝，释放后正常提交。"""
        import asyncio
        from app.services.application_config_orchestrator import _LOCKS
        lock = _LOCKS.setdefault(os.path.normcase(str(self.root.resolve())), asyncio.Lock())
        await lock.acquire()
        try:
            with self.assertRaisesRegex(ApplicationConfigOperationError, "CONFIG_WORKSPACE_BUSY"):
                await self.service.apply(self.root, changes={"appName": "新值"})
        finally:
            lock.release()
        await self.service.apply(self.root, changes={"appName": "新值"})

    def test_protocol_accepts_only_current_apply_contract(self) -> None:
        """拒绝旧动作、版本和操作身份，不提供历史兼容。"""
        raw = {"action": "apply", "workspaceRoot": str(self.root), "changes": {"appName": "名称"}}
        ApplicationConfigAction.model_validate(raw)
        for extra in ({"action": "preview"}, {"action": "resume"}, {"action": "get"}, {"operationId": "old-operation"}, {"expectedConfigRevision": 1}, {"requestId": "old-request"}):
            with self.assertRaises(ValidationError):
                ApplicationConfigAction.model_validate({**raw, **extra})

    async def test_generated_noop_still_syncs_and_missing_state_is_not_ungenerated(self) -> None:
        """同值配置修复工程参数，已生成工程丢失 State 时不能静默成功。"""
        state = self.root / ".devagentstudio/template-state.json"
        state.write_text(json.dumps({"schemaVersion": 3, "templateRevision": "2026.12.05.1", "requested": {}, "effective": {}, "installedArtifacts": {}, "managedContributions": {}, "stateSequence": 0}), encoding="utf-8")
        env = self.root / "frontend/.env"
        env.parent.mkdir()
        env.write_text('PUBLIC_APP_NAME="old"\nPUBLIC_APP_ICON="app"\nPUBLIC_THEME_PRIMARY_COLOR="#123456"\nBACKEND_URL="http://127.0.0.1:8080"\n', encoding="utf-8")
        result = await self.service.apply(self.root, changes={"appName": "原应用"})
        self.assertEqual(result["changedFiles"], ["frontend/.env"])
        revision = json.loads(self.config_path.read_text(encoding="utf-8"))["configRevision"]
        result = await self.service.apply(self.root, changes={"appName": "原应用"})
        self.assertEqual(result["changedFiles"], [])
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8"))["configRevision"], revision)
        state.unlink()
        with self.assertRaisesRegex(ApplicationConfigOperationError, "CONFIG_STRUCTURE_MISSING"):
            await self.service.apply(self.root, changes={"appName": "原应用"})

    async def test_conversation_continuation_checks_identity_and_engineering_facts(self) -> None:
        """客户端 applied 不能跨过请求身份、能力和参数事实检查。"""
        from app.protocols.direct_modification import DirectModificationInput, _application_config_continuation
        state = self.root / ".devagentstudio/template-state.json"
        state.write_text(json.dumps({"schemaVersion": 3, "templateRevision": "2026.12.05.1", "requested": {}, "effective": {}, "installedArtifacts": {}, "managedContributions": {}, "stateSequence": 0}), encoding="utf-8")
        env = self.root / "frontend/.env"
        env.parent.mkdir()
        env.write_text('PUBLIC_APP_NAME="old"\nPUBLIC_APP_ICON="app"\nPUBLIC_THEME_PRIMARY_COLOR="#123456"\nBACKEND_URL="http://127.0.0.1:8080"\n', encoding="utf-8")
        pending = {"status": "AWAITING_CONFIG", "requestId": "request-original", "sourceThreadId": "thread-original", "originalRequest": "修改应用名称", "configIntents": [{"path": "appName", "desiredValue": "AI建议"}], "configPrerequisites": []}
        values = {"application_config_prerequisite": pending}
        request = DirectModificationInput(workspaceRoot=str(self.root), configRequestId="request-original", configDecision="applied")
        with self.assertRaisesRegex(ValueError, "尚未同步"):
            _application_config_continuation(request=request, workspace_root=str(self.root), thread_id="thread-original", checkpoint_values=values)
        await self.service.apply(self.root, changes={"appName": "用户合法编辑值"})
        result = _application_config_continuation(request=request, workspace_root=str(self.root), thread_id="thread-original", checkpoint_values=values)
        self.assertEqual(result["application_config_resume"], "applied")
        with self.assertRaisesRegex(ValueError, "不匹配"):
            _application_config_continuation(request=request, workspace_root=str(self.root), thread_id="other", checkpoint_values=values)
        request.config_decision = "cancelled"
        self.assertEqual(_application_config_continuation(request=request, workspace_root=str(self.root), thread_id="thread-original", checkpoint_values=values)["status"], "completed")
        request.config_decision = "applied"
        pending["configPrerequisites"] = [{"path": "authorization.enabled", "desiredValue": True}]
        with self.assertRaisesRegex(ValueError, "能力前置条件"):
            _application_config_continuation(request=request, workspace_root=str(self.root), thread_id="thread-original", checkpoint_values=values)

    def test_read_does_not_normalize_persistent_configuration(self) -> None:
        """读取当前合法 Base 的可选字段时不创建配置或修改文件。"""
        from app.services.application_config.repository import ApplicationConfigRepository
        current = json.loads(self.config_path.read_text())
        del current['auth']['yht']
        self.config_path.write_text(json.dumps(current))
        before = self.config_path.read_bytes()
        loaded = ApplicationConfigRepository(self.root).load()
        self.assertNotIn('yht', loaded['auth'])
        self.assertNotIn('api', loaded['authorization'])
        self.assertEqual(before, self.config_path.read_bytes())

    async def test_optional_login_addresses_can_be_cleared(self) -> None:
        """可选地址允许显式留空，且仍参与正常的 revision 事务。"""

        result = await self.service.apply(
            self.root, changes={"auth.yht.centerUri": "", "auth.yht.authorizeUri": ""},
        )
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertIn("changedFiles", result)
        self.assertEqual(saved["auth"]["yht"]["centerUri"], "")
        self.assertEqual(saved["auth"]["yht"]["authorizeUri"], "")

    async def test_enable_login_initializes_missing_yht_container(self) -> None:
        """关闭登录时缺失 yht 的配置可在首次启用时写入完整凭据。"""

        current = json.loads(self.config_path.read_text(encoding="utf-8"))
        del current["auth"]["yht"]
        self.config_path.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        changes = {
            "auth.enable": True,
            "auth.yht.clientId": "client-id",
            "auth.yht.privateKey": "encrypted-private-key",
            "auth.yht.publicKey": "public-key",
            "auth.yht.centerPublicKey": "center-public-key",
        }

        result = await self.service.apply(
            self.root,
            changes=changes,
        )

        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertIn("changedFiles", result)
        self.assertTrue(saved["auth"]["enable"])
        self.assertEqual(saved["auth"]["yht"]["clientId"], "client-id")
        self.assertEqual(saved["auth"]["yht"]["authorizeUri"], "https://one-account-gateway.paasuat.cmbchina.cn/auth-server/auth")

    async def test_frontend_only_workspace_syncs_env_and_rejects_backend_capabilities(self) -> None:
        """纯前端工作区允许通过外部 API 接口域 ID 切换代理目标并同步 .env，同时禁止启用后端能力。"""

        from app.services.data_sources import mutate_catalog

        created_a = mutate_catalog(
            self.root,
            action="create",
            source={"type": "external_api", "id": "ext-a", "name": "新闻服务A", "baseUrl": "http://localhost:9000"},
        )
        self.assertTrue(any(item.id == "ext-a" for item in created_a.sources))
        mutate_catalog(
            self.root,
            action="create",
            source={"type": "external_api", "id": "ext-b", "name": "新闻服务B", "baseUrl": "http://localhost:9100"},
        )
        mutate_catalog(
            self.root,
            action="create",
            source={"type": "external_api", "id": "ext-invalid", "name": "非法地址域", "baseUrl": "ftp://invalid.example"},
        )

        current = json.loads(self.config_path.read_text(encoding="utf-8"))
        current["engineering"] = {
            "type": "frontend",
            "backendSourceId": "ext-a",
            "backendUrl": "http://localhost:9000",
        }
        self.config_path.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        state = self.root / ".devagentstudio/template-state.json"
        state.write_text(json.dumps({"schemaVersion": 3, "templateRevision": "2026.12.15.2", "requested": {}, "effective": {}, "installedArtifacts": {}, "managedContributions": {}, "stateSequence": 0}), encoding="utf-8")
        env = self.root / "frontend/.env"
        env.parent.mkdir()
        env.write_text('PUBLIC_APP_NAME="old"\nPUBLIC_APP_ICON="app"\nPUBLIC_THEME_PRIMARY_COLOR="#123456"\nBACKEND_URL="http://localhost:9000"\n', encoding="utf-8")

        result = await self.service.apply(self.root, changes={"appName": "纯前端新名"})
        self.assertIn("frontend/.env", result["changedFiles"])
        self.assertIn('PUBLIC_APP_NAME="纯前端新名"', env.read_text(encoding="utf-8"))
        self.assertIn('BACKEND_URL="http://localhost:9000"', env.read_text(encoding="utf-8"))

        updated = await self.service.apply(self.root, changes={"engineering.backendSourceId": "ext-b"})
        self.assertIn(".devagentstudio/application.json", updated["changedFiles"])
        self.assertIn("frontend/.env", updated["changedFiles"])
        self.assertIn('BACKEND_URL="http://localhost:9100"', env.read_text(encoding="utf-8"))
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["engineering"],
            {"type": "frontend", "backendSourceId": "ext-b", "backendUrl": "http://localhost:9100"},
        )

        with self.assertRaises(ApplicationConfigOperationError):
            await self.service.apply(self.root, changes={"engineering.backendSourceId": "ext-invalid"})

        with self.assertRaises(ApplicationConfigOperationError):
            await self.service.apply(self.root, changes={"engineering.backendSourceId": "non-existent"})

        with self.assertRaisesRegex(ApplicationConfigOperationError, "纯前端工程不支持启用"):
            await self.service.apply(self.root, changes={"auth.enable": True})

    async def test_default_fullstack_workspace_rejects_engineering_backend_domain_change(self) -> None:
        """默认前后端工作区（无 engineering 字段）拒绝通过设置提交纯前端后端接口域。"""

        with self.assertRaisesRegex(ApplicationConfigOperationError, "仅纯前端工程支持修改后端接口域"):
            await self.service.apply(self.root, changes={"engineering.backendSourceId": "ext-b"})


if __name__ == "__main__":
    unittest.main()

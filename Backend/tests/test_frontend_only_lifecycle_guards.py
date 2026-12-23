"""纯前端模式模块 C、D 专项回归测试：正式修订、@技术规划、配置前置拦截、二次修改修复与 AST 校验。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.agents.main.technical_plan_editor import _candidate_files
from app.agents.main.technical_plan_revision import _edit_rules
from app.agents.main.technical_plan_whole_prompt import plan_markdown_rules
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_build_context import application_endpoint_context
from app.services.application_config.schema import (
    ApplicationConfigError,
    validate_application_configuration,
)
from app.services.application_config_prerequisite import analyze_application_config_prerequisite
from app.services.business_acceptance_verifiers.typescript_api_bindings import (
    parameter_contract_errors,
)
from app.services.direct_repair import (
    normalize_direct_repair_tasks,
    normalize_direct_revision_requests,
)
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.project_plan import validate_project_plan_datasource_policy
from app.services.technical_plan_content_changes import technical_plan_content_errors
from app.services.technical_planning_retry import prepare_technical_planning_retry
from app.workspace.technical_plan_documents import append_resource_review


def _frontend_only_app_config() -> dict:
    """构造最小合法的纯前端 application.json 配置。"""
    return {
        "schemaVersion": 6,
        "configRevision": 1,
        "appName": "纯前端测试应用",
        "appIcon": "app",
        "theme": {"primaryColor": "#6b3cf0"},
        "menus": {"enable": True, "rootPath": "/page"},
        "engineering": {
            "type": "frontend",
            "backendSourceId": "ext-1",
            "backendUrl": "http://127.0.0.1:9000",
        },
        "datasource": {"type": "database"},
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
        "runiu": {"enabled": False},
        "authorization": {"enabled": False, "initialAdministratorSubjects": []},
    }


class FrontendOnlyLifecycleGuardsTests(unittest.TestCase):
    """覆盖模块 C 与模块 D 的关键纯前端保护边界。"""

    def test_formal_revision_prompts_and_validators_enforce_frontend_only(self) -> None:
        """纯前端正式修订提示词不含 Java/MySQL/PageResult，校验器拒绝 entities 与 entity_ids。"""
        requirement = {
            "confirmed_product_plan": {"pages": []},
            "application_config": _frontend_only_app_config(),
        }
        rules = plan_markdown_rules(requirement)
        self.assertIn("纯前端", rules)
        self.assertIn("禁止套用后端默认的 PageResult", rules)
        self.assertNotIn("Java8 + Springboot", rules)

        edit_rules = _edit_rules(requirement, generation_repair=False)
        self.assertIn("纯前端模式", edit_rules)
        self.assertNotIn("仍需后端的业务动作", edit_rules)

        files = _candidate_files(
            requirement,
            {"architecture": {"frontend": "纯前端"}, "entities": [], "api_contracts": [], "pages": []},
        )
        raw_constraints = files["/context/constraints.json"]["content"]
        constraints_text = "\n".join(raw_constraints) if isinstance(raw_constraints, list) else str(raw_constraints)
        self.assertIn("frontend_only", constraints_text)
        self.assertNotIn("Java8 + Springboot", constraints_text)

        bad_plan = {
            "artifact_type": "technical-plan",
            "architecture": {"frontend": "纯前端单页应用。"},
            "entities": [
                {
                    "id": "order",
                    "name": "订单",
                    "description": "订单表",
                    "fields": [{"name": "id", "label": "ID", "type": "number", "required": True, "description": "唯一标识"}],
                }
            ],
            "api_contracts": [
                {
                    "id": "orders",
                    "name": "订单接口",
                    "base_path": "/orders",
                    "entity_ids": ["order"],
                    "authentication": {"required": False},
                    "endpoints": [],
                    "schemas": {},
                }
            ],
            "pages": [],
        }
        content_errors = technical_plan_content_errors(bad_plan, frontend_only=True)
        self.assertTrue(any("entities 必须为空" in err for err in content_errors))
        self.assertTrue(any("entity_ids 必须为空" in err for err in content_errors))

        policy_errors = validate_project_plan_datasource_policy(bad_plan, frontend_only=True)
        self.assertTrue(any("entities 必须为空" in err for err in policy_errors))
        self.assertTrue(any("entity_ids 必须为空" in err for err in policy_errors))

    def test_stepwise_technical_planning_blocks_free_text_retry(self) -> None:
        """存在 technical_planning_inputs 或处于 planning_stage_entry 时禁止 @技术规划 绕过五步向导。"""
        for state in (
            {"request": "初始需求", "technical_planning_inputs": {"items": []}},
            {"request": "初始需求", "phase": "planning_stage_entry"},
        ):
            with self.assertRaisesRegex(ValueError, "返回技术配置"):
                prepare_technical_planning_retry(state, new_request="改一下契约", allow_initial_generation=True)

    def test_config_prerequisite_and_schema_reject_backend_capabilities_on_frontend_only(self) -> None:
        """纯前端自然语言请求登录/权限时直接返回冲突不弹前置卡，Schema 层同步拦截。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / WORKSPACE_ARTIFACT_DIR
            cfg_dir.mkdir(parents=True, exist_ok=True)
            (cfg_dir / "application.json").write_text(
                json.dumps(_frontend_only_app_config(), ensure_ascii=False),
                encoding="utf-8",
            )
            analysis = analyze_application_config_prerequisite("开启一号通登录并限制只有管理员可以删除订单", root)
            self.assertIn("FRONTEND_ONLY_CAPABILITY_UNSUPPORTED", analysis.conflict or "")
            self.assertFalse(analysis.requires_card)

            # 主题色修改仍正常支持。
            theme_analysis = analyze_application_config_prerequisite("把应用主题色改成 #e60012", root)
            self.assertIsNone(theme_analysis.conflict)
            self.assertEqual(theme_analysis.suggested_changes.get("theme.primaryColor"), "#e60012")

        invalid_cfg = _frontend_only_app_config()
        invalid_cfg["datasource"] = {"type": "database", "db": {"useBuiltin": True}}
        with self.assertRaisesRegex(ApplicationConfigError, "纯前端工程不支持启用"):
            validate_application_configuration(invalid_cfg)

        invalid_auth_cfg = _frontend_only_app_config()
        invalid_auth_cfg["auth"] = {
            "enable": True,
            "yht": {
                "clientId": "cid",
                "privateKey": "pk",
                "publicKey": "pub",
                "centerPublicKey": "cpub",
                "centerUri": "https://yht.example.com/center",
                "authorizeUri": "https://yht.example.com/auth",
                "redirectUri": "https://yht.example.com/cb",
                "endUrl": "https://yht.example.com/logout",
                "logoutShareJs": "https://yht.example.com/logout.js",
            },
        }
        with self.assertRaisesRegex(ApplicationConfigError, "纯前端工程不支持启用"):
            validate_application_configuration(invalid_auth_cfg)

    def test_direct_repair_restricts_owners_to_frontend_in_pure_frontend_mode(self) -> None:
        """纯前端直接修改修复循环仅允许 frontend owner，拒绝 backend/database 任务。"""
        reqs = normalize_direct_revision_requests(
            [{"owner": "backend", "failed_check": {"id": "workspace_project_restart"}, "reason": "重启失败"}],
            frontend_only=True,
        )
        self.assertEqual(reqs[0]["owner"], "frontend")
        self.assertEqual(reqs[0]["owners"], ["frontend"])

        _, err_backend = normalize_direct_repair_tasks(
            [{"owner": "backend", "target_files": ["backend/Foo.java"]}],
            authorized_paths={"frontend": ["frontend/src/App.tsx"]},
            frontend_only=True,
        )
        self.assertIn("不支持的修复 owner", err_backend)

        _, err_database = normalize_direct_repair_tasks(
            [{"owner": "database", "target_files": ["sql/a.sql"]}],
            authorized_paths={"frontend": ["frontend/src/App.tsx"]},
            frontend_only=False,
        )
        self.assertIn("未授权代码层", err_database)

    def test_typescript_api_bindings_supports_header_and_skips_cookie(self) -> None:
        """外部 API 的 header 参数通过 config.headers 校验，cookie 参数不抛 UnsupportedBinding。"""
        endpoint = {
            "parameters": [
                {"name": "X-Tenant-Id", "in": "header", "required": True, "schema": {"type": "string"}},
                {"name": "session_id", "in": "cookie", "required": False, "schema": {"type": "string"}},
            ]
        }
        fn = SimpleNamespace(
            export_symbol="fetchOrders",
            parameters=[{"name": "tenantId", "required": True, "shape": {"type": "string"}}],
        )
        call_ok = SimpleNamespace(
            method="get",
            url={"bindings": []},
            argument_bindings=[
                {"kind": "literal", "shape": {"type": "string"}},
                {
                    "kind": "object",
                    "fields": {
                        "headers": {
                            "kind": "object",
                            "fields": {"X-Tenant-Id": {"kind": "reference", "parts": ["tenantId"]}},
                        }
                    },
                },
            ],
        )
        self.assertEqual(parameter_contract_errors(endpoint, fn, call_ok), [])

        call_missing_header = SimpleNamespace(
            method="get",
            url={"bindings": []},
            argument_bindings=[{"kind": "literal", "shape": {"type": "string"}}],
        )
        errors = parameter_contract_errors(endpoint, fn, call_missing_header)
        self.assertEqual(len(errors), 1)
        self.assertIn("X-Tenant-Id（header）", errors[0])

    def test_endpoint_overview_and_build_context_and_appendix_respect_frontend_only(self) -> None:
        """纯前端工作区拦截接口概览、跳过 endpoint_designs 读取，且资源附录不输出建表 DDL。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / WORKSPACE_ARTIFACT_DIR
            cfg_dir.mkdir(parents=True, exist_ok=True)
            (cfg_dir / "application.json").write_text(
                json.dumps(_frontend_only_app_config(), ensure_ascii=False),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "纯前端模式不支持独立后端接口开发概览"):
                endpoint_artifact_overview(str(root), "orders", "orders.list")

            ctx = application_endpoint_context(
                root,
                {"api_contracts": [{"id": "orders", "entity_ids": ["order"], "endpoints": [{"id": "orders.list"}]}]},
            )
            self.assertEqual(ctx["endpoint_designs"], [])
            self.assertEqual(ctx["entity_ids"], [])

        md = append_resource_review(
            "# 技术规划\n\n## 架构\n\n| 范围 | 说明 |\n| --- | --- |\n| 前端 | 纯前端 |\n",
            {"frontendOnly": True, "resources": [], "ddl": {}},
        )
        self.assertNotIn("## 建表 DDL", md)
        self.assertIn("纯前端（仅外部 API）", md)


if __name__ == "__main__":
    unittest.main()

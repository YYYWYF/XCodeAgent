"""纯前端模式（engineering.type == 'frontend'）下测试、审查与验收阶段的回归测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.code_analyze.analyzer import (
    FRONTEND_ONLY_REQUIRED_SKILL_PATHS,
    normalize_code_review_result,
)
from app.agents.code_analyze.scope import (
    CodeAnalyzeScopedBackend,
    CodeReviewRepairScopedBackend,
    is_code_analyze_read_path,
    is_code_review_change_path,
)
from app.agents.direct_modification import DirectModificationDecision
from app.agents.workspace_scope import create_workspace_permissions
from app.graph.nodes.direct_modification import classify_direct_modification
from app.graph.subgraphs.code_review import _public_build_checks, _repair_path
from app.graph.subgraphs.testing import (
    _failed_repair_owners,
    _repair_scoped_tasks,
    _startup_cache_is_current,
)
from app.domain.application_lifecycle import ApplicationLifecycle
from app.domain.development_artifacts import DevelopmentArtifactProgress, DevelopmentArtifacts
from app.services.database_delivery import export_database_scripts
from app.services.debug_service_launcher import restart_debug_backend
from app.services.development_artifacts import (
    catalog_targets,
    reconcile_development_artifacts,
    test_entry_gate,
)
from app.services.integration_test_runner import run_integration_checks
from app.services.preview_runtime_repair import safe_file
from app.services.preview_runtime_state import begin_attempt, finish_attempt, read_record
from app.services.project_launcher import launch_project_preview
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.services.test_validation import evaluate_quality_gate
from app.workspace.code_review_documents import render_code_review_markdown
from app.workspace.test_documents import render_test_report_markdown


def _write_application_json(
    workspace: Path,
    *,
    frontend_only: bool,
    datasource: dict[str, object] | None = None,
) -> None:
    """在工作区写入最小可校验的 application.json（schemaVersion=6）。"""

    meta_dir = workspace / ".devagentstudio"
    meta_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "schemaVersion": 6,
        "configRevision": 1,
        "id": "app-1",
        "name": "测试应用",
        "platform": "web",
        "datasource": datasource or {"type": "static"},
        "menus": {"rootPath": "/page", "items": []},
        "runiu": {"enabled": False},
        "auth": {"enable": False},
        "authorization": {"enabled": False, "initialAdministratorSubjects": []},
        "workspaceRoot": str(workspace),
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
    }
    if frontend_only:
        payload["engineering"] = {
            "type": "frontend",
            "backendSourceId": "ext-main",
            "backendUrl": "http://localhost:9000",
        }
    (meta_dir / "application.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


class FrontendOnlyPostDevStagesTests(unittest.TestCase):
    """覆盖纯前端模式下测试、审查、验收及预览运行时的核心行为。"""

    def test_is_frontend_only_workspace_detection(self) -> None:
        """验证纯前端工作区识别逻辑，默认全栈与缺失配置均返回 False。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(is_frontend_only_workspace(root))
            self.assertFalse(is_frontend_only_workspace(None))

            _write_application_json(root, frontend_only=False)
            self.assertFalse(is_frontend_only_workspace(root))

            _write_application_json(root, frontend_only=True)
            self.assertTrue(is_frontend_only_workspace(root))

    def test_testing_entry_gate_and_catalog_targets_exclude_endpoints_for_frontend_only(self) -> None:
        """纯前端模式下即使 technical-plan.json 存在接口与实体，门禁也只统计页面。"""

        fake_prd = SimpleNamespace(
            plan={"pages": [{"pageId": "page-home", "name": "首页"}]}
        )
        fake_plan = {
            "confirmation_status": "confirmed",
            "pages": [{"id": "page-home", "name": "首页", "route": "/page/home"}],
            "api_contracts": [
                {
                    "id": "contract-news",
                    "name": "新闻接口",
                    "endpoints": [
                        {"id": "ep-list", "name": "获取列表", "method": "GET", "path": "/api/news"},
                    ],
                }
            ],
            "entities": [{"id": "ent-news", "name": "新闻", "fields": []}],
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lifecycle = ApplicationLifecycle(
                application={"id": "app-1", "name": "测试应用"},
                updatedAt="2026-01-01T00:00:00Z",
                revision=1,
                developmentArtifacts=DevelopmentArtifacts(
                    pages={
                        "page-home": DevelopmentArtifactProgress(
                            initialDevelopmentStatus="completed",
                            completedAt="2026-01-01T00:00:00Z",
                            completedRunId="run-1",
                            completedThreadId="thread-1",
                            changeStatus="unchanged",
                        )
                    }
                ),
            )

            with (
                patch("app.services.development_artifacts.read_prd", return_value=fake_prd),
                patch(
                    "app.services.development_artifacts.read_confirmed_technical_plan",
                    return_value=fake_plan,
                ),
                patch(
                    "app.services.development_artifacts.hydrate_external_detail_designs",
                    side_effect=lambda _path, plan: plan,
                ),
                patch(
                    "app.services.development_artifacts.read_change_snapshot",
                    return_value={
                        "changeId": "chg-1",
                        "pages": {"page-home": "unchanged"},
                        "endpoints": {},
                        "entities": {},
                    },
                ),
            ):
                # 默认全栈模式下，未完成接口会阻止进入测试阶段。
                _write_application_json(root, frontend_only=False)
                fullstack_targets = catalog_targets(root)
                self.assertEqual([t.type for t in fullstack_targets].count("page"), 1)
                self.assertEqual([t.type for t in fullstack_targets].count("endpoint"), 1)
                fullstack_lifecycle = reconcile_development_artifacts(root, lifecycle)
                fullstack_gate = test_entry_gate(fullstack_lifecycle)
                self.assertFalse(fullstack_gate.allowed)
                self.assertEqual(fullstack_gate.total, 2)

                # 纯前端模式下，只统计页面，完成页面即可通过测试门禁。
                _write_application_json(root, frontend_only=True)
                frontend_targets = catalog_targets(root)
                self.assertEqual([t.type for t in frontend_targets], ["page"])
                frontend_lifecycle = reconcile_development_artifacts(root, lifecycle)
                frontend_gate = test_entry_gate(frontend_lifecycle)
                self.assertTrue(frontend_gate.allowed)
                self.assertEqual(frontend_gate.completed, 1)
                self.assertEqual(frontend_gate.total, 1)

    def test_integration_checks_only_emit_frontend_checks_for_frontend_only(self) -> None:
        """纯前端模式集成检查只执行前端构建，不输出任何后端检查项。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)
            frontend_dir = root / "frontend"
            frontend_dir.mkdir(parents=True, exist_ok=True)
            (frontend_dir / "package.json").write_text(
                json.dumps({"name": "demo", "scripts": {"build": "echo ok"}}),
                encoding="utf-8",
            )

            fake_frontend_results = [
                {"id": "frontend_install", "name": "前端依赖安装", "passed": True, "skipped": False},
                {"id": "frontend_build", "name": "前端构建", "passed": True, "skipped": False},
            ]
            with (
                patch(
                    "app.services.integration_test_runner._frontend_checks",
                    return_value=fake_frontend_results,
                ),
                patch(
                    "app.services.integration_test_runner._backend_checks",
                    side_effect=AssertionError("纯前端模式不应调用 _backend_checks"),
                ),
            ):
                output = run_integration_checks(
                    {"workspace": str(root)},
                    phase="build",
                    affected_layers={"frontend", "backend"},
                )

            ids = [str(item.get("id")) for item in output["test_results"]]
            self.assertEqual(ids, ["frontend_install", "frontend_build"])
            self.assertFalse(any(check_id.startswith("backend_") for check_id in ids))

    def test_testing_cache_quality_gate_repair_owners_and_report_markdown(self) -> None:
        """纯前端模式下缓存复用 frontend_build、修复归属仅限 frontend、报告仅展示前端表。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)

            cached_checks = [
                {"id": "frontend_build", "name": "前端构建", "passed": True, "skipped": False},
            ]
            state = {
                "workspace": str(root),
                "test_results": [
                    {
                        "id": "frontend_build",
                        "name": "前端构建",
                        "passed": False,
                        "skipped": False,
                        "stderr": "TS2304: Cannot find name Foo",
                    }
                ],
                "test_report": {
                    "checks": [
                        {
                            "id": "frontend_build",
                            "name": "前端构建",
                            "passed": False,
                            "skipped": False,
                            "stderr": "TS2304: Cannot find name Foo",
                        }
                    ]
                },
            }
            self.assertTrue(_startup_cache_is_current(state, cached_checks))
            self.assertFalse(
                _startup_cache_is_current(
                    state,
                    [{"id": "frontend_build", "passed": True, "skipped": True}],
                )
            )
            owners = _failed_repair_owners(state)
            self.assertEqual(len(owners["frontend"]), 1)
            self.assertEqual(owners["backend"], [])
            tasks = _repair_scoped_tasks(state)
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["owner"], "frontend")
            self.assertTrue(
                all(str(path).startswith("frontend/") for path in tasks[0]["target_files"])
            )

            gate = evaluate_quality_gate(
                test_results=[
                    {
                        "id": "frontend_build",
                        "name": "前端构建",
                        "passed": False,
                        "evidence": "compile error",
                    }
                ],
                frontend_only=True,
            )
            self.assertFalse(gate["passed"])
            self.assertEqual(gate["revision_requests"][0]["owner"], "frontend")

            markdown = render_test_report_markdown(
                {"workspace": str(root)},
                {
                    "passed": True,
                    "checks": [
                        {
                            "id": "frontend_build",
                            "name": "前端构建",
                            "passed": True,
                            "skipped": False,
                            "evidence": "built in 1.2s",
                        }
                    ],
                    "issues": [],
                },
            )
            self.assertIn("## 1. 前端构建检查", markdown)
            self.assertIn("前端构建", markdown)
            self.assertNotIn("后端构建", markdown)
            self.assertNotIn("后端启动", markdown)

    def test_code_review_scope_permissions_normalization_and_markdown(self) -> None:
        """纯前端模式下代码审查与修复隔离后端路径、仅要求 frontend-code-scan 且仅输出前端目标。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)
            (root / "frontend" / "src").mkdir(parents=True, exist_ok=True)
            (root / "frontend" / "src" / "App.tsx").write_text("export const x = 1\n", encoding="utf-8")

            self.assertTrue(is_code_analyze_read_path("/frontend/src/App.tsx", frontend_only=True))
            self.assertFalse(is_code_analyze_read_path("/backend/src/Main.java", frontend_only=True))
            self.assertTrue(
                is_code_analyze_read_path(
                    "/.devagentstudio/builtin-skills/frontend-code-scan/SKILL.md",
                    frontend_only=True,
                )
            )
            self.assertFalse(
                is_code_analyze_read_path(
                    "/.devagentstudio/builtin-skills/backend-code-scan/SKILL.md",
                    frontend_only=True,
                )
            )
            self.assertTrue(is_code_review_change_path("frontend/src/App.tsx", frontend_only=True))
            self.assertFalse(is_code_review_change_path("backend/pom.xml", frontend_only=True))

            perms_analyze = create_workspace_permissions(
                root,
                mode="code_analyze",
                frontend_only=True,
            )
            perms_repair = create_workspace_permissions(
                root,
                mode="code_review_repair",
                frontend_only=True,
            )
            self.assertFalse(any("/backend/**" in str(rule) for rule in perms_analyze))
            self.assertFalse(any("/backend/**" in str(rule) for rule in perms_repair))

            delegate = MagicMock()
            delegate.write.return_value = SimpleNamespace(error=None)
            analyze_backend = CodeAnalyzeScopedBackend(delegate, frontend_only=True)
            self.assertTrue(analyze_backend._read_allowed("/frontend/src/App.tsx"))
            self.assertFalse(analyze_backend._read_allowed("/backend/pom.xml"))

            repair_backend = CodeReviewRepairScopedBackend(
                delegate,
                allowed_files=frozenset({"frontend/src/App.tsx"}),
                frontend_only=True,
            )
            self.assertIsNone(repair_backend.write("/frontend/src/App.tsx", "export const x = 2\n").error)
            self.assertIsNotNone(repair_backend.write("/backend/pom.xml", "<project/>").error)

            normalized = normalize_code_review_result(
                {
                    "status": "completed",
                    "summary": "发现 1 个前端问题",
                    "loaded_skills": ["frontend-code-scan"],
                    "targets": [
                        {"side": "frontend", "root": "frontend", "file_count": 1},
                        {"side": "backend", "root": "backend", "file_count": 5},
                    ],
                    "issues": [
                        {
                            "id": "F1",
                            "side": "frontend",
                            "severity": "medium",
                            "rule_id": "FE-001",
                            "title": "未使用变量",
                            "file": "frontend/src/App.tsx",
                            "line": 1,
                            "summary": "变量 x 未使用",
                            "suggestion": "移除未使用变量",
                        },
                        {
                            "id": "B1",
                            "side": "backend",
                            "severity": "high",
                            "rule_id": "BE-001",
                            "title": "后端问题",
                            "file": "backend/src/Main.java",
                            "line": 10,
                            "summary": "应被过滤",
                            "suggestion": "忽略",
                        },
                    ],
                },
                workspace=root,
                frontend_only=True,
            )
            self.assertEqual(len(FRONTEND_ONLY_REQUIRED_SKILL_PATHS), 1)
            self.assertEqual([t["side"] for t in normalized["targets"]], ["frontend"])
            self.assertEqual(len(normalized["issues"]), 1)
            self.assertEqual(normalized["issues"][0]["side"], "frontend")
            self.assertEqual(_repair_path("backend/src/Main.java", frontend_only=True), "")
            self.assertEqual(_repair_path("frontend/src/App.tsx", frontend_only=True), "frontend/src/App.tsx")

            md = render_code_review_markdown({"workspace": str(root)}, normalized)
            self.assertIn("**前端扫描文件总数：1**", md)

            public_checks = _public_build_checks(
                [
                    {"id": "frontend_build", "name": "前端构建", "passed": True, "skipped": False},
                    {"id": "backend_build", "name": "后端构建", "passed": True, "skipped": True},
                ],
                workspace=str(root),
            )
            self.assertEqual(
                [item["id"] for item in public_checks],
                ["frontend_install", "frontend_build"],
            )

    def test_preview_launcher_debug_restart_runtime_state_and_database_delivery(self) -> None:
        """纯前端模式下预览启动显式跳过后端、调试后端重启跳过不报错、数据库脚本返回空列表。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)
            (root / "frontend").mkdir(parents=True, exist_ok=True)
            (root / "frontend" / "package.json").write_text('{"name":"demo"}', encoding="utf-8")

            # 预览运行时状态初始化：backend 直接为 skipped，frontend 为 starting
            attempt_id = begin_attempt(root)
            self.assertTrue(bool(attempt_id))
            record = read_record(root)
            self.assertEqual(record["backend"]["status"], "skipped")
            self.assertEqual(record["frontend"]["status"], "starting")

            # 仅前端失败时，不把原因归咎为“后端启动失败”
            finish_attempt(
                root,
                {
                    "status": "failed",
                    "failed_stage": "frontend_start",
                    "message": "前端端口占用",
                    "backend": {"status": "skipped", "reason": "frontend_only_application"},
                    "frontend": {"status": "failed", "message": ""},
                },
            )
            finished = read_record(root)
            self.assertEqual(finished["backend"]["status"], "skipped")
            self.assertEqual(finished["frontend"]["status"], "failed")
            self.assertEqual(finished["frontend"]["message"], "前端启动失败")

            # 调试后端重启：纯前端优雅跳过而非报 backend_validation 失败
            debug_res = restart_debug_backend(root)
            self.assertEqual(debug_res["status"], "skipped")
            self.assertEqual(debug_res["backend"]["status"], "skipped")
            self.assertEqual(debug_res["backend"]["reason"], "frontend_only_application")

            # 项目预览启动：跳过本地后端并带显式 reason="frontend_only_application"
            with (
                patch("app.services.project_launcher.resolve_frontend_node", return_value=None),
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value={
                        "status": "running",
                        "preview_url": "http://127.0.0.1:3000",
                        "port": 3000,
                        "server": {"pid": 12345, "port": 3000, "ready": True},
                    },
                ),
            ):
                launch = launch_project_preview(root)
            self.assertEqual(launch["status"], "running")
            self.assertEqual(launch["backend"]["status"], "skipped")
            self.assertEqual(launch["backend"]["reason"], "frontend_only_application")
            self.assertEqual(launch["preview_url"], "http://127.0.0.1:3000")
            self.assertIn("纯前端", launch["message"])

            # 预览修复路径校验拒绝 backend/ 文件，放行 frontend/ 文件
            (root / "frontend" / "src").mkdir(parents=True, exist_ok=True)
            (root / "frontend" / "src" / "index.ts").write_text("export {}\n", encoding="utf-8")
            self.assertEqual(safe_file(str(root), "frontend/src/index.ts"), "frontend/src/index.ts")
            with self.assertRaises(ValueError):
                safe_file(str(root), "backend/pom.xml")

            # 数据库脚本导出直接返回空列表（即使旧配置包含内置库字段）
            _write_application_json(
                root,
                frontend_only=True,
                datasource={"type": "database", "db": {"useBuiltin": True}},
            )
            self.assertEqual(export_database_scripts(root), [])

    def test_direct_modification_guardrail_for_frontend_only(self) -> None:
        """纯前端模式下直接修改分类器拦截后端路由，并将 fullstack 收缩为 frontend。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)

            # 1) 模型误判为 backend 时，兜底转为 clarification
            backend_decision = DirectModificationDecision(
                intent="implementation_fix",
                owner="backend",
                scope="single_layer",
                confidence=0.9,
                reason="修改后端控制器",
                clarification_question="",
                target_paths=["backend/src/Controller.java"],
            )
            with patch(
                "app.graph.nodes.direct_modification.classify_direct_modification_intent",
                return_value=backend_decision,
            ):
                result = classify_direct_modification(
                    {"workspace": str(root), "request": "修改后端接口返回字段"}
                )
            self.assertEqual(result["conversation_intent"], "clarification")
            self.assertEqual(result["direct_modification_owner"], "unknown")
            self.assertIn("纯前端", str(result.get("message") or ""))

            # 2) 模型误判为 fullstack 时，兜底收缩为 frontend 并剥离 backend/ 路径
            fullstack_decision = DirectModificationDecision(
                intent="implementation_fix",
                owner="fullstack",
                scope="cross_layer",
                confidence=0.85,
                reason="联动调整",
                clarification_question="",
                target_paths=["frontend/src/App.tsx", "backend/src/Api.java"],
            )
            with patch(
                "app.graph.nodes.direct_modification.classify_direct_modification_intent",
                return_value=fullstack_decision,
            ):
                result_fs = classify_direct_modification(
                    {"workspace": str(root), "request": "调整列表样式并对接字段"}
                )
            self.assertEqual(result_fs["conversation_intent"], "implementation_fix")
            self.assertEqual(result_fs["direct_modification_owner"], "frontend")
            self.assertEqual(result_fs["direct_modification_scope"], "direct")
            self.assertEqual(
                result_fs["direct_modification_target_paths"],
                ["frontend/src/App.tsx"],
            )


if __name__ == "__main__":
    unittest.main()

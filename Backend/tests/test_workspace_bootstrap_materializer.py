from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.services.template_state import TEMPLATE_STATE_RELATIVE_PATH
from app.services.template_reconcile.protocol_v3 import TemplateStateV3
from app.services.workspace_bootstrap.git_manager import BootstrapGitManager
from app.services.workspace_bootstrap.materializer import WorkspaceMaterializer


class _FailingGitManager:
    """模拟 Git 初始化后 baseline commit 失败的受控依赖。"""

    def initialize_baseline(self, workspace: str | Path) -> str:
        """留下 `.git` 后失败，用于验证 Journal 的受管回滚。"""

        Path(workspace, ".git").mkdir()
        raise OSError("git commit failed")


def _template_state() -> TemplateStateV3:
    """返回满足当前唯一 V3 契约的最小 State。"""

    return TemplateStateV3.model_validate({
        "schemaVersion": 3,
        "templateRevision": "2026.10.17.1",
        "requested": {},
        "effective": {},
        "installedArtifacts": {},
        "managedContributions": {},
    })


def _write_package(path: Path, extra_entries: dict[str, str] | None = None) -> None:
    """写入已经通过上游 Package 校验的最小 frontend/backend ZIP。"""

    with zipfile.ZipFile(path, "w") as package:
        package.writestr("frontend/package.json", "{}\n")
        package.writestr("backend/pom.xml", "<project />\n")
        package.writestr(str(TEMPLATE_STATE_RELATIVE_PATH), json.dumps(_template_state().model_dump(mode="json")))
        for entry_name, content in (extra_entries or {}).items():
            package.writestr(entry_name, content)


class WorkspaceMaterializerTests(unittest.TestCase):
    """验证首次 Workspace 物化仅留下完整可用产物或零受管产物。"""

    def test_runiu_materialization_adds_servlet_context_before_baseline(self) -> None:
        """孺牛模板补入默认上下文，保留既有配置、注释及 Windows 换行。"""
        relative = "backend/src/main/resources/application.yml"
        original = "server:\r\n  port: 8080 # 保留\r\n---\r\nspring:\r\n  config:\r\n    activate:\r\n      on-profile: dev\r\n"
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            archive = Path(directory) / "template.zip"
            _write_package(archive, {
                relative: original,
                "backend/src/main/java/com/cmbchina/backend/runiu/application/dto/RuNiuResponse.java":
                    "public class RuNiuResponse {}\n",
            })
            state = _template_state().model_dump()
            state["effective"]["runiu"] = {"enabled": True, "config": {}}
            WorkspaceMaterializer().materialize(
                workspace=workspace, archive_path=archive,
                template_state=TemplateStateV3.model_validate(state),
            )
            text = (workspace / relative).read_bytes().decode("utf-8")
            self.assertEqual(text, original.replace("---", "  servlet:\r\n    context-path: /api\r\n---"))
            self.assertTrue(BootstrapGitManager().verify_baseline(workspace))

    def test_runiu_materialization_rejects_template_without_response(self) -> None:
        """旧孺牛模板在写入基线前报告缺失，并回滚本次物化。"""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            archive = Path(directory) / "template.zip"
            _write_package(archive)
            state = _template_state().model_dump()
            state["effective"]["runiu"] = {"enabled": True, "config": {}}
            with self.assertRaisesRegex(ValueError, "孺牛模板缺少.*RuNiuResponse"):
                WorkspaceMaterializer().materialize(
                    workspace=workspace, archive_path=archive,
                    template_state=TemplateStateV3.model_validate(state),
                )
            self.assertFalse((workspace / "backend").exists())
            self.assertFalse((workspace / ".git").exists())
            self.assertFalse((workspace / ".devagentstudio/bootstrap-staging").exists())

    def test_existing_runiu_context_is_preserved_verbatim(self) -> None:
        """已存在点分隔或驼峰配置时不追加同义键，也不改变 BOM 和行尾。"""
        from app.services.spring_servlet_config import APPLICATION_YAML, ensure_runiu_servlet_context

        for line in ("server.servlet.context-path: /api", "server:\r\n  servlet:\r\n    contextPath: /api"):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as directory:
                backend = Path(directory)
                path = backend / APPLICATION_YAML
                path.parent.mkdir(parents=True)
                original = (line + " # 保留\r\n").encode("utf-8-sig")
                path.write_bytes(original)
                ensure_runiu_servlet_context(backend)
                self.assertEqual(path.read_bytes(), original)

    def test_materialize_creates_independent_git_baseline_and_excludes_state(self) -> None:
        """成功提交后必须存在两个根、唯一 State 与不包含 State 的 Git baseline。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            archive = Path(directory) / "template.zip"
            _write_package(archive)

            WorkspaceMaterializer().materialize(
                workspace=workspace,
                archive_path=archive,
                template_state=_template_state(),
            )

            self.assertTrue((workspace / "frontend/package.json").is_file())
            self.assertTrue((workspace / "backend/pom.xml").is_file())
            self.assertTrue((workspace / ".git").is_dir())
            self.assertTrue((workspace / TEMPLATE_STATE_RELATIVE_PATH).is_file())
            self.assertFalse((workspace / ".devagentstudio/bootstrap-staging").exists())
            gitignore = (workspace / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".devagentstudio/runtime/", gitignore)
            self.assertIn(".devagentstudio/observability/", gitignore)
            from app.services.workspace_inspector import workspace_inventory

            before = workspace_inventory(workspace)
            logs = workspace / ".devagentstudio" / "observability" / "baseline"
            logs.mkdir(parents=True)
            (logs / "events-fixture.jsonl").write_text("{}\n", encoding="utf-8")
            self.assertEqual(workspace_inventory(workspace), before)
            self.assertTrue(BootstrapGitManager().verify_baseline(workspace))

    def test_materialize_with_existing_observability_log(self) -> None:
        """基线前已有日志时，默认或已有 .gitignore 均须排除日志并提交模板。"""

        for existing_ignore in (None, b"custom-cache/"):
            with self.subTest(existing_ignore=existing_ignore), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                workspace = root / "项目 A"
                log = workspace / ".devagentstudio" / "observability" / "baseline" / "events.jsonl"
                log.parent.mkdir(parents=True)
                log.write_text("{}\n", encoding="utf-8")
                gitignore = workspace / ".gitignore"
                if existing_ignore is not None:
                    gitignore.write_bytes(existing_ignore)
                archive = root / "template.zip"
                _write_package(archive)

                WorkspaceMaterializer().materialize(
                    workspace=workspace, archive_path=archive, template_state=_template_state(),
                )

                manager = BootstrapGitManager()
                baseline = manager.verify_baseline(workspace)
                files = manager._run(workspace, ["git", "ls-tree", "-r", "--name-only", baseline]).splitlines()
                self.assertIn("frontend/package.json", files)
                self.assertFalse(any(name.startswith(".devagentstudio/observability/") for name in files))
                self.assertTrue(log.is_file())
                if existing_ignore is not None:
                    self.assertTrue(gitignore.read_bytes().startswith(existing_ignore))

    def test_materialize_commits_all_safe_zip_files_including_template_contracts(self) -> None:
        """模板新增任意安全文件时，Bootstrap 必须按原路径完整提交而非依赖 allow-list。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            archive = Path(directory) / "template.zip"
            _write_package(archive, {
                ".devagentstudio/template-contracts/route-projector.json": '{"schemaVersion": "route-projector-contract.v2"}\n',
                ".devagentstudio/template-contracts/route-projector-input.schema.json": '{"type": "object"}\n',
                "infra/deployment.yaml": "version: v1\n",
                "README.md": "# generated app\n",
            })

            WorkspaceMaterializer().materialize(
                workspace=workspace,
                archive_path=archive,
                template_state=_template_state(),
            )

            self.assertTrue((workspace / ".devagentstudio/template-contracts/route-projector.json").is_file())
            self.assertTrue((workspace / ".devagentstudio/template-contracts/route-projector-input.schema.json").is_file())
            self.assertEqual((workspace / "infra/deployment.yaml").read_text(encoding="utf-8"), "version: v1\n")
            self.assertEqual((workspace / "README.md").read_text(encoding="utf-8"), "# generated app\n")

    def test_materialize_rejects_existing_generic_zip_target_before_any_move(self) -> None:
        """未知模板路径与既有平台文件冲突时必须整体失败，不能先提交部分根目录。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            existing_contract = workspace / ".devagentstudio/template-contracts"
            existing_contract.mkdir(parents=True)
            archive = workspace / "template.zip"
            _write_package(archive, {".devagentstudio/template-contracts/route-projector.json": "{}\n"})

            with self.assertRaisesRegex(Exception, "ZIP 物化目标"):
                WorkspaceMaterializer().materialize(
                    workspace=workspace,
                    archive_path=archive,
                    template_state=_template_state(),
                )

            self.assertFalse((workspace / "frontend").exists())
            self.assertFalse((workspace / "backend").exists())
            self.assertTrue(existing_contract.is_dir())

    def test_second_root_move_failure_rolls_back_all_managed_outputs(self) -> None:
        """第二个 root 的移动失败时不得留下第一个 root、Git 或 TemplateState。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            archive = workspace / "template.zip"
            _write_package(archive)
            original_replace = __import__("os").replace
            calls = 0

            def fail_second_root(source: str | bytes | Path, target: str | bytes | Path) -> None:
                """仅在 backend root move 注入失败，其余原子写入保持原行为。"""

                nonlocal calls
                if Path(target).name in {"frontend", "backend"}:
                    calls += 1
                    if calls == 2:
                        raise OSError("backend move failed")
                original_replace(source, target)

            with patch("app.services.workspace_bootstrap.materializer.os.replace", side_effect=fail_second_root):
                with self.assertRaisesRegex(OSError, "backend move failed"):
                    WorkspaceMaterializer().materialize(
                        workspace=workspace,
                        archive_path=archive,
                        template_state=_template_state(),
                    )

            for relative in ("frontend", "backend", ".git", TEMPLATE_STATE_RELATIVE_PATH):
                self.assertFalse((workspace / relative).exists(), relative)

    def test_template_state_write_failure_rolls_back_git_and_roots(self) -> None:
        """State 原子写入失败时已有 Git baseline 与两个 roots 必须一并回滚。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            archive = workspace / "template.zip"
            _write_package(archive)
            with patch(
                "app.services.workspace_bootstrap.materializer._write_template_state",
                side_effect=OSError("state write failed"),
            ):
                with self.assertRaisesRegex(OSError, "state write failed"):
                    WorkspaceMaterializer().materialize(
                        workspace=workspace,
                        archive_path=archive,
                        template_state=_template_state(),
                    )

            for relative in ("frontend", "backend", ".git", TEMPLATE_STATE_RELATIVE_PATH):
                self.assertFalse((workspace / relative).exists(), relative)

    def test_git_commit_or_readiness_failure_rolls_back_all_managed_outputs(self) -> None:
        """Git baseline 或 readiness 失败均不得遗留半成品 Workspace。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            archive = workspace / "template.zip"
            _write_package(archive)
            with self.assertRaisesRegex(OSError, "git commit failed"):
                WorkspaceMaterializer(git_manager=_FailingGitManager()).materialize(
                    workspace=workspace,
                    archive_path=archive,
                    template_state=_template_state(),
                )
            for relative in ("frontend", "backend", ".git", TEMPLATE_STATE_RELATIVE_PATH):
                self.assertFalse((workspace / relative).exists(), relative)

            def fail_readiness(callback_workspace: Path) -> None:
                """确认 staging 已清理后注入最终失败，模拟事务末尾 Readiness 失败。"""

                self.assertFalse((callback_workspace / ".devagentstudio/bootstrap-staging").exists())
                raise RuntimeError("readiness failed")

            with self.assertRaisesRegex(RuntimeError, "readiness failed"):
                WorkspaceMaterializer().materialize(
                    workspace=workspace,
                    archive_path=archive,
                    template_state=_template_state(),
                    readiness=fail_readiness,
                )
            for relative in ("frontend", "backend", ".git", TEMPLATE_STATE_RELATIVE_PATH):
                self.assertFalse((workspace / relative).exists(), relative)

    def test_preflight_rejects_existing_managed_root(self) -> None:
        """已有 frontend 等受管目标时禁止覆盖或开始写入。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "frontend").mkdir()
            archive = workspace / "template.zip"
            _write_package(archive)

            with self.assertRaisesRegex(Exception, "受管产物"):
                WorkspaceMaterializer().materialize(
                    workspace=workspace,
                    archive_path=archive,
                    template_state=_template_state(),
                )

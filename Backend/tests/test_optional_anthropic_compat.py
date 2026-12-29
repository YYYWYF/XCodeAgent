"""验证无 Anthropic SDK 打包环境与有 SDK 行外开发环境的双路径兼容行为。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.compat.provider_compat import (  # noqa: E402
    ANTHROPIC_UNAVAILABLE_MESSAGE,
    has_anthropic_sdk,
    has_langchain_anthropic,
    install_langchain_anthropic_shim,
    optional_anthropic,
    optional_chat_anthropic,
    optional_prompt_caching_middleware,
)


def _load_verify_bundled_skills_module():
    """按绝对文件路径加载打包校验脚本，避免与第三方 packaging 包重名冲突。"""

    script_path = BACKEND_ROOT / "packaging" / "verify_bundled_skills.py"
    spec = importlib.util.spec_from_file_location("devagentstudio_verify_bundled_skills", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_bundled_skills = _load_verify_bundled_skills_module()


def _run_without_anthropic(script_body: str) -> dict:
    """在独立子进程中屏蔽 anthropic 与 langchain_anthropic，再执行验证脚本。"""

    harness = textwrap.dedent(
        """
        import json
        import sys
        from importlib.abc import MetaPathFinder

        class _BlockAnthropicFinder(MetaPathFinder):
            \"\"\"模拟行内打包环境中未安装 anthropic 与 langchain_anthropic。\"\"\"

            def find_spec(self, fullname, path=None, target=None):
                \"\"\"拦截所有 anthropic 与 langchain_anthropic 模块探测。\"\"\"
                root = fullname.split(".", 1)[0]
                if root in {"anthropic", "langchain_anthropic"}:
                    raise ModuleNotFoundError(f"Blocked by test: {fullname}", name=fullname)
                return None

        # 先屏蔽顶层模块查找，确保在导入 app 前完全无法命中本地 .venv 中的真实 SDK。
        sys.meta_path.insert(0, _BlockAnthropicFinder())
        sys.path.insert(0, __BACKEND_ROOT__)
        """
    ).replace("__BACKEND_ROOT__", repr(str(BACKEND_ROOT)))
    full_code = harness + "\n" + textwrap.dedent(script_body)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", full_code],
        cwd=str(BACKEND_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"子进程验证失败 (exit={completed.returncode})\n"
            f"STDOUT:\n{completed.stdout}\nSTDERR:\n{completed.stderr}"
        )
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1])


class OptionalAnthropicCompatTests(unittest.TestCase):
    """覆盖无 SDK 打包态、有 SDK 行外态与打包产物校验。"""

    def test_backend_and_deepagents_work_without_anthropic_packages(self) -> None:
        """缺少 anthropic 与 langchain_anthropic 时，后端主入口、deepagents 及 OpenAI/转发路径均可正常运行。"""

        result = _run_without_anthropic(
            """
            import asyncio
            import httpx
            import openai

            # 后端入口始终先导入 app（或冻结态先执行 pyi_rth_provider_compat），再加载 deepagents。
            import app
            import app.main
            from deepagents import create_deep_agent
            from deepagents.backends import StateBackend
            from langchain.agents.middleware.types import AgentMiddleware
            from langchain_openai import ChatOpenAI
            from app.agents.data_source.runtime import create_data_source_runtime
            from app.agents.invocation_result import model_exception_result
            from app.agents.model_factory import create_chat_model
            from app.agents.opencode_stream_fallback import nonstream_fallback
            from app.compat.provider_compat import (
                ANTHROPIC_UNAVAILABLE_MESSAGE,
                AnthropicSdkUnavailableError,
                has_anthropic_sdk,
                has_langchain_anthropic,
            )
            from app.config import Settings
            from app.services.material_recognition import (
                ImageRecognitionRequest,
                MaterialRecognitionError,
                recognize_requirement_images,
            )
            from app.services.requirement_document_recognition import (
                DocumentRecognitionError,
                _stream_anthropic,
            )
            from app.services.requirement_material_merge import (
                RequirementMaterialMergeError,
                RequirementMaterialMergeItem,
                RequirementMaterialMergeRequest,
                merge_requirement_materials,
            )
            from app.services.unit_model_failure import (
                MODEL_REQUEST_TIMEOUT,
                classify_unit_model_failure,
            )
            import importlib
            langchain_anthropic = importlib.import_module("langchain_anthropic")
            AnthropicPromptCachingMiddleware = importlib.import_module(
                "langchain_anthropic.middleware"
            ).AnthropicPromptCachingMiddleware

            assert not has_anthropic_sdk()
            assert not has_langchain_anthropic()

            # 验证 deepagents 使用占位中间件与 OpenAI 模型能够成功组装运行图。
            caching_mw = AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore")
            assert isinstance(caching_mw, AgentMiddleware)
            openai_settings = Settings(
                model_transport="direct",
                model_provider="openai",
                model_base_url="https://example.invalid/v1",
                model_api_key="test-key",
                model_name="test-model",
            )
            openai_model = create_chat_model(openai_settings)
            assert isinstance(openai_model, ChatOpenAI)
            assert not isinstance(openai_model, langchain_anthropic.ChatAnthropic)

            # 开启遥测观测时，OpenAI 直连观测类也必须正常组装。
            from unittest.mock import patch
            with patch("app.observability.telemetry.enabled", return_value=True):
                observed_openai = create_chat_model(openai_settings)
                assert isinstance(observed_openai, ChatOpenAI)

            deep_graph = create_deep_agent(model=openai_model, backend=StateBackend())
            assert deep_graph is not None

            ds_graph = create_data_source_runtime(
                model=openai_model,
                system_prompt="test",
                tools=[],
                backend=StateBackend(),
                permissions=[],
                skills=[],
                name="data-source-test",
            )
            assert ds_graph is not None

            transmit_settings = Settings(
                model_transport="transmit",
                model_transmit_url="http://127.0.0.1:8100",
                model_transmit_token="token",
            )
            transmit_model = create_chat_model(transmit_settings)
            assert transmit_model is not None

            # 显式请求 Anthropic 提供方时给出明确中文提示。
            anthropic_settings = Settings(
                model_transport="direct",
                model_provider="anthropic",
                model_base_url="https://example.invalid",
                model_api_key="test-key",
                model_name="claude-test",
            )
            anthropic_factory_error = None
            try:
                create_chat_model(anthropic_settings)
            except AnthropicSdkUnavailableError as exc:
                anthropic_factory_error = str(exc)
            assert anthropic_factory_error == ANTHROPIC_UNAVAILABLE_MESSAGE

            # 直接实例化占位 ChatAnthropic 也应明确失败。
            shim_init_error = None
            try:
                langchain_anthropic.ChatAnthropic(model="claude-test")
            except AnthropicSdkUnavailableError as exc:
                shim_init_error = str(exc)
            assert shim_init_error == ANTHROPIC_UNAVAILABLE_MESSAGE

            # OpenAI / httpx 异常分类和回退逻辑在无 anthropic 时正常工作。
            req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
            timeout_exc = openai.APITimeoutError(request=req)
            inv_result = model_exception_result(timeout_exc)
            assert inv_result is not None and inv_result.invocation_error == "model_timeout"
            unit_failure = classify_unit_model_failure(timeout_exc, stage="model_invoke")
            assert unit_failure.code == MODEL_REQUEST_TIMEOUT
            assert nonstream_fallback(openai_model, timeout_exc) is None

            # 材料识别、文档识别和需求润色在无 SDK 时显式提示不可用且不重试。
            async def check_materials():
                \"\"\"校验三个材料服务在无 SDK 且配置 anthropic 时返回清晰中文错误。\"\"\"
                import base64
                from io import BytesIO
                from PIL import Image

                buf = BytesIO()
                Image.new("RGB", (128, 128), color=(255, 255, 255)).save(buf, format="PNG")
                img_req = ImageRecognitionRequest(
                    mediaType="image/png",
                    data=base64.b64encode(buf.getvalue()).decode("ascii"),
                )
                async def _unexpected_retry():
                    \"\"\"缺少 SDK 属于确定性配置错误，禁止触发重试回调。\"\"\"
                    raise AssertionError("AnthropicSdkUnavailableError 不应触发重试")

                image_err = None
                try:
                    await recognize_requirement_images(
                        [img_req],
                        anthropic_settings,
                        context="",
                        on_retry=_unexpected_retry,
                    )
                except MaterialRecognitionError as exc:
                    image_err = str(exc)
                assert image_err == ANTHROPIC_UNAVAILABLE_MESSAGE, f"unexpected image_err: {image_err!r}"

                doc_err = None
                try:
                    await _stream_anthropic(anthropic_settings, object(), "sess-1")
                except AnthropicSdkUnavailableError as exc:
                    doc_err = str(exc)
                assert doc_err == ANTHROPIC_UNAVAILABLE_MESSAGE

                merge_err = None
                try:
                    await merge_requirement_materials(
                        RequirementMaterialMergeRequest(
                            description="原始需求",
                            materials=[
                                RequirementMaterialMergeItem(
                                    name="demo.md",
                                    kind="document",
                                    observations="列表页与详情页",
                                )
                            ],
                        ),
                        anthropic_settings,
                        on_retry=_unexpected_retry,
                    )
                except RequirementMaterialMergeError as exc:
                    merge_err = str(exc)
                assert merge_err == ANTHROPIC_UNAVAILABLE_MESSAGE, f"unexpected merge_err: {merge_err!r}"

            asyncio.run(check_materials())
            print(json.dumps({"ok": True, "app_type": type(app.main.app).__name__}))
            """
        )
        self.assertTrue(result["ok"])

    def test_pyinstaller_runtime_hook_enables_deepagents_before_app_import(self) -> None:
        """PyInstaller 运行时钩子独立执行后即可让 deepagents 在无 Anthropic 环境中加载。"""

        hook_path = BACKEND_ROOT / "packaging" / "pyi_rth_provider_compat.py"
        result = _run_without_anthropic(
            f"""
            import runpy
            runpy.run_path({str(hook_path)!r}, run_name="__main__")
            from deepagents import create_deep_agent
            from deepagents.middleware.memory import MemoryMiddleware
            print(json.dumps({{"ok": callable(create_deep_agent) and MemoryMiddleware is not None}}))
            """
        )
        self.assertTrue(result["ok"])

    def test_real_sdk_environment_remains_transparent(self) -> None:
        """当本地环境安装了真实 SDK 时，兼容层保持透明直通且不替换模块。"""

        if not has_anthropic_sdk():
            self.skipTest("当前环境未安装 anthropic，跳过真实 SDK 透传验证。")
        self.assertTrue(has_langchain_anthropic())
        self.assertFalse(install_langchain_anthropic_shim())
        self.assertIsNotNone(optional_anthropic())
        self.assertIsNotNone(optional_chat_anthropic())
        self.assertIsNotNone(optional_prompt_caching_middleware())

    def test_verify_bundled_skills_rejects_anthropic_artifacts(self) -> None:
        """打包产物校验应拦截磁盘与 PYZ 中的 anthropic 及 langchain-anthropic，并放行正常目录。"""

        with tempfile.TemporaryDirectory() as tmp:
            bundle_root = Path(tmp)
            internal = bundle_root / "_internal"
            (internal / "langchain-1.4.7.dist-info").mkdir(parents=True)
            (internal / "langchain-1.4.7.dist-info" / "METADATA").write_text("Name: langchain\n", encoding="utf-8")
            (internal / "app" / "compat").mkdir(parents=True)
            (internal / "app" / "compat" / "provider_compat.py").write_text("", encoding="utf-8")

            # 正常产物不应被误报。
            verify_bundled_skills.validate_excluded_packages(bundle_root)

            # 出现 anthropic dist-info 时必须阻断。
            bad_dist = internal / "anthropic-0.96.0.dist-info"
            bad_dist.mkdir()
            (bad_dist / "METADATA").write_text("Name: anthropic\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "anthropic-0.96.0.dist-info"):
                verify_bundled_skills.validate_excluded_packages(bundle_root)

            # 清理 anthropic 后出现 langchain_anthropic 目录同样必须阻断。
            (bad_dist / "METADATA").unlink()
            bad_dist.rmdir()
            bad_pkg = internal / "langchain_anthropic"
            bad_pkg.mkdir()
            with self.assertRaisesRegex(RuntimeError, "langchain_anthropic"):
                verify_bundled_skills.validate_excluded_packages(bundle_root)

    def test_verify_bundled_skills_checks_pyz_top_level_roots_accurately(self) -> None:
        """PYZ 校验只拦截顶层 anthropic/langchain_anthropic，不误报 deepagents 内置 profile。"""

        class _FakePyz:
            """模拟 PyInstaller 内嵌 PYZ TOC。"""

            def __init__(self, modules: list[str]) -> None:
                """保存模拟模块名列表。"""
                self.toc = modules

        class _FakeArchive:
            """模拟 CArchiveReader 接口。"""

            def __init__(self, modules: list[str]) -> None:
                """构造仅含单个 PYZ 的模拟归档。"""
                self.toc = {"PYZ.pyz": (0, 0, 0, 0, "z")}
                self._modules = modules

            def open_embedded_archive(self, _name: str) -> _FakePyz:
                """返回模拟 PYZ 对象。"""
                return _FakePyz(self._modules)

        with tempfile.TemporaryDirectory() as tmp:
            bundle_root = Path(tmp)
            (bundle_root / "devagentstudio-backend").write_bytes(b"stub")

            clean_modules = [
                "app.main",
                "deepagents.profiles.harness._anthropic_sonnet_4_6",
                "langsmith.wrappers._anthropic",
            ]
            with patch("PyInstaller.archive.readers.CArchiveReader", return_value=_FakeArchive(clean_modules)):
                verify_bundled_skills.validate_excluded_packages(bundle_root)

            dirty_modules = [*clean_modules, "anthropic._client", "langchain_anthropic.chat_models"]
            with patch("PyInstaller.archive.readers.CArchiveReader", return_value=_FakeArchive(dirty_modules)):
                with self.assertRaisesRegex(RuntimeError, "anthropic._client"):
                    verify_bundled_skills.validate_excluded_packages(bundle_root)

    def test_requirements_and_spec_exclude_anthropic(self) -> None:
        """默认依赖清单与 PyInstaller spec 必须不含 anthropic 并显式排除相关模块。"""

        requirements = (BACKEND_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        req_names = [
            line.strip().split("==")[0].split(">=")[0].split("<")[0].split("[")[0].strip().lower()
            for line in requirements
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertNotIn("anthropic", req_names)
        self.assertNotIn("langchain-anthropic", req_names)

        spec_text = (BACKEND_ROOT / "packaging" / "devagentstudio-backend.spec").read_text(encoding="utf-8")
        self.assertIn('excludes=["anthropic", "langchain_anthropic"]', spec_text)
        self.assertIn("pyi_rth_provider_compat.py", spec_text)
        self.assertTrue((BACKEND_ROOT / "packaging" / "pyi_rth_provider_compat.py").is_file())


if __name__ == "__main__":
    unittest.main()

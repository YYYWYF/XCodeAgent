"""文档与 HTML 模型识别的 mock 回归，不发起任何网络请求。"""

from __future__ import annotations

import asyncio
import base64
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.services.requirement_document_parser import MaterialFileRequest, parse_requirement_file
from app.services.requirement_document_recognition import (
    DocumentRecognitionError, recognize_requirement_file,
)


class _Settings:
    """只提供识别入口需要的材料配置视图。"""

    model_provider = "openai"

    def for_material_model(self):
        """返回自身以便断言确实经过材料模型配置解析。"""
        return self


def _request() -> MaterialFileRequest:
    """构造带解锁规则和角色权限的合成 Markdown。"""
    raw = "# 学习规则\n学习者完成当前阶段后解锁下一阶段；访客只能查看介绍。".encode()
    return MaterialFileRequest(kind="document", name="学习.md", mediaType="text/markdown",
                               data=base64.b64encode(raw).decode("ascii"))


def _response(**extra) -> str:
    """生成完整结构响应，测试可添加额外字段验证 strict 拒绝。"""
    value = {"observations": "学习阶段与解锁规则", "visualNotes": "", "issues": [],
             "facts": [{"text": "完成后解锁", "source": "行 1"}],
             "inferences": [{"text": "阶段可能按顺序组织", "source": "行 1"}],
             "questions": ["未完成的判定条件是什么？"], **extra}
    return json.dumps(value, ensure_ascii=False)


class RequirementDocumentRecognitionTests(unittest.TestCase):
    """验证稳定来源、结构化事实推断、进度和异常信息边界。"""

    def test_mocked_recognition_returns_sources_and_progress(self):
        """模型只生成语义，materialId/name/kind 始终由解析器确定性补充。"""
        progress = []

        async def on_progress(event):
            """记录异步 AG-UI 适配器会收到的进度数据。"""
            progress.append(event)

        async def run():
            """在真实识别入口中仅替换 SDK 流式文本函数。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(return_value=_response())) as stream:
                result = await recognize_requirement_file(_request(), _Settings(), on_progress)
                return result, stream

        result, stream = asyncio.run(run())
        parsed = parse_requirement_file(_request()).entries[0]
        entry = result["entries"][0]
        self.assertEqual(entry["materialId"], parsed.material_id)
        self.assertEqual(entry["name"], "学习.md")
        self.assertEqual(entry["observations"], "学习阶段与解锁规则")
        self.assertEqual([item["certainty"] for item in entry["sourceLocations"]], ["fact", "inference"])
        self.assertEqual(progress[-1]["phase"], "completed")
        self.assertEqual(progress[-1]["completed"], 1)
        active, material, _ = stream.await_args.args
        self.assertIsInstance(active, _Settings)
        self.assertIn("学习者完成当前阶段后解锁下一阶段", material.content)

    def test_strict_schema_and_safe_upstream_errors(self):
        """额外字段不回退接受，上游异常正文和秘密不会进入公开错误。"""
        async def invalid_result():
            """模拟模型添加未声明 materialId 的响应。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(return_value=_response(materialId="forged"))):
                await recognize_requirement_file(_request(), _Settings())

        with self.assertRaisesRegex(DocumentRecognitionError, "完整、合法"):
            asyncio.run(invalid_result())

        async def failed_request():
            """模拟包含敏感细节的上游异常，只暴露通用诊断。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(side_effect=RuntimeError("secret-key and private material"))):
                await recognize_requirement_file(_request(), _Settings())

        with self.assertRaises(DocumentRecognitionError) as caught:
            asyncio.run(failed_request())
        self.assertNotIn("secret-key", str(caught.exception))
        self.assertNotIn("private material", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

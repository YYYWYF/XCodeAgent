"""材料合并服务与 AG-UI 协议的本地结构化输出回归。"""

from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.config import Settings
from app.protocols.requirement_materials import build_requirement_material_stream
from app.services.requirement_material_merge import (
    RequirementMaterialMergeError,
    RequirementMaterialMergeRequest,
    RequirementMaterialMergeResult,
    merge_requirement_materials,
)


class RequirementMaterialMergeTests(unittest.IsolatedAsyncioTestCase):
    """模型输出和事件传输均可替换，不访问真实模型或网络。"""

    def setUp(self) -> None:
        """构造只含识别摘要的标准合并输入。"""
        self.request = RequirementMaterialMergeRequest.model_validate({
            "description": "保留用户手写目标。",
            "materials": [{
                "name": "流程说明.docx", "kind": "document",
                "observations": "阶段完成后解锁下一阶段。", "visualNotes": "",
                "recognition": {}, "issues": [],
            }],
        })
        self.settings = Settings(
            model_provider="openai", model_base_url="https://model.invalid/v1",
            model_api_key="test-key", model_name="test-model",
        )

    async def test_merge_preserves_user_text_and_returns_validated_result(self) -> None:
        """合并请求保留当前原文，返回描述、冲突与问题。"""
        result = {
            "description": "保留用户手写目标。阶段完成后解锁下一阶段。",
            "conflicts": ["两份材料对解锁条件描述不同。"],
            "questions": ["阶段由谁判定完成？"],
        }
        with patch(
            "app.services.requirement_material_merge._stream_merge_text",
            new=AsyncMock(return_value=json.dumps(result, ensure_ascii=False)),
        ) as stream:
            merged = await merge_requirement_materials(self.request, self.settings)
        self.assertEqual(merged.model_dump(), result)
        content = stream.await_args.args[1]
        self.assertIn("保留用户手写目标", content)
        self.assertIn("流程说明.docx", content)

    async def test_incomplete_model_json_is_not_a_successful_description(self) -> None:
        """截断 JSON 必须失败，不能将半个描述写回表单。"""
        with patch(
            "app.services.requirement_material_merge._stream_merge_text",
            new=AsyncMock(return_value='{"description":"未完成'),
        ), self.assertRaises(RequirementMaterialMergeError):
            await merge_requirement_materials(self.request, self.settings)

    async def test_merge_uses_complete_ag_ui_lifecycle(self) -> None:
        """合并动作沿材料端点返回标准开始、结果与结束事件。"""
        merged = RequirementMaterialMergeResult(
            description="合并后的需求", conflicts=["冲突"], questions=["问题"],
        )
        payload = {
            "threadId": "merge-thread", "runId": "merge-run",
            "forwardedProps": {"requirementMaterialMerge": self.request.model_dump()},
        }
        with patch(
            "app.protocols.requirement_materials.merge_requirement_materials",
            new=AsyncMock(return_value=merged),
        ):
            events = [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_requirement_material_stream(payload=payload, settings=self.settings)
            ]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        result = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["description"], "合并后的需求")
        self.assertEqual(result["conflicts"], ["冲突"])
    async def test_file_recognition_uses_same_ag_ui_material_state(self) -> None:
        """文件识别复用材料端点并返回条目，不暴露原始字节或资源内容。"""
        entries = [{
            "materialId": "a" * 64, "name": "规则.md", "kind": "document",
            "observations": "阶段解锁规则", "visualNotes": "", "issues": [], "sourceLocations": [],
        }]
        payload = {
            "threadId": "file-thread", "runId": "file-run",
            "forwardedProps": {"requirementFile": {
                "kind": "document", "name": "规则.md", "mediaType": "text/markdown",
                "data": base64.b64encode(b"# rules\n").decode("ascii"),
            }},
        }
        with patch(
            "app.protocols.requirement_materials.recognize_requirement_file",
            new=AsyncMock(return_value={"entries": entries}),
        ) as recognize:
            events = [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_requirement_material_stream(payload=payload, settings=self.settings)
            ]
        result = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["entries"], entries)
        self.assertNotIn("data", result)
        self.assertIn("on_progress", recognize.await_args.kwargs)


if __name__ == "__main__":
    unittest.main()

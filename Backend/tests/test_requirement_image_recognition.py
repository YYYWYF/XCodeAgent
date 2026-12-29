"""截图分支预处理、完整候选与纯文本修复回归；全部模型调用均为 mock。"""

import asyncio
import base64
import json
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image, ImageDraw

from app.config import Settings
from app.protocols.requirement_materials import build_requirement_material_stream
from app.services.material_recognition import (
    ImageRecognitionRequest, MaterialRecognitionError, recognize_requirement_image, recognize_requirement_images,
)
from app.services.requirement_materials import RequirementImageEvidence


def synthetic_request(width=160, height=3000, color="white") -> ImageRecognitionRequest:
    """生成带界面线条的长截图，不读取用户文件或真实材料。"""
    with Image.new("RGB", (width, height), color) as image:
        draw = ImageDraw.Draw(image)
        for y in range(20, height, 80):
            draw.rectangle((10, y, width - 10, min(y + 40, height - 1)), outline="navy", width=2)
        with BytesIO() as buffer:
            image.save(buffer, format="PNG")
            return ImageRecognitionRequest(mediaType="image/png", data=base64.b64encode(buffer.getvalue()).decode("ascii"))


def recognition_payload() -> str:
    """构造符合当前完整 RequirementSpec 候选契约的模型文本。"""
    return json.dumps({
        "pageName": "学习总览", "observations": "截图显示学习阶段与当前进度。", "visualNotes": "顶部阶段摘要，下方纵向内容。",
        "recognition": {
            "version": "0.1.0", "status": "draft", "generated_at": "2026-01-01T00:00:00Z",
            "app_info": {"name": "学习应用", "summary": "按阶段学习", "target": "PC", "menu_enabled": True, "route_root_path": "/page"},
            "user_roles": [], "feature_modules": [{"id": "learning", "name": "学习", "description": "阶段学习", "priority": "must"}],
            "pages": [{"pageId": "learning_overview", "name": "学习总览", "path": "/learning", "module_id": "learning",
                "description": "展示学习阶段", "visible_information": ["当前阶段"], "visible_controls": ["阶段切换"]}],
            "entities": [], "business_flows": [],
            "authorization_requirements": {"enabled": False, "restrictedPages": [], "restrictedOperations": []},
            "acceptance_criteria": ["显示当前阶段"], "clarification_questions": [], "unresolved_requirement_dimensions": [],
            "agent_note": "截图 1：学习总览，证据充分。",
        },
    }, ensure_ascii=False)


class RequirementImageRecognitionTests(unittest.IsolatedAsyncioTestCase):
    """验证识别预算、完整结构和不重复上传截图的修复边界。"""

    def setUp(self):
        """使用独立的虚拟模型配置，测试不会访问网络。"""
        self.settings = Settings(model_provider="openai", model_base_url="https://model.invalid/v1",
                                 model_api_key="fixture", model_name="vision-fixture")

    async def test_single_image_uses_branch_views_and_returns_full_candidate(self):
        """单图包含全局、方向和长图切片，并返回严格验证的完整候选。"""
        calls = []

        async def model(_settings, images, _session, **kwargs):
            """记录实际派生视图并返回固定结构。"""
            calls.append((images, kwargs))
            return recognition_payload()

        with patch("app.services.material_recognition._stream_text", new=model):
            evidence = await recognize_requirement_image(synthetic_request(), self.settings, on_retry=AsyncMock())
        self.assertIsInstance(evidence, RequirementImageEvidence)
        self.assertEqual(evidence.recognition["pages"][0]["visible_information"], ["当前阶段"])
        labels = [item.label for item in calls[0][0]]
        self.assertIn("orientation-guide", labels)
        self.assertIn("tile-1", labels)
        self.assertTrue(all(item.media_type == "image/jpeg" for item in calls[0][0]))

    async def test_multiple_images_put_every_overview_before_detail_views(self):
        """多图联合识别先覆盖每张原图，再使用方向和细节补充视图。"""
        requests = [synthetic_request(128, 128, color) for color in ("white", "#eeeeee", "#dddddd")]
        captured = []

        async def model(_settings, images, _session, **kwargs):
            """捕获联合请求顺序并返回一个联合候选。"""
            captured.append(images)
            return recognition_payload()

        with patch("app.services.material_recognition._stream_text", new=model):
            result = await recognize_requirement_images(requests, self.settings, "应用名称：学习应用", on_retry=AsyncMock())
        self.assertEqual(result["recognition"]["app_info"]["name"], "学习应用")
        self.assertEqual([item.label for item in captured[0][:3]], ["overview"] * 3)
        self.assertEqual({item.source_name for item in captured[0][:3]}, {"截图 1", "截图 2", "截图 3"})

    async def test_invalid_structure_gets_one_text_only_repair(self):
        """结构错误只修复文本，第二次调用不包含任何截图或方向图。"""
        calls = []

        async def model(_settings, images, _session, **kwargs):
            """首轮返回缺字段摘要，第二轮返回完整修复结果。"""
            calls.append((images, kwargs))
            if len(calls) == 1:
                return json.dumps({"pageName": "学习", "observations": "内容", "visualNotes": "布局"})
            return recognition_payload()

        retry = AsyncMock()
        progress = AsyncMock()
        with patch("app.services.material_recognition._stream_text", new=model):
            evidence = await recognize_requirement_image(
                synthetic_request(128, 128), self.settings, on_retry=retry, on_progress=progress,
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], [])
        self.assertIn("repair_prompt", calls[1][1])
        self.assertIn("待修正数据", calls[1][1]["repair_prompt"])
        self.assertIs(calls[0][1]["on_progress"], progress)
        self.assertIs(calls[1][1]["on_progress"], progress)
        progress.assert_any_await("repairing", "识别结果结构不完整，正在进行一次纯文本修复…", 90)
        self.assertEqual(evidence.page_name, "学习总览")
        retry.assert_not_awaited()

    async def test_generation_and_repair_use_configured_total_timeout(self):
        """首轮和纯文本修复都使用材料模型独立总时限，不再写死一百秒。"""
        budgets = []
        original_timeout = asyncio.timeout

        @asynccontextmanager
        async def capture_timeout(seconds):
            """记录预算并保留真正的取消语义，不让测试等待真实时长。"""
            budgets.append(seconds)
            async with original_timeout(seconds):
                yield

        responses = iter([
            json.dumps({"pageName": "学习", "observations": "内容", "visualNotes": "布局"}),
            recognition_payload(),
        ])

        async def model(*_args, **_kwargs):
            """依次返回待修复结构和完整候选，避免任何网络调用。"""
            return next(responses)

        settings = replace(
            self.settings, material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5,
        )
        with patch("app.services.material_recognition._stream_text", new=model), \
             patch("app.services.material_recognition.asyncio.timeout", new=capture_timeout):
            await recognize_requirement_image(synthetic_request(128, 128), settings, on_retry=AsyncMock())
        self.assertEqual(budgets, [34.5, 34.5])

    async def test_quota_notice_fails_immediately_without_text_repair(self):
        """上游额度提示不再触发第二次修复，也不把服务正文写入日志或错误。"""
        calls = []
        notice = "您的2026-12-15额度已使用完毕，当前剩余额度为 0。请次日重试。"

        async def model(*_args, **_kwargs):
            """模拟网关以普通助手正文返回额度耗尽提示。"""
            calls.append(True)
            return notice

        with patch("app.services.material_recognition._stream_text", new=model), \
             self.assertLogs("app.services.material_recognition", "WARNING") as logs, \
             self.assertRaisesRegex(MaterialRecognitionError, "额度已用尽") as raised:
            await recognize_requirement_image(synthetic_request(128, 128), self.settings, on_retry=AsyncMock())
        self.assertEqual(len(calls), 1)
        self.assertNotIn(notice, str(raised.exception) + "\n".join(logs.output))

    async def test_authorization_is_determined_by_local_context(self):
        """模型不能从截图自行开启权限或写入受限规则，明确背景才决定开关。"""
        payload = json.loads(recognition_payload())
        payload["recognition"]["authorization_requirements"] = {
            "enabled": True, "restrictedPages": ["模型猜测"], "restrictedOperations": ["模型猜测"],
        }

        async def model(*_args, **_kwargs):
            """返回越权猜测，验证本地最终校正。"""
            return json.dumps(payload, ensure_ascii=False)

        with patch("app.services.material_recognition._stream_text", new=model):
            disabled = await recognize_requirement_images([synthetic_request(128, 128)], self.settings,
                "权限控制：不启用", on_retry=AsyncMock())
            enabled = await recognize_requirement_images([synthetic_request(128, 128)], self.settings,
                "权限控制：启用", on_retry=AsyncMock())
        self.assertFalse(disabled["recognition"]["authorization_requirements"]["enabled"])
        self.assertTrue(enabled["recognition"]["authorization_requirements"]["enabled"])
        for result in (disabled, enabled):
            authorization = result["recognition"]["authorization_requirements"]
            self.assertEqual(authorization["restrictedPages"], [])
            self.assertEqual(authorization["restrictedOperations"], [])

    async def test_multi_image_ag_ui_preserves_joint_context(self):
        """同批多图沿独立材料端点发送一次，并保留创建表单背景。"""
        requests = [synthetic_request(64, 64, color) for color in ("white", "#eeeeee")]
        payload = {
            "threadId": "images-thread", "runId": "images-run",
            "forwardedProps": {"requirementImages": {
                "images": [request.model_dump(by_alias=True) for request in requests],
                "context": "用户补充需求：学习应用\n权限控制：不启用",
            }},
        }
        with patch(
            "app.protocols.requirement_materials.recognize_requirement_images",
            new=AsyncMock(return_value=json.loads(recognition_payload())),
        ) as recognize:
            events = [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_requirement_material_stream(payload=payload, settings=self.settings)
            ]
        self.assertEqual(events[-1]["result"]["requirementMaterial"]["status"], "completed")
        self.assertEqual(events[-1]["result"]["requirementMaterial"]["evidence"]["pageName"], "学习总览")
        self.assertEqual(len(recognize.await_args.args[0]), 2)
        self.assertIn("权限控制：不启用", recognize.await_args.args[2])
        self.assertTrue(callable(recognize.await_args.kwargs.get("on_progress")))

    async def test_transient_failure_retries_only_with_smaller_derived_images(self):
        """连接失败只补试一次，重试缩小派生图且不会重新读取原图。"""
        widths = []

        async def model(_settings, images, _session, **_kwargs):
            """首次中断连接，第二次返回有效候选。"""
            widths.append(next(max(item.width, item.height) for item in images if item.label == "overview"))
            if len(widths) == 1:
                raise httpx.TransportError("private upstream detail")
            return recognition_payload()

        retry = AsyncMock()
        with (patch("app.services.material_recognition._stream_text", new=model),
              patch("app.services.material_recognition.asyncio.sleep", new=AsyncMock())):
            evidence = await recognize_requirement_image(synthetic_request(1600, 3000), self.settings, on_retry=retry)
        self.assertEqual(widths, [2048, 1024])
        retry.assert_awaited_once()
        self.assertEqual(evidence.visual_notes, "顶部阶段摘要，下方纵向内容。")

    def test_system_prompt_requires_detailed_business_summary_without_preprocess_noise(self):
        """识图提示词要求详尽输出可见区域/指标/控件，且禁止在摘要中提及内部预处理视图。"""
        from app.services.material_recognition import _SYSTEM_PROMPT

        self.assertIn("严禁在 observations、visualNotes 或业务字段中提及这些内部视图名称", _SYSTEM_PROMPT)
        self.assertIn("每个统计指标卡及副指标/口径", _SYSTEM_PROMPT)

"""页面素材生成应用需求描述的输入、模型适配和 AG-UI 合同测试。"""

import base64
import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

import httpx
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from app.config import Settings
from app.protocols.requirement_description import (
    RequirementDescriptionInput,
    build_requirement_description_ag_ui_stream,
    requirement_description_capabilities,
)
from app.services.requirement_description_generator import generate_requirement_description


PNG_BASE64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"image-data").decode("ascii")
DOCUMENT = "一、应用整体描述\n1. 应用概述\n- 应用用途：展示页面\n\n二、页面详细描述\n页面一：首页"


def docx_base64() -> str:
    """在内存构造含两个正文段落的最小 DOCX，不读取外部测试文件。"""
    xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:r><w:t>DOCX business roles</w:t></w:r></w:p>
<w:p><w:r><w:t>Approval workflow</w:t></w:r></w:p>
</w:body></w:document>"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def pdf_base64(with_text: bool = True) -> str:
    """生成带标准字体文字的最小 PDF，供真实 pypdf 提取链路使用。"""
    text = b"BT /F1 12 Tf 72 720 Td (PDF business workflow) Tj ET" if with_text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(text)).encode("ascii") + b" >>\nstream\n" + text + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    buffer = io.BytesIO()
    buffer.write(b"%PDF-1.4\n")
    offsets = [0]
    for index, value in enumerate(objects, start=1):
        offsets.append(buffer.tell())
        buffer.write(f"{index} 0 obj\n".encode("ascii"))
        buffer.write(value + b"\nendobj\n")
    xref = buffer.tell()
    buffer.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        buffer.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buffer.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode("ascii")
    )
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def valid_input() -> dict:
    """构造不含真实用户数据的多素材合法输入。"""
    return {
        "htmlDocuments": [{"name": "home.html", "content": "<main><h1>首页</h1></main>"}],
        "screenshots": [{"name": "home.png", "base64": PNG_BASE64, "mediaType": "image/png"}],
        "requirementDocuments": [],
        "supplement": "以 HTML 1 为主，图片 1 仅用于核对布局。",
    }


def generator_input(**overrides) -> dict:
    """把当前协议素材转换为模型服务参数，并允许单项覆盖。"""
    source = valid_input()
    values = {
        "html_documents": source["htmlDocuments"],
        "screenshots": source["screenshots"],
        "requirement_documents": source["requirementDocuments"],
        "supplement": source["supplement"],
    }
    values.update(overrides)
    return values


class RequirementDescriptionInputTests(unittest.TestCase):
    """输入边界不依赖模型或外部服务。"""

    def test_rejects_blank_extra_and_unknown_media(self):
        """空 HTML、额外字段和不支持的图片格式均被拒绝。"""
        for changes in (
            {"htmlDocuments": [{"name": "home.html", "content": "  "}]},
            {"extra": True},
            {"screenshots": [{"name": "home.gif", "base64": PNG_BASE64, "mediaType": "image/gif"}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                RequirementDescriptionInput.model_validate({**valid_input(), **changes})

    def test_each_material_is_independently_sufficient_but_empty_input_is_rejected(self):
        """图片、HTML、需求文档、补充说明任意一种均可单独生成，全部为空则拒绝。"""
        source = valid_input()
        for value in (
            {**source, "htmlDocuments": [], "screenshots": []},
            {**source, "htmlDocuments": [], "supplement": ""},
            {**source, "screenshots": [], "supplement": ""},
            {
                **source,
                "htmlDocuments": [],
                "screenshots": [],
                "requirementDocuments": [{"name": "requirements.txt", "base64": "5oyB5rqQ"}],
                "supplement": "",
            },
        ):
            with self.subTest(value=value):
                RequirementDescriptionInput.model_validate(value)
        with self.assertRaisesRegex(ValidationError, "至少提供"):
            RequirementDescriptionInput.model_validate({})

    def test_capabilities_declare_no_workspace_or_persistence(self):
        """新应用创建前的生成入口不要求工作区，也不保存素材。"""
        capability = requirement_description_capabilities()
        self.assertEqual(capability["endpoint"], "/requirement-description/run")
        self.assertIs(capability["workspaceRequired"], False)
        self.assertEqual(capability["persistence"], "none")
        self.assertEqual(capability["minCombinedMaterials"], 1)
        self.assertEqual(capability["maxScreenshots"], 10)
        self.assertEqual(capability["maxHtmlDocuments"], 10)
        self.assertEqual(capability["maxRequirementDocuments"], 5)
        self.assertEqual(capability["minModelReadTimeoutSeconds"], 300.0)
        self.assertEqual(capability["modelAutomaticRetries"], 0)
        self.assertEqual(
            capability["requirementDocumentExtensions"], [".docx", ".pdf", ".txt", ".md"]
        )


class RequirementDescriptionGeneratorTests(unittest.TestCase):
    """模型调用使用 Mock，只检查消息结构和输出合同。"""

    def test_anthropic_message_uses_native_base64_images_and_material_labels(self):
        """Anthropic 直连保留多份素材的编号、文件名、HTML 和原生图片块。"""
        model = Mock()
        model.invoke.return_value = AIMessage(content=DOCUMENT)
        settings = Settings(model_transport="direct", model_provider="anthropic")
        request = generator_input(
            html_documents=[
                {"name": "home.html", "content": "<main>首页</main>"},
                {"name": "detail.html", "content": "<main>详情</main>"},
            ],
            screenshots=[
                {"name": "home.png", "base64": PNG_BASE64, "mediaType": "image/png"},
                {"name": "detail.png", "base64": PNG_BASE64, "mediaType": "image/png"},
            ],
            settings=settings,
        )
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model) as factory:
            result = generate_requirement_description(**request)
        self.assertEqual(result, DOCUMENT)
        factory.assert_called_once_with(
            settings, timeout_seconds_override=300.0, max_retries_override=0
        )
        messages = model.invoke.call_args.args[0]
        self.assertIsInstance(messages, list)
        self.assertEqual(len(messages), 1)
        blocks = messages[0].content
        self.assertIn("【HTML 1：home.html】", blocks[0]["text"])
        self.assertIn("【HTML 2：detail.html】", blocks[0]["text"])
        self.assertIn("<supplement>", blocks[0]["text"])
        self.assertEqual(blocks[1]["text"], "【图片 1：home.png】")
        self.assertEqual(blocks[2]["type"], "image")
        self.assertEqual(blocks[2]["source"]["data"], PNG_BASE64)
        self.assertEqual(blocks[2]["source"]["media_type"], "image/png")
        self.assertEqual(blocks[3]["text"], "【图片 2：detail.png】")
        self.assertEqual(blocks[4]["type"], "image")

    def test_openai_and_transmit_use_data_url(self):
        """OpenAI 直连与现有转发链路共用 OpenAI 图片消息结构。"""
        for transport, provider in (("direct", "openai"), ("transmit", "openai")):
            with self.subTest(transport=transport):
                model = Mock()
                model.invoke.return_value = AIMessage(content=DOCUMENT)
                settings = Settings(model_transport=transport, model_provider=provider)
                with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
                    generate_requirement_description(**generator_input(settings=settings))
                messages = model.invoke.call_args.args[0]
                self.assertIsInstance(messages, list)
                self.assertEqual(len(messages), 1)
                image = messages[0].content[2]
                self.assertEqual(image["type"], "image_url")
                self.assertTrue(image["image_url"]["url"].startswith(f"data:image/png;base64,{PNG_BASE64}"))

    def test_supplement_only_input_calls_model_without_images(self):
        """只有补充说明时也构造合法消息，不要求伪造图片或 HTML。"""
        model = Mock()
        model.invoke.return_value = AIMessage(content=DOCUMENT)
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            result = generate_requirement_description(
                **generator_input(html_documents=[], screenshots=[], settings=Settings())
            )
        self.assertEqual(result, DOCUMENT)
        blocks = model.invoke.call_args.args[0][0].content
        self.assertEqual(len(blocks), 1)
        self.assertIn("以 HTML 1 为主", blocks[0]["text"])
        self.assertNotIn("<html_source>", blocks[0]["text"])

    def test_docx_and_pdf_text_reaches_model_with_document_labels(self):
        """DOCX/PDF 只上传文档也可生成，模型收到真实正文及文档编号。"""
        model = Mock()
        model.invoke.return_value = AIMessage(content=DOCUMENT)
        request = generator_input(
            html_documents=[], screenshots=[], supplement="优先采用文档中的业务流程。",
            requirement_documents=[
                {"name": "roles.docx", "base64": docx_base64()},
                {"name": "workflow.pdf", "base64": pdf_base64()},
            ],
            settings=Settings(),
        )
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            result = generate_requirement_description(**request)
        self.assertEqual(result, DOCUMENT)
        blocks = model.invoke.call_args.args[0][0].content
        self.assertEqual(len(blocks), 1)
        self.assertIn("【文档 1：roles.docx】", blocks[0]["text"])
        self.assertIn("DOCX business roles\nApproval workflow", blocks[0]["text"])
        self.assertIn("【文档 2：workflow.pdf】", blocks[0]["text"])
        self.assertIn("PDF business workflow", blocks[0]["text"])
        self.assertIn("优先采用文档中的业务流程", blocks[0]["text"])

    def test_pdf_without_text_is_rejected_before_model_call(self):
        """无文字 PDF 不会触发模型调用，并提示需要 OCR。"""
        with patch("app.services.requirement_description_generator.create_chat_model") as factory:
            with self.assertRaisesRegex(ValueError, "OCR"):
                generate_requirement_description(
                    **generator_input(
                        html_documents=[], screenshots=[], supplement="",
                        requirement_documents=[{"name": "scan.pdf", "base64": pdf_base64(False)}],
                        settings=Settings(),
                    )
                )
        factory.assert_not_called()

    def test_empty_input_is_rejected_before_model_call(self):
        """三类素材全为空时不调用模型。"""
        with patch("app.services.requirement_description_generator.create_chat_model") as factory:
            with self.assertRaisesRegex(ValueError, "至少提供"):
                generate_requirement_description(
                    **generator_input(html_documents=[], screenshots=[], supplement="")
                )
        factory.assert_not_called()

    def test_supported_image_uses_actual_signature_instead_of_wrong_declaration(self):
        """JPEG 内容即使被命名为 PNG，也按真实 JPEG 类型交给模型。"""
        model = Mock()
        model.invoke.return_value = AIMessage(content=DOCUMENT)
        jpeg = base64.b64encode(b"\xff\xd8\xff" + b"jpeg-image-data").decode("ascii")
        settings = Settings(model_transport="direct", model_provider="anthropic")
        request = generator_input(
            html_documents=[], requirement_documents=[], supplement="",
            screenshots=[{"name": "screen.png", "mediaType": "image/png", "base64": jpeg}],
            settings=settings,
        )
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            result = generate_requirement_description(**request)
        self.assertEqual(result, DOCUMENT)
        image = model.invoke.call_args.args[0][0].content[2]
        self.assertEqual(image["source"]["media_type"], "image/jpeg")
        self.assertEqual(image["source"]["data"], jpeg)

    def test_unsupported_actual_image_reports_position_and_filename(self):
        """批量图片中的不支持文件明确指出序号和名称，并在模型调用前停止。"""
        heic = base64.b64encode(b"\x00\x00\x00\x18ftypheic-image-data").decode("ascii")
        request = generator_input(
            html_documents=[], requirement_documents=[], supplement="",
            screenshots=[
                {"name": "ok.png", "mediaType": "image/png", "base64": PNG_BASE64},
                {"name": "bad.jpg", "mediaType": "image/jpeg", "base64": heic},
            ],
            settings=Settings(),
        )
        with patch("app.services.requirement_description_generator.create_chat_model") as factory:
            with self.assertRaises(ValueError) as caught:
                generate_requirement_description(**request)
        self.assertIn("图片 2（bad.jpg）", str(caught.exception))
        self.assertIn("不是受支持的 PNG、JPEG 或 WebP", str(caught.exception))
        factory.assert_not_called()

    def test_model_request_size_guard_stops_before_provider_call(self):
        """最终文本与图片估算体积过大时，不发送必然失败的供应商请求。"""
        with patch("app.services.requirement_description_generator.MAX_MODEL_REQUEST_BYTES", 100):
            with patch("app.services.requirement_description_generator.create_chat_model") as factory:
                with self.assertRaisesRegex(ValueError, "模型请求过大"):
                    generate_requirement_description(**generator_input(settings=Settings()))
        factory.assert_not_called()

    def test_provider_request_too_large_returns_actionable_message(self):
        """供应商 413 转换为中文体积提示，而不是直接暴露底层英文异常。"""
        model = Mock()
        error = RuntimeError("length limit exceeded")
        error.status_code = 413
        model.invoke.side_effect = error
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            with self.assertLogs("app.services.requirement_description_generator", level="ERROR"):
                with self.assertRaisesRegex(ValueError, "过大的请求"):
                    generate_requirement_description(
                        **generator_input(html_documents=[], screenshots=[], settings=Settings())
                    )

    def test_timeout_uses_extended_budget_and_returns_actionable_message(self):
        """读取超时使用当前动作的 300 秒预算，并转换为可理解的业务错误。"""
        model = Mock()
        model.invoke.side_effect = httpx.ReadTimeout("read timed out")
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            with self.assertLogs("app.services.requirement_description_generator", level="ERROR"):
                with self.assertRaisesRegex(ValueError, "超过 300 秒"):
                    generate_requirement_description(
                        **generator_input(html_documents=[], screenshots=[], settings=Settings())
                    )

    def test_model_failure_log_has_material_counts_without_source_text(self):
        """供应商异常保留诊断堆栈，但日志上下文不主动记录用户素材正文。"""
        model = Mock()
        model.invoke.side_effect = RuntimeError("provider rejected input")
        request = generator_input(
            html_documents=[{"name": "private.html", "content": "<main>PRIVATE_SOURCE</main>"}],
            screenshots=[], requirement_documents=[], supplement="PRIVATE_SUPPLEMENT",
            settings=Settings(),
        )
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            with self.assertLogs("app.services.requirement_description_generator", level="ERROR") as logs:
                with self.assertRaisesRegex(RuntimeError, "provider rejected"):
                    generate_requirement_description(**request)
        output = "\n".join(logs.output)
        self.assertIn("html=1 screenshots=0 documents=0", output)
        self.assertIn("provider rejected input", output)
        self.assertNotIn("PRIVATE_SOURCE", output)
        self.assertNotIn("PRIVATE_SUPPLEMENT", output)

    def test_invalid_image_and_incomplete_document_never_return(self):
        """伪造图片和不完整模板直接报错，不产生可回填空结果。"""
        with self.assertRaisesRegex(ValueError, "Base64"):
            generate_requirement_description(
                **generator_input(
                    html_documents=[], supplement="",
                    screenshots=[{"name": "fake.png", "base64": "%%%", "mediaType": "image/png"}],
                    settings=Settings(),
                )
            )
        model = Mock()
        model.invoke.return_value = AIMessage(content="只有一段普通文本")
        with patch("app.services.requirement_description_generator.create_chat_model", return_value=model):
            with self.assertRaisesRegex(ValueError, "完整章节"):
                generate_requirement_description(
                    **generator_input(html_documents=[], screenshots=[], settings=Settings())
                )


class RequirementDescriptionProtocolTests(unittest.IsolatedAsyncioTestCase):
    """验证独立 AG-UI 流的成功、失败与完整运行生命周期。"""

    async def collect(self, payload: dict) -> list[dict]:
        """消费 SSE 文本并解析事件，不启动真实 HTTP 服务。"""
        stream = build_requirement_description_ag_ui_stream(payload=payload)
        return [json.loads(frame.splitlines()[0].removeprefix("data: ")) async for frame in stream if frame.strip()]

    def payload(self) -> dict:
        """构造带固定身份的 AG-UI 请求。"""
        return {"runId": "run-requirement", "threadId": "thread-requirement", "forwardedProps": {"requirementDescription": valid_input()}}

    async def test_success_returns_description_envelope(self):
        """成功结果由公共信封补充 completed 状态并返回正文。"""
        with patch("app.protocols.requirement_description.generate_requirement_description", return_value=DOCUMENT) as generate:
            events = await self.collect(self.payload())
        custom = [event for event in events if event.get("type") == "CUSTOM"]
        self.assertEqual(custom[-1]["value"]["status"], "completed")
        self.assertEqual(custom[-1]["value"]["description"], DOCUMENT)
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        generate.assert_called_once_with(
            html_documents=valid_input()["htmlDocuments"],
            screenshots=valid_input()["screenshots"],
            requirement_documents=[],
            supplement=valid_input()["supplement"],
        )

    async def test_invalid_screenshot_returns_structured_failure(self):
        """图片校验失败进入 AG-UI 失败信封，不抛出未处理异常。"""
        payload = self.payload()
        payload["forwardedProps"]["requirementDescription"]["screenshots"][0]["base64"] = "%%%"
        events = await self.collect(payload)
        custom = [event for event in events if event.get("type") == "CUSTOM"]
        self.assertEqual(custom[-1]["value"]["status"], "failed")
        self.assertIn("Base64", custom[-1]["value"]["error"]["message"])
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
    async def test_input_validation_does_not_echo_large_source_fields(self):
        """结构校验失败只返回简短原因，不回显 HTML 或 Base64 原文。"""
        payload = self.payload()
        payload["forwardedProps"]["requirementDescription"]["htmlDocuments"][0]["content"] = "  "
        events = await self.collect(payload)
        custom = [event for event in events if event.get("type") == "CUSTOM"]
        self.assertEqual(custom[-1]["value"]["status"], "failed")
        self.assertEqual(
            custom[-1]["value"]["error"]["message"],
            "素材输入不符合要求，请至少提供一项，并检查格式、大小与数量。",
        )
        self.assertNotIn(PNG_BASE64, json.dumps(custom[-1]["value"]))


if __name__ == "__main__":
    unittest.main()

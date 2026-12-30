"""新建应用事务中的文档、HTML 与静态资源落盘回归。"""

from __future__ import annotations

import base64
import asyncio
import hashlib
import json
import os
import stat
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.config import Settings
from app.protocols.requirement_materials import build_requirement_material_stream, requirement_material_capabilities
from app.services.requirement_material_browser import browse_requirement_materials
from app.services.application_creation import initialize_application
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.services.requirement_document_parser import (
    MAX_MATERIAL_FILE_BYTES, MaterialFileRequest, MaterialRecognitionEntry, parse_requirement_file,
)
from app.services.requirement_document_recognition import recognize_requirement_file
from app.services.requirement_material_files import prepare_requirement_files, write_requirement_files
from app.services.requirement_materials import read_requirement_material_manifest


def _file(name: str, raw: bytes, kind: str = "document") -> MaterialFileRequest:
    """静态解析合成文件并附上固定识别摘要，模拟真实创建请求且不调用模型。"""
    request = MaterialFileRequest(
        kind=kind, name=name, mediaType="application/octet-stream",
        data=base64.b64encode(raw).decode("ascii"),
    )
    request.entries = [MaterialRecognitionEntry(
        materialId=entry.material_id, name=entry.name, kind=entry.kind,
        observations=f"{entry.name} 的原始识别摘要", visualNotes="顶部摘要与内容分区" if entry.kind == "html" else "",
        issues=[*entry.issues, "识别时记录的材料提示"],
        sourceLocations=[{"text": "原始材料线索", "source": "行 1", "certainty": "fact"}],
    ) for entry in parse_requirement_file(request).entries]
    return request


class ApplicationCreationMaterialTests(unittest.TestCase):
    """所有文件都在隔离目录中合成，不调用模型或外部服务。"""

    def setUp(self) -> None:
        """准备空工作区和最小无数据库配置。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.target = self.root / "project"
        self.configuration = {
            "schemaVersion": 6, "configRevision": 1, "appName": "材料创建测试",
            "auth": {"enable": False, "yht": {
                "clientId": "", "privateKey": "", "publicKey": "", "centerPublicKey": "",
                "centerUri": "", "authorizeUri": "", "redirectUri": "", "endUrl": "", "logoutShareJs": "",
            }},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "datasource": {"type": "none"},
        }
        patcher = patch("app.services.application_creation.tempfile.gettempdir", return_value=str(self.root))
        patcher.start()
        self.addCleanup(patcher.stop)

    def create(self, files: list[MaterialFileRequest]):
        """通过生产创建入口保存配置和材料。"""
        return initialize_application(
            str(self.target), application_id="application-materials", application_name="材料创建测试",
            configuration=self.configuration, thread_id="thread-materials", requirement_files=files,
        )

    def test_creation_saves_original_documents_html_and_resources(self) -> None:
        """原始 DOC/Markdown、HTML 条目和 CSS 均按受控路径进入工作区。"""
        markdown = "# 学习规则\n\n完成当前阶段后解锁。\n".encode()
        output = BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("prototype/index.html", "<main>学习内容</main>")
            package.writestr("prototype/site.css", "main{display:block}")
        requests = [_file("规则.md", markdown), _file("原型.zip", output.getvalue(), "html")]
        with patch("app.protocols.requirement_materials.recognize_requirement_file") as recognize:
            self.create(requests)
        recognize.assert_not_called()
        metadata = self.target / ".devagentstudio"
        manifest = json.loads((metadata / "runtime/requirement-materials.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["thread_id"], "thread-materials")
        self.assertEqual(len(manifest["documents"]), 2)
        by_name = {item["name"]: item for item in manifest["documents"]}
        self.assertEqual((metadata / by_name["规则.md"]["relativePath"]).read_bytes(), markdown)
        self.assertIn("prototype/index.html", by_name)
        css = metadata / f"inputs/materials/{manifest['documents'][1]['relativePath'].split('/')[2]}/prototype/site.css"
        self.assertEqual(css.read_text(encoding="utf-8"), "main{display:block}")
        self.assertTrue(all(len(item["materialId"]) == 64 for item in manifest["documents"]))
        for request in requests:
            for result in request.entries:
                record = by_name[result.name]
                self.assertEqual(record["observations"], result.observations)
                self.assertEqual(record["visualNotes"], result.visual_notes)
                self.assertEqual(record["issues"], result.issues)
                self.assertEqual(record["sourceLocations"], result.source_locations)
        restored = read_requirement_material_manifest(self.target)
        self.assertEqual(restored.documents[1].visual_notes, "顶部摘要与内容分区")
        self.assertEqual(restored.documents[0].source_locations, requests[0].entries[0].source_locations)

    def test_long_recognition_result_can_create_and_browse_original(self) -> None:
        """真实长文件识别回执按当前合同创建应用，CRLF 与材料尾部原字节不变。"""
        title = "# 归档需求\r\n"
        raw = (title + "学习记录。" * 42_000 + "\r\n仅管理员可导出。\r\n").encode("utf-8")
        request = MaterialFileRequest(kind="document", name="长需求.md", mediaType="text/markdown",
                                      data=base64.b64encode(raw).decode("ascii"))
        model = AsyncMock(return_value='{"observations":"归档需求","facts":[{"text":"仅管理员可导出","source":"行 3"}]}')
        with patch("app.services.requirement_document_recognition._stream_text", new=model):
            result = asyncio.run(recognize_requirement_file(request, Settings(
                model_base_url="https://model.invalid", model_api_key="fixture", model_name="fixture",
            )))
        self.assertGreater(model.await_count, 1)
        # 创建端只回传前端已使用的摘要合同，不带模型专用 fields 或分段元数据。
        fields = ("materialId", "name", "kind", "observations", "visualNotes", "issues", "sourceLocations")
        entries = [{key: item[key] for key in fields} for item in result["entries"]]
        self.create([MaterialFileRequest.model_validate({**request.model_dump(by_alias=True), "entries": entries})])
        record = read_requirement_material_manifest(self.target).documents[0]
        self.assertEqual((self.target / ".devagentstudio" / record.relative_path).read_bytes(), raw)
        response = self.browse("read", materialId=record.material_id)[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual(response["status"], "completed")
        self.assertEqual(response["material"]["content"], raw.decode("utf-8"))
        self.assertTrue(response["material"]["extractedText"].endswith("仅管理员可导出。"))

    def test_ag_ui_create_accepts_original_requirement_files(self) -> None:
        """initialize_application 的当前 AG-UI 字段能把原文件传入同一创建事务。"""
        request = _file("规则.md", "# 学习规则\n".encode())

        async def collect() -> list[dict]:
            """收集真实生命周期事件，不替换配置或材料解析。"""
            return [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "thread-materials", "runId": "create-materials",
                    "forwardedProps": {"applicationLifecycle": {
                        "action": "initialize_application", "workspaceRoot": str(self.target),
                        "application": {"id": "application-materials", "appName": "材料创建测试"},
                        "configuration": self.configuration,
                        "requirementFiles": [request.model_dump(by_alias=True)],
                    }},
                })
            ]

        events = asyncio.run(collect())
        result = events[-1]["result"]["applicationLifecycle"]
        self.assertEqual(result["status"], "completed")
        manifest = json.loads((self.target / ".devagentstudio/runtime/requirement-materials.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["documents"][0]["name"], "规则.md")
        self.assertEqual(manifest["documents"][0]["observations"], request.entries[0].observations)
        self.assertEqual(manifest["documents"][0]["sourceLocations"], request.entries[0].source_locations)

    def test_retry_after_commit_failure_materials_use_current_planning_thread(self) -> None:
        """提交失败后重开窗口重试，目录回滚干净且材料归属本次规划线程。"""
        request = _file("规则.md", b"# rules\n")
        with patch.object(Path, "rename", side_effect=OSError("提交失败")), self.assertRaises(OSError):
            self.create([request])
        self.assertFalse(self.target.exists())
        state, _ = initialize_application(
            str(self.target), application_id="new-window", application_name="材料创建测试",
            configuration=self.configuration, thread_id="current-thread", requirement_files=[request],
        )
        self.assertEqual(state.application.id, "new-window")
        manifest = json.loads((self.target / ".devagentstudio/runtime/requirement-materials.json").read_bytes())
        self.assertEqual(manifest["thread_id"], "current-thread")

    def test_empty_material_thread_fails_before_transaction(self) -> None:
        """材料没有明确线程时必须在创建任何事务或远端检查前拒绝。"""
        self.configuration.update(repoUrl="https://repository.invalid/project.git", branchName="v1_0")
        with patch("app.services.application_creation.assert_remote_branch_available") as remote_check, \
             self.assertRaisesRegex(ValueError, "规划线程"):
            initialize_application(
                str(self.target), application_id="empty-thread", application_name="材料创建测试",
                configuration=self.configuration, thread_id="", requirement_files=[_file("规则.md", b"# rules\n")],
            )
        remote_check.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_duplicate_upload_does_not_occupy_target(self) -> None:
        """重复文件在创建前置校验中失败，不留下半个应用或覆盖材料。"""
        request = _file("规则.md", b"# rules\n")
        with self.assertRaisesRegex(ValueError, "重复"):
            self.create([request, request])
        self.assertFalse(self.target.exists())

    def test_zip_recognition_matches_by_identity_instead_of_result_order(self) -> None:
        """ZIP 识别回执可乱序，但每条摘要必须绑定重新解析的原条目且资源不冒充结果。"""
        output = BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("prototype/首页.html", "<main>首页</main>")
            package.writestr("prototype/detail.html", "<main>详情</main>")
            package.writestr("prototype/site.css", "main{display:block}")
        request = _file("原型.zip", output.getvalue(), "html")
        request.entries.reverse()
        self.create([request])
        records = read_requirement_material_manifest(self.target).documents
        self.assertEqual([record.name for record in records], ["prototype/首页.html", "prototype/detail.html"])
        self.assertEqual([record.observations for record in records], [
            f"{record.name} 的原始识别摘要" for record in records
        ])

    def test_invalid_recognition_associations_fail_before_transaction(self) -> None:
        """识别结果缺失、重复或错配时，不检查远端分支、不占用本地目录。"""
        request = _file("规则.md", b"# rules\n")
        original = request.model_dump(by_alias=True)
        entry = original["entries"][0]
        other = {**entry, "materialId": "f" * 64, "name": "other.md"}
        candidates = [
            None, [], [entry, entry], [entry, other], [other],
            [{**entry, "name": "other.md"}], [{**entry, "name": f" {entry['name']}"}],
            [{**entry, "kind": "html"}],
        ]
        self.configuration.update(repoUrl="https://repository.invalid/project.git", branchName="v1_0")
        with patch("app.services.application_creation.assert_remote_branch_available") as remote_check:
            for candidate in candidates:
                payload = {**original, "entries": candidate}
                if candidate is None:
                    payload.pop("entries")
                with self.subTest(entries=candidate), self.assertRaisesRegex(ValueError, "材料识别结果|材料.*不匹配"):
                    self.create([MaterialFileRequest.model_validate(payload)])
                self.assertEqual(list(self.root.iterdir()), [])
        remote_check.assert_not_called()

    def test_creation_result_schema_is_strict_but_recognition_upload_needs_no_results(self) -> None:
        """识别前原文件可单独解析，创建结果则拒绝额外字段、非法类型及越界数据。"""
        original = _file("规则.md", b"# rules\n").model_dump(by_alias=True)
        source = {key: value for key, value in original.items() if key != "entries"}
        request = MaterialFileRequest.model_validate(source)
        self.assertIsNone(request.entries)
        self.assertEqual(parse_requirement_file(request).entries[0].name, "规则.md")
        entry = original["entries"][0]
        for changes in (
            {"extra": "not allowed"}, {"observations": 1}, {"observations": " \t"},
            {"observations": "x" * 20_001}, {"visualNotes": "x" * 12_001},
            {"issues": [1]}, {"issues": ["x"] * 101}, {"issues": ["x" * 2001]},
            {"sourceLocations": ["line 1"]}, {"sourceLocations": [{}] * 201},
            {"sourceLocations": None}, {"materialId": "invalid"},
        ):
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                MaterialFileRequest.model_validate({**original, "entries": [{**entry, **changes}]})
        for field in ("materialId", "name", "kind", "observations", "visualNotes", "issues"):
            incomplete = {key: value for key, value in entry.items() if key != field}
            with self.subTest(missing=field), self.assertRaises(ValueError):
                MaterialFileRequest.model_validate({**original, "entries": [incomplete]})
        no_locations = {key: value for key, value in entry.items() if key != "sourceLocations"}
        self.create([MaterialFileRequest.model_validate({**original, "entries": [no_locations]})])
        record = read_requirement_material_manifest(self.target).documents[0]
        self.assertEqual(record.source_locations, [])
        self.assertEqual(record.observations, entry["observations"])

    def test_write_requires_matched_results_before_saving_any_material_bytes(self) -> None:
        """绕过创建预处理的纯解析批次不得静默以空摘要落盘，错配结果也必须拒绝。"""
        request = _file("规则.md", b"# rules\n")
        for result in (None, request.entries[0].model_copy(update={"name": "other.md"})):
            batch = parse_requirement_file(request)
            batch.entries[0].recognition = result
            with self.subTest(result=result), self.assertRaisesRegex(ValueError, "识别结果"):
                write_requirement_files(self.root / "metadata", [batch])
            self.assertEqual(list(self.root.iterdir()), [])
        prepared = prepare_requirement_files([request])
        records = write_requirement_files(self.root / "metadata", prepared)
        self.assertEqual(records[0].observations, request.entries[0].observations)

    def browse(self, action: str = "list", **fields) -> list[dict]:
        """通过真实只读协议收集 AG-UI 事件，消息只作干扰输入而非材料来源。"""
        async def collect() -> list[dict]:
            """收集官方生命周期编码结果，不调用模型或规划 Graph。"""
            return [json.loads(frame.removeprefix("data: ")) async for frame in build_requirement_material_stream(
                payload={"threadId": "browser", "runId": "browse", "messages": [
                    {"id": "chat", "role": "user", "content": "虚构聊天材料不能进入清单"},
                ], "forwardedProps": {"requirementMaterialBrowser": {
                    "action": action, "workspaceRoot": str(self.target),
                    "applicationId": "application-materials", **fields,
                }}}, settings=Settings(),
            )]
        return asyncio.run(collect())

    def test_browser_lists_real_manifest_and_reads_original_markdown_and_static_html(self) -> None:
        """已落盘材料可直接浏览，保留原文字节语义且 HTML 预览不携带可执行脚本。"""
        markdown = "# 规则\r\n\r\n逐阶段解锁。\r\n".encode("utf-8")
        html = b'<main onclick="alert(1)">Hi<script>alert(1)</script><img src="https://example.invalid/x"><a href="https://example.invalid/">open</a><iframe srcdoc="bad"></iframe></main>'
        self.create([_file("规则.md", markdown), _file("index.html", html, "html")])
        before = {path: path.read_bytes() for path in self.target.rglob("*") if path.is_file()}
        with patch("app.protocols.requirement_materials.recognize_requirement_file") as model:
            events = self.browse()
            model.assert_not_called()
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertTrue({"TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "CUSTOM", "STATE_SNAPSHOT"} <= {event["type"] for event in events})
        listing = events[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual(listing["status"], "completed")
        self.assertFalse(listing["empty"])
        self.assertEqual([item["name"] for item in listing["materials"]], ["规则.md", "index.html"])
        self.assertTrue(all("content" not in item for item in listing["materials"]))
        for item in listing["materials"]:
            material = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["material"]
            if item["kind"] == "document":
                self.assertEqual(material["content"], markdown.decode("utf-8"))
                self.assertIn("[行 1]", material["extractedText"])
            else:
                self.assertEqual(material["content"], html.decode("utf-8"))
                self.assertIn("脚本静态内容，不执行", material["extractedText"])
                for unsafe in ("<script", "onclick", " src=", " href=", "<iframe", "srcdoc"):
                    self.assertNotIn(unsafe, material["previewHtml"])
        self.assertEqual(before, {path: path.read_bytes() for path in self.target.rglob("*") if path.is_file()})
        self.assertEqual(requirement_material_capabilities()["browser"]["actions"], ["list", "read"])

    def test_browser_reads_docx_as_markdown_content_without_binary_or_model(self) -> None:
        """DOCX 在不调用模型的前提下把标题、列表与表格还原为可读 Markdown 原文，且不暴露二进制字节。"""
        output = BytesIO()
        doc_xml = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>系统概述</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>需求段落</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
            '<w:r><w:t>支持按周排期</w:t></w:r></w:p>'
            '<w:tbl>'
            '<w:tr><w:tc><w:p><w:r><w:t>角色</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>权限</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t>管理员</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>编辑|导出</w:t></w:r></w:p></w:tc></w:tr>'
            '</w:tbl>'
            '</w:body></w:document>'
        )
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("word/document.xml", doc_xml)
        self.create([_file("需求.docx", output.getvalue())])
        item = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]
        material = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["material"]
        self.assertIn("[段落 2] 需求段落", material["extractedText"])
        self.assertIn("# 系统概述", material["content"])
        self.assertIn("需求段落", material["content"])
        self.assertIn("- 支持按周排期", material["content"])
        self.assertIn("| 角色 | 权限 |", material["content"])
        self.assertIn("| 管理员 | 编辑\\|导出 |", material["content"])
        self.assertNotIn("PK\x03\x04", material["content"])
        self.assertEqual(material["issues"], [])

    def test_browser_reads_image_with_recognition_and_page_name(self) -> None:
        """浏览截图材料时返回原图 Data URL 与新建应用阶段的润色识别结果。"""
        from PIL import Image
        with Image.new("RGB", (128, 128), "white") as img, BytesIO() as buf:
            img.save(buf, format="PNG")
            png = buf.getvalue()
        image_request = {
            "name": "甘特排期.png",
            "pageName": "研发排期台",
            "observations": "截图展示甘特图排期看板，支持新建需求和抽屉查看详情。",
            "visualNotes": "浅色顶栏配白色表格主区。",
            "recognition": {
                "pages": [{
                    "visible_information": ["需求编号", "排期周期"],
                    "visible_controls": ["新建需求", "导出"],
                }],
            },
            "image": {
                "mediaType": "image/png",
                "data": base64.b64encode(png).decode("ascii"),
            },
        }
        initialize_application(
            str(self.target), application_id="application-materials", application_name="材料创建测试",
            configuration=self.configuration, thread_id="thread-materials",
            requirement_images=[image_request],
        )
        item = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]
        material = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["material"]
        self.assertEqual(material["kind"], "image")
        self.assertTrue(material["dataUrl"].startswith("data:image/png;base64,"))
        self.assertEqual(material["pageName"], "研发排期台")
        self.assertEqual(material["observations"], "截图展示甘特图排期看板，支持新建需求和抽屉查看详情。")
        self.assertEqual(material["visualNotes"], "浅色顶栏配白色表格主区。")
        self.assertEqual(material["recognition"]["pages"][0]["visible_controls"], ["新建需求", "导出"])

    def test_browser_inlines_same_batch_css_js_and_images_into_bundle_html_and_blocks_symlinks(self) -> None:
        """浏览 HTML 工程 ZIP 时原样保留 content，额外输出内联同包 CSS/JS/图片的 bundleHtml，并拒绝符号链接资源。"""
        index_html = (
            '<!DOCTYPE html><html><head>'
            '<link rel="stylesheet" href="css/base.css">'
            '<script defer src="js/app.js"></script>'
            '<!-- <script src="js/commented.js"></script> -->'
            '</head><body><img src="img/logo.svg"><div id="app"></div></body></html>'
        )
        output = BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("index.html", index_html)
            package.writestr("css/base.css", '@import "./sub.css";\nbody{background:url("../img/logo.svg")}')
            package.writestr("css/sub.css", ".panel{color:#111}/* </style> */")
            package.writestr("js/app.js", 'const tag = "</script>"; window.__boot = true;')
            package.writestr("js/commented.js", "window.__should_not_inline = true;")
            package.writestr("img/logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        self.create([_file("工程.zip", output.getvalue(), "html")])
        item = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]
        material = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["material"]
        # 原始 HTML 源码不变，静态白名单 previewHtml 不含脚本，bundleHtml 完整内联同包本地资源。
        self.assertEqual(material["content"], index_html)
        self.assertNotIn("<script", material["previewHtml"])
        bundle = material["bundleHtml"]
        self.assertNotIn('<link rel="stylesheet"', bundle)
        self.assertIn('data-material-asset="css/base.css"', bundle)
        self.assertIn(".panel{color:#111}", bundle)
        self.assertNotIn("</style> */", bundle)
        self.assertIn("data:image/svg+xml;base64,", bundle)
        self.assertIn('data-material-asset="js/app.js"', bundle)
        self.assertIn(r'const tag = "<\/script>";', bundle)
        self.assertLess(bundle.index('<div id="app"></div>'), bundle.index('data-material-asset="js/app.js"'))
        self.assertNotIn("__should_not_inline", bundle)

        # 多文件 HTML 工程返回完整 projectFiles 清单，并支持通过同一只读 AG-UI 按 assetPath 查看单个源码文件。
        self.assertEqual(
            [entry["path"] for entry in material["projectFiles"]],
            ["css/base.css", "css/sub.css", "img/logo.svg", "index.html", "js/app.js", "js/commented.js"],
        )
        asset_resp = self.browse("read", materialId=item["materialId"], assetPath="js/app.js")[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual(asset_resp["status"], "completed")
        self.assertEqual(asset_resp["asset"]["path"], "js/app.js")
        self.assertIn("window.__boot = true;", asset_resp["asset"]["content"])
        # 非法越界 assetPath 与 list 携带 assetPath 均明确失败。
        self.assertEqual(
            self.browse("read", materialId=item["materialId"], assetPath="../outside.js")[-1]["result"]["requirementMaterialBrowser"]["status"],
            "failed",
        )
        self.assertEqual(
            self.browse("list", assetPath="js/app.js")[-1]["result"]["requirementMaterialBrowser"]["status"],
            "failed",
        )

        # 安全回归：把同包 css/base.css 替换为指向工作区外文件的符号链接后必须拒绝读取。
        batch_id = item["relativePath"].split("/")[2]
        outside = self.root / "secret.css"
        outside.write_text("body{content:'secret'}", encoding="utf-8")
        target_css = self.target / ".devagentstudio" / "inputs" / "materials" / batch_id / "css" / "base.css"
        target_css.unlink()
        target_css.symlink_to(outside)
        failed = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual(failed["status"], "failed")
        failed_asset = self.browse("read", materialId=item["materialId"], assetPath="css/base.css")[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual(failed_asset["status"], "failed")

    def test_browser_rejects_damaged_manifest_and_symlinked_application_identity(self) -> None:
        """清单损坏、生命周期链接和工作区别名必须明确失败而非返回空材料。"""
        self.create([_file("规则.md", b"# rules\n")])
        manifest = self.target / ".devagentstudio/runtime/requirement-materials.json"
        original = manifest.read_bytes()
        manifest.write_bytes(b"invalid")
        self.assertEqual(self.browse()[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
        manifest.write_bytes(original)
        alias = self.root / "alias"
        alias.symlink_to(self.target, target_is_directory=True)
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(alias), "application-materials")
        identity = self.target / ".devagentstudio/application-lifecycle.json"
        outside = self.root / "identity.json"
        outside.write_bytes(identity.read_bytes())
        identity.unlink()
        identity.symlink_to(outside)
        self.assertEqual(self.browse()[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")

    def test_browser_empty_missing_and_invalid_requests_have_explicit_results(self) -> None:
        """无材料为空，未知身份、原文缺失和无效请求为完整失败而不是假成功。"""
        self.create([])
        result = self.browse()[-1]["result"]["requirementMaterialBrowser"]
        self.assertEqual((result["materials"], result["empty"]), ([], True))
        for action, fields in (("read", {"materialId": "f" * 64}), ("list", {"applicationId": "other"}),
                               ("list", {"path": "../outside"}), ("read", {}),
                               ("list", {"materialId": "f" * 64}), ("list", {"workspaceRoot": "relative"})):
            events = self.browse(action, **fields)
            self.assertEqual(events[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
            self.assertEqual(events[-1]["type"], "RUN_FINISHED")
            self.assertNotIn(str(self.target), json.dumps(events))

    def test_browser_rejects_tampering_traversal_and_linked_files_or_parent_directories(self) -> None:
        """读取合同拒绝路径穿越、有效格式替换、symlink、hardlink 和目录重定向。"""
        self.create([_file("规则.md", b"# rules\n")])
        manifest_path = self.target / ".devagentstudio/runtime/requirement-materials.json"
        original = manifest_path.read_bytes()
        manifest = json.loads(original)
        record = manifest["documents"][0]
        target = self.target / ".devagentstudio" / record["relativePath"]
        material_id = record["materialId"]
        for path in ("inputs/materials/../outside.md", "C:/outside.md", "inputs\\materials\\outside.md",
                     "inputs/materials/" + "a" * 64 + "/CON.md", "inputs/materials/" + "a" * 64 + "/x.md:stream"):
            manifest["documents"][0]["relativePath"] = path
            manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))
            self.assertEqual(self.browse("read", materialId=material_id)[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
        manifest_path.write_bytes(original)
        target.write_bytes(b"# other\n")
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", material_id)
        target.unlink()
        self.assertEqual(self.browse("read", materialId=material_id)[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
        self.assertEqual(len(self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"]), 1)
        outside = self.root / "outside.md"
        outside.write_bytes(b"# rules\n")
        target.symlink_to(outside)
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", material_id)
        target.unlink()
        os.link(outside, target)
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", material_id)
        target.unlink()
        target.parent.rmdir()
        target.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", material_id)

    def test_browser_rejects_mixed_product_actions_with_complete_failure_lifecycle(self) -> None:
        """浏览与识别、合并、绑定不能混跑，失败也必须有完整独立 AG-UI 生命周期。"""
        async def collect(other_action: str) -> list[dict]:
            """构造混合字段请求，检查路由在任何业务操作前拒绝。"""
            return [json.loads(frame.removeprefix("data: ")) async for frame in build_requirement_material_stream(
                payload={"threadId": "browser", "runId": "mixed", "forwardedProps": {
                    "requirementMaterialBrowser": {"action": "list", "workspaceRoot": str(self.target),
                                                   "applicationId": "application-materials"},
                    other_action: {},
                }}, settings=Settings(),
            )]

        for other_action in ("requirementImages", "requirementFile", "requirementMaterialMerge",
                             "requirementMaterial", "requirementMaterialReferences"):
            with self.subTest(action=other_action), patch("app.protocols.requirement_materials.browse_requirement_materials") as browse:
                events = asyncio.run(collect(other_action))
                browse.assert_not_called()
                self.assertEqual([event["type"] for event in events], [
                    "RUN_STARTED", "TEXT_MESSAGE_START", "CUSTOM", "STATE_SNAPSHOT",
                    "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_FINISHED",
                ])
                result = events[-1]["result"]["requirementMaterialBrowser"]
                self.assertEqual(result["status"], "failed")
                self.assertEqual(events[2]["name"], "requirement-material-browser")
                self.assertEqual(events[2]["value"], result)
                self.assertEqual(events[3]["snapshot"]["requirementMaterialBrowser"], result)
                self.assertNotIn(str(self.target), json.dumps(events))

    def test_browser_limits_disk_file_manifest_and_lifecycle_before_parsing(self) -> None:
        """原文、清单及应用身份均有读取预算，大文件明确失败且不进入静态解析。"""
        self.create([_file("规则.md", b"# rules\n")])
        manifest_path = self.target / ".devagentstudio/runtime/requirement-materials.json"
        manifest_raw = manifest_path.read_bytes()
        item = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]
        target = self.target / ".devagentstudio" / item["relativePath"]
        with target.open("r+b") as stream:
            stream.truncate(MAX_MATERIAL_FILE_BYTES + 1)
        with patch("app.services.requirement_material_browser.parse_document") as parser:
            self.assertEqual(self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
            parser.assert_not_called()
        target.write_bytes(b"# rules\n")
        with manifest_path.open("r+b") as stream:
            stream.truncate(2 * 1024 * 1024 + 1)
        self.assertEqual(self.browse()[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
        manifest_path.write_bytes(manifest_raw)
        identity = self.target / ".devagentstudio/application-lifecycle.json"
        with identity.open("r+b") as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        self.assertEqual(self.browse()[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")

    def test_browser_preserves_bom_crlf_and_declared_chinese_html_encoding(self) -> None:
        """原文只解码而不改行尾，GB18030 声明与带 BOM 的 UTF-8 沿当前解析合同读取。"""
        markdown = b"\xef\xbb\xbf" + "# 需求\r\n\r\n正文。\r\n".encode("utf-8")
        html = '<meta charset="gb18030"><main>原型页面</main>'.encode("gb18030")
        self.create([_file("需求.md", markdown), _file("页面.html", html, "html")])
        for item in self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"]:
            material = self.browse("read", materialId=item["materialId"])[-1]["result"]["requirementMaterialBrowser"]["material"]
            expected = markdown.decode("utf-8-sig") if item["kind"] == "document" else html.decode("gb18030")
            self.assertEqual(material["content"], expected)

    def test_browser_rejects_invalid_encoding_even_when_manifest_digest_matches(self) -> None:
        """格式校验独立于摘要校验，非法编码不能回传正文或泄漏路径。"""
        self.create([_file("规则.md", b"# rules\n"), _file("index.html", b"<main>Hi</main>", "html")])
        manifest_path = self.target / ".devagentstudio/runtime/requirement-materials.json"
        manifest = json.loads(manifest_path.read_bytes())
        for record in manifest["documents"]:
            raw = b"# \xff\n" if record["kind"] == "document" else b"<main>\xff</main>"
            target = self.target / ".devagentstudio" / record["relativePath"]
            target.write_bytes(raw)
            record["size"] = len(raw)
            record["sha256"] = hashlib.sha256(raw).hexdigest()
            record["materialId"] = hashlib.sha256(record["name"].encode("utf-8") + b"\0" + raw).hexdigest()
        manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))
        for record in manifest["documents"]:
            events = self.browse("read", materialId=record["materialId"])
            self.assertEqual(events[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")
            self.assertNotIn(str(self.target), json.dumps(events))

    def test_browser_revalidates_application_identity_after_material_read(self) -> None:
        """读取期间应用身份改变必须拒绝结果，不能继续返回另一应用的材料。"""
        self.create([_file("规则.md", b"# rules\n")])
        identity = self.target / ".devagentstudio/application-lifecycle.json"
        original = identity.read_bytes()
        material_id = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]["materialId"]

        def changed_manifest(workspace):
            """真实读取清单后模拟应用生命周期身份被并发替换。"""
            manifest = read_requirement_material_manifest(workspace)
            lifecycle = json.loads(identity.read_bytes())
            lifecycle["application"]["id"] = "another-application"
            identity.write_bytes(json.dumps(lifecycle).encode("utf-8"))
            return manifest

        for action, fields in (("list", {}), ("read", {"materialId": material_id})):
            identity.write_bytes(original)
            with self.subTest(action=action), \
                 patch("app.services.requirement_material_browser.read_requirement_material_manifest", side_effect=changed_manifest):
                self.assertEqual(self.browse(action, **fields)[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")

    def test_browser_manifest_disappearance_during_read_is_not_empty_success(self) -> None:
        """清单已开始读取后被删除属于并发失败，不能伪装为最初就没有材料。"""
        self.create([_file("规则.md", b"# rules\n")])
        target = self.target / ".devagentstudio/runtime/requirement-materials.json"
        original_lstat = Path.lstat
        calls = 0

        def disappearing_manifest(path):
            """第二次清单路径检查前删除文件，保留其它真实磁盘检查。"""
            nonlocal calls
            if path == target:
                calls += 1
                if calls == 2:
                    raise FileNotFoundError("模拟清单路径在读取期间消失。")
            return original_lstat(path)

        with patch.object(Path, "lstat", disappearing_manifest):
            self.assertEqual(self.browse()[-1]["result"]["requirementMaterialBrowser"]["status"], "failed")

    def test_browser_windows_ctime_semantics_reparse_points_and_mutation_protection(self) -> None:
        """模拟 Windows 句柄 ctime 差异仍可读，重解析点和真实并发字节修改仍被拒绝。"""
        self.create([_file("规则.md", b"# rules\n")])
        item = self.browse()[-1]["result"]["requirementMaterialBrowser"]["materials"][0]
        target = self.target / ".devagentstudio" / item["relativePath"]
        original_fstat = os.fstat
        original_lstat = Path.lstat

        def windows_handle(fd):
            """只改变句柄 ctime，不改变可靠文件身份和同源版本比较。"""
            info = original_fstat(fd)
            return SimpleNamespace(**{name: getattr(info, name) for name in (
                "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_nlink", "st_mode",
            )}, st_ctime_ns=info.st_ctime_ns + 100)

        with patch("app.services.requirement_material_images.os.fstat", side_effect=windows_handle), \
             patch.object(os, "O_NOFOLLOW", 0, create=True):
            self.assertEqual(browse_requirement_materials(str(self.target), "application-materials", item["materialId"])["material"]["content"], "# rules\n")

        for unsafe_path in (target, target.parent):
            def reparse_path(path):
                """给文件或父目录附加 Windows 重解析属性，缺少 O_NOFOLLOW 仍须拒绝。"""
                info = original_lstat(path)
                if path != unsafe_path:
                    return info
                return SimpleNamespace(**{name: getattr(info, name) for name in (
                    "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink", "st_mode",
                )}, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)

            with self.subTest(path=unsafe_path), patch.object(Path, "lstat", reparse_path), \
                 patch.object(os, "O_NOFOLLOW", 0, create=True), self.assertRaises(ValueError):
                browse_requirement_materials(str(self.target), "application-materials", item["materialId"])

        def unavailable_identity(path):
            """模拟 Windows 文件标识不可用，不允许静默跳过身份保护。"""
            info = original_lstat(path)
            if path != target:
                return info
            return SimpleNamespace(**{name: getattr(info, name) for name in (
                "st_dev", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink", "st_mode",
            )}, st_ino=0)

        with patch.object(Path, "lstat", unavailable_identity), self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", item["materialId"])
        calls = 0

        def changing_path(path):
            """第二次目标路径检查前修改文件，保留真实并发变化防护。"""
            nonlocal calls
            if path == target:
                calls += 1
                if calls == 2:
                    path.write_bytes(b"# changed\n")
            return original_lstat(path)

        with patch.object(Path, "lstat", changing_path), self.assertRaises(ValueError):
            browse_requirement_materials(str(self.target), "application-materials", item["materialId"])

    def test_static_html_preview_detects_script_rendered_empty_body(self) -> None:
        """仅靠脚本挂载内容的空壳 HTML 标记 previewHasContent=False，静态内容 HTML 标记 True。"""
        from app.services.requirement_material_browser import _static_html_preview

        script_only = (
            "<!doctype html><html><head><title>排期台</title><style>body{background:#F3F5F9}</style></head>"
            "<body><div class='root'></div><script>document.body.innerHTML='<h1>hi</h1>'</script></body></html>"
        )
        preview, has_content = _static_html_preview(script_only)
        self.assertFalse(has_content)
        self.assertNotIn("<script>", preview)

        static_html = "<!doctype html><html><head><title>订单</title></head><body><h1>订单列表</h1></body></html>"
        preview2, has_content2 = _static_html_preview(static_html)
        self.assertTrue(has_content2)
        self.assertIn("订单列表", preview2)


if __name__ == "__main__":
    unittest.main()

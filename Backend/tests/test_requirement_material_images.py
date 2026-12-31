"""原图材料在创建事务、当前审阅门和 AG-UI 读取之间的集成回归。"""

from __future__ import annotations

import asyncio
import base64
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
from pydantic import ValidationError

from app.config import Settings
from app.protocols.requirement_materials import (
    _MaterialReferenceRequest, _run_material_reference_action, build_requirement_material_stream,
)
from app.services.application_creation import initialize_application
from app.services.application_lifecycle import create_application_lifecycle
from app.services.requirement_material_browser import browse_requirement_materials
from app.services.requirement_material_images import (
    RequirementImageUpload, prepare_requirement_images, read_requirement_image, write_requirement_image,
)
from app.services.requirement_materials import (
    RequirementImageRecord, read_requirement_materials, write_requirement_materials,
)


class RequirementMaterialImagesTests(unittest.TestCase):
    """使用合成图片和模拟 checkpoint，不调用模型或真实应用工作区。"""

    def setUp(self) -> None:
        """准备一张带文件名和完整候选字段的 PNG 原图。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.metadata = self.root / ".devagentstudio"
        self.metadata.mkdir()
        with Image.new("RGB", (1600, 100), "white") as image, BytesIO() as buffer:
            image.save(buffer, format="PNG")
            self.upload = RequirementImageUpload(
                name="客户.png", pageName="客户列表", observations="客户名称和查询按钮",
                visualNotes="上方筛选，下方表格", recognition={
                    "pages": [{"pageId": "customers"}],
                    "authorization_requirements": {
                        "enabled": True, "restrictedPages": ["模型猜测"], "restrictedOperations": ["模型猜测"],
                    },
                },
                image={"mediaType": "image/png", "data": base64.b64encode(buffer.getvalue()).decode("ascii")},
            )
        self.prepared = prepare_requirement_images([self.upload])[0]
        self.record = RequirementImageRecord(
            **self.prepared.evidence.model_dump(by_alias=True),
            materialId=self.prepared.material_id, name=self.prepared.source_name,
            relativePath=self.prepared.relative_path, mediaType=self.prepared.media_type,
            sha256=self.prepared.sha256, size=self.prepared.size,
        )
        write_requirement_image(self.metadata, self.prepared)
        write_requirement_materials(self.metadata, "design-thread", [self.record])
        self.pages = [{"pageId": "customers", "name": "客户列表"}, {"pageId": "orders", "name": "订单"}]

    def test_original_bytes_and_structured_evidence_are_separate(self) -> None:
        """清单保存身份与候选但不保存 Base64，读取动作返回原始 PNG 字节。"""
        stored = (self.metadata / "runtime/requirement-materials.json").read_text(encoding="utf-8")
        self.assertNotIn('"image"', stored)
        self.assertNotIn(self.upload.image.data, stored)
        self.assertEqual(read_requirement_materials(self.root, "design-thread"), [self.record])
        self.assertEqual(read_requirement_materials(self.root, "other-thread"), [])
        result = read_requirement_image(self.root, 0)
        self.assertEqual(result["mediaType"], "image/png")
        self.assertEqual(base64.b64decode(result["data"]), self.prepared.raw)
        self.assertNotEqual(self.prepared.raw, self.prepared.pixels)

    def test_original_get_has_complete_ag_ui_and_current_gate_checks(self) -> None:
        """只有当前工作区、线程和联合确认后的 UI 审阅门可以读取原图。"""
        state = {
            "workspace": str(self.root), "active_thread_id": "design-thread",
            "workflow_scope": "application_planning",
            "requirement_spec": {"confirmation_status": "confirmed"},
            "product_plan": {"confirmation_status": "confirmed", "pages": self.pages},
        }
        graph = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(values=state)))
        gate = {
            "phase": "ui_confirmation", "artifact": "ui_designs",
            "gateId": "gate", "artifactRevision": "revision",
        }

        async def run(revision: str = "revision", thread: str = "design-thread", index: int = 0):
            """调用真实协议，仅替换 checkpoint 读取。"""
            payload = {
                "threadId": "material-read", "runId": "image-read",
                "forwardedProps": {"requirementMaterialReferences": {
                    "action": "get_image", "workspaceRoot": str(self.root), "planningThreadId": thread,
                    "gateId": "gate", "artifactRevision": revision, "imageIndex": index,
                }},
            }
            with (
                patch("app.protocols.requirement_materials.checkpoint_thread_exists", new=AsyncMock(return_value=True)),
                patch("app.graph.application_planning_workflow.application_planning_graph_for_request", new=AsyncMock(return_value=graph)),
                patch("app.protocols.requirement_materials.application_planning_interrupt_from_snapshot", return_value=gate),
            ):
                return [
                    json.loads(frame.removeprefix("data: "))
                    async for frame in build_requirement_material_stream(payload=payload, settings=Settings())
                ]

        events = asyncio.run(run())
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        result = events[-1]["result"]["requirementMaterialReferences"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(base64.b64decode(result["image"]["data"]), self.prepared.raw)
        for options in ({"revision": "stale"}, {"thread": "other-thread"}, {"index": 1}):
            events = asyncio.run(run(**options))
            self.assertEqual(events[-1]["result"]["requirementMaterialReferences"]["status"], "failed")

    def test_add_image_saves_recognized_original_and_binding_without_rerecognizing(self) -> None:
        """新增截图只复核并保存已有识别结果，同时绑定目标页，不再次调用识别模型。"""
        state = {
            "workspace": str(self.root), "active_thread_id": "design-thread",
            "workflow_scope": "application_planning",
            "requirement_spec": {"confirmation_status": "confirmed"},
            "product_plan": {"confirmation_status": "confirmed", "pages": self.pages},
        }
        graph = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(values=state)))
        gate = {"phase": "ui_confirmation", "artifact": "ui_designs", "gateId": "gate", "artifactRevision": "revision"}
        raw = self.upload.model_dump(by_alias=True)
        with Image.new("RGB", (320, 180), "black") as image, BytesIO() as buffer:
            image.save(buffer, format="PNG")
            raw["image"] = {"mediaType": "image/png", "data": base64.b64encode(buffer.getvalue()).decode("ascii")}
        raw["name"] = "新增参考.png"
        upload = RequirementImageUpload.model_validate(raw)
        request = _MaterialReferenceRequest(
            action="add_image", workspaceRoot=str(self.root), planningThreadId="design-thread",
            gateId="gate", artifactRevision="revision", pageId="customers", image=upload,
        )
        with (
            patch("app.protocols.requirement_materials.checkpoint_thread_exists", new=AsyncMock(return_value=True)),
            patch("app.graph.application_planning_workflow.application_planning_graph_for_request", new=AsyncMock(return_value=graph)),
            patch("app.protocols.requirement_materials.application_planning_interrupt_from_snapshot", return_value=gate),
            patch("app.protocols.requirement_materials.recognize_requirement_image") as recognize,
        ):
            result = asyncio.run(_run_material_reference_action(request))
        recognize.assert_not_called()
        self.assertEqual(len(result.data["references"]), 2)
        binding = next(item for item in result.data["pageBindings"] if item["pageId"] == "customers")
        self.assertEqual(binding["mode"], "images")
        self.assertEqual(binding["primaryMaterialId"], binding["materialIds"][0])
        added = next(item for item in result.data["references"] if item["materialId"] == binding["materialIds"][0])
        self.assertEqual(added["name"], "新增参考.png")
        self.assertEqual(added["visualNotes"], "上方筛选，下方表格")
        self.assertEqual(read_requirement_image(self.root, added["imageIndex"])["mediaType"], "image/png")

    def test_add_html_saves_recognized_html_zip_and_binding_idempotently(self) -> None:
        """设计阶段新增 HTML 原型/工程 ZIP 经复核后原子落盘并绑定 mode=materials，重传同包幂等不冲突。"""
        import zipfile
        from app.services.requirement_document_parser import MaterialFileRequest, MaterialRecognitionEntry, parse_requirement_file

        state = {
            "workspace": str(self.root), "active_thread_id": "design-thread",
            "workflow_scope": "application_planning",
            "requirement_spec": {"confirmation_status": "confirmed"},
            "product_plan": {"confirmation_status": "confirmed", "pages": self.pages},
        }
        graph = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(values=state)))
        gate = {"phase": "ui_confirmation", "artifact": "ui_designs", "gateId": "gate", "artifactRevision": "revision"}
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("desk/index.html", '<!DOCTYPE html><html><head><link rel="stylesheet" href="css/base.css"></head><body><main>排期台</main></body></html>')
            zf.writestr("desk/css/base.css", ".desk{display:grid}")
        raw_zip = buf.getvalue()
        base_req = MaterialFileRequest(
            kind="html", name="desk.zip", mediaType="application/zip",
            data=base64.b64encode(raw_zip).decode("ascii"),
        )
        parsed = parse_requirement_file(base_req)
        base_req.entries = [MaterialRecognitionEntry(
            materialId=entry.material_id, name=entry.name, kind="html",
            observations="排期台原型摘要", visualNotes="浅色甘特工作台", issues=[], sourceLocations=[],
        ) for entry in parsed.entries]

        request = _MaterialReferenceRequest(
            action="add_html", workspaceRoot=str(self.root), planningThreadId="design-thread",
            gateId="gate", artifactRevision="revision", pageId="customers", file=base_req,
        )
        with (
            patch("app.protocols.requirement_materials.checkpoint_thread_exists", new=AsyncMock(return_value=True)),
            patch("app.graph.application_planning_workflow.application_planning_graph_for_request", new=AsyncMock(return_value=graph)),
            patch("app.protocols.requirement_materials.application_planning_interrupt_from_snapshot", return_value=gate),
        ):
            result = asyncio.run(_run_material_reference_action(request))
            # 同包再次提交保持幂等，不因已落盘而抛路径冲突。
            second = asyncio.run(_run_material_reference_action(request))
        binding = next(item for item in result.data["pageBindings"] if item["pageId"] == "customers")
        self.assertEqual(binding["mode"], "materials")
        self.assertEqual(binding["materialIds"], [parsed.entries[0].material_id])
        self.assertIsNone(binding["primaryMaterialId"])
        self.assertEqual(second.data["pageBindings"], result.data["pageBindings"])
        css_on_disk = self.metadata / f"inputs/materials/{parsed.batch_id}/desk/css/base.css"
        self.assertEqual(css_on_disk.read_text(encoding="utf-8"), ".desk{display:grid}")
        # 非法 add_html（缺少 file 或传入 document 类型）必须被严格拒绝。
        with self.assertRaises(ValidationError):
            _MaterialReferenceRequest(
                action="add_html", workspaceRoot=str(self.root), planningThreadId="design-thread",
                gateId="gate", artifactRevision="revision", pageId="customers",
            )

    def test_creation_commits_original_without_copying_to_configuration(self) -> None:
        """创建失败不占用目录，成功后保存原图、文件名和识别候选。"""
        configuration = {
            "schemaVersion": 6, "configRevision": 1, "appName": "材料测试",
            "auth": {"enable": False, "yht": {
                "clientId": "", "privateKey": "", "publicKey": "", "centerPublicKey": "",
                "centerUri": "", "authorizeUri": "", "redirectUri": "", "endUrl": "", "logoutShareJs": "",
            }},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []}, "datasource": {"type": "none"},
        }
        target = self.root / "新应用"
        with patch("app.services.application_creation.tempfile.gettempdir", return_value=str(self.root)):
            with patch.object(Path, "rename", side_effect=OSError("提交失败")):
                with self.assertRaisesRegex(OSError, "提交失败"):
                    initialize_application(
                        str(target), application_id="image-test", application_name="材料测试",
                        configuration=configuration, thread_id="design-thread", requirement_images=[self.upload],
                    )
            self.assertFalse(target.exists())
            _, saved = initialize_application(
                str(target), application_id="image-test", application_name="材料测试",
                configuration=configuration, thread_id="design-thread", requirement_images=[self.upload],
            )
        self.assertEqual(saved, configuration)
        self.assertEqual(base64.b64decode(read_requirement_image(target, 0)["data"]), self.prepared.raw)
        application = (target / ".devagentstudio/application.json").read_text(encoding="utf-8")
        self.assertNotIn(self.upload.image.data, application)
        manifest = json.loads((target / ".devagentstudio/runtime/requirement-materials.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["images"][0]["name"], "客户.png")
        self.assertEqual(manifest["images"][0]["recognition"]["pages"], self.upload.recognition["pages"])
        self.assertEqual(manifest["images"][0]["recognition"]["authorization_requirements"], {
            "enabled": False, "restrictedPages": [], "restrictedOperations": [],
        })

    def test_browser_reads_original_by_application_and_material_identity_without_ui_gate(self) -> None:
        """只读应用浏览不要求规划 checkpoint，但只返回所选材料的严格原图。"""
        lifecycle = create_application_lifecycle(application_id="material-browser", application_name="材料应用")
        (self.metadata / "application-lifecycle.json").write_bytes(lifecycle.model_dump_json(by_alias=True).encode("utf-8"))
        listed = browse_requirement_materials(str(self.root.resolve()), "material-browser")
        self.assertEqual(listed["materials"][0]["kind"], "image")
        material = browse_requirement_materials(str(self.root.resolve()), "material-browser", self.record.material_id)["material"]
        self.assertEqual(base64.b64decode(material["dataUrl"].split(",", 1)[1]), self.prepared.raw)
        self.assertEqual(material["extractedText"], self.record.observations)
        self.assertEqual(material["visualNotes"], self.record.visual_notes)
        with self.assertRaises(ValueError):
            browse_requirement_materials(str(self.root), "other", self.record.material_id)

    def test_image_request_rejects_paths_and_legacy_binding_shape(self) -> None:
        """协议只接受固定索引和逐页材料标识，不接受任意路径或旧图片索引绑定。"""
        base = {
            "action": "get_image", "workspaceRoot": str(self.root), "planningThreadId": "design-thread",
            "gateId": "gate", "artifactRevision": "revision", "imageIndex": 0,
        }
        for values in (
            {**base, "path": "outside.png"}, {**base, "imageIndex": 64},
            {**base, "action": "get"}, {**base, "imageIndex": None},
            {**base, "action": "add_image", "imageIndex": None},
            {**base, "action": "add_image", "imageIndex": None, "pageId": "customers"},
            {**base, "action": "get", "imageIndex": None, "pageId": "customers", "image": self.upload},
            {**base, "action": "set_binding", "imageIndex": None,
             "binding": {"imageIndex": 0, "mode": "manual", "pageId": "customers"}},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                _MaterialReferenceRequest.model_validate(values)


if __name__ == "__main__":
    unittest.main()

"""材料在目标合并需求、UI 生成池和正式 Build 引用之间的模拟集成回归。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessageChunk

from app.config import Settings
from app.graph.nodes.ui_confirmation import _enqueue_ui_design_generation, _latest_ui_designs
from app.protocols.requirement_materials import _MaterialReferenceRequest, _run_material_reference_action
from app.services.requirement_material_images import prepare_requirement_images, write_requirement_image
from app.services.requirement_materials import (
    RequirementDocumentRecord, RequirementImageRecord, RequirementMaterialBinding, requirement_material_references,
    write_requirement_materials,
)
from app.services.ui_design_generation_pool import UiDesignGenerationPool
from app.services.ui_design_generator import generate_page_react_code, load_page_code
from app.workspace.prd_documents import PRODUCT, persist_prd, prepare_prd, read_prd
from app.workspace.spec_documents import load_ui_designs_json, ui_designs_json_path, write_ui_designs_json
from tests.test_merged_prd import MARKDOWN, revision_message, setup_workspace
from tests.test_requirement_image_recognition import synthetic_request
from tests.test_ui_design_generation_pool import FAKE_CODE


def save_images(root: Path, thread: str) -> list[RequirementImageRecord]:
    """合成两张不同原图和同批联合候选，保存当前线程清单及原始字节。"""
    records = []
    for index, color in enumerate(("white", "gray"), 1):
        prepared = prepare_requirement_images([{
            "name": f"参考{index}.png", "observations": f"观察{index}", "visualNotes": f"视觉{index}",
            "recognition": {"candidateMarker": "joint-material-candidate"},
            "image": synthetic_request(128, 128, color).model_dump(by_alias=True),
        }])[0]
        record = RequirementImageRecord(
            **prepared.evidence.model_dump(by_alias=True), materialId=prepared.material_id,
            name=prepared.source_name, relativePath=prepared.relative_path,
            mediaType=prepared.media_type, sha256=prepared.sha256, size=prepared.size,
        )
        write_requirement_image(root, prepared)
        records.append(record)
    write_requirement_materials(root, thread, records)
    return records


class RequirementMaterialMergedWorkflowTests(unittest.TestCase):
    """真正需求节点仍走合并原稿与联合确认，不调用旧需求分析器。"""

    def setUp(self):
        """创建独立应用配置和线程材料，外部 ChatModel 全部替换。"""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = setup_workspace(self.temporary.name)
        self.records = save_images(self.root, "design-thread")
        self.state = {
            "workspace": str(self.root.parent), "workflow_scope": "application_planning",
            "active_thread_id": "design-thread", "request": "保留用户原始需求",
        }

    def test_materials_reach_real_merged_node_and_joint_confirmation(self):
        """已识别的截图与 PRD/HTML 材料结果一并进入需求分析上下文，联合候选去重且保留用户原文。"""
        from app.graph.nodes.requirements import requirements
        from app.graph.nodes.merged_prd import review_document

        document = RequirementDocumentRecord(
            materialId="d" * 64, name="排期原型.html", kind="html",
            relativePath="inputs/materials/board.html", mediaType="text/html", sha256="d" * 64, size=256,
            observations="面向排期评审的甘特工作台，支持筛选、顺排与回写确认。",
            visualNotes="顶栏加六张指标卡与横向时间轴。",
            issues=["确认封网日期口径"],
            sourceLocations=[
                {"text": "单击排期条展开右侧详情抽屉", "source": "行 120", "certainty": "fact"},
                {"text": "推测可能支持键盘删除", "source": "行 150", "certainty": "inference"},
            ],
        )
        write_requirement_materials(self.root, "design-thread", self.records, [document])

        with patch("app.agents.main.merged_prd.create_chat_model") as factory, \
             patch("app.graph.nodes.requirements.analyze_requirements_with_chat_model") as old:
            stream = factory.return_value.bind_tools.return_value.stream
            stream.return_value = [AIMessageChunk(content=MARKDOWN)]
            generated = requirements(self.state)
            self.state.update(generated)
            prompt = stream.call_args.args[0]
            self.assertEqual(prompt.count("joint-material-candidate"), 1)
            self.assertIn("参考1.png", prompt)
            self.assertIn("参考2.png", prompt)
            self.assertIn("排期原型.html", prompt)
            self.assertIn("面向排期评审的甘特工作台", prompt)
            self.assertIn("单击排期条展开右侧详情抽屉", prompt)
            self.assertNotIn("推测可能支持键盘删除", prompt)
            self.assertIn("保留用户原始需求", prompt)
            old.assert_not_called()
            self.assertFalse((self.root / PRODUCT).exists())
            self.assertFalse(generated["requirements_confirmed"])
            self.state.update(review_document(self.state))
            self.state["application_planning_interaction"] = {"action": "confirm"}
            confirmed = review_document(self.state)
            self.assertTrue(confirmed["requirements_confirmed"])
            self.assertEqual(read_prd(self.root).text, MARKDOWN)

    def test_materials_reach_markdown_revision_without_changing_formal_baseline(self):
        """已有原稿仍提交 MarkdownEditBatch；截图与文档材料均进入修订上下文且不改写正式基线。"""
        from app.graph.nodes.requirements import requirements

        document = RequirementDocumentRecord(
            materialId="e" * 64, name="需求说明.docx", kind="document",
            relativePath="inputs/materials/spec.docx", mediaType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            sha256="e" * 64, size=128, observations="润色后的业务流程与校验规则。", visualNotes="",
        )
        write_requirement_materials(self.root, "design-thread", self.records, [document])
        persist_prd(self.root, prepare_prd(self.root, MARKDOWN, confirmed=True), promote=True)
        original = (self.root / "specs/product.md").read_bytes()
        self.state.update(read_prd(self.root).fields(self.root))
        self.state.update(application_planning_interaction={"action": "revise"}, request="金额必须大于 100")
        with patch("app.agents.main.merged_prd.create_chat_model") as factory:
            editor = factory.return_value.bind_tools.return_value
            editor.invoke.return_value = revision_message(("大于 0", "大于 100"))
            result = requirements(self.state)
            editor.stream.assert_not_called()
            message = editor.invoke.call_args.args[0][1].content
            self.assertIn(MARKDOWN, message)
            self.assertEqual(message.count("joint-material-candidate"), 1)
            self.assertIn("需求说明.docx", message)
            self.assertIn("润色后的业务流程与校验规则。", message)
            self.assertFalse(result["requirements_confirmed"])
            self.assertIn("大于 100", Path(result["requirement_spec_path"]).read_text(encoding="utf-8"))
            self.assertEqual((self.root / "specs/product.md").read_bytes(), original)

    def test_different_thread_does_not_import_creation_materials(self):
        """材料归属当前线程，不能使用另一规划线程的截图补写需求。"""
        from app.graph.nodes.requirements import requirements

        self.state["active_thread_id"] = "other-thread"
        with patch("app.agents.main.merged_prd.create_chat_model") as factory:
            stream = factory.return_value.bind_tools.return_value.stream
            stream.return_value = [AIMessageChunk(content=MARKDOWN)]
            requirements(self.state)
            self.assertNotIn("joint-material-candidate", stream.call_args.args[0])


class RequirementMaterialUiWorkflowTests(unittest.IsolatedAsyncioTestCase):
    """真实原图、绑定与生成池落盘；仅替换模型候选，不创建服务或前端工程。"""

    async def asyncSetUp(self):
        """准备产品页面、材料清单和一个真实后台生成池。"""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = setup_workspace(self.temporary.name)
        self.records = save_images(self.root, "design-thread")
        bundle = prepare_prd(self.root, MARKDOWN, confirmed=True)
        persist_prd(self.root, bundle, promote=True)
        self.state = {**bundle.fields(self.root), "workspace": str(self.root.parent),
            "workflow_scope": "application_planning", "active_thread_id": "design-thread"}
        self.pool = UiDesignGenerationPool(1)
        self.pool_patch = patch("app.graph.nodes.ui_confirmation.get_ui_design_generation_pool", return_value=self.pool)
        self.pool_patch.start()
        write_ui_designs_json(self.state, {"pages": [], "confirmation_status": "pending_user_confirmation"})

    async def asyncTearDown(self):
        """等待同步线程与池真实退出后清理隔离测试数据。"""
        await asyncio.wait_for(self.pool._queue.join(), 5)
        for worker in self.pool._workers:
            worker.cancel()
        await asyncio.gather(*self.pool._workers, return_exceptions=True)
        self.pool_patch.stop()
        self.temporary.cleanup()

    def bind(self, mode="images"):
        """保存显式页面选择，主图排在第二张源图但应先用于生成。"""
        binding = RequirementMaterialBinding(pageId="list_page", mode=mode,
            materialIds=[record.material_id for record in self.records] if mode == "images" else [],
            primaryMaterialId=self.records[1].material_id if mode == "images" else None)
        requirement_material_references(str(self.root.parent), "design-thread", self.state["product_plan"]["pages"],
            set(), binding=binding)

    async def test_regenerate_uses_originals_and_manifest_reaches_build_reference(self):
        """保存零入队；生成按主图顺序传图，实际 ID 与 TSX 均进入最新清单。"""
        from app.agents.frontend.task_packet import _design_path

        self.bind()
        self.assertEqual(self.pool.pending_page_ids(str(self.root.parent)), set())
        with patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=FAKE_CODE) as model:
            await _enqueue_ui_design_generation(self.state, [], {"pageId": "list_page", "action": "regenerate"})
            await self.pool._queue.join()
            self.assertEqual(model.call_args.kwargs["screenshot_visual_notes"], ("视觉2", "视觉1"))
            self.assertEqual(len(model.call_args.kwargs["screenshot_reference_images"]), 2)
            results = model.call_args.kwargs["reference_material_results"]
            self.assertEqual([item["materialId"] for item in results], [record.material_id for record in reversed(self.records)])
            self.assertTrue(all(item["recognition"]["candidateMarker"] == "joint-material-candidate" for item in results))
        manifest = load_ui_designs_json(ui_designs_json_path(self.state))
        page = manifest["pages"][0]
        self.assertEqual(page["screenshot_material_ids"], [self.records[1].material_id, self.records[0].material_id])
        self.assertTrue(Path(page["code_path"]).is_file())
        self.assertEqual(load_page_code(str(self.root / "ui-design"), page["page_key"]), FAKE_CODE)
        self.assertTrue(_design_path(manifest, "list_page").endswith("/index.tsx"))
        latest = await _latest_ui_designs(self.state, {})
        self.assertEqual(latest["pages"][0]["screenshot_material_ids"], page["screenshot_material_ids"])
        self.assertEqual(latest["pages"][0]["code"], FAKE_CODE)

    async def test_none_regenerate_never_reads_reference_images(self):
        """不使用图片只影响下次视觉生成，不删除原图或需求候选。"""
        self.bind("none")
        with patch("app.graph.nodes.ui_confirmation.read_ui_reference_images") as read, \
             patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=FAKE_CODE) as model:
            await _enqueue_ui_design_generation(self.state, [], {"pageId": "list_page", "action": "regenerate"})
            await self.pool._queue.join()
            read.assert_not_called()
            self.assertEqual(model.call_args.kwargs["screenshot_reference_images"], ())
            self.assertEqual(model.call_args.kwargs["screenshot_visual_notes"], ())
            self.assertEqual(model.call_args.kwargs["reference_material_results"], ())
        self.assertNotIn("screenshot_material_ids", load_ui_designs_json(ui_designs_json_path(self.state))["pages"][0])
        self.assertTrue((self.root / self.records[0].relative_path).is_file())

    async def test_html_regenerate_reuses_saved_result_without_reading_screenshots(self):
        """HTML 原型只提交已保存识别结果，不按图片读取，也不新增识别调用。"""
        document = RequirementDocumentRecord(
            materialId="d" * 64, name="列表原型.html", kind="html",
            relativePath="inputs/materials/list.html", mediaType="text/html", sha256="d" * 64, size=128,
            observations="原型包含查询区和结果表格", visualNotes="紧凑筛选与紫色主按钮",
            issues=["原型仅作视觉参考"], sourceLocations=[{"text": "查询区", "source": "行 12"}],
        )
        write_requirement_materials(self.root, "design-thread", self.records, [document])
        requirement_material_references(
            str(self.root.parent), "design-thread", self.state["product_plan"]["pages"], set(),
            binding=RequirementMaterialBinding(pageId="list_page", mode="materials", materialIds=[document.material_id]),
        )
        with patch("app.graph.nodes.ui_confirmation.read_ui_reference_images") as read, \
             patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=FAKE_CODE) as model:
            await _enqueue_ui_design_generation(self.state, [], {"pageId": "list_page", "action": "regenerate"})
            await self.pool._queue.join()
            read.assert_not_called()
            self.assertEqual(model.call_args.kwargs["screenshot_reference_images"], ())
            results = model.call_args.kwargs["reference_material_results"]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["kind"], "html")
            self.assertEqual(results[0]["observations"], document.observations)
            self.assertEqual(results[0]["sourceLocations"], document.source_locations)
        page = load_ui_designs_json(ui_designs_json_path(self.state))["pages"][0]
        self.assertEqual(page["screenshot_material_ids"], [document.material_id])

    async def test_template_does_not_read_even_damaged_material_manifest(self):
        """选模板与截图独立，材料损坏也不能阻断模板任务。"""
        (self.root / "runtime/requirement-materials.json").write_bytes(b"{")
        with patch("app.graph.nodes.ui_confirmation.visual_references_by_page") as references, \
             patch("app.services.ui_design_generation_task.load_template_source", return_value=FAKE_CODE), \
             patch("app.services.ui_design_generation_task.generate_adjusted_page_react_code", return_value=FAKE_CODE):
            await _enqueue_ui_design_generation(self.state, [], {
                "pageId": "list_page", "action": "select_template", "templateId": "table"})
            await self.pool._queue.join()
            references.assert_not_called()
        self.assertNotIn("screenshot_material_ids", load_ui_designs_json(ui_designs_json_path(self.state))["pages"][0])

    async def test_stale_document_review_rejects_binding_before_write(self):
        """当前门标识正确也不能越过文档重建来源摘要失效。"""
        self.state["document_review"] = {"planning": True, "kind": "ui_designs", "digest": "obsolete"}
        snapshot = SimpleNamespace(values=self.state)
        graph = SimpleNamespace(aget_state=AsyncMock(return_value=snapshot))
        gate = {"phase": "ui_confirmation", "artifact": "ui_designs", "gateId": "gate", "artifactRevision": "revision"}
        before = (self.root / "runtime/requirement-materials.json").read_bytes()
        request = _MaterialReferenceRequest(action="set_binding", workspaceRoot=str(self.root.parent),
            planningThreadId="design-thread", gateId="gate", artifactRevision="revision",
            binding=RequirementMaterialBinding(pageId="list_page", mode="none"))
        with patch("app.protocols.requirement_materials.checkpoint_thread_exists", new=AsyncMock(return_value=True)), \
             patch("app.graph.application_planning_workflow.application_planning_graph_for_request", new=AsyncMock(return_value=graph)), \
             patch("app.protocols.requirement_materials.application_planning_interrupt_from_snapshot", return_value=gate), \
             patch("app.services.document_review_assets.document_review_is_current", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "文档或上游已变化"):
                await _run_material_reference_action(request)
        self.assertEqual((self.root / "runtime/requirement-materials.json").read_bytes(), before)


class RequirementMaterialModelInputTests(unittest.TestCase):
    """图片通过现行 LangChain 模型输入，不修改普通提供方或凭据。"""

    def test_selected_images_are_in_first_ui_model_request(self):
        """图像和对应文字一起进入首次生成，现有 UI 模型预算保持不变。"""
        model = MagicMock()
        model.bind.return_value.stream.return_value = [SimpleNamespace(content=FAKE_CODE)]
        settings = Settings(ui_design_max_retries=0)
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,fixture"}}
        with patch("app.services.ui_design_generator.Settings.from_env", return_value=settings), \
             patch("app.services.ui_design_generator.create_chat_model", return_value=model), \
             patch("app.services.ui_design_generator.validate_page_code", return_value=(True, "")):
            generate_page_react_code({"pageId": "orders"}, "Orders", screenshot_visual_notes=("上方筛选",),
                screenshot_reference_images=(image,), reference_material_results=({
                    "kind": "image", "visualNotes": "上方筛选",
                    "recognition": {"candidateMarker": "persisted-ui-recognition"},
                },))
        message = model.bind.return_value.stream.call_args.args[0][0]
        self.assertEqual(message.content[1], image)
        self.assertIn("上方筛选", message.content[0]["text"])
        self.assertIn("persisted-ui-recognition", message.content[0]["text"])
        self.assertIn("do not repeat material recognition", message.content[0]["text"])
        self.assertIn("Never add, rename or remove product facts", message.content[0]["text"])
        self.assertIn("PRIMARY VISUAL BLUEPRINT", message.content[0]["text"])
        self.assertLess(
            message.content[0]["text"].index("--- PERSISTED VISUAL REFERENCE MATERIALS"),
            message.content[0]["text"].index("--- INJECTED antd-ui-design SKILL.md"),
            "选定视觉参考材料时应置于 SKILL.md 之前作为主视觉依据",
        )

    def test_html_visual_reference_extracts_dom_css_and_prioritizes_fidelity_over_default_protable(self):
        """HTML 参考材料提取真实 DOM 与同包 CSS 并置于 SKILL.md 之前；默认模式仍保持通用规则。"""
        import hashlib, tempfile
        from app.services.ui_design_html_reference import extract_html_visual_reference

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            batch_id = "a" * 64
            batch_dir = ws / ".devagentstudio" / "inputs" / "materials" / batch_id
            (batch_dir / "css").mkdir(parents=True)
            html_bytes = (
                '<!DOCTYPE html><html><head><link rel="stylesheet" href="css/desk.css"></head>'
                '<body><header class="topbar"><h1>排期评审台</h1></header>'
                '<section class="kpis" id="kpis"></section>'
                '<main class="gantt-stage"><div class="swimlane">研发组</div></main>'
                '<script>'
                'const TEAM_COLOR = {"零售应用组":"#3B82F6"};\n'
                'function renderKpis(items){ el("kpis").innerHTML = "<div class=\\"kpi\\"><b>6</b></div>"; }\n'
                'function exportCSV(){ const rows = ["a,b"]; return rows.join("\\n"); }\n'
                '</script></body></html>'
            ).encode("utf-8")
            (batch_dir / "index.html").write_bytes(html_bytes)
            (batch_dir / "css" / "desk.css").write_text(
                ':root{--bg:#F3F5F9;--brand:#2563EB}\n.gantt-stage{display:grid;grid-template-columns:220px 1fr}',
                encoding="utf-8",
            )
            record = RequirementDocumentRecord(
                materialId=hashlib.sha256(b"index.html\0" + html_bytes).hexdigest(),
                name="index.html",
                kind="html",
                relativePath=f"inputs/materials/{batch_id}/index.html",
                mediaType="text/html",
                sha256=hashlib.sha256(html_bytes).hexdigest(),
                size=len(html_bytes),
                observations="甘特排期评审工作台",
                visualNotes="左220px泳道右时间轴",
            )
            excerpt = extract_html_visual_reference(ws, record)
            self.assertIsNotNone(excerpt)
            self.assertIn('class="gantt-stage"', excerpt["htmlStructure"])
            self.assertIn("--brand:#2563EB", excerpt["cssStyles"])
            self.assertIn("function renderKpis", excerpt["renderTemplates"])
            self.assertNotIn("exportCSV", excerpt["renderTemplates"])
            self.assertIn("TEAM_COLOR", excerpt["visualHints"])

        model = MagicMock()
        model.bind.return_value.stream.return_value = [SimpleNamespace(content=FAKE_CODE)]
        settings = Settings(ui_design_max_retries=0)
        with patch("app.services.ui_design_generator.Settings.from_env", return_value=settings), \
             patch("app.services.ui_design_generator.create_chat_model", return_value=model), \
             patch("app.services.ui_design_generator.validate_page_code", return_value=(True, "")):
            # 1. 有 HTML 参考材料：高保真视觉块置于 SKILL.md 前，包含真实 DOM/CSS/渲染模板并引导内嵌作用域 <style>。
            generate_page_react_code(
                {"pageId": "schedule"}, "ScheduleDesk",
                reference_material_results=({
                    "kind": "html",
                    "name": "index.html",
                    "observations": "甘特排期评审工作台",
                    "visualNotes": "左220px泳道右时间轴",
                    "visualExcerpt": excerpt,
                },),
            )
            html_prompt = model.bind.return_value.stream.call_args.args[0]
            self.assertIn("--- REFERENCE HTML/CSS VISUAL SOURCE", html_prompt)
            self.assertIn("--brand:#2563EB", html_prompt)
            self.assertIn('class="gantt-stage"', html_prompt)
            self.assertIn("function renderKpis", html_prompt)
            self.assertIn("DIRECT CSS & CLASSNAME PORTING FOR HTML PROTOTYPES", html_prompt)
            self.assertIn("<style>{PROTOTYPE_CSS}</style>", html_prompt)
            self.assertIn("DO NOT FLATTEN CUSTOM LAYOUTS INTO ProTable", html_prompt)
            self.assertIn('data-preview-only="true"', html_prompt)
            self.assertNotIn("Default to ProTable when unsure", html_prompt)
            self.assertLess(
                html_prompt.index("--- REFERENCE HTML/CSS VISUAL SOURCE"),
                html_prompt.index("--- INJECTED antd-ui-design SKILL.md"),
            )

            # 2. 无参考材料（默认模式）：保持通用 AntD/ProTable 规则不变。
            generate_page_react_code({"pageId": "schedule"}, "ScheduleDesk")
            default_prompt = model.bind.return_value.stream.call_args.args[0]
            self.assertIn("Default to ProTable when unsure", default_prompt)
            self.assertNotIn("--- PERSISTED VISUAL REFERENCE MATERIALS", default_prompt)

    def test_material_connection_does_not_inherit_other_provider_credentials(self):
        """换地址或协议必须配置独立密钥，转发模式不能意外使用旧直连秘密。"""
        base = dict(model_base_url="https://primary.invalid/v1", model_api_key="primary-key", model_name="primary",
            model_custom_headers={"Authorization": "Bearer primary"})
        with self.assertRaisesRegex(ValueError, "MATERIAL_MODEL_API_KEY"):
            Settings(**base, material_model_base_url="https://other.invalid/v1").for_material_model()
        active = Settings(**base, material_model_api_key="material-key", material_model_provider="anthropic").for_material_model()
        self.assertEqual(active.model_api_key, "material-key")
        self.assertEqual(active.model_custom_headers, {})
        with self.assertRaises(ValueError):
            Settings(**base, model_transport="transmit").for_material_model()

    def test_material_timeout_budget_is_finite_and_ordered(self):
        """材料模型预算默认放宽，但拒绝非有限值、非正数和倒置的时限。"""
        base = dict(model_base_url="https://primary.invalid/v1", model_api_key="primary-key", model_name="primary")
        active = Settings(**base).for_material_model()
        self.assertEqual(active.material_model_timeout_seconds, 300.0)
        self.assertEqual(active.material_model_total_timeout_seconds, 1500.0)
        self.assertEqual(active.material_file_first_text_timeout_seconds, 180.0)
        self.assertEqual(active.material_file_text_idle_timeout_seconds, 60.0)
        invalid = (
            {"material_model_timeout_seconds": 0},
            {"material_model_timeout_seconds": float("inf")},
            {"material_model_timeout_seconds": float("nan")},
            {"material_model_total_timeout_seconds": float("inf")},
            {"material_model_total_timeout_seconds": 1},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, "截图模型超时"):
                Settings(**base, **overrides).for_material_model()
        invalid_file_timeouts = (
            {"material_file_first_text_timeout_seconds": 0},
            {"material_file_first_text_timeout_seconds": float("inf")},
            {"material_file_first_text_timeout_seconds": float("nan")},
            {"material_file_text_idle_timeout_seconds": 0},
            {"material_file_text_idle_timeout_seconds": float("inf")},
            {"material_file_text_idle_timeout_seconds": float("nan")},
        )
        for overrides in invalid_file_timeouts:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, "MATERIAL_FILE_FIRST_TEXT_TIMEOUT_SECONDS"):
                Settings(**base, **overrides).for_material_model()

"""进入 UI 设计确认阶段时，基于已识别截图摘要默认绑定匹配页面的回归测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.graph.nodes.ui_confirmation import ui_confirmation
from app.services.requirement_material_matching import apply_default_reference_bindings
from app.services.requirement_materials import (
    RequirementDocumentRecord,
    RequirementImageRecord,
    RequirementMaterialBinding,
    requirement_material_references,
    visual_references_by_page,
    write_requirement_materials,
)
from app.workspace.prd_documents import persist_prd, prepare_prd
from tests.test_merged_prd import MARKDOWN, setup_workspace


def _image(number: int, *, page_name: str, observations: str, visual_notes: str) -> RequirementImageRecord:
    """构造含识别摘要的合成截图记录，不依赖真实磁盘图片或外部模型。"""
    material_id = f"{number:064x}"
    return RequirementImageRecord(
        pageName=page_name,
        observations=observations,
        visualNotes=visual_notes,
        recognition={
            "pages": [{
                "pageId": f"candidate_{number}",
                "name": page_name,
                "path": f"/candidate-{number}",
                "module_id": "core",
                "description": observations,
                "visible_information": ["核心字段"],
                "visible_controls": ["查询"],
            }],
            "agent_note": f"截图 {number} 识别备注",
        },
        materialId=material_id,
        name=f"截图{number}.png",
        relativePath=f"inputs/screenshots/{material_id}.png",
        mediaType="image/png",
        sha256=material_id,
        size=100,
    )


class RequirementMaterialMatchingTests(unittest.TestCase):
    """验证默认截图匹配只绑定吻合页面、绝不覆盖用户选择且失败不阻断。"""

    def setUp(self) -> None:
        """准备隔离临时工作区、两张不同截图与三个确认页面。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.metadata = self.root / ".devagentstudio"
        self.metadata.mkdir()
        self.images = [
            _image(1, page_name="订单列表", observations="带筛选栏和数据表格的订单列表页", visual_notes="上方筛选下方列表"),
            _image(2, page_name="外部仪表盘", observations="展示销售折线图的经营看板", visual_notes="深色统计卡片"),
        ]
        write_requirement_materials(self.metadata, "design-thread", self.images)
        self.pages = [
            {"pageId": "orders", "name": "订单管理", "path": "/orders", "description": "按条件筛选并查看订单列表"},
            {"pageId": "greeting", "name": "问候展示页", "path": "/greeting", "description": "在页面中央展示欢迎问候语"},
            {"pageId": "deleted_page", "name": "旧页", "path": "/old", "description": "已删除页面"},
        ]

    def test_binds_only_matched_pages_and_leaves_unmatched_in_default_mode(self) -> None:
        """分析吻合的页面写入默认截图绑定，不吻合及伪造/已删除项一律不绑定。"""
        response = json.dumps({
            "matches": [
                {"pageId": "orders", "materialId": self.images[0].material_id, "matched": True, "reason": "列表结构与业务一致"},
                {"pageId": "greeting", "materialId": None, "matched": False, "reason": "截图与问候展示页不符"},
                {"pageId": "deleted_page", "materialId": self.images[0].material_id, "matched": True, "reason": "已删除页"},
                {"pageId": "unknown_page", "materialId": self.images[0].material_id, "matched": True, "reason": "未知页"},
                {"pageId": "orders", "materialId": "f" * 64, "matched": True, "reason": "重复或伪造材料"},
            ]
        }, ensure_ascii=False)
        with patch("app.services.requirement_material_matching._invoke_matching_model", return_value=response) as invoke:
            saved = apply_default_reference_bindings(
                self.root, "design-thread", self.pages, {"deleted_page"},
            )
        invoke.assert_called_once()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].pageId, "orders")
        self.assertEqual(saved[0].mode, "images")
        self.assertEqual(saved[0].materialIds, [self.images[0].material_id])
        self.assertEqual(saved[0].primaryMaterialId, self.images[0].material_id)

        projection = requirement_material_references(str(self.root), "design-thread", self.pages, {"deleted_page"})
        self.assertEqual(len(projection["pageBindings"]), 1)
        self.assertEqual(projection["pageBindings"][0]["pageId"], "orders")
        selections = visual_references_by_page(self.root, "design-thread", self.pages, {"deleted_page"})
        self.assertEqual(selections["orders"]["imageMaterialIds"], (self.images[0].material_id,))
        self.assertNotIn("greeting", selections)

    def test_existing_user_bindings_and_explicit_none_are_never_overwritten(self) -> None:
        """用户已显式停用（mode=none）或已自选截图的页面绝不重跑匹配或被覆盖。"""
        requirement_material_references(
            str(self.root), "design-thread", self.pages, {"deleted_page"},
            binding=RequirementMaterialBinding(pageId="orders", mode="none"),
        )
        requirement_material_references(
            str(self.root), "design-thread", self.pages, {"deleted_page"},
            binding=RequirementMaterialBinding(
                pageId="greeting", mode="images",
                materialIds=[self.images[1].material_id], primaryMaterialId=self.images[1].material_id,
            ),
        )
        with patch("app.services.requirement_material_matching._invoke_matching_model") as invoke:
            saved = apply_default_reference_bindings(
                self.root, "design-thread", self.pages, {"deleted_page"},
            )
        invoke.assert_not_called()
        self.assertEqual(saved, [])
        projection = requirement_material_references(str(self.root), "design-thread", self.pages, {"deleted_page"})
        by_page = {item["pageId"]: item for item in projection["pageBindings"]}
        self.assertEqual(by_page["orders"]["mode"], "none")
        self.assertEqual(by_page["greeting"]["materialIds"], [self.images[1].material_id])

    def test_no_screenshots_or_model_failure_degrades_cleanly_without_blocking(self) -> None:
        """无截图时不调用模型；匹配模型异常或坏输出不抛异常且不污染原清单。"""
        write_requirement_materials(self.metadata, "empty-thread", [])
        with patch("app.services.requirement_material_matching._invoke_matching_model") as invoke:
            self.assertEqual(apply_default_reference_bindings(self.root, "empty-thread", self.pages, set()), [])
        invoke.assert_not_called()

        with patch("app.services.requirement_material_matching._invoke_matching_model",
                   side_effect=RuntimeError("secret upstream error")), \
             self.assertLogs("app.services.requirement_material_matching", "WARNING") as logs:
            self.assertEqual(apply_default_reference_bindings(self.root, "design-thread", self.pages, {"deleted_page"}), [])
        self.assertNotIn("secret upstream error", "\n".join(logs.output))
        self.assertEqual(
            requirement_material_references(str(self.root), "design-thread", self.pages, {"deleted_page"})["pageBindings"],
            [],
        )

    def test_parses_valid_items_strictly_while_isolating_malformed_siblings(self) -> None:
        """兼容模型附带的冗余字段或空理由，隔离单条坏数据，并严格拒绝字符串布尔值。"""
        response = json.dumps({
            "matches": [
                {"pageId": "", "materialId": self.images[0].material_id, "matched": True},
                {"pageId": "greeting", "materialId": self.images[1].material_id, "matched": "true", "reason": "字符串布尔必须拒收"},
                {"pageId": "orders", "materialId": self.images[0].material_id, "matched": True,
                 "reason": None, "confidence": 0.95},
            ],
            "note": "额外顶层说明",
        }, ensure_ascii=False)
        with patch("app.services.requirement_material_matching._invoke_matching_model", return_value=response):
            saved = apply_default_reference_bindings(self.root, "design-thread", self.pages, {"deleted_page"})
        self.assertEqual([item.pageId for item in saved], ["orders"])

    def test_ui_confirmation_first_entry_persists_matched_default_binding_before_interrupt(self) -> None:
        """首次进入 ui_confirmation 时即写入吻合页面的默认绑定，不阻断确认门返回。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = setup_workspace(tmp)
            bundle = prepare_prd(root, MARKDOWN, confirmed=True)
            persist_prd(root, bundle, promote=True)
            target_page = bundle.plan["pages"][0]
            page_id = target_page["pageId"]
            image = _image(1, page_name=target_page["name"], observations=target_page.get("description") or "主页面", visual_notes="标准布局")
            write_requirement_materials(root, "match-thread", [image])
            state = {
                **bundle.fields(root),
                "workspace": str(root.parent),
                "workflow_scope": "application_planning",
                "active_thread_id": "match-thread",
            }
            payload = json.dumps({
                "matches": [{"pageId": page_id, "materialId": image.material_id, "matched": True, "reason": "吻合"}]
            }, ensure_ascii=False)
            emitted: list[tuple[str, dict]] = []
            with patch("app.services.requirement_material_matching._invoke_matching_model", return_value=payload), \
                 patch("app.graph.nodes.ui_confirmation._emit_progress", side_effect=lambda msg, **kw: emitted.append((msg, kw))):
                result = asyncio.run(ui_confirmation(state))
            self.assertEqual(result["phase"], "ui_confirmation")
            self.assertEqual(result["status"], "requires_user_input")
            self.assertTrue(
                any(kw.get("matching_screenshots") is True for _, kw in emitted),
                "默认截图匹配开始时应推送 matching_screenshots=True 进度事件",
            )
            projection = requirement_material_references(str(root.parent), "match-thread", bundle.plan["pages"], set())
            self.assertEqual(projection["pageBindings"], [{
                "pageId": page_id,
                "mode": "images",
                "materialIds": [image.material_id],
                "primaryMaterialId": image.material_id,
            }])

    def test_ui_confirmation_upstream_revision_skips_already_confirmed_pages(self) -> None:
        """上游修订重开 UI 审阅时，已生成设计稿的页面不会被强行补绑截图。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = setup_workspace(tmp)
            bundle = prepare_prd(root, MARKDOWN, confirmed=True)
            persist_prd(root, bundle, promote=True)
            target_page = bundle.plan["pages"][0]
            page_id = target_page["pageId"]
            image = _image(1, page_name=target_page["name"], observations=target_page.get("description") or "主页面", visual_notes="标准布局")
            write_requirement_materials(root, "rev-thread", [image])
            existing = {
                "schema_version": 2,
                "confirmation_status": "confirmed",
                "product_plan_sha256": bundle.fields(root).get("product_plan_sha256"),
                "pages": [
                    {
                        "pageId": item["pageId"],
                        "name": item["name"],
                        "path": item["path"],
                        "page_key": f"Page{idx}",
                        "status": "confirmed",
                        "code": "export default function Page() { return <div />; }",
                    }
                    for idx, item in enumerate(bundle.plan["pages"])
                ],
            }
            state = {
                **bundle.fields(root),
                "workspace": str(root.parent),
                "workflow_scope": "application_planning",
                "active_thread_id": "rev-thread",
                "design_change_generation_target": "ui_confirmation",
                "design_change_target": "requirements",
                "ui_designs": existing,
            }
            with patch("app.services.requirement_material_matching._invoke_matching_model") as invoke:
                result = asyncio.run(ui_confirmation(state))
            invoke.assert_not_called()
            self.assertEqual(result["phase"], "ui_confirmation")
            self.assertEqual(
                requirement_material_references(str(root.parent), "rev-thread", bundle.plan["pages"], set())["pageBindings"],
                [],
            )

    def test_html_only_workspace_auto_binds_matched_pages_and_excludes_prd_documents(self) -> None:
        """仅上传 HTML 原型（无截图）时也能自动匹配绑定 mode=materials，且普通 PRD 文档不进入视觉候选。"""
        html_id = "a" * 64
        prd_id = "b" * 64
        html_doc = RequirementDocumentRecord(
            materialId=html_id,
            name="研发需求排期评审.html",
            kind="html",
            relativePath=f"inputs/materials/{'c' * 64}/研发需求排期评审.html",
            mediaType="text/html",
            sha256=html_id,
            size=1024,
            observations="单文件排期评审台原型，含甘特主表、影响分析与变更日志。",
            visualNotes="浅灰蓝底、顶栏、六列指标卡、泳道甘特图。",
            sourceLocations=[{"text": "顶栏含撤销与导出", "source": "行 10", "certainty": "fact"}],
        )
        prd_doc = RequirementDocumentRecord(
            materialId=prd_id,
            name="需求说明.docx",
            kind="document",
            relativePath=f"inputs/materials/{'d' * 64}/需求说明.docx",
            mediaType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            sha256=prd_id,
            size=512,
            observations="纯文字 PRD 文档",
        )
        write_requirement_materials(self.metadata, "html-only-thread", [], [html_doc, prd_doc])
        pages = [
            {"pageId": "schedule", "name": "排期评审台", "path": "/schedule", "description": "甘特图排期总表"},
            {"pageId": "about", "name": "关于我们", "path": "/about", "description": "静态介绍"},
        ]
        response = json.dumps({
            "matches": [
                {"pageId": "schedule", "materialId": html_id, "matched": True, "reason": "排期台原型高度吻合"},
                {"pageId": "about", "materialId": prd_id, "matched": True, "reason": "PRD 文档不应作为 UI 视觉绑定"},
            ]
        }, ensure_ascii=False)
        captured_payloads: list[dict] = []

        def fake_invoke(payload_json: str, *_args, **_kwargs) -> str:
            """记录送入模型的候选载荷并返回合成匹配响应。"""
            captured_payloads.append(json.loads(payload_json))
            return response

        with patch("app.services.requirement_material_matching._invoke_matching_model", side_effect=fake_invoke):
            saved = apply_default_reference_bindings(self.root, "html-only-thread", pages, set())
        self.assertEqual(len(captured_payloads), 1)
        self.assertEqual([item["materialId"] for item in captured_payloads[0]["htmlPrototypes"]], [html_id])
        self.assertEqual(captured_payloads[0]["screenshots"], [])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].pageId, "schedule")
        self.assertEqual(saved[0].mode, "materials")
        self.assertEqual(saved[0].materialIds, [html_id])
        self.assertIsNone(saved[0].primaryMaterialId)

    def test_mixed_html_and_screenshot_prefers_html_on_tie_and_binds_per_page(self) -> None:
        """同时上传 HTML 原型与 UI 截图时，各页按实际吻合类型绑定；同页同时命中两类时确定性优先 HTML 原型。"""
        html_id = "e" * 64
        html_doc = RequirementDocumentRecord(
            materialId=html_id,
            name="订单工作台.html",
            kind="html",
            relativePath=f"inputs/materials/{'f' * 64}/订单工作台.html",
            mediaType="text/html",
            sha256=html_id,
            size=2048,
            observations="订单管理列表原型",
            visualNotes="顶部筛选+表格",
        )
        write_requirement_materials(self.metadata, "mixed-thread", self.images, [html_doc])
        pages = [
            {"pageId": "orders", "name": "订单管理", "path": "/orders", "description": "订单筛选与表格"},
            {"pageId": "dashboard", "name": "经营看板", "path": "/dashboard", "description": "销售折线图仪表盘"},
        ]
        # 故意把 orders 的截图匹配写在 HTML 匹配之前，验证确定性 HTML 优先规则。
        response = json.dumps({
            "matches": [
                {"pageId": "orders", "materialId": self.images[0].material_id, "matched": True, "reason": "截图匹配"},
                {"pageId": "orders", "materialId": html_id, "matched": True, "reason": "HTML 原型匹配"},
                {"pageId": "dashboard", "materialId": self.images[1].material_id, "matched": True, "reason": "仅截图匹配"},
            ]
        }, ensure_ascii=False)
        with patch("app.services.requirement_material_matching._invoke_matching_model", return_value=response):
            saved = apply_default_reference_bindings(self.root, "mixed-thread", pages, set())
        by_page = {item.pageId: item for item in saved}
        self.assertEqual(by_page["orders"].mode, "materials")
        self.assertEqual(by_page["orders"].materialIds, [html_id])
        self.assertIsNone(by_page["orders"].primaryMaterialId)
        self.assertEqual(by_page["dashboard"].mode, "images")
        self.assertEqual(by_page["dashboard"].materialIds, [self.images[1].material_id])
        self.assertEqual(by_page["dashboard"].primaryMaterialId, self.images[1].material_id)


if __name__ == "__main__":
    unittest.main()

"""逐页多图引用、主要参考和显式停用选择的持久化回归。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from app.services.requirement_materials import (
    RequirementImageRecord,
    RequirementMaterialBinding,
    requirement_material_references,
    visual_references_by_page,
    write_requirement_materials,
)


def _image(number: int) -> RequirementImageRecord:
    """构造只有固定身份和摘要的清单记录，不依赖真实图片文件。"""
    material_id = f"{number:064x}"
    return RequirementImageRecord(
        pageName="订单", observations=f"观察 {number}", visualNotes=f"布局 {number}", recognition={},
        materialId=material_id, name=f"截图{number}.png",
        relativePath=f"inputs/screenshots/{material_id}.png", mediaType="image/png",
        sha256=material_id, size=100,
    )


class RequirementMaterialBindingTests(unittest.TestCase):
    """只操作临时清单，不进入 Graph、不调用模型。"""

    def setUp(self) -> None:
        """创建两张图片和三个当前产品页面。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.metadata = self.root / ".devagentstudio"
        self.metadata.mkdir()
        self.images = [_image(1), _image(2)]
        write_requirement_materials(self.metadata, "thread", self.images)
        self.pages = [
            {"pageId": "orders", "name": "订单"},
            {"pageId": "details", "name": "详情"},
            {"pageId": "other", "name": "其他"},
        ]

    def test_references_do_not_auto_bind_same_named_page(self) -> None:
        """图片名称与页面同名也只是材料事实，不会自动生成绑定。"""
        projection = requirement_material_references(str(self.root), "thread", self.pages, set())
        self.assertEqual(projection["pageBindings"], [])
        self.assertEqual(projection["references"][0]["materialId"], self.images[0].material_id)
        self.assertEqual(projection["references"][0]["name"], "截图1.png")
        self.assertEqual(visual_references_by_page(self.root, "thread", self.pages, set()), {})

    def test_multiple_images_primary_first_and_reuse_across_pages(self) -> None:
        """主要参考排在第一位，同一材料可以显式用于多个页面。"""
        first = RequirementMaterialBinding(
            pageId="orders", mode="images",
            materialIds=[image.material_id for image in self.images],
            primaryMaterialId=self.images[1].material_id,
        )
        projection = requirement_material_references(
            str(self.root), "thread", self.pages, set(), binding=first,
        )
        requirement_material_references(
            str(self.root), "thread", self.pages, set(),
            binding=RequirementMaterialBinding(
                pageId="details", mode="images", materialIds=[self.images[0].material_id],
            ),
        )
        self.assertEqual(projection["pageBindings"][0]["primaryMaterialId"], self.images[1].material_id)
        selections = visual_references_by_page(self.root, "thread", self.pages, set())
        self.assertEqual(selections["orders"]["materialIds"], (
            self.images[1].material_id, self.images[0].material_id,
        ))
        self.assertEqual(selections["orders"]["visualNotes"], ("布局 2", "布局 1"))
        self.assertEqual(selections["orders"]["imageMaterialIds"], selections["orders"]["materialIds"])
        self.assertEqual([item["materialId"] for item in selections["orders"]["recognitionResults"]], [
            self.images[1].material_id, self.images[0].material_id,
        ])
        self.assertEqual(selections["details"]["materialIds"], (self.images[0].material_id,))
        self.assertNotIn("other", selections)

    def test_none_is_persistent_and_removes_next_generation_images(self) -> None:
        """显式不使用图片保留选择记录，但不会读取任何视觉参考。"""
        requirement_material_references(
            str(self.root), "thread", self.pages, set(),
            binding=RequirementMaterialBinding(pageId="orders", mode="none"),
        )
        projection = requirement_material_references(str(self.root), "thread", self.pages, set())
        self.assertEqual(projection["pageBindings"], [{
            "pageId": "orders", "mode": "none", "materialIds": [], "primaryMaterialId": None,
        }])
        self.assertEqual(visual_references_by_page(self.root, "thread", self.pages, set()), {})

    def test_invalid_primary_unknown_page_or_material_is_rejected(self) -> None:
        """主要参考、页面和材料身份都必须属于当前有效集合。"""
        with self.assertRaises(ValidationError):
            RequirementMaterialBinding(
                pageId="orders", mode="images", materialIds=[self.images[0].material_id],
                primaryMaterialId=self.images[1].material_id,
            )
        with self.assertRaisesRegex(ValueError, "页面"):
            requirement_material_references(
                str(self.root), "thread", self.pages, set(),
                binding=RequirementMaterialBinding(pageId="deleted", mode="none"),
            )
        with self.assertRaisesRegex(ValueError, "图片"):
            requirement_material_references(
                str(self.root), "thread", self.pages, set(),
                binding=RequirementMaterialBinding(
                    pageId="orders", mode="images", materialIds=["f" * 64],
                ),
            )


if __name__ == "__main__":
    unittest.main()

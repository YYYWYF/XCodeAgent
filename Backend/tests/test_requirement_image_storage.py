"""工作区原图保存、清单约束、跨平台读取防护和 UI 无损参考图回归。"""

import base64
import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from app.services.requirement_material_images import (
    IMAGE_DIRECTORY, RequirementImageUpload, prepare_requirement_images, read_requirement_image,
    read_ui_reference_images, write_requirement_image,
)


def image_upload(width=160, height=3000, color="white", name="学习截图.png") -> RequirementImageUpload:
    """生成带私有 PNG 元数据的合成上传，不使用用户材料。"""
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("private-fixture", "must-not-enter-clean-preview")
    with Image.new("RGB", (width, height), color) as image, BytesIO() as buffer:
        image.save(buffer, format="PNG", pnginfo=metadata)
        return RequirementImageUpload(name=name, pageName="学习", observations="学习阶段", visualNotes="纵向内容",
            recognition={"pages": [{"pageId": "learning"}]},
            image={"mediaType": "image/png", "data": base64.b64encode(buffer.getvalue()).decode("ascii")})


class RequirementImageStorageTests(unittest.TestCase):
    """使用独立临时工作区验证原始字节与受控读取。"""

    def setUp(self):
        """准备原图、清单和创建事务中的元数据目录。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.metadata = self.root / ".devagentstudio"
        self.metadata.mkdir()
        self.upload = image_upload()
        self.prepared = prepare_requirement_images([self.upload])[0]
        write_requirement_image(self.metadata, self.prepared)
        self.write_manifest([self.prepared])
        self.target = self.metadata / IMAGE_DIRECTORY / f"{self.prepared.sha256}.png"

    def write_manifest(self, images):
        """按当前 camelCase 图片合同写入测试清单，不包含图片 Base64。"""
        records = []
        for image in images:
            records.append({**image.evidence.model_dump(by_alias=True), "materialId": image.material_id,
                "name": image.source_name, "relativePath": image.relative_path, "mediaType": image.media_type,
                "sha256": image.sha256, "size": image.size})
        target = self.metadata / "runtime/requirement-materials.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps({"thread_id": "design-thread", "images": records}, ensure_ascii=False), encoding="utf-8")

    def test_original_bytes_and_clean_lossless_preview_are_distinct(self):
        """原图字节和私有元数据原样保存，独立预览去元数据且不包含有损 JPEG。"""
        raw = base64.b64decode(self.upload.image.data)
        self.assertEqual(self.prepared.raw, raw)
        self.assertEqual(self.prepared.material_id, hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.prepared.relative_path, f"inputs/screenshots/{self.prepared.sha256}.png")
        self.assertIn(b"private-fixture", self.target.read_bytes())
        with Image.open(BytesIO(self.prepared.pixels)) as preview:
            self.assertEqual(preview.format, "PNG")
            self.assertNotIn("private-fixture", preview.info)
        result = read_requirement_image(self.root, 0)
        self.assertEqual(result["mediaType"], "image/png")
        self.assertEqual(base64.b64decode(result["data"]), raw)
        self.assertEqual(self.prepared.evidence.recognition["pages"][0]["pageId"], "learning")
        self.assertNotIn(self.upload.image.data, (self.metadata / "runtime/requirement-materials.json").read_text(encoding="utf-8"))

    def test_duplicate_original_is_reused_without_overwrite(self):
        """同一内容重复写入可安全复用，不同内容不能冒用相同材料身份。"""
        before = self.target.stat().st_mtime_ns
        write_requirement_image(self.metadata, self.prepared)
        self.assertEqual(self.target.stat().st_mtime_ns, before)
        with self.assertRaises(ValueError):
            write_requirement_image(self.metadata, replace(self.prepared,
                raw=self.prepared.raw + b"changed", size=self.prepared.size + 1))

    def test_ui_reference_images_are_lossless_png_and_overview_first(self):
        """UI 读取重新处理原图，只输出保色 PNG 全局图和无损长图切片。"""
        blocks = read_ui_reference_images(self.root, [self.prepared.material_id])
        self.assertGreater(len(blocks), 1)
        decoded = []
        for block in blocks:
            self.assertEqual(block["type"], "image_url")
            url = block["image_url"]["url"]
            self.assertTrue(url.startswith("data:image/png;base64,"))
            with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
                self.assertEqual(image.format, "PNG")
                decoded.append(image.size)
        self.assertEqual(decoded[0], (109, 2048))
        with self.assertRaises(ValueError):
            read_ui_reference_images(self.root, [self.prepared.material_id, self.prepared.material_id])
        with self.assertRaises(ValueError):
            read_ui_reference_images(self.root, ["0" * 64])

    def test_only_selected_material_is_read(self):
        """一图多材料时只返回指定原图，不附送其它材料或按索引猜测。"""
        other = prepare_requirement_images([image_upload(128, 128, "blue", "其它.png")])[0]
        write_requirement_image(self.metadata, other)
        first = prepare_requirement_images([image_upload(128, 128, "red", "选中.png")])[0]
        write_requirement_image(self.metadata, first)
        self.write_manifest([first, other])
        blocks = read_ui_reference_images(self.root, [first.material_id])
        self.assertEqual(len(blocks), 1)
        with Image.open(BytesIO(base64.b64decode(blocks[0]["image_url"]["url"].split(",", 1)[1]))) as image:
            self.assertEqual(image.convert("RGB").getpixel((0, 0)), (255, 0, 0))

    def test_manifest_cannot_redirect_to_arbitrary_path(self):
        """清单中的绝对路径、越界路径和摘要别名均不能读取工作区外文件。"""
        outside = self.root / "outside.png"
        outside.write_bytes(self.prepared.raw)
        manifest_path = self.metadata / "runtime/requirement-materials.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for path in ("../../outside.png", str(outside), "inputs/screenshots/../../outside.png"):
            manifest["images"][0]["relativePath"] = path
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "无法读取"):
                read_requirement_image(self.root, 0)

    def test_symlink_hardlink_and_parent_redirection_are_rejected(self):
        """图片链接、硬链接和父目录重解析均不能绕过清单路径限制。"""
        self.target.unlink()
        outside = self.root / "outside.png"
        outside.write_bytes(self.prepared.raw)
        self.target.symlink_to(outside)
        with self.assertRaises(ValueError):
            read_requirement_image(self.root, 0)
        self.target.unlink()
        os.link(outside, self.target)
        with self.assertRaises(ValueError):
            read_requirement_image(self.root, 0)
        self.target.unlink()
        images = self.metadata / IMAGE_DIRECTORY
        images.rmdir()
        redirected = self.root / "redirected"
        redirected.mkdir()
        (redirected / self.target.name).write_bytes(self.prepared.raw)
        images.symlink_to(redirected, target_is_directory=True)
        with self.assertRaises(ValueError):
            read_requirement_image(self.root, 0)

    def test_mutation_between_path_checks_is_rejected(self):
        """读取期间替换或修改同名原图会使整个读取失败。"""
        original = Path.lstat
        calls = 0

        def changing_path(path):
            """在句柄读取后的第二次路径检查前模拟并发修改。"""
            nonlocal calls
            if path == self.target:
                calls += 1
                if calls == 2:
                    path.write_bytes(self.prepared.raw + b"changed")
            return original(path)

        with patch.object(Path, "lstat", changing_path), self.assertRaisesRegex(ValueError, "无法读取"):
            read_requirement_image(self.root, 0)

    def test_windows_handle_ctime_may_differ_from_path_ctime(self):
        """Windows 路径与句柄 ctime 语义不同，只有同源前后版本参与比较。"""
        original = os.fstat

        def windows_handle(fd):
            """仅偏移句柄 ctime，保留文件身份、大小与修改时间。"""
            info = original(fd)
            return SimpleNamespace(**{name: getattr(info, name) for name in (
                "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_nlink", "st_mode",
            )}, st_ctime_ns=info.st_ctime_ns + 100)

        with patch("app.services.requirement_material_images.os.fstat", side_effect=windows_handle):
            result = read_requirement_image(self.root, 0)
        self.assertEqual(base64.b64decode(result["data"]), self.prepared.raw)

    def test_valid_but_different_pixels_fail_manifest_hash_check(self):
        """即使替换内容仍是有效 PNG，只要 SHA256 不同就不能作为原材料返回。"""
        replacement = prepare_requirement_images([image_upload(160, 3000, "black", "替换.png")])[0]
        self.target.write_bytes(replacement.raw)
        with self.assertRaisesRegex(ValueError, "无法读取"):
            read_requirement_image(self.root, 0)

    def test_jpeg_exif_orientation_only_changes_derived_preview(self):
        """JPEG 原图保留 EXIF，派生预览正确旋正且读取 MIME 仍为 JPEG。"""
        with Image.new("RGB", (80, 120), "white") as image, BytesIO() as buffer:
            exif = Image.Exif()
            exif[274] = 6
            image.save(buffer, format="JPEG", exif=exif)
            upload = RequirementImageUpload(name="旋转.jpg", pageName="", observations="旋转截图", visualNotes="",
                image={"mediaType": "image/jpeg", "data": base64.b64encode(buffer.getvalue()).decode("ascii")})
        prepared = prepare_requirement_images([upload])[0]
        write_requirement_image(self.metadata, prepared)
        self.write_manifest([prepared])
        with Image.open(BytesIO(prepared.pixels)) as preview:
            self.assertEqual(preview.size, (120, 80))
            self.assertFalse(preview.getexif())
        result = read_requirement_image(self.root, 0)
        self.assertEqual(result["mediaType"], "image/jpeg")
        self.assertEqual(base64.b64decode(result["data"]), prepared.raw)

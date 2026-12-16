"""需求文档与原型静态解析回归，全部使用内存合成材料。"""

from __future__ import annotations

import base64
import stat
import unittest
import zipfile
from io import BytesIO

from pydantic import ValidationError

from app.services.requirement_document_parser import MaterialFileRequest, parse_requirement_file


def _request(name: str, raw: bytes, kind: str = "document") -> MaterialFileRequest:
    """构造与 AG-UI 边界一致的 Base64 请求。"""
    return MaterialFileRequest(kind=kind, name=name, mediaType="application/octet-stream",
                               data=base64.b64encode(raw).decode("ascii"))


def _zip(items: list[tuple[str, bytes | zipfile.ZipInfo]]) -> bytes:
    """生成标准 ZIP；测试可通过 ZipInfo 构造特殊条目。"""
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
        for name, value in items:
            if isinstance(value, zipfile.ZipInfo):
                package.writestr(value, b"target")
            else:
                package.writestr(name, value)
    return output.getvalue()


def _docx(*, doctype: bool = False) -> bytes:
    """构造包含标题、正文、表格和图片关系的最小 DOCX。"""
    declaration = "<!DOCTYPE w:document [<!ENTITY xxe 'bad'>]>" if doctype else ""
    document = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>{declaration}
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>学习平台</w:t></w:r></w:p>
<w:p><w:r><w:t>完成当前阶段后解锁下一阶段</w:t></w:r><w:drawing><a:blip r:embed="rId1"/></w:drawing></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>学习者</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>只能查看已解锁内容</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
</w:body></w:document>"""
    relationships = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
</Relationships>"""
    return _zip([("word/document.xml", document.encode()), ("word/_rels/document.xml.rels", relationships.encode()),
                 ("word/media/image1.png", b"png"), ("[Content_Types].xml", b"<Types/>")])


class RequirementDocumentParserTests(unittest.TestCase):
    """覆盖格式保真、来源定位、资源保留和跨平台 ZIP 防护。"""

    def test_docx_preserves_structure_image_sources_and_identity(self):
        """DOCX 标题、表格与图片位置进入模型输入，原字节保持不变。"""
        raw = _docx()
        result = parse_requirement_file(_request("学习需求.docx", raw))
        entry = result.entries[0]
        self.assertIn("[段落 1][标题 1] 学习平台", entry.content)
        self.assertIn("[表格 1][行 1][列 2] 只能查看已解锁内容", entry.content)
        self.assertIn("[内嵌图片：word/media/image1.png]", entry.content)
        self.assertTrue(entry.issues)
        self.assertEqual(entry.raw, raw)
        self.assertEqual(entry.relative_path, f"inputs/materials/{result.batch_id}/学习需求.docx")
        other = parse_requirement_file(_request("副本.docx", raw)).entries[0]
        self.assertNotEqual(entry.material_id, other.material_id)

    def test_markdown_and_html_keep_source_locations_and_custom_semantics(self):
        """Markdown 保留章节行号，HTML 保留自定义元素、属性、脚本和样式线索。"""
        markdown = parse_requirement_file(_request("规则.md", "# 阶段规则\n\n学生完成后解锁。\n".encode())).entries[0]
        self.assertIn("[行 1] # 阶段规则", markdown.content)
        html = """<!doctype html><html><head><link href="https://example.invalid/a.css" rel="stylesheet">
<style>.card{display:grid}</style></head><body><learning-card data-level="A" onclick="unlock()">学习内容</learning-card>
<script>window.dynamicState = true</script></body></html>""".encode()
        prototype = parse_requirement_file(_request("学习.html", html, "html")).entries[0]
        self.assertIn('<learning-card data-level="A" onclick="unlock()">', prototype.content)
        self.assertIn("脚本静态内容，不执行", prototype.content)
        self.assertIn("样式声明", prototype.content)
        self.assertEqual(len(prototype.issues), 2)

    def test_zip_preserves_all_resources_and_normal_directory_order(self):
        """显式目录可出现在文件之后，空资源保留，HTML 项目路径不扁平化。"""
        raw = _zip([("prototype/index.html", b"<main>Index</main>"),
                    ("prototype/styles/site.css", b"main{color:black}"),
                    ("prototype/assets/.gitkeep", b""), ("prototype/", b"")])
        result = parse_requirement_file(_request("prototype.zip", raw, "html"))
        self.assertEqual([entry.name for entry in result.entries], ["prototype/index.html"])
        self.assertEqual({resource.name for resource in result.resources},
                         {"prototype/styles/site.css", "prototype/assets/.gitkeep"})
        self.assertTrue(all(item.relative_path.startswith(f"inputs/materials/{result.batch_id}/prototype/")
                            for item in [*result.entries, *result.resources]))

    def test_zip_rejects_cross_platform_paths_and_ambiguous_entries(self):
        """任何路径穿越、绝对路径、反斜杠、保留名或大小写冲突都整包拒绝。"""
        bad_paths = ["../evil.html", "/absolute.html", "C:/evil.html", "C:\\evil.html",
                     "safe/../../evil.html", "safe//evil.html", "CON/evil.html", "safe:stream/evil.html"]
        for path in bad_paths:
            with self.subTest(path=path), self.assertRaises(ValueError):
                parse_requirement_file(_request("bad.zip", _zip([(path, b"<p>x</p>")]), "html"))
        for items in ([('A.html', b'a'), ('a.html', b'b')], [('a', b'file'), ('a/b.html', b'b')],
                      [('same.html', b'a'), ('same.html', b'b')],
                      [('A/b.html', b'b'), ('a/c.html', b'c')]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                parse_requirement_file(_request("bad.zip", _zip(items), "html"))

    def test_zip_rejects_symlink_nested_archive_and_compression_bomb(self):
        """链接、嵌套或改名压缩包、异常膨胀率不能绕过全目录检查。"""
        link = zipfile.ZipInfo("linked.html")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(ValueError, "链接|特殊"):
            parse_requirement_file(_request("bad.zip", _zip([(link.filename, link)]), "html"))
        nested = _zip([("inside.html", b"<p>inside</p>")])
        for name in ("nested.zip", "renamed.bin"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "ZIP"):
                parse_requirement_file(_request("bad.zip", _zip([(name, nested)]), "html"))
        with self.assertRaisesRegex(ValueError, "压缩比"):
            parse_requirement_file(_request("bad.zip", _zip([("zeros.bin", b"0" * (2 * 1024 * 1024))]), "html"))

    def test_invalid_container_encoding_and_budget_fail_explicitly(self):
        """旧 DOC、实体 XML、坏 Base64 与超内容预算都不能假成功或静默截断。"""
        with self.assertRaisesRegex(ValueError, "旧版"):
            parse_requirement_file(_request("legacy.doc", b"old"))
        with self.assertRaisesRegex(ValueError, "实体"):
            parse_requirement_file(_request("entity.docx", _docx(doctype=True)))
        with self.assertRaisesRegex(ValueError, "编码"):
            parse_requirement_file(_request("bad.md", b"text").model_copy(update={"data": "!!!!"}))
        with self.assertRaisesRegex(ValueError, "内容过多"):
            parse_requirement_file(_request("large.md", ("甲" * 200_001).encode()))
        with self.assertRaises(ValidationError):
            MaterialFileRequest.model_validate({"kind": "document", "name": "a.md", "mediaType": "text/markdown",
                                                "data": "IyBh", "path": "/tmp/a.md"})


if __name__ == "__main__":
    unittest.main()

"""需求文档与原型静态解析回归，全部使用内存合成材料。"""

from __future__ import annotations

import base64
import stat
import unittest
import zipfile
from io import BytesIO

from pydantic import ValidationError

from app.services.requirement_document_formats import FORMAT_CONTENT_LIMIT
from app.services.requirement_document_parser import (
    MATERIAL_MODEL_INPUT_BYTES, MaterialFileRequest, parse_requirement_file, split_material_for_model,
)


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
<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:p><w:r><w:t>角色</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>权限</w:t></w:r></w:p></w:tc></w:tr>
<w:tr><w:tc><w:p><w:r><w:t>学习者</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>只能查看已解锁内容</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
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
        self.assertIn("[表格 1][行 1][列 2][表头] 权限", entry.content)
        self.assertIn("[表格 1][行 2][列 2] 只能查看已解锁内容", entry.content)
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

    def assert_chunks_cover(self, entry):
        """逐个核对原文区间，无间隙、无重叠；额外上下文也算入模型输入配额。"""
        chunks = split_material_for_model(entry)
        cursor = 0
        for chunk in chunks:
            self.assertEqual(chunk.start, cursor)
            self.assertGreater(chunk.end, chunk.start)
            self.assertLessEqual(len(chunk.render(entry.content).encode("utf-8")), MATERIAL_MODEL_INPUT_BYTES)
            cursor = chunk.end
        self.assertEqual(cursor, len(entry.content))
        self.assertEqual("".join(entry.content[chunk.start:chunk.end] for chunk in chunks), entry.content)
        return chunks

    def test_long_markdown_keeps_headings_headers_and_tail(self):
        """跨段保留表头、章节和原行号；混合中文、英文和长行也不漏读。"""
        rows = [f"| 规则 {number} | {'仅查看授权记录。😀' * 7} |" for number in range(2100)]
        text = "\r\n".join(["# 权限", "", "| 角色 | 条件 |", "| --- | --- |", *rows,
                            "", "## 导出", "学" * 26_000 + "。仅管理员可导出。"])
        raw = text.encode("utf-8")
        entry = parse_requirement_file(_request("长需求.md", raw)).entries[0]
        self.assertGreater(len(entry.content), 200_000)
        chunks = self.assert_chunks_cover(entry)
        self.assertGreater(len(chunks), 3)
        self.assertIn("# 权限", chunks[1].context)
        self.assertIn("| 角色 | 条件 |", chunks[1].context)
        last = chunks[-1].render(entry.content)
        self.assertIn("## 导出", last)
        self.assertIn(f"[行 {len(text.splitlines())}]", last)
        self.assertTrue(last.endswith("仅管理员可导出。"))
        self.assertEqual(entry.raw, raw)

    def test_html_asset_compaction_and_boundaries_keep_script_style_and_tail(self):
        """省略 Data URL 载荷和重复 CSS；不同样式、静态行为和原型尾部持续覆盖。"""
        css = "".join(f".item-{n}{{display:grid;gap:{n % 20}px}}\n" for n in range(900))
        asset = "U2FtcGxl" * 40_000
        raw = (
            f'<head><style>{css}</style><style>{css}</style></head>\n'
            f'<body><main id="dashboard"><img src="data:image/png;base64,{asset}" alt="报告图标">'
            '<style>.unique{color:purple}</style>'
            '<section id="exports"><script>const policy = {export: "admins"};</script>'
            '<button onclick="exportReport()">导出</button><p>仅管理员可下载归档</p></section></main></body>'
        ).encode("utf-8")
        entry = parse_requirement_file(_request("大原型.html", raw, "html")).entries[0]
        chunks = self.assert_chunks_cover(entry)
        self.assertNotIn(asset[:50], entry.content)
        self.assertIn("[内嵌资源 image/png", entry.content)
        self.assertIn("相同样式见行", entry.content)
        self.assertEqual(entry.content.count(".item-500{display:grid"), 1)
        self.assertIn(".unique{color:purple}", entry.content)
        self.assertIn('onclick="exportReport()"', entry.content)
        self.assertIn('export: "admins"', entry.content)
        section_line = 2 * css.count("\n") + 2
        self.assertIn(f"[行 {section_line}] <section #exports>", [point.label for point in entry.boundaries])
        self.assertIn("仅管理员可下载归档", chunks[-1].render(entry.content))
        self.assertEqual(entry.raw, raw)

    def test_html_leading_head_and_tiny_tail_do_not_create_orphan_chunks(self):
        """几百字节的 head 和结尾标签并入相邻段，180 KB 级 HTML 不会拆出碎段。"""
        head = "<head><meta charset='utf-8'><title>系统原型</title>" + ("<!-- meta -->" * 40) + "</head>\n"
        style = "<style>" + "".join(f".cls-{i}{{padding:{i % 12}px;color:#333}}\n" for i in range(1800)) + "</style>\n"
        sections = "".join(f'<section id="s{i}"><p>模块{i}：{"字段规则说明" * 600}</p></section>\n' for i in range(6))
        raw = f"<!doctype html><html>\n{head}{style}<body>{sections}</body></html>".encode("utf-8")
        entry = parse_requirement_file(_request("大原型.html", raw, "html")).entries[0]
        chunks = self.assert_chunks_cover(entry)
        self.assertLessEqual(len(chunks), 5)
        self.assertGreaterEqual(len(chunks), 3)
        sizes = [len(entry.content[chunk.start:chunk.end].encode("utf-8")) for chunk in chunks]
        self.assertGreaterEqual(min(sizes), MATERIAL_MODEL_INPUT_BYTES // 4)

    def test_html_unclosed_raw_text_keeps_tail_without_execution(self):
        """静态解析未闭合的脚本或样式也不能静默丢弃尾部。"""
        for tag, tail in (("script", 'const role = "admin";'), ("style", ".controls{display:grid}")):
            with self.subTest(tag=tag):
                raw = f"<main>归档原型</main><{tag}>{tail}".encode("utf-8")
                entry = parse_requirement_file(_request("尾部.html", raw, "html")).entries[0]
                self.assertIn(tail, entry.content)
                self.assertIn("缺少结束标签", " ".join(entry.issues))

    def test_html_zip_enriches_referenced_local_css_js_and_transitive_imports(self):
        """HTML 工程 ZIP 解析时按加载顺序并入引用的本地 CSS/JS 及传递依赖，排除未引用脚本与越界路径。"""
        index_html = (
            '<!DOCTYPE html><html><head>'
            '<link rel="stylesheet" href="css/base.css">'
            '<link rel="stylesheet" href="https://cdn.invalid/ext.css">'
            '<link rel="stylesheet" href="../outside.css">'
            '</head><body><main id="desk"></main>'
            '<script src="js/main.js?v=1"></script>'
            '</body></html>'
        ).encode("utf-8")
        # 故意将 index.html 放在 ZIP 最前面，验证不受目录顺序影响。
        archive = _zip([
            ("app/index.html", index_html),
            ("app/css/base.css", b'@import "./theme.css";\n.desk{display:grid}'),
            ("app/css/theme.css", b':root{--brand:#2563EB}'),
            ("app/js/main.js", "import { calcSchedule } from './helper';\nconst rules = '排期规则A';".encode("utf-8")),
            ("app/js/helper.js", "export function calcSchedule(){ return '顺排引擎规则'; }".encode("utf-8")),
            ("app/scripts/dev-server.mjs", b"console.log('local tooling should not enter model');"),
        ])
        batch = parse_requirement_file(_request("工程.zip", archive, "html"))
        self.assertEqual(len(batch.entries), 1)
        entry = batch.entries[0]
        self.assertEqual(entry.name, "app/index.html")
        self.assertIn(".desk{display:grid}", entry.content)
        self.assertIn("--brand:#2563EB", entry.content)
        self.assertIn("排期规则A", entry.content)
        self.assertIn("顺排引擎规则", entry.content)
        self.assertNotIn("local tooling should not enter model", entry.content)
        self.assertTrue(any(b.label == "[外链脚本 app/js/main.js]" for b in entry.boundaries))
        self.assertIn("app/scripts/dev-server.mjs", {res.name for res in batch.resources})

    def test_zip_ignores_os_metadata_and_reports_explicit_missing_target_error(self):
        """macOS Finder 压缩附带的 __MACOSX/._*.html 不触发编码误报，不含目标类型文件的 ZIP 明确拒绝。"""
        apple_double = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        \xff\xfe"
        valid_finder_zip = _zip([
            ("app/index.html", b"<!DOCTYPE html><html><body><main>ok</main></body></html>"),
            ("__MACOSX/app/._index.html", apple_double),
            ("app/.DS_Store", b"\x00\x00\x00\x01Bud1"),
        ])
        batch = parse_requirement_file(_request("finder.zip", valid_finder_zip, "html"))
        self.assertEqual([item.name for item in batch.entries], ["app/index.html"])
        self.assertEqual(batch.resources, [])

        no_html_zip = _zip([
            ("notes.txt", b"hello"),
            ("__MACOSX/._index.html", apple_double),
        ])
        with self.assertRaisesRegex(ValueError, "未包含可识别的 HTML 页面"):
            parse_requirement_file(_request("other.zip", no_html_zip, "html"))

        prd_zip = _zip([("需求.md", b"# rules\n")])
        with self.assertRaisesRegex(ValueError, "PRD 文档仅支持 DOCX 或 Markdown 文件，不支持上传 ZIP 压缩包"):
            parse_requirement_file(_request("docs.zip", prd_zip, "document"))

    def test_html_zip_rejects_react_and_vue_projects_but_accepts_vanilla_html_project(self):
        """HTML 入口拒绝 React/Vue 框架工程 ZIP，允许仅含原生脚本与无框架依赖 package.json 的 HTML 工程。"""
        react_tsx_zip = _zip([
            ("index.html", b"<div id='root'></div>"),
            ("src/App.tsx", b"export default function App(){ return <div/> }"),
        ])
        with self.assertRaisesRegex(ValueError, "暂不支持上传 React 框架工程"):
            parse_requirement_file(_request("react-app.zip", react_tsx_zip, "html"))

        react_pkg_zip = _zip([
            ("app/public/index.html", b"<div id='root'></div>"),
            ("app/package.json", b'{"name":"demo","dependencies":{"react":"^18.2.0","react-dom":"^18.2.0"}}'),
            ("app/src/index.js", b"console.log('react')"),
        ])
        with self.assertRaisesRegex(ValueError, "暂不支持上传 React 框架工程"):
            parse_requirement_file(_request("cra-app.zip", react_pkg_zip, "html"))

        vue_zip = _zip([
            ("index.html", b"<div id='app'></div>"),
            ("src/App.vue", b"<template><div>hi</div></template>"),
        ])
        with self.assertRaisesRegex(ValueError, "暂不支持上传 Vue 框架工程"):
            parse_requirement_file(_request("vue-app.zip", vue_zip, "html"))

        vanilla_zip = _zip([
            ("index.html", b"<!DOCTYPE html><html><body><script src='js/main.js'></script></body></html>"),
            ("js/main.js", b"console.log('vanilla')"),
            ("package.json", b'{"name":"vanilla-desk","scripts":{"dev":"node scripts/dev-server.mjs"}}'),
        ])
        batch = parse_requirement_file(_request("vanilla.zip", vanilla_zip, "html"))
        self.assertEqual([item.name for item in batch.entries], ["index.html"])

    def test_zip_decodes_unflagged_macos_utf8_and_windows_gbk_chinese_filenames(self):
        """未置 UTF-8 标志位的 macOS Finder（UTF-8）与中文 Windows（GBK）压缩包中文路径均无乱码。"""
        def build_unflagged_zip(files: list[tuple[bytes, bytes]]) -> bytes:
            """用等长 ASCII 占位写入标准 ZIP 后再替换为未置 bit 11 的原始 UTF-8/GBK 文件名字节。"""
            buf = BytesIO()
            placeholders: list[tuple[bytes, bytes]] = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for idx, (raw_name, payload) in enumerate(files):
                    marker = f"p{idx}_".encode("ascii")
                    placeholder = marker + b"x" * (len(raw_name) - len(marker))
                    self.assertEqual(len(placeholder), len(raw_name))
                    zf.writestr(placeholder.decode("ascii"), payload)
                    placeholders.append((placeholder, raw_name))
            raw_zip = buf.getvalue()
            for placeholder, raw_name in placeholders:
                raw_zip = raw_zip.replace(placeholder, raw_name)
            return raw_zip

        # 1. 模拟 macOS Finder/ditto：写入 UTF-8 文件名字节且 flag bit 11 (0x800) 为 0
        macos_zip = build_unflagged_zip([
            ("html工程/index.html".encode("utf-8"), b'<!DOCTYPE html><html><head><link rel="stylesheet" href="css/base.css"></head><body><main>ok</main></body></html>'),
            ("html工程/css/base.css".encode("utf-8"), b"main{display:block}"),
        ])
        batch_macos = parse_requirement_file(_request("html工程.zip", macos_zip, "html"))
        self.assertEqual([item.name for item in batch_macos.entries], ["html工程/index.html"])
        self.assertIn("main{display:block}", batch_macos.entries[0].content)

        # 2. 模拟中文 Windows 资源管理器：写入 GBK 文件名字节且 flag bit 11 为 0
        win_zip = build_unflagged_zip([
            ("需求原型/排期表.html".encode("gb18030"), b"<!DOCTYPE html><html><body><main>win</main></body></html>"),
        ])
        batch_win = parse_requirement_file(_request("需求原型.zip", win_zip, "html"))
        self.assertEqual([item.name for item in batch_win.entries], ["需求原型/排期表.html"])

    def test_invalid_container_encoding_and_budget_fail_explicitly(self):
        """旧 DOC、实体 XML、坏 Base64 与超内容预算都不能假成功或静默截断。"""
        with self.assertRaisesRegex(ValueError, "旧版"):
            parse_requirement_file(_request("legacy.doc", b"old"))
        with self.assertRaisesRegex(ValueError, "实体"):
            parse_requirement_file(_request("entity.docx", _docx(doctype=True)))
        with self.assertRaisesRegex(ValueError, "编码"):
            parse_requirement_file(_request("bad.md", b"text").model_copy(update={"data": "!!!!"}))
        with self.assertRaisesRegex(ValueError, "内容过多"):
            parse_requirement_file(_request("large.md", ("甲" * (FORMAT_CONTENT_LIMIT + 1)).encode()))
        with self.assertRaises(ValidationError):
            MaterialFileRequest.model_validate({"kind": "document", "name": "a.md", "mediaType": "text/markdown",
                                                "data": "IyBh", "path": "/tmp/a.md"})


if __name__ == "__main__":
    unittest.main()

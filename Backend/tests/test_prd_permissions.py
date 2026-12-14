"""需求文档权限表的说明、行号和异常边界。"""

import unittest

from app.workspace.prd_documents import compile_prd
from tests.test_merged_prd import MARKDOWN, TABLE


class PrdPermissionTableTest(unittest.TestCase):
    """只从唯一的结构化表格提取授权，保留原稿里的说明。"""

    def test_permissions_with_intro_and_notes(self):
        """复现说明后紧跟一张表，同一功能的入口和保存操作都要绑定到原始行号。"""
        intro = "仅支持页面访问与功能操作两类控制，不支持按数据范围授权。管理员限制如下。"
        page = "| 页面访问 | `form_page` | `member` |"
        entry = "| 功能操作 | `add_bill` → `open_form` | `member` |"
        table = "\n".join((TABLE, page, entry))
        expected = compile_prd(MARKDOWN.replace("无", table)).index["authorizationTargets"]
        for section in (f"{intro}\n\n{table}", f"{intro}\n{table}\n\n以上为默认角色。"):
            with self.subTest(section=section):
                text = MARKDOWN.replace("无", section).replace("\n", "\r\n")
                bundle = compile_prd(text)
                self.assertEqual(bundle.text, text)
                self.assertEqual(bundle.index["authorizationTargets"], expected)
                auth = bundle.spec["authorization_requirements"]
                lines = text.splitlines()
                self.assertEqual(auth["restrictedPages"][0]["sourceRefs"], [f"L{lines.index(page) + 1}"])
                self.assertEqual(auth["restrictedOperations"][1]["sourceRefs"], [f"L{lines.index(entry) + 1}"])

    def test_unparsed_permission_content_still_blocks(self):
        """多表、裸行、矛盾声明和缺失表格均在原文位置报错，不能静默丢弃。"""
        orphan = "| 页面访问 | `form_page` | `member` |"
        binding = "`add_bill` → `open_form`"
        invalid = TABLE.replace("`member`", "`unknown`")
        for section, bad_line in (
            ("只有管理员可以保存。", "只有管理员可以保存。"),
            (TABLE + "\n\n" + TABLE, TABLE.splitlines()[0]),
            ("无。\n\n" + TABLE, "无。"),
            (TABLE + "\n\n- 另一条规则", "- 另一条规则"),
            (TABLE + "\n\n" + orphan, orphan),
            (TABLE + "\n\n另有操作\n" + binding, binding),
            ("说明如下。\n\n" + invalid, invalid.splitlines()[-1]),
        ):
            text = MARKDOWN.replace("无", section)
            line = max(i for i, value in enumerate(text.splitlines(), 1) if value == bad_line)
            with self.subTest(section=section), self.assertRaisesRegex(ValueError, f"^L{line}: "):
                compile_prd(text)

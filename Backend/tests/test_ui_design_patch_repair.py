"""UI 设计稿局部 JSON 补丁修复与 TypeScript 官方 TSX AST 引用的回归测试。"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services.ui_design_ast_check import find_undefined_jsx_refs_ast
from app.services.ui_design_generator import _REACT_BUILTIN_TAGS, generate_page_react_code
from app.services.ui_design_patch_repair import (
    TsxEdit,
    TsxPatchBatch,
    apply_or_extract_repair,
    apply_tsx_patch_batch,
    build_patch_repair_prompt,
    extract_error_line_snippets,
)


class UiDesignPatchRepairTests(unittest.TestCase):
    """验证局部补丁只改报错处、保留 CRLF、优雅回退整稿且与生成闭环无缝协作。"""

    def test_apply_patch_preserves_crlf_and_skips_ambiguous_or_missing_matches(self) -> None:
        """唯一命中的补丁精确生效并保留原文件换行风格，未命中或重复命中记录诊断而不破坏源码。"""

        original = (
            "import React from 'react';\r\n"
            "import { Button } from 'antd';\r\n"
            "const Page = () => (\r\n"
            "  <div>\r\n"
            "    <Button>取消</Button>\r\n"
            "    <Button>确认</Button>\r\n"
            "    <Button>确认</Button>\r\n"
            "  </div>\r\n"
            ");\r\n"
            "export default Page;\r\n"
        )
        batch = TsxPatchBatch(edits=[
            TsxEdit(old_string="<Button>取消</Button>", new_string='<Button data-preview-only="true">取消</Button>'),
            TsxEdit(old_string="<Button>不存在</Button>", new_string="<Button />"),
            TsxEdit(old_string="<Button>确认</Button>", new_string="<Button />"),
        ])
        patched, applied, skipped = apply_tsx_patch_batch(original, batch)
        self.assertEqual(applied, 1)
        self.assertEqual(len(skipped), 2)
        self.assertIn('<Button data-preview-only="true">取消</Button>', patched)
        self.assertIn("\r\n", patched)
        self.assertNotIn("\n\n", patched.replace("\r\n", ""))

    def test_extract_error_line_snippets_and_build_patch_prompt(self) -> None:
        """从报错行号抽取精准上下文窗口并拼装局部 JSON 补丁提示词。"""

        code = "\n".join(f"const line_{i} = {i};" for i in range(1, 31))
        snippets = extract_error_line_snippets(code, ["Button（未绑定位置：L15 <Button>）"])
        self.assertIn("lines 9-21", snippets)
        self.assertIn("const line_15 = 15;", snippets)
        prompt = build_patch_repair_prompt(
            "- pageId: board", "Board", code, ["L15 <Button>"], boundary_rules="rules\n",
        )
        self.assertIn('{"edits":[', prompt)
        self.assertIn("DO NOT rewrite the entire file", prompt)
        self.assertIn("const line_15 = 15;", prompt)

    def test_apply_or_extract_repair_supports_json_patch_and_full_tsx_fallback(self) -> None:
        """优先应用 JSON 补丁，模型直接返回完整 TSX 时也能平滑接纳，无效返回标 empty。"""

        prev = "import React from 'react';\nconst P = () => <Button>关闭</Button>;\nexport default P;\n"
        patch_json = json.dumps({
            "edits": [{"old_string": "<Button>关闭</Button>", "new_string": '<Button data-preview-only="true">关闭</Button>'}]
        }, ensure_ascii=False)
        patched, mode, _ = apply_or_extract_repair(prev, patch_json, lambda s: s)
        self.assertEqual(mode, "patch")
        self.assertIn('data-preview-only="true"', patched)

        full_tsx = "import React from 'react';\nconst P = () => <div />;\nexport default P;\n"
        extracted, mode2, _ = apply_or_extract_repair(prev, full_tsx, lambda s: s.strip())
        self.assertEqual(mode2, "full")
        self.assertEqual(extracted, full_tsx.strip())

        unchanged, mode3, notes = apply_or_extract_repair(prev, "nothing useful", lambda s: s)
        self.assertEqual(mode3, "empty")
        self.assertEqual(unchanged, prev)
        self.assertTrue(notes)

    def test_generate_page_react_code_fixes_boundary_via_targeted_json_patch(self) -> None:
        """真实生成闭环中，首稿漏标按钮时通过 1 条局部 JSON 补丁修好并保留其余代码不变。"""

        page = {
            "pageId": "board",
            "name": "排期总表",
            "information_items": [{"itemId": "info_1", "label": "指标"}],
            "actions": [{"actionId": "save_data", "name": "保存"}],
        }
        attempt1_code = (
            "import React from 'react';\n"
            "import { Button, Statistic } from 'antd';\n"
            "const KEEP_THIS_UNTOUCHED = 'stable_marker';\n"
            "const Board = () => (\n"
            "  <div>\n"
            "    <Statistic title={KEEP_THIS_UNTOUCHED} value={1} data-information-item-id=\"info_1\" data-control-id=\"info_1-display\" />\n"
            "    <Button data-action-id=\"save_data\" data-control-id=\"save_data-control\">保存</Button>\n"
            "    <Button>取消</Button>\n"
            "  </div>\n"
            ");\n"
            "export default Board;\n"
        )
        patch_reply = json.dumps({
            "edits": [{"old_string": "<Button>取消</Button>", "new_string": '<Button data-preview-only="true">取消</Button>'}]
        }, ensure_ascii=False)
        settings = SimpleNamespace(ui_design_max_tokens=32768, ui_design_max_retries=1)
        fake_model = MagicMock()
        fake_model.stream.side_effect = [
            [SimpleNamespace(content=attempt1_code)],
            [SimpleNamespace(content=patch_reply)],
        ]
        with patch("app.services.ui_design_generator.Settings.from_env", return_value=settings), \
             patch("app.services.ui_design_generator._create_ui_design_model", return_value=fake_model), \
             patch("app.services.ui_design_generator.validate_tsx", return_value=(True, "")):
            final_code = generate_page_react_code(page, "Board", "")
        self.assertEqual(fake_model.stream.call_count, 2)
        self.assertIn("KEEP_THIS_UNTOUCHED = 'stable_marker'", final_code)
        self.assertIn('<Button data-preview-only="true">取消</Button>', final_code)


class UiDesignAstCheckTests(unittest.TestCase):
    """验证 TypeScript 官方 TSX AST 检查对 TS 泛型零误杀且准确捕获未导入 JSX 组件。"""

    def test_ast_check_distinguishes_generics_comments_strings_and_real_jsx(self) -> None:
        """TS 泛型、注释与字符串内的尖括号一律不误报，真实未导入 JSX 标签与成员组件精准报出。"""

        code = (
            "import React, { useRef, useState } from 'react';\n"
            "import { Button, Typography } from 'antd';\n"
            "const { Text } = Typography;\n"
            "// <CommentedFakeComp />\n"
            "const sample = '<StringFakeComp />';\n"
            "const deepClone = <T,>(value: T): T => value;\n"
            "const pick = <T extends Record<string, unknown>, K = keyof T>(obj: T) => obj;\n"
            "const Board = () => {\n"
            "  const ref = useRef<HTMLDivElement>(null);\n"
            "  const [setState] = useState<Set<CustomType>>(new Set());\n"
            "  return (\n"
            "    <div ref={ref}>\n"
            "      <Button>{sample}{deepClone(1)}{String(Boolean(setState))}{String(Boolean(pick({})))}</Button>\n"
            "      <Text>ok</Text>\n"
            "      <ProForm.Text name=\"x\" />\n"
            "      <MissingCard />\n"
            "    </div>\n"
            "  );\n"
            "};\n"
            "export default Board;\n"
        )
        missing = find_undefined_jsx_refs_ast(code, _REACT_BUILTIN_TAGS)
        self.assertIsNotNone(missing, "开发仓库已安装 typescript，应启用官方 AST 检查")
        self.assertEqual(missing, ["MissingCard", "ProForm"])


if __name__ == "__main__":
    unittest.main()

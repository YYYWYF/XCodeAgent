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

    def test_ast_check_catches_raw_string_in_antd_select_options(self) -> None:
        """Select.options 数组内直接传入原始字符串时由 AST 拦下，避免运行时 rc-select 白屏。"""

        from app.services.ui_design_ast_check import inspect_tsx_ast

        bad = (
            "import React from 'react';\n"
            "import { Select } from 'antd';\n"
            "const P = () => <Select options={['全部需求', { label: 'A', value: 'a' }]} />;\n"
            "export default P;\n"
        )
        result = inspect_tsx_ast(bad, _REACT_BUILTIN_TAGS)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result[0], [])
        self.assertEqual(len(result[1]), 1)
        self.assertIn("L3", result[1][0])
        self.assertIn("全部需求", result[1][0])

        good = bad.replace("'全部需求'", "{ label: '全部需求', value: '全部需求' }")
        result2 = inspect_tsx_ast(good, _REACT_BUILTIN_TAGS)
        assert result2 is not None
        self.assertEqual(result2, ([], []))

    def test_ast_check_catches_undefined_runtime_variables_and_avoids_false_positives(self) -> None:
        """作用域级 AST 校验应拦住未声明变量（如 visibleDemands）和漏 import 的 antd 工具，同时不误报合法 TS/TSX。"""

        from app.services.ui_design_ast_check import inspect_tsx_ast
        from app.services.ui_design_generator import validate_page_code

        buggy = (
            "import React, { useMemo } from 'react';\n"
            "import { Card } from 'antd';\n"
            "const RdScheduleWorkbench: React.FC = () => {\n"
            "  const filteredDemands = useMemo(() => [{ id: 1 }], []);\n"
            "  const onSave = () => message.success('ok');\n"
            "  return <Card onClick={onSave}>{visibleDemands.length}{filteredDemands.length}</Card>;\n"
            "};\n"
            "export default RdScheduleWorkbench;\n"
        )
        result = inspect_tsx_ast(buggy, _REACT_BUILTIN_TAGS)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result[0], [])
        joined = "\n".join(result[1])
        self.assertIn("L5", joined)
        self.assertIn("`message`", joined)
        self.assertIn("L6", joined)
        self.assertIn("`visibleDemands`", joined)

        ok, err = validate_page_code("", buggy)
        self.assertFalse(ok)
        self.assertIn("visibleDemands", err)
        self.assertIn("ReferenceError", err)

        valid = (
            "import React, { useEffect, useState, type FC } from 'react';\n"
            "import { Button, message } from 'antd';\n"
            "interface Item { id: string }\n"
            "const Board: FC<{ init?: Item[] }> = ({ init = [] }) => {\n"
            "  const [items, setItems] = useState<Item[]>(init);\n"
            "  useEffect(() => { helper(); }, []);\n"
            "  function helper() { setItems((prev) => prev.map((x) => ({ ...x }))); }\n"
            "  const onRun = () => {\n"
            "    if (typeof maybeGlobal !== 'undefined') console.log(items);\n"
            "    try {\n"
            "      for (const item of items) { var lastId = item.id; }\n"
            "      const { length: total = 0 } = items;\n"
            "      message.info(String(total) + String(lastId ?? ''));\n"
            "    } catch (err) { console.error(err); }\n"
            "  };\n"
            "  return <Button onClick={onRun}>ok</Button>;\n"
            "};\n"
            "export default Board;\n"
        )
        self.assertEqual(inspect_tsx_ast(valid, _REACT_BUILTIN_TAGS), ([], []))


class UiDesignRetryInstructionTests(unittest.TestCase):
    """验证单页重试补充建议沿 AG-UI 协议校验并透传给页面生成模型。"""

    def test_protocol_extracts_optional_instruction_and_rejects_oversized_text(self) -> None:
        """单页和批量 regenerate 支持选填 instruction，留空忽略，超过 4000 字拒绝。"""

        from app.protocols.workflow.request import _ui_design_action

        single = _ui_design_action({
            "ui_design_action": {"pageId": "board", "action": "regenerate", "instruction": "  单击任务条展开抽屉  "}
        })
        self.assertEqual(single, {"pageId": "board", "action": "regenerate", "instruction": "单击任务条展开抽屉"})

        blank = _ui_design_action({
            "ui_design_action": {"pageId": "board", "action": "regenerate", "instruction": "   "}
        })
        self.assertEqual(blank, {"pageId": "board", "action": "regenerate"})

        multi = _ui_design_action({
            "ui_design_action": {
                "action": "multi",
                "actions": [{"pageId": "board", "action": "regenerate", "instruction": "保持精简"}],
            }
        })
        self.assertEqual(multi, {"action": "multi", "actions": [{"pageId": "board", "action": "regenerate", "instruction": "保持精简"}]})

        with self.assertRaisesRegex(ValueError, "4000"):
            _ui_design_action({
                "ui_design_action": {"pageId": "board", "action": "regenerate", "instruction": "a" * 4001}
            })

    def test_generate_page_entry_forwards_retry_instruction_to_generator(self) -> None:
        """generate_page_entry 在 regenerate 时将 task.instruction 原样传给 generate_page_react_code。"""

        from app.services.ui_design_generation_task import UiDesignGenerationTask, generate_page_entry

        task = UiDesignGenerationTask(
            workspace="/tmp/ws",
            project_id="proj-1",
            project_dir="/tmp/ws/.devagentstudio/ui-design",
            page_id="board",
            spec_page={"pageId": "board", "name": "排期总表", "information_items": [], "actions": []},
            page_key="Board",
            action="regenerate",
            instruction="双击任务条弹出编辑弹窗",
        )
        fake_code = "import React from 'react';\nconst Board = () => <div />;\nexport default Board;\n"
        with patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=fake_code) as gen:
            entry = generate_page_entry(task)
        self.assertEqual(entry["status"], "confirmed")
        self.assertEqual(gen.call_args.kwargs.get("instruction"), "双击任务条弹出编辑弹窗")

    def test_upload_wrapper_is_satisfied_by_bound_child_button_and_flags_unbound_upload(self) -> None:
        """<Upload> 内嵌已绑定触发按钮时不误报外层未归属，未绑定子按钮或自闭合 Upload 仍应拦截。"""

        from app.services.ui_design_manifest import inspect_ui_code_bindings

        bound_upload = (
            "import React from 'react';\n"
            "import { Upload, Button } from 'antd';\n"
            "const P = () => (\n"
            "  <Upload beforeUpload={() => false} showUploadList={false}>\n"
            "    <Button data-action-id=\"import_json\" data-control-id=\"import_json-btn\">导入</Button>\n"
            "  </Upload>\n"
            ");\nexport default P;\n"
        )
        res_bound = inspect_ui_code_bindings(bound_upload)
        self.assertEqual(res_bound["unowned_interactions"], [])
        self.assertIn("import_json", res_bound["actions"])

        unbound_upload = (
            "import React from 'react';\n"
            "import { Upload, Button } from 'antd';\n"
            "const P = () => (<Upload><Button>未绑定</Button></Upload>);\n"
            "export default P;\n"
        )
        res_unbound = inspect_ui_code_bindings(unbound_upload)
        self.assertEqual(res_unbound["unowned_interactions"], ["Button", "Upload"])

        self_closing_upload = (
            "import React from 'react';\n"
            "import { Upload } from 'antd';\n"
            "const P = () => <Upload />;\n"
            "export default P;\n"
        )
        self.assertEqual(inspect_ui_code_bindings(self_closing_upload)["unowned_interactions"], ["Upload"])

    def test_extract_error_line_snippets_supports_esbuild_and_ast_line_formats(self) -> None:
        """补丁切片提取应同时识别 L<行号> 边界/AST 报错与 esbuild <stdin>:<行号>:<列号>: 报错。"""

        from app.services.ui_design_patch_repair import extract_error_line_snippets

        code = "\n".join(f"const line_{idx} = {idx};" for idx in range(1, 30))
        snippets = extract_error_line_snippets(
            code,
            [
                "L5 引用了未声明的变量或标识 `visibleDemands`",
                "<stdin>:22:0: ERROR: Unexpected end of file before a closing \"div\" tag",
            ],
        )
        self.assertIn("const line_5 = 5;", snippets)
        self.assertIn("const line_22 = 22;", snippets)

    def test_patch_repair_with_converged_boundary_and_minor_syntax_gets_bonus_round(self) -> None:
        """局部补丁大幅压低边界缺口但带出轻量闭合标签语法错时，应放行快速补丁收尾轮次并最终收敛。"""

        from types import SimpleNamespace
        from app.services.ui_design_generator import generate_page_react_code

        page = {
            "pageId": "board",
            "name": "排期台",
            "information_items": [],
            "actions": [
                {"actionId": "a1", "label": "操作1"},
                {"actionId": "a2", "label": "操作2"},
                {"actionId": "a3", "label": "操作3"},
            ],
        }
        draft = (
            "import React from 'react';\n"
            "import { Button } from 'antd';\n"
            "const Board = () => <div><Button data-action-id=\"a1\" data-control-id=\"a1-c\">1</Button></div>;\n"
            "export default Board;\n"
        )
        patch1 = json.dumps({
            "edits": [{
                "old_string": "<div><Button data-action-id=\"a1\" data-control-id=\"a1-c\">1</Button></div>",
                "new_string": "<div><div><Button data-action-id=\"a1\" data-control-id=\"a1-c\">1</Button><Button data-action-id=\"a2\" data-control-id=\"a2-c\">2</Button></div>",
            }]
        })
        patch2 = json.dumps({
            "edits": [{
                "old_string": "<div><div><Button data-action-id=\"a1\" data-control-id=\"a1-c\">1</Button><Button data-action-id=\"a2\" data-control-id=\"a2-c\">2</Button></div>",
                "new_string": "<div><Button data-action-id=\"a1\" data-control-id=\"a1-c\">1</Button><Button data-action-id=\"a2\" data-control-id=\"a2-c\">2</Button><Button data-action-id=\"a3\" data-control-id=\"a3-c\">3</Button></div>",
            }]
        })
        responses = iter([
            SimpleNamespace(content=draft),
            SimpleNamespace(content=patch1),
            SimpleNamespace(content=patch2),
        ])
        validation_results = iter([
            (
                False,
                "UI 设计稿越过或遗漏了 ProductPlan 产品事实边界：\n"
                "- 业务操作标记必须与 ProductPlan actions 完全一致（缺少：['a2', 'a3']；越界：无）。\n"
                "- 以下 action 缺少静态 data-control-id：a2, a3。",
            ),
            (
                False,
                "UI 设计稿越过或遗漏了 ProductPlan 产品事实边界：\n"
                "- 业务操作标记必须与 ProductPlan actions 完全一致（缺少：['a3']；越界：无）。\n"
                "- 以下 action 缺少静态 data-control-id：a3。\n\n"
                "Transform failed with 1 error:\n<stdin>:3:0: ERROR: Unexpected end of file before a closing \"div\" tag",
            ),
            (True, ""),
        ])
        with patch("app.services.ui_design_generator._create_ui_design_model", return_value=object()), \
             patch("app.services.ui_design_generator._invoke_ui_design_model", side_effect=lambda *_a, **_kw: next(responses)), \
             patch("app.services.ui_design_generator.validate_page_code", side_effect=lambda *_a, **_kw: next(validation_results)), \
             patch("app.services.ui_design_generator.Settings.from_env", return_value=SimpleNamespace(ui_design_max_retries=1, material_model_transport="direct")):
            final_code = generate_page_react_code(page, "Board")
        self.assertIn('data-action-id="a3"', final_code)

    def test_patch_cannot_delete_export_default(self) -> None:
        """局部补丁若误删原代码中的 export default 必须被拒绝，保留原稿不破坏导出。"""

        from app.services.ui_design_patch_repair import apply_or_extract_repair

        prev = "import React from 'react';\nconst Board = () => <div />;\nexport default Board;\n"
        destructive = json.dumps({"edits": [{"old_string": "export default Board;", "new_string": ""}]})
        code, mode, notes = apply_or_extract_repair(prev, destructive, lambda x: x)
        self.assertEqual(mode, "empty")
        self.assertEqual(code, prev)
        self.assertTrue(any("export default" in note for note in notes))

    def test_bonus_patch_triggers_after_continuation_when_boundary_cleared_leaving_runtime_errors(self) -> None:
        """截断续写后刷新收敛基线：局部补丁清零全部边界缺口且仅剩少量未定义变量时放行快速补丁收尾。"""

        from types import SimpleNamespace
        from app.services.ui_design_generator import generate_page_react_code

        page = {
            "pageId": "board",
            "name": "排期台",
            "information_items": [],
            "actions": [{"actionId": "a1", "label": "操作1"}],
        }
        truncated = (
            "import React from 'react';\nimport { Button } from 'antd';\n"
            + f"const pad = '{'x' * 420}';\n"
            + "const Board = () => {\n  return <div>{pad}"
        )
        tail = "<Button>{s}</Button></div>;\n};\nexport default Board;\n"
        patch1 = json.dumps({
            "edits": [{"old_string": "<Button>{s}</Button>", "new_string": "<Button data-action-id=\"a1\" data-control-id=\"a1-c\">{s}</Button>"}]
        })
        patch2 = json.dumps({
            "edits": [{"old_string": "{s}", "new_string": "ok"}]
        })
        responses = iter([
            SimpleNamespace(content=truncated),
            SimpleNamespace(content=tail),
            SimpleNamespace(content=patch1),
            SimpleNamespace(content=patch2),
        ])
        validation_results = iter([
            (False, "生成的代码为空、过短或缺少 `export default` 导出。"),
            (
                False,
                "以下运行时代码问题会导致白屏或 ReferenceError：\n"
                "- L4 引用了未声明的变量或标识 `s`，运行时会抛出 ReferenceError: s is not defined 白屏。\n\n"
                "UI 设计稿越过或遗漏了 ProductPlan 产品事实边界：\n"
                "- 业务操作标记必须与 ProductPlan actions 完全一致（缺少：['a1']；越界：无）。",
            ),
            (
                False,
                "以下运行时代码问题会导致白屏或 ReferenceError：\n"
                "- L4 引用了未声明的变量或标识 `s`，运行时会抛出 ReferenceError: s is not defined 白屏。",
            ),
            (True, ""),
        ])
        with patch("app.services.ui_design_generator._create_ui_design_model", return_value=object()), \
             patch("app.services.ui_design_generator._invoke_ui_design_model", side_effect=lambda *_a, **_kw: next(responses)), \
             patch("app.services.ui_design_generator.validate_page_code", side_effect=lambda *_a, **_kw: next(validation_results)), \
             patch("app.services.ui_design_generator.Settings.from_env", return_value=SimpleNamespace(ui_design_max_retries=1, material_model_transport="direct")):
            final_code = generate_page_react_code(page, "Board")
        self.assertIn('data-action-id="a1"', final_code)
        self.assertNotIn("{s}", final_code)


if __name__ == "__main__":
    unittest.main()

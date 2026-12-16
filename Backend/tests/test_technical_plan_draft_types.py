"""整稿数据类型列表的组装、原稿恢复和正式文档边界。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main.technical_plan_draft_types import assemble_draft_types
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.workspace.technical_plan_source import parse_source, preamble
from app.workspace.technical_plan_tables import Tables, read_schemas
from tests.technical_plan_repair_model import repair_model, replace
from tests.test_merged_prd import setup_workspace
from tests.test_technical_plan_whole import DOCUMENT


FIELDS = """- 所属对象=TodoList
  - 字段=list
  - 类型=TodoItem[]
  - 必填=否
- 所属对象=TodoItem
  - 字段=id
  - 类型=integer
  - 必填=否
- 所属对象=TodoItem
  - 字段=title
  - 类型=string
  - 必填=否
- 所属对象=TodoItem
  - 字段=completed
  - 类型=boolean
  - 必填=否
- 所属对象=TodoItem
  - 字段=createdAt
  - 类型=string
  - 必填=否
- 所属对象=TodoInput
  - 字段=title
  - 类型=string
  - 必填=是
  - 最大长度=40
- 所属对象=OperationResult
  - 字段=success
  - 类型=boolean
  - 必填=否"""
PREFIX, SUFFIX = DOCUMENT.split("## 数据类型 todo")[0], DOCUMENT.split("## 页面依赖 todos")[1]
DRAFT = PREFIX + "## 数据类型 todo\n" + FIELDS + "\n\n## 页面依赖 todos" + SUFFIX


class DraftTypeTests(TestCase):
    """使用生成入口和原有 Markdown 编译器验证相同的业务结果。"""

    def setUp(self):
        """准备已确认的页面绑定。"""
        page = {"pageId": "todos", "actions": [
            {"actionId": key, "behavior": {"type": "business"}} for key in ("add", "finish")
        ]}
        self.product = {"pages": [page]}
        self.requirement = {"confirmed_product_plan": self.product}
        self.expected = WholePlanDraft(self.product, False).parse(DOCUMENT)

    def test_only_first_draft_expands_lists(self):
        """列表只出现在模型首稿里，正式文档、缓存和从缓存恢复的正文均为表格。"""
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                raw = DRAFT.replace("\n", newline)
                with self.assertRaises(ValueError):
                    parse_source(preamble({}) + raw)
                model = Mock(return_value="~~~md" + newline + raw + newline + "~~~")
                progress = {}
                for _ in range(2):
                    plan = generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
                    self.assertEqual(plan, self.expected)
                    body = progress["body"]
                    self.assertTrue(body.startswith(PREFIX.replace("\n", newline)))
                    self.assertTrue(body.endswith(SUFFIX.replace("\n", newline) + newline))
                    self.assertEqual(body, progress["completed"]["whole"]["source"])
                    self.assertNotIn("- 所属对象=", body)
                    self.assertIn("| 所属对象 | 字段 | 类型 | 必填 | 最大长度 |", body)
                    self.assertEqual(body.replace("\r\n", "\n").replace("\n", newline), body)
                    self.assertEqual(parse_source(preamble({}) + body), parse_source(preamble({}) + DOCUMENT))
                model.assert_called_once()

    def test_constraints_and_literal_characters_survive_round_trip(self):
        """检查联合根、数组、枚举、可空、默认值、特殊字符及多组间的可选列隔离。"""
        first = r"""## 数据类型 first
- 所属对象=Input
  - 字段=—
  - 类型=oneOf(A, B)
  - 必填=否
- 所属对象=A
  - 字段=code
  - 类型=string
  - 必填=是
  - 最小长度=1
  - 最大长度=20
  - 正则表达式=^(?=.{1,20}$)(a|b)\d+$
  - 说明=甲|乙 & &#124; = 原值
- 所属对象=A
  - 字段=state
  - 类型=string
  - 必填=否
  - 可空=是
  - 枚举值=OPEN,CLOSED
  - 默认值=OPEN
- 所属对象=B
  - 字段=items
  - 类型=anyOf(integer, string)[]
  - 必填=是
  - 最少项=1
  - 最多项=5"""
        second = """## 数据类型 second
- 所属对象=Input
  - 字段=enabled
  - 默认值=false
  - 必填=否
  - 类型=boolean
- 所属对象=Input
  - 字段=amount
  - 类型=number
  - 必填=是
  - 最小值=0
  - 最大值=3.5
  - 默认值=0"""
        text, errors = assemble_draft_types(first + "\n\n" + second)
        self.assertEqual(errors, {})
        self.assertNotIn("最少项", text.split("## 数据类型 second")[1])
        self.assertEqual(assemble_draft_types(text), (text, {}))
        doc = Tables(preamble({}) + text)
        groups = [{"id": key, "endpoints": []} for key in ("first", "second")]
        for group in groups:
            read_schemas(doc, group)
        schemas = groups[0]["schemas"]
        self.assertEqual(schemas["Input"], {"oneOf": [{"$ref": "A"}, {"$ref": "B"}]})
        self.assertEqual(schemas["A"]["required"], ["code"])
        self.assertEqual(schemas["A"]["properties"]["code"], {
            "type": "string", "minLength": 1, "maxLength": 20, "pattern": r"^(?=.{1,20}$)(a|b)\d+$",
            "description": "甲|乙 & &#124; = 原值",
        })
        self.assertEqual(schemas["A"]["properties"]["state"], {"anyOf": [
            {"type": "string", "enum": ["OPEN", "CLOSED"], "default": "OPEN"}, {"type": "null"},
        ]})
        self.assertEqual(schemas["B"]["properties"]["items"], {"type": "array", "minItems": 1,
            "maxItems": 5, "items": {"anyOf": [{"type": "integer"}, {"type": "string"}]}})
        props = groups[1]["schemas"]["Input"]["properties"]
        self.assertIs(props["enabled"]["default"], False)
        self.assertEqual(props["amount"], {"type": "number", "minimum": 0, "maximum": 3.5, "default": 0})

    def test_incomplete_or_conflicting_input_is_never_silently_dropped(self):
        """错误定位到章节，整节保留原文，正式类型规则仍然生效。"""
        for old, new, reason in (
            ("  - 必填=是\n", "", "TodoInput.title 缺少属性「必填」"),
            ("最大长度=40", "最大长度=40\n  - 最大长度=30", "属性「最大长度」重复"),
            ("最大长度=40", "额外属性=20", "未知属性"),
            ("最大长度=40", "最大长度=", "不能为空"),
            ("最大长度=40", "最大长度=40\n其他正文", "不能混入"),
            ("字段=createdAt", "字段=completed", "字段重复键"),
            ("- 所属对象=TodoInput", "- 字段=title", "所属对象"),
        ):
            with self.subTest(reason=reason):
                raw = DRAFT.replace(old, new)
                text, errors = assemble_draft_types(raw)
                self.assertEqual(text, raw)
                self.assertIn("「数据类型 todo」", errors["数据类型 todo"])
                self.assertIn(reason, errors["数据类型 todo"])
                with self.assertRaisesRegex(ValueError, reason):
                    WholePlanDraft(self.product, False).parse(raw)
        with self.assertRaisesRegex(ValueError, "不支持最多项"):
            WholePlanDraft(self.product, False).parse(DRAFT.replace("最大长度=40", "最多项=40"))

    def test_invalid_list_and_binding_use_one_repair(self):
        """缺失属性与其他章节的问题共用一次修复，重新组装后再做完整校验。"""
        raw = DRAFT.replace("  - 必填=是\n", "").replace("| finish |", "| 错误 |")
        changes = [
            replace("数据类型 todo", "  - 最大长度=40", "  - 必填=是\n  - 最大长度=40"),
            replace("页面操作 todos", "| 错误 |", "| finish |"),
        ]
        progress = {}
        with repair_model(changes) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=raw), fragments=progress)
        self.assertEqual(result, self.expected)
        self.assertEqual(len(prompts), 1)
        self.assertIn("缺少属性「必填」", prompts[0])
        self.assertIn("尚未组装的字段列表：数据类型 todo", prompts[0])
        self.assertNotIn("只允许一张表格或无", prompts[0])
        self.assertIn("操作或步骤", prompts[0])
        self.assertNotIn("- 所属对象=", progress["body"])

    def test_rejected_keeps_model_output_but_repair_uses_assembled_table(self):
        """检验失败副本、同输入重试、原稿重新组装以及成功清理。"""
        raw = DRAFT.replace("最大长度=40", "最多项=40")
        with TemporaryDirectory(prefix="技术规划 列表 ") as workspace:
            root = setup_workspace(workspace)
            req = {**self.requirement, "technical_plan_generation_workspace": workspace}
            with repair_model([], [], []), patch(
                "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
                side_effect=ValueError("未修复"),
            ), self.assertRaises(PlanningFragmentFailed):
                generate_technical_plan_sections(req, invoke=Mock(return_value=raw))
            rejected = root / "drafts/plans/technical-plan.rejected.md"
            self.assertEqual(rejected.read_bytes(), raw.encode("utf-8"))
            with repair_model([replace("数据类型 todo", "最多项", "最大长度")]) as prompts:
                result = generate_technical_plan_sections(req, invoke=Mock(side_effect=AssertionError))
            self.assertIn("| 所属对象 | 字段 | 类型 | 必填 | 最多项 |", prompts[0])
            self.assertEqual(result, self.expected)
            self.assertFalse(rejected.exists())

    def test_independent_sections_keep_their_own_diagnostics_and_content(self):
        """并列错误能同时定位，已组装的好节不被误报，其他章节不参与列表转换。"""
        valid = "## 数据类型 a\n- 所属对象=Result\n  - 字段=ok\n  - 类型=boolean\n  - 必填=否"
        missing = "## 数据类型 b\n- 所属对象=Input\n  - 字段=name\n  - 类型=string"
        unknown = "## 数据类型 c\n- 所属对象=Item\n  - 未定义=值"
        untouched = "## 请求参数 d\n- 所属对象=Request\n  - 字段=limit"
        source = "\n\n".join((valid, missing, unknown, untouched))
        text, errors = assemble_draft_types(source)
        self.assertEqual(set(errors), {"数据类型 b", "数据类型 c"})
        self.assertIn("缺少属性「必填」", errors["数据类型 b"])
        self.assertIn("未知属性", errors["数据类型 c"])
        self.assertIn("| Result | ok | boolean | 否 |", text)
        self.assertTrue(text.endswith("\n\n".join((missing, unknown, untouched))))
        self.assertEqual(assemble_draft_types(text), (text, errors))
        with self.assertRaisesRegex(ValueError, "重复或空白章节"):
            assemble_draft_types(valid + "\n\n" + valid)

    def test_invalid_list_retained_for_next_repair(self):
        """列表组装本身失败时也保留初始输出，下一轮从原列表修正且不再调用生成。"""
        raw = DRAFT.replace("最大长度=40", "长度限制=40")
        with TemporaryDirectory(prefix="技术规划 组装失败 ") as workspace:
            root = setup_workspace(workspace)
            req = {**self.requirement, "technical_plan_generation_workspace": workspace}
            with repair_model([], [], []), patch(
                "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
                side_effect=ValueError("本轮停止"),
            ), self.assertRaisesRegex(PlanningFragmentFailed, "未知属性"):
                generate_technical_plan_sections(req, invoke=Mock(return_value=raw))
            rejected = root / "drafts/plans/technical-plan.rejected.md"
            self.assertEqual(rejected.read_bytes(), raw.encode("utf-8"))
            with repair_model([replace("数据类型 todo", "长度限制=40", "最大长度=40")]) as prompts:
                result = generate_technical_plan_sections(req, invoke=Mock(side_effect=AssertionError))
            self.assertIn(raw, prompts[0])
            self.assertEqual(result, self.expected)
            self.assertFalse(rejected.exists())

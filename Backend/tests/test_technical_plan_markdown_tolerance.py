"""技术规划的等价写法、原文编辑和局部修复回归。"""

from unittest import TestCase
from unittest.mock import Mock

from app.agents.main.technical_plan_catalog_markdown import parse_fields
from app.agents.main.technical_plan_contract_markdown import parse_contract
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits, read_section
from app.agents.main.technical_plan_markdown_fields import field_schema
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import TechnicalPlanChangeSet
from app.workspace.technical_plan_documents import prepare_technical
from app.workspace.technical_plan_source import parse_source, preamble
from tests.test_technical_plan_contract_markdown import NESTED, SPEC
from tests.test_technical_plan_whole import DOCUMENT


def _without_enum_column(body: str) -> str:
    """只去掉实体字段表的空枚举列，保留其他表的全部约束。"""
    first, rest = body.split("## 接口分组", 1)
    title, fields = first.split("## 实体字段 Todo", 1)
    lines = []
    for line in fields.splitlines(keepends=True):
        cells = line.split("|")
        if line.startswith("|"):
            del cells[5]
        lines.append("|".join(cells))
    return title + "## 实体字段 Todo" + "".join(lines) + "## 接口分组" + rest


class TechnicalPlanMarkdownToleranceTests(TestCase):
    """用相同业务内容验证整篇、分段及修复后的编译结果。"""

    def setUp(self):
        """使用已确认的两个普通业务操作，不连接外部模型。"""
        self.page = {"pageId": "todos", "actions": [
            {"actionId": aid, "behavior": {"type": "business"}} for aid in ("add", "finish")
        ]}
        self.product = {"pages": [self.page]}
        self.requirement = {"confirmed_product_plan": self.product}
        self.expected = WholePlanDraft(self.product, False).parse(DOCUMENT)

    def test_equivalent_output_needs_one_call_and_keeps_the_source(self):
        """混合排版差异时仅剥离外层围栏，保留 CRLF、说明、必填标记和长度上限。"""
        body = DOCUMENT.replace("## 实体字段 Todo", "##  实体字段   `Todo`").replace(
            "## 页面依赖 todos", "## 页面依赖\t`todos`").replace("是 |", "true |").replace(
            "否 |", "FALSE |").replace("text | true | |", "text | true | — |").replace(
            "GET | /api/todos | |", "GET | /api/todos | 无 |").replace(
            "参数 | 类型 | 必填 |\n| ---", "参数 | 类型 | 必填 | 可空 |\n| ---").replace(
            "| --- |\n| todo.finish | path", "| --- | --- |\n| todo.finish | path").replace(
            "id | integer | true |", "id | integer | true | |").replace("\n", "\r\n") + "\r\n"
        model = Mock(return_value="```markdown\r\n" + body + "```")
        progress = {}
        result = generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        model.assert_called_once()
        self.assertEqual(result, self.expected)
        self.assertEqual(progress["body"], body)
        source = preamble({}) + body
        self.assertEqual(prepare_technical(result, source).text, source)

    def test_equivalent_heading_is_editable_and_duplicates_are_rejected(self):
        """编辑按同一标题定位，原文逐字匹配，归一化后的同名章节仍冲突。"""
        source = preamble({}) + DOCUMENT.replace("## 数据类型 todo", "##\t数据类型  `todo`")
        document = {"markdown": source}
        self.assertTrue(read_section(document, "/数据类型 todo")[0])
        request = "标题长度上限改为 50"
        changes = TechnicalPlanChangeSet.model_validate({
            "schemaVersion": 1, "baseSha256": application_planning_sha256(document),
            "intents": [{"id": "intent-1", "sourceText": request, "operations": [{
                "op": "replace", "path": "/数据类型  `todo`", "expectedBefore": "是 | 40 |", "value": "是 | 50 |",
            }]}],
        })
        edited = apply_markdown_edits(document, changes, request=request)
        self.assertEqual(edited["markdown"], source.replace("是 | 40 |", "是 | 50 |"))
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_source(source + "\n\n## 数据类型 todo\n无")

    def test_segmented_tables_and_optional_enums(self):
        """没有枚举字段才允许省列，接口中的字符串枚举不受实体占位符影响。"""
        body = _without_enum_column(DOCUMENT)
        self.assertEqual(WholePlanDraft(self.product, False).parse(body), self.expected)
        fields = body.split("## 实体字段 Todo")[1].split("## 接口分组")[0]
        self.assertEqual(parse_fields("~~~md\n## 实体字段" + fields + "~~~")["fields"],
                         self.expected["entities"][0]["fields"])
        with self.assertRaisesRegex(ValueError, "缺少枚举值"):
            parse_fields("## 实体字段" + fields.replace("text | 是", "enum | 是"))
        self.assertEqual(field_schema({"类型": "string", "可空": "", "枚举值": "—"})["enum"], ["—"])
        self.assertEqual(parse_contract("分组登录：false\n\n" + NESTED, SPEC, False),
                         parse_contract(NESTED, SPEC, False))
        with self.assertRaisesRegex(ValueError, "未启用登录"):
            parse_contract("分组登录：true\n\n" + NESTED, SPEC, False)

    def test_ambiguous_or_invalid_content_is_still_rejected(self):
        """必填值、真实枚举、行宽、外层围栏及额外正文仍必须明确有效。"""
        for bad in (
            DOCUMENT.replace("text | 是 | |", "text | | |"),
            DOCUMENT.replace("text | 是 | |", "text | 可能 | |"),
            DOCUMENT.replace("text | 是 | |", "text | 是 | a,b |"),
            DOCUMENT.replace("text | 是 | |", "text | 是 |"),
            DOCUMENT.replace("TodoList | 否", "无 | 否"),
            "```md\n" + DOCUMENT, "```md\n" + DOCUMENT + "\n```\n额外正文",
            "```md\n" + DOCUMENT + "\n```\n[附注]: /outside",
        ):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError):
                WholePlanDraft(self.product, False).parse(bad)

    def test_fenced_repairs_target_only_the_bad_row_and_recheck_everything(self):
        """带围栏的错误行按原始行号修复，逐次发现后续的依赖和类型错误。"""
        original = DOCUMENT.replace("页面依赖 todos", "页面依赖  `todos`").replace("\n", "\r\n") + "\r\n"
        bad = original.replace("text | 是", "text | 未知").replace("TodoItem[]", "BadItem[]").replace(
            "todo.list | 是 | 查询待办", "todo.wrong | 是 | 查询待办")
        rows = [next(line for line in original.splitlines() if line.startswith(prefix))
                for prefix in ("| title |", "| todo.list | 是", "| TodoList |")]
        model = Mock(side_effect=["\r\n```md\r\n" + bad + "```", *["```md\n" + row + "\n```" for row in rows]])
        progress = {}
        result = generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertEqual(result, self.expected)
        self.assertEqual(progress["body"], original)
        prompts = [call.args[0] for call in model.call_args_list[1:]]
        self.assertEqual(len(prompts), 3)
        for title, prompt in zip(("实体字段 Todo", "页面依赖 todos", "数据类型 todo"), prompts, strict=True):
            self.assertIn("「" + title + "」", prompt)
            self.assertNotIn("## 页面操作", prompt)
        self.assertIn("todo.list", prompts[1])
        self.assertNotIn("| finish |", prompts[1])

    def test_second_page_repairs_its_own_dependency(self):
        """同一接口被多页引用时，只修复第二页的调用时机，并保留该页的业务操作。"""
        self.product["pages"].append({**self.page, "pageId": "archive"})
        second = "## 页面依赖 archive" + DOCUMENT.split("## 页面依赖 todos")[1].replace(
            "## 页面操作 todos", "## 页面操作 archive")
        source = DOCUMENT + "\n\n" + second.replace("新增时", "after submitting")
        model = Mock(side_effect=[source, "| todo.add | 否 | 保存待办 | 新增时 |"])
        progress = {}
        generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertIn("「页面依赖 archive」", model.call_args.args[0])
        self.assertEqual(progress["body"], DOCUMENT + "\n\n" + second)

    def test_only_dependency_typo_does_not_target_the_group(self):
        """分组只有一条页面依赖时，错误引用也只能修正该依赖行。"""
        row = "| todo.list | 是 | 查询待办 | 打开页面时 |"
        source = DOCUMENT.split("## 页面依赖 todos")[0] + "## 页面依赖 todos\n" + (
            "| 接口 | 首屏加载 | 用途 | 调用时机 |\n| --- | --- | --- | --- |\n" + row)
        model = Mock(side_effect=[source.replace("| todo.list | 是", "| typo | 是"), row])
        progress = {}
        generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertIn("「页面依赖 todos」", model.call_args.args[0])
        self.assertEqual(progress["body"], source)

"""技术规划的等价写法、原文编辑和局部修复回归。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from app.agents.main.technical_plan_catalog_markdown import parse_fields
from app.agents.main.technical_plan_contract_markdown import parse_contract
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_edit_context import technical_plan_edit_context
from app.agents.main.technical_plan_locations import line_index
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits, read_section
from app.agents.main.technical_plan_markdown_fields import field_schema
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import TechnicalPlanChangeSet
from app.workspace.technical_plan_documents import persist_technical, prepare_technical, read_technical
from app.workspace.technical_plan_source import parse_source, preamble
from tests.test_technical_plan_contract_markdown import NESTED, SPEC
from tests.test_technical_plan_whole import DOCUMENT
from tests.technical_plan_repair_model import repair_model, replace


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
        source = preamble({}) + DOCUMENT.replace("## 数据类型 todo", "##\t**数据类型**：  `todo` ##")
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

    def test_section_notes_order_and_original_offsets(self):
        """整稿调整章节、表头与占位后只生成一次，落盘、回读和定位均沿用原始 CRLF。"""
        entities, rest = DOCUMENT.split("## 接口分组")
        group, rest = rest.split("## 接口 todo")
        body = ("## **接口分组**：" + group + entities + "## **接口：** `todo`\n\n接口列表如下：\n" + rest)
        body = (body.replace("## 实体字段 Todo", "## **实体字段**：`Todo`\n\n以下是待办的字段定义。\n")
                .replace("## **接口：**", "备注：以上字段属于待办实体。\n\n## **接口：**")
                .replace("| 接口 | 名称", "| **接口** | **名称**")
                .replace("| 字段 | 名称", "| **字段** | 名称").replace("| GET | /api/todos | |", "| GET | /api/todos | — |")
                .replace("| add | |", "| add | 无 |").replace("| finish | |", "| finish | — |")
                .replace("\n", "\r\n"))
        model = Mock(return_value=body)
        actual = generate_technical_plan_sections(self.requirement, invoke=model, fragments={})
        model.assert_called_once()
        self.assertEqual(actual, self.expected)
        source = "\r\n" + preamble({}).replace("\n", "\r\n") + body
        with TemporaryDirectory(prefix="规划 回读 ") as folder:
            path = Path(folder) / "technical-plan.json"
            saved = persist_technical(path, actual, text=source)
            self.assertEqual(read_technical(path), saved)
            self.assertEqual(path.with_suffix(".md").read_bytes(), source.encode())
        row = next(line for line in line_index(source) if line.title == "接口 todo" and line.cells.get("接口") == "todo.list")
        self.assertIn("| todo.list |", source.splitlines()[row.number-1])
        scope = {"endpoints": [{"contract_id": "todo", "method": "GET", "path": "/api/todos"}]}
        self.assertIn("Endpoint=todo.list", technical_plan_edit_context(scope, source))

    def test_empty_sections_and_list_separators_are_scoped(self):
        """仅可空引用和标识清单支持占位符与顿号，枚举与真实说明必须原样保留。"""
        for marker in ("无。", "**无**", "- 无", "- **无**。"):
            text = preamble({}) + f"## 实体\n{marker}\n\n## 接口分组\n{marker}"
            self.assertEqual(parse_source(text)["entities"], [])
        source = (preamble({}) + DOCUMENT.replace("| Todo | 否 |", "| Todo、Other | 否 |")
                  .replace("text | 是 | | 待办标题。", "enum | 是 | 甲、乙,丙 | **待办标题**。"))
        data = parse_source(source)
        self.assertEqual(data["api_contracts"][0]["entity_ids"], ["Todo", "Other"])
        self.assertEqual(data["entities"][0]["fields"][1]["enum_values"], ["甲、乙", "丙"])
        self.assertEqual(data["entities"][0]["fields"][1]["description"], "**待办标题**。")
        for bad in ("Todo、Todo", "Todo、、Other"):
            with self.assertRaises(ValueError):
                parse_source(source.replace("Todo、Other", bad))

    def test_section_notes_cannot_hide_business_data(self):
        """表外业务约束、额外表格、重复列和缺失章节即使加上装饰也不能通过。"""
        for extra in ("备注：title 最大长度为 100。", "说明：需要登录。", "以下是必须登录的字段定义。", "无。", "- 无",
                      "| lost | field |", "| 字段 |\n| --- |\n| lost |", "### 其他", "未归属说明"):
            body = DOCUMENT.replace("## 实体字段 Todo", "## 实体字段：Todo\n\n" + extra + "\n")
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                WholePlanDraft(self.product, False).parse(body)
        for body in (DOCUMENT.replace("| 字段 | 名称", "| **名称** | 名称"),
                     DOCUMENT.replace("| 字段 | 名称", "| **字段** | 未知列"),
                     DOCUMENT.replace("text | 是", "text | —"),
                     DOCUMENT[DOCUMENT.index("## 实体字段"):],
                     DOCUMENT.replace("## 实体字段 Todo", "## 实体字段 Todo\n无\n\n## 实体字段：Todo")):
            with self.assertRaises(ValueError):
                WholePlanDraft(self.product, False).parse(body)

    def test_segmented_contract_uses_the_same_structural_labels(self):
        """分段接口的表格说明与格式装饰不改变契约，也不能隐藏登录元数据。"""
        text = (NESTED.replace("### 接口 ", "### **接口**：")
                .replace("#### 请求体 `PreviewRequest`", "#### **请求体**：`PreviewRequest`\n\n以下是字段定义。")
                .replace("| 所属对象 |", "| **所属对象** |"))
        self.assertEqual(parse_contract(text, SPEC, False), parse_contract(NESTED, SPEC, False))
        with self.assertRaises(ValueError):
            parse_contract(text.replace("以下是字段定义。", "备注：需要登录。"), SPEC, False)
        for heading in ("**分组登录**：是", "**需要登录：**是", "**错误码：401**"):
            with self.subTest(heading=heading), self.assertRaisesRegex(ValueError, "登录声明或错误码"):
                parse_contract("## " + heading + "\n\n" + text, SPEC, False)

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

    def test_fenced_repairs_can_span_sections_and_preserve_line_endings(self):
        """带围栏原稿一次修改三个章节，保留行尾、等价标题和原有排版。"""
        original = DOCUMENT.replace("页面依赖 todos", "页面依赖  `todos`").replace("\n", "\r\n") + "\r\n"
        bad = original.replace("text | 是", "text | 未知").replace("TodoItem[]", "BadItem[]").replace(
            "todo.list | 是 | 查询待办", "todo.wrong | 是 | 查询待办")
        model = Mock(return_value="\r\n```md\r\n" + bad + "```")
        edits = [replace("实体字段 Todo", "text | 未知", "text | 是"),
                 replace("页面依赖 todos", "todo.wrong", "todo.list"),
                 replace("数据类型 todo", "BadItem[]", "TodoItem[]")]
        progress = {}
        with repair_model(edits) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertEqual(result, self.expected)
        self.assertEqual(progress["body"], original)
        self.assertEqual(len(prompts), 1)
        self.assertIn(bad, prompts[0])

    def test_second_page_repairs_its_own_dependency(self):
        """同一接口被多页引用时，只修复第二页的调用时机，并保留该页的业务操作。"""
        self.product["pages"].append({**self.page, "pageId": "archive"})
        second = "## 页面依赖 archive" + DOCUMENT.split("## 页面依赖 todos")[1].replace(
            "## 页面操作 todos", "## 页面操作 archive")
        source = DOCUMENT + "\n\n" + second.replace("新增时", "after submitting")
        progress = {}
        with repair_model([replace("页面依赖 archive", "after submitting", "新增时")]) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=source), fragments=progress)
        self.assertIn(source, prompts[0])
        self.assertEqual(progress["body"], DOCUMENT + "\n\n" + second)

    def test_repair_cannot_drop_a_business_binding_to_hide_the_error(self):
        """删除错误绑定虽能消除引用错误，仍须按原业务操作重新绑定。"""
        bad = DOCUMENT.replace("| finish | | todo.finish |", "| finish | | wrong |")
        drop = [replace("页面操作 todos", "| finish | | wrong |", ""),
                replace("页面依赖 todos", "| todo.finish | 否 | 标记完成 | 点击完成时 |", "")]
        fix = replace("页面操作 todos", "wrong", "todo.finish")
        with repair_model(drop, [fix]) as prompts:
            plan = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=bad))
        self.assertIn("不能删除其实现", prompts[1])
        self.assertEqual(plan, self.expected)

    def test_only_dependency_typo_does_not_target_the_group(self):
        """分组只有一条页面依赖时，能根据完整的接口定义修正错误引用。"""
        row = "| todo.list | 是 | 查询待办 | 打开页面时 |"
        source = DOCUMENT.split("## 页面依赖 todos")[0] + "## 页面依赖 todos\n" + (
            "| 接口 | 首屏加载 | 用途 | 调用时机 |\n| --- | --- | --- | --- |\n" + row)
        model = Mock(return_value=source.replace("| todo.list | 是", "| typo | 是"))
        progress = {}
        with repair_model([replace("页面依赖 todos", "typo", "todo.list")]) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertIn("## 接口 todo", prompts[0])
        self.assertIn("页面依赖 todos 接口=typo", prompts[0])
        self.assertEqual(progress["body"], source)

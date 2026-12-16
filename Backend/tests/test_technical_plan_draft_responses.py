"""验证首版简写在进入正式文档、修复和缓存之前展开。"""

from unittest import TestCase
from unittest.mock import Mock

from app.agents.main.technical_plan_draft_responses import expand_standard_responses
from app.agents.main.technical_plan_draft_types import assemble_draft_types
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.workspace.technical_plan_source import parse_source, preamble
from app.workspace.technical_plan_tables import Tables
from tests.technical_plan_repair_model import repair_model, replace
from tests.test_technical_plan_whole import DOCUMENT


FIELDS = """- 所属对象=TodoItem
  - 字段=id
    - 类型=integer
  - 字段=title
    - 类型=string
    - 最大长度=40
  - 字段=completed
    - 类型=boolean
  - 字段=createdAt
    - 类型=string
- 所属对象=TodoInput
  - 字段=title
    - 类型=string
    - 必填=是
    - 最大长度=40"""

BODY = (DOCUMENT.split("## 数据类型 todo")[0].replace("| TodoList |", "| 分页(TodoItem) |")
        .replace("| OperationResult |", "| 标准回执 |")
        + "## 数据类型 todo\n" + FIELDS + "\n\n## 页面依赖 todos" + DOCUMENT.split("## 页面依赖 todos")[1])


class DraftResponseTests(TestCase):
    """覆盖显式选择、约束保留、请求引用与错误边界。"""

    def setUp(self):
        """提供与测试原文相同的已确认绑定。"""
        self.product = {"pages": [{"pageId": "todos", "actions": [
            {"actionId": key, "behavior": {"type": "business"}} for key in ("add", "finish")
        ]}]}
        self.draft = WholePlanDraft(self.product, False)
        self.req = {"confirmed_product_plan": self.product}

    def test_whole_plan_expands_only_marked_responses(self):
        """列表与回执复用原有解析、确认前缓存，不改路径参数和业务约束。"""
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                raw = BODY.replace("\n", newline)
                progress = {}
                model = Mock(return_value=raw)
                plan = generate_technical_plan_sections(self.req, invoke=model, fragments=progress)
                model.assert_called_once()
                source = progress["body"]
                self.assertEqual(source, progress["completed"]["whole"]["source"])
                self.assertEqual(source.replace("\r\n", "\n").replace("\n", newline), source)
                self.assertEqual(source, expand_standard_responses(source))
                self.assertEqual(parse_source(preamble({}) + source), plan)
                self.assertNotIn("标准回执", source)
                self.assertNotIn("分页(", source)
                group = plan["api_contracts"][0]
                listing, add, finish = group["endpoints"]
                self.assertEqual(listing["response_schema_ref"], "PageResult")
                self.assertEqual([p["schema"]["default"] for p in listing["parameters"]], [1, 20])
                self.assertTrue(all(p["in"] == "query" and not p["required"] for p in listing["parameters"]))
                self.assertEqual(finish["parameters"][0]["name"], "id")
                self.assertEqual(add["response_schema_ref"], finish["response_schema_ref"])
                schemas = group["schemas"]
                self.assertEqual(schemas["OperationResult"]["properties"], {"success": {"type": "boolean"}})
                self.assertEqual(schemas["TodoItem"]["required"], [])
                self.assertEqual(schemas["TodoInput"]["required"], ["title"])
                self.assertEqual(schemas["TodoItem"]["properties"]["title"]["maxLength"], 40)
                self.assertEqual(schemas["TodoItem"]["properties"]["completed"], {"type": "boolean"})

    def test_distinct_pages_share_only_identical_items(self):
        """同组不同列表项不得互相覆盖，相同列表项仍能复用。"""
        extra = (
            "| todo.more | 更多 | GET | /api/todos/more | | 分页(TodoItem) | 否 | | 查询更多。 |\n"
            "| todo.logs | 日志 | GET | /api/todos/logs | | 分页(LogItem) | 否 | | 查询日志。 |\n"
        )
        raw = BODY.replace("| todo.add | 新增", extra + "| todo.add | 新增").replace(
            FIELDS, FIELDS + "\n- 所属对象=LogItem\n  - 字段=event\n    - 类型=string")
        text, errors = assemble_draft_types(raw)
        self.assertFalse(errors)
        plan = parse_source(preamble({}) + expand_standard_responses(text))
        group = plan["api_contracts"][0]
        refs = [ep["response_schema_ref"] for ep in group["endpoints"][:3]]
        self.assertEqual(refs[0], refs[1])
        self.assertNotEqual(refs[0], refs[2])
        for ep, item in zip(group["endpoints"], ("TodoItem", "TodoItem", "LogItem")):
            schema = group["schemas"][ep["response_schema_ref"]]
            self.assertEqual(schema["properties"]["list"]["items"], {"$ref": item})
            self.assertEqual([p["name"] for p in ep["parameters"]], ["current", "pageSize"])

    def test_custom_parameters_survive_and_conflicting_defaults_fail(self):
        """先合并筛选参数，显式约束不会丢失，冲突默认值必须交给修复。"""
        before = BODY.split("## 请求参数 todo\n")[1].split("\n\n")[0]
        params = """| 接口 | 位置 | 参数 | 类型 | 必填 | 默认值 | 最小值 |
| --- | --- | --- | --- | --- | --- | --- |
| todo.finish | path | id | integer | 是 | | |
| todo.list | query | title | string | 否 | | |
| todo.list | query | pageSize | integer | 否 | 20 | 1 |"""
        raw = BODY.replace(before, params)
        group = self.draft.parse(raw)["api_contracts"][0]
        query = {p["name"]: p["schema"] for p in group["endpoints"][0]["parameters"]}
        self.assertEqual(set(query), {"current", "pageSize", "title"})
        self.assertEqual(query["pageSize"], {"type": "integer", "default": 20, "minimum": 1})
        with self.assertRaisesRegex(ValueError, "标准分页冲突"):
            self.draft.parse(raw.replace("20 | 1", "50 | 1"))

    def test_preserve_custom_output_and_reject_invalid_shortcuts(self):
        """完整响应不自动套用标准定义，显式简写缺类型、冲突和错误方法均拒绝。"""
        self.assertEqual(expand_standard_responses(DOCUMENT), DOCUMENT)
        # 此处只测试响应体标记错误，先明确已有字段的必填，避免同时制造无引用的缺属性列表。
        explicit, errors = assemble_draft_types(BODY)
        self.assertFalse(errors)
        for raw, note in (
            (explicit.replace("分页(TodoItem)", "分页(Missing)"), "Missing"),
            (explicit.replace("分页(TodoItem)", "标准回执"), "不能用标准回执"),
            (BODY.replace(FIELDS, FIELDS + "\n- 所属对象=OperationResult\n  - 字段=id\n    - 类型=integer\n    - 必填=否"), "重名"),
        ):
            with self.subTest(note=note), self.assertRaisesRegex(ValueError, note):
                self.draft.parse(raw)
        single = """## 接口 todo
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| todo.clear | 清空 | DELETE | /todos | | 标准回执 | 否 | | 删除全部。 |"""
        output = expand_standard_responses(single)
        self.assertIn("## 数据类型 todo", output)
        self.assertIn("| OperationResult | success | boolean | 否 |", output)

    def test_response_only_inference_follows_nested_references(self):
        """遍历联合、数组及间接引用。同一类型经过任意请求路径可达就不能省必填。"""
        raw = BODY.replace("分页(TodoItem)", "Wrapper").replace(
            FIELDS, FIELDS + "\n- 所属对象=Wrapper\n  - 字段=items\n    - 类型=anyOf(TodoItem[], string)")
        text, issues = assemble_draft_types(raw)
        self.assertFalse(issues)
        doc = Tables(text, prefix="# 技术规划\n\n")
        fields = doc.rows("数据类型 todo", "所属对象 字段 类型 必填", optional={"最大长度"})
        self.assertTrue(all(row["必填"] == "否" for row in fields if row["所属对象"] != "TodoInput"))
        for shared in (
            raw.replace("类型=string\n    - 必填=是", "类型=TodoItem[]\n    - 必填=是"),
            raw.replace("path | id | integer", "path | id | TodoItem"),
            raw.replace("| TodoInput | 标准回执", "| Wrapper | 标准回执"),
            raw.replace("| Wrapper | 否", "| Other | 否"),
        ):
            with self.subTest(source=shared):
                original, errors = assemble_draft_types(shared)
                self.assertEqual(original, shared)
                self.assertIn("缺少属性「必填」", errors["数据类型 todo"])

    def test_repair_uses_expanded_tables_and_verifies_draft_again(self):
        """其他章节出错时，修复所见为展开后的标准文档，不得为修复另起生成。"""
        model = Mock(return_value=BODY.replace("| finish |", "| unknown |"))
        with repair_model([replace("页面操作 todos", "| unknown |", "| finish |")]) as prompts:
            plan = generate_technical_plan_sections(self.req, invoke=model)
        model.assert_called_once()
        self.assertIn("| PageResult | list | TodoItem[] | 否 |", prompts[0])
        self.assertIn("| OperationResult | success | boolean | 否 |", prompts[0])
        self.assertEqual(plan, self.draft.parse(BODY))

    def test_empty_parameter_targets_original_error_not_response_fields(self):
        """空参数行不能让程序把每个响应字段都误判成请求字段。"""
        empty = "| todo.add | | | | |"
        raw = BODY.replace("| todo.finish | path", empty + "\n| todo.finish | path")
        with self.assertRaises(ValueError) as failed:
            self.draft.parse(raw)
        self.assertIn("「请求参数 todo」todo.add", str(failed.exception))
        self.assertNotIn("缺少属性「必填」", str(failed.exception))
        model = Mock(return_value=raw)
        with repair_model([replace("请求参数 todo", empty + "\n", "")]) as prompts:
            result = generate_technical_plan_sections(self.req, invoke=model)
        self.assertEqual(len(prompts), 1)
        self.assertIn("保留未报错的简写", prompts[0])
        self.assertEqual(result, self.draft.parse(BODY))

    def test_conflicting_facts_keep_generation_even_with_a_local_summary(self):
        """应用级声明不得压过功能验收、请求和启用的外部集成，仍需由模型判断。"""
        self.product["app"] = {"summary": "纯前端应用。"}
        for delta in ({"planning_adjustment_request": "登录后保存"},
                      {"features": [{"id": "f", "name": "新增", "description": "添加条目",
                                     "acceptance": ["刷新后应保留服务端记录。"], "links": []}]},
                      {"technical_plan_validation_feedback": "需要校正接口。"},
                      {"application_config": {"auth": {"enable": True}}},
                      {"application_config": {"authorization": {"enabled": True}}}):
            with self.subTest(delta=delta):
                model = Mock(return_value=BODY)
                generate_technical_plan_sections({**self.req, **delta}, invoke=model)
                model.assert_called_once()
        self.product["external_integrations"] = [
            {"system": "runiu", "required": True, "pageId": "todos", "actionId": "add"}
        ]
        model = Mock(return_value=BODY)
        generate_technical_plan_sections({**self.req, "application_config": {"runiu": {"enabled": True}}}, invoke=model)
        model.assert_called_once()

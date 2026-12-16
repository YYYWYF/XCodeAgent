"""核对三种技术规划任务的实际提示词、工具签名与 Markdown 回放结果。"""

from unittest import TestCase
from unittest.mock import Mock

from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_markdown_edits import read_section
from app.agents.main.technical_plan_revision import _changeset_prompt
from app.agents.main.technical_plan_revision_tools import TechnicalPlanRevisionSession
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.agents.main.technical_plan_whole_prompt import local_draft, plan_markdown_rules, whole_prompt
from app.domain.technical_plan_changeset import InteractiveRevisionBatch, MarkdownRevisionBatch, RevisionOperationBatch
from tests.technical_plan_repair_model import repair_model
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response
from tests.test_technical_plan_whole import DOCUMENT


class MarkdownPromptTests(TestCase):
    """只替换模型输出，复用正式生成、校验和工具循环。"""

    def setUp(self):
        """构造同时包含持久化、请求约束和页面绑定的应用。"""
        self.product = {"pages": [{"pageId": "todos", "actions": [
            {"actionId": action, "behavior": {"type": "business"}} for action in ("add", "finish")
        ]}]}
        self.requirement = {"confirmed_product_plan": self.product, "application_config": {"secret": "DO-NOT-EXPOSE"}}

    def test_whole_prompt_distinguishes_titles_empty_sections_and_cells(self):
        """模板不再展示可被逐字抄入原稿的占位标题，空节、缺省节和空单元格各有写法。"""
        prompt = whole_prompt(self.requirement)
        self.assertNotRegex(prompt, r"## \S+ (分组ID|实体ID|页面ID)")
        for text in ("二级标题在全文只能出现一次", "## 实体字段 Note", "## 接口 notes", "分页(NoteItem)",
                     "## 数据类型 notes", "同一行的标识", "省略必填，程序补否",
                     "标题下一行单独写无", "没有关联实体时留空", "分别省略对应整节", "首行直接写 ## 实体"):
            self.assertIn(text, prompt)
        self.assertNotIn("【编辑操作】", prompt)
        self.assertNotIn("DO-NOT-EXPOSE", prompt)

    def test_repair_rebuilds_two_placeholder_titles_without_losing_constraints(self):
        """同组两张表标题错误时，Chat 和接管工具都能从原稿一次回放两对删除与新增。"""
        broken = DOCUMENT
        edits = []
        for prefix in ("接口", "数据类型"):
            correct = prefix + " todo"
            wrong = prefix + " 分组ID"
            broken = broken.replace("## " + correct, "## " + wrong)
            _, section = read_section({"markdown": broken}, "/" + wrong)
            edits.extend([
                {"op": "remove", "path": "/" + wrong, "expectedBefore": section.strip()},
                {"op": "add", "path": "/" + correct, "value": section.split("\n", 1)[1].strip()},
            ])
        expected = WholePlanDraft(self.product, False).parse(DOCUMENT)
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=edits),
            tool_response("finish_revision", checks=[{
                "requirement": "修复标题", "evidence_paths": ["/接口 todo", "/数据类型 todo"],
            }]),
        ])
        with repair_model(edits) as chat:
            self.assertEqual(generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken)), expected)
        with repair_model([], [], agent=agent):
            self.assertEqual(generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken)), expected)

        rules = plan_markdown_rules(self.requirement)
        first = whole_prompt(self.requirement)
        self.assertIn("在该表的「默认值」列分别填 1 和 20", rules)
        self.assertNotIn("分页(NoteItem)", rules)
        self.assertIn("默认 1、20", first)
        for text in ("唯一标识", "最大长度", "date-time", "PageResult", "current", "pageSize", "OperationResult"):
            self.assertIn(text, rules)
            self.assertIn(text, first)
        for prompt in (chat[0], agent.seen_messages[0][0].content):
            self.assertIn(rules, prompt)
            self.assertNotIn("【独立格式示例】", prompt)
            self.assertNotIn("【生成顺序】", prompt)
            self.assertIn("【首版自动纠错】", prompt)
            self.assertIn("先 remove 旧节，再 add", prompt)
            self.assertNotIn("【用户修订】", prompt)
            self.assertNotIn("首行直接写", prompt)
            self.assertNotIn("DO-NOT-EXPOSE", prompt)

    def test_user_edit_keeps_its_task_even_with_validation_feedback(self):
        """用户修订重试仍按原修改意图执行，不能被诊断误切换成首版生成。"""
        prompt = _changeset_prompt(self.requirement, {"markdown": DOCUMENT}, "修改标题限制", ["旧字段不匹配"],
                                   allow_clarification=True)
        for text in (plan_markdown_rules(self.requirement), "【用户修订】", "修改标题限制", "questions", "旧字段不匹配"):
            self.assertIn(text, prompt)
        for text in ("【首版自动纠错】", "首行直接写", "写出所有章节", "DO-NOT-EXPOSE", "【独立格式示例】"):
            self.assertNotIn(text, prompt)

    def test_first_draft_examples_compile_with_real_cross_table_references(self):
        """直接截取模型收到的示例，分页和全量列表都应能解析并通过页面引用校验。"""
        for sequence in (False, True):
            for paged in (False, True):
                with self.subTest(sequence=sequence, paged=paged):
                    action = {"actionId": "save", "behavior": {"type": "business"}}
                    if sequence:
                        action = {"actionId": "save_flow", "behavior": {"type": "sequence", "steps": [
                            {"stepId": "persist", "type": "business"}, {"stepId": "back", "type": "navigation"},
                        ]}}
                    product = {"pages": [{"pageId": "board", "actions": [action]}],
                               "app": {"summary": "分页查看" if paged else "列表不分页"}}
                    prompt = whole_prompt({"confirmed_product_plan": product})
                    sample = prompt.split("【独立格式示例】")[1].split("\n", 1)[1].split("\n【示例结束】")[0]
                    draft = WholePlanDraft(product, False)
                    plan = draft.parse(sample)
                    group = plan["api_contracts"][0]
                    query, create = group["endpoints"]
                    self.assertFalse(create["parameters"])
                    self.assertIn("content", group["schemas"][create["request_schema_ref"]]["properties"])
                    self.assertEqual([p["name"] for p in query["parameters"]], ["current", "pageSize"] if paged else [])
                    self.assertNotIn("## 请求参数 notes", sample)
                    self.assertEqual("## 请求参数 notes" in draft.text, paged)
                    self.assertEqual("分页(NoteItem)" in sample, paged)
                    self.assertEqual(sample.count("所属对象=NoteItem"), 1)
                    self.assertNotIn("必填=否", sample)
                    self.assertIn("| 标准回执 |", sample)
                    self.assertNotIn("OperationResult", sample)
                    self.assertEqual(create["response_schema_ref"], "OperationResult")
                    self.assertEqual(group["schemas"]["OperationResult"]["properties"], {"success": {"type": "boolean"}})
                    self.assertEqual(query["response_schema_ref"], "PageResult" if paged else "NoteList")
                    refs = plan["pages"][0]["references"]
                    self.assertEqual(len(refs["endpoint_dependencies"]), 2)
                    self.assertEqual(len(refs["action_implementations"]), 1)
                    self.assertEqual("即使只剩一步也必须填原 stepId" in prompt, sequence)

    def test_first_draft_only_offers_business_steps_in_product_order(self):
        """只列业务身份，保留同一操作多步顺序和跨页同名操作，不给跳转页预填空行。"""
        self.product["pages"] = [
            {"pageId": "read", "actions": [{"actionId": "go", "behavior": {"type": "navigation"}}]},
            {"pageId": "form", "actions": [{"actionId": "add", "behavior": {"type": "sequence", "steps": [
                {"stepId": "write", "type": "business"}, {"stepId": "back", "type": "navigation"},
                {"stepId": "again", "type": "business"},
            ]}}]},
            {"pageId": "other", "actions": [{"actionId": "add", "behavior": {"type": "business"}}]},
        ]
        model = Mock(side_effect=RuntimeError("仅捕获请求"))
        with self.assertRaisesRegex(RuntimeError, "仅捕获请求"):
            generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        prompt = model.call_args.args[0]
        self.assertIn('{"read":[],"form":[["add","write"],["add","again"]],"other":[["add"]]}', prompt)
        self.assertIn("空数组表示省略该页操作整节", prompt)
        self.assertIn("只收 path、query、header", prompt)
        self.assertIn("整组只有请求体时省略请求参数整节", prompt)
        self.assertIn("不能添加名为「约束」的列", prompt)
        self.assertIn("金额和小数用 number", prompt)
        self.assertIn("数据类型列表结束后继续写每页的页面依赖表", prompt)
        self.assertNotIn("每个字段都另起一项", plan_markdown_rules(self.requirement))
        self.assertIn("持久化实体 → 接口 → 参数和类型 → 各页依赖 → 操作绑定", prompt)

    def test_length_example_keeps_array_and_text_constraints_separate(self):
        """示范只给有长度限制的字符串写属性，组装后数组、布尔和整数不继承该约束。"""
        for mode in ("不分页", "分页"):
            with self.subTest(mode=mode):
                product = {"app": {"summary": mode}, "pages": [
                    {"pageId": "board", "actions": [{"actionId": "save", "behavior": {"type": "business"}}]},
                ]}
                req = {"confirmed_product_plan": product}
                self.assertNotIn("最大长度=80", whole_prompt(req))
                product["pages"][0]["goal"] = "名称最多 32 个字符"
                prompt = whole_prompt(req)
                self.assertIn("名称最多 32 个字符", prompt)
                sample = prompt.split("【独立格式示例】")[1].split("\n", 1)[1].split("\n【示例结束】")[0]
                self.assertIn("- 所属对象=NoteInput\n  - 字段=content\n    - 类型=string\n    - 必填=是\n    - 最大长度=80", sample)
                self.assertNotIn("| 所属对象 |", sample)
                draft = WholePlanDraft(product, False)
                schemas = draft.parse(sample)["api_contracts"][0]["schemas"]
                self.assertIn("| 所属对象 | 字段 | 类型 | 必填 | 最大长度 |", draft.text)
                self.assertEqual(schemas["NoteInput"]["properties"]["content"]["maxLength"], 80)
                items = schemas["NoteList"] if mode == "不分页" else schemas["PageResult"]["properties"]["list"]
                self.assertEqual(items, {"type": "array", "items": {"$ref": "NoteItem"}})

    def test_local_draft_preserves_pages_and_keeps_rules_when_uncertain(self):
        """纯前端只保留空章节。存在后端要求、开关或输入不明确时继续提供完整契约规则。"""
        self.product["app"] = {"summary": "浏览内置内容，无需接口和数据库。"}
        self.product["pages"].append({"pageId": "other", "actions": []})
        self.requirement["planning_adjustment_request"] = "按已确认的需求生成技术规划。"
        progress = {}
        model = Mock(side_effect=AssertionError("明确纯前端不得调用模型"))
        plan = generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress)
        self.assertEqual(generate_technical_plan_sections(self.requirement, invoke=model, fragments=progress), plan)
        model.assert_not_called()
        original = progress["body"]
        self.assertEqual(original, local_draft(self.requirement))
        self.assertNotIn("## 页面操作", original)
        self.assertTrue(original.endswith("## 页面依赖 other\n无\n"))
        self.assertEqual(WholePlanDraft(self.product, False).parse(original), plan)
        self.assertEqual([p["pageId"] for p in plan["pages"]], ["todos", "other"])
        for delta in ({"planning_adjustment_request": "新增服务端持久化"},
                      {"application_config": {"auth": {"enable": True}}},
                      {"application_config": {"authorization": {"enabled": True}}},
                      {"technical_plan_validation_feedback": "缺少接口表"},
                      {"legacy_technical_context": "已有业务数据"}):
            with self.subTest(delta=delta):
                self.assertFalse(local_draft({**self.requirement, **delta}))
        self.product["app"]["summary"] = "纯前端应用。"
        self.assertTrue(local_draft(self.requirement))
        self.product["pages"][1]["goal"] = "下载云端数据"
        self.assertFalse(local_draft(self.requirement))
        self.product["pages"][1]["goal"] = "仅本页展示静态数据"
        self.product["app"]["summary"] = "部分操作无需接口和数据库。"
        self.assertFalse(local_draft(self.requirement))

    def test_service_example_omits_entities_and_body_parameters(self):
        """服务端计算仍可调用接口，示例原文不含请求参数表或实体占位行。"""
        product = {"app": {"summary": "服务端换算，不保存记录。"}, "pages": [
            {"pageId": "converter", "actions": [{"actionId": "convert", "behavior": {"type": "business"}}]},
        ]}
        prompt = whole_prompt({"confirmed_product_plan": product})
        sample = prompt.split("【独立格式示例】")[1].split("\n", 1)[1].split("\n【示例结束】")[0]
        plan = WholePlanDraft(product, False).parse(sample)
        self.assertEqual(plan["entities"], [])
        self.assertNotIn("## 请求参数", sample)
        self.assertEqual(plan["api_contracts"][0]["endpoints"][0]["request_schema_ref"], "MeasureInput")

    def test_strict_bounds_are_explained_only_when_applicable(self):
        """数值单元格不能填写不含端点的文字，也不能从小数开区间推断业务精度。"""
        self.assertNotIn("均包含端点", whole_prompt(self.requirement))
        self.product["pages"][0]["goal"] = "提交金额必须严格大于 0，小于 100。"
        prompt = whole_prompt(self.requirement)
        self.assertIn("最小值、最大值只填数字", prompt)
        self.assertIn("不得臆造精度", prompt)
        self.assertIn("在字段说明和接口说明中写明严格条件", prompt)

    def test_chat_and_agent_expose_only_executable_markdown_operations(self):
        """检查最终发送给模型的声明，覆盖可提问修订、普通批次、整批重提与单项修复。"""
        session = TechnicalPlanRevisionSession({"markdown": DOCUMENT}, self.product, "修改", lambda _: [],
                                               failed_changeset=None)
        tools = [tool for tool in session.tools() if tool.name in {"submit_operations", "repair_operation"}]
        self.assertEqual(len(tools), 2)
        for schema in (MarkdownRevisionBatch, InteractiveRevisionBatch, *tools):
            params = convert_to_openai_tool(schema)["function"]["parameters"]
            choices = params["properties"]["operations"]["items"]["oneOf"]
            operations = {item["properties"]["op"]["const"]: item["properties"] for item in choices}
            self.assertEqual(set(operations), {"add", "remove", "replace"})
            for fields in operations.values():
                for name in ("value", "expectedBefore"):
                    if name in fields:
                        self.assertEqual(fields[name]["type"], "string")

    def test_markdown_input_does_not_restrict_shared_json_batches(self):
        """技术规划拒绝非文本和不支持的操作，其他 JSON 文档仍可按原协议使用。"""
        for op in (
            {"op": "add", "path": "/a", "value": None},
            {"op": "remove", "path": "/a", "expectedBefore": {"id": "a"}},
            {"op": "replace", "path": "/a", "expectedBefore": "a", "value": 1},
            {"op": "move", "from": "/a", "path": "/b", "expectedBefore": "a"},
            {"op": "test", "path": "/a", "value": "a"},
        ):
            data = {"schemaVersion": 1, "baseSha256": "a" * 64, "operations": [op]}
            RevisionOperationBatch.model_validate(data)
            for schema in (MarkdownRevisionBatch, InteractiveRevisionBatch):
                with self.subTest(operation=op["op"], schema=schema), self.assertRaises(ValidationError):
                    schema.model_validate(data)

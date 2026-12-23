"""验证技术规划原文与候选一致，自动纠错不改写其他已成立的业务内容。"""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import MarkdownRevisionBatch
from app.services.api_contracts import normalize_api_contracts
from app.services.project_plan import _technical_api_contracts
from app.workspace.technical_plan_documents import prepare_technical
from app.workspace.technical_plan_source import parse_source, preamble
from tests.technical_plan_repair_model import repair_model, replace
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response
from tests.test_technical_plan_whole import DOCUMENT


class TechnicalPlanPreservationTests(TestCase):
    """局部操作使用生产编辑器和整稿复验，模型响应由固定样例提供。"""

    def setUp(self):
        """复用含实体、请求约束、响应和页面绑定的待办原稿。"""
        actions = [{"actionId": key, "behavior": {"type": "business"}} for key in ("add", "finish")]
        self.requirement = {"confirmed_product_plan": {"pages": [{"pageId": "todos", "actions": actions}]}}
        self.original = preamble({}) + DOCUMENT

    def test_union_roots_round_trip_without_implicit_objects(self):
        """联合类型保持根语义、分支引用和说明，真正改变业务分支仍会被保存校验拒绝。"""
        for union in ("oneOf", "anyOf"):
            with self.subTest(union=union):
                source = self.original.replace("| TodoInput | title | string | 是 | 40 |", (
                    f"| TodoInput | — | {union}(Pickup, Courier) | 否 | |\n"
                    "| Pickup | storeId | string | 是 | 40 |\n"
                    "| Courier | address | string | 是 | 80 |"
                ))
                plan = parse_source(source)
                plan["api_contracts"] = _technical_api_contracts(plan["api_contracts"])
                schema = plan["api_contracts"][0]["schemas"]["TodoInput"]
                self.assertEqual(schema, {union: [{"$ref": "Pickup"}, {"$ref": "Courier"}]})
                self.assertEqual(prepare_technical(plan, source).plan, plan)
                schema[union].pop()
                with self.assertRaisesRegex(ValueError, "无法完整对应"):
                    prepare_technical(plan, source)

    def test_normalization_keeps_explicit_type_and_local_refs(self):
        """递归引用仍规范化，显式对象和空对象保留原规则，联合类型不会被强制改成对象。"""
        raw = {"Either": {"anyOf": [{"$ref": "#/schemas/Foo"}, {"type": "integer"}], "description": "任一值"},
               "Foo": {}, "Explicit": {"type": "object", "oneOf": [{"$ref": "Foo"}]}}
        untouched = deepcopy(raw)
        schemas = normalize_api_contracts([{"id": "sample", "schemas": raw}])[0]["schemas"]
        self.assertEqual(raw, untouched)
        self.assertEqual(schemas["Either"], {"anyOf": [{"$ref": "Foo"}, {"type": "integer"}], "description": "任一值"})
        self.assertEqual(schemas["Foo"], {"type": "object", "properties": {}, "required": []})
        self.assertEqual(schemas["Explicit"], {**schemas["Foo"], "oneOf": [{"$ref": "Foo"}]})

    def edit(self, text, *operations):
        """通过真实摘要和请求绑定逐项回放。"""
        doc = {"markdown": text}
        batch = MarkdownRevisionBatch.model_validate({
            "schemaVersion": 1, "baseSha256": application_planning_sha256(doc), "operations": list(operations),
        })
        return apply_markdown_edits(doc, batch.bind_request("修改字段"), request="修改字段")["markdown"]

    def test_delete_response_row_with_both_line_endings(self):
        """删除行文字、连换行删除或连同前一行定位都只移除目标行。"""
        target = "| TodoItem | createdAt | string | 否 | |"
        previous = "| TodoItem | completed | boolean | 否 | |"
        for newline in ("\n", "\r\n"):
            text = self.original.replace("\n", newline)
            for old, value in ((target, ""), (target + "\n", ""), (previous + "\n" + target, previous)):
                with self.subTest(newline=newline, old=old):
                    result = self.edit(text, replace("数据类型 todo", old, value))
                    self.assertEqual(result, text.replace(target + newline, ""))
                    plan = parse_source(result)
                    self.assertNotIn("createdAt", plan["api_contracts"][0]["schemas"]["TodoItem"]["properties"])
                    self.assertIn("created_at", [field["name"] for field in plan["entities"][0]["fields"]])

    def test_substrings_and_duplicate_rows_still_obey_exact_matching(self):
        """部分单元格不能吞掉相邻内容，重复行仍要模型提供上下文。"""
        row = "| finish | | todo.finish |"
        self.assertEqual(self.edit(self.original, replace("页面操作 todos", row, "")), self.original[:-len(row)])
        part = "| finish |"
        self.assertEqual(self.edit(self.original, replace("页面操作 todos", part, "")), self.original.replace(part, ""))
        with self.assertRaisesRegex(ValueError, "不唯一"):
            self.edit(self.original + "\n" + row, replace("页面操作 todos", row, ""))

    def test_automatic_repair_keeps_unrelated_rows_sections_and_line_endings(self):
        """Chat 和接管都只保留必填修复，撤回额外修改的字段、说明、约束和分页参数。"""
        broken = DOCUMENT.replace("text | 是", "text | 错").replace("\n", "\r\n")
        edits = [
            replace("实体字段 Todo", "text | 错", "text | 是"),
            replace("实体字段 Todo", "是否已经完成。", "另一个含义。"),
            replace("接口 todo", "保存新待办。", "改写说明。"),
            replace("数据类型 todo", "是 | 40", "是 | 60"),
            replace("请求参数 todo", "id | integer | 是 |", "id | integer | 是 |\n| todo.list | query | limit | integer | 否 |"),
        ]
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=edits),
            tool_response("finish_revision", checks=[{
                "requirement": "修复必填", "evidence_paths": ["/实体字段 Todo"],
            }]),
        ])
        for replies in (repair_model(edits), repair_model([], [], agent=agent)):
            progress = {}
            with replies:
                result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken),
                                                          fragments=progress)
            self.assertEqual(progress["body"], DOCUMENT.replace("\n", "\r\n"))
            self.assertEqual(result, parse_source(self.original))

    def test_missing_interface_cannot_replace_existing_response(self):
        """原接口表缺失也不允许把可读的列表对象改成数组或替换请求上限。"""
        table = DOCUMENT[DOCUMENT.index("## 接口 todo"):DOCUMENT.index("## 请求参数 todo")]
        broken = DOCUMENT.replace(table, "")
        add = {"op": "add", "path": "/接口 todo", "value": table.split("\n", 1)[1].strip()}
        rewrite = replace("数据类型 todo", "| TodoList | list |", "| TodoList | — |")
        with repair_model([add, rewrite]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken))
        self.assertEqual(result, parse_source(self.original))
        self.assertEqual(len(prompts), 1)
        self.assertIn("原有列表结构优先于新建列表的默认分页规则", prompts[0])

    def test_new_paginated_response_keeps_its_query_parameters(self):
        """修复无效列表引用时，新分页响应和对应的查询参数不能被拆成半份修改。"""
        broken = DOCUMENT.replace("| TodoList | 否", "| MissingList | 否")
        params = """| 接口 | 位置 | 参数 | 类型 | 必填 | 默认值 |
| --- | --- | --- | --- | --- | --- |
| todo.finish | path | id | integer | 是 | |
| todo.list | query | current | integer | 否 | 1 |
| todo.list | query | pageSize | integer | 否 | 20 |"""
        edits = [
            replace("接口 todo", "| MissingList | 否", "| PageResult | 否"),
            replace("请求参数 todo", DOCUMENT.split("## 请求参数 todo\n")[1].split("\n\n")[0], params),
            replace("数据类型 todo", "| TodoList | list | TodoItem[] | 否 | |",
                    "| PageResult | total | integer | 否 | |\n| PageResult | current | integer | 否 | |\n"
                    "| PageResult | pageSize | integer | 否 | |\n| PageResult | list | TodoItem[] | 否 | |"),
        ]
        with repair_model(edits):
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken))
        endpoint = result["api_contracts"][0]["endpoints"][0]
        self.assertEqual(endpoint["response_schema_ref"], "PageResult")
        self.assertEqual({p["name"]: p["schema"]["default"] for p in endpoint["parameters"]},
                         {"current": 1, "pageSize": 20})

    def test_compensating_schema_rename_cannot_hide_a_wrong_response_reference(self):
        """同时重命名响应引用和定义可以自洽，但原来正确的类型不应被改名。"""
        table = DOCUMENT[DOCUMENT.index("## 接口 todo"):DOCUMENT.index("## 请求参数 todo")]
        broken = DOCUMENT.replace(table, "")
        add = {"op": "add", "path": "/接口 todo", "value": table.split("\n", 1)[1].strip()}
        renamed = {**add, "value": add["value"].replace("TodoList", "AnotherList")}
        rewrite = replace("数据类型 todo", "| TodoList | list |", "| AnotherList | list |")
        with repair_model([renamed, rewrite], [add]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken))
        self.assertEqual(result, parse_source(self.original))
        self.assertIn("请沿用", prompts[1])
        self.assertIn("TodoList", prompts[1].split("本轮平台诊断：")[-1])

    def test_unrelated_mismatched_replacement_does_not_block_the_complete_fix(self):
        """修复占位标识时，额外夹带的无关错误定位不再导致整稿重复提交。"""
        broken = DOCUMENT.replace("| Todo | 待办 |", "| 无 | 待办 |")
        edits = [replace("实体", "| 无 | 待办 |", "| Todo | 待办 |"),
                 replace("数据类型 todo", "原表没有这个片段", "多余修改")]
        progress = {}
        with repair_model(edits) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken), fragments=progress)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(progress["body"], DOCUMENT)
        with self.assertRaisesRegex(ValueError, "旧原文不匹配"):
            self.edit(broken, *edits)

    def test_missing_interface_and_broken_nested_reference_are_both_repairable(self):
        """补表与修正原本已断开的类型引用可以同批完成。"""
        table = DOCUMENT[DOCUMENT.index("## 接口 todo"):DOCUMENT.index("## 请求参数 todo")]
        broken = DOCUMENT.replace(table, "").replace("TodoItem[]", "Missing[]")
        add = {"op": "add", "path": "/接口 todo", "value": table.split("\n", 1)[1].strip()}
        with repair_model([add, replace("数据类型 todo", "Missing[]", "TodoItem[]")]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=broken))
        self.assertEqual(len(prompts), 1)
        self.assertEqual(result, parse_source(self.original))

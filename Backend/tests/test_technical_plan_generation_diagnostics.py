"""首版整篇修复的独立诊断、业务保护、累积回放和失败隔离。"""

import json
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main.technical_plan_diagnostics import RepairInspection
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.workspace.technical_plan_source import parse_source, preamble
from tests.technical_plan_repair_model import repair_model, replace
from tests.test_technical_plan_whole import DOCUMENT


def feedback(prompt: str) -> str:
    """只检查本轮诊断，避免把模型提示中的示例当成已检测到的问题。"""
    return "\n".join(json.loads(prompt.split("本轮平台诊断：\n")[-1]))


class GenerationDiagnosticsTests(TestCase):
    """使用真实编译和修改回放，只替换外部模型。"""

    def setUp(self):
        """准备三个互相独立的字段、接口类型、页面动作错误。"""
        self.page = {"pageId": "todos", "actions": [
            {"actionId": aid, "behavior": {"type": "business"}} for aid in ("add", "finish")
        ]}
        self.product = {"pages": [self.page]}
        self.requirement = {"confirmed_product_plan": self.product}
        self.bad = DOCUMENT.replace("text | 是", "text | 非法").replace(
            "| TodoList | 否 |", "| Missing | 否 |").replace("| finish | |", "| wrong | |")
        self.field = replace("实体字段 Todo", "text | 非法", "text | 是")
        self.schema = replace("接口 todo", "| Missing | 否 |", "| TodoList | 否 |")
        self.action = replace("页面操作 todos", "| wrong | |", "| finish | |")
        self.drop = [replace("页面操作 todos", "| add | | todo.add |\n", ""),
                     replace("页面依赖 todos", "| todo.add | 否 | 保存待办 | 新增时 |\n", "")]

    def test_one_call_receives_all_independent_errors(self):
        """缺失章节不能让其他行被跳过，也不能误报每个下游接口都不存在。"""
        bad = self.bad.replace("## 接口 todo", "## 接口目录 todo")
        section = bad[bad.index("## 接口目录 todo"):bad.index("## 请求参数 todo")].strip()
        edits = [self.field, {"op": "remove", "path": "/接口目录 todo", "expectedBefore": section},
                 {"op": "add", "path": "/接口 todo", "value": section.split("\n", 1)[1].replace("Missing", "TodoList")},
                 self.action]
        events = []
        with repair_model(edits) as prompts, patch(
            "app.services.technical_planning_output.get_stream_writer", return_value=events.append,
        ):
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=bad))
        report = feedback(prompts[0])
        self.assertEqual(next(event["detail"] for event in events if "detail" in event), report)
        for item in ("第 10 行", "缺少「接口 todo」", "接口目录 todo", "操作=wrong"):
            self.assertIn(item, report)
        self.assertNotIn("不存在的 Endpoint", report)
        self.assertEqual(result, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_incremental_chat_keeps_only_corrected_content(self):
        """三次各改一处，后一轮只看剩余诊断，最终整批从原稿回放并保留换行。"""
        progress = {}
        body = self.bad.replace("\n", "\r\n")
        with repair_model([self.field], [self.schema], [self.action]) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=body), fragments=progress)
        self.assertEqual(progress["body"], DOCUMENT.replace("\n", "\r\n"))
        self.assertIn("必填 必须", feedback(prompts[0]))
        self.assertIn("Missing", feedback(prompts[0]))
        self.assertIn("操作=wrong", feedback(prompts[0]))
        self.assertNotIn("text | 非法", prompts[1])
        self.assertNotIn("Missing", feedback(prompts[2]))
        self.assertIn("操作=wrong", feedback(prompts[2]))

    def test_unparseable_field_does_not_allow_binding_loss(self):
        """整稿编译失败也不能靠同时删除页面依赖及原业务绑定通过。"""
        bad = DOCUMENT.replace("text | 是", "text | 非法")
        with repair_model([self.field, *self.drop], [self.field]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=bad))
        self.assertIn("不能删除其实现", feedback(prompts[1]))
        self.assertIn(bad, prompts[1])
        self.assertEqual(result, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_broken_action_row_does_not_hide_another_step(self):
        """同表坏行不参与证据，仍保护可读的已确认组合步骤，正式编译继续拒绝坏行。"""
        self.page["actions"][0]["behavior"] = {
            "type": "sequence", "steps": [{"stepId": "save", "type": "business"}],
        }
        source = DOCUMENT.replace("| add | |", "| add | save |")
        bad = source.replace("| finish | |", "| finish | | 多列 |")
        with self.assertRaisesRegex(ValueError, "列数"):
            parse_source(bad, prefix=preamble({}))
        fix = replace("页面操作 todos", "| finish | | 多列 |", "| finish | |")
        drop = replace("页面操作 todos", "| add | save | todo.add |\n", "")
        with repair_model([fix, drop, self.drop[1]], [fix]) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=bad))
        self.assertIn("不能丢失已有后端业务步骤", feedback(prompts[1]))
        self.assertIn("save", feedback(prompts[1]))

    def test_new_error_and_bad_edit_do_not_displace_progress(self):
        """坏操作、引入新问题的修改不能覆盖已验证的进展。"""
        for bad in [replace("接口 todo", "找不到此原文", "替换"),
                    replace("接口 todo", "Missing", "AnotherMissing")]:
            with self.subTest(bad=bad), repair_model([self.field], [bad], [self.schema, self.action]) as prompts:
                progress = {}
                generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=self.bad), fragments=progress)
                self.assertIn(self.bad.replace("text | 非法", "text | 是"), prompts[2])
                self.assertEqual(progress["body"], DOCUMENT)

    def test_agent_gets_full_replay_and_retry_gets_original(self):
        """纠错接管时已有修改可从原稿独立回放，修复耗尽后工作副本不跨重试。"""
        progress = {}
        with repair_model([self.field], [self.schema], ValueError("回复损坏")), patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
            side_effect=ValueError("模拟终止"),
        ) as agent, self.assertRaisesRegex(PlanningFragmentFailed, "模拟终止"):
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=self.bad), fragments=progress)
        baseline, request = agent.call_args.args[1:3]
        changes = agent.call_args.kwargs["failed_changeset"]
        patched = apply_markdown_edits(baseline, changes, request=request)
        self.assertEqual(patched["markdown"], DOCUMENT.replace("| finish | |", "| wrong | |"))
        self.assertEqual(progress["pending"], {"key": "whole", "original": self.bad, "text": self.bad})
        with repair_model([self.field, self.schema, self.action]) as prompts:
            generate_technical_plan_sections(self.requirement, invoke=Mock(side_effect=AssertionError), fragments=progress)
        self.assertIn(self.bad, prompts[0])

    def test_broken_directory_never_creates_a_placeholder_entity(self):
        """定位错误标识和多处独立坏行，避免给无效占位行补造字段表。"""
        bad = DOCUMENT.replace("| Todo | 待办 |", "| 无 | 待办 |").replace(
            "| todo.list | 是 |", "| todo.list | 错 |").replace("| todo.add | 否 |", "| todo.add | 错 |")
        scan = RepairInspection(bad, self.product)
        self.assertTrue(any("占位符" in error for error in scan.errors))
        self.assertEqual(sum("首屏加载 必须" in error for error in scan.errors), 2)
        self.assertNotIn("实体字段 无", str(scan.diagnostics(["缺少「实体字段 无」表格。"])))
        self.assertNotIn("未知实体", str(scan.errors))

    def test_placeholder_without_backend_is_repaired_as_empty_directory(self):
        """没有接口绑定的业务动作保留为本地实现，错误占位行需要明确修正。"""
        table = "| 标识 | 名称 | 说明 |\n| --- | --- | --- |\n| 无 | 无 | 无 |"
        bad = f"## 实体\n{table}\n\n## 接口分组\n无\n\n## 页面依赖 todos\n无"
        with repair_model([replace("实体", table, "无")]) as prompts:
            plan = generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=bad))
        self.assertIn("占位符", feedback(prompts[0]))
        self.assertNotIn("实体字段 无", feedback(prompts[0]))
        self.assertEqual(plan["api_contracts"], [])
        self.assertEqual(plan["entities"], [])
        self.assertEqual(plan["pages"][0]["references"]["action_implementations"], [])

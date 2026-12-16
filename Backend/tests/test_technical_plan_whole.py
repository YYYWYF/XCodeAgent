"""首版整份 Markdown 生成、截断恢复与原确认边界。"""

import json
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.graph.nodes.planning import _generate_valid_technical_plan, _technical_planning_requirement_spec
from app.services.page_implementation_contract import _artifact_hash
from app.domain.application_planning_recovery import application_planning_sha256
from app.graph.nodes.application_technical_planning import (
    technical_planning_generate, technical_planning_commit, technical_planning_confirm,
)
from app.graph.nodes.technical_plan_edit import save_technical_edit
from app.workspace.prd_documents import prepare_prd, persist_prd
from app.workspace.technical_plan_documents import prepare_technical, read_technical
from app.workspace.technical_plan_projection import business
from app.workspace.technical_plan_source import parse_source
from tests.test_merged_prd import setup_workspace
from tests.test_technical_plan_catalog_parts import CatalogModel
from tests.test_technical_plan_modular_generation import modular_fixture
from tests.technical_plan_repair_model import repair_model, replace


TODO_PRD = """# 产品概述
保存个人待办，刷新后保留记录。
# 业务参与者
- `user` 用户：管理待办
# 功能需求
## 模块 `todo` 待办
### 功能 `manage` 管理待办
按创建时间倒序显示待办，新增并标记完成。
验收项
- `title_length` 标题必填且最多 40 个字符。
- `saved` 刷新后仍能看到已完成的待办。
# 页面规划
## 页面 `todos` 待办列表
展示服务器保存的所有待办，按创建时间倒序。
### 功能 `manage` 管理待办
- 信息 `rows` 待办列表，显示标题、创建时间和完成状态
- 业务操作 `add` 输入标题并保存新待办，成功后刷新列表
- 业务操作 `finish` 标记指定待办完成并保存，成功后刷新列表
# 权限要求
无
# 业务流程
新增待办，完成后刷新页面。
# 跨页验收
无"""

DOCUMENT = """## 实体
| 标识 | 名称 | 说明 |
| --- | --- | --- |
| Todo | 待办 | 保存个人待办。 |

## 实体字段 Todo
| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| id | 记录ID（唯一标识） | number | 是 | | 整数记录编号。 |
| title | 标题 | text | 是 | | 待办标题。 |
| completed | 完成状态 | boolean | 是 | | 是否已经完成。 |
| created_at | 创建时间 | datetime | 是 | | 记录创建时间。 |

## 接口分组
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
| todo | 待办 | /api/todos | Todo | 否 |

## 接口 todo
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| todo.list | 查询待办 | GET | /api/todos | | TodoList | 否 | | 按创建时间倒序读取待办。 |
| todo.add | 新增待办 | POST | /api/todos | TodoInput | OperationResult | 否 | | 保存新待办。 |
| todo.finish | 标记完成 | PUT | /api/todos/{id}/finish | | OperationResult | 否 | | 标记指定待办完成。 |

## 请求参数 todo
| 接口 | 位置 | 参数 | 类型 | 必填 |
| --- | --- | --- | --- | --- |
| todo.finish | path | id | integer | 是 |

## 数据类型 todo
| 所属对象 | 字段 | 类型 | 必填 | 最大长度 |
| --- | --- | --- | --- | --- |
| TodoList | list | TodoItem[] | 否 | |
| TodoItem | id | integer | 否 | |
| TodoItem | title | string | 否 | |
| TodoItem | completed | boolean | 否 | |
| TodoItem | createdAt | string | 否 | |
| TodoInput | title | string | 是 | 40 |
| OperationResult | success | boolean | 否 | |

## 页面依赖 todos
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
| todo.list | 是 | 查询待办 | 进入页面时；新增或完成后刷新 |
| todo.add | 否 | 保存待办 | 新增时 |
| todo.finish | 否 | 标记完成 | 点击完成时 |

## 页面操作 todos
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
| add | | todo.add |
| finish | | todo.finish |"""


class WholeTechnicalPlanTests(TestCase):
    """用正式需求编译器和技术规划校验器验证整份输出。"""

    def setUp(self):
        """准备包含非 ASCII 路径的隔离应用。"""
        tmp = TemporaryDirectory(prefix="规划 测试 ")
        self.addCleanup(tmp.cleanup)
        self.root = setup_workspace(tmp.name)
        self.bundle = bundle = prepare_prd(self.root, TODO_PRD, confirmed=True)
        ui = {"schema_version": "ui-manifest.v3", "pages": [], "confirmation_status": "confirmed",
              "product_plan_sha256": _artifact_hash(bundle.plan)}
        self.state = dict(workspace=tmp.name, workflow_scope="application_planning", ui_designs=ui,
                          **bundle.fields(self.root))
        self.requirement = _technical_planning_requirement_spec(self.state, bundle.spec)
        self.product = bundle.plan

    def test_original_survives_user_agent_confirmation(self):
        """从首次生成到正式确认只写原文和索引，保留用户格式。"""
        persist_prd(self.root, self.bundle, promote=True)
        (self.root / "specs/ui-designs.json").write_text(json.dumps(self.state["ui_designs"]), encoding="utf-8")
        body = DOCUMENT.replace("查询待办 | GET", "查询待办    | GET").replace("\n", "\r\n")
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=body):
            self.state.update(technical_planning_generate(self.state))
        self.state.update(technical_planning_commit(self.state))
        draft = self.root / "drafts/plans/technical-plan.json"
        original = read_technical(draft)
        self.assertTrue(original.text.endswith(body))
        edited = original.text.replace("保存个人待办。", "只保存当前用户的待办。")
        self.state.update(save_technical_edit(self.state, edited, original.digest))
        with self.assertRaisesRegex(ValueError, "已更新"):
            save_technical_edit(self.state, original.text, original.digest)
        request = "将新增待办标题长度限制改为 50"
        self.state["application_planning_interaction"] = {"action": "revise", "request": request}
        old = "| TodoInput | title | string | 是 | 40 |"
        new = old.replace("40", "50")
        response = {"schemaVersion": 1, "baseSha256": application_planning_sha256({"markdown": edited}),
                    "intents": [{"id": "intent-1", "sourceText": request, "operations": [
                        {"op": "replace", "path": "/数据类型 todo", "expectedBefore": old, "value": new}]}]}
        with patch("app.agents.main.technical_plan_editor.create_chat_model", side_effect=AssertionError), patch(
            "app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=response,
        ) as chat:
            self.state.update(technical_planning_generate(self.state))
        chat.assert_called_once()
        self.assertEqual(chat.call_args.args[1], {"markdown": edited})
        self.assertEqual(self.state["technical_plan_repair_errors"], [])
        self.state.update(technical_planning_commit(self.state))
        revised = read_technical(draft)
        self.assertEqual(revised.text, edited.replace(old, new))
        self.assertEqual(revised.plan["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(revised.plan["api_contracts"][0]["schemas"]["TodoInput"]["properties"]["title"]["maxLength"], 50)
        self.assert_plan_files(draft, revised.plan)
        with patch("app.graph.nodes.application_technical_planning.confirm_application_planning_artifacts", return_value={}):
            self.state.update(technical_planning_confirm(self.state))
        formal = self.root / "plans/technical-plan.json"
        self.assertEqual(read_technical(formal).text, revised.text)
        self.assertEqual(read_technical(formal).plan["confirmation_status"], "confirmed")
        self.assertFalse(any(draft.parent.glob("technical-plan.*")))
        self.assert_plan_files(formal, {**revised.plan, "confirmation_status": "confirmed"})
        formal.with_suffix(".md").write_bytes(edited.encode("utf-8"))
        with self.assertRaisesRegex(ValueError, "不一致"):
            read_technical(formal)

    def assert_plan_files(self, path, plan):
        """检查文件集合，确认状态和上游版本直接存放在索引里。"""
        self.assertEqual({p.name for p in path.parent.glob("technical-plan.*")},
                         {"technical-plan.md", "technical-plan.json"})
        index = json.loads(path.read_bytes())
        self.assertNotIn("workflow", index)
        for key in ("confirmation_status", "product_plan_sha256", "ui_designs_sha256", "sourceConfigRevision"):
            self.assertEqual(index[key], plan[key])
        self.assertEqual(parse_source(path.with_suffix(".md").read_bytes().decode("utf-8")), business(plan))

    def test_missing_index_cannot_restore_confirmation(self):
        """孤立原文仍能解析业务内容，读取时不能凭空生成已确认的索引。"""
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT):
            self.state.update(technical_planning_generate(self.state))
        self.state.update(technical_planning_commit(self.state))
        with patch("app.graph.nodes.application_technical_planning.confirm_application_planning_artifacts", return_value={}):
            self.state.update(technical_planning_confirm(self.state))
        formal = self.root / "plans/technical-plan.json"
        before = read_technical(formal)
        formal.rename(formal.with_suffix(".moved"))
        self.assertEqual(parse_source(formal.with_suffix(".md").read_bytes().decode("utf-8")), business(before.plan))
        with self.assertRaisesRegex(ValueError, "缺失"):
            read_technical(formal)
        self.assertFalse(formal.exists())

    def test_one_call_validates_and_stops_at_draft(self):
        """运行主入口，核对业务约束、敏感配置隔离、声明复用和待确认边界。"""
        self.requirement["application_config"]["privateKey"] = "DO-NOT-EXPOSE"
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT) as model:
            plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None)
        self.assertEqual(errors, [])
        model.assert_called_once()
        prompt = model.call_args.args[0]
        self.assertIn("标题必填且最多 40 个字符", prompt)
        self.assertIn("不调用接口也不写行", prompt)
        self.assertIn("请求体字段只写入数据类型列表", prompt)
        self.assertIn("保存后刷新只在查询依赖的调用时机注明", prompt)
        self.assertIn('{"todos":[["add"],["finish"]]}', prompt)
        self.assertNotIn("save_flow", prompt)
        self.assertEqual([line for line in prompt.splitlines() if line.startswith("| save |")],
                         ["| save | | notes.create |"])
        self.assertNotIn("DO-NOT-EXPOSE", prompt)
        self.assertNotIn(str(self.root), prompt)
        self.assertEqual(plan["confirmation_status"], "pending_user_confirmation")
        self.assertFalse((self.root / "plans/technical-plan.json").exists())
        self.assertEqual(prepare_technical(plan).plan, plan)
        schemas = plan["api_contracts"][0]["schemas"]
        self.assertEqual(schemas["TodoInput"]["properties"]["title"]["maxLength"], 40)
        self.assertEqual(len(plan["pages"][0]["references"]["action_implementations"]), 2)

    def test_default_without_mode_starts_with_whole_plan(self):
        """直接调用生成器时无需指定模式，和应用首版入口共用整份生成。"""
        requirement = deepcopy(self.requirement)
        requirement.pop("technical_plan_generation_mode", None)
        model = Mock(return_value=DOCUMENT)
        plan = generate_technical_plan_sections(requirement, invoke=model)
        model.assert_called_once()
        self.assertTrue(model.call_args.args[0].startswith("生成阶段：whole_plan"))
        self.assertEqual(plan, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_whole_cache_tracks_feature_text_and_rejects_bad_sections(self):
        """同输入可恢复，功能原文变化失效；错误页、表格、授权与重复接口不能发布。"""
        model = Mock(return_value=DOCUMENT.replace("\n", "\r\n"))
        original = deepcopy(self.requirement)
        for _ in range(2):
            generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertEqual(original, self.requirement)
        self.requirement["features"][0]["description"] += "新的限制。"
        generate_technical_plan_sections(self.requirement, invoke=model)
        self.assertEqual(model.call_count, 2)
        for bad in (DOCUMENT.replace("页面操作 todos", "页面操作 other"),
                    DOCUMENT.replace("| finish |", "| missing |"),
                    DOCUMENT.replace("Todo | 否", "Todo | 是"),
                    DOCUMENT.replace("todo.finish", "todo.add"),
                    DOCUMENT.replace("todo.add | 否", "todo.add | 是"),
                    DOCUMENT.replace("TodoItem[]", "Unknown[]"),
                    DOCUMENT + "\n\n## 实体\n无", DOCUMENT + "\n\n## 未知\n无"):
            with self.assertRaises(ValueError):
                WholePlanDraft(self.product, False).parse(bad)

    def test_unparseable_parameter_can_be_repaired_in_endpoint_section(self):
        """参数行报错时可修正接口声明，完整业务需求可见，敏感配置不进入模型。"""
        original = DOCUMENT.replace("todo.finish | 标记完成", "todo.wrong | 标记完成")
        self.requirement["application_config"]["privateKey"] = "DO-NOT-EXPOSE"
        model = Mock(return_value=original)
        fragments = {}
        events = []
        with repair_model([replace("接口 todo", "todo.wrong", "todo.finish")]) as prompts, \
             patch("app.services.technical_planning_output.get_stream_writer", return_value=events.append):
            plan = generate_technical_plan_sections(self.requirement, invoke=model, fragments=fragments)
        self.assertEqual([event["step"] for event in events[::2]], ["generate", "validate", "repair", "validate"])
        self.assertEqual([event["id"] for event in events[::2]], [event["id"] for event in events[1::2]])
        self.assertEqual(len({event["id"] for event in events}), 4)
        self.assertEqual([event["status"] for event in events[1::2]], ["completed", "failed", "completed", "completed"])
        self.assertIn("请求参数身份无效", events[3]["detail"])
        self.assertEqual([event for event in events if "detail" in event], [events[3]])
        self.assertNotIn("expectedBefore", str(events))
        model.assert_called_once()
        self.assertEqual(len(prompts), 1)
        for content in (original, "请求参数身份无效", "todo.finish / path / id", "标题必填且最多 40 个字符"):
            self.assertIn(content, prompts[0])
        self.assertNotIn("DO-NOT-EXPOSE", prompts[0])
        self.assertEqual(fragments["body"], DOCUMENT)
        self.assertEqual(plan, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_repair_rejects_document_and_truncation_without_switching_to_segments(self):
        """修复回复必须是结构化操作，截断不得触发首版分段生成。"""
        original = DOCUMENT.replace("| finish |", "| missing |")
        model = Mock(return_value=original)
        with repair_model(DOCUMENT, PlanningOutputTruncated("length"),
                          [replace("页面操作 todos", "| missing |", "| finish |")]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(original in prompt for prompt in prompts))
        self.assertIn("length", prompts[-1])
        self.assertEqual(result, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_resume_reuses_original_after_failed_batch_and_agent(self):
        """每轮复用原稿，错误操作交接给纠错工具，续修不会基于被改坏的版本。"""
        original = DOCUMENT.replace("text | 是", "text | 非法").replace("| finish |", "| 错误 |")
        field = replace("实体字段 Todo", "text | 非法", "text | 是")
        action = replace("页面操作 todos", "| 错误 |", "| finish |")
        progress = {}
        with repair_model([field], [field], [field]) as prompts, patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
            side_effect=ValueError("纠错未完成"),
        ) as agent, self.assertRaisesRegex(PlanningFragmentFailed, "纠错未完成"):
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=original), fragments=progress)
        agent.assert_called_once()
        self.assertIn("操作或步骤", prompts[1])
        self.assertEqual(progress["pending"], {"key": "whole", "original": original, "text": original})
        self.assertNotIn("whole", progress["completed"])
        fragments = {}
        with repair_model([field, action]) as retry:
            generate_technical_plan_sections(self.requirement, invoke=Mock(side_effect=AssertionError), fragments=fragments)
        self.assertIn(original, retry[0])
        self.assertEqual(fragments["body"], DOCUMENT)

    def test_final_validation_provides_all_errors_and_rechecks(self):
        """最终校验提供所有诊断与全文，重验后仍等确认。"""
        from app.graph.nodes import planning
        validate = planning._project_plan_validation_errors
        target = next(line for line in DOCUMENT.splitlines() if line.startswith("| todo.add | 新增"))
        corrected = target.replace("保存新待办。", "保存新增的待办记录。")

        def check(plan, state):
            """只有原说明触发最终业务诊断。"""
            if plan["api_contracts"][0]["endpoints"][1]["summary"] == "保存新待办。":
                return ["Endpoint todo.add 说明不完整。", "缺少关联业务规则。"]
            return validate(plan, state)

        fragments = {}
        events = []
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT) as model, \
             repair_model([replace("接口 todo", target, corrected)]) as prompts, \
             patch("app.services.technical_planning_output.get_stream_writer", return_value=events.append), \
             patch("app.agents.main.planner.edit_technical_plan_with_agent") as editor, \
             patch.object(planning, "_project_plan_validation_errors", side_effect=check) as checks:
            plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None, generation_fragments=fragments)
        self.assertEqual(errors, [])
        self.assertEqual(checks.call_count, 2)
        self.assertEqual([event["step"] for event in events[-6::2]], ["validate", "repair", "validate"])
        self.assertEqual(events[-5]["detail"], "Endpoint todo.add 说明不完整。\n缺少关联业务规则。")
        self.assertEqual(events[-1]["status"], "completed")
        editor.assert_not_called()
        model.assert_called_once()
        for text in (DOCUMENT, "## 架构", "Endpoint todo.add 说明不完整。", "缺少关联业务规则。"):
            self.assertIn(text, prompts[0])
        self.assertTrue(fragments["source"].endswith(DOCUMENT.replace(target, corrected)))
        self.assertEqual(plan["confirmation_status"], "pending_user_confirmation")

    def test_final_failure_resumes_without_regenerating(self):
        """最终编译报错时也保留原稿，下次继续读完整原文修复。"""
        from app.agents.main import planner

        target = next(row for row in DOCUMENT.splitlines() if row.startswith("| todo.add | 新增"))
        replacement = target.replace("保存新待办。", "保存输入的待办标题。")
        create = planner.create_technical_plan

        def compile_candidate(requirement, *, agent_plan, datasource_type):
            """模拟在平台生成架构以前出现的可定位诊断。"""
            if agent_plan["api_contracts"][0]["endpoints"][1]["summary"] == "保存新待办。":
                raise ValueError("Endpoint todo.add 需要写明保存内容。")
            return create(requirement, agent_plan=agent_plan, datasource_type=datasource_type)

        with patch.object(planner, "create_technical_plan", side_effect=compile_candidate), \
             patch.object(planner, "edit_technical_plan_with_agent") as editor:
            with patch.object(planner, "_invoke_prompt_with_chat_model", return_value=DOCUMENT), \
                 repair_model(DOCUMENT, DOCUMENT), patch(
                     "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
                     side_effect=ValueError("纠错未完成"),
                 ):
                plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None)
            self.assertIsNone(plan)
            self.assertIn("技术规划修复未通过", errors[0])
            fragments = {}
            with patch.object(planner, "_invoke_prompt_with_chat_model", side_effect=AssertionError) as model, \
                 repair_model([replace("接口 todo", target, replacement)]) as prompts:
                plan, errors, _ = _generate_valid_technical_plan(
                    self.state, self.requirement, None, generation_fragments=fragments)
        self.assertEqual(errors, [])
        editor.assert_not_called()
        model.assert_not_called()
        self.assertIn(DOCUMENT, prompts[0])
        self.assertTrue(fragments["source"].endswith(DOCUMENT.replace(target, replacement)))
        self.assertEqual(prepare_technical(plan, fragments["source"]).plan, plan)

    def test_only_explicit_truncation_switches_to_segments_and_resumes(self):
        """截断后在原工作区恢复，不重发整篇，也不提交被截断的内容。"""
        requirement, catalog, contracts, pages = modular_fixture()
        requirement.update(technical_plan_generation_mode="whole",
                           technical_plan_generation_workspace=str(self.root.parent))
        model = Mock(side_effect=[PlanningOutputTruncated("length"), RuntimeError("断开")])
        with self.assertRaisesRegex(RuntimeError, "断开"):
            generate_technical_plan_sections(requirement, invoke=model)
        self.assertTrue(model.call_args_list[0].args[0].startswith("生成阶段：whole_plan"))
        self.assertTrue(model.call_args_list[1].args[0].startswith("生成阶段：catalog_registry"))
        resumed = CatalogModel(catalog, contracts, pages)
        plan = generate_technical_plan_sections(requirement, invoke=resumed)
        self.assertEqual(plan["api_contracts"], contracts)
        self.assertFalse(any("whole_plan" in prompt for prompt in resumed.calls))

    def test_conflicting_groups_repair_with_full_context(self):
        """跨分组冲突提供所有接口，允许只修改分组。"""
        group = "| todo | 待办 | /api/todos | Todo | 否 |"
        conflict = DOCUMENT.replace(group, group + "\n| other | 其他待办 | /api/todos | Todo | 否 |")
        conflict = conflict.replace("## 页面依赖 todos", """## 接口 other
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| other.get | 查询其他 | GET | /api/todos/get | | OtherResult | 否 | | 查询其他待办。 |

## 数据类型 other
| 所属对象 | 字段 | 类型 | 必填 |
| --- | --- | --- | --- |
| OtherResult | count | integer | 否 |

## 页面依赖 todos""").replace("| todo.list | 是", "| other.get | 是 | 其他 | 进入时 |\n| todo.list | 是")
        fixed = group + "\n| other | 其他待办 | /api/todos/get | Todo | 否 |"
        model = Mock(return_value=conflict)
        with repair_model([replace("接口分组", fixed.replace("/todos/get", "/todos"), fixed)]) as prompts:
            plan = generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertIn(conflict, prompts[0])
        self.assertEqual(plan["api_contracts"][1]["base_path"], "/api/todos/get")

    def test_invalid_output_stops_without_switching(self):
        """格式错误使用有限预算，网络异常立即停止，无后端页面显式保留空映射。"""
        model = Mock(return_value="## 实体\n无")
        with self.assertRaises(PlanningFragmentFailed):
            generate_technical_plan_sections(self.requirement, invoke=model)
        self.assertEqual(model.call_count, 1)
        self.assertTrue(all("whole_plan" in call.args[0] for call in model.call_args_list))
        self.requirement["planning_adjustment_request"] = "新输入"
        failed = Mock(side_effect=RuntimeError("断开"))
        with self.assertRaisesRegex(RuntimeError, "断开"):
            generate_technical_plan_sections(self.requirement, invoke=failed)
        failed.assert_called_once()
        static = "## 实体\n无\n\n## 接口分组\n无\n\n## 页面依赖 info\n无"
        result = WholePlanDraft({"pages": [{"pageId": "info", "actions": []}]}, False).parse(static)
        self.assertEqual(result["api_contracts"], [])
        self.assertEqual(result["pages"][0]["references"]["endpoint_dependencies"], [])

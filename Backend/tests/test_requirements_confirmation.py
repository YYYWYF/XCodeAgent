from __future__ import annotations

import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import ANY, patch

from app.graph.nodes.requirements import requirements as requirements_node
from app.services.requirement_spec import (
    SaveRequirementSpecDraftRequest,
    create_requirement_spec,
    save_requirement_spec_draft,
    validate_authorization_requirements,
    validate_requirement_spec_confirmation_readiness,
)
from app.workspace.spec_documents import render_requirement_spec_markdown
from app.workspace.prd_documents import PRD, PRODUCT, read_prd
from app.graph.nodes.product_planning import product_planning
from tests.test_merged_prd import MARKDOWN, TABLE, setup_workspace


class RequirementsConfirmationTests(unittest.TestCase):
    """联合需求草稿、原文保存和确认，模型在测试入口统一隔离。"""

    def setUp(self):
        """工作区具备当前配置，不读取用户工作区或调用真实服务。"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = folder.name
        self.root = setup_workspace(folder.name)
        gen = patch("app.graph.nodes.merged_prd.generate_prd")
        self.model = gen.start()
        self.addCleanup(gen.stop)

    def generate(self, text=MARKDOWN, state=None, action="", question=""):
        """明确区分普通输入、澄清回答和修订操作。"""
        interaction = {"action": action, "request":"确认家庭成员", "answers":{"role":"确认家庭成员"}} if action else {}
        base = {"workspace":self.workspace, "workflow_scope":"application_planning", "request":"记账需求",
                **(state or {}), "application_planning_interaction":interaction}
        self.model.return_value = (text, {"mode":"ask_user_question", "status":"requires_user_input",
                                        "questions":[{"id":"role","question":question}]} if question else {})
        return {**base, **requirements_node(base)}

    def ask(self, question, rounds=0):
        """给定澄清轮数，保留业务问题。"""
        return self.generate("", {"requirements_clarification_round":rounds}, "answer" if rounds else "", question)

    def invalid(self, text, action=""):
        """解析异常保留本次原稿，不能产生有效索引。"""
        with self.assertRaises(ValueError):
            self.generate(text, action=action)
        self.assertEqual((self.root / "drafts/specs/product.rejected.md").read_text(encoding="utf-8"), text)
        self.assertFalse((self.root / "drafts" / PRODUCT).exists())

    def save(self, text):
        """按当前稿件指纹提交业务原文。"""
        return save_requirement_spec_draft(SaveRequirementSpecDraftRequest(action="save",
            workspaceRoot=self.workspace, spec={"markdown":text,
            "sourceSha256":read_prd(self.root / "drafts").spec["sourceSha256"]}))

    def confirm(self, state, request="确认"):
        """只经联合节点确认。"""
        return {**state, **product_planning({**state,"application_planning_interaction":
                                             {"action":"confirm","request":request}})}

    def test_requirement_pages_normalize_ids_to_unique_lower_snake_case(self) -> None:
        """模型给出的 camelCase、连字符页面 ID 必须在进入 ProductPlan 前收敛。"""

        spec = create_requirement_spec(
            "创建页面 ID 规范化应用",
            agent_spec={
                "pages": [
                    {
                        "pageId": "OrderList",
                        "name": "订单列表",
                        "path": "/orders",
                        "module_id": "orders",
                        "description": "查看订单。",
                    },
                    {
                        "pageId": "order-list",
                        "name": "订单导出",
                        "path": "/orders/export",
                        "module_id": "orders",
                        "description": "导出订单。",
                    },
                ]
            },
            authoritative_agent_spec=True,
        )

        self.assertEqual(
            [page["pageId"] for page in spec["pages"]],
            ["order_list", "order_list_2"],
        )
        self.assertEqual(validate_requirement_spec_confirmation_readiness(spec), [])

    def test_requirement_confirmation_rejects_edited_invalid_page_id(self) -> None:
        """Markdown 编辑绕过生成归一化时，也不得把非法页面 ID 交给 ProductPlan。"""

        spec = create_requirement_spec("创建库存管理系统")
        spec["pages"][0]["pageId"] = "inventory-list"

        errors = validate_requirement_spec_confirmation_readiness(spec)

        self.assertIn("页面清单第 1 项的 pageId 必须为 lower_snake_case", errors)

    def test_authorization_candidates_are_normalized_and_rendered(self) -> None:
        """权限候选保留业务语义并在 Markdown 中展示第一阶段边界。"""

        spec = create_requirement_spec(
            "创建库存管理系统\n涉及权限控制：是\n启用运行态权限管理页面：是",
            agent_spec={
                "app_info": {"name": "库存应用", "summary": "管理库存。"},
                "feature_modules": [],
                "user_roles": [
                    {
                        "id": "warehouse_staff",
                        "name": "库管员",
                        "description": "处理库存。",
                        "isSystemRole": True,
                        "isInitialAdminRole": True,
                    }
                ],
                "pages": [
                    {
                        "pageId": "inventory_list",
                        "name": "库存列表",
                        "path": "/inventory",
                        "module_id": "inventory",
                        "description": "查看库存。",
                    }
                ],
                "entities": [
                    {
                        "id": "Inventory",
                        "name": "库存",
                        "description": "库存对象。",
                        "fields": [],
                    }
                ],
                "business_flows": [],
                "authorization_requirements": {
                    "enabled": True,
                    "initialAdminRoleId": "warehouse_staff",
                    "restrictedPages": [
                        {
                            "ruleId": "inventory_page_rule",
                            "targetPageId": "inventory_list",
                            "name": "库存列表",
                            "description": "仅授权成员可访问库存。",
                            "rationale": "库存信息属于内部业务数据。",
                            "sourceRefs": ["业务描述"],
                            "defaultGrantedRoleIds": ["warehouse_staff"],
                        }
                    ],
                    "restrictedOperations": [
                        {
                            "ruleId": "inventory_adjust_rule",
                            "operationId": "inventory_adjust",
                            "pageId": "inventory_list",
                            "name": "调整库存",
                            "description": "允许调整库存数量。",
                            "rationale": "调整会改变库存结果。",
                            "sourceRefs": ["业务描述"],
                            "defaultGrantedRoleIds": ["warehouse_staff"],
                        }
                    ],
                },
            },
        )

        authorization = spec["authorization_requirements"]
        self.assertNotIn("enabled", authorization)
        self.assertNotIn("unauthorizedBehavior", authorization)
        self.assertEqual(authorization["restrictedPages"][0]["name"], "库存列表")
        self.assertEqual(authorization["restrictedPages"][0]["targetPageId"], "inventory_list")
        self.assertEqual(authorization["restrictedOperations"][0]["name"], "调整库存")
        self.assertNotIn("operationId", authorization["restrictedOperations"][0])
        self.assertNotIn("pageId", authorization["restrictedOperations"][0])
        self.assertNotIn("permissions", spec["user_roles"][0])
        self.assertEqual(validate_authorization_requirements(spec), [])
        markdown = render_requirement_spec_markdown(spec)
        self.assertIn("## 权限需求", markdown)
        self.assertIn("/roles", markdown)
        self.assertIn("第一阶段不实现数据范围授权", markdown)

    def test_authorization_validation_requires_page_binding(self) -> None:
        """需求阶段的受控页面必须绑定已确认页面，避免 ProductPlan 按名称猜测。"""

        spec = create_requirement_spec(
            "涉及权限控制：是",
            agent_spec={
                "user_roles": [
                    {
                        "id": "personnel_manager",
                        "name": "人员管理员",
                        "description": "管理人员信息。",
                        "isSystemRole": True,
                        "isInitialAdminRole": True,
                    }
                ],
                "authorization_requirements": {
                    "enabled": True,
                    "initialAdminRoleId": "personnel_manager",
                    "restrictedPages": [
                        {
                            "name": "人员列表",
                            "description": "只有获得授权的成员才能查看人员信息。",
                            "targetPageId": "not_generated_yet",
                            "sourceRefs": ["用户提及人员列表权限"],
                            "defaultGrantedRoleIds": ["personnel_manager"],
                        }
                    ],
                    "restrictedOperations": [
                        {
                            "name": "保存",
                            "description": "保存业务对象。",
                            "sourceRefs": ["用户提及保存权限"],
                            "defaultGrantedRoleIds": ["personnel_manager"],
                        },
                        {
                            "name": "再次保存",
                            "description": "再次保存业务对象。",
                            "sourceRefs": ["用户提及再次保存权限"],
                            "defaultGrantedRoleIds": ["personnel_manager"],
                        },
                    ],
                }
            },
        )

        errors = validate_authorization_requirements(spec)
        self.assertTrue(any("targetPageId 必须引用 pages" in error for error in errors))

    def test_authorization_validation_rejects_incomplete_business_candidate(self) -> None:
        """缺少业务语义时仍需澄清，页面绑定仅适用于受控页面规则。"""

        spec = create_requirement_spec(
            "涉及权限控制：是",
            agent_spec={
                "pages": [
                    {
                        "pageId": "people_list",
                        "name": "人员列表",
                        "path": "/people",
                        "module_id": "people",
                        "description": "查看人员信息。",
                    }
                ],
                "authorization_requirements": {
                    "enabled": True,
                    "restrictedOperations": [{"description": "需要限制某个操作。"}],
                }
            },
        )

        errors = validate_authorization_requirements(spec)
        self.assertTrue(any("受控操作缺少业务操作名称" in error for error in errors))
        self.assertFalse(any("数据范围" in error for error in errors))

    def test_data_authorization_requirement_blocks_confirmation(self):
        """权限表只支持页面和操作，无法表达的数据范围不得被吞掉。"""
        self.invalid(MARKDOWN.replace("无", TABLE.replace("功能操作", "数据权限")))

    def test_unsupported_scope_cannot_be_cleared_by_answer(self):
        """回答中含确认二字也不能跳过不支持的数据权限。"""
        self.invalid(MARKDOWN.replace("无", "仅可查看自己的记录"), action="answer")

    def test_authorization_without_explicit_candidates_waits_for_confirmation(self):
        """开启授权但无受控对象时不凭空创建默认授权。"""
        setup_workspace(self.workspace, authorized=True)
        pending = self.generate()
        self.assertEqual(pending["requirement_spec"]["authorization_requirements"]["restrictedOperations"], [])
        self.assertFalse(pending["requirements_confirmed"])

    def test_initial_admin_and_default_grants_have_separate_sources(self):
        """管理员来自配置，业务授权来自原文。"""
        setup_workspace(self.workspace, authorized=True)
        pending = self.generate(MARKDOWN.replace("无", TABLE))
        rules = pending["requirement_spec"]["authorization_requirements"]
        self.assertEqual(rules["restrictedOperations"][0]["defaultGrantedRoleIds"], ["member"])
        self.assertNotIn("admin", [r["id"] for r in pending["requirement_spec"]["user_roles"]])
        self.assertTrue(self.confirm(pending)["requirements_confirmed"])

    def test_invalid_initial_admin_blocks_confirmation(self):
        """管理员配置损坏时阻止确认并保留联合草稿。"""
        pending = self.generate()
        (self.root / "application.json").write_text('{"schemaVersion":6}', encoding="utf-8")
        result = self.confirm(pending)
        self.assertTrue(result["clarification"]["errors"])
        self.assertFalse((self.root / PRD).exists())

    def test_operation_binding_must_be_unique(self):
        """多个动作候选必须指向明确操作。"""
        result = self.generate(MARKDOWN.replace("无", TABLE.replace(" → `save`", "")))
        self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
        self.assertFalse((self.root / "drafts" / PRODUCT).exists())

    def test_incomplete_authorization_candidates_block_draft(self):
        """拒绝错误默认角色及缺列的权限表。"""
        result = self.generate(MARKDOWN.replace("无", TABLE.replace("`member`", "`unknown`")))
        self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
        self.assertFalse((self.root / "drafts" / PRODUCT).exists())
        self.invalid(MARKDOWN.replace("无", TABLE.replace("| `member` |", "|")))

    def test_model_identified_authorization_ambiguity_stays_in_clarification(self):
        """角色不明确时保留业务问题，不能直接进入联合确认。"""
        result = self.ask("允许什么角色记账？")
        self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
        self.assertFalse((self.root / "drafts" / PRD).exists())

    def test_historical_authorization_switch_does_not_override_current_business_candidates(self) -> None:
        """历史请求中的关闭表述不能覆盖本轮模型确认的权限业务候选。"""

        spec = create_requirement_spec(
            "涉及权限控制：否",
            agent_spec={
                "authorization_requirements": {
                    "enabled": True,
                    "dataRules": [
                        {
                            "ruleId": "scope",
                            "dataRuleId": "all",
                            "entityId": "User",
                            "scope": "all",
                            "ruleDescription": "全部数据。",
                        }
                    ],
                }
            },
        )

        authorization = spec["authorization_requirements"]
        self.assertNotIn("enabled", authorization)
        self.assertNotIn("dataRules", authorization)
        self.assertNotIn("login_page", [page["pageId"] for page in spec["pages"]])

    def test_requirement_spec_does_not_accept_runtime_management_page_switch(self) -> None:
        """RequirementSpec 不再保存运行态权限管理页面开关。"""

        spec = create_requirement_spec(
            "涉及权限控制：是",
            agent_spec={
                "authorization_requirements": {
                    "enabled": True,
                    "dataRules": [
                        {
                            "ruleId": "scope",
                            "dataRuleId": "all",
                            "entityId": "User",
                            "scope": "all",
                            "ruleDescription": "所有登录成员可以查看全部数据。",
                        }
                    ],
                }
            },
        )

        self.assertNotIn("enabled", spec["authorization_requirements"])
        self.assertNotIn("runtimeManagementPageEnabled", spec["authorization_requirements"])

    def test_permission_draft_save_rejects_unclosed_editor_changes(self):
        """手工保存不闭合的权限表不会破坏草稿。"""
        self.generate()
        with self.assertRaises(ValueError):
            self.save(MARKDOWN.replace("无", TABLE.replace("`member`", "`unknown`")))
        self.assertEqual(read_prd(self.root / "drafts").text, MARKDOWN)

    def test_default_acceptance_criteria_exclude_devagentstudio_workflow(self) -> None:
        """默认产品验收只能描述应用结果，不能泄漏生成器交付门禁。"""

        spec = create_requirement_spec("创建一个库存管理系统")
        combined = "\n".join(spec["acceptance_criteria"])

        for forbidden in ("本地预览地址", "前端运行错误", "集成测试", "质量门禁", "用户验收"):
            self.assertNotIn(forbidden, combined)
        self.assertIn("主要业务流程", combined)

    def test_model_workflow_acceptance_is_removed(self) -> None:
        """模型混入工作流门禁时只保留生成应用本身的产品标准。"""

        spec = create_requirement_spec(
            "创建一个库存管理系统",
            agent_spec={
                "acceptance_criteria": [
                    "集成测试和质量门禁通过后才进入用户验收。",
                    "仓库管理员可以完成库存查询和调整。",
                ]
            },
        )

        self.assertEqual(
            spec["acceptance_criteria"],
            ["仓库管理员可以完成库存查询和调整。"],
        )

    def test_authoritative_markdown_sync_can_remove_generated_items(self) -> None:
        spec = create_requirement_spec(
            "创建一个库存管理系统",
            agent_spec={"pages": [], "acceptance_criteria": []},
            authoritative_agent_spec=True,
        )

        self.assertEqual(spec["pages"], [])
        self.assertEqual(spec["acceptance_criteria"], [])

    def test_model_requirement_spec_replaces_default_roles_and_pages(self) -> None:
        spec = create_requirement_spec(
            "只需要一个人员列表页、一个普通用户角色，不需要登录",
            agent_spec={
                "app_info": {"name": "人员管理应用", "target": "管理人员信息"},
                "user_roles": [{"id": "user", "name": "普通用户", "description": "使用系统"}],
                "feature_modules": [{"id": "people", "name": "人员管理", "description": "人员列表", "priority": "must"}],
                "pages": [{"pageId": "people_list", "name": "人员列表", "path": "/", "module_id": "people", "description": "唯一页面"}],
                "entities": [
                    {
                        "id": "Person",
                        "name": "人员",
                        "description": "人员信息",
                        "fields": [{"label": "姓名", "description": "人员姓名。"}],
                    }
                ],
                "business_flows": [{"id": "browse_people", "name": "浏览人员", "steps": ["打开列表"]}],
                "acceptance_criteria": ["列表可以展示人员信息"],
            },
        )

        self.assertEqual([role["id"] for role in spec["user_roles"]], ["user"])
        self.assertEqual([page["pageId"] for page in spec["pages"]], ["people_list"])
        self.assertNotIn("login_page", [page["pageId"] for page in spec["pages"]])
        self.assertNotIn("assumptions", spec)

    def test_revision_keeps_formal_document_until_confirmation(self):
        """修订只改草稿且携带上次原稿。"""
        first = self.confirm(self.generate())
        revised = self.generate(MARKDOWN.replace("大于 0", "大于 10"), first, "revise")
        self.assertEqual(self.model.call_args.args[1], MARKDOWN)
        self.assertEqual(read_prd(self.root).text, MARKDOWN)
        self.assertFalse(revised["requirements_confirmed"])

    def test_empty_business_structure_cannot_enter_requirement_confirmation(self):
        """空稿与空模块不得产生成功清单。"""
        self.invalid("")
        self.invalid(MARKDOWN.replace("## 模块", "## 模块 `empty` 空模块\n## 模块"))

    def test_clear_requirement_waits_for_joint_confirmation(self):
        """需求明确时只有一次生成，两份索引都只是草稿。"""
        result = self.generate()
        self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(result["product_plan"]["confirmation_status"], "pending_user_confirmation")
        self.model.assert_called_once()

    def test_clarification_is_not_confirmation(self):
        """澄清不能冒充正式产物或确认动作。"""
        result = self.ask("请补充业务规则")
        self.assertFalse(result["requirements_confirmed"])
        self.assertFalse((self.root / PRODUCT).exists())

    def test_substantive_ask_user_question_still_blocks_for_answer(self):
        """业务问题原文必须保留。"""
        result = self.ask("哪些角色可新增账单？")
        self.assertEqual(result["clarification"]["questions"][0]["question"], "哪些角色可新增账单？")

    def test_menu_type_comes_from_static_application_config(self):
        """模型不填写路由，配置决定前缀。"""
        result = self.generate()
        self.assertTrue(result["requirement_spec"]["app_info"]["menu_enabled"])
        self.assertEqual(result["product_plan"]["pages"][0]["path"], "/page/list-page")

    def test_confirmed_requirement_spec_continues_to_planning(self):
        """两个正式视图需要一起读回。"""
        confirmed = self.confirm(self.generate())
        self.assertTrue(confirmed["requirements_confirmed"])
        self.assertEqual(read_prd(self.root).plan, confirmed["product_plan"])

    def test_application_planning_revise_does_not_follow_confirmation_word(self):
        """修订指令中有确认字样仍返回草稿。"""
        result = self.generate(MARKDOWN, self.generate(), "revise")
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(self.model.call_count, 2)

    def test_pending_revision_uses_pre_revision_draft_for_badges(self):
        """前一稿作为变更比较基线。"""
        first = self.generate()
        second = self.generate(MARKDOWN.replace("账单列表","当月账单"), first, "revise")
        self.assertEqual(second["requirement_spec_baseline"], first["requirement_spec"])
        self.assertEqual(second["requirement_spec_diff"]["pages"][0]["_change_status"], "modified")

    def test_application_planning_confirm_does_not_need_confirmation_word(self):
        """确认动作优先于正文。"""
        self.assertTrue(self.confirm(self.generate(), request="")["requirements_confirmed"])

    def test_pending_resume_does_not_call_model(self):
        """恢复待审核草稿不再调用模型。"""
        first = self.generate()
        result = self.generate(state=first)
        self.assertEqual(result["requirement_spec"], first["requirement_spec"])
        self.model.assert_called_once()

    def test_confirmed_requirement_spec_with_revision_cursor_does_not_exit_early(self):
        """正式修订按指令生成新原稿。"""
        first = self.confirm(self.generate())
        self.generate(state={**first,"design_change_generation_target":"requirements"})
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.model.call_args.args[1], MARKDOWN)

    def test_pending_requirement_spec_with_design_revision_cursor_is_regenerated(self):
        """待确认稿也可以作为修订基线。"""
        first = self.generate()
        self.generate(state={**first, "design_change_generation_target":"requirements"})
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.model.call_args.args[1], MARKDOWN)

    def test_application_planning_recovery_text_cannot_confirm_requirement(self):
        """普通恢复不把请求文本作为授权。"""
        pending = self.generate()
        review = product_planning({**pending,"request":"确认需求"})
        self.assertFalse(review["requirements_confirmed"])

    def test_confirmation_feedback_does_not_persist(self):
        """反馈不写入正式索引。"""
        self.confirm({**self.generate(), "requirement_spec_feedback":"旧反馈"})
        self.assertNotIn("旧反馈",(self.root / PRODUCT).read_text(encoding="utf-8"))

    def test_stale_feedback_does_not_trigger_revision_when_current_answer_confirms(self):
        """旧意见不能消耗额外模型调用。"""
        confirmed = self.confirm({**self.generate(), "requirement_spec_feedback":"修改"})
        self.assertTrue(confirmed["requirements_confirmed"])
        self.model.assert_called_once()

    def test_source_editor_changes_are_reviewed_before_confirmation(self):
        """保存后带新指纹确认，正式文件包含新原文和验收项。"""
        first = self.generate()
        updated = self.save(MARKDOWN.replace("大于 0","大于 5"))
        self.confirm({**first, "edited_requirement_spec":{"sourceSha256":updated["requirementSpec"]["sourceSha256"]}})
        self.assertIn("大于 5",read_prd(self.root).index["features"][0]["acceptance"][0]["text"])

    def test_source_editor_can_save_markdown_without_confirming(self):
        """Markdown 保存后保持待确认状态。"""
        self.generate()
        updated = self.save(MARKDOWN.replace("账单列表", "明细"))
        self.assertEqual(updated["productPlan"]["pages"][0]["name"],"明细")
        self.assertFalse((self.root / PRD).exists())

    def test_source_editor_updates_information_without_technical_fields(self):
        """页面信息在正文修改，不引入数据表字段。"""
        self.generate()
        updated = self.save(MARKDOWN.replace("账单明细","账单日期"))
        self.assertEqual(updated["productPlan"]["pages"][0]["information_items"][0]["label"], "账单日期")
        self.assertEqual(updated["requirementSpec"]["entities"], [])

    def test_generated_spec_requires_confirmation_after_clarification(self):
        """回答后两份清单仍需联合确认。"""
        result = self.generate(MARKDOWN, self.ask("谁能查看？"), "answer")
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(result["requirements_clarification_round"], 0)

    def test_third_clarification_batch_is_shown_before_final_consolidation(self):
        """第三轮澄清仍可展示。"""
        result = self.ask("补充范围", rounds=2)
        self.assertTrue(self.model.call_args.kwargs["allow_questions"])
        self.assertEqual(result["requirements_clarification_round"],3)

    def test_after_three_clarification_rounds_force_generation(self):
        """第三轮回答后关闭提问工具并重新审阅。"""
        result = self.generate(MARKDOWN, self.ask("最后问题", rounds=2), "answer")
        self.assertFalse(self.model.call_args.kwargs["allow_questions"])
        self.assertFalse(result["requirements_confirmed"])

    def test_clarification_answer_with_confirmation_words_is_not_short_circuited(self):
        """回答有确认字样也不能直接落正式文件。"""
        self.generate(MARKDOWN, self.ask("谁负责？"), "answer")
        self.assertIn("确认家庭成员", self.model.call_args.args[0])
        self.assertFalse((self.root / PRD).exists())

    def test_repeated_questions_do_not_lose_the_original_request(self):
        """续问时保留初始需求。"""
        result = self.ask("谁可以使用？")
        self.generate(MARKDOWN, result, "answer")
        self.assertIn("记账需求",self.model.call_args.args[0])

    def test_confirmation_ignores_question_text_negative_words(self):
        """确认卡的否定词不触发重写。"""
        self.assertTrue(self.confirm(self.generate(), request="不要修改")["requirements_confirmed"])
        self.model.assert_called_once()

    def test_confirmation_reextracts_external_edit_before_continuing(self):
        """外部修改先回到审阅门，不能在旧确认下写入正式文件。"""
        pending = self.generate()
        (self.root / "drafts" / PRD).write_text(MARKDOWN.replace("大于 0","大于 30"), encoding="utf-8")
        review = self.confirm(pending)
        self.assertFalse(review["requirements_confirmed"])
        self.assertIn("大于 30",read_prd(self.root / "drafts").text)
        self.assertFalse((self.root / PRD).exists())


if __name__ == "__main__":
    unittest.main()

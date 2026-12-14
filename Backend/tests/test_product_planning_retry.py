from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from app.graph.nodes.planning import (
    _project_plan_validation_errors,
    _repair_technical_plan_candidate,
    _technical_planning_requirement_spec,
    project_planning,
)
from app.graph.nodes.product_planning import product_planning
from app.graph.nodes.requirements import requirements
from app.workspace.prd_documents import PRD, PRODUCT, persist_prd, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, TABLE, setup_workspace
from app.graph.nodes.ui_confirmation import ui_confirmation
from app.services.page_implementation_contract import materialize_technical_plan_runtime
from app.services.product_plan import create_product_plan, validate_product_plan
from app.services.project_plan import _api_contracts, create_technical_plan
from app.services.requirement_spec import create_requirement_spec


def technical_model_entities(requirement_spec: dict) -> dict:
    """显式构造模型实体和接口夹具，使接口修复用例不依赖物化兜底。"""

    entities = deepcopy(requirement_spec.get("entities", []))
    return {"entities": entities, "api_contracts": _api_contracts(
        [{"id": "unbound", "type": "database", "entities": entities}],
        {**requirement_spec, "entities": entities}, explicit_identity=True,
    )}


class ProductPlanningRetryTests(unittest.TestCase):
    """验证 ProductPlan 校验失败由工作流内部修复，而不是交给用户重试。"""

    def _prd_state(self):
        """使用隔离目录中的真实联合草稿，测试审阅和修订。"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = setup_workspace(folder.name)
        draft = persist_prd(root, prepare_prd(root, MARKDOWN))
        return root, {**draft, "workspace": str(root.parent), "workflow_scope": "application_planning"}

    def _technical_planning_state(self) -> dict:
        """构造已确认上游产物的最小 TechnicalPlan 测试状态。"""

        # 当前合同要求从工作区 application.json 读取配置，测试也提供真实唯一事实源。
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        config_path = Path(workspace.name) / ".devagentstudio/application.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(json.dumps({"schemaVersion": 6, "configRevision": 1,
            "auth": {"enable": False}, "authorization": {"enabled": False, "initialAdministratorSubjects": []}}))
        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        product_plan = create_product_plan(requirement_spec)
        product_plan["confirmation_status"] = "confirmed"
        return {
            "workspace": workspace.name,
            "workflow_scope": "application_planning",
            "requirement_spec": requirement_spec,
            "product_plan": product_plan,
            "ui_designs": {
                "confirmation_status": "confirmed",
                "pages": [{"pageId": page["pageId"]} for page in product_plan["pages"]],
            },
            "request": "",
        }

    def test_technical_planning_input_removes_requirement_entities(self) -> None:
        """TechnicalPlan 输入必须在进入模型前剔除 RequirementSpec.entities。"""

        state = self._technical_planning_state()
        technical_input = _technical_planning_requirement_spec(
            state,
            state["requirement_spec"],
        )

        self.assertNotIn("entities", technical_input)
        self.assertEqual(technical_input["confirmed_product_plan"], state["product_plan"])

    def test_4e_uses_materialized_page_implementation_contracts(self) -> None:
        """4E 必须消费运行时投影，不能从紧凑 TechnicalPlan 读取未持久化的权限绑定。"""

        state = self._technical_planning_state()
        compact_plan = {"artifact_type": "technical-plan", "pages": []}
        runtime_plan = {
            **compact_plan,
            "page_implementation_contracts": [
                {"pageId": "dashboard_page", "permissionBindings": []}
            ],
        }
        with (
            patch(
                "app.graph.nodes.planning.materialize_technical_plan_runtime",
                return_value=runtime_plan,
            ),
            patch("app.graph.nodes.planning.validate_project_plan_dependencies", return_value=[]),
            patch("app.graph.nodes.planning.validate_api_contract_consistency", return_value=[]),
            patch("app.graph.nodes.planning.validate_project_plan_datasource_policy", return_value=[]),
            patch("app.graph.nodes.planning.validate_technical_plan_api_contracts", return_value=[]),
            patch("app.graph.nodes.planning._technical_plan_contract_errors", return_value=[]) as contract_errors,
        ):
            self.assertEqual(_project_plan_validation_errors(compact_plan, state), [])

        contract_errors.assert_called_once_with(state, runtime_plan)

    def test_invalid_product_reference_preserves_original(self):
        """跳转目标无效时保留原文和上一版草稿，不触发第二次产品生成。"""
        root, state = self._prd_state()
        invalid = MARKDOWN.replace("进入表单 → `form_page`", "进入表单 → `missing`")
        state["application_planning_interaction"] = {"action": "revise", "request": "调整跳转"}
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(invalid, {})) as model:
            with self.assertRaisesRegex(ValueError, "跳转目标不存在"):
                requirements(state)
        model.assert_called_once()
        self.assertEqual((root / "drafts/specs/product.rejected.md").read_text(), invalid)
        self.assertEqual(read_prd(root / "drafts").text, MARKDOWN)

    def test_revision_content_and_badge_reach_product_plan(self):
        """编辑页面目标后，页面规划同步更新且带修改标记。"""
        root, state = self._prd_state()
        state["application_planning_interaction"] = {"action": "revise", "request": "显示上月"}
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN.replace("查看当月", "查看上月"), {})):
            revised = requirements(state)
        review = product_planning({**state, **revised})
        page = review["product_plan"]["pages"][0]
        self.assertIn("查看上月", page["goal"])
        self.assertEqual(page["_change_status"], "modified")
        self.assertNotIn("_change_status", read_prd(root / "drafts").plan["pages"][0])

    def test_revision_uses_pending_prd_as_baseline(self):
        """修订只对整份原稿生成一次，规划审阅阶段无需再次调用模型。"""
        root, state = self._prd_state()
        state["application_planning_interaction"] = {"action": "revise", "request": "改成大于 5"}
        updated = MARKDOWN.replace("大于 0", "大于 5")
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(updated, {})) as model:
            review = product_planning({**state, **requirements(state)})
        model.assert_called_once()
        self.assertEqual(model.call_args.args[:2], ("改成大于 5", MARKDOWN))
        self.assertIn("大于 5", review["product_plan"]["pages"][1]["acceptance_criteria"][0])
        self.assertFalse((root / PRODUCT).exists())

    def test_same_page_navigation_is_closed_deterministically(self) -> None:
        """同页导航必须同步进 navigation_targets，避免归一化与校验规则冲突。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        page = requirement_spec["pages"][0]

        product_plan = create_product_plan(
            requirement_spec,
            agent_plan={
                "pages": [
                    {
                        "pageId": page["pageId"],
                        "actions": [
                            {
                                "actionId": "open_current_detail",
                                "name": "查看当前详情",
                                "description": "按当前对象进入详情页面。",
                                "requiresConfirmation": False,
                                "behavior": {
                                    "type": "navigation",
                                    "targetPageId": page["pageId"],
                                    "expectedResult": "展示当前对象的详情。",
                                },
                            }
                        ],
                    }
                ]
            },
        )

        self.assertEqual(
            product_plan["pages"][0]["navigation_targets"],
            [page["pageId"]],
        )
        self.assertEqual(validate_product_plan(product_plan, requirement_spec), [])

    def test_incomplete_coverage_blocks_product_generation(self):
        """无任何页面承接的功能会阻断生成，不消耗模型修复轮数。"""
        root, state = self._prd_state()
        state["application_planning_interaction"] = {"action": "revise", "request": "添加导出"}
        invalid = MARKDOWN.replace("# 页面规划", "### 功能 `export` 导出\n导出账单。\n验收项\n- `csv` 导出 CSV\n# 页面规划")
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(invalid, {})) as model:
            with self.assertRaisesRegex(ValueError, "未承接功能.*export"):
                requirements(state)
        model.assert_called_once()
        self.assertEqual(read_prd(root / "drafts").text, MARKDOWN)

    def test_missing_restricted_operation_cannot_create_action(self):
        """未找到受限操作时拒绝整稿，不猜测页面或自动创造按钮。"""
        root, state = self._prd_state()
        invalid = MARKDOWN.replace("无", TABLE.replace("`save`", "`other`"))
        before = (root / "drafts" / PRODUCT).read_bytes()
        with self.assertRaises(ValueError):
            prepare_prd(root, invalid)
        self.assertEqual((root / "drafts" / PRODUCT).read_bytes(), before)

    def test_technical_plan_accepts_unbound_business_action_without_retry(self) -> None:
        """业务动作未绑定接口时直接进入技术规划确认，不强制自动补齐绑定。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        target_page = requirement_spec["pages"][0]
        product_plan = create_product_plan(
            requirement_spec,
            agent_plan={
                "pages": [
                    {
                        "pageId": target_page["pageId"],
                        "actions": [
                            {
                                "actionId": "guide_list_page_search_guides",
                                "name": "搜索指南",
                                "description": "按关键字查询指南。",
                                "requiresConfirmation": False,
                            }
                        ],
                    }
                ]
            },
        )
        product_plan["confirmation_status"] = "confirmed"
        ui_designs = {
            "confirmation_status": "confirmed",
            "pages": [
                {
                    "pageId": page["pageId"],
                    "bindings": {
                        "actions": (
                            [
                                {
                                    "actionId": "guide_list_page_search_guides",
                                    "controlIds": ["guide-search"],
                                }
                            ]
                            if page["pageId"] == target_page["pageId"]
                            else []
                        )
                    },
                }
                for page in product_plan["pages"]
            ],
        }
        invalid_plan = {
            **create_technical_plan(
                {**requirement_spec, "confirmed_product_plan": product_plan},
                agent_plan=technical_model_entities(requirement_spec),
            ),
            "pages": [
                {
                    "pageId": page["pageId"],
                    "path": page["path"],
                    "references": {
                        "endpoint_dependencies": (
                            [{"endpoint_id": "guides.search"}]
                            if page["pageId"] == target_page["pageId"]
                            else []
                        ),
                        "action_implementations": [],
                    },
                }
                for page in product_plan["pages"]
            ],
            "api_contracts": [
                {
                    "id": "guides-api",
                    "name": "指南查询接口",
                    "entity_ids": [requirement_spec["entities"][0]["id"]],
                    "base_path": "/api/guides",
                    "authentication": {"required": False},
                    "schemas": {},
                    "endpoints": [{"id": "guides.search", "name": "搜索指南", "method": "GET"}],
                }
            ],
        }
        # 本用例只声明指南 API，其他业务实体不能作为无接口的建表对象混入候选。
        invalid_plan["entities"] = [entity for entity in invalid_plan["entities"]
            if entity["id"] == requirement_spec["entities"][0]["id"]]
        state = {
            "workspace": self._technical_planning_state()["workspace"],
            "workflow_scope": "application_planning",
            "requirement_spec": requirement_spec,
            "product_plan": product_plan,
            "ui_designs": ui_designs,
            "request": "",
        }

        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                return_value=invalid_plan,
            ) as planner_mock,
            patch(
                "app.graph.nodes.planning.validate_project_plan_dependencies",
                return_value=[],
            ),
            patch(
                "app.graph.nodes.planning.validate_api_contract_consistency",
                return_value=[],
            ),
            patch(
                "app.graph.nodes.planning.validate_project_plan_datasource_policy",
                return_value=[],
            ),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="project-plan.md",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            update = project_planning(state)

        self.assertEqual(planner_mock.call_count, 1)
        self.assertEqual(update["status"], "requires_user_input")
        self.assertEqual(update["clarification"]["mode"], "technical_plan_confirmation")
        self.assertNotIn("page_implementation_contracts", update["technical_plan"])
        runtime_plan = materialize_technical_plan_runtime(
            update["technical_plan"],
            requirement_spec,
            product_plan,
            ui_designs,
        )
        binding = runtime_plan["page_implementation_contracts"][0][
            "actionBindings"
        ][0]
        self.assertEqual(binding["bindingType"], "local")
        self.assertEqual(binding["localEffect"], "按关键字查询指南。")

    def test_candidate_repair_uses_editor_route_for_all_validation_errors(self) -> None:
        """动作绑定、Contract 与混合错误统一传递完整候选，由局部编辑器处理。"""

        state = self._technical_planning_state()
        candidate = create_technical_plan(
            {**state["requirement_spec"], "confirmed_product_plan": state["product_plan"]},
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        request = "保留已生成接口，修复引用和业务动作绑定。"
        requirement = {**state["requirement_spec"],
                       "confirmed_product_plan": state["product_plan"],
                       "planning_adjustment_request": request}
        for errors in (["业务动作绑定缺失"], ["Endpoint 引用了未知 Schema"], ["绑定缺失", "响应 Schema 类型错误"]):
            with self.subTest(errors=errors):
                with patch("app.graph.nodes.planning.plan_project_with_chat_model",
                           return_value=candidate) as editor:
                    result = _repair_technical_plan_candidate(requirement, candidate, errors)
                self.assertIs(result, candidate)
                editor.assert_called_once()
                self.assertEqual(editor.call_args.kwargs["existing_plan"], candidate)
                self.assertEqual(editor.call_args.args[0]["planning_adjustment_request"], request)
                for error in errors:
                    self.assertIn(error, editor.call_args.args[0]["technical_plan_validation_feedback"])
    def test_technical_plan_retries_raw_validation_error_then_confirms(self) -> None:
        """首次原始 JSON 校验失败时应在同一生成预算内修复并返回确认载荷。"""

        state = self._technical_planning_state()
        valid_plan = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                side_effect=[ValueError("entities[0].fields[0] 缺少 label"), valid_plan],
            ) as planner_mock,
            patch("app.graph.nodes.planning._project_plan_validation_errors", return_value=[]),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            update = project_planning(state)

        self.assertEqual(planner_mock.call_count, 2)
        self.assertEqual(update["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(update["technical_plan"]["artifact_type"], "technical-plan")

    def test_technical_plan_generation_error_is_retryable_after_three_attempts(self) -> None:
        """连续三次原始 JSON 非法时应停留在技术规划并且不持久化非法产物。"""

        state = self._technical_planning_state()
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                side_effect=ValueError("字段必须使用 type，禁止 semantic_type"),
            ) as planner_mock,
            patch("app.graph.nodes.planning.write_project_plan_document") as writer_mock,
        ):
            update = project_planning(state)

        self.assertEqual(planner_mock.call_count, 3)
        writer_mock.assert_not_called()
        self.assertEqual(update["phase"], "technical_planning")
        self.assertEqual(update["status"], "requires_user_input")
        self.assertEqual(update["clarification"]["mode"], "technical_plan_generation_error")
        self.assertEqual(update["clarification"]["questions"], [])
        self.assertNotIn("project_plan", update)
        self.assertNotIn("technical_plan", update)
        self.assertEqual(update["technical_plan_repair_candidate"], {})
        self.assertEqual(
            update["technical_plan_repair_errors"],
            ["字段必须使用 type，禁止 semantic_type"],
        )

    def test_confirmation_revision_passes_baseline_and_request_to_planner(self) -> None:
        """TechnicalPlan 确认卡修订必须把 V1 与用户原始要求同时交给模型。"""

        state = self._technical_planning_state()
        old_plan = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        old_plan["confirmation_status"] = "pending_user_confirmation"
        state.update(
            {
                "technical_plan": old_plan,
                "application_planning_interaction": {
                    "action": "revise",
                    "request": "把 update 改成 PATCH",
                },
                "clarification": {
                    "mode": "technical_plan_confirmation",
                    "status": "requires_user_input",
                },
            }
        )
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                return_value=deepcopy(old_plan),
            ) as planner_mock,
            patch("app.graph.nodes.planning._project_plan_validation_errors", return_value=[]),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            project_planning(state)

        planner_mock.assert_called_once()
        self.assertEqual(planner_mock.call_args.kwargs["existing_plan"], old_plan)
        self.assertEqual(
            planner_mock.call_args.args[0]["planning_adjustment_request"],
            "把 update 改成 PATCH",
        )

    def test_workbench_revision_passes_checkpoint_baseline_to_planner(self) -> None:
        """工作台正式技术修订必须复用 checkpoint V1 且不重跑上游节点。"""

        state = self._technical_planning_state()
        old_plan = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        old_plan["confirmation_status"] = "confirmed"
        state.update(
            {
                "technical_plan": old_plan,
                "request": "查询接口增加分页",
            }
        )
        with (
            patch(
                "app.graph.nodes.planning._is_workbench_technical_plan_revision",
                return_value=True,
            ),
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                return_value=deepcopy(old_plan),
            ) as planner_mock,
            patch("app.graph.nodes.planning._project_plan_validation_errors", return_value=[]),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            project_planning(state)

        planner_mock.assert_called_once()
        self.assertEqual(planner_mock.call_args.kwargs["existing_plan"], old_plan)
        self.assertEqual(
            planner_mock.call_args.args[0]["planning_adjustment_request"],
            "查询接口增加分页",
        )

    def test_workbench_revision_without_baseline_is_rejected(self) -> None:
        """工作台正式修订缺少 checkpoint TechnicalPlan 时必须立即失败。"""

        state = self._technical_planning_state()
        with patch(
            "app.graph.nodes.planning._is_workbench_technical_plan_revision",
            return_value=True,
        ), self.assertRaisesRegex(ValueError, "缺少当前正式 TechnicalPlan baseline"):
            project_planning(state)

    def test_technical_plan_validation_retry_edits_existing_candidate(self) -> None:
        """首版 Contract 校验失败后向编辑入口传递当前候选和错误。"""

        state = self._technical_planning_state()
        invalid_plan = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        valid_plan = deepcopy(invalid_plan)
        endpoint_id = invalid_plan["api_contracts"][0]["endpoints"][0]["id"]
        error = f"Endpoint {endpoint_id} references unknown schema MissingInput."
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                side_effect=[invalid_plan, valid_plan],
            ) as planner_mock,
            patch(
                "app.graph.nodes.planning._project_plan_validation_errors",
                side_effect=[[error], []],
            ),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            update = project_planning(state)

        self.assertEqual(planner_mock.call_count, 2)
        self.assertEqual(planner_mock.call_args.kwargs["existing_plan"]["api_contracts"], invalid_plan["api_contracts"])
        self.assertIn(error, planner_mock.call_args.args[0]["technical_plan_validation_feedback"])
        self.assertEqual(update["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(update["technical_plan_repair_candidate"], {})
        self.assertEqual(update["technical_plan_repair_errors"], [])

    def test_external_retry_continues_checkpoint_repair_candidate(self) -> None:
        """错误卡重试应直接续修 checkpoint 候选，不重新调用整份 TechnicalPlan 生成。"""

        state = self._technical_planning_state()
        repair_seed = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        repaired_plan = deepcopy(repair_seed)
        contract_id = repair_seed["api_contracts"][0]["id"]
        error = f"Schema {contract_id}.Output references unknown schema MissingItem."
        state.update(
            {
                "application_planning_interaction": {
                    "action": "revise",
                    "request": "请继续修复技术规划。",
                },
                "clarification": {
                    "mode": "technical_plan_generation_error",
                    "status": "requires_user_input",
                    "errors": [error],
                },
                "technical_plan_repair_candidate": repair_seed,
                "technical_plan_repair_errors": [error],
            }
        )
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                return_value=repaired_plan,
            ) as planner_mock,
            patch(
                "app.graph.nodes.planning._project_plan_validation_errors",
                side_effect=[[error], []],
            ),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            update = project_planning(state)

        planner_mock.assert_called_once()
        self.assertEqual(planner_mock.call_args.kwargs["existing_plan"]["api_contracts"], repair_seed["api_contracts"])
        self.assertEqual(update["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(update["technical_plan_repair_candidate"], {})
        self.assertEqual(update["technical_plan_repair_errors"], [])

    def test_external_retry_closes_action_endpoint_dependency_without_model_call(self) -> None:
        """旧 checkpoint 的 action Endpoint 缺口应确定性闭合并直接恢复确认。"""

        state = self._technical_planning_state()
        target_page = state["product_plan"]["pages"][0]
        target_page["actions"] = [
            {
                "actionId": "submit_name",
                "name": "提交姓名",
                "description": "提交并保存用户输入的姓名。",
                "requiresConfirmation": False,
                "behavior": {
                    "type": "business",
                    "expectedResult": "保存姓名。",
                },
            }
        ]
        state["ui_designs"]["pages"][0]["bindings"] = {
            "actions": [
                {"actionId": "submit_name", "controlIds": ["submit-name"]}
            ]
        }
        repair_seed = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        endpoint_id = repair_seed["api_contracts"][0]["endpoints"][0]["id"]
        repair_seed["pages"][0]["references"] = {
            "endpoint_dependencies": [],
            "action_implementations": [
                {"actionId": "submit_name", "endpointId": endpoint_id}
            ],
        }
        error = (
            f"页面 {target_page['pageId']} 的业务 action submit_name 使用的 endpoint "
            f"{endpoint_id} 未列入 requiredEndpointIds。"
        )
        state.update(
            {
                "application_planning_interaction": {
                    "action": "revise",
                    "request": "请继续修复技术规划。",
                },
                "clarification": {
                    "mode": "technical_plan_generation_error",
                    "status": "requires_user_input",
                    "errors": [error],
                },
                "technical_plan_repair_candidate": repair_seed,
                "technical_plan_repair_errors": [error],
            }
        )

        with (
            patch("app.graph.nodes.planning.plan_project_with_chat_model") as planner_mock,
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            update = project_planning(state)

        planner_mock.assert_not_called()
        self.assertEqual(update["clarification"]["mode"], "technical_plan_confirmation")
        dependencies = update["technical_plan"]["pages"][0]["references"][
            "endpoint_dependencies"
        ]
        self.assertEqual([item["endpoint_id"] for item in dependencies], [endpoint_id])

    def test_ui_design_skip_is_rejected_without_writing_or_advancing(self) -> None:
        """当前流程拒绝已移除的跳过动作，不生成伪确认或启动 UI 模型。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        requirement_spec["confirmation_status"] = "confirmed"
        product_plan = create_product_plan(requirement_spec)
        product_plan["confirmation_status"] = "confirmed"

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "不支持跳过 UI 设计"):
                asyncio.run(
                    ui_confirmation(
                        {
                            "workspace": directory,
                            "workflow_scope": "application_planning",
                            "application_planning_interaction": {"action": "ui_action"},
                            "requirement_spec": requirement_spec,
                            "product_plan": product_plan,
                            "ui_design_action": {"action": "skip"},
                        }
                    )
                )

            self.assertFalse((Path(directory) / ".devagentstudio/specs/ui-designs.json").exists())

    def test_product_plan_confirm_action_wins_over_revision_words_in_request(self):
        """明确的确认才允许联合落盘，不基于文本猜动作。"""
        root, state = self._prd_state()
        state["application_planning_interaction"] = {"action": "confirm", "request": "修改页面"}
        with patch("app.graph.nodes.merged_prd.generate_prd") as model:
            result = product_planning(state)
        model.assert_not_called()
        self.assertTrue(result["requirements_confirmed"])
        self.assertEqual(read_prd(root).text, MARKDOWN)

    def test_revise_action_wins_over_confirmation_words_in_request(self):
        """修订请求即使带确认字样也必须重新审阅。"""
        root, state = self._prd_state()
        state["application_planning_interaction"] = {"action": "revise", "request": "确认修改金额下限"}
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})) as model:
            review = product_planning({**state, **requirements(state)})
        self.assertEqual(model.call_args.args[0], "确认修改金额下限")
        self.assertFalse(review["requirements_confirmed"])
        self.assertFalse((root / PRD).exists())

    def test_product_plan_design_revision_without_interaction_keeps_server_request(self):
        """工作台只修改产品规划时也使用服务端指定的原稿与请求。"""
        root, state = self._prd_state()
        state.update(design_change_generation_target="product_planning", request="更新产品页面")
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})) as model:
            change = requirements(state)
        self.assertEqual(model.call_args.args[:2], ("更新产品页面", MARKDOWN))
        self.assertEqual(change["product_plan_path"], str(root / "drafts" / PRD))

    def test_technical_plan_confirm_action_wins_over_revision_words_in_request(self) -> None:
        """TechnicalPlan 的显式 confirm 不因请求中的页面调整词而重新生成。"""

        state = self._technical_planning_state()
        technical_plan = create_technical_plan(
            {
                **state["requirement_spec"],
                "confirmed_product_plan": state["product_plan"],
            },
            agent_plan=technical_model_entities(state["requirement_spec"]),
        )
        technical_plan["confirmation_status"] = "pending_user_confirmation"
        state.update(
            {
                "technical_plan": technical_plan,
                "application_planning_interaction": {
                    "action": "confirm",
                    "request": "确认技术规划，只保留首页",
                },
                "request": "确认技术规划，只保留首页",
            }
        )
        with (
            patch(
                "app.graph.nodes.planning.plan_project_with_chat_model",
                side_effect=AssertionError("显式确认不应重新调用技术规划模型。"),
            ) as planner_mock,
            patch("app.graph.nodes.planning._project_plan_validation_errors", return_value=[]),
            patch(
                "app.graph.nodes.planning.write_project_plan_document",
                return_value="technical-plan.json",
            ),
            patch(
                "app.graph.nodes.planning.write_technical_plan_document",
                return_value="technical-plan.json",
            ),
        ):
            result = project_planning(state)

        planner_mock.assert_not_called()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["technical_plan"]["confirmation_status"], "confirmed")

    def test_legacy_product_plan_is_not_migrated(self):
        """单独写入展开的产品视图不能替代绑定了原文的规划索引。"""
        root, state = self._prd_state()
        path = root / "drafts" / PRODUCT
        view = json.dumps(state["product_plan"]).encode()
        path.write_bytes(view)
        with self.assertRaisesRegex(ValueError, "产品索引"):
            product_planning(state)
        self.assertEqual(path.read_bytes(), view)

    def test_legacy_product_plan_cannot_bypass_downstream_resume(self) -> None:
        """直接恢复 UI 或技术规划节点时也必须拒绝历史 ProductPlan。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        legacy_plan = create_product_plan(requirement_spec)
        self.assertNotIn("schema_version", legacy_plan)
        self.assertNotIn("version", legacy_plan)
        legacy_plan["frontend_pages"] = []
        base_state = {
            "requirement_spec": requirement_spec,
            "product_plan": legacy_plan,
            "workflow_scope": "application_planning",
        }

        with self.assertRaisesRegex(ValueError, "frontend_pages"):
            asyncio.run(ui_confirmation(base_state))
        with self.assertRaisesRegex(ValueError, "frontend_pages"):
            project_planning(base_state)

    def test_invalid_checkpoint_is_rebuilt_from_verified_prd(self):
        """确认卡从已核对的原文和索引恢复，忽略检查点中的损坏页面。"""
        root, state = self._prd_state()
        state["product_plan"]["pages"] = []
        with patch("app.graph.nodes.merged_prd.generate_prd") as model:
            review = product_planning(state)
        model.assert_not_called()
        self.assertEqual([p["pageId"] for p in review["product_plan"]["pages"]], ["list_page", "form_page"])
        self.assertFalse(review["requirements_confirmed"])

    def test_product_plan_stays_in_draft_until_confirmation(self):
        """三份文件在同一次确认时进入正式目录，联合草稿随即清理。"""
        root, state = self._prd_state()
        review = product_planning(state)
        for name in (PRD, PRODUCT):
            self.assertTrue((root / "drafts" / name).is_file())
            self.assertFalse((root / name).exists())
        confirmed = product_planning({**state, **review, "application_planning_interaction": {"action": "confirm"}})
        self.assertTrue(confirmed["requirements_confirmed"])
        for name in (PRD, PRODUCT):
            self.assertFalse((root / "drafts" / name).exists())
            self.assertTrue((root / name).is_file())


if __name__ == "__main__":
    unittest.main()

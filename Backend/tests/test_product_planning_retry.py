from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from pathlib import Path

from app.agents.main.product_planner import _invoke_product_planner
from app.config import Settings

from app.graph.nodes.planning import (
    _project_plan_validation_errors,
    _repair_technical_plan_candidate,
    _technical_planning_requirement_spec,
    project_planning,
)
from app.graph.nodes.product_planning import product_planning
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


class ProductPlannerModelTests(unittest.TestCase):
    def test_product_planning_uses_extended_timeout_without_hidden_retries(self) -> None:
        """产品规划至少等待 300 秒，同时保留用户已配置的更长读取窗口。"""

        for configured, expected in ((120.0, 300.0), (600.0, 600.0)):
            with self.subTest(configured=configured):
                settings = Settings(model_timeout_seconds=configured)
                model = MagicMock()
                model.invoke.return_value = SimpleNamespace(content="{}")
                with patch(
                    "app.agents.main.product_planner.Settings.from_env", return_value=settings,
                ), patch(
                    "app.agents.main.product_planner.create_chat_model", return_value=model,
                ) as factory:
                    result = _invoke_product_planner({"pages": []})

                self.assertEqual(result, "{}")
                self.assertEqual(factory.call_args.kwargs["timeout_seconds_override"], expected)
                self.assertEqual(factory.call_args.kwargs["max_retries_override"], 0)


class ProductPlanningRetryTests(unittest.TestCase):
    """验证 ProductPlan 校验失败由工作流内部修复，而不是交给用户重试。"""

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

    @patch("app.graph.nodes.product_planning.write_product_plan_documents")
    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_generation_retries_with_validation_errors(
        self,
        planner_mock,
        writer_mock,
    ) -> None:
        """首次生成不一致时应把错误回灌模型并自动再次生成。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        first_page, second_page = requirement_spec["pages"][:2]
        valid_plan = create_product_plan(
            requirement_spec,
            agent_plan={
                "pages": [
                    {
                        "pageId": first_page["pageId"],
                        "actions": [
                            {
                                "actionId": "open_detail",
                                "name": "查看详情",
                                "description": "进入详情页面。",
                                "requiresConfirmation": False,
                                "targetPageId": second_page["pageId"],
                            }
                        ],
                    }
                ]
            },
        )
        invalid_plan = {
            **valid_plan,
            "pages": [
                {
                    **valid_plan["pages"][0],
                    "navigation_targets": [],
                },
                *valid_plan["pages"][1:],
            ],
        }
        planner_mock.side_effect = [invalid_plan, valid_plan]
        writer_mock.return_value = ("product-plan.md", "product-plan.json")

        update = product_planning({"requirement_spec": requirement_spec, "request": ""})

        self.assertEqual(planner_mock.call_count, 2)
        self.assertEqual(update["status"], "requires_user_input")
        self.assertEqual(update["product_plan"], valid_plan)
        retry_feedback = planner_mock.call_args_list[1].kwargs["user_feedback"]
        self.assertIn("跳转操作未同步到 navigation_targets", retry_feedback)

    @patch("app.graph.nodes.product_planning.write_product_plan_documents")
    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_revision_content_and_badge_reach_product_plan(
        self,
        planner_mock,
        writer_mock,
    ) -> None:
        """需求修订的新字段与修改标识必须同步到 ProductPlan 文档视图。"""

        requirement_spec = create_requirement_spec("创建人员明细列表，展示姓名、性别、出生日期")
        requirement_spec["pages"][0]["description"] += "，每条记录增加政治面貌"
        requirement_spec["business_flows"][0]["steps"][0] += "，并展示政治面貌"
        requirement_diff = deepcopy(requirement_spec)
        requirement_diff["pages"][0]["_change_status"] = "modified"
        valid_plan = create_product_plan(requirement_spec)
        valid_plan["pages"][0]["information_items"].append({
            "itemId": "political_status", "label": "政治面貌",
            "description": "每条人员记录的政治面貌。",
        })
        planner_mock.return_value = valid_plan
        writer_mock.return_value = ("product-plan.md", "product-plan.json")

        update = product_planning({
            "requirement_spec": requirement_spec,
            "requirement_spec_diff": requirement_diff,
            "request": "人员明细记录中加上政治面貌",
        })

        self.assertIn("政治面貌", update["product_plan"]["business_flows"][0]["steps"][0])
        self.assertIn(
            "political_status",
            {item["itemId"] for item in update["product_plan"]["pages"][0]["information_items"]},
        )
        self.assertEqual(update["product_plan"]["pages"][0]["_change_status"], "modified")

    def test_revision_regenerates_pending_product_with_existing_baseline(self) -> None:
        """正式修订及恢复重入不能复用旧待确认稿，普通恢复展示仍直接复用。"""
        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        existing = create_product_plan(requirement_spec)
        existing["confirmation_status"] = "pending_user_confirmation"
        state = {
            "workflow_scope": "application_planning", "requirement_spec": requirement_spec,
            "product_plan": existing, "request": "依据新需求更新产品规划",
        }
        with (
            patch("app.graph.nodes.product_planning.plan_product_with_chat_model", return_value=existing) as planner,
            patch("app.graph.nodes.product_planning.write_product_plan_documents", return_value=("draft.md", "draft.json")),
        ):
            product_planning(state)
            planner.assert_not_called()
            result = product_planning({**state, "design_change_submission": True,
                "design_change_generation_target": "product_planning",
                "design_change_generation_request": state["request"]})
            planner.assert_called_once()
            self.assertEqual(planner.call_args.kwargs["existing_plan"], existing)
            self.assertEqual(planner.call_args.kwargs["user_feedback"], state["request"])
            self.assertEqual(result["status"], "requires_user_input")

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

    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_generation_retry_count_is_bounded(self, planner_mock) -> None:
        """连续返回无效计划时必须在固定次数后停止，禁止形成无限模型循环。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        first_page, second_page = requirement_spec["pages"][:2]
        invalid_plan = create_product_plan(
            requirement_spec,
            agent_plan={
                "pages": [
                    {
                        "pageId": first_page["pageId"],
                        "actions": [
                            {
                                "actionId": "open_detail",
                                "name": "查看详情",
                                "description": "进入详情页面。",
                                "requiresConfirmation": False,
                                "targetPageId": second_page["pageId"],
                            }
                        ],
                    }
                ]
            },
        )
        invalid_plan["pages"][0]["navigation_targets"] = []
        planner_mock.return_value = invalid_plan

        with self.assertRaisesRegex(ValueError, "自动修复达到上限"):
            product_planning({"requirement_spec": requirement_spec, "request": ""})

        self.assertEqual(planner_mock.call_count, 3)

    @patch("app.graph.nodes.product_planning.write_product_plan_documents")
    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_missing_restricted_operation_requests_page_then_creates_action(
        self,
        planner_mock,
        writer_mock,
    ) -> None:
        """模型始终遗漏受限操作时，应转为页面归属澄清并确定性补齐 action。"""

        requirement_spec = create_requirement_spec(
            "人员管理",
            agent_spec={
                "pages": [
                    {
                        "pageId": "people",
                        "name": "人员列表",
                        "path": "/people",
                        "module_id": "people",
                        "description": "管理人员信息。",
                    }
                ],
                "authorization_requirements": {
                    "enabled": True,
                    "restrictedPages": [],
                    "restrictedOperations": [
                        {
                            "name": "停用人员",
                            "description": "停用选定人员。",
                            "rationale": "停用会影响人员使用状态。",
                            "sourceRefs": ["业务描述"],
                        }
                    ],
                    "dataRules": [],
                },
            },
        )
        missing_operation_plan = create_product_plan(requirement_spec)
        planner_mock.return_value = missing_operation_plan
        writer_mock.return_value = ("product-plan.md", "product-plan.json")

        clarification_update = product_planning(
            {"requirement_spec": requirement_spec, "request": ""}
        )

        self.assertEqual(planner_mock.call_count, 3)
        self.assertEqual(
            clarification_update["clarification"]["mode"],
            "authorization_operation_action_resolution",
        )
        question = clarification_update["clarification"]["questions"][0]
        self.assertEqual(question["options"][0]["value"], "page:people")

        resolved_update = product_planning(
            {
                "workflow_scope": "application_planning",
                "requirement_spec": requirement_spec,
                "product_plan": clarification_update["product_plan"],
                "clarification": clarification_update["clarification"],
                "application_planning_interaction": {
                    "action": "answer",
                    "answers": {question["id"]: {"selected": ["page:people"]}},
                },
            }
        )

        resolved_plan = resolved_update["product_plan"]
        self.assertEqual(resolved_update["clarification"]["mode"], "requirement_document_confirmation")
        self.assertEqual(resolved_plan["pages"][0]["actions"][0]["name"], "停用人员")
        self.assertEqual(validate_product_plan(resolved_plan, requirement_spec), [])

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

    def test_product_plan_confirm_action_wins_over_revision_words_in_request(self) -> None:
        """ProductPlan 的显式 confirm 即使请求含“只保留首页”也必须直接确认。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        product_plan = create_product_plan(requirement_spec)
        product_plan["confirmation_status"] = "pending_user_confirmation"
        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.nodes.product_planning.plan_product_with_chat_model",
                side_effect=AssertionError("显式确认不应重新调用产品规划模型。"),
            ) as planner_mock:
                result = product_planning(
                    {
                        "workspace": workspace,
                        "workflow_scope": "application_planning",
                        "application_planning_interaction": {
                            "action": "confirm",
                            "request": "确认产品规划，只保留首页",
                        },
                        "request": "确认产品规划，只保留首页",
                        "requirement_spec": requirement_spec,
                        "product_plan": product_plan,
                    }
                )

        planner_mock.assert_not_called()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["product_plan"]["confirmation_status"], "confirmed")

    def test_product_plan_revise_action_wins_over_confirmation_words_in_request(self) -> None:
        """ProductPlan 的显式 revise 即使请求含确认词也必须重新生成待确认版本。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        product_plan = create_product_plan(requirement_spec)
        product_plan["confirmation_status"] = "pending_user_confirmation"
        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.nodes.product_planning.plan_product_with_chat_model",
                return_value=product_plan,
            ) as planner_mock:
                result = product_planning(
                    {
                        "workspace": workspace,
                        "workflow_scope": "application_planning",
                        "application_planning_interaction": {
                            "action": "revise",
                            "request": "确认后只保留首页",
                        },
                        "request": "确认后只保留首页",
                        "requirement_spec": requirement_spec,
                        "product_plan": product_plan,
                    }
                )

        planner_mock.assert_called_once()
        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(
            result["product_plan"]["confirmation_status"],
            "pending_user_confirmation",
        )

    def test_product_plan_design_revision_without_interaction_keeps_server_request(self) -> None:
        """设计意图路由生成 ProductPlan 时必须消费服务端游标请求。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        product_plan = create_product_plan(requirement_spec)
        product_plan["confirmation_status"] = "confirmed"
        with (
            tempfile.TemporaryDirectory() as workspace,
            patch(
                "app.graph.nodes.product_planning.plan_product_with_chat_model",
                return_value=product_plan,
            ) as planner_mock,
        ):
            result = product_planning(
                {
                    "workspace": workspace,
                    "workflow_scope": "application_planning",
                    "application_planning_interaction": {},
                    "design_change_generation_target": "product_planning",
                    "design_change_generation_request": "只保留首页",
                    "request": "只保留首页",
                    "requirement_spec": requirement_spec,
                    "product_plan": product_plan,
                }
            )

        self.assertEqual(
            planner_mock.call_args.kwargs["user_feedback"],
            "只保留首页",
        )
        self.assertEqual(result["status"], "requires_user_input")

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

    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_legacy_product_plan_is_not_migrated(self, planner_mock) -> None:
        """历史 ProductPlan 必须直接拒绝，禁止自动转换为当前结构。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        legacy_plan = create_product_plan(requirement_spec)
        legacy_plan["schema_version"] = "product-plan.v3"
        legacy_plan["frontend_pages"] = []

        with self.assertRaisesRegex(ValueError, "不读取或迁移历史 ProductPlan"):
            product_planning(
                {
                    "requirement_spec": requirement_spec,
                    "product_plan": legacy_plan,
                    "request": "确认产品规划，继续",
                }
            )

        planner_mock.assert_not_called()

    def test_legacy_product_plan_cannot_bypass_downstream_resume(self) -> None:
        """直接恢复 UI 或技术规划节点时也必须拒绝历史 ProductPlan。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        legacy_plan = create_product_plan(requirement_spec)
        legacy_plan["schema_version"] = "product-plan.v3"
        legacy_plan["frontend_pages"] = []
        base_state = {
            "requirement_spec": requirement_spec,
            "product_plan": legacy_plan,
            "workflow_scope": "application_planning",
        }

        with self.assertRaisesRegex(ValueError, "不读取或迁移历史 ProductPlan"):
            asyncio.run(ui_confirmation(base_state))
        with self.assertRaisesRegex(ValueError, "不读取或迁移历史 ProductPlan"):
            project_planning(base_state)

    @patch("app.graph.nodes.product_planning.write_product_plan_documents")
    @patch("app.graph.nodes.product_planning.plan_product_with_chat_model")
    def test_invalid_checkpoint_is_repaired_deterministically(
        self,
        planner_mock,
        writer_mock,
    ) -> None:
        """恢复旧 checkpoint 时应先闭合派生跳转，不要求用户重新发起运行。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        first_page, second_page = requirement_spec["pages"][:2]
        existing = create_product_plan(
            requirement_spec,
            agent_plan={
                "pages": [
                    {
                        "pageId": first_page["pageId"],
                        "actions": [
                            {
                                "actionId": "open_detail",
                                "name": "查看详情",
                                "description": "进入详情页面。",
                                "requiresConfirmation": False,
                                "targetPageId": second_page["pageId"],
                            }
                        ],
                    }
                ]
            },
        )
        existing["pages"][0]["navigation_targets"] = []
        writer_mock.return_value = ("product-plan.md", "product-plan.json")

        update = product_planning(
            {
                "requirement_spec": requirement_spec,
                "product_plan": existing,
                "request": "确认产品规划，继续",
                "application_planning_interaction": {"action": "confirm"},
            }
        )

        planner_mock.assert_not_called()
        self.assertEqual(update["status"], "requires_user_input")
        self.assertEqual(
            update["product_plan"]["pages"][0]["navigation_targets"],
            [second_page["pageId"]],
        )
        self.assertEqual(
            validate_product_plan(update["product_plan"], requirement_spec),
            [],
        )

    def test_product_plan_stays_in_draft_until_confirmation(self) -> None:
        """ProductPlan 待确认期间只写草稿，确认后才提升为正式产物。"""

        requirement_spec = create_requirement_spec("创建一个库存管理系统")
        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.graph.nodes.product_planning.plan_product_with_chat_model",
                return_value=create_product_plan(requirement_spec),
            ):
                pending = product_planning(
                    {
                        "workspace": workspace,
                        "requirement_spec": requirement_spec,
                        "product_plan": {},
                    }
                )
            draft_markdown = Path(pending["product_plan_path"])
            draft_json = Path(pending["product_plan_json_path"])
            formal_markdown = Path(workspace) / ".devagentstudio/plans/product-plan.md"
            formal_json = Path(workspace) / ".devagentstudio/plans/product-plan.json"

            self.assertEqual(pending["status"], "requires_user_input")
            self.assertTrue(draft_markdown.as_posix().endswith("drafts/plans/product-plan.md"))
            self.assertTrue(draft_markdown.is_file())
            self.assertTrue(draft_json.is_file())
            self.assertFalse(formal_markdown.exists())
            self.assertFalse(formal_json.exists())

            confirmed = product_planning(
                {
                    "workspace": workspace,
                    "workflow_scope": "application_planning",
                    "application_planning_interaction": {"action": "confirm"},
                    "requirement_spec": requirement_spec,
                    "product_plan": pending["product_plan"],
                    "product_plan_path": pending["product_plan_path"],
                    "product_plan_json_path": pending["product_plan_json_path"],
                }
            )

            self.assertEqual(confirmed["status"], "completed")
            self.assertEqual(confirmed["product_plan"]["confirmation_status"], "confirmed")
            self.assertTrue(formal_markdown.is_file())
            self.assertTrue(formal_json.is_file())
            self.assertFalse(draft_markdown.exists())
            self.assertFalse(draft_json.exists())


if __name__ == "__main__":
    unittest.main()

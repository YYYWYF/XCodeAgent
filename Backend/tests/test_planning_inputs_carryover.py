"""验证前后端与纯前端在二次修改和新迭代场景下承接已确认的来源、表方案与契约。"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config.schema import normalize_application_configuration
from app.services.iteration_service import StartIterationRequest, start_iteration
from app.services.planning_inputs_carryover import (
    planning_inputs_carryover_path,
    read_planning_inputs_carryover,
)
from app.services.planning_contracts import parse_contract_markdown
from app.services.technical_planning_inputs import (
    Resource,
    commit_planning_confirmation,
)
from app.workspace.planning_input_documents import read_planning_inputs, save_planning_inputs
from app.workspace.technical_plan_documents import persist_technical
from app.workspace.technical_plan_source import render_single_contract
from tests.test_merged_prd import setup_workspace


def _make_contract(
    *,
    group_id: str,
    group_name: str,
    base_path: str,
    endpoint_id: str,
    endpoint_name: str,
    method: str,
    path: str,
    response_schema: dict,
    schema_name: str,
) -> dict:
    """构造可通过正式 Markdown 编译器往返校验的单接口契约记录。"""
    auth = {"required": False}
    group = {
        "id": group_id,
        "name": group_name,
        "base_path": base_path,
        "entity_ids": [],
        "authentication": auth,
        "endpoints": [
            {
                "id": endpoint_id,
                "name": endpoint_name,
                "method": method,
                "path": path,
                "summary": endpoint_name,
                "authentication": auth,
                "parameters": [],
                "error_codes": [],
                "request_schema_ref": None,
                "response_schema_ref": schema_name,
            }
        ],
        "schemas": {schema_name: response_schema},
    }
    record = parse_contract_markdown(render_single_contract(group), endpoint_name, False)
    record["fingerprint"] = sha256(f"{endpoint_id}:{path}".encode("utf-8")).hexdigest()
    return record


def _empty_manifest() -> dict:
    """返回无权限规则时的标准空授权 Manifest。"""
    from app.services.authorization_manifest import compile_authorization_manifest

    return compile_authorization_manifest(
        {"user_roles": [], "authorization_requirements": {"restrictedPages": [], "restrictedOperations": []}},
        {"pages": [], "authorizationTargets": {"pageRules": [], "operationRules": []}},
        [],
        [],
        application_config={"auth": {"enable": False}, "authorization": {"enabled": False, "initialAdministratorSubjects": []}},
    )


def _formal_plan_from_inputs(inputs: dict, *, frontend_only: bool) -> dict:
    """根据当前规划输入组装可经 persist_technical 正式确认的 TechnicalPlan。"""
    groups = []
    for record in inputs["contracts"].values():
        groups.append(deepcopy(record["group"]))
    endpoints_by_name = {
        ep["name"]: ep for group in groups for ep in group["endpoints"]
    }
    pages = []
    for page in inputs["pages"]:
        pid = page["pageId"]
        deps, actions = [], []
        for row in inputs["items"]:
            if row["pageId"] != pid:
                continue
            ep = endpoints_by_name[row["name"]]
            deps.append({
                "endpoint_id": ep["id"],
                "required_for_initial_load": bool(row.get("initialLoad")),
                "usage": row["purpose"],
                "trigger": row.get("trigger", ""),
            })
            for binding in row.get("bindings") or []:
                actions.append({"actionId": binding["actionId"], "endpointId": ep["id"]})
        pages.append({
            "pageId": pid,
            "references": {"endpoint_dependencies": deps, "action_implementations": actions},
        })
    architecture = (
        {"frontend": "基于单页应用生成页面、路由和外部 API 客户端。"}
        if frontend_only
        else {
            "frontend": "基于单页应用生成页面、路由和 API 客户端。",
            "backend": "后端技术栈固定为 Java8 + Springboot。",
            "data": "数据库固定使用 MySQL8。",
        }
    )
    return {
        "artifact_type": "technical-plan",
        "confirmation_status": "confirmed",
        "architecture": architecture,
        "entities": [],
        "api_contracts": groups,
        "pages": pages,
        "authorization_manifest": _empty_manifest(),
        "sourceConfigRevision": 1,
    }


class PlanningInputsCarryoverTests(TestCase):
    """覆盖前后端与纯前端在二次修改、新迭代和安全边界下的来源与契约承接。"""

    def _init_workspace(self, *, frontend_only: bool) -> tuple[Path, dict]:
        """初始化隔离工作区与当前 Schema v6 的 application.json。"""
        directory = TemporaryDirectory(prefix="carryover 测试 ")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        setup_workspace(str(root))
        repo = ApplicationConfigRepository(root)
        config = normalize_application_configuration(repo.load())
        config.update(theme={"primaryColor": "#6b3cf0"}, appIcon="appstore", datasource={"type": "database"})
        if frontend_only:
            config["engineering"] = {
                "type": "frontend",
                "backendSourceId": "ds-ext-1",
                "backendUrl": "http://127.0.0.1:9000",
            }
        else:
            config.pop("engineering", None)
        repo.save(config)
        return root, config

    def test_requirement_revision_resumes_inventory_in_confirmed_scope(self):
        """新线程复用本轮选型并重新核对页面，首次进入和其他作用域仍需选型。"""
        from app.graph.application_planning_interrupts import application_planning_review_payload, resume_application_planning_review

        root, _ = self._init_workspace(frontend_only=True)
        state = {
            "workspace": str(root), "planning_scope_id": "scope-a", "active_thread_id": "revision",
            "ui_designs": {"confirmation_status": "confirmed"},
            "product_plan": {"pages": [{"pageId": "products", "name": "商品列表"}]},
        }

        def enter():
            """通过计划入口的原生确认门读取重新入场步骤。"""
            payload = application_planning_review_payload(state, "planning_stage_entry")
            submission = {key: payload[key] for key in ("gateId", "artifact", "artifactRevision")}
            with patch("app.graph.application_planning_interrupts.interrupt", return_value={**submission, "action": "enter_planning"}), \
                 patch("app.services.document_review_assets.require_current_document_review"):
                return resume_application_planning_review(state, "planning_stage_entry").update

        self.assertEqual(enter()["technical_planning_step"], 1)
        state["technical_configuration_scope"] = "scope-a"
        resumed = enter()
        self.assertEqual(resumed["technical_planning_step"], 2)
        self.assertEqual(resumed["technical_planning_reached_step"], 2)
        self.assertTrue(resumed["technical_planning_inputs"]["frontendOnly"])
        # 已确认清单本身也能证明选型已完成，修订新增页面仍需人工核对。
        commit_planning_confirmation(
            {**state, "technical_planning_inputs": resumed["technical_planning_inputs"]},
            {"step": 2, "items": []},
        )
        state.pop("technical_configuration_scope")
        state["product_plan"]["pages"].append({"pageId": "details", "name": "商品详情"})
        revised = enter()
        self.assertEqual(revised["technical_planning_step"], 2)
        self.assertIn("details", revised["technical_planning_inputs"]["inventoryReview"]["pageIds"])
        state["planning_scope_id"] = "scope-b"
        self.assertEqual(enter()["technical_planning_step"], 1)

    def test_frontend_only_secondary_modification_preserves_external_source_and_contract(self) -> None:
        """纯前端模式开发后二次修改新增接口，既有接口完整保留原外部 API 与已确认契约。"""
        root, _ = self._init_workspace(frontend_only=True)
        artifact_dir = root / WORKSPACE_ARTIFACT_DIR
        page_v1 = {
            "pageId": "random_page",
            "name": "随机数页",
            "path": "/page/random-page",
            "goal": "展示随机数",
            "actions": [
                {
                    "actionId": "get_random_click",
                    "name": "获取随机数",
                    "description": "点击按钮1请求随机数",
                    "requiresConfirmation": False,
                    "behavior": {"type": "business", "expectedResult": "展示随机数"},
                }
            ],
        }
        state_r1 = {
            "workspace": str(root),
            "active_thread_id": "thread-round-1",
            "planning_scope_id": "scope-round-1",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": [deepcopy(page_v1)]},
        }
        # 第 1 轮完成 Step 1 -> Step 2 -> 选外部 API -> 确认契约 -> 正式发布技术规划。
        commit_planning_confirmation(state_r1, {"step": 1, "configurationChanged": False})
        state_r1["technical_planning_inputs"] = read_planning_inputs(str(root))
        rand_item = {
            "pageId": "random_page",
            "name": "获取随机数",
            "purpose": "点击按钮1获取随机数",
            "initialLoad": False,
            "requiresLogin": False,
            "trigger": "点击按钮1",
            "bindings": [{"actionId": "get_random_click", "stepId": None}],
        }
        commit_planning_confirmation(state_r1, {"step": 2, "items": [rand_item]})
        inputs_r1 = read_planning_inputs(str(root))
        ext_source = Resource(
            kind="external",
            sourceId="ds-ext-1",
            directoryId="dir-1",
            operationId="op-rand",
        ).model_dump()
        rand_contract = _make_contract(
            group_id="randnum",
            group_name="随机数",
            base_path="/randnum",
            endpoint_id="randnum.getRandnum",
            endpoint_name="获取随机数",
            method="GET",
            path="/randnum",
            schema_name="RandnumResp",
            response_schema={"type": "object", "properties": {"number": {"type": "integer"}}, "required": []},
        )
        inputs_r1 = save_planning_inputs(
            str(root),
            inputs_r1,
            {**inputs_r1, "sources": [ext_source], "contracts": {"获取随机数": rand_contract}},
        )
        formal_plan = _formal_plan_from_inputs(inputs_r1, frontend_only=True)
        persist_technical(
            artifact_dir / "plans" / "technical-plan.json",
            formal_plan,
            planning_inputs={**inputs_r1, "verifiedResources": []},
        )
        self.assertTrue(planning_inputs_carryover_path(root).is_file())

        # 二次修改（新设计修订线程与新 planning_scope_id）在同页新增按钮2「获取系统时间」。
        page_v2 = deepcopy(page_v1)
        page_v2["actions"].append({
            "actionId": "get_time_click",
            "name": "获取系统时间",
            "description": "点击按钮2请求系统时间",
            "requiresConfirmation": False,
            "behavior": {"type": "business", "expectedResult": "展示系统时间"},
        })
        state_r2 = {
            "workspace": str(root),
            "active_thread_id": "thread-revision-2",
            "planning_scope_id": "scope-revision-2",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": [page_v2]},
            "technical_planning_inputs": {},
        }
        receipt = commit_planning_confirmation(state_r2, {"step": 1, "configurationChanged": False})
        self.assertEqual(receipt["affectedStep"], 2)
        after_step1 = read_planning_inputs(str(root))
        self.assertEqual(after_step1["inventoryReview"]["pageIds"], ["random_page"])
        self.assertEqual(after_step1["inventoryBasis"]["scope"], "scope-revision-2")
        self.assertEqual(after_step1["sources"], [ext_source])
        self.assertIn("获取随机数", after_step1["contracts"])

        # Step 2 确认增量清单（保留「获取随机数」+ 新增「获取系统时间」）。
        state_r2["technical_planning_inputs"] = after_step1
        time_item = {
            "pageId": "random_page",
            "name": "获取系统时间",
            "purpose": "点击按钮2获取后端系统时间",
            "initialLoad": False,
            "requiresLogin": False,
            "trigger": "点击按钮2",
            "bindings": [{"actionId": "get_time_click", "stepId": None}],
        }
        commit_planning_confirmation(state_r2, {"step": 2, "items": [rand_item, time_item]})
        after_step2 = read_planning_inputs(str(root))
        self.assertEqual(after_step2["sources"], [ext_source, None])
        self.assertEqual(set(after_step2["contracts"]), {"获取随机数"})
        self.assertNotIn("pendingUpdates", after_step2)

    def test_fullstack_secondary_modification_preserves_db_table_plans_and_external_sources(self) -> None:
        """前后端模式二次修改同时保留数据表/表方案与外部 API，变更接口保留来源并标记待更新。"""
        root, _ = self._init_workspace(frontend_only=False)
        artifact_dir = root / WORKSPACE_ARTIFACT_DIR
        pages_v1 = [
            {
                "pageId": "orders_page",
                "name": "订单页",
                "path": "/page/orders",
                "goal": "管理订单",
                "actions": [
                    {
                        "actionId": "create_order",
                        "name": "创建订单",
                        "description": "提交新订单",
                        "requiresConfirmation": False,
                        "behavior": {"type": "business", "expectedResult": "订单创建成功"},
                    }
                ],
            },
            {
                "pageId": "weather_page",
                "name": "天气页",
                "path": "/page/weather",
                "goal": "查看天气",
                "actions": [],
                "acceptance_criteria": ["展示当前温度"],
            },
        ]
        state_r1 = {
            "workspace": str(root),
            "active_thread_id": "fs-thread-1",
            "planning_scope_id": "fs-scope-1",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": deepcopy(pages_v1)},
        }
        commit_planning_confirmation(state_r1, {"step": 1, "configurationChanged": False})
        state_r1["technical_planning_inputs"] = read_planning_inputs(str(root))
        order_item = {
            "pageId": "orders_page",
            "name": "创建订单",
            "purpose": "写入订单表",
            "initialLoad": False,
            "requiresLogin": False,
            "trigger": "点击提交",
            "bindings": [{"actionId": "create_order", "stepId": None}],
        }
        weather_item = {
            "pageId": "weather_page",
            "name": "查询天气",
            "purpose": "调用天气外部接口",
            "initialLoad": True,
            "requiresLogin": False,
            "trigger": "进入页面",
            "bindings": [],
        }
        commit_planning_confirmation(state_r1, {"step": 2, "items": [order_item, weather_item]})
        inputs_r1 = read_planning_inputs(str(root))
        table_source = Resource(
            kind="table",
            tables=[{"sourceId": "db-1", "table": "orders"}],
        ).model_dump()
        ext_source = Resource(
            kind="external",
            sourceId="ext-weather",
            directoryId="dir-w",
            operationId="op-now",
        ).model_dump()
        table_plan = {
            "sourceId": "db-1",
            "schema": "app_db",
            "table": "orders",
            "sourceName": "业务库",
            "builtin": False,
            "name": "订单表",
            "description": "订单主表",
            "operation": "create",
            "fields": [
                {"name": "id", "label": "主键", "type": "number", "required": True, "primaryKey": True},
                {"name": "title", "label": "标题", "type": "text", "required": True, "primaryKey": False},
            ],
            "sql": (
                "CREATE TABLE `orders` (\n"
                "  `id` BIGINT NOT NULL COMMENT '主键',\n"
                "  `title` VARCHAR(64) NOT NULL COMMENT '标题',\n"
                "  PRIMARY KEY (`id`)\n"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='订单表';"
            ),
        }
        order_contract = _make_contract(
            group_id="orders",
            group_name="订单",
            base_path="/api/orders",
            endpoint_id="orders.createOrder",
            endpoint_name="创建订单",
            method="POST",
            path="/api/orders",
            schema_name="OrderResult",
            response_schema={"type": "object", "properties": {"id": {"type": "integer"}}, "required": []},
        )
        weather_contract = _make_contract(
            group_id="weather",
            group_name="天气",
            base_path="/api/weather",
            endpoint_id="weather.getNow",
            endpoint_name="查询天气",
            method="GET",
            path="/api/weather/now",
            schema_name="WeatherResp",
            response_schema={"type": "object", "properties": {"temp": {"type": "number"}}, "required": []},
        )
        inputs_r1 = save_planning_inputs(
            str(root),
            inputs_r1,
            {
                **inputs_r1,
                "sources": [table_source, ext_source],
                "tablePlans": [table_plan],
                "contracts": {"创建订单": order_contract, "查询天气": weather_contract},
            },
        )
        formal_plan = _formal_plan_from_inputs(inputs_r1, frontend_only=False)
        persist_technical(
            artifact_dir / "plans" / "technical-plan.json",
            formal_plan,
            planning_inputs={**inputs_r1, "verifiedResources": []},
        )

        # 二次修改：修改天气页验收条件，并在订单页新增导出接口。
        pages_v2 = deepcopy(pages_v1)
        pages_v2[1]["acceptance_criteria"] = ["展示当前温度和湿度"]
        pages_v2[0]["actions"].append({
            "actionId": "export_orders",
            "name": "导出订单",
            "description": "导出订单列表",
            "requiresConfirmation": False,
            "behavior": {"type": "business", "expectedResult": "返回导出数据"},
        })
        state_r2 = {
            "workspace": str(root),
            "active_thread_id": "fs-thread-2",
            "planning_scope_id": "fs-scope-2",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": pages_v2},
            "technical_planning_inputs": {},
        }
        commit_planning_confirmation(state_r2, {"step": 1, "configurationChanged": False})
        after_step1 = read_planning_inputs(str(root))
        self.assertEqual(set(after_step1["inventoryReview"]["pageIds"]), {"orders_page", "weather_page"})
        self.assertEqual(after_step1["inventoryReview"]["affected"], ["查询天气"])
        self.assertEqual(len(after_step1.get("tablePlans", [])), 1)

        state_r2["technical_planning_inputs"] = after_step1
        export_item = {
            "pageId": "orders_page",
            "name": "导出订单",
            "purpose": "导出订单",
            "initialLoad": False,
            "requiresLogin": False,
            "trigger": "点击导出",
            "bindings": [{"actionId": "export_orders", "stepId": None}],
        }
        commit_planning_confirmation(state_r2, {"step": 2, "items": [order_item, weather_item, export_item]})
        after_step2 = read_planning_inputs(str(root))
        # 未变接口「创建订单」保留表来源 + 表方案 + 契约；变更接口「查询天气」保留外部 API 来源并进 pendingUpdates；新接口待配置。
        self.assertEqual(after_step2["sources"], [table_source, ext_source, None])
        self.assertEqual(set(after_step2["contracts"]), {"创建订单"})
        self.assertEqual(after_step2["pendingUpdates"], ["查询天气"])
        self.assertEqual(len(after_step2.get("tablePlans", [])), 1)

    def test_new_iteration_preserves_confirmed_planning_inputs_and_respects_safety_guards(self) -> None:
        """新迭代清空 plans/ 与 drafts/ 后仍可承接已确认来源与契约，未确认/变更配置/非法链接均拒绝。"""
        root, config = self._init_workspace(frontend_only=True)
        artifact_dir = root / WORKSPACE_ARTIFACT_DIR
        page = {
            "pageId": "home_page",
            "name": "首页",
            "path": "/page/home",
            "goal": "展示数据",
            "actions": [],
        }
        state_r1 = {
            "workspace": str(root),
            "active_thread_id": "iter-1-thread",
            "planning_scope_id": "iter-1-scope",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": [deepcopy(page)]},
        }
        commit_planning_confirmation(state_r1, {"step": 1, "configurationChanged": False})
        state_r1["technical_planning_inputs"] = read_planning_inputs(str(root))
        item = {
            "pageId": "home_page",
            "name": "获取首页数据",
            "purpose": "读取首页展示数据",
            "initialLoad": True,
            "requiresLogin": False,
            "trigger": "进入页面",
            "bindings": [],
        }
        commit_planning_confirmation(state_r1, {"step": 2, "items": [item]})
        inputs_r1 = read_planning_inputs(str(root))
        ext_source = Resource(
            kind="external", sourceId="ds-ext-1", directoryId="dir-1", operationId="op-home",
        ).model_dump()
        contract = _make_contract(
            group_id="home",
            group_name="首页",
            base_path="/home-data",
            endpoint_id="home.getHomeData",
            endpoint_name="获取首页数据",
            method="GET",
            path="/home-data",
            schema_name="HomeResp",
            response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": []},
        )
        inputs_r1 = save_planning_inputs(
            str(root),
            inputs_r1,
            {**inputs_r1, "sources": [ext_source], "contracts": {"获取首页数据": contract}},
        )
        formal_plan = _formal_plan_from_inputs(inputs_r1, frontend_only=True)
        persist_technical(
            artifact_dir / "plans" / "technical-plan.json",
            formal_plan,
            planning_inputs={**inputs_r1, "verifiedResources": []},
        )

        # 发起新迭代：清空 plans/ 与 drafts/，保留 planning-inputs-carryover.json。
        with patch("app.services.iteration_service._stop_active_workbench_executions"), patch(
            "app.services.iteration_service._stop_workspace_preview"
        ):
            start_iteration(
                StartIterationRequest(
                    action="start_iteration",
                    workspaceRoot=str(root),
                    branchName="v1_1",
                    sourceBranchName="v1_0",
                )
            )
        self.assertFalse((artifact_dir / "drafts" / "plans" / "planning-inputs.json").exists())
        self.assertTrue(planning_inputs_carryover_path(root).is_file())

        # Windows 目录联接（is_junction）安全拒绝。
        with patch.object(Path, "is_junction", new=lambda p: p.name == "planning-inputs-carryover.json", create=True):
            self.assertEqual(read_planning_inputs_carryover(root, config=config), {})

        # 纯前端更换绑定接口域后，自动过滤不匹配的外部来源与契约。
        other_domain_config = deepcopy(config)
        other_domain_config["engineering"]["backendSourceId"] = "ds-ext-other"
        filtered = read_planning_inputs_carryover(root, config=other_domain_config)
        self.assertEqual(filtered["sources"], [None])
        self.assertEqual(filtered["contracts"], {})

        # 新迭代进入 Step 1（未改动配置）：自动恢复 drafts/plans/planning-inputs.json 与契约。
        state_r2 = {
            "workspace": str(root),
            "active_thread_id": "iter-2-thread",
            "planning_scope_id": "iter-2-scope",
            "requirement_spec": {"features": []},
            "product_plan": {"pages": [deepcopy(page)]},
            "technical_planning_inputs": {},
        }
        commit_planning_confirmation(state_r2, {"step": 1, "configurationChanged": False})
        restored = read_planning_inputs(str(root))
        self.assertEqual(restored["sources"], [ext_source])
        self.assertEqual(set(restored["contracts"]), {"获取首页数据"})
        self.assertEqual(restored["inventoryBasis"]["scope"], "iter-2-scope")

        # 若 Step 1 发生配置变更（configurationChanged=True），清空旧来源与契约。
        commit_planning_confirmation(
            {**state_r2, "technical_planning_inputs": {}},
            {"step": 1, "configurationChanged": True},
        )
        reset = read_planning_inputs(str(root))
        self.assertEqual(reset["items"], [])
        self.assertEqual(reset["sources"], [])
        self.assertEqual(reset["contracts"], {})

        # 若本轮未确认技术规划即再次发起新迭代，清理旧交接文件，避免跨轮泄漏。
        with patch("app.services.iteration_service._stop_active_workbench_executions"), patch(
            "app.services.iteration_service._stop_workspace_preview"
        ):
            start_iteration(
                StartIterationRequest(
                    action="start_iteration",
                    workspaceRoot=str(root),
                    branchName="v1_2",
                    sourceBranchName="v1_1",
                )
            )
        self.assertFalse(planning_inputs_carryover_path(root).exists())

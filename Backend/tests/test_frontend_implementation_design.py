"""验证 Markdown 设计增量、作用域与失败后的确认一致性。"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from app.graph.nodes.task_planning_adapter import _assemble_planning_context, _prepare_planning_context
from app.services.frontend_design_contracts import compile_design, design_source_path
from app.services.frontend_implementation_design import _merge, prepare_frontend_design
from app.workspace.frontend_design_documents import parse_design, read_design, render_design, replace_design_on_commit
from tests.dag_planning_baseline_fixtures import execution_scope
from tests.frontend_design_fixtures import SimpleFrontendDesignModel, page_design_fields
from tests.test_async_workflow_planning_adapter import PlanningAdapterFixture
from tests.test_build_task_reuse_workspace import _ready_template


class FrontendDesignDocumentsTests(unittest.TestCase):
    """以真实文件演练安全解析、公共模块和更新边界。"""

    def test_paths_reject_case_windows_reserved_and_links(self):
        """大小写差异、Windows 保留名与真实链接均不能成为可写设计路径。"""
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "file.ts").write_text("", encoding="utf-8")
            for path in ("File.ts", "CON.ts", "C:/path.ts", "a/../file.ts"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    design_source_path(root, path)
            (root / "link.ts").symlink_to(root / "file.ts")
            with self.assertRaises(ValueError):
                design_source_path(root, "link.ts")

    def test_invalid_owner_and_cycle(self):
        """拒绝两个模块共用文件、受保护位置和模块依赖环。"""
        entry = "frontend/src/pages/Orders/index.tsx"
        path = "frontend/src/hooks/useOrders.ts"
        module = {"Files": f"| {path} | add | 请求状态 |", "Dependencies": "none",
                  "Imports": "none", "Exports": f"| {path} | useOrders |",
                  "Contract": "订单状态"}
        sections = {("Page", "orders"): page_design_fields(entry, dependency="first", dependency_path=path),
                    ("Shared Module", "first"): module}
        with TemporaryDirectory() as directory:
            kwargs = dict(page_ids=["orders"], page_api_keys={"orders": []}, api_keys=[])
            self.assertEqual(len(compile_design(directory, sections, **kwargs)), 2)
            cases = [
                {**sections, ("Shared Module", "second"): module},
                {**sections, ("Shared Module", "first"): {**module, "Dependencies": "| first |"}},
                {**sections, ("Shared Module", "first"): {**module, "Files": f"| {entry} | modify | 越权 |"}},
            ]
            for candidate in cases:
                with self.assertRaises(ValueError):
                    compile_design(directory, candidate, **kwargs)

    def test_transitive_dependency_protects_outside_page_and_keeps_unused_modules(self):
        """范围外页面间接依赖底层模块，取消当前页引用不影响其他页面或模块。"""
        catalog = ("Shared Module", "task-catalog")
        adapter = ("Shared Module", "catalog-adapter")
        gantt = ("Page", "gantt")
        listing = ("Page", "listing")
        path = "frontend/src/constants/taskCatalog.ts"
        hook = "frontend/src/hooks/useCatalog.ts"
        base = {
            catalog: {"Files": f"| {path} | add | 任务目录 |",
                      "Contract": f"- 公开接口：`{path}` → `TASKS` — 只读任务列表。"},
            adapter: {"Files": f"| {hook} | add | 任务加载 |", "Dependencies": "| task-catalog |",
                      "Contract": f"- 公开接口：`{hook}` → `useCatalog`"},
            listing: page_design_fields("frontend/src/pages/Listing/index.tsx", dependency="catalog-adapter"),
            gantt: page_design_fields("frontend/src/pages/Gantt/index.tsx", dependency="catalog-adapter"),
        }
        replacement = {key: value for key, value in base[gantt].items() if key not in {"Dependencies", "Imports"}}
        fingerprints = {"gantt": "current-input"}
        with self.assertRaisesRegex(ValueError, "范围之外"):
            _merge(base, {gantt: base[gantt], catalog: {**base[catalog], "Contract": base[catalog]["Contract"] + "已变更。"}},
                   fingerprints)
        with self.assertRaisesRegex(ValueError, "范围之外"):
            _merge(base, {gantt: base[gantt], catalog: {**base[catalog], "Contract": base[catalog]["Contract"].replace("TASKS", "NEXT")}},
                   fingerprints)
        with self.assertRaisesRegex(ValueError, "范围外页面 listing 失去依赖"):
            _merge(base, {gantt: base[gantt], adapter: {**base[adapter], "Dependencies": "none"}}, fingerprints)
        merged = _merge(base, {gantt: replacement}, fingerprints)
        self.assertEqual(merged[listing], base[listing])
        self.assertEqual(merged[catalog], base[catalog])
        self.assertNotIn("### 依赖", render_design({gantt: merged[gantt]}))
        # 两个页面均解除引用后仍保留模块内容，编译只选择本轮页面真正依赖的模块。
        empty = _merge(merged, {listing: replacement | {"Files": base[listing]["Files"]}}, {"listing": "next-input"})
        with TemporaryDirectory() as directory:
            slices = compile_design(directory, empty, page_ids=["gantt", "listing"], api_keys=[],
                                    page_api_keys={"gantt": [], "listing": []})
        self.assertEqual(set(slices), {"page:gantt", "page:listing"})
        self.assertEqual(empty[catalog], base[catalog])

    def test_read_only_echo_keeps_original_contract_but_not_write_access(self):
        """只读复述保留正式契约，真实的公开接口、依赖或写操作变动不能借此越过保护。"""
        shared = ("Shared Module", "catalog")
        page = ("Page", "orders")
        path = "frontend/src/constants/catalog.ts"
        previous = {"Files": f"| {path} | add | 目录 |",
                    "Contract": f"共享目录\n- 公开接口：`{path}` → `ITEMS` — 只读。"}
        base = {shared: previous, page: page_design_fields("frontend/src/pages/Orders/index.tsx", dependency="catalog"),
                ("Page", "listing"): page_design_fields("frontend/src/pages/Listing/index.tsx", dependency="catalog")}
        echo = {"Files": f"| {path} | reuse | 引用目录 |",
                "Contract": previous["Contract"].replace("共享目录", "用于展示").replace("只读", "列表展示")}
        merged = _merge(base, {page: base[page], shared: echo}, {"orders": "fp"})
        self.assertEqual(merged[shared], {**previous, "Files": f"| {path} | reuse | 目录 |"})
        for change in ({"Files": echo["Files"].replace("reuse", "modify")},
                       {"Contract": previous["Contract"].replace("ITEMS", "OTHER")},
                       {"Dependencies": "| api:orders:list |"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "范围之外"):
                _merge(base, {page: base[page], shared: {**echo, **change}}, {"orders": "fp"})

    def test_failed_plan_replace_rolls_back_design(self):
        """真实 Markdown 原子替换后若计划发布失败，恢复字节及原换行。"""
        with TemporaryDirectory() as directory:
            with replace_design_on_commit(directory, "old\r\n"):
                pass
            with self.assertRaises(OSError), replace_design_on_commit(directory, "candidate\n"):
                raise OSError("test plan failure")
            self.assertEqual(read_design(directory), "old\r\n")
            self.assertIsNone(read_design(directory, pending=True))

    def test_parser_requires_machine_sections(self):
        """拒绝历史章节重复和自由文本伪装的 Markdown 合同。"""
        text = render_design({("Page", "orders"): page_design_fields("frontend/src/pages/Orders/index.tsx")})
        self.assertEqual(len(parse_design(text)), 1)
        with self.assertRaises(ValueError):
            parse_design(text + text.split("\n", 1)[1])


class FrontendDesignServiceTests(PlanningAdapterFixture):
    """覆盖真实业务门禁后的模型失败、取消及跳过。"""

    async def test_invalid_file_operations_and_conflicts_still_retry(self):
        """复用证据、路径、写入范围和归属冲突仍沿模型反馈重试。"""
        _ready_template(self.workspace)
        module_path = "frontend/src/constants/orderStatus.ts"
        module_file = Path(self.workspace) / module_path
        module_file.parent.mkdir(parents=True, exist_ok=True)
        module_file.write_text("export const ORDER_STATUS = 'ready';", encoding="utf-8")
        context = _assemble_planning_context(self._state(execution_scope()))
        cases = (
            ("frontend/src/constants/missing.ts", "reuse", False, "设计操作与真实文件状态不符"),
            (module_path, "delete", False, "超出职责或受模板管理"),
            ("frontend/src/constants/../orderStatus.ts", "modify", False, "路径不规范"),
            ("frontend/src/constants/menus.ts", "modify", False, "平台受管文件"),
            ("frontend/src/apis/orders.ts", "modify", False, "超出职责或受模板管理"),
            (module_path, "add", True, "文件重复归属"),
        )
        for path, action, duplicate, error in cases:
            with self.subTest(path=path, action=action, duplicate=duplicate):
                def invalid_first_attempt(sections, data):
                    """首轮触发单项校验，重试时使用正常页面设计。"""
                    if data["validationFeedback"]:
                        return
                    page = sections[("Page", "orders")]
                    page["Dependencies"] = "| order-status |"
                    module = {"Files": f"| {path} | {action} | 订单状态 |", "Dependencies": "none",
                              "Contract": f"- 公开接口：`{path}` → `ORDER_STATUS`"}
                    sections[("Shared Module", "order-status")] = module
                    if duplicate:
                        page["Dependencies"] += "\n| other-status |"
                        sections[("Shared Module", "other-status")] = module

                model = SimpleFrontendDesignModel(self.workspace, invalid_first_attempt)
                with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
                    await prepare_frontend_design(context, None, self.policy)
                self.assertEqual(len(model.calls), 2)
                self.assertIn(error, model.calls[1]["validationFeedback"])
                self.assertIn(path, model.calls[1]["previousCandidate"])

    async def test_invalid_cached_design_uses_same_generation_loop(self):
        """已有设计指纹匹配但章节校验失败时，带上诊断重新生成，正式稿保持不变。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        model = SimpleFrontendDesignModel(self.workspace)
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            original = await prepare_frontend_design(context, None, self.policy)
            sections = parse_design(original.markdown)
            sections[("Page", "orders")]["Verification"] = "暂无"
            invalid = render_design(sections)
            with replace_design_on_commit(self.workspace, invalid):
                pass
            repaired = await prepare_frontend_design(context, None, self.policy)
        self.assertIn("缺少必需设计内容", model.calls[-1]["validationFeedback"])
        self.assertEqual(repaired.markdown, original.markdown)
        self.assertEqual(read_design(self.workspace), invalid)

    async def test_design_failures_are_not_missing_api_clarifications(self):
        """真实契约冲突才回到规划，格式重试耗尽和模型故障留在任务生成。"""
        _ready_template(self.workspace)
        for response, count, status, message in (
            ("invalid", 4, "failed", "自动修复未通过"),
            (ValueError("模型请求无效"), 1, "failed", "模型调用失败"),
            ("正式 API 契约冲突：缺少正式查询接口", 1, "requires_user_input", "修订并确认正式技术规划"),
        ):
            model = AsyncMock()
            if isinstance(response, Exception):
                model.ainvoke.side_effect = response
            else:
                model.ainvoke.return_value.content = response
            with self.subTest(message=message), patch(
                "app.services.frontend_implementation_design.create_chat_model", return_value=model,
            ):
                result = await _prepare_planning_context(self._state(execution_scope()), None, self.policy)
                self.assertEqual(model.ainvoke.await_count, count)
                self.assertEqual(result["status"], status)
                if status == "failed":
                    self.assertEqual(result["clarification"], {})
                    self.assertIn(message, result["error"])
                else:
                    self.assertEqual(result["clarification"]["mode"], "api_contract_consistency_error")
                    self.assertIn(message, result["clarification"]["message"])

    async def test_format_retry_is_bounded_and_leaves_no_pending(self):
        """模型格式连续错误时只尝试四次，不落可确认的候选。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        model = AsyncMock()
        model.ainvoke.return_value.content = "invalid"
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            with self.assertRaises(ValueError):
                await prepare_frontend_design(context, None, self.policy)
        self.assertEqual(model.ainvoke.await_count, 4)
        self.assertIsNone(read_design(self.workspace, pending=True))

    async def test_upstream_api_errors_do_not_run_model(self):
        """页面映射缺失、字段缺失或正式 Endpoint 已删除时在模型前终止。"""
        _ready_template(self.workspace)
        for defect, error in (
            ("missing_page", "正式页面 API 映射缺失"),
            ("missing_field", "API 映射缺失或无效"),
            ("deleted_api", "正式 API 契约冲突"),
        ):
            context = _assemble_planning_context(self._state(execution_scope()))
            pages = context.project_plan["page_implementation_contracts"]
            page = next(page for page in pages if page["pageId"] == "orders")
            if defect == "missing_page":
                pages.remove(page)
            elif defect == "missing_field":
                del page["requiredEndpointIds"]
            else:
                page["requiredEndpointIds"] = ["orders.deleted"]
            with self.subTest(defect=defect), patch("app.services.frontend_implementation_design.create_chat_model") as model:
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_frontend_design(context, None, self.policy)
                model.assert_not_called()

    async def test_model_reported_contract_conflict_uses_planning_error(self):
        """明确报告的契约冲突阻断设计，也不消耗格式重试。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        model = AsyncMock()
        model.ainvoke.return_value.content = "正式 API 契约冲突：orders 缺少正式的取消订单接口"
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            with self.assertRaisesRegex(ValueError, "请先修订并确认正式技术规划"):
                await prepare_frontend_design(context, None, self.policy)
        self.assertEqual(model.ainvoke.await_count, 1)
        self.assertIsNone(read_design(self.workspace, pending=True))

    async def test_cancellation_propagates_without_candidate(self):
        """模型取消沿原规划路径传播，候选文件从未提交。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        model = AsyncMock()
        model.ainvoke.side_effect = asyncio.CancelledError
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            with self.assertRaises(asyncio.CancelledError):
                await prepare_frontend_design(context, None, self.policy)
        self.assertIsNone(read_design(self.workspace, pending=True))

    async def test_endpoint_scope_does_not_call_model(self):
        """仅接口开发保持原规划路径。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state({"type": "endpoint", "apiContractId": "orders-api", "targetId": "orders.list"}))
        with patch("app.services.frontend_implementation_design.create_chat_model") as model:
            self.assertIsNone(await prepare_frontend_design(context, None, self.policy))
        model.assert_not_called()

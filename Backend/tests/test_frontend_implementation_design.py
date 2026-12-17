"""验证 Markdown 设计增量、作用域与失败后的确认一致性。"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from app.graph.nodes.task_planning_adapter import _assemble_planning_context
from app.services.frontend_design_contracts import compile_design, design_source_path
from app.services.frontend_implementation_design import prepare_frontend_design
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
                  "Consumers": "| orders |", "Contract": "订单状态"}
        sections = {("Page", "orders"): page_design_fields(entry, dependency="first", dependency_path=path),
                    ("Shared Module", "first"): module}
        with TemporaryDirectory() as directory:
            kwargs = dict(page_ids=["orders"], known_pages=["orders"], api_keys=[])
            self.assertEqual(len(compile_design(directory, sections, **kwargs)), 2)
            cases = [
                {**sections, ("Shared Module", "second"): module},
                {**sections, ("Shared Module", "first"): {**module, "Dependencies": "| first |"}},
                {**sections, ("Shared Module", "first"): {**module, "Files": f"| {entry} | modify | 越权 |"}},
            ]
            for candidate in cases:
                with self.assertRaises(ValueError):
                    compile_design(directory, candidate, **kwargs)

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
            (module_path, "reuse", False, "缺少可核验的已完成实现"),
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
                              "Consumers": "| orders |", "Contract": f"- 公开接口：`{path}` → `ORDER_STATUS`"}
                    sections[("Shared Module", "order-status")] = module
                    if duplicate:
                        page["Dependencies"] += "\n| other-status |"
                        sections[("Shared Module", "other-status")] = module

                model = SimpleFrontendDesignModel(self.workspace, invalid_first_attempt)
                with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
                    await prepare_frontend_design(context, None, self.policy)
                self.assertEqual(len(model.calls), 2)
                self.assertIn(error, model.calls[1]["validationFeedback"])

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

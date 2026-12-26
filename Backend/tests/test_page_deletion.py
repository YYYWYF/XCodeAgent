"""开发阶段页面删除的回归：预演只读、执行精确、其它路由不受影响。

删除一个页面只改变计划目录，基线里已生成的页面代码与设计稿不会自己消失；
本模块把清理做成确定性操作，并由用户确认后才执行。
"""

import json
import tempfile
import unittest
from unittest.mock import patch
from tests.deletion_workspace import apply_files, write_product, write_technical
from pathlib import Path

from app.services.page_deletion import (
    page_directory_name,
    preview_page_deletion,
)

_ROUTES = """export const PAGE_ROUTES = [
  // DEVAGENTSTUDIO_BUSINESS_ROUTES_START
  {
    path: "home",
    label: "欢迎页",
  },
  {
    path: "cancel_completed",
    label: "已完成界面",
  },
  {
    path: "card_return",
    label: "门禁卡归还页面",
  },
  // DEVAGENTSTUDIO_BUSINESS_ROUTES_END
];
"""


class PageDeletionTests(unittest.TestCase):
    """以真实目录结构验证预演与删除，不触碰计划产物。"""

    def setUp(self) -> None:
        """准备一个含两个页面、一条设计稿和变更快照的最小工作区。"""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.root = self.workspace
        (self.root / "frontend/src/pages/CancelCompleted").mkdir(parents=True)
        (self.root / "frontend/src/pages/CancelCompleted/index.tsx").write_text("export default () => null", encoding="utf-8")
        (self.root / "frontend/src/pages/CardReturn").mkdir(parents=True)
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text(
            "const target = '/page/cancel-completed?id=3'; navigate(target)", encoding="utf-8"
        )
        (self.root / "frontend/src/constants").mkdir(parents=True)
        (self.root / "frontend/src/constants/routes.tsx").write_text(_ROUTES, encoding="utf-8")
        (self.root / ".devagentstudio/ui-design/pages/CancelCompleted").mkdir(parents=True)
        (self.root / ".devagentstudio/plans").mkdir(parents=True)
        write_product(self.root, {"cancel_completed": "已完成界面", "card_return": "门禁卡归还页面"})
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({"pages": {"cancel_completed": "deleted", "card_return": "modified"}}), encoding="utf-8"
        )

    def test_page_id_maps_to_directory_name(self) -> None:
        """目录名规则与前端 `pageDirectoryFromPath` 一致。"""

        self.assertEqual(page_directory_name("cancel_completed"), "CancelCompleted")
        self.assertEqual(page_directory_name("home"), "Home")

    def test_preview_lists_targets_without_touching_files(self) -> None:
        """预演只读：列出目录、路由与引用，不修改任何文件。"""

        before = (self.root / "frontend/src/constants/routes.tsx").read_text(encoding="utf-8")
        preview = preview_page_deletion(self.root, "cancel_completed")

        self.assertEqual(preview.page_label, "已完成界面")
        self.assertEqual(
            preview.directories,
            ["frontend/src/pages/CancelCompleted", ".devagentstudio/ui-design/pages/CancelCompleted"],
        )
        self.assertEqual(len(preview.route_entries), 1)
        # 其它页面里对该页面的引用只报告，不自动改写。
        self.assertEqual(preview.referenced_by, ["frontend/src/pages/CardReturn/index.tsx"])
        self.assertTrue(preview.removable)
        self.assertEqual((self.root / "frontend/src/constants/routes.tsx").read_text(encoding="utf-8"), before)
        self.assertTrue((self.root / "frontend/src/pages/CancelCompleted").is_dir())

    def test_delete_removes_only_that_page(self) -> None:
        """执行后目标目录与路由条目消失，其它页面与路由保持完好。"""

        with self.assertRaisesRegex(ValueError, "引用"):
            apply_files(self.root, "cancel_completed")
        self.assertTrue((self.root / "frontend/src/pages/CancelCompleted/index.tsx").exists())
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text("export default () => null", encoding="utf-8")
        result = apply_files(self.root, "cancel_completed")

        self.assertEqual(len(result["directories"]), 2)
        self.assertFalse((self.root / "frontend/src/pages/CancelCompleted").exists())
        self.assertFalse((self.root / ".devagentstudio/ui-design/pages/CancelCompleted").exists())
        routes = (self.root / "frontend/src/constants/routes.tsx").read_text(encoding="utf-8")
        self.assertNotIn("cancel_completed", routes)
        self.assertIn('path: "home"', routes)
        self.assertIn('path: "card_return"', routes)
        # 其它页面文件不被删除。
        self.assertTrue((self.root / "frontend/src/pages/CardReturn/index.tsx").is_file())

    def test_repeat_delete_reports_nothing_removable(self) -> None:
        """已清理过的页面再次预演时不可删，避免空操作被当成成功。"""

        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text("export default () => null", encoding="utf-8")
        apply_files(self.root, "cancel_completed")
        self.assertFalse(preview_page_deletion(self.root, "cancel_completed").removable)


if __name__ == "__main__":
    unittest.main()


class DeletePageNodeTests(unittest.TestCase):
    """开发阶段点击已删除页面时，图入口应转入删除节点而不是常规开发。"""

    def setUp(self) -> None:
        """复用上面的最小工作区，并补上快照与计划。"""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in ("frontend/src/pages/CancelCompleted", "frontend/src/pages/CardReturn",
                         "frontend/src/constants", ".devagentstudio/plans",
                         ".devagentstudio/ui-design/pages/CancelCompleted"):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        (self.root / "frontend/src/pages/CancelCompleted/index.tsx").write_text("x", encoding="utf-8")
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text("y", encoding="utf-8")
        (self.root / "frontend/src/constants/routes.tsx").write_text(_ROUTES, encoding="utf-8")
        write_product(self.root, {"cancel_completed": "已完成界面", "card_return": "门禁卡归还页面"})
        # 门禁还要读已确认的技术规划（接口/实体目录），这里给一份最小可用版本。
        write_technical(self.root, {"confirmation_status": "confirmed", "entities": [], "api_contracts": [],
                                    "pages": [{"pageId": "cancel_completed"}, {"pageId": "card_return"}]})
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({"pages": {"cancel_completed": "deleted", "card_return": "modified"}}), encoding="utf-8"
        )
        # 删除节点要读测试门禁，因此需要一份真实的 lifecycle 快照。
        from app.domain.application_lifecycle import ApplicationLifecycleStage, ApplicationLifecycleStatus
        from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle

        lifecycle = create_application_lifecycle(application_id="test", application_name="测试")
        write_application_lifecycle(self.root, lifecycle)

    def _state(self, page_id: str) -> dict:
        """构造一次页面开发请求的最小状态。"""

        from app.services.development_deletion import deletion_preview
        return {
            "workspace": str(self.root),
            "deletion_digest": deletion_preview(self.root, page_id)["digest"] if page_id == "cancel_completed" else "",
            "selectedPageId": page_id,
            "active_run_id": f"delete-{page_id}",
            "active_thread_id": f"delete-thread-{page_id}",
            "build_execution_scope": {"type": "page", "targetId": page_id},
        }

    def test_route_sends_deleted_page_to_delete_node(self) -> None:
        """已删除页面走删除节点，未删除页面仍走常规开发门禁。"""

        from app.graph.workflow import route_workflow_start

        self.assertEqual(route_workflow_start(self._state("cancel_completed")), "delete_development_page")
        self.assertEqual(route_workflow_start(self._state("card_return")), "api_design_readiness_gate")

    def test_delete_node_removes_artifacts_and_opens_test_gate(self) -> None:
        """删除节点清掉代码 / 设计稿 / 路由；其余产物未完成时结束本轮开发。"""

        from app.graph.nodes.development_readiness import delete_development_page

        update = delete_development_page(self._state("cancel_completed"))

        self.assertEqual(update["status"], "completed")
        self.assertEqual(update["build_summary"]["status"], "completed")
        # 夹具里 card_return 尚未开发完成，门禁未通过时本轮开发到删除为止。
        self.assertEqual(update["integration_next_action"], "end")
        self.assertFalse((self.root / "frontend/src/pages/CancelCompleted").exists())
        self.assertFalse((self.root / ".devagentstudio/ui-design/pages/CancelCompleted").exists())
        routes = (self.root / "frontend/src/constants/routes.tsx").read_text(encoding="utf-8")
        self.assertNotIn("cancel_completed", routes)
        self.assertIn('path: "card_return"', routes)

    def test_delete_node_is_idempotent(self) -> None:
        """重复进入时不报错，也不重复计数。"""

        from app.graph.nodes.development_readiness import delete_development_page

        delete_development_page(self._state("cancel_completed"))
        again = delete_development_page(self._state("cancel_completed"))

        self.assertEqual(again["deleted_page_result"]["directories"], [])
        self.assertEqual(again["deleted_page_result"]["routeEntries"], [])
        self.assertEqual(again["status"], "completed")

    def test_deletion_requires_current_action_and_digest(self) -> None:
        """普通开发动作不得进入待删除目标，删除也不能越过确认或作用于存活页面。"""
        from app.services.page_development_request import page_development_inputs

        target = {"pageId": "cancel_completed"}
        for request in ({"action": "generate", **target}, {"action": "delete", **target},
                        {"action": "delete", "pageId": "card_return", "deletionDigest": "1" * 64}):
            with self.assertRaises(ValueError):
                page_development_inputs(str(self.root), request)
        digest = self._state("cancel_completed")["deletion_digest"]
        phase, fields = page_development_inputs(str(self.root), {"action": "delete", **target, "deletionDigest": digest})
        self.assertEqual(phase, "delete_development_page")
        self.assertEqual(fields["deletion_digest"], digest)

    def test_windows_reparse_point_rejected_before_deletion(self) -> None:
        """模拟 Windows 连接点属性，确认底层目录不会被当成普通目录清理。"""
        import stat
        from types import SimpleNamespace
        from app.services.development_deletion import checked_path

        directory = self.root / "frontend/src/pages/CancelCompleted"
        metadata = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(Path, "lstat", return_value=metadata), self.assertRaisesRegex(ValueError, "链接"):
            checked_path(self.root.resolve(), directory.resolve())
        self.assertTrue((directory / "index.tsx").exists())

    def test_changed_preview_is_rejected_and_links_block_until_retry(self) -> None:
        """确认过期不写文件，残留 URL、菜单与组件导入阻断完成，修正后允许重试。"""
        from app.graph.nodes.development_readiness import delete_development_page
        state = self._state("cancel_completed")
        new_file = self.root / "frontend/src/pages/CancelCompleted/notes.ts"
        new_file.write_text("export const edited = true", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "删除范围已变化"):
            delete_development_page(state)
        self.assertTrue(new_file.exists())
        menu = self.root / "frontend/src/constants/menu.ts"
        menu.write_text("export const path = '/page/cancel-completed'", encoding="utf-8")
        other = self.root / "frontend/src/pages/CardReturn/index.tsx"
        other.write_text("import Page from '@/pages/CancelCompleted'", encoding="utf-8")
        result = delete_development_page(self._state("cancel_completed"))["deleted_page_result"]
        self.assertFalse(result["completed"])
        self.assertTrue(new_file.exists())
        self.assertIn("cancel_completed", (self.root / "frontend/src/constants/routes.tsx").read_text(encoding="utf-8"))
        self.assertEqual(result["referencedBy"], ["frontend/src/constants/menu.ts", "frontend/src/pages/CardReturn/index.tsx"])
        menu.write_text("export const path = '/page/cancel-completed-history'", encoding="utf-8")
        other.write_text("export default () => null", encoding="utf-8")
        self.assertTrue(delete_development_page(self._state("cancel_completed"))["deleted_page_result"]["completed"])

    def test_nested_route_reference_protects_page(self) -> None:
        """按实际前缀和父级菜单识别深层链接，只移除叶节点。"""
        from app.graph.nodes.development_readiness import delete_development_page
        routes = self.root / "frontend/src/constants/routes.tsx"
        original = ("export const PAGE_ROUTE = 'portal';\r\nexport const PAGE_ROUTES = ["
                    "{path: 'admin', children: [{path:'cancel_completed'}, {path:'card_return'}]}];")
        routes.write_bytes(original.encode())
        caller = self.root / "frontend/src/pages/CardReturn/index.tsx"
        caller.write_bytes(b"navigate('/portal/admin/cancel-completed?from=detail')")
        blocked = delete_development_page(self._state("cancel_completed"))
        self.assertFalse(blocked["deleted_page_result"]["completed"])
        self.assertEqual(routes.read_bytes(), original.encode())
        caller.write_bytes(b"// navigate('/portal/admin/cancel-completed')")
        delete_development_page(self._state("cancel_completed"))
        self.assertEqual(routes.read_bytes(), original.replace("{path:'cancel_completed'},", "").encode())

    def test_only_confirmed_pending_pages_can_be_deleted_together(self) -> None:
        """互相跳转的两页需重新确认扩大后的范围，一次提交两份完成回执。"""
        from app.graph.nodes.development_readiness import delete_development_page
        from app.services.development_deletion import deletion_preview
        pages = self.root / "frontend/src/pages"
        (pages / "CancelCompleted/index.tsx").write_bytes(b"navigate('/page/card-return')")
        (pages / "CardReturn/index.tsx").write_bytes(b"navigate('/page/cancel-completed')")
        single = self._state("cancel_completed")
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({"pages": {"cancel_completed": "deleted", "card_return": "deleted"}}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "删除范围已变化"):
            delete_development_page(single)
        preview = deletion_preview(self.root, "cancel_completed")
        self.assertEqual(preview["alsoDeletes"], ["门禁卡归还页面"])
        self.assertEqual(preview["referencedBy"], [])
        state = self._state("cancel_completed")
        with self.assertRaisesRegex(ValueError, "确认一起删除"):
            delete_development_page(state)
        self.assertEqual(len(list(pages.iterdir())), 2)
        result = delete_development_page({**state, "confirm_related_deletion": True})
        self.assertEqual(result["phase"], "test_phase_confirmation")
        self.assertFalse(list(pages.iterdir()))
        routes = (self.root / "frontend/src/constants/routes.tsx").read_bytes()
        self.assertIn(b"home", routes)
        self.assertNotIn(b"card_return", routes)
        self.assertNotIn(b"cancel_completed", routes)

    def test_new_reference_during_cleanup_prevents_completion(self) -> None:
        """分析后新出现的引用会阻止登记，恢复清理目标且不覆盖新引用。"""
        from app.graph.nodes.development_readiness import delete_development_page
        from app.services.development_deletion import deletion_overview
        from app.services.deletion_transaction import _atomic_replace

        routes = self.root / "frontend/src/constants/routes.tsx"
        caller = self.root / "frontend/src/pages/CardReturn/index.tsx"
        original = routes.read_bytes()

        def edit_during_write(path, content, *, mode):
            """只在真正改路由时模拟另一个编辑器同时写入。"""
            _atomic_replace(path, content, mode=mode)
            if path == routes.resolve() and content != original:
                caller.write_bytes(b"navigate('/page/cancel-completed')")

        with patch("app.services.deletion_transaction._atomic_replace", side_effect=edit_during_write):
            with self.assertRaisesRegex(ValueError, "其他源码发生变化"):
                delete_development_page(self._state("cancel_completed"))
        self.assertEqual(routes.read_bytes(), original)
        self.assertTrue((self.root / "frontend/src/pages/CancelCompleted/index.tsx").exists())
        overview = deletion_overview(self.root, "cancel_completed")
        self.assertEqual(overview["deletion"]["referencedBy"], ["frontend/src/pages/CardReturn/index.tsx"])
        self.assertEqual([task["status"] for task in overview["tasks"]], ["blocked", "pending", "pending"])

    def test_failed_progress_write_rolls_back_files_and_empty_directories(self) -> None:
        """进度登记失败时，恢复所有文件的原始字节及空目录。"""
        from app.graph.nodes.development_readiness import delete_development_page
        entry = self.root / "frontend/src/pages/CancelCompleted/index.tsx"
        entry.write_bytes(b"export default 'ok'\r\n")
        routes = self.root / "frontend/src/constants/routes.tsx"
        original = routes.read_bytes()
        with patch("app.services.development_artifacts.complete_scope_target_development", side_effect=OSError):
            with self.assertRaises(OSError):
                delete_development_page(self._state("cancel_completed"))
        self.assertEqual(routes.read_bytes(), original)
        self.assertEqual(entry.read_bytes(), b"export default 'ok'\r\n")
        self.assertTrue((self.root / ".devagentstudio/ui-design/pages/CancelCompleted").is_dir())
        self.assertFalse((self.root / ".devagentstudio/runtime/development-deletion").exists())

    def test_interruption_preserves_edits_and_committed_receipts(self) -> None:
        """中断后先保护外部修改，恢复后可重试，完成登记后的中断不反向恢复。"""
        from app.graph.nodes.development_readiness import delete_development_page
        from app.services.deletion_transaction import recover_deletion
        entry = self.root / "frontend/src/pages/CancelCompleted/index.tsx"
        routes = self.root / "frontend/src/constants/routes.tsx"
        original = routes.read_bytes()
        with patch("app.services.development_artifacts.complete_scope_target_development", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                delete_development_page(self._state("cancel_completed"))
        self.assertFalse(entry.exists())
        pending = routes.read_bytes()
        routes.write_bytes(pending + b"// user edit")
        with self.assertRaisesRegex(ValueError, "恢复冲突"):
            recover_deletion(self.root)
        self.assertEqual(routes.read_bytes(), pending + b"// user edit")
        self.assertFalse(entry.exists())
        routes.write_bytes(pending)
        recover_deletion(self.root)
        self.assertEqual(routes.read_bytes(), original)
        self.assertTrue(entry.is_file())
        with patch("app.services.deletion_transaction._discard", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                delete_development_page(self._state("cancel_completed"))
        recover_deletion(self.root)
        self.assertFalse(entry.exists())
        self.assertEqual(routes.read_bytes(), pending)

    def test_delete_node_opens_test_gate_when_all_others_completed(self) -> None:
        """其余产物全部完成时，删除后应产出可确认的测试门，而不是直接结束。"""

        from app.graph.nodes.development_readiness import delete_development_page
        from app.services.application_lifecycle import start_workbench_execution
        from app.services.development_artifacts import complete_initial_development

        # 把唯一剩余页面标成已完成且未变更，使门禁放行。
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({"pages": {"cancel_completed": "deleted", "card_return": "unchanged"}}), encoding="utf-8"
        )
        start_workbench_execution(
            self.root, scope="page", target_id="card_return", page_id="card_return",
            thread_id="thread-card-return", run_id="run-card-return",
            phase="api_design_readiness_gate", initial_development_entry=True,
        )
        complete_initial_development(self.root, run_id="run-card-return")

        update = delete_development_page(self._state("cancel_completed"))

        self.assertEqual(update["phase"], "test_phase_confirmation")
        self.assertEqual(update["status"], "requires_user_input")
        self.assertEqual(update["clarification"]["mode"], "test_phase_confirmation")
        self.assertEqual(update["integration_next_action"], "await_user_input")

    def test_page_cleanup_guides_pending_endpoint_deletion_before_tests(self) -> None:
        """页面删完但接口仍待删除时，结束本次开发并交接接口，不弹测试确认。"""

        from app.graph.nodes.development_readiness import delete_development_page
        from app.workspace.technical_plan_documents import read_technical
        plan_path = self.root / ".devagentstudio/plans/technical-plan.json"
        plan = read_technical(plan_path).plan
        plan["api_contracts"] = [{"id": "return_api", "endpoints": [{"id": "submit"}]}]
        write_technical(self.root, plan)
        snapshot_path = self.root / ".devagentstudio/development-change-snapshot.json"
        snapshot_path.write_text(json.dumps({
            "pages": {"cancel_completed": "deleted", "card_return": "modified"},
            "endpoints": {"return_api": {"submit": "deleted"}},
        }))
        # 另一个页面已开发完成；待删除接口也曾被记录为“已重做”，模拟二次修订前的旧证据。
        from app.services.application_lifecycle import (
            load_application_lifecycle,
            start_workbench_execution,
            write_application_lifecycle,
        )
        from app.services.development_artifacts import complete_initial_development
        from app.services.development_change_snapshot import write_change_snapshot

        start_workbench_execution(
            self.root, scope="page", target_id="card_return", page_id="card_return",
            thread_id="thread-card-return", run_id="run-card-return",
            phase="api_design_readiness_gate", initial_development_entry=True,
        )
        complete_initial_development(self.root, run_id="run-card-return")
        start_workbench_execution(
            self.root, scope="endpoint", target_id="submit", api_contract_id="return_api",
            page_id="card_return",
            thread_id="thread-submit", run_id="run-submit",
            phase="api_design_readiness_gate", initial_development_entry=True,
        )
        complete_initial_development(self.root, run_id="run-submit")
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.extensions = {
            **(lifecycle.extensions or {}),
            "redevelopedChangedTargets": ["page:card_return", "endpoint:return_api:submit"],
        }
        write_application_lifecycle(self.root, lifecycle)
        # 新快照确认时必须作废旧快照的已重做记录，否则待删除接口会被门禁误判为未变更。
        write_change_snapshot(
            self.root,
            product_plan={"pages": [
                {"pageId": "cancel_completed", "_change_status": "deleted"},
                {"pageId": "card_return"},
            ]},
            technical_plan={
                "pages": [
                    {"pageId": "cancel_completed", "_change_status": "deleted"},
                    {"pageId": "card_return", "_change_status": "modified"},
                ],
                "entities": [],
                "api_contracts": [{
                    "id": "return_api",
                    "_change_status": "modified",
                    "endpoints": [{"id": "submit", "_change_status": "deleted"}],
                }],
            },
        )
        update = delete_development_page(self._state("cancel_completed"))
        self.assertEqual(update["status"], "completed")
        self.assertEqual(update["integration_next_action"], "end")
        self.assertEqual(update["clarification"]["mode"], "development_target_selection")
        blockers = update["clarification"]["testEntryGate"]["blockers"]
        self.assertTrue(any(target.get("endpointId") == "submit" for target in blockers))
        self.assertTrue(update["deleted_page_result"]["completed"])

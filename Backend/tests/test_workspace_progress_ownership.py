"""内部源码扫描只能更新所属 Workflow 节点的活动详情。"""

import tempfile
import unittest
from unittest.mock import patch

from app.graph.nodes.workspace_inspection import inspect_workspace, scan_workspace_code
from app.services.build_restart import refresh_build_workspace
from app.services.code_graph.models import CodeGraphProgress


class WorkspaceProgressOwnershipTests(unittest.TestCase):
    """隔离代码图服务，保留真实扫描回调与各入口的进度归属。"""

    def scan(self, action):
        """在临时工作区执行真实入口并收集其 Graph custom 进度。"""
        snapshot = {"workspace_revision": "current", "code_graph": {"status": "ready"}}
        events = []

        def inspect_service(_root, *, cache_root, code_graph_provider, on_progress):
            """模拟一次代码图扫描活动，避免真实 Provider 是否可用影响回归。"""
            on_progress(CodeGraphProgress(stage="index", status="indexing", message="正在扫描源码"))
            return snapshot, str(cache_root / "snapshot.json"), False

        with tempfile.TemporaryDirectory() as workspace, \
                patch("app.graph.nodes.workspace_inspection.inspect_workspace_service", side_effect=inspect_service), \
                patch("app.graph.nodes.workspace_inspection.get_code_graph_manager"), \
                patch("app.graph.nodes.workspace_inspection._stream_writer", return_value=events.append):
            result = action({"workspace": workspace})
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "workspace_inspection.progress")
        self.assertEqual(events[0]["detail"]["stage"], "index")
        return result, events[0]

    def test_standalone_scan_keeps_its_real_node_identity(self):
        """真正的独立扫描仍标记原节点，允许生成和从头开发正常进入规划。"""
        for action, node in [(inspect_workspace, "inspect_workspace"), (scan_workspace_code, "scan_workspace_code")]:
            with self.subTest(node=node):
                result, event = self.scan(action)
                self.assertEqual(event["node_name"], node)
                self.assertEqual(result["phase"], node)
                self.assertEqual(result["timeline"], [node])

    def test_internal_scan_reports_explicit_owner_without_changing_scan_result(self):
        """单测及修复、Build 与规划中的内部扫描归属调用方，扫描结果合同保持原样。"""
        for node in ("unit_test", "unit_test_repair", "build", "prepare_build_tasks", "integration_test"):
            with self.subTest(node=node):
                def action(state):
                    """显式模拟主节点内部调用扫描。"""
                    return inspect_workspace(state, progress_node=node)

                result, event = self.scan(action)
                self.assertEqual(event["node_name"], node)
                self.assertEqual(result["phase"], "inspect_workspace")
                self.assertEqual(result["workspace_revision"], "current")

    def test_build_refresh_keeps_build_progress_and_returns_only_workspace_fields(self):
        """Build 的刷新入口保留开发主步骤，不提交扫描节点的完成状态。"""
        (state, fields), event = self.scan(refresh_build_workspace)
        self.assertEqual(event["node_name"], "build")
        self.assertEqual(state["workspace_revision"], "current")
        self.assertTrue(all(key.startswith("workspace_") for key in fields))
        self.assertNotIn("phase", state)
        self.assertNotIn("status", state)

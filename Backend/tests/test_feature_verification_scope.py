"""跨页功能以最新有效的各页 Build 为准，不依赖单测、会话或开发顺序。"""

import os
from unittest import TestCase
from unittest.mock import patch

from app.graph.nodes.feature_verification import feature_verification, route_feature_verification
from app.services.feature_verification import checklist, current_report
from app.services.feature_verification_scope import verification_scope
from app.services.page_artifact_overview import page_artifact_overview
from app.services.page_development_files import page_development_flow, page_scope
from app.services.page_development_request import page_development_inputs
from app.services.page_task_freshness import page_task_input_digest
from app.workspace.prd_documents import compile_prd, persist_prd
from app.workspace.task_documents import (
    build_execution_record_path, build_task_plan_sha256, write_build_execution_record,
    write_build_run_task_plan_json,
)
from tests import test_page_development as fixtures
from tests.test_feature_verification import call, read, submit


class FeatureScopeTests(TestCase):
    """使用真实产品关联、冻结计划、Build 文件和报告，仅替换模型。"""

    def setUp(self):
        """列表页负责浏览和跳转，详情页只承接共享功能。"""
        self.fixture = fixtures.PageDevelopmentTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root.resolve()
        self.product = self.fixture.product.replace("- 页面跳转", "### 功能 `view` 查看详情\n- 页面跳转")
        self.save_product(self.product)
        self.state = {"workspace": str(self.root)}
        self.sequence = 0
        file = self.root / "frontend/src/pages/Orders/index.tsx"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("export const Orders = () => null", encoding="utf-8")
        client = patch("app.agents.feature_verification.create_chat_model")
        self.model = client.start().return_value.bind_tools.return_value
        self.addCleanup(client.stop)

    def save_product(self, text):
        """用正式写入器生成同版原文与索引。"""
        persist_prd(self.fixture.meta, compile_prd(text, confirmed=True), promote=True)

    def build(self, pid, status="completed", *, stage="finalized", invalid_plan=False):
        """写入不同执行和计划，通过显式间隔模拟跨平台可区分的文件修改时间。"""
        self.sequence += 1
        run_id = f"run-{self.sequence}"
        build_id = f"build-{self.sequence:032x}"
        scope = page_scope(pid)
        # 为每个被验收页面绑定自己生成时的正式输入，不能借用列表页任务。
        unit = f"page:{pid}"
        task = {"id": pid, "unit_id": unit, "status": "completed", "dependencies": [],
                "source_refs": {"page_input_sha256": page_task_input_digest(unit, self.fixture.current_plan)}}
        plan = {**self.fixture.plan, "build_execution_scope": scope, "task_registry": {pid: task},
                "unit_graph": {"nodes": [unit], "edges": []}}
        write_build_run_task_plan_json(self.state, build_run_id=build_id, build_task_plan=plan)
        write_build_execution_record(self.state, {
            "execution_run_id": run_id, "build_run_id": build_id, "build_execution_scope": scope,
            "build_run_plan_sha256": "0" * 64 if invalid_plan else build_task_plan_sha256(plan),
            "execution_stage": stage, "progress": {"build_summary": {"status": status}},
        })
        timestamp = 1800000000 + self.sequence * 10
        os.utime(build_execution_record_path(self.state, run_id), (timestamp, timestamp))
        return build_id

    def verify(self, pid, choice=""):
        """直接使用原验收节点，空选择表示刚结束 Build。"""
        return feature_verification({**self.state, "build_execution_scope": page_scope(pid),
                                     "verification_decision": choice})

    def test_only_ready_features_are_sent_and_shared_result_returns_to_entry(self):
        """列表先完成时不传详情功能，详情页完成后才验收一次，并同步到列表。"""
        first = self.build("orders")
        self.assertEqual(self.verify("orders")["clarification"]["mode"], "feature_verification_confirmation")
        self.model.invoke.assert_not_called()
        self.model.invoke.side_effect = [read(), submit(), read(), submit()]
        self.assertEqual(self.verify("orders", "run")["status"], "completed")
        local = current_report(self.root, "orders")
        self.assertEqual([row.id for row in local.rows], ["browse.sorted"])
        self.assertNotIn("展示选中订单", self.model.invoke.call_args.args[0][1].content)
        self.assertEqual(self.fixture.overview()["page"]["acceptanceCriteria"][1]["waitingFor"], ["另一页面"])
        last = self.build("other")
        self.assertEqual(self.fixture.overview()["flow"]["action"], "unit_test")
        self.assertEqual(self.verify("other")["clarification"]["mode"], "feature_verification_confirmation")
        self.assertEqual(self.verify("other", "run")["status"], "completed")
        report = current_report(self.root, "other")
        self.assertEqual(report.criterionBuilds, {"view.detail": {"orders": first, "other": last}})
        self.assertEqual([row.id for row in report.rows], ["view.detail"])
        context = self.model.invoke.call_args.args[0][1].content
        self.assertIn("订单列表 (orders)", context)
        self.assertIn("另一页面 (other)", context)
        self.assertNotIn("从列表进入详情。", context)
        overview = self.fixture.overview()
        self.assertEqual(overview["page"]["acceptanceCriteria"][1]["result"], "passed")
        self.assertEqual(overview["flow"]["verification"]["id"], local.id)
        self.assertEqual(self.model.invoke.call_count, 4)
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {
                "pageId": "orders", "action": "verify", "verificationDecision": "run"})

    def test_all_deferred_go_to_unit_test_without_skip_or_model(self):
        """逆序开发时先完成的详情页没有可验项目，单测入口立即可用且不会伪造报告。"""
        self.build("other")
        with patch("app.graph.nodes.feature_verification.repair_missing_features") as repair:
            response = self.verify("other")
            self.assertEqual(route_feature_verification(response), "unit_test")
            repair.assert_not_called()
        self.model.invoke.assert_not_called()
        self.assertFalse((self.fixture.meta / "reports/feature-verification").exists())
        self.assertEqual(page_development_flow(self.root, "other", None, None),
                         {"stage": "unit_test", "action": "unit_test", "status": "pending"})
        self.assertEqual(page_development_inputs(str(self.root), {
            "pageId": "other", "action": "unit_test", "unitTestDecision": "run"})[0], "unit_test")
        self.build("orders")
        self.assertEqual(self.verify("orders")["clarification"]["mode"], "feature_verification_confirmation")
        rows, _ = checklist(verification_scope(self.root, "orders"))
        self.assertEqual([row.id for row in rows], ["browse.sorted", "view.detail"])
        self.assertEqual(page_development_flow(self.root, "other", None, None)["action"], "unit_test")
        self.assertEqual(self.verify("orders", "skip")["status"], "completed")
        other = page_artifact_overview(str(self.root), "other")
        self.assertEqual(other["page"]["acceptanceCriteria"][0]["result"], "skipped")
        self.assertNotIn("verificationSkipped", other["flow"])

    def test_rebuilding_one_page_moves_only_its_shared_feature(self):
        """重建详情页即使源码不变也要重验，列表自己的验收结果不丢失。"""
        self.build("other")
        self.build("orders")
        detail = self.root / "frontend/src/pages/Other/index.tsx"
        detail.parent.mkdir(parents=True)
        detail.write_text("export const Detail = () => null", encoding="utf-8")
        self.model.invoke.side_effect = [
            read(), submit(), call("read_source", checking=[2], windows=[{"file": 2, "start": 1, "end": 10}]),
            submit(index=2, ref="E2:1"), read(), submit(),
        ]
        self.assertEqual(self.verify("orders", "run")["status"], "completed")
        old = current_report(self.root, "orders")
        self.assertTrue(old.ready())
        self.build("other", "failed")
        detail.write_text("export const Detail = () => 'detail'", encoding="utf-8")
        self.assertFalse(old.matches_inputs(self.root))
        retained = current_report(self.root, "orders")
        self.assertNotEqual(old.id, retained.id)
        self.assertEqual([row.id for row in retained.rows], ["browse.sorted"])
        self.assertEqual(list(retained.files), ["frontend/src/pages/Orders/index.tsx"])
        self.assertEqual(self.fixture.overview()["page"]["acceptanceCriteria"][1]["waitingFor"], ["另一页面"])
        self.build("other")
        self.assertEqual(self.fixture.overview()["flow"]["action"], "unit_test")
        self.assertEqual(page_development_flow(self.root, "other", None, None)["action"], "verify")
        self.assertEqual(self.verify("other", "run")["status"], "completed")
        self.assertEqual(self.fixture.overview()["page"]["acceptanceCriteria"][1]["result"], "passed")
        self.build("orders")
        self.assertIsNone(current_report(self.root, "other"))
        self.assertEqual(self.fixture.overview()["flow"]["action"], "verify")

    def test_changed_page_no_longer_unlocks_shared_checks(self):
        """关联页业务要求变化后，旧成功记录不再放行跨页验收。"""
        self.build("orders")
        self.build("other")
        self.assertFalse(verification_scope(self.root, "other").waiting)
        self.fixture.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["新的列表要求"]
        self.assertEqual(verification_scope(self.root, "other").waiting, {"view.detail": ["orders"]})

    def test_three_pages_require_latest_valid_success_on_every_page(self):
        """所有显式关联都必须完成，旧成功、任务批次和损坏的计划不能放行。"""
        self.save_product(self.product.replace("# 权限要求", """## 页面 `third` 订单摘要
显示摘要
### 功能 `view` 查看详情
- 信息 `summary` 订单摘要
# 权限要求"""))
        self.build("other")
        self.assertEqual(verification_scope(self.root, "other").waiting, {"view.detail": ["orders", "third"]})
        self.build("orders")
        self.build("orders", stage="batch_committed")
        self.build("third")
        self.assertEqual(verification_scope(self.root, "third").waiting, {"view.detail": ["orders"]})
        self.build("orders", invalid_plan=True)
        self.assertEqual(verification_scope(self.root, "third").waiting, {"view.detail": ["orders"]})
        self.build("orders")
        for pid in ("orders", "other", "third"):
            self.assertEqual(verification_scope(self.root, pid).owners["view.detail"], "orders")
        self.assertEqual(len(verification_scope(self.root, "orders").assigned["view.detail"]), 3)

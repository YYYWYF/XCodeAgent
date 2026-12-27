"""验证真实工作流中的功能验收、只读取证、报告绑定与人工核对边界。"""

import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.feature_verification import source_catalog
from app.graph.nodes.feature_verification import feature_verification
from app.graph.workflow import build_graph, route_build_result
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.feature_verification import checklist, current_report
from app.services.feature_verification_scope import verification_scope
from app.services.page_development_request import page_development_inputs
from app.services.run_workers import RunCancelledError
from app.workspace.prd_documents import compile_prd, persist_prd
from tests import test_page_development as fixtures


def call(name, **args):
    """构造官方模型工具消息，保留工具执行及校验实现。"""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


def read(index=1):
    """定位已注册的真实源码行。"""
    return call("read_source", checking=[index], windows=[{"file": 1, "start": 1, "end": 40}])


def submit(status="implemented", ref="E1:1", index=1):
    """提交一条结论，可以故意替换证据以验证拒绝路径。"""
    return call("submit_verification", results=[{
        "index": index, "status": status, "reason": "已核对列表排序逻辑", "evidence": [ref],
        "guidance": None if status == "implemented" else {
            "title": f"核对第 {index} 项", "items": [{"label": "顺序", "text": "对照两笔订单的创建时间。"}]},
        "cause": ref if status == "missing" else ""}])


class VerificationFixture:
    """为同步和异步测试创建隔离的临时项目，由当前测试统一释放资源。"""

    def setUp(self):
        """准备工作区、页面和只读源码。"""
        fixture = fixtures.PageDevelopmentTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.save_tasks()
        fixture.save_build(completed=True)
        self.fixture = fixture
        self.root = fixture.root.resolve()
        self.file = self.root / "frontend/src/pages/Orders/index.tsx"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_bytes(b"export const sortOrders = (items) => items.sort((a,b)=>b.time-a.time);\r\n")
        self.state = {"workspace": str(self.root), "build_execution_scope": {"type": "page", "targetId": "orders"},
                      "verification_decision": "run"}
        client = patch("app.agents.feature_verification.create_chat_model")
        self.model = client.start().return_value.bind_tools.return_value
        self.addCleanup(client.stop)
        repair = patch("app.services.small_task.invoke_small_task_agent",
                       return_value='{"status":"requires_workflow","summary":"需要修改契约"}')
        self.repair = repair.start()
        self.addCleanup(repair.stop)

    def allow_page_repair(self):
        """冻结当前页面写入范围，保留真实批次、磁盘差异和验收校验。"""
        name = self.file.relative_to(self.root).as_posix()
        self.fixture.plan["task_registry"]["orders.ui"].update(
            owner="frontend", target_files=[name], allowed_paths=[name],
        )
        self.fixture.save_build(completed=True)
        current = self.fixture.current_plan
        context = {"project_plan": current, "build_context": {
            "page_implementation_contract": current["page_implementation_contracts"][0]}}
        resolved = patch("app.services.feature_repair.resolve_confirmation_context", return_value=context)
        resolved.start()
        self.addCleanup(resolved.stop)


class FeatureVerificationTests(VerificationFixture, IsolatedAsyncioTestCase):
    """在隔离的已完成 Build 上运行，保留真实产品索引和结果读写。"""

    def test_routing_and_scope(self):
        """仅完成的单页 Build 进入功能验收，接口和失败分支不变。"""
        state = {**self.state, "build_summary": {"status": "completed"}}
        self.assertEqual(route_build_result(state), "feature_verification")
        self.assertEqual(route_build_result({**state, "status": "failed"}), "handle_failure")
        self.assertEqual(route_build_result({**state, "build_execution_scope": {"type": "endpoint"}}), "unit_test")
        rows, context = checklist(verification_scope(self.root, "orders"))
        self.assertIn("订单列表 (orders) /orders", context)
        self.assertEqual([(r.id, r.title) for r in rows], [("browse.sorted", "最新订单排在首位。")])
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {"action": "verify", "endpointId": "list", "apiContractId": "api"})

    def test_report_is_bound_to_real_sources_and_product(self):
        """确认版变更、源码变化、另一轮 Build 都不能复用通过记录。"""
        self.model.invoke.side_effect = [read(), submit()]
        self.assertEqual(feature_verification(self.state)["status"], "completed")
        self.assertEqual(self.fixture.overview()["flow"]["stage"], "unit_test")
        report = current_report(self.root, "orders")
        self.assertTrue(report.ready())
        self.assertIsNone(current_report(self.root, "orders", "another-build"))
        node, result = page_development_inputs(str(self.root), {
            "pageId": "orders", "action": "unit_test", "unitTestDecision": "skip"})
        self.assertEqual((node, result["unit_test_decision"]), ("unit_test", "skip"))
        old = self.file.read_bytes()
        self.file.write_bytes(old + b"\n")
        self.assertEqual(self.fixture.overview()["flow"]["stage"], "feature_verification")
        self.file.write_bytes(old)
        text = self.fixture.product.replace("最新订单排在首位", "最早订单排在首位")
        persist_prd(self.fixture.meta, compile_prd(text, confirmed=True), promote=True)
        self.assertIsNone(current_report(self.root, "orders"))

    def test_incomplete_evidence_and_cancellation(self):
        """越界证据、越界序号、空结果或停止，一律不能产生验收通过。"""
        self.model.invoke.side_effect = (
            [read(), submit(ref="E1:1-2"), submit(index=2)] + [AIMessage(content="成功")] * 12
            + [call("submit_verification", results=[{
                "index": 1, "status": "inconclusive", "reason": "E1:1-2 超出已读范围", "evidence": [],
                "guidance": {"title": "核对排序", "items": [{"label": "顺序", "text": "请在列表核对排序。"}]},
            }])]
        )
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        self.assertEqual(self.fixture.overview()["flow"]["status"], "blocked")
        row = current_report(self.root, "orders").rows[0]
        self.assertEqual((row.status, row.evidence), ("review", []))
        self.assertIn("E1:1-2", row.detail)
        self.repair.assert_not_called()
        self.model.invoke.side_effect = [read(), RunCancelledError("停止")]
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        self.assertEqual(self.fixture.overview()["flow"]["status"], "pending")

    def test_scope_rejects_links_and_tests(self):
        """源码编号不暴露测试文件、密钥文件或跳往工作区外的路径。"""
        (self.file.parent / "unsafe.test.ts").write_text("test", encoding="utf-8")
        (self.file.parent / ".env").write_text("ignored", encoding="utf-8")
        try:
            (self.file.parent / "redirect.ts").symlink_to(self.file.parent / ".env")
        except OSError:
            pass
        self.assertEqual(source_catalog(self.root, "orders"), ["frontend/src/pages/Orders/index.tsx"])

    def test_limited_catalog_preserves_uncertainty(self):
        """优先当前页面，目录截断时不能据此宣称功能缺失。"""
        (self.root / "frontend/src/Alpha.ts").write_text("export const order = 0", encoding="utf-8")
        self.model.invoke.side_effect = [read(), submit("missing")]
        with patch("app.agents.feature_verification.MAX_SOURCE_FILES", 1):
            self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        row = current_report(self.root, "orders").rows[0]
        self.assertEqual(row.status, "review")
        self.assertEqual(row.evidence[0].path, "frontend/src/pages/Orders/index.tsx")
        self.assertIn("未完整列出", row.detail)

    def test_rerun_rejects_old_result_and_preserves_original_criteria(self):
        """修复后只重验，旧报告不能继续放行，核验项独立于任务描述。"""
        self.model.invoke.side_effect = [read(), submit("missing")] * 2 + [read(), submit()]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        first = current_report(self.root, "orders")
        self.file.write_bytes(self.file.read_bytes() + b"\n")
        request = {"pageId": "orders", "action": "verify"}
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {**request, "reviewVerificationId": first.id})
        _, fields = page_development_inputs(str(self.root), {**request, "verificationDecision": "run"})
        self.assertEqual(feature_verification({**self.state, **fields})["status"], "completed")
        second = current_report(self.root, "orders")
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.rows[0].title, second.rows[0].title)
        self.assertTrue(second.ready())

    def test_review_only_accepts_current_complete_report(self):
        """待验证不是通过，人工核对也不改写模型结论。"""
        self.model.invoke.side_effect = [read(), submit("partial")] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        request = {"pageId": "orders", "action": "verify"}
        flow = self.fixture.overview()["flow"]
        self.assertEqual(flow["status"], "blocked")
        self.assertEqual(flow["verification"]["rows"][0]["status"], "review")
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {**request, "verificationDecision": "skip"})
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {**request, "reviewVerificationId": "a" * 32})
        node, fields = page_development_inputs(str(self.root), {
            **request, "reviewVerificationId": flow["verification"]["id"]})
        self.assertEqual(node, "feature_verification")
        self.assertEqual(fields["build_task_plan"], self.fixture.plan)
        self.assertEqual(fields["build_summary"]["status"], "completed")
        self.assertNotIn("active_run_id", fields)
        self.assertEqual(feature_verification({**self.state, **fields})["status"], "completed")
        result = self.fixture.overview()["flow"]
        self.assertEqual(result["stage"], "unit_test")
        self.assertTrue(result["verification"]["reviewed"])
        self.assertEqual(result["verification"]["rows"][0]["status"], "review")
        self.assertEqual(self.model.invoke.call_count, 4)
        self.repair.assert_not_called()

    def edit_source(self, **kwargs):
        """模拟修复方实写本次授权文件，不替代变更比对与复验。"""
        self.file.write_bytes(self.file.read_bytes() + b"\n// repaired\n")
        return '{"status":"completed","summary":"已更新实现"}'

    def test_third_repair_still_requires_whole_page_verification(self):
        """第二轮后仍有缺漏时继续修复，每轮只处理已确认的缺漏并重新验收整页。"""
        self.allow_page_repair()
        product = self.fixture.product.replace("最新订单排在首位。", "最新订单排在首位。\n- `count` 显示数量。")
        persist_prd(self.fixture.meta, compile_prd(product, confirmed=True), promote=True)
        self.repair.side_effect = self.edit_source
        self.model.invoke.side_effect = [
            read(), submit("missing"), submit(index=2), read(), submit("missing"),
            read(), submit(), submit("missing", index=2), read(2), submit("missing", index=2),
            read(), submit(), submit("missing", index=2), read(2), submit("missing", index=2),
            read(), submit(), submit(index=2),
        ]
        result = feature_verification(self.state)
        report = current_report(self.root, "orders")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.model.invoke.call_count, 18)
        self.assertEqual(len(result["code_change_sets"]), 3)
        self.assertEqual(report.repairRound, 3)
        self.assertTrue(report.ready())
        packets = [call.kwargs["packet"] for call in self.repair.call_args_list]
        self.assertEqual([[r["id"] for r in p["businessAcceptanceChecks"]] for p in packets],
                         [["browse.sorted"], ["browse.count"], ["browse.count"]])
        self.assertEqual(packets[0]["allowedPaths"], ["frontend/src/pages/Orders/index.tsx"])
        self.assertIn("technical", packets[0]["confirmedContext"])
        self.assertEqual(packets[1]["businessAcceptanceChecks"][0]["text"], "显示数量。")

    def test_real_diff_and_fresh_verdict_are_required(self):
        """虚报完成不会通过，有真实差异也必须生成新的整页证据。"""
        self.allow_page_repair()
        self.repair.return_value = '{"status":"completed","summary":"完成"}'
        self.model.invoke.side_effect = [read(), submit("missing")] * 2 + [read(), submit("needs_runtime")]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        before = current_report(self.root, "orders")
        self.assertFalse(before.ready())
        self.repair.side_effect = self.edit_source
        self.model.invoke.side_effect = [read(), submit("missing")] * 2 + [read(), submit()]
        self.assertEqual(feature_verification(self.state)["status"], "completed")
        after = current_report(self.root, "orders")
        self.assertEqual(after.repairRound, 1)
        self.assertNotEqual(before.files, after.files)
        self.assertTrue(after.ready())

    def test_repair_cancellation_is_not_a_verdict(self):
        """主动停止时不走模型失败分支，也不保留修复前的放行状态。"""
        self.allow_page_repair()
        self.repair.side_effect = RunCancelledError("停止")
        self.model.invoke.side_effect = [read(), submit("missing")] * 2
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        self.assertEqual(self.fixture.overview()["flow"]["status"], "pending")

    def test_partial_write_does_not_clear_escalation(self):
        """已写入部分代码又请求调整契约或授权时，整页复验仍然保留用户核对。"""
        self.allow_page_repair()
        for status in ("requires_workflow", "requires_user_confirmation"):
            with self.subTest(status=status):
                def edit_then_escalate(**kwargs):
                    """模拟模型写入后才发现需要确认的范围。"""
                    self.edit_source()
                    return json.dumps({"status": status, "summary": "需确认修改范围"})

                self.repair.side_effect = edit_then_escalate
                self.model.invoke.side_effect = [read(), submit("missing")] * 2 + [read(), submit()]
                result = feature_verification(self.state)
                self.assertEqual(result["status"], "requires_user_input")
                self.assertEqual(len(result["code_change_sets"]), 1)
                report = current_report(self.root, "orders")
                self.assertEqual(report.rows[0].status, "review")
                self.assertIn("源码复验", report.rows[0].detail)
                self.assertTrue(report.repairNote)
                self.assertFalse(report.ready())

    def test_disagreement_rechecks_before_each_repair(self):
        """修复方判断已满足时，复验仍确认缺漏才会再次授权，停止后不再写入。"""
        self.allow_page_repair()
        self.repair.return_value = '{"status":"already_satisfied","summary":"已有实现"}'
        self.model.invoke.side_effect = [read(), submit("missing")] * 4 + [RunCancelledError("停止")]
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        self.assertEqual(self.repair.call_count, 2)
        self.assertEqual(self.model.invoke.call_count, 9)
        self.assertFalse(current_report(self.root, "orders").complete())

    def test_mixed_findings_only_send_confirmed_missing_items(self):
        """同一页面只有明确缺失的项可以要求写代码，待验证项经整页复核后仍需人工判断。"""
        self.allow_page_repair()
        product = self.fixture.product.replace("最新订单排在首位。", "最新订单排在首位。\n- `count` 显示数量。")
        persist_prd(self.fixture.meta, compile_prd(product, confirmed=True), promote=True)
        self.model.invoke.side_effect = [
            read(), submit("needs_runtime"), submit("missing", index=2), read(2), submit("missing", index=2),
            read(), submit("needs_runtime"), submit(index=2),
        ]
        self.repair.side_effect = self.edit_source
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        packet = self.repair.call_args.kwargs["packet"]
        self.assertEqual([check["id"] for check in packet["businessAcceptanceChecks"]], ["browse.count"])
        self.assertEqual([row.status for row in current_report(self.root, "orders").rows], ["review", "passed"])

    def test_stale_plan_cannot_authorize_writes(self):
        """本页规划已变更时，旧授权不能用于启动验收或写入修复。"""
        self.allow_page_repair()
        self.fixture.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["新规则"]
        self.assertEqual(feature_verification(self.state)["status"], "failed")
        self.model.invoke.assert_not_called()
        self.repair.assert_not_called()

    def test_host_paths_and_unrelated_targets_are_not_writable(self):
        """Windows 主机路径、目录穿越、通配符、测试和 API 客户端不可用作修复授权。"""
        from app.services.feature_repair import _page_source
        for path in (r"C:\orders\index.tsx", r"frontend\src\pages\a.tsx",
                     "frontend/src/pages/../orders/index.tsx", "frontend/src/pages/**/index.tsx",
                     "frontend/src/pages/Orders/mock.test.ts", "frontend/src/apis/orders.ts",
                     "frontend/src/pages/Orders/file.ts:alternate.ts", "backend/src/main/App.java"):
            self.assertFalse(_page_source(self.root, path), path)

    async def test_completed_build_verifies_then_resumes_unit_confirmation(self):
        """真实开发后先等选择，执行发现缺口时再停，核对报告后才允许单测确认。"""
        from tests.test_feature_verification_decision import completed_page
        self.model.invoke.side_effect = [read(), submit("missing")] * 2
        root, graph, payload = await completed_page(self)
        self.model.invoke.assert_not_called()
        self.repair.assert_not_called()
        self.assertIsNone(current_report(root, "orders"))
        payload.update(threadId="check-thread", runId="check-run")
        payload["forwardedProps"]["pageDevelopment"] = {
            "action": "verify", "pageId": "orders", "verificationDecision": "run"}
        frames = "".join([chunk async for chunk in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertIn("feature_verification_review", frames, frames[-1200:])
        self.assertNotIn("unit_test_confirmation", frames)
        report = current_report(root, "orders")
        self.assertIsNotNone(report)
        self.assertIn("接口契约", report.repairNote)
        self.repair.assert_called_once()
        payload.update(threadId="review-thread", runId="review-run")
        payload["forwardedProps"]["pageDevelopment"] = {
            "action": "verify", "pageId": "orders", "reviewVerificationId": report.id}
        frames = "".join([chunk async for chunk in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertNotIn("RUN_ERROR", frames, frames[-1400:])
        self.assertIn("unit_test_confirmation", frames, frames[-1400:])
        self.assertEqual(self.model.invoke.call_count, 4)

    async def test_real_workflow_projected_events(self):
        """走真实 AG-UI、Graph、页面文件重入，未通过时不能启动单测。"""
        from app.persistence.checkpoints import close_workflow_checkpointer
        self.addAsyncCleanup(close_workflow_checkpointer)
        self.model.invoke.side_effect = [read(), submit("missing")] * 2
        payload = {"threadId": "verify-thread", "runId": "verify-run", "request": "验收订单页面",
                   "forwardedProps": {"workspaceRoot": str(self.root),
                                      "pageDevelopment": {"pageId": "orders", "action": "verify",
                                                          "verificationDecision": "run"}}}
        graph = build_graph(checkpointer=InMemorySaver())
        with patch("app.graph.workflow.nodes.unit_test", side_effect=AssertionError("不能自动进入单测")):
            frames = "".join([part async for part in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        events = [json.loads(line[5:]) for line in frames.splitlines() if line.startswith("data:")]
        progress = [e["value"] for e in events if e.get("name") == "development-process"
                    and e["value"]["nodeName"] == "feature_verification"]
        self.assertTrue(progress, frames[-1400:])
        self.assertEqual(progress[-1]["status"], "cleared")
        states = [event["rows"][0]["status"] for event in progress if event["rows"]]
        self.assertEqual(states, ["pending", "running", "rechecking", "rechecking", "failed"])
        self.assertIn("frontend/src/pages/Orders/index.tsx", next(
            row["detail"] for event in progress for row in event["rows"] if row["status"] == "running"))
        self.assertNotIn("sortOrders", frames)
        self.assertIn("feature_verification_review", frames)
        self.assertEqual(self.fixture.overview()["flow"]["status"], "blocked")

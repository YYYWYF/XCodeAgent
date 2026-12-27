"""核验逐条接收、限次纠正和真实执行故障的分界。"""

from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.feature_verification import read_source, submit_verification
from app.graph.nodes.feature_verification import feature_verification
from app.services.feature_verification import current_report
from app.services.page_development_request import page_development_inputs
from app.services.run_workers import RunCancelledError
from app.workspace.prd_documents import compile_prd, persist_prd
from tests.test_feature_verification import VerificationFixture, call, read, submit


def finding(index, *refs, status="implemented"):
    """按工具协议构造一项提交，支持混入多条引用或错误格式。"""
    return {"index": index, "reason": f"已核对第 {index} 项", "status": status, "evidence": list(refs),
            "guidance": None if status == "implemented" else {
                "title": f"核对第 {index} 项", "items": [{"label": "建议", "text": "对比新旧订单的排列。"}]},
            "cause": refs[0] if refs and status == "missing" else ""}


class VerificationResultsTests(VerificationFixture, TestCase):
    """用真实的临时项目和报告文件检查多条结论，模型响应由测试指定。"""

    def add_checks(self, total):
        """补充同一功能的验收原文，并按正式流程生成确认索引。"""
        fixture = self.fixture
        more = "".join(f"\n- `check{i}` 检查订单第 {i} 项。" for i in range(2, total + 1))
        product = fixture.product.replace("最新订单排在首位。", "最新订单排在首位。" + more)
        persist_prd(fixture.meta, compile_prd(product, confirmed=True), promote=True)

    def test_stop_and_resume_only_unfinished_checks(self):
        """已提交的结论先于进度事件保存；复开后只给模型原序号仍待处理的项目。"""
        self.add_checks(10)
        window = [{"file": 1, "start": 1, "end": 5}]
        self.model.invoke.side_effect = [
            call("read_source", checking=list(range(1, 9)), windows=window),
            call("submit_verification", results=[
                finding(1, "E1:1"), finding(3, "E1:1", status="missing"),
                finding(4, "E1:1", status="partial"), *[finding(i, "E1:1") for i in range(5, 9)]]),
        ]

        def stop_on_result(event):
            """用户刚看到第一个提交结果就停止，磁盘应已有完整批次且没有运行中状态。"""
            if event["report"]["rows"][0]["status"] == "passed":
                self.assertEqual(current_report(self.root, "orders").rows[0].status, "passed")
                raise RunCancelledError("停止")

        with patch("app.graph.nodes.feature_verification.get_stream_writer", return_value=stop_on_result), \
                self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        flow = self.fixture.overview()["flow"]
        self.assertEqual((flow["stage"], flow["status"]), ("feature_verification", "pending"))
        saved = flow["verification"]
        self.assertNotIn("pendingFinalization", saved)
        self.assertEqual([r["status"] for r in saved["rows"]],
                         ["passed", "pending", "pending", "pending"] + ["passed"] * 4 + ["pending"] * 2)
        self.assertEqual(saved["rows"][1]["detail"], "")
        self.assertTrue(saved["rows"][0]["evidence"])
        with self.assertRaises(ValueError):
            page_development_inputs(str(self.root), {
                "pageId": "orders", "action": "verify", "reviewVerificationId": saved["id"]})
        _, fields = page_development_inputs(str(self.root), {
            "pageId": "orders", "action": "verify", "verificationDecision": "run"})
        self.model.invoke.side_effect = [
            call("read_source", checking=[2, 9, 10], windows=window),
            call("submit_verification", results=[finding(i, "E1:1") for i in (2, 9, 10)]),
            call("read_source", checking=[3, 4], windows=window),
            call("submit_verification", results=[finding(3, "E1:1", status="missing"),
                                                 finding(4, "E1:1", status="partial")]),
        ]
        self.assertEqual(feature_verification({**self.state, **fields})["status"], "requires_user_input")
        prompt = str([c.args[0][1].content for c in self.model.invoke.call_args_list[-4:]])
        for row in saved["rows"]:
            self.assertEqual(row["title"] in prompt, row["status"] == "pending")
        final = current_report(self.root, "orders")
        self.assertTrue(final.complete())
        self.assertFalse(final.ready())
        self.assertGreaterEqual(final.elapsedMs, saved["elapsedMs"])
        for previous, row in zip(saved["rows"], final.public()["rows"]):
            if previous["status"] == "pending":
                self.assertEqual(row["status"], {"browse.check3": "failed", "browse.check4": "review"}.get(row["id"], "passed"))
            else:
                self.assertEqual(row, previous)

    def test_recheck_after_source_changes_during_stop(self):
        """停下后改了取证源码，旧通过结论不能用于新代码。"""
        self.add_checks(2)
        self.model.invoke.side_effect = [read(), submit(), RunCancelledError("停止")]
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        self.file.write_bytes(self.file.read_bytes() + b"// changed\n")
        self.assertEqual([row.status for row in current_report(self.root, "orders").rows], ["pending"] * 2)
        self.model.invoke.side_effect = [read(), submit(), submit(index=2)]
        self.assertEqual(feature_verification(self.state)["status"], "completed")

    def test_stop_before_repair_does_not_repeat_checks_or_bypass_review(self):
        """所有条目都已核对时停止，继续只处理未完成的修复及放行检查。"""
        self.allow_page_repair()
        self.repair.side_effect = RunCancelledError("停止")
        self.model.invoke.side_effect = [read(), submit("missing")] * 2
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        report = current_report(self.root, "orders")
        self.assertEqual(report.rows[0].status, "failed")
        self.assertFalse(report.complete())
        self.repair.side_effect = None
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        self.assertEqual(self.model.invoke.call_count, 4)
        self.assertEqual(self.fixture.overview()["flow"]["status"], "blocked")

    def test_resume_during_recheck_preserves_manual_review(self):
        """修复写入后要求核对，整页复验中途停止也不能丢掉修复轮次或人工核对要求。"""
        self.allow_page_repair()
        self.add_checks(2)

        def edit_then_escalate(**kwargs):
            """模拟已写入源码后才发现还涉及规划调整。"""
            self.file.write_bytes(self.file.read_bytes() + b"// updated\n")
            return '{"status":"requires_workflow","summary":"需要修改契约"}'

        self.repair.side_effect = edit_then_escalate
        self.model.invoke.side_effect = [
            read(), submit("missing"), submit(index=2), read(), submit("missing"),
            read(), submit(index=2), RunCancelledError("停止复验"),
        ]
        with self.assertRaises(RunCancelledError):
            feature_verification(self.state)
        saved = current_report(self.root, "orders")
        self.assertEqual(saved.repairRound, 1)
        self.assertEqual([row.status for row in saved.rows], ["pending", "passed"])
        self.model.invoke.side_effect = [read(), submit()]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        final = current_report(self.root, "orders")
        self.assertEqual([row.status for row in final.rows], ["review", "passed"])
        self.assertNotIn("browse.check2", self.model.invoke.call_args.args[0][1].content)
        self.repair.assert_called_once()

    def test_accept_valid_rows_and_only_correct_remaining_ones(self):
        """同批存在越界、字段错误时，保留已接收项并给出精确的纠正范围。"""
        self.add_checks(3)
        self.model.invoke.side_effect = [
            read(),
            call("submit_verification", results=[
                finding(1, "E1:1"), finding(2, "E1:1", "E1:73-75", status="missing"), finding(3, None)]),
            call("submit_verification", results=[
                finding(1, "E1:1", status="missing"), finding(2, "E1:1"), finding(3, "E1:1-1")]),
        ]
        self.assertEqual(feature_verification(self.state)["status"], "completed")
        messages = self.model.invoke.call_args.args[0]
        source, feedback = [m.content for m in messages if m.type == "tool"][:2]
        self.assertIn("E1:1  export const sortOrders", source)
        for part in ("第 2 项", "E1:73-75", "frontend/src/pages/Orders/index.tsx", "第 1–1 行",
                     "第 3 项", "evidence", "只需提交剩余序号 [2, 3]"):
            self.assertIn(part, feedback)
        rows = current_report(self.root, "orders").rows
        self.assertEqual([(row.status, len(row.evidence)) for row in rows], [("passed", 1)] * 3)
        self.repair.assert_not_called()

    def test_conflicting_submissions_and_unread_references(self):
        """同次冲突、带解释的行号和未知片段均不能被当作可自动修复的证据。"""
        self.add_checks(4)
        self.model.invoke.side_effect = [
            read(),
            call("submit_verification", results=[
                finding(1, "E1:1"), finding(1, "E1:1", status="missing"),
                finding(2, "E1:1（已实现）"), finding(3, "E99:1", status="missing"),
                finding(True, "E1:1"), None, finding(4, status="inconclusive")]),
            call("submit_verification", results=[finding(i, "E1:1") for i in (1, 2, 3)]),
        ]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        messages = self.model.invoke.call_args.args[0]
        feedback = [m.content for m in messages if m.type == "tool"][1]
        for part in ("重复提交", "证据格式错误", "E99", "只需提交剩余序号 [1, 2, 3]"):
            self.assertIn(part, feedback)
        rows = current_report(self.root, "orders").rows
        self.assertEqual([row.status for row in rows], ["passed"] * 3 + ["review"])
        self.repair.assert_not_called()

    def test_reserved_turns_only_allow_submissions(self):
        """前十二轮全部取证后仍有三次机会，提交阶段即使收到读取调用也不能扩大可用证据。"""
        inspect, submit_only = Mock(), Mock()
        inspect.invoke.side_effect = [read()] * 12
        submit_only.invoke.side_effect = [read(), submit(ref="E13:1"), submit(ref="E12:1")]
        with patch("app.agents.feature_verification.create_chat_model") as client:
            bind = client.return_value.bind_tools
            bind.side_effect = [inspect, submit_only]
            self.assertEqual(feature_verification(self.state)["status"], "completed")
        self.assertEqual([args.args[0] for args in bind.call_args_list],
                         [[read_source, submit_verification], [submit_verification]])
        self.assertEqual((inspect.invoke.call_count, submit_only.invoke.call_count), (12, 3))
        messages = submit_only.invoke.call_args.args[0]
        self.assertTrue(any("E13 不在本批" in m.content for m in messages if m.type == "tool"))

    def test_exhaustion_only_moves_unresolved_item_to_review_and_runs_next_batch(self):
        """重现八项中仅第八项多次越界，完整保存前七项并继续第九项。"""
        self.allow_page_repair()
        self.add_checks(9)
        batch = [finding(i, "E1:1") for i in range(1, 8)] + [finding(8, "E1:72-75", status="missing")]
        self.model.invoke.side_effect = (
            [read()] * 9 + [call("submit_verification", results=batch)] * 6
            + [call("read_source", checking=[9], windows=[{"file": 1, "start": 1, "end": 5}]), submit(index=9),
               call("submit_guidance", results=[{"index": 8, "guidance": {
                   "title": "需要第八项的有效证据", "items": [{"label": "证据", "text": "核对实际实现所在行。"}]}}])]
        )
        result = feature_verification(self.state)
        self.assertEqual(result["clarification"]["mode"], "feature_verification_review")
        self.assertEqual(self.model.invoke.call_count, 18)
        self.assertIn("browse.check8", self.model.invoke.call_args.args[0][1].content)
        report = current_report(self.root, "orders")
        self.assertTrue(report.complete())
        self.assertFalse(report.ready())
        self.assertEqual([r.status for r in report.rows], ["passed"] * 7 + ["review", "passed"])
        self.assertIn("E1:72-75", report.rows[7].detail)
        self.assertEqual(report.rows[7].evidence, [])
        self.assertEqual(self.fixture.overview()["flow"]["status"], "blocked")
        self.repair.assert_not_called()

    def test_model_failure_keeps_accepted_rows_and_allows_retry(self):
        """连接中断保留已接收结论并允许重试，不暴露模型请求内容。"""
        self.add_checks(2)
        self.model.invoke.side_effect = [read(), submit(), ConnectionError("private-message")]
        result = feature_verification(self.state)
        self.assertEqual(result["status"], "failed")
        flow = self.fixture.overview()["flow"]
        self.assertEqual((flow["action"], flow["status"]), ("verify", "failed"))
        self.assertIn("模型调用失败", flow["failureReason"])
        self.assertNotIn("private-message", str(flow))
        self.assertEqual([r["status"] for r in flow["verification"]["rows"]], ["passed", "pending"])
        _, fields = page_development_inputs(str(self.root), {
            "pageId": "orders", "action": "verify", "verificationDecision": "run"})
        self.assertEqual(fields["verification_decision"], "run")
        self.repair.assert_not_called()

    def test_read_failure_is_not_a_finding(self):
        """文件读取失败保留相对路径，既不暴露底层异常也不改为待验证。"""
        self.model.invoke.side_effect = [read()]
        with patch("app.agents.feature_verification.read_file", side_effect=OSError("private-path")):
            result = feature_verification(self.state)
        self.assertEqual(result["status"], "failed")
        self.assertIn("无法读取源码 frontend/src/pages/Orders/index.tsx", result["error"])
        self.assertNotIn("private-path", result["error"])
        self.assertEqual(current_report(self.root, "orders").rows[0].status, "pending")
        self.repair.assert_not_called()

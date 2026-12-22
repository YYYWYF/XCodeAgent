"""功能验收只读取证与单测复用的边界。"""

import json
from unittest import TestCase

from ag_ui.encoder import EventEncoder

from app.agents.feature_verification import source_catalog
from app.agents.test_generation.generator import _build_prompt, _cached_test_result, _persist_mapping
from app.graph.nodes.feature_verification import feature_verification
from app.protocols.workflow.development_process import development_process_frame
from app.services.feature_unit_evidence import unit_hints, with_unit_evidence
from app.services.feature_verification import current_report, verification_scope
from app.services.stage_execution_artifacts import bind_unit_test_report
from app.workspace.prd_documents import compile_prd, persist_prd
from tests.test_feature_verification import VerificationFixture, call, read, submit


class VerificationEvidenceTests(VerificationFixture, TestCase):
    """真实文件、模型工具、独立复核、人工核对及测试报告回读。"""

    def product(self, text):
        """修改正式验收项原文并同步索引。"""
        product = self.fixture.product.replace("最新订单排在首位。", text)
        persist_prd(self.fixture.meta, compile_prd(product, confirmed=True), promote=True)

    def test_dependency_on_initial_value_does_not_block_other_checks(self):
        """新增页负责字段初值时，列表本身的排序仍可单独验收。"""
        self.fixture.product = self.fixture.product.replace("信息 `detail` 订单状态", "信息 `detail` 订单状态 → 选择，默认待办")
        self.product("最新订单排在首位。\n- `initial` 尚未操作时订单状态为待办。")
        scope = verification_scope(self.root, "orders")
        self.assertEqual(scope.waiting, {"browse.initial": ["other"]})
        self.assertEqual(list(scope.assigned), ["browse.sorted"])
        self.assertIn("browse.initial", verification_scope(self.root, "other").dependencies)
        self.assertEqual(self.fixture.overview()["page"]["acceptanceCriteria"][1]["waitingFor"], ["另一页面"])

    def test_context_conflict_blocks_repair_and_config_changes_invalidate_it(self):
        """身份不明确不能擅自补登录。复核上下文不能携带初审答案。"""
        self.allow_page_repair()
        self.product("只展示本人订单。")
        self.model.invoke.side_effect = [read(), submit("conflict")] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        result = current_report(self.root, "orders")
        self.assertEqual(result.rows[0].status, "conflict")
        self.assertFalse(result.ready())
        frame = development_process_frame(EventEncoder(), run_id="test", node_name="feature_verification",
                                          attempt=1, state=self.state, progress={"report": result.public()})
        self.assertIn("已检查 1 / 1 项", frame)
        self.assertIn("conflict", frame)
        prompt = self.model.invoke.call_args.args[0][1].content
        self.assertNotIn("已核对列表排序逻辑", prompt)
        for part in ('"auth.enable":false', "订单按创建时间倒序排列", "api.list", "首次加载"):
            self.assertIn(part, prompt)
        self.repair.assert_not_called()
        config = self.fixture.meta / "application.json"
        data = json.loads(config.read_bytes())
        data["auth"]["enable"] = True
        config.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNone(current_report(self.root, "orders"))

    def test_repair_guard_does_not_replace_model_guidance(self):
        """保留已有写入限制，且不因标题触发预置问题或重写判断。"""
        self.allow_page_repair()
        self.product("只展示本人订单。")
        guide = {"title": "核对订单归属字段", "items": [{"label": "排查", "text": "确认工号字段是否透传。"}]}
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[{
            "index": 1, "status": "missing", "reason": "未发现使用者身份过滤", "evidence": ["E1:1"],
            "cause": "E1:1", "guidance": guide
        }])] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        item = current_report(self.root, "orders").public()["rows"][0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["guidance"], guide)
        self.repair.assert_not_called()

    def test_disagreement_does_not_authorize_repair(self):
        """复核与初审相反时保留待验证，不能直接通过或修复。"""
        self.allow_page_repair()
        self.model.invoke.side_effect = [read(), submit("missing"), read(), submit(),
            call("submit_guidance", results=[{"index": 1, "guidance": {
                "title": "如何验证实际顺序？", "items": [{"label": "观察", "text": "检查最新订单的位置。"}]}}])]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        row = current_report(self.root, "orders").rows[0]
        self.assertEqual(row.status, "review")
        self.assertIn("不一致", row.detail)
        self.assertEqual(row.guidance.title, "如何验证实际顺序？")
        self.repair.assert_not_called()

    def test_each_conflict_keeps_its_own_model_question(self):
        """同一功能中的两个问题使用各自的复核输出，回读不解析身份关键词或覆盖建议。"""
        self.product("列表中不展示其他人的记录。\n- `scope` 已归档的订单从列表中隐藏。")
        guides = [
            {"title": "共享终端如何识别订单归属？", "items": [{"label": "工号", "text": "核对订单登记人。"}]},
            {"title": "归档订单还需要参与统计吗？", "items": [{"label": "保留统计", "text": "只隐藏明细。"}]},
        ]
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[
            {"index": i, "status": "conflict", "reason": "未发现使用者身份过滤" if i == 1 else "统计口径未明确",
             "evidence": ["E1:1"], "guidance": guides[i - 1]} for i in (2, 1)
        ])] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        rows = self.fixture.overview()["flow"]["verification"]["rows"]
        self.assertEqual([row["guidance"] for row in rows], guides)
        self.assertEqual(self.model.invoke.call_count, 4)
        self.repair.assert_not_called()

    def test_only_missing_guidance_is_retried_and_cannot_override_status(self):
        """缺少建议时单独补写，拒绝篡改状态、重复序号、越界和覆盖已有建议。"""
        self.product("列表中不展示其他人的记录。\n- `scope` 列表显示订单数。")
        guide = {"title": "核对终端身份", "items": [{"label": "核对", "text": "用两个测试工号查看列表。"}]}
        other = {"title": "核对数量", "items": [{"label": "核对", "text": "对比列表与总数。"}]}
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[
            {"index": 1, "status": "inconclusive", "reason": "未发现使用者身份过滤", "evidence": ["E1:1"],
             "guidance": {"title": " ", "items": []}},
            {"index": 2, "status": "needs_runtime", "reason": "总数需要核对", "evidence": ["E1:1"], "guidance": other},
        ]), call("submit_guidance", results=[
            {"index": 1, "guidance": other, "status": "passed"}, {"index": 2, "guidance": guide},
            {"index": 99, "guidance": guide},
        ]), call("submit_guidance", results=[{"index": 1, "guidance": guide}])]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        rows = current_report(self.root, "orders").public()["rows"]
        self.assertEqual([row["guidance"] for row in rows], [guide, other])
        self.assertEqual(rows[0]["status"], "review")
        self.assertEqual(rows[0]["detail"], "未发现使用者身份过滤")
        for invocation in self.model.invoke.call_args_list[2:]:
            prompt = invocation.args[0][1].content
            self.assertIn("browse.sorted", prompt)
            self.assertNotIn("browse.scope", prompt)
        self.assertEqual(self.model.invoke.call_count, 4)
        self.repair.assert_not_called()

    def test_guidance_failure_does_not_fabricate_answers(self):
        """建议通道失败仍能核对验收项，回读不请求模型或添加预设选项。"""
        self.product("列表中不展示其他人的记录。")
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[
            {"index": 1, "status": "conflict", "reason": "未发现使用者身份过滤", "evidence": ["E1:1"]}
        ])] * 2 + [ConnectionError("private-message")]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        row = self.fixture.overview()["flow"]["verification"]["rows"][0]
        self.assertEqual(row["status"], "conflict")
        self.assertNotIn("guidance", row)
        self.assertNotIn("private-message", str(row))
        self.assertEqual(self.model.invoke.call_count, 5)

    def test_guidance_is_read_only_and_hidden_during_recheck(self):
        """报告和现场展示同一操作建议，复核未完成前不提前展示。"""
        guide = {"title": "核对列表顺序", "items": [
            {"label": "操作", "text": "先后创建两笔测试订单。"}, {"label": "预期", "text": "新订单在前。"}]}
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[{
            "index": 1, "status": "needs_runtime", "reason": "需要查看实际排序", "evidence": ["E1:1"],
            "guidance": guide,
        }])]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        report = current_report(self.root, "orders")
        self.assertEqual(report.public()["rows"][0]["guidance"], guide)
        report.rows[0].needsReview = True
        self.assertNotIn("guidance", report.public()["rows"][0])
        self.repair.assert_not_called()

    def test_backend_cause_and_mapper_do_not_grant_page_repair(self):
        """同时引用页面和 Mapper 时只看直接原因，排除配置 XML。"""
        self.allow_page_repair()
        folder = self.root / "backend/src/main/resources/mapper/orders"
        folder.mkdir(parents=True)
        (folder / "application.xml").write_bytes(b"<config/>")
        mapper = folder / "OrderMapper.xml"
        mapper.write_bytes(b"<mapper/>")
        names = source_catalog(self.root, "orders")
        expected = [self.file.relative_to(self.root).as_posix(), mapper.relative_to(self.root).as_posix()]
        self.assertCountEqual(names, expected)
        numbers = [names.index(name) + 1 for name in expected]
        self.model.invoke.side_effect = [
            call("read_source", checking=[1], windows=[{"file": i, "start": 1, "end": 1} for i in numbers]),
            call("submit_verification", results=[{"index": 1, "status": "missing", "reason": "缺少排序",
                                                  "evidence": ["E1:1", "E2:1"], "cause": "E2:1"}]),
        ] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        self.assertEqual(current_report(self.root, "orders").rows[0].status, "failed")
        self.repair.assert_not_called()
        mapper.write_bytes(b"<mapper>updated</mapper>")
        self.assertIsNone(current_report(self.root, "orders"))

    def test_type_assertion_does_not_prove_an_exported_method(self):
        """双重误判也不能把类型断言当成运行时实现。"""
        folder = self.root / "frontend/src/apis"
        folder.mkdir()
        (folder / "orders.ts").write_bytes(
            b"import service from './service';\nconst client = service as ServiceWithPatch;\nclient.patch('/orders');")
        (folder / "service.ts").write_bytes(b"export default {get() {}};")
        paths = source_catalog(self.root, "orders")
        self.model.invoke.side_effect = [
            call("read_source", checking=[1], windows=[
                {"file": paths.index("frontend/src/apis/orders.ts") + 1, "start": 1, "end": 3}]),
            submit(ref="E1:3"),
        ] * 2
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        row = current_report(self.root, "orders").rows[0]
        self.assertEqual(row.status, "review")
        self.assertIn("patch", row.detail)
        self.repair.assert_not_called()

    def test_current_single_source_assertion_reuses_existing_unit_workflow(self):
        """仅传递已核对且在单测原范围内的局部断言，跳过或只有汇总不算单项证据。"""
        self.model.invoke.side_effect = [read(), call("submit_verification", results=[{
            "index": 1, "status": "needs_runtime", "reason": "待验证排序", "evidence": ["E1:1"],
            "unitAssertion": "输入两笔订单，较新的排在首位"}])]
        context = {"build_execution_scope": self.state["build_execution_scope"]}
        sources = [self.file.relative_to(self.root).as_posix()]
        self.assertEqual(feature_verification(self.state)["status"], "requires_user_input")
        report = current_report(self.root, "orders")
        self.assertFalse(unit_hints(str(self.root), context, sources))
        feature_verification({**self.state, "verification_decision": "", "review_verification_id": report.id})
        report = current_report(self.root, "orders")
        hints = unit_hints(str(self.root), context, sources)
        self.assertEqual(len(hints), 1)
        self.assertFalse(unit_hints(str(self.root), context, ["frontend/src/Other.tsx"]))
        self.assertFalse(unit_hints(str(self.root), {}, sources))
        self.assertIn("较新的排在首位", _build_prompt({**context, "verification_hints": hints}))
        token = hints[0]["case"]
        name = "frontend/tests/Orders.test.ts"
        test = self.root / name
        test.parent.mkdir()
        test.write_text("import {sortOrders} from '../src/pages/Orders';\n"
                        f"test('{token} sort', () => expect(sortOrders([{{time:1}},{{time:2}}])[0].time).toBe(2));",
                        encoding="utf-8")
        args = dict(source_files=sources, test_files=[name], behaviors=[])
        _persist_mapping(str(self.root), **args)
        self.assertIsNone(_cached_test_result(str(self.root), sources, hints))
        _persist_mapping(str(self.root), **args, hints=hints)
        self.assertTrue(_cached_test_result(str(self.root), sources, hints))
        check = {"id": "frontend_unit_tests", "passed": True, "skipped": False, "passed_tests": 1,
                 "execution": {"returncode": 0, "stdout_tail": "Tests: 1 passed"}}
        unit = bind_unit_test_report({**self.state, "build_task_plan": self.fixture.plan,
            "unit_test_generation_context": {"source_files": sources}, "unit_test_generation": {"test_files": [name]}},
            {"passed": True, "checks": [check]})
        path = self.fixture.meta / "reports/unit-test-report.json"

        def feedback():
            """按真实落盘结构读取补充证据。"""
            path.write_text(json.dumps(unit), encoding="utf-8")
            return with_unit_evidence(self.root, report)["rows"][0]

        self.assertNotIn("unitEvidence", feedback())
        check["execution"]["stdout_tail"] = f"✓ {token} sort"
        self.assertIn("unitEvidence", feedback())
        self.assertEqual(feedback()["status"], "review")
        check["skipped"] = True
        self.assertNotIn("unitEvidence", feedback())
        check["skipped"] = False
        test.write_bytes(test.read_bytes() + b"// updated")
        self.assertIsNone(_cached_test_result(str(self.root), sources, hints))
        self.assertNotIn("unitEvidence", feedback())
        self.file.write_bytes(self.file.read_bytes() + b"// updated")
        self.assertFalse(unit_hints(str(self.root), context, sources))

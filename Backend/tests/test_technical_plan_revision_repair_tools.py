"""验证纠错工具的既有方案约束、重复读取和不可跳过的完成校验。"""

from unittest import TestCase
from pydantic import TypeAdapter

from app.agents.main.technical_plan_revision_tools import TechnicalPlanRevisionSession, RevisionCheck
from app.domain.technical_plan_changeset import LogicalOperation, TechnicalPlanChangeSet
from app.workspace.technical_plan_source import parse_source, render_source
from app.services.technical_plan_content_changes import technical_plan_content_errors
from tests.test_technical_plan_content_changes import _base_plan, _markdown_changeset, _ENDPOINT_ID


class TechnicalPlanRevisionRepairToolsTests(TestCase):
    """验证首版纠错与已有规划修订的工具边界。"""

    def setUp(self):
        """准备前置值错误的方案及真实规划校验器。"""
        self.plan = parse_source(render_source(_base_plan()))
        self.document = {"markdown": render_source(self.plan)}
        self.request = "修改说明。"
        self.path = "/接口 greeting_contract"
        self.valid = {"op": "replace", "path": self.path, "expectedBefore": "基线说明", "value": "正确说明"}
        self.invalid = {**self.valid, "expectedBefore": "错误旧值"}
        self.failed = TechnicalPlanChangeSet.model_validate(_markdown_changeset(self.plan, self.request, [self.invalid]))

    def _session(self, changeset=None):
        """创建有真实失败输入的内存纠错会话。"""
        return TechnicalPlanRevisionSession(self.document, {}, self.request,
            lambda document: technical_plan_content_errors(parse_source(document["markdown"])), failed_changeset=changeset or self.failed)

    def _operations(self, *operations):
        """按当前公共协议解析操作，保持测试与模型输入边界一致。"""
        return TypeAdapter(list[LogicalOperation]).validate_python(list(operations))

    def test_missing_or_valid_proposal_is_rejected(self):
        """首版纠错不能从空方案开始，已通过校验也不能继续扩展修改。"""
        with self.assertRaisesRegex(ValueError, "首版纠错需要已有操作"):
            TechnicalPlanRevisionSession(self.document, {}, self.request, lambda document: [], failed_changeset=None)
        self.assertNotIn("submit_operations", {tool.name for tool in self._session().tools()})
        valid = TechnicalPlanChangeSet.model_validate(_markdown_changeset(self.plan, self.request, [self.valid]))
        with self.assertRaisesRegex(ValueError, "无需启动"):
            self._session(valid)

    def test_empty_revision_requires_valid_edits_and_locks_after_validation(self):
        """空方案不能结束，替换失败不影响原稿，校验通过后不再接受覆盖。"""
        session = TechnicalPlanRevisionSession(
            self.document, {}, self.request, lambda document: technical_plan_content_errors(parse_source(document["markdown"])),
            failed_changeset=None, allow_replan=True,
        )
        checks = [RevisionCheck(requirement=self.request, evidence_paths=[self.path])]
        self.assertFalse(session.validate()["ok"])
        self.assertFalse(session.finish(checks)["ok"])
        self.assertFalse(session.submit(self._operations(self.invalid))["ok"])
        self.assertEqual(session.document, self.document)
        self.assertFalse(session.finish(checks)["ok"])
        self.assertTrue(session.submit(self._operations(self.valid))["ok"])
        self.assertFalse(session.submit(self._operations(self.invalid))["ok"])
        self.assertTrue(session.finish(checks)["ok"])
        self.assertEqual(session.changeset().intents[0].source_text, self.request)
        self.assertEqual(session.changeset().base_sha256, self.failed.base_sha256)

    def test_stale_or_other_request_proposal_is_rejected(self):
        """纠错不能修改服务端基线或换成另一个原始请求。"""
        for key, value in (("base_sha256", "0" * 64),
                           ("intents", [self.failed.intents[0].model_copy(update={"source_text": "其他请求"})])):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "不能另起生成任务"):
                self._session(self.failed.model_copy(update={key: value}))

    def test_only_existing_slot_with_current_error_can_be_repaired(self):
        """无有效诊断、添加新槽或无变化纠错都不生效，校验通过后禁止继续编辑。"""
        session = self._session()
        original = session.operation_slots()
        for index, error, operations in ((1, 0, [self.valid]), (0, 1, [self.valid]), (0, 0, [self.invalid])):
            with self.subTest(index=index, error=error):
                self.assertFalse(session.repair(index, error, self._operations(*operations))["ok"])
                self.assertEqual(session.operation_slots(), original)
        self.assertTrue(session.repair(0, 0, self._operations(self.valid))["ok"])
        self.assertFalse(session.repair(0, 0, self._operations(self.invalid))["ok"])

    def test_other_slots_are_preserved(self):
        """纠正一个槽时，其他槽的用户修改及原始规划保持不变。"""
        other = {"op": "replace", "path": "/架构", "expectedBefore": self.plan["architecture"]["backend"],
                 "value": "保留的后端说明"}
        session = self._session(TechnicalPlanChangeSet.model_validate(_markdown_changeset(self.plan, self.request, [self.invalid, other])))
        self.assertTrue(session.repair(0, 0, self._operations(self.valid))["ok"])
        self.assertEqual(session.operation_slots()[1], [other])
        self.assertEqual(self.document, {"markdown": render_source(self.plan)})

    def test_repeated_read_omits_body_without_new_read_cap(self):
        """重复补读省略未变正文，但不新增八次读取限制。"""
        session = self._session()
        self.assertIn("基线说明", session.read(self.path)["value"])
        for _ in range(12):
            repeated = session.read(self.path)
            self.assertTrue(repeated["unchanged"])
            self.assertNotIn("value", repeated)

    def test_finish_requires_latest_validation_and_evidence(self):
        """未成功或证据不存在时不能结束，平台核对不向模型返回正文。"""
        session = self._session()
        checks = [RevisionCheck(requirement=self.request, evidence_paths=[self.path])]
        self.assertFalse(session.finish(checks)["ok"])
        session.repair(0, 0, self._operations(self.valid))
        self.assertFalse(session.finish([RevisionCheck(requirement=self.request, evidence_paths=["/missing"])])["ok"])
        self.assertTrue(session.finish(checks)["ok"])
        self.assertTrue(session.completed)

    def test_tools_have_no_new_total_call_cap(self):
        """纠错不新增二十四次工具限制，仍由原图执行边界控制。"""
        session = self._session()
        validate = next(tool for tool in session.tools() if tool.name == "validate_plan")
        for _ in range(30):
            self.assertFalse(validate.invoke({})["ok"])

    def test_atomic_failure_exposes_baseline_not_partial_candidate(self):
        """序列执行失败时，补读不能把部分结果误当成完整候选。"""
        second = {**self.invalid, "path": "/架构"}
        session = self._session(TechnicalPlanChangeSet.model_validate(_markdown_changeset(self.plan, self.request, [self.valid, second])))
        self.assertIn("基线说明", session.read(self.path)["value"])

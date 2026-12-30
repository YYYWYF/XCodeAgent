"""只替换模型传输，在隔离工作区验证旧 JSON 读取、修订及确认。"""

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from app.graph.application_planning_workflow import _requirements, _product_planning
from app.graph.nodes.application_revision import _create_technical_plan_draft, _confirm_current_draft
from app.graph.nodes.application_technical_planning import (
    technical_planning_generate, technical_planning_commit, technical_planning_confirm,
)
from app.services.artifact_freshness import upstream_errors
from app.services.iteration_service import _clear_iteration_artifacts
from app.services.page_implementation_contract import _artifact_hash
from app.services.page_artifact_overview import _page_details
from app.services.product_plan import requirement_spec_sha256
from app.services.stage_artifacts import load_stage_artifacts
from app.services.technical_plan_carryover import read_technical_plan_carryover
from app.workspace.legacy_planning import SPEC, PLAN
from app.workspace.prd_documents import read_prd, PRODUCT, PRD
from app.workspace.technical_plan_documents import read_technical
from tests.test_technical_plan_json_storage import TechnicalWorkspace
from tests.test_technical_plan_whole import TODO_PRD, DOCUMENT


class LegacyPlanningTests(unittest.TestCase):
    """使用相同页面和接口的两代正式文件，检查只升级用户编辑的那份。"""

    def setUp(self):
        """从完整业务视图构造旧版三份 JSON，保留旧应用自定义路由和历史标识。"""
        harness = TechnicalWorkspace(product_source=TODO_PRD, technical_body=DOCUMENT)
        self.addCleanup(harness.close)
        self.root = root = harness.workspace / ".devagentstudio"
        self.state = dict(workspace=str(harness.workspace), workflow_scope="application_planning", request="补充旧版需求")
        self.tech = root / "plans/technical-plan.json"
        self.tech.parent.mkdir(exist_ok=True)
        spec = {k: v for k, v in harness.state["requirement_spec"].items()
                if k not in {"features", "sourceSha256", "crossPageAcceptance"}}
        spec.update(summary="旧版业务摘要", agent_note="不传模型历史")
        spec["pages"][0]["path"] = "/page/old-address"
        product = {**harness.state["product_plan"], "schema_version": "product-plan.v5", "version": "0.1.0"}
        product["pages"][0]["path"] = "/page/old-address"
        product["requirement_spec_sha256"] = requirement_spec_sha256(spec)
        plan = {**harness.candidate, "confirmation_status": "confirmed", "product_plan_sha256": _artifact_hash(product)}
        for name, value in ((SPEC, spec), (PLAN, product), (self.tech, plan)):
            (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8", newline="\r\n")
        for name in (PRD, PRODUCT):
            (root / name).rename((root / name).with_suffix(".fixture" + Path(name).suffix))
        self.originals = {p: p.read_bytes() for p in (root / SPEC, root / PLAN, self.tech)}

    def node(self, name, interaction):
        """从磁盘重载，模拟原生确认动作。"""
        self.state["application_planning_interaction"] = interaction
        self.state.update(load_stage_artifacts(self.state, name))
        self.state.update((_requirements if name == "requirements" else _product_planning)(self.state))

    def test_workbench_reads_json_without_markdown(self):
        """开发目录、阶段输入和确认回执共用旧版文件，保留 CRLF 字节和接口身份。"""
        from hashlib import sha256
        from app.services.application_planning_persistence import confirm_application_planning_artifacts
        from app.services.development_artifacts import catalog_targets

        raw = self.originals[self.tech]
        document = read_technical(self.tech, index_bytes=raw)
        self.assertEqual(document.digest, sha256(raw).hexdigest())
        self.assertEqual(document.plan, json.loads(raw))
        self.assertEqual(document.markdown, "")
        targets = catalog_targets(self.root.parent)
        self.assertTrue(any(target.type == "endpoint" for target in targets))
        fields = load_stage_artifacts(self.state, "api_design_readiness_gate")
        self.assertEqual(fields["technical_plan"], document.plan)
        receipt = confirm_application_planning_artifacts({**self.state, **fields})
        technical = receipt["artifacts"]["technicalPlan"]
        self.assertEqual(set(technical), {"json"})
        self.assertEqual(technical["json"]["sha256"], document.digest)
        self.assertEqual({p: p.read_bytes() for p in self.originals}, self.originals)
        self.assertFalse(self.tech.with_suffix(".md").exists())

    def test_json_only_draft_cannot_replace_formal_plan(self):
        """只有结构完整的待确认旧草稿可读，草稿不能自行成为已确认版本。"""
        path = self.root / "drafts/plans/technical-plan.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        plan = json.loads(self.originals[self.tech])
        pending = {**plan, "confirmation_status": "pending_user_confirmation"}
        path.write_bytes(json.dumps(pending).encode("utf-8"))
        self.assertEqual(read_technical(path).plan, pending)
        for invalid in (plan, {**pending, "architecture": None}, {**pending, "sourceSha256": None}):
            path.write_bytes(json.dumps(invalid).encode("utf-8"))
            with self.assertRaises(ValueError):
                read_technical(path)
        self.assertEqual(read_technical(self.tech).plan, plan)

    def revise_product(self):
        """模拟首次整稿生成，要求用户请求、两份旧文件均进入模型。"""
        with patch("app.agents.main.merged_prd.create_chat_model") as model:
            stream = model.return_value.bind_tools.return_value.stream
            stream.return_value = [AIMessageChunk(content=TODO_PRD)]
            self.node("requirements", {"action": "revise", "request": "补充旧版需求"})
            prompt = stream.call_args.args[0]
            for expected in ("旧版业务摘要", "补充旧版需求", "productPlan", "/page/old-address"):
                self.assertIn(expected, prompt)
            self.assertNotIn("不传模型历史", prompt)
        self.node("product_planning", {})

    def test_read_and_promote_only_product(self):
        """读取和生成草稿不碰旧文件，需求确认后沿用旧路由，技术规划仍可单独读取。"""
        bundle = read_prd(self.root)
        self.assertTrue(bundle.legacy)
        self.assertEqual(upstream_errors(self.root, "technical_plan", read_technical(self.tech).plan), [])
        self.assertTrue(_page_details(self.root.parent, bundle, bundle.plan["pages"][0], {})["acceptanceCriteria"])
        self.revise_product()
        self.assertEqual({p: p.read_bytes() for p in self.originals}, self.originals)
        self.assertFalse((self.root / PRD).exists())
        self.assertFalse(self.state["requirements_confirmed"])
        self.node("product_planning", {"action": "confirm"})
        self.assertTrue(self.state["requirements_confirmed"])
        self.assertFalse(read_prd(self.root).legacy)
        self.assertEqual(read_prd(self.root).plan["pages"][0]["path"], "/page/old-address")
        self.assertEqual(self.tech.read_bytes(), self.originals[self.tech])
        self.assertTrue(read_technical(self.tech).legacy_digest)
        self.assertTrue(upstream_errors(self.root, "technical_plan", read_technical(self.tech).plan))
        (self.root / PRD).rename(self.root / "moved.md")
        with self.assertRaises((ValueError, OSError)):
            read_prd(self.root)

    def test_same_page_keeps_legacy_identity(self):
        """原页面只改说明时不能更换标识并误触发删除。"""
        from app.workspace.prd_documents import prepare_prd
        with self.assertRaisesRegex(ValueError, "沿用原有 ID todos"):
            prepare_prd(self.root, TODO_PRD.replace("`todos`", "`new_todos`"))
        self.assertEqual({p: p.read_bytes() for p in self.originals}, self.originals)

    def test_changed_base_rejected(self):
        """外部修改过旧文件时过期草稿不能覆盖正式内容。"""
        self.revise_product()
        path = self.root / PLAN
        path.write_bytes(path.read_bytes() + b" ")
        from app.services.stage_prerequisites import StagePrerequisiteError
        with self.assertRaises(StagePrerequisiteError) as raised:
            self.node("product_planning", {"action": "confirm"})
        self.assertIn("旧版需求或产品规划已变化", raised.exception.issue.detail)
        self.assertFalse((self.root / PRODUCT).exists())

    def test_workbench_only_technical(self):
        """正式修订和原需求解耦，校验草稿隔离、确认和残缺新版禁止回退。"""
        active = SimpleNamespace(change_id="legacy", request="修改待办保存说明")
        body = DOCUMENT.replace("保存个人待办。", "保存当前用户的待办。")
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=body) as model:
            _create_technical_plan_draft(self.root.parent, active)
            self.assertIn("首次修改前的技术规划 JSON", model.call_args.args[0])
            self.assertIn(active.request, model.call_args.args[0])
        self.assertEqual(self.tech.read_bytes(), self.originals[self.tech])
        self.assertFalse(self.tech.with_suffix(".md").exists())
        _confirm_current_draft(self.root.parent, active, "technical-plan")
        self.assertTrue(read_technical(self.tech).text.endswith(body))
        self.assertTrue(read_prd(self.root).legacy)
        self.assertFalse((self.root / PRD).exists())
        self.assertEqual(upstream_errors(self.root, "technical_plan", read_technical(self.tech).plan), [])
        self.tech.with_suffix(".md").rename(self.root / "moved.md")
        with self.assertRaisesRegex(ValueError, "缺失或损坏"):
            read_technical(self.tech)

    def test_new_iteration(self):
        """清理迭代保留两份旧产品基线，首次技术修改可使用旧交接内容。"""
        _clear_iteration_artifacts(self.root, workspace_root=self.root.parent, branch_name="v2", source_branch_name="v1")
        self.assertTrue(read_prd(self.root).legacy)
        self.assertTrue(read_technical_plan_carryover(self.root.parent))
        self.revise_product()
        self.node("product_planning", {"action": "confirm"})
        self.state.update(load_stage_artifacts(self.state, "technical_planning_generate"))
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT) as model:
            self.state.update(technical_planning_generate(self.state))
            self.assertIn("首次修改前的技术规划 JSON", model.call_args.args[0])
        self.state.update(technical_planning_commit(self.state))
        self.assertFalse(self.tech.exists())
        self.state.update(technical_planning_confirm(self.state))
        self.assertTrue(read_technical(self.tech).text.endswith(DOCUMENT))

    def test_discard_keeps_original_json(self):
        """用户放弃工作台修订后，仍可读取原来的正式 JSON，未生成正式 Markdown。"""
        from app.services.revision_drafts import discard_current_revision_draft
        active = SimpleNamespace(change_id="cancel", request="更新待办说明")
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model",
                   return_value=DOCUMENT.replace("保存个人待办。", "更新待办说明。")):
            _create_technical_plan_draft(self.root.parent, active)
        discard_current_revision_draft(self.root.parent, change_id="cancel", artifact_key="technical-plan")
        self.assertEqual({p: p.read_bytes() for p in self.originals}, self.originals)
        self.assertFalse(self.tech.with_suffix(".md").exists())
        self.assertTrue(read_prd(self.root).legacy)
        self.assertTrue(read_technical(self.tech).legacy_digest)

    def test_changed_during_technical_generation(self):
        """生成期间基线被改动时保留外部版本，不允许进入提交。"""
        self.state.update(load_stage_artifacts(self.state, "technical_planning_generate"))

        def edit_during_generation(*args, **kwargs):
            """模拟其他窗口在模型返回前保存文件。"""
            self.tech.write_bytes(self.originals[self.tech] + b" ")
            return DOCUMENT

        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=edit_during_generation):
            with self.assertRaisesRegex(ValueError, "旧版技术规划已变化"):
                technical_planning_generate(self.state)
        self.assertFalse(self.tech.with_suffix(".md").exists())
        self.assertEqual(self.tech.read_bytes(), self.originals[self.tech] + b" ")

    def test_technical_draft_cannot_overwrite_changed_json(self):
        """技术阶段确认前重新检查用户实际看到的草稿和旧正式文件。"""
        self.state.update(load_stage_artifacts(self.state, "technical_planning_generate"))
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model",
                   return_value=DOCUMENT.replace("保存个人待办。", "更新待办说明。")):
            self.state.update(technical_planning_generate(self.state))
        self.state.update(technical_planning_commit(self.state))
        self.assertEqual(self.tech.read_bytes(), self.originals[self.tech])
        self.tech.write_bytes(self.originals[self.tech] + b" ")
        with self.assertRaisesRegex(ValueError, "旧版技术规划已变化"):
            technical_planning_confirm(self.state)
        self.assertFalse(self.tech.with_suffix(".md").exists())

    def test_partial_or_unconfirmed_never_promoted(self):
        """不将旧版未确认文件或缺失原文的索引升为正式产物。"""
        data = json.loads(self.originals[self.tech])
        data["sourceSha256"] = "0" * 64
        self.tech.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            read_technical(self.tech)
        product = json.loads(self.originals[self.root / PLAN])
        product["confirmation_status"] = "pending_user_confirmation"
        (self.root / PLAN).write_text(json.dumps(product), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "尚未确认"):
            read_prd(self.root)


class LegacyPageFlowTests(unittest.TestCase):
    """用旧版三份 JSON 和真实任务存储核对开发目录与详情，不启动开发。"""

    def setUp(self):
        """保留旧版完成时间和线程，去掉当时没有的步骤字段。"""
        from tests.test_page_development import PageDevelopmentTests

        page = self.page = PageDevelopmentTests()
        self.addCleanup(page.doCleanups)
        page.setUp()
        bundle = read_prd(page.meta)
        spec = {k: v for k, v in bundle.spec.items() if k not in {"sourceSha256", "features", "crossPageAcceptance"}}
        page.write(SPEC, spec)
        page.write(PLAN, {**bundle.plan, "requirement_spec_sha256": requirement_spec_sha256(spec)})
        for name in (PRD, PRODUCT, "plans/technical-plan.md"):
            path = page.meta / name
            path.rename(path.with_suffix(".unused"))
        page.write("plans/technical-plan.json", page.technical)
        page.plan["confirmed_at"] = "2026-11-20T01:00:00Z"
        self.state = json.loads((page.meta / "application-lifecycle.json").read_bytes())
        self.previous = self.state["developmentArtifacts"]["pages"]["orders"] = {
            "initialDevelopmentStatus": "completed", "changeStatus": "unchanged",
            "completedRunId": "confirmation", "completedThreadId": "deleted-local-thread",
            "completedAt": "2026-11-20T01:10:00Z"}
        page.write("application-lifecycle.json", self.state)
        self.build()

    def build(self, completed=True):
        """补上旧版执行内保存的范围和不可变计划身份。"""
        from app.workspace.task_documents import write_build_execution_record
        page = self.page
        page.save_tasks()
        page.save_build(completed=completed)
        page.record["progress"].update({key: page.record[key] for key in
            ("build_run_id", "build_run_plan_sha256", "build_execution_scope")})
        write_build_execution_record({"workspace": str(page.root)}, page.record)

    def flow(self):
        """目录和详情只能根据同一份真实文件得到相同的只读进度。"""
        from app.services.development_outline import development_outline
        items = development_outline(str(self.page.root))
        row = next(item for item in items if item["target"] == {"pageId": "orders"})
        flow = self.page.overview()["flow"]
        self.assertEqual(row["flow"], {k: flow[k] for k in row["flow"]})
        return flow

    def test_finished_history_does_not_create_checks_or_change_actions(self):
        """无报告时只保留历史完成，不能捏造通过、跳过或更改原开发请求判断。"""
        from app.services.page_development_files import page_development_flow
        before = {p: p.read_bytes() for p in self.page.root.rglob("*") if p.is_file()}
        self.assertEqual(self.flow(), {"stage": "completed", "status": "completed", "action": None,
            "legacyProgress": {"stage": "completed", "status": "completed"}})
        progress = self.page.overview()["progress"]
        self.assertEqual((progress["prerequisiteStatus"], progress["unitTestStatus"]), ("pending", "pending"))
        self.assertEqual(page_development_flow(self.page.root, "orders", progress, None)["stage"], "feature_verification")
        self.assertEqual(before, {p: p.read_bytes() for p in self.page.root.rglob("*") if p.is_file()})

    def test_unit_report_must_belong_to_this_build_and_current_files(self):
        """重存后补出的 pending 不能单独证明完成，源文件变化后不能复用旧单测结论。"""
        from hashlib import sha256
        page = self.page
        self.previous.update(prerequisiteStatus="pending", unitTestStatus="pending")
        page.write("application-lifecycle.json", self.state)
        self.assertEqual(self.flow()["stage"], "feature_verification")
        (page.meta / "reports").mkdir(exist_ok=True)
        path = "frontend/src/orders.tsx"
        source = page.root / path
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"export default 1\r\n")
        for skipped, expected in ((True, "skipped"), (False, "completed")):
            page.write("reports/unit-test-report.json", {"generated_at": "2026-11-20T01:09:00Z",
                "passed": True, "checks": [{"passed": True, "skipped": skipped}], "artifact_context": {
                    "files": {path: sha256(source.read_bytes()).hexdigest()},
                    "build_execution_scope": page.plan["build_execution_scope"],
                    "plan_sha256": page.record["build_run_plan_sha256"]}})
            self.assertEqual(self.flow()["legacyProgress"]["unitTestStatus"], expected)
        source.write_bytes(b"export default 1\n")
        self.assertEqual(self.flow()["stage"], "feature_verification")

    def test_newer_work_and_changed_inputs_outrank_previous_completion(self):
        """正式要求变化、后续 Build 暂停和新草稿分别保留原有的处理入口。"""
        contract = self.page.current_plan["page_implementation_contracts"][0]
        with patch.dict(contract, productAcceptance=["新的验收要求"]):
            self.assertEqual(self.flow()["status"], "needs_regeneration")
        self.build(completed=False)
        self.assertEqual(self.flow()["action"], "continue_build")
        self.page.save_pending()
        self.assertEqual(self.flow()["status"], "awaiting_confirmation")

    def test_explicit_failure_and_newer_thread_do_not_inherit_completion(self):
        """新一轮的前置检查失败或执行线程变化时，不借用之前的完成结论。"""
        self.previous["prerequisiteStatus"] = "failed"
        self.page.write("application-lifecycle.json", self.state)
        self.assertEqual(self.flow(), {"stage": "prerequisites", "status": "failed", "action": "generate"})
        self.previous.pop("prerequisiteStatus")
        self.previous["completedThreadId"] = "another-thread"
        self.page.write("application-lifecycle.json", self.state)
        self.assertEqual(self.flow()["stage"], "feature_verification")

    def test_mapping_gate_preserves_pending_draft_without_authorizing_confirmation(self):
        """旧映射缺失时能看到待确认进度，修复映射前仍然没有确认操作。"""
        from app.services.api_design import ApiDesignError
        self.page.save_pending()
        with patch("app.services.page_development_files.page_plan_covers_current_input", side_effect=ApiDesignError()), \
                patch("app.services.development_prerequisite_overview._read_readiness",
                      return_value={"ready": False, "api_designs": []}):
            self.assertEqual(self.flow(), {"stage": "prerequisites", "status": "blocked", "action": "generate",
                "legacyProgress": {"stage": "planning", "status": "awaiting_confirmation"}})

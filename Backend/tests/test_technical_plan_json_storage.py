"""验证技术规划可编辑原文、精简索引与确认门。"""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.protocols.workflow.projection import _workflow_confirmation_artifact
from app.services.application_planning_persistence import confirm_application_planning_artifacts
from app.workspace.plan_documents import (
    commit_technical_plan_document, current_technical_plan_json_path,
    technical_plan_json_path, technical_plan_draft_json_path,
)
from tests.test_application_page_planning import _confirmed_state
from app.services.technical_plan_carryover import drop_generated_fields
from app.graph.nodes.planning import _attach_technical_plan_contracts
from app.services.project_plan import create_technical_plan
from app.workspace.technical_plan_documents import persist_technical, read_technical
from app.workspace.prd_documents import prepare_prd, persist_prd
from tests.test_merged_prd import setup_workspace, MARKDOWN


class TechnicalWorkspace:
    """按当前合并需求合同建立可确认的技术规划。"""

    def __init__(self, *, product_source=MARKDOWN, technical_body=None):
        """只用测试数据替代模型，原文生成与校验使用生产函数。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        root = setup_workspace(self.workspace)
        fields = persist_prd(root, prepare_prd(root, product_source, confirmed=True), promote=True)
        ui = {"schema_version": "ui-manifest.v3", "confirmation_status": "confirmed", "pages": []}
        from app.services.page_implementation_contract import _artifact_hash
        ui["product_plan_sha256"] = _artifact_hash(fields["product_plan"])
        (root / "specs/ui-designs.json").write_text(json.dumps(ui), encoding="utf-8")
        self.state = dict(workspace=str(self.workspace), workflow_scope="application_planning", request="记账",
                          ui_designs=ui, **fields)
        from app.agents.main.technical_plan_whole import WholePlanDraft
        sections = (WholePlanDraft(fields["product_plan"], False).parse(technical_body)
                    if technical_body else {"entities": [], "api_contracts": [], "pages": []})
        plan = create_technical_plan({**fields["requirement_spec"], "confirmed_product_plan": fields["product_plan"]},
                                     agent_plan=sections)
        self.candidate = _attach_technical_plan_contracts(self.state, plan)
        self.candidate["confirmation_status"] = "pending_user_confirmation"

    def close(self):
        """清理模拟应用。"""
        self.tmp.cleanup()


class TechnicalPlanJsonStorageTests(unittest.TestCase):
    """原文和索引必须属于同一版，确认时一起发布。"""

    def test_catalog_compares_rules_without_rewriting_index(self) -> None:
        """目录忽略键顺序、缩进、CRLF 和无关顶层数据，但禁止篡改字段、重复键或替换原文。"""
        from app.services.development_artifacts import catalog_targets
        from tests.test_technical_plan_whole import TODO_PRD, DOCUMENT

        harness = TechnicalWorkspace(product_source=TODO_PRD, technical_body=DOCUMENT)
        self.addCleanup(harness.close)
        plan = {**harness.candidate, "confirmation_status": "confirmed"}
        path = Path(commit_technical_plan_document(harness.state, plan))
        expected = catalog_targets(harness.workspace)
        index = json.loads(path.read_bytes())
        reordered = dict(reversed(index.items()))
        reordered["annotation"] = "不参与执行"
        for indent in (None, 4):
            data = json.dumps(reordered, indent=indent).replace("\n", "\r\n").encode()
            path.write_bytes(data)
            self.assertEqual(catalog_targets(harness.workspace), expected)
            document = read_technical(path)
            self.assertEqual(document.plan, plan)
            self.assertEqual(document.index, index)
            self.assertEqual(path.read_bytes(), data)

        with self.assertRaisesRegex(ValueError, "重复字段"):
            read_technical(path, index_bytes=b'{"entities":[],' + data[1:])
        with self.assertRaisesRegex(ValueError, "无效数值"):
            read_technical(path, index_bytes=b'{"invalid":NaN,' + data[1:])
        changed = deepcopy(index)
        changed["api_contracts"][0]["endpoints"].reverse()
        with self.assertRaisesRegex(ValueError, "校验规则不一致.*接口"):
            read_technical(path, index_bytes=json.dumps(changed).encode())
        changed = deepcopy(index)
        field = changed["entities"][0]["fields"][0]
        field["required"] = int(field["required"])
        with self.assertRaisesRegex(ValueError, "校验规则不一致.*实体"):
            read_technical(path, index_bytes=json.dumps(changed).encode())
        changed = deepcopy(index)
        changed["api_contracts"][0]["endpoints"][0]["path"] = "/changed"
        with self.assertRaisesRegex(ValueError, "校验规则不一致.*接口"):
            read_technical(path, index_bytes=json.dumps(changed).encode())
        source = path.with_suffix(".md")
        source.write_bytes(source.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "原文与索引不一致"):
            catalog_targets(harness.workspace)

    def test_pending_plan_stays_in_drafts_until_confirmation(self) -> None:
        """初次生成与修改都只写草稿，确认才替换正式计划并撤下当前草稿。"""

        from app.services.stage_artifacts import load_stage_artifacts
        from app.services.technical_planning_retry import prepare_technical_planning_retry

        harness = TechnicalWorkspace()
        try:
            state = {"workspace": str(harness.workspace), "request": "完善前端架构说明"}
            candidate = deepcopy(harness.candidate)
            draft = Path(commit_technical_plan_document(state, candidate))
            self.assertEqual(draft, technical_plan_draft_json_path(state))
            self.assertNotIn("schema_version", json.loads(draft.read_bytes()))
            self.assertFalse(technical_plan_json_path(state).exists())
            confirmed = {**deepcopy(candidate), "confirmation_status": "confirmed"}
            formal = Path(commit_technical_plan_document(state, confirmed))
            before = formal.read_bytes()
            self.assertNotIn("schema_version", json.loads(before))
            self.assertFalse(draft.exists())

            candidate["architecture"]["frontend"] += " 本轮修改保留正式版本。"
            commit_technical_plan_document(state, candidate)
            self.assertEqual(formal.read_bytes(), before)
            self.assertEqual(current_technical_plan_json_path(state), draft)
            self.assertEqual(prepare_technical_planning_retry(state)["technical_plan"], drop_generated_fields(candidate))
            review = load_stage_artifacts(state, "technical_planning_confirm")
            self.assertEqual(review["technical_plan"], candidate)
            self.assertEqual(review["project_plan_json_path"], str(draft))
            downstream = load_stage_artifacts(state, "template_reconcile")
            self.assertEqual(downstream["technical_plan"], confirmed)
            self.assertEqual(Path(downstream["technical_plan_json_path"]).resolve(), formal.resolve())

            with patch("app.workspace.technical_plan_documents._replace", side_effect=OSError("写入失败")):
                with self.assertRaisesRegex(OSError, "写入失败"):
                    commit_technical_plan_document(state, {**candidate, "confirmation_status": "confirmed"})
            self.assertEqual(formal.read_bytes(), before)
            self.assertTrue(draft.is_file())
            commit_technical_plan_document(state, {**candidate, "confirmation_status": "confirmed"})
            self.assertFalse(draft.exists())
            self.assertEqual(read_technical(formal).plan["architecture"], candidate["architecture"])
        finally:
            harness.close()

    def test_index_keeps_bindings_and_complete_deletion_records(self) -> None:
        """删除项已离开原文，索引仍需保留参数说明、调用时机和现有实体的表绑定。"""
        from tests.test_technical_plan_whole import TODO_PRD, DOCUMENT
        from app.workspace.technical_plan_projection import index_bytes

        harness = TechnicalWorkspace(product_source=TODO_PRD, technical_body=DOCUMENT)
        self.addCleanup(harness.close)
        plan = deepcopy(harness.candidate)
        plan["entities"][0].update(table_name="app_todo", source_binding={"status": "confirmed"},
                                   source_binding_status="confirmed")
        endpoints = plan["api_contracts"][0]["endpoints"]
        deleted = deepcopy(endpoints[-1])
        deleted.update(id="todo.old", _change_status="deleted")
        deleted["parameters"][0]["schema"]["description"] = "原接口的编号"
        endpoints.append(deleted)
        page = deepcopy(plan["pages"][0])
        page.update(pageId="old_page", _change_status="deleted")
        plan["pages"].append(page)
        path = Path(commit_technical_plan_document(harness.state, plan))
        document = read_technical(path)
        self.assertEqual(document.plan, plan)
        self.assertNotIn("原接口的编号", document.text)
        self.assertNotIn("app_todo", document.text)
        self.assertEqual(document.index["pages"][-1], page)
        self.assertEqual(document.index["api_contracts"][0]["endpoints"][-1], deleted)
        # 索引里的业务规则仍要匹配原稿，草稿不能通过手改索引取得确认资格。
        changed = deepcopy(document.index)
        changed["api_contracts"][0]["endpoints"][0]["path"] = "/changed"
        with self.assertRaisesRegex(ValueError, "校验规则不一致"):
            read_technical(path, index_bytes=index_bytes(changed))
        with self.assertRaisesRegex(ValueError, "草稿不能标记为已确认"):
            read_technical(path, index_bytes=index_bytes({**document.index, "confirmation_status": "confirmed"}))

    def test_write_failure_rolls_back_both_files(self) -> None:
        """原文已替换但索引写入失败时恢复两份旧文件，不能混合版本。"""
        from app.workspace.technical_plan_documents import _replace

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "含 空格" / "technical-plan.json"
            old = persist_technical(path, {"architecture": {"frontend": "原始版本"}, "pages": [], "entities": [], "api_contracts": []})

            def fail_index(target, value):
                """模拟 Windows 索引文件被其他程序占用。"""
                if target == path:
                    raise PermissionError("文件占用")
                _replace(target, value)

            with patch("app.workspace.technical_plan_documents._replace", side_effect=fail_index):
                with self.assertRaisesRegex(PermissionError, "文件占用"):
                    persist_technical(path, {**old.plan, "architecture": {"frontend": "新版本"}})
            self.assertEqual(read_technical(path), old)

    def test_formal_revision_previews_and_confirms_the_stored_candidate(self) -> None:
        """正式修订生成结构化预览，等待确认后才覆盖正式原文与索引。"""

        from app.domain.application_planning_recovery import application_planning_sha256
        from app.graph.nodes.application_revision import _create_technical_plan_draft, _confirm_current_draft, _await_revision_draft
        from app.protocols.workflow.presentation import workflow_presentation
        from app.workspace.content_artifacts import read_artifact
        from app.workspace.revision_draft_documents import load_revision_draft

        harness = TechnicalWorkspace()
        try:
            state = {"workspace": str(harness.workspace)}
            path = Path(commit_technical_plan_document(state, {
                **harness.candidate, "confirmation_status": "confirmed",
            }))
            before = path.read_bytes()
            markdown = path.with_suffix(".md")
            original = markdown.read_bytes()
            candidate = deepcopy(harness.candidate)
            candidate["architecture"]["frontend"] += " 本轮修订保留全部接口类型。"
            active = SimpleNamespace(change_id="revision", request="完善技术架构说明")
            changeset = {"schemaVersion": 1, "baseSha256": application_planning_sha256({"markdown": original.decode()}),
                         "intents": [{"id": "change", "sourceText": active.request, "operations": [{
                             "op": "replace", "path": "/架构", "expectedBefore": harness.candidate["architecture"]["frontend"],
                             "value": candidate["architecture"]["frontend"]}]}]}
            with patch("app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=changeset):
                draft = _create_technical_plan_draft(harness.workspace, active)
            self.assertNotIn("markdown", draft)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(markdown.read_bytes(), original)
            self.assertEqual(draft["technicalPlan"]["confirmation_status"], "pending_user_confirmation")
            _, stored = load_revision_draft(harness.workspace, change_id="revision", artifact_key="technical-plan")
            self.assertEqual(draft["draftSha256"], application_planning_sha256(stored))
            with patch("app.graph.nodes.application_revision.update_active_revision_progress"):
                pending = _await_revision_draft(harness.workspace, active.change_id, draft)
            public = workflow_presentation({"state": pending}, workspace=str(harness.workspace))
            references = public["state"]["artifactRefs"]
            self.assertEqual(read_artifact(harness.workspace, references["technical_plan"]), stored)
            self.assertNotIn("technicalPlan", public["state"]["revision_draft"])
            self.assertNotIn("technicalPlan", public["state"]["clarification"]["revisionDraft"])
            _confirm_current_draft(harness.workspace, active, "technical-plan")
            confirmed = read_technical(path).plan
            self.assertEqual(confirmed["confirmation_status"], "confirmed")
            self.assertEqual(confirmed["architecture"], candidate["architecture"])
            self.assertIn("本轮修订", markdown.read_text(encoding="utf-8"))
        finally:
            harness.close()

    def test_integrity_and_confirmation_receipt(self) -> None:
        """确认回执同时绑定两份文件，单改原文或索引都会报错。"""
        with tempfile.TemporaryDirectory() as directory:
            state = _confirmed_state(Path(directory))
            path = Path(state["technical_plan_json_path"])
            pair = confirm_application_planning_artifacts(state)["artifacts"]["technicalPlan"]
            self.assertEqual(set(pair), {"json", "markdown"})
            original = path.with_suffix(".md").read_bytes()
            path.with_suffix(".md").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "原文与索引不一致"):
                confirm_application_planning_artifacts(state)
            path.with_suffix(".md").write_bytes(original)
            path.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "索引格式无效"):
                read_technical(path)

    def test_review_without_current_version_cannot_edit(self) -> None:
        """未绑定校验索引的孤立 Markdown 不能开启编辑。"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "technical-plan.md"
            path.write_bytes(b"unknown")
            self.assertIsNone(_workflow_confirmation_artifact({
                "status": "requires_user_input", "phase": "technical_planning",
                "technical_plan_path": str(path),
                "clarification": {"status": "requires_user_input", "mode": "technical_plan_confirmation"},
            }))

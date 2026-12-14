"""技术规划整份删除记录按正式基线清理的回归。"""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.domain.application_planning_recovery import (
    ApplicationPlanningOperation, ApplicationPlanningRecoveryBoundary, application_planning_boundary_payload,
)
from app.graph.nodes.application_technical_planning import technical_planning_commit, technical_planning_generate
from app.graph.nodes.application_revision import _confirm_current_draft, _create_technical_plan_draft
from app.services.development_change_snapshot import build_development_change_snapshot
from app.services.product_plan_carryover import write_product_plan_carryover
from app.services.technical_plan_carryover import write_technical_plan_carryover
from app.workspace.technical_plan_source import parse_source, render_source
from app.services.technical_plan_merger import preserve_deletion_records, prune_unbased_deletions
from app.workspace.plan_documents import commit_technical_plan_document
from tests.test_technical_plan_content_changes import _base_plan, _changeset, _contract, _endpoint
from tests.test_technical_planning_recovery_journey import TechnicalPlanningRecoveryJourneyHarness


class TechnicalPlanDeletionTests(unittest.TestCase):
    """覆盖实体、接口、页面及嵌套记录，并验证保存与开发投影。"""

    def test_initial_plan_removes_all_unbased_top_level_deletions(self):
        """首次规划中整组内容新增后撤回，不留下实体、接口或页面删除记录。"""

        previous = _base_plan()
        after = {**deepcopy(previous), "entities": [], "api_contracts": [], "pages": []}
        candidate = preserve_deletion_records(previous, after)
        original = deepcopy(candidate)
        self.assertEqual(prune_unbased_deletions(candidate, None), after)
        self.assertEqual(candidate, original)

    def test_nested_deletions_match_local_identity_and_dictionary_keys(self):
        """字段、复合身份参数、Schema 属性和页面引用按所属位置匹配，不串用同名项。"""

        baseline = _base_plan()
        _endpoint(baseline)["parameters"] = [{"in": "query", "name": "value", "schema": {"type": "string"}}]
        _contract(baseline)["schemas"]["Choice"] = {"oneOf": [{"type": "string"}]}
        baseline["pages"][0]["references"]["action_implementations"] = [{
            "actionId": "load", "stepBindings": [{"stepId": "fetch", "endpointId": _endpoint(baseline)["id"]}],
        }]
        current = deepcopy(baseline)
        current["entities"][0]["fields"] = [
            {"name": "phone", "type": "string", "_change_status": "deleted"},
            {**baseline["entities"][0]["fields"][0], "_change_status": "deleted"},
            {"name": "nickname", "type": "string", "_change_status": "added"},
        ]
        _endpoint(current)["parameters"] = [
            {"in": "header", "name": "value", "_change_status": "deleted"},
            {**deepcopy(_endpoint(baseline)["parameters"][0]), "_change_status": "deleted"},
        ]
        properties = _contract(current)["schemas"]["MorningGreetingResponse"]["properties"]
        properties["morningGreetingText"]["_change_status"] = "deleted"
        properties["temporary"] = {"type": "string", "_change_status": "deleted"}
        _contract(current)["schemas"]["Temporary"] = {"type": "string", "_change_status": "deleted"}
        choices = _contract(current)["schemas"]["Choice"]["oneOf"]
        choices[0]["_change_status"] = "deleted"
        choices.append({"type": "number", "_change_status": "deleted"})
        dependencies = current["pages"][0]["references"]["endpoint_dependencies"]
        dependencies[0]["_change_status"] = "deleted"
        dependencies.insert(0, {"endpoint_id": "temporary", "_change_status": "deleted"})
        steps = current["pages"][0]["references"]["action_implementations"][0]["stepBindings"]
        steps[0]["_change_status"] = "deleted"
        steps.insert(0, {"stepId": "temporary", "_change_status": "deleted"})
        cleaned = prune_unbased_deletions(current, baseline)
        self.assertEqual([item["name"] for item in cleaned["entities"][0]["fields"]], ["email", "nickname"])
        self.assertEqual(cleaned["entities"][0]["fields"][0]["_change_status"], "deleted")
        self.assertEqual(cleaned["entities"][0]["fields"][1]["_change_status"], "added")
        self.assertEqual([item["in"] for item in _endpoint(cleaned)["parameters"]], ["query"])
        self.assertNotIn("Temporary", _contract(cleaned)["schemas"])
        kept_properties = _contract(cleaned)["schemas"]["MorningGreetingResponse"]["properties"]
        self.assertNotIn("temporary", kept_properties)
        self.assertEqual(kept_properties["morningGreetingText"]["_change_status"], "deleted")
        self.assertEqual(_contract(cleaned)["schemas"]["Choice"]["oneOf"], [choices[0]])
        self.assertEqual(cleaned["pages"][0]["references"]["endpoint_dependencies"], [dependencies[1]])
        self.assertEqual(cleaned["pages"][0]["references"]["action_implementations"][0]["stepBindings"], [steps[1]])
        self.assertEqual(_endpoint(cleaned)["summary"], _endpoint(baseline)["summary"])

    def test_deleted_parent_keeps_only_formal_descendants(self):
        """整体删除只保留正式子项，已保存的实体和页面删除记录继续保留。"""

        baseline = _base_plan()
        current = deepcopy(baseline)
        current["entities"][0]["_change_status"] = "deleted"
        current["entities"][0]["fields"].append({"name": "temporary", "type": "string"})
        current["pages"][0]["_change_status"] = "deleted"
        current["pages"][0]["references"]["endpoint_dependencies"].append({"endpoint_id": "temporary"})
        cleaned = prune_unbased_deletions(current, baseline)
        self.assertEqual(cleaned["entities"][0]["_change_status"], "deleted")
        self.assertEqual(cleaned["entities"][0]["fields"], baseline["entities"][0]["fields"])
        self.assertEqual(cleaned["pages"][0]["references"], baseline["pages"][0]["references"])
        baseline["entities"][0]["_change_status"] = "deleted"
        baseline["pages"][0]["_change_status"] = "deleted"
        self.assertEqual(prune_unbased_deletions(current, baseline), cleaned)

    def test_iteration_draft_additions_do_not_reach_development_snapshot(self):
        """新迭代撤回的实体、契约和页面不进入开发快照，正式条目保持未变更。"""

        baseline = parse_source(render_source(_base_plan()))
        current = deepcopy(baseline)
        current["entities"].append({**deepcopy(baseline["entities"][0]), "id": "temporary_entity"})
        current["pages"].append({"pageId": "temporary_page", "references": {}})
        contract = {**deepcopy(_contract(baseline)), "id": "temporary_contract", "entity_ids": ["temporary_entity"]}
        for index, endpoint in enumerate(contract["endpoints"]):
            endpoint["id"] = f"temporary_contract.endpoint_{index}"
            endpoint["path"] = f"/temporary/{index}"
        current["api_contracts"].append(contract)
        candidate = preserve_deletion_records(current, baseline)
        cleaned = prune_unbased_deletions(candidate, baseline)
        self.assertEqual(cleaned, baseline)
        product = {"pageId": "home", "name": "首页", "actions": []}
        with tempfile.TemporaryDirectory() as workspace:
            write_technical_plan_carryover(workspace, source_branch="v1_0", plan=baseline,
                                           markdown=render_source(baseline))
            write_product_plan_carryover(workspace, source_branch="v1_0", pages={
                "home": {"requirement": product, "definition": {}, "development_page": product},
            })
            snapshot = build_development_change_snapshot(workspace, technical_plan=cleaned, product_plan={"pages": [product]})
        self.assertEqual(snapshot["entities"], {"greeting": "unchanged"})
        self.assertEqual(snapshot["pages"], {"home": "unchanged"})
        self.assertEqual(set(snapshot["endpoints"]), {_contract(baseline)["id"]})
        self.assertTrue(all(value == "unchanged" for value in snapshot["endpoints"][_contract(baseline)["id"]].values()))

    def test_generation_and_storage_clear_all_unbased_records_with_each_baseline_source(self):
        """首次规划、来源版本和正式修订都用真实生成校验与草稿保存清除残留记录。"""

        for source in ("empty", "carryover", "formal"):
            with self.subTest(source=source):
                harness = TechnicalPlanningRecoveryJourneyHarness()
                try:
                    formal = deepcopy(harness.candidate)
                    if source == "carryover":
                        write_technical_plan_carryover(harness.workspace, source_branch="v1_0", plan=formal,
                                                       markdown=render_source(formal))
                    elif source == "formal":
                        commit_technical_plan_document({"workspace": str(harness.workspace)}, {**formal, "confirmation_status": "confirmed"})
                    current = deepcopy(formal)
                    current["entities"].append({"id": "draft_entity", "name": "博客用户", "fields": [], "_change_status": "deleted"})
                    current["api_contracts"].append({"id": "draft_contract", "endpoints": [], "_change_status": "deleted"})
                    current["pages"].append({"pageId": "draft_page", "references": {}, "_change_status": "deleted"})
                    request = "补充前端架构说明。"
                    changeset = _changeset(current, request, [{
                        "op": "replace", "path": "/architecture/frontend", "expectedBefore": current["architecture"]["frontend"],
                        "value": current["architecture"]["frontend"] + " 补充本轮说明。",
                    }])
                    state = {
                        "workspace": str(harness.workspace), "workflow_scope": "application_planning", "request": request,
                        "requirement_spec": harness.requirement_spec, "product_plan": harness.product_plan,
                        "ui_designs": harness.ui_designs, "technical_plan": current,
                        "application_planning_recovery_boundary": application_planning_boundary_payload(
                            operation_id="clear-all-deletions", operation=ApplicationPlanningOperation.REVISE,
                            boundary=ApplicationPlanningRecoveryBoundary.GENERATION_READY,
                        ),
                    }
                    with patch(
                        "app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=changeset,
                    ):
                        generated = technical_planning_generate(state)
                    committed = technical_planning_commit({**state, **generated})
                    stored = json.loads(Path(committed["technical_plan_json_path"]).read_text(encoding="utf-8"))
                    for field, identity in (("entities", "id"), ("api_contracts", "id"), ("pages", "pageId")):
                        self.assertEqual({item[identity] for item in stored[field]}, {item[identity] for item in formal[field]})
                    self.assertEqual(committed["clarification"]["mode"], "technical_plan_confirmation")
                finally:
                    harness.close()

    def test_formal_revision_saves_and_confirms_without_draft_only_entities_or_pages(self):
        """独立正式修订同样清除整份草稿残留，确认前保留原正式文件且确认后没有幽灵项。"""

        harness = TechnicalPlanningRecoveryJourneyHarness()
        try:
            formal = deepcopy(harness.candidate)
            canonical = Path(commit_technical_plan_document(
                {"workspace": str(harness.workspace)}, {**formal, "confirmation_status": "confirmed"},
            ))
            canonical_before = canonical.read_bytes()
            current = deepcopy(formal)
            current["entities"].append({"id": "draft_user", "name": "博客用户", "fields": [], "_change_status": "deleted"})
            current["api_contracts"].append({"id": "draft_api", "endpoints": [], "_change_status": "deleted"})
            current["pages"].append({"pageId": "draft_page", "references": {}, "_change_status": "deleted"})
            active = SimpleNamespace(change_id="all-plan-deletions", request="补充前端架构说明。")
            changeset = _changeset(current, active.request, [{
                "op": "replace", "path": "/architecture/frontend", "expectedBefore": current["architecture"]["frontend"],
                "value": current["architecture"]["frontend"] + " 补充本轮说明。",
            }])
            with patch("app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=changeset):
                draft = _create_technical_plan_draft(harness.workspace, active, existing_plan=current)
            self.assertEqual(canonical.read_bytes(), canonical_before)
            _confirm_current_draft(harness.workspace, active, "technical-plan")
            confirmed = json.loads(canonical.read_text(encoding="utf-8"))
            for field, identity in (("entities", "id"), ("api_contracts", "id"), ("pages", "pageId")):
                expected = {item[identity] for item in formal[field]}
                self.assertEqual({item[identity] for item in draft["technicalPlan"][field]}, expected)
                self.assertEqual({item[identity] for item in confirmed[field]}, expected)
        finally:
            harness.close()

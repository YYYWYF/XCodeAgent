"""新迭代只继承技术规划删除后的有效内容。"""

from __future__ import annotations

from copy import deepcopy
from app.workspace.technical_plan_documents import persist_technical
from app.workspace.technical_plan_source import parse_source, render_source
from pathlib import Path
import tempfile
import unittest

from app.services.development_change_snapshot import build_development_change_snapshot
from app.services.iteration_service import StartIterationRequest, start_iteration
from app.services.technical_plan_carryover import (
    drop_generated_fields,
    read_technical_plan_carryover,
    _without_deleted_records, carryover_source,
)


class TechnicalPlanCarryoverTests(unittest.TestCase):
    """覆盖整份规划清理及真实迭代入口与开发比较的衔接。"""

    def test_removes_deleted_objects_and_list_items_without_changing_source(self) -> None:
        """交接移除顶层及嵌套删除条目，保留普通内容、顺序和原正式规划。"""

        source = {
            "entities": [
                {"id": "article", "fields": [
                    {"name": "title", "nullable": False},
                    {"name": "old_title", "_change_status": "deleted"},
                ]},
                {"id": "user", "_change_status": "deleted", "fields": [{"name": "id"}]},
            ],
            "api_contracts": [
                {"id": "articles", "endpoints": [
                    {"id": "articles.list", "request_schema_ref": None, "parameters": [
                        {"in": "query", "name": "title"},
                        {"in": "query", "name": "old", "_change_status": "deleted"},
                    ]},
                    {"id": "articles.publish", "_change_status": "deleted"},
                ], "schemas": {"Response": {"type": "object", "properties": {
                    "title": {"type": "string"},
                    "old_title": {"type": "string", "_change_status": "deleted"},
                }}, "OldResponse": {"type": "object", "_change_status": "deleted"}}},
                {"id": "users", "_change_status": "deleted", "endpoints": [{"id": "users.list"}]},
            ],
            "pages": [
                {"pageId": "home", "references": {"action_implementations": [
                    {"actionId": "list", "stepBindings": [
                        {"stepId": "load"}, {"stepId": "old", "_change_status": "deleted"},
                    ]},
                    {"actionId": "publish", "_change_status": "deleted"},
                ]}},
                {"pageId": "old", "_change_status": "deleted"},
            ],
            "architecture": {"notes": ["deleted", None, False]},
        }
        original = deepcopy(source)
        expected = {
            "entities": [{"id": "article", "fields": [{"name": "title", "nullable": False}]}],
            "api_contracts": [{"id": "articles", "endpoints": [
                {"id": "articles.list", "request_schema_ref": None,
                 "parameters": [{"in": "query", "name": "title"}]},
            ], "schemas": {"Response": {"type": "object", "properties": {"title": {"type": "string"}}}}}],
            "pages": [{"pageId": "home", "references": {"action_implementations": [
                {"actionId": "list", "stepBindings": [{"stepId": "load"}]},
            ]}}],
            "architecture": {"notes": ["deleted", None, False]},
        }

        self.assertEqual(_without_deleted_records(source), expected)
        self.assertEqual(source, original)
        # 本迭代正常内容比较仍保留删除事实，不受交接清理影响。
        self.assertEqual(drop_generated_fields(source), original)

    def test_start_iteration_does_not_recreate_previous_deletions_in_development(self) -> None:
        """真实新迭代入口清理旧删除；本轮删除与重新新增仍使用原开发比较逻辑。"""

        source = render_source({
            "entities": [{"id": "article", "name": "文章"}],
            "api_contracts": [{"id": "articles", "endpoints": [{"id": "articles.list"}]}],
            "pages": [{"pageId": "home"}],
        }).replace("| article |", "| article   |")
        current = parse_source(source)
        formal = deepcopy(current)
        formal["confirmation_status"] = "confirmed"
        formal["entities"].append({"id": "old", "_change_status": "deleted"})
        formal["api_contracts"][0]["endpoints"].append({"id": "articles.publish", "_change_status": "deleted"})
        formal["api_contracts"].append({"id": "old", "_change_status": "deleted", "endpoints": [{"id": "old.list"}]})
        formal["pages"].append({"pageId": "old", "_change_status": "deleted"})

        with tempfile.TemporaryDirectory() as raw:
            workspace = Path(raw)
            plans = workspace / ".devagentstudio" / "plans"
            plans.mkdir(parents=True)
            persist_technical(plans / "technical-plan.json", formal, text=source)

            start_iteration(StartIterationRequest(
                action="start_iteration", workspaceRoot=raw, branchName="v1_2", sourceBranchName="v1_1",
            ))

            self.assertEqual(read_technical_plan_carryover(workspace), current)
            self.assertEqual(carryover_source(workspace), source)
            self.assertFalse((plans / "technical-plan.json").exists())
            snapshot = build_development_change_snapshot(
                workspace, technical_plan=current, product_plan={"pages": []},
            )
            self.assertEqual(snapshot["entities"], {"article": "unchanged"})
            self.assertEqual(snapshot["endpoints"], {"articles": {"articles.list": "unchanged"}})
            self.assertNotIn("old", snapshot["pages"])

            deleted = deepcopy(current)
            deleted["api_contracts"][0]["endpoints"][0]["_change_status"] = "deleted"
            snapshot = build_development_change_snapshot(
                workspace, technical_plan=deleted, product_plan={"pages": []},
            )
            self.assertEqual(snapshot["endpoints"], {"articles": {"articles.list": "deleted"}})

            restored = deepcopy(current)
            restored["api_contracts"][0]["endpoints"].append({"id": "articles.publish"})
            snapshot = build_development_change_snapshot(
                workspace, technical_plan=restored, product_plan={"pages": []},
            )
            self.assertEqual(snapshot["endpoints"]["articles"]["articles.publish"], "added")

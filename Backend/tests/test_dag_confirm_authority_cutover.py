"""T11.6.4 Confirm authority cutover：Graph 只经 lifecycle 提升 Formal。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.graph.nodes.task_planning_adapter import (
    create_async_workflow_planning_adapter,
)
from app.graph.workflow import build_graph
from app.services.build_task_plan_lifecycle import confirm_pending_build_task_plan
from app.services.build_task_planning_service import run_mainline_planning
from app.services.dag_planning_orchestrator import DagPlanningError
from app.protocols.workflow.request import workflow_run_inputs
from app.services.unit_generation_contracts import UnitGenerationAttemptResult
from app.services.unit_generation import UnitGenerationInfrastructureError
from app.workspace.planning_run_documents import load_planning_run
from app.workspace.task_documents import (
    build_task_plan_json_path,
    build_task_plan_pending_json_path,
    load_confirmed_build_task_plan,
    load_pending_build_task_plan,
    validate_pending_self_digest,
    write_build_task_plan_json,
)
from tests.dag_planning_baseline_fixtures import (
    confirmed_baseline,
    execution_scope,
    formal_artifacts,
    project_plan,
    write_confirmed_endpoint_designs,
    workspace_snapshot,
    write_json,
)
from tests.dag_planning_orchestrator_fixtures import model_tasks
from tests.test_build_task_reuse_workspace import _ready_template


ARTIFACT_PATHS = {
    "requirement_spec": ".devagentstudio/specs/requirement-spec.json",
    "product_plan": ".devagentstudio/plans/product-plan.json",
    "ui_designs": ".devagentstudio/specs/ui-designs.json",
    "technical_plan": ".devagentstudio/plans/technical-plan.json",
}


class DagConfirmAuthorityCutoverTests(unittest.IsolatedAsyncioTestCase):
    """从真实 production Graph 串起生成、确认、Formal 投影与 Build 放行。"""

    def setUp(self) -> None:
        """隔离工作区并写入门禁正式产物。"""

        # 保留原确认权威矩阵的无设计基线，设计绑定由独立端到端用例覆盖。
        self.enterContext(patch("app.graph.nodes.task_planning_adapter.prepare_frontend_design", return_value=None))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.plan = project_plan()
        for key, payload in formal_artifacts(self.plan).items():
            write_json(self.workspace, ARTIFACT_PATHS[key], payload)
        write_confirmed_endpoint_designs(self.workspace, self.plan)
        self.snapshot_path = write_json(
            self.workspace,
            ".devagentstudio/cache/workspace-snapshot.json",
            workspace_snapshot(),
        )
        self.readiness = _ready_template(self.workspace)
        self.scope = execution_scope(name="customers")

    def _state(self, **overrides: object) -> dict:
        """构造 production 入口输入，允许覆盖确认动作。"""

        return {
            "resume_from": "prepare_build_tasks",
            "workspace": str(self.workspace),
            "project_plan": self.plan,
            "workspace_snapshot_path": str(self.snapshot_path),
            "build_execution_scope": self.scope,
            "owner_session_id": "session-confirm-cutover",
            "active_run_id": "workflow-confirm-cutover",
            "active_thread_id": "thread-confirm-cutover",
            **overrides,
        }

    def _model_stub(self):
        """返回严格候选正文的模型替身。"""

        async def generate(job, **_: object) -> UnitGenerationAttemptResult:
            tasks = model_tasks(job)
            return UnitGenerationAttemptResult(
                identity=job.identity,
                input_fingerprint=job.context.input_fingerprint,
                raw_response=json.dumps({"tasks": tasks}),
                tasks=tasks,
            )

        return generate

    async def _generate_pending(self, graph, thread_id: str) -> tuple[dict, dict]:
        """执行一次真实 generation，返回 Graph 结果与 Pending DraftIdentity。"""

        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ), patch(
            "app.services.dag_planning_orchestrator.generate_unit_candidate_once",
            new=self._model_stub(),
        ):
            result = await graph.ainvoke(
                self._state(),
                config={"configurable": {"thread_id": thread_id}},
            )
        pending = load_pending_build_task_plan(self._state())
        self.assertIsNotNone(pending)
        return result, validate_pending_self_digest(pending).model_dump(mode="json")

    async def _assert_cross_scope_confirmation(
        self,
        *,
        previous_scope: dict[str, str],
        current_scope: dict[str, str],
        thread_id: str,
    ) -> None:
        """串起旧 Formal、当前 Run、Pending 和 Confirm，核对每一层 scope invariant。"""

        formal = confirmed_baseline(self.plan, previous_scope)
        state = self._state(
            build_execution_scope=current_scope,
            active_run_id=f"workflow-{thread_id}",
            active_thread_id=thread_id,
        )
        write_build_task_plan_json(state, formal)

        planning_results = []
        confirm_results = []

        async def capture_planning(*args, **kwargs):
            """记录真实 Mainline Planning 返回的 ValidatedAssembledPlan。"""

            result = await run_mainline_planning(*args, **kwargs)
            planning_results.append(result)
            return result

        def capture_confirm(*args, **kwargs):
            """记录真实 ConfirmPromotionResult，同时保留 production lifecycle 行为。"""

            result = confirm_pending_build_task_plan(*args, **kwargs)
            confirm_results.append(result)
            return result

        adapter = create_async_workflow_planning_adapter(
            generate_once=self._model_stub(),
            planning_service=capture_planning,
            confirm_service=capture_confirm,
        )
        build_states: list[dict] = []

        def build_spy(build_state: dict) -> dict:
            """记录 Confirm 成功后唯一放行的 Build 状态。"""

            build_states.append(dict(build_state))
            return {"status": "completed", "phase": "build"}

        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ), patch("app.graph.nodes.build", new=build_spy):
            # 在 patch 生效后构建 Graph，确保 Confirm 成功确实进入 Build 节点。
            graph = build_graph(
                checkpointer=InMemorySaver(),
                prepare_build_tasks_node=adapter,
            )
            generated = await graph.ainvoke(
                state,
                config={"configurable": {"thread_id": thread_id}},
            )
            pending = load_pending_build_task_plan(state)
            planning_run = load_planning_run(state)
            self.assertIsNotNone(pending)
            self.assertIsNotNone(planning_run)
            identity = validate_pending_self_digest(pending)

            confirmed = await graph.ainvoke(
                {
                    **state,
                    # Confirm 必须沿用生成轮 inspect_workspace 写入的当前 Snapshot。
                    "workspace_snapshot_path": generated["workspace_snapshot_path"],
                    "build_task_plan_confirmation": {
                        "mode": "build_task_plan_confirmation",
                        "action": "confirm",
                        "planning_run_id": identity.planning_run_id,
                        "draft_digest": identity.draft_digest,
                    },
                },
                config={"configurable": {"thread_id": thread_id}},
            )

        self.assertEqual(len(planning_results), 1)
        assembled = planning_results[0].validated_assembled_plan.assembly.assembled_plan
        self.assertEqual(assembled["build_execution_scope"], current_scope)
        self.assertNotIn("confirmed_from", assembled)
        self.assertNotIn("last_update", assembled)
        self.assertEqual(planning_run["build_execution_scope"], current_scope)
        self.assertEqual(pending["build_execution_scope"], current_scope)
        self.assertEqual(identity.build_execution_scope, current_scope)
        self.assertEqual(generated["build_task_plan"]["build_execution_scope"], current_scope)
        self.assertEqual(confirm_results[0].status, "confirmed")

        confirmed_plan = load_confirmed_build_task_plan(self.workspace)
        self.assertIsNotNone(confirmed_plan)
        self.assertEqual(confirmed_plan["build_execution_scope"], current_scope)
        self.assertEqual(confirmed["build_task_plan"]["build_execution_scope"], current_scope)
        self.assertEqual(len(build_states), 1)
        self.assertEqual(build_states[0]["build_task_plan"]["build_execution_scope"], current_scope)
        self.assertFalse(build_task_plan_pending_json_path(state).exists())

    async def test_endpoint_baseline_to_page_pending_confirm_keeps_current_scope(self) -> None:
        """Confirmed endpoint A → Planning page B → Pending → Confirm 不得回泄 endpoint root。"""

        await self._assert_cross_scope_confirmation(
            previous_scope=execution_scope(target_type="endpoint", name="orders"),
            current_scope=execution_scope(name="customers"),
            thread_id="thread-cross-endpoint-page",
        )

    async def test_page_baseline_to_endpoint_pending_confirm_keeps_current_scope(self) -> None:
        """Confirmed page A → Planning endpoint B → Pending → Confirm 对称保持当前 scope。"""

        await self._assert_cross_scope_confirmation(
            previous_scope=execution_scope(name="orders"),
            current_scope=execution_scope(target_type="endpoint", name="customers"),
            thread_id="thread-cross-page-endpoint",
        )

    async def test_confirm_resume_promotes_formal_and_releases_build(self) -> None:
        """generation→Pending→确认→lifecycle Formal→Graph 投影→Build 放行。"""

        build_states: list[dict] = []
        def build_spy(state: dict) -> dict:
            build_states.append(dict(state))
            return {"status": "completed", "phase": "build"}

        # build 节点必须在编译前替换，否则 Confirm 放行后真实 Build 会启动。
        with patch("app.graph.nodes.build", new=build_spy):
            graph = build_graph(checkpointer=InMemorySaver())
            thread = "thread-confirm-cutover"
            generated, identity = await self._generate_pending(graph, thread)
            self.assertEqual(generated["status"], "requires_user_input")
            self.assertFalse(build_task_plan_json_path(self._state()).exists())

            confirm_state = self._state(
                workspace_snapshot_path=generated["workspace_snapshot_path"],
                build_task_plan_confirmation={
                    "mode": "build_task_plan_confirmation",
                    "action": "confirm",
                    "planning_run_id": identity["planning_run_id"],
                    "draft_digest": identity["draft_digest"],
                }
            )
            with patch(
                "app.graph.nodes.task_planning_adapter.load_template_state",
                return_value=self.readiness,
            ):
                confirmed = await graph.ainvoke(
                    confirm_state,
                    config={"configurable": {"thread_id": thread}},
                )

        # lifecycle Confirm 是唯一提升 authority：Formal 带精确 confirmed_from。
        formal = load_confirmed_build_task_plan(self.workspace)
        self.assertIsNotNone(formal)
        self.assertEqual(formal["confirmation_status"], "confirmed")
        self.assertEqual(
            formal["confirmed_from"],
            {
                "planning_run_id": identity["planning_run_id"],
                "draft_digest": identity["draft_digest"],
            },
        )
        # Pending 在提交后被清理，Formal 保留。
        self.assertFalse(build_task_plan_pending_json_path(self._state()).exists())
        # Graph 把 Formal 投影为已确认状态并放行到 Build 节点。
        self.assertEqual(confirmed["clarification"], {})
        self.assertEqual(confirmed["build_task_plan"]["confirmation_status"], "confirmed")
        self.assertEqual(
            confirmed["build_task_plan_path"],
            str(build_task_plan_json_path(self._state())),
        )
        self.assertEqual(len(build_states), 1)
        self.assertEqual(build_states[0]["clarification"], {})
        self.assertEqual(
            build_states[0]["build_task_plan"]["confirmation_status"], "confirmed"
        )
        self.assertEqual(
            build_states[0]["build_task_plan_path"],
            str(build_task_plan_json_path(self._state())),
        )

    async def test_stale_draft_confirm_is_rejected_and_keeps_new_pending(self) -> None:
        """Pending A 被 B 替换后，用 A 的 DraftIdentity 确认必须 stale。"""

        graph = build_graph(checkpointer=InMemorySaver())
        _, identity_a = await self._generate_pending(graph, "thread-stale-a")
        _, identity_b = await self._generate_pending(graph, "thread-stale-b")
        self.assertNotEqual(
            identity_a["planning_run_id"], identity_b["planning_run_id"]
        )
        pending_b_path = build_task_plan_pending_json_path(self._state())
        pending_b_bytes = pending_b_path.read_bytes()

        stale_state = self._state(
            build_task_plan_confirmation={
                "mode": "build_task_plan_confirmation",
                "action": "confirm",
                "planning_run_id": identity_a["planning_run_id"],
                "draft_digest": identity_a["draft_digest"],
            }
        )
        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ):
            result = await graph.ainvoke(
                stale_state,
                config={"configurable": {"thread_id": "thread-stale-a"}},
            )

        # 过期确认不写 Formal，也不覆盖较新的 Pending B。
        self.assertFalse(build_task_plan_json_path(self._state()).exists())
        self.assertEqual(pending_b_path.read_bytes(), pending_b_bytes)
        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(result["planning_run_id"], identity_b["planning_run_id"])
        self.assertEqual(result["draft_digest"], identity_b["draft_digest"])
        self.assertTrue(result["build_task_plan_confirmation"]["errors"])

    async def test_regenerate_resume_consumes_old_pending_and_projects_new_identity(self) -> None:
        """结构化 Regenerate 应回到同一节点并生成全新 Pending identity。"""

        graph = build_graph(checkpointer=InMemorySaver())
        thread = "thread-regenerate-cutover"
        _, old_identity = await self._generate_pending(graph, thread)

        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ), patch(
            "app.services.dag_planning_orchestrator.generate_unit_candidate_once",
            new=self._model_stub(),
        ), patch(
            "app.services.dag_planning_regeneration._new_planning_run_id",
            return_value="planning-regenerated-cutover",
        ):
            regenerated = await graph.ainvoke(
                self._state(
                    build_task_plan_confirmation={
                        "mode": "build_task_plan_confirmation",
                        "action": "regenerate",
                        "planning_run_id": old_identity["planning_run_id"],
                        "draft_digest": old_identity["draft_digest"],
                    }
                ),
                config={"configurable": {"thread_id": thread}},
            )

        pending = load_pending_build_task_plan(self._state())
        new_identity = validate_pending_self_digest(pending)
        self.assertEqual(regenerated["status"], "requires_user_input")
        self.assertEqual(new_identity.planning_run_id, "planning-regenerated-cutover")
        self.assertNotEqual(new_identity.planning_run_id, old_identity["planning_run_id"])
        self.assertNotEqual(new_identity.draft_digest, old_identity["draft_digest"])
        self.assertEqual(regenerated["planning_run_id"], new_identity.planning_run_id)
        self.assertEqual(regenerated["draft_digest"], new_identity.draft_digest)
        self.assertEqual(
            regenerated["build_task_plan_confirmation"]["actionValues"],
            ["confirm", "abandon", "regenerate"],
        )
        self.assertFalse(build_task_plan_json_path(self._state()).exists())

    async def test_stale_regenerate_request_keeps_pending_a_unchanged(self) -> None:
        """Regenerate 尚未命中当前 DraftIdentity 时不能提前消费 Pending A。"""

        graph = build_graph(checkpointer=InMemorySaver())
        _, identity = await self._generate_pending(graph, "thread-stale-regenerate")
        pending_path = build_task_plan_pending_json_path(self._state())
        pending_bytes = pending_path.read_bytes()

        result = await graph.ainvoke(
            self._state(
                build_task_plan_confirmation={
                    "mode": "build_task_plan_confirmation",
                    "action": "regenerate",
                    "planning_run_id": "planning-not-current",
                    "draft_digest": "a" * 64,
                }
            ),
            config={"configurable": {"thread_id": "thread-stale-regenerate"}},
        )

        self.assertEqual(pending_path.read_bytes(), pending_bytes)
        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(
            result["planning_run_id"],
            identity["planning_run_id"],
        )
        self.assertTrue(result["build_task_plan_confirmation"]["errors"])

    async def test_regenerate_failure_does_not_resurrect_consumed_pending_a(self) -> None:
        """旧 Pending 消费后新 DAG 失败时只保留失败 Run，绝不复活 A。"""

        graph = build_graph(checkpointer=InMemorySaver())
        thread = "thread-regenerate-failure"
        _, old_identity = await self._generate_pending(graph, thread)

        async def fail_generation(job, **_: object) -> UnitGenerationAttemptResult:
            """模拟新 PlanningRun 的模型生成基础设施失败。"""

            raise UnitGenerationInfrastructureError(
                identity=job.identity,
                stage="model_invoke",
                cause=RuntimeError("simulated regenerate failure"),
            )

        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ), patch(
            "app.services.dag_planning_orchestrator.generate_unit_candidate_once",
            new=fail_generation,
        ), patch(
            "app.services.dag_planning_regeneration._new_planning_run_id",
            return_value="planning-regenerate-failure",
        ):
            with self.assertRaises(DagPlanningError):
                await graph.ainvoke(
                    self._state(
                        build_task_plan_confirmation={
                            "mode": "build_task_plan_confirmation",
                            "action": "regenerate",
                            "planning_run_id": old_identity["planning_run_id"],
                            "draft_digest": old_identity["draft_digest"],
                        }
                    ),
                    config={"configurable": {"thread_id": thread}},
                )

        self.assertIsNone(load_pending_build_task_plan(self._state()))
        self.assertFalse(build_task_plan_json_path(self._state()).exists())

    async def test_non_confirm_action_never_reaches_confirm_service(self) -> None:
        """非 confirm 的 build_task_plan_confirmation 必须 fail closed，不提升 Formal。"""

        graph = build_graph(checkpointer=InMemorySaver())
        _, identity = await self._generate_pending(graph, "thread-non-confirm")
        pending_path = build_task_plan_pending_json_path(self._state())
        pending_bytes = pending_path.read_bytes()
        confirm_spy = Mock(
            side_effect=AssertionError("非 confirm action 不得调用 confirm_service")
        )
        adapter = create_async_workflow_planning_adapter(confirm_service=confirm_spy)
        guarded_graph = build_graph(
            checkpointer=InMemorySaver(),
            prepare_build_tasks_node=adapter,
        )

        with patch(
            "app.graph.nodes.task_planning_adapter.load_template_state",
            return_value=self.readiness,
        ):
            result = await guarded_graph.ainvoke(
                self._state(
                    build_task_plan_confirmation={
                        "mode": "build_task_plan_confirmation",
                        "action": "abandon",
                        "planning_run_id": identity["planning_run_id"],
                        "draft_digest": identity["draft_digest"],
                    }
                ),
                config={"configurable": {"thread_id": "thread-non-confirm"}},
            )

        # 非法动作 fail closed：Confirm authority 零调用、Formal 未写入、Pending 原样保留。
        confirm_spy.assert_not_called()
        self.assertFalse(build_task_plan_json_path(self._state()).exists())
        self.assertEqual(pending_path.read_bytes(), pending_bytes)
        self.assertEqual(result["status"], "requires_user_input")
        self.assertTrue(result["build_task_plan_confirmation"]["errors"])

    def test_request_parser_forwards_exact_draft_identity(self) -> None:
        """协议层把前端 camelCase 身份转发为 adapter 读取的 snake_case 字段。"""

        digest = "b" * 64
        inputs = workflow_run_inputs(
            {
                "request": "确认任务规划",
                "clarificationAnswers": {
                    "build_task_plan_confirmation": {
                        "action": "confirm",
                        "planningRunId": "planning-forward-1",
                        "draftDigest": digest,
                    }
                },
            }
        )
        self.assertEqual(inputs["resume_from"], "prepare_build_tasks")
        self.assertEqual(
            inputs["resume_values"]["build_task_plan_confirmation"],
            {
                "mode": "build_task_plan_confirmation",
                "action": "confirm",
                "planning_run_id": "planning-forward-1",
                "draft_digest": digest,
            },
        )

    def test_request_parser_accepts_snake_case_and_rejects_abandon(self) -> None:
        """兼容 snake_case 身份和 Regenerate；abandon 仍由计划控制流处理。"""

        digest = "c" * 64
        forwarded = workflow_run_inputs(
            {
                "request": "确认任务规划",
                "clarificationAnswers": {
                    "build_task_plan_confirmation": {
                        "action": "confirm",
                        "planning_run_id": "planning-forward-2",
                        "draft_digest": digest,
                    }
                },
            }
        )
        forwarded_confirmation = forwarded["resume_values"][
            "build_task_plan_confirmation"
        ]
        self.assertEqual(
            forwarded_confirmation["planning_run_id"], "planning-forward-2"
        )
        self.assertEqual(forwarded_confirmation["draft_digest"], digest)
        regenerated = workflow_run_inputs(
            {
                "request": "重新生成任务规划",
                "clarificationAnswers": {
                    "build_task_plan_confirmation": {
                        "action": "regenerate",
                        "planningRunId": "planning-forward-2",
                        "draftDigest": digest,
                    }
                },
            }
        )
        self.assertEqual(regenerated["resume_from"], "prepare_build_tasks")
        self.assertEqual(
            regenerated["resume_values"]["build_task_plan_confirmation"],
            {
                "mode": "build_task_plan_confirmation",
                "action": "regenerate",
                "planning_run_id": "planning-forward-2",
                "draft_digest": digest,
            },
        )
        abandoned = workflow_run_inputs(
            {
                "request": "放弃任务规划",
                "clarificationAnswers": {
                    "build_task_plan_confirmation": {
                        "action": "abandon",
                        "planningRunId": "planning-forward-2",
                        "draftDigest": digest,
                    }
                },
            }
        )
        self.assertEqual(
            abandoned["resume_values"].get("build_task_plan_confirmation", {}), {}
        )


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.domain.application_planning_interaction import ApplicationPlanningInteraction
from app.graph.application_planning_interrupts import (
    application_planning_review_payload,
    resume_application_planning_review,
    validate_application_planning_review_action,
)
from app.protocols.workflow.request import workflow_run_inputs
from app.protocols.workflow.runtime import (
    _validate_application_planning_resume,
    build_workflow_ag_ui_stream,
)


def _submission(
    artifact: str,
    action: str,
    *,
    request: str = "",
    answers: dict | None = None,
    ui_action: dict | None = None,
) -> ApplicationPlanningInteraction:
    """构造通过信封校验的审阅动作，供 action-stage 组合测试复用。"""

    return ApplicationPlanningInteraction.model_validate(
        {
            "gateId": "gate",
            "artifact": artifact,
            "artifactRevision": "revision",
            "action": action,
            "request": request,
            "answers": answers or {},
            **({"uiAction": ui_action} if ui_action is not None else {}),
        }
    )


class ApplicationPlanningStructuredActionTests(unittest.TestCase):
    """验证正式产物审阅门只接受当前阶段允许的结构化动作。"""

    def test_answer_is_rejected_on_confirmation_card(self) -> None:
        """确认卡不能把 answer 误当成澄清回答。"""

        with self.assertRaisesRegex(ValueError, "不允许 action=answer"):
            validate_application_planning_review_action(
                {
                    "clarification": {
                        "status": "requires_user_input",
                        "mode": "requirement_document_confirmation",
                        "questions": [{"id": "confirmation"}],
                    }
                },
                "requirement_document",
                _submission("requirement_document", "answer", answers={"answer": "继续"}),
            )

    def test_confirm_is_rejected_on_generation_error_card(self) -> None:
        """生成失败恢复卡必须使用 revise，不能伪装成正式确认。"""

        with self.assertRaisesRegex(ValueError, "clarification.mode"):
            validate_application_planning_review_action(
                {
                    "clarification": {
                        "status": "requires_user_input",
                        "mode": "technical_plan_generation_error",
                        "questions": [],
                    }
                },
                "technical_planning",
                _submission(
                    "technical_plan",
                    "confirm",
                    request="确认技术规划，只保留首页",
                ),
            )

    def test_misrouted_requirement_document_checkpoint_can_confirm(self) -> None:
        """已被旧回复误挂到 requirements 的联合文档门仍能消费原 gate 并续跑。"""

        state = {
            "requirement_spec": {"confirmation_status": "pending_user_confirmation"},
            "product_plan": {"confirmation_status": "pending_user_confirmation"},
            "clarification": {
                "status": "requires_user_input",
                "mode": "requirement_document_confirmation",
                "questions": [{"id": "confirmation"}],
            },
        }
        payload = application_planning_review_payload(state, "requirements")
        submission = ApplicationPlanningInteraction(
            gateId=payload["gateId"],
            artifact=payload["artifact"],
            artifactRevision=payload["artifactRevision"],
            action="confirm",
            request="确认需求文档，继续",
        )

        with patch(
            "app.graph.application_planning_interrupts.interrupt",
            return_value=submission.model_dump(by_alias=True),
        ):
            command = resume_application_planning_review(state, "requirements")

        self.assertEqual(command.goto, "product_planning")
        self.assertEqual(command.update["application_planning_interaction"]["action"], "confirm")

    def test_runtime_prevalidation_accepts_misrouted_requirement_document_confirm(self) -> None:
        """Graph 恢复前的动作校验也必须识别旧 checkpoint 的联合文档语义。"""

        state = {
            "requirement_spec": {
                "confirmation_status": "pending_user_confirmation"
            },
            "product_plan": {
                "confirmation_status": "pending_user_confirmation"
            },
            "clarification": {
                "status": "requires_user_input",
                "mode": "requirement_document_confirmation",
                "questions": [{"id": "confirmation"}],
            },
        }
        pending = application_planning_review_payload(state, "requirements")
        snapshot = SimpleNamespace(
            values=state,
            tasks=(
                SimpleNamespace(
                    interrupts=(SimpleNamespace(value=pending, id="interrupt-id"),)
                ),
            ),
        )

        _validate_application_planning_resume(
            snapshot,
            {
                "gateId": pending["gateId"],
                "artifact": pending["artifact"],
                "artifactRevision": pending["artifactRevision"],
                "action": "confirm",
                "request": "确认需求文档，继续",
            },
        )

    def test_ui_action_is_rejected_outside_ui_review(self) -> None:
        """UI 子动作不能在 ProductPlan 确认阶段执行。"""

        with self.assertRaises(ValueError):
            _submission(
                "requirement_document",
                "ui_action",
                ui_action={"action": "skip"},
            )

    def test_design_change_is_allowed_from_any_review_gate(self) -> None:
        """设计聊天动作可以从任一正式产物审阅门进入统一意图路由。"""

        validate_application_planning_review_action(
            {
                "clarification": {
                    "status": "requires_user_input",
                    "mode": "technical_plan_generation_error",
                    "questions": [],
                }
            },
            "technical_planning",
            _submission(
                "technical_plan",
                "design_change",
                request="把首页改成深色数据看板",
            ),
        )

    def test_planning_stage_entry_only_accepts_explicit_enter_action(self) -> None:
        """UI 完成后的入口门禁不能把普通确认误当成进入计划阶段。"""

        state = {
            "ui_designs": {"confirmation_status": "skipped"},
            "clarification": {
                "status": "completed",
                "mode": "ui_design_confirmation",
                "questions": [],
            }
        }
        validate_application_planning_review_action(
            state,
            "planning_stage_entry",
            _submission("ui_designs", "enter_planning"),
        )
        with self.assertRaisesRegex(ValueError, "只允许 action=enter_planning"):
            validate_application_planning_review_action(
                state,
                "planning_stage_entry",
                _submission("ui_designs", "confirm"),
            )

    def test_generation_error_retry_preserves_failed_candidate(self) -> None:
        """生成失败卡的 revise 必须保留 repair candidate 并继续既有修复路由。"""

        failed_candidate = {"artifact_type": "technical-plan", "marker": "failed-v2"}
        state = {
            "technical_plan": {"artifact_type": "technical-plan", "marker": "v1"},
            "technical_plan_repair_candidate": failed_candidate,
            "technical_plan_repair_errors": ["schema invalid"],
            "clarification": {
                "status": "requires_user_input",
                "mode": "technical_plan_generation_error",
                "questions": [],
            },
        }
        payload = application_planning_review_payload(state, "technical_planning")
        submission = {
            "gateId": payload["gateId"],
            "artifact": payload["artifact"],
            "artifactRevision": payload["artifactRevision"],
            "action": "revise",
            "request": "请继续修复技术规划",
        }

        with patch(
            "app.graph.application_planning_interrupts.interrupt",
            return_value=submission,
        ):
            command = resume_application_planning_review(
                state,
                "technical_planning",
            )

        self.assertNotIn("technical_plan_repair_candidate", command.update)
        self.assertNotIn("technical_plan_repair_errors", command.update)
        self.assertNotIn("design_change_submission", command.update)
        self.assertEqual(command.update["product_conversation_result"], {})

    def test_ui_action_with_long_original_request_does_not_merge_or_fail_prevalidation(
        self,
    ) -> None:
        """超长需求描述触发 UI 单页生成时，ui_action 不拼接 originalRequest 且通过恢复校验。"""

        state = {
            "ui_designs": {
                "confirmation_status": "pending_user_confirmation",
                "pages": [{"pageId": "schedule_workspace", "status": "pending"}],
            },
            "clarification": {
                "status": "requires_user_input",
                "mode": "ui_design_confirmation",
                "questions": [{"id": "ui_design_confirmation"}],
            },
        }
        pending = application_planning_review_payload(state, "ui_confirmation")
        snapshot = SimpleNamespace(
            values=state,
            tasks=(
                SimpleNamespace(
                    interrupts=(SimpleNamespace(value=pending, id="interrupt-id"),)
                ),
            ),
        )
        long_original_request = "详" * 25000
        inputs = workflow_run_inputs(
            {
                "messages": [{"role": "user", "content": "请根据本轮确认继续创建规划。"}],
                "forwardedProps": {
                    "workflowScope": "application_planning",
                    "originalRequest": long_original_request,
                    "applicationPlanningInteraction": {
                        "gateId": pending["gateId"],
                        "artifact": pending["artifact"],
                        "artifactRevision": pending["artifactRevision"],
                        "action": "ui_action",
                        "answers": {
                            "ui_design_action": {
                                "pageId": "schedule_workspace",
                                "action": "regenerate",
                            }
                        },
                        "uiAction": {
                            "pageId": "schedule_workspace",
                            "action": "regenerate",
                        },
                    },
                },
            }
        )
        interaction = inputs["application_planning_interaction"]
        self.assertEqual(interaction["request"], "")
        _validate_application_planning_resume(snapshot, interaction)

    def test_clarification_answer_with_long_original_request_passes_prevalidation(
        self,
    ) -> None:
        """多素材生成的超长需求描述在澄清回答轮合并后仍应通过中断校验。"""

        state = {
            "requirement_spec": {"confirmation_status": "pending_user_input"},
            "clarification": {
                "status": "requires_user_input",
                "mode": "ask_user_question",
                "questions": [{"id": "q1", "question": "是否需要审批流？"}],
            },
        }
        pending = application_planning_review_payload(state, "requirements")
        snapshot = SimpleNamespace(
            values=state,
            tasks=(
                SimpleNamespace(
                    interrupts=(SimpleNamespace(value=pending, id="interrupt-id"),)
                ),
            ),
        )
        long_original_request = "需" * 25000
        inputs = workflow_run_inputs(
            {
                "messages": [{"role": "user", "content": "请根据本轮确认继续创建规划。"}],
                "forwardedProps": {
                    "workflowScope": "application_planning",
                    "originalRequest": long_original_request,
                    "applicationPlanningInteraction": {
                        "gateId": pending["gateId"],
                        "artifact": pending["artifact"],
                        "artifactRevision": pending["artifactRevision"],
                        "action": "answer",
                        "answers": {"是否需要审批流？": "需要单级审批"},
                    },
                },
            }
        )
        interaction = inputs["application_planning_interaction"]
        self.assertGreater(len(interaction["request"]), 25000)
        self.assertIn("需要单级审批", interaction["request"])
        _validate_application_planning_resume(snapshot, interaction)

    def test_application_planning_prevalidation_failure_preserves_planning_phase(
        self,
    ) -> None:
        """规划中断在进入节点前校验失败时，失败快照保留实际规划节点而非开发节点。"""

        state = {
            "ui_designs": {
                "confirmation_status": "pending_user_confirmation",
                "pages": [{"pageId": "schedule_workspace", "status": "pending"}],
            },
            "clarification": {
                "status": "requires_user_input",
                "mode": "ui_design_confirmation",
                "questions": [{"id": "ui_design_confirmation"}],
            },
        }
        pending = application_planning_review_payload(state, "ui_confirmation")
        snapshot = SimpleNamespace(
            values=state,
            tasks=(
                SimpleNamespace(
                    interrupts=(SimpleNamespace(value=pending, id="interrupt-id"),)
                ),
            ),
        )
        fake_graph = SimpleNamespace(aget_state=AsyncMock(return_value=snapshot))
        payload = {
            "threadId": "planning-thread-1",
            "runId": "planning-run-1",
            "messages": [{"role": "user", "content": "请根据本轮确认继续创建规划。"}],
            "forwardedProps": {
                "workflowScope": "application_planning",
                "applicationPlanningInteraction": {
                    "gateId": "ui_designs:expired-gate",
                    "artifact": "ui_designs",
                    "artifactRevision": pending["artifactRevision"],
                    "action": "ui_action",
                    "uiAction": {
                        "pageId": "schedule_workspace",
                        "action": "regenerate",
                    },
                },
            },
        }

        async def _collect_frames() -> list[dict]:
            """收集 AG-UI SSE 流里的全部事件帧。"""

            stream = build_workflow_ag_ui_stream(
                graph=fake_graph,
                payload=payload,
                accept="text/event-stream",
            )
            frames: list[dict] = []
            async for chunk in stream:
                for line in chunk.splitlines():
                    if line.startswith("data: "):
                        frames.append(json.loads(line[6:]))
            return frames

        with patch(
            "app.services.execution_cleanup.best_effort_checkpoint_housekeeping",
            new_callable=AsyncMock,
        ):
            frames = asyncio.run(_collect_frames())
        workflow_events = [
            frame["value"]
            for frame in frames
            if frame.get("type") == "CUSTOM" and frame.get("name") == "workflow-run"
        ]
        self.assertTrue(workflow_events)
        final_workflow = workflow_events[-1]
        self.assertEqual(final_workflow["summary"]["status"], "failed")
        self.assertEqual(final_workflow["summary"]["phase"], "ui_confirmation")
        self.assertEqual(final_workflow["state"]["phase"], "ui_confirmation")
        self.assertEqual(final_workflow["state"]["planning_node"], "ui_confirmation")


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk

from app.agents.main import requirements_analyzer
from app.graph.application_planning_workflow import (
    _reconcile_confirmed_revision,
    _reconcile_revision_template_capabilities,
    _technical_planning,
    _requirements,
    _route_requirements,
    _route_start,
    _route_ui_confirmation,
)
from app.domain.application_lifecycle import (
    ApplicationLifecycleStage,
    ApplicationLifecycleStatus,
)
from app.domain.application_revision import ActiveFormalRevision, RevisionImpact, RevisionTarget
from app.domain.execution_recovery import DurableExecutionRecord, DurableExecutionStatus
from app.persistence.execution_recovery import insert_execution
from app.protocols.application_page_planning import (
    _prepare_retry_template_reconcile_payload,
    application_page_planning_capabilities,
    build_application_page_planning_ag_ui_stream,
)
from app.protocols.workflow.projection import _workflow_confirmation_artifact
from app.services.application_planning_persistence import confirm_application_planning_artifacts
from app.services.application_lifecycle import (
    ApplicationLifecycleConflictError,
    create_application_lifecycle,
    load_application_lifecycle,
    write_application_lifecycle,
)
from app.services.application_revision_lifecycle import (
    register_revision_impact,
    submit_revision_impact,
)
from app.services.template_reconcile.finalization import (
    claim_template_reconcile_finalization,
)
from app.services.template_reconcile.service import TemplateReconcileService
from app.services.requirement_spec import create_requirement_spec
from app.services.product_plan import create_product_plan
from app.workspace.spec_documents import (
    write_requirement_spec_draft_document,
)


def _write_application_config(workspace: Path, datasource_type: str = "database") -> None:
    """为应用规划草稿保存测试写入最小的权威数据源配置。"""

    application_dir = workspace / ".devagentstudio"
    application_dir.mkdir(parents=True, exist_ok=True)
    (application_dir / "application.json").write_text(
        json.dumps({"schemaVersion": 2, "datasource": {"type": datasource_type}}),
        encoding="utf-8",
    )


def _confirmed_state(workspace: Path) -> dict[str, object]:
    """构造包含四阶段当前正式产物的最小状态。"""

    requirement_path = workspace / ".devagentstudio" / "specs" / "requirement-spec.md"
    product_plan_path = workspace / ".devagentstudio" / "plans" / "product-plan.md"
    technical_plan_path = workspace / ".devagentstudio" / "plans" / "technical-plan.json"
    requirement_path.parent.mkdir(parents=True, exist_ok=True)
    product_plan_path.parent.mkdir(parents=True, exist_ok=True)
    requirement_path.write_text("# RequirementSpec\n\n任务中心需求。\n", encoding="utf-8")
    product_plan_path.write_text("# ProductPlan\n\n任务中心产品规划。\n", encoding="utf-8")
    requirement_spec = create_requirement_spec("创建任务中心")
    requirement_spec["confirmation_status"] = "confirmed"
    product_plan = create_product_plan(requirement_spec)
    product_plan["confirmation_status"] = "confirmed"
    technical_plan = {
        "artifact_type": "technical-plan",
        "confirmation_status": "confirmed",
        "architecture": {},
        "engineering_design": {"module_boundaries": [], "data_models": []},
        "api_contracts": [],
        "pages": [],
    }
    state = {
        "workspace": str(workspace),
        "requirement_spec_path": str(requirement_path),
        "product_plan_path": str(product_plan_path),
        "technical_plan_json_path": str(technical_plan_path),
        "requirement_spec": requirement_spec,
        "product_plan": product_plan,
        "ui_designs": {"confirmation_status": "confirmed", "pages": []},
        "technical_plan": technical_plan,
    }
    requirement_path.with_suffix(".json").write_text(
        json.dumps(state["requirement_spec"], ensure_ascii=False), encoding="utf-8"
    )
    product_plan_path.with_suffix(".json").write_text(
        json.dumps(state["product_plan"], ensure_ascii=False), encoding="utf-8"
    )
    (workspace / ".devagentstudio" / "specs" / "ui-designs.json").write_text(
        json.dumps(state["ui_designs"], ensure_ascii=False), encoding="utf-8"
    )
    technical_plan_path.with_suffix(".json").write_text(
        json.dumps(state["technical_plan"], ensure_ascii=False), encoding="utf-8"
    )
    return state


def _write_planning_stage_entry_lifecycle(
    workspace: Path,
) -> None:
    """只准备共享应用身份；规划位置由本次 Graph 输入或文档给出。"""

    state = create_application_lifecycle(
        application_id=workspace.name,
        application_name="业务管理应用",

    )
    write_application_lifecycle(workspace, state)


class ApplicationPagePlanningTests(unittest.TestCase):
    def test_checkpoint_recovery_projects_confirmation_without_running_graph(self) -> None:
        """冷启动恢复只读取 checkpoint，并重新投影需求确认卡。"""

        class RecoveryGraph:
            """提供只读 checkpoint 接口，并在错误调用执行方法时失败。"""

            async def aget_state(self, config: dict[str, object]):
                """返回同一 thread 的待确认需求状态。"""

                self.config = config
                return type(
                    "Snapshot",
                    (),
                    {
                        "values": self.values,
                        "tasks": (
                            SimpleNamespace(
                                interrupts=(
                                    SimpleNamespace(
                                        id="requirement-review",
                                        value={
                                            "type": "application_planning_review",
                                            "gateId": "requirement_document:test",
                                            "artifact": "requirement_document",
                                            "artifactRevision": "test",
                                            "phase": "requirement_document",
                                            "clarification": self.values["clarification"],
                                        },
                                    ),
                                )
                            ),
                        ),
                    },
                )()

            async def astream(self, *_args, **_kwargs):
                """禁止恢复动作执行 Graph。"""

                raise AssertionError("恢复动作不应执行 Graph。")

        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / ".devagentstudio" / "drafts" / "specs" / "requirement-spec.md"
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text("# RequirementSpec\n\n待确认需求。\n", encoding="utf-8")
            product_artifact = Path(directory) / ".devagentstudio/drafts/plans/product-plan.md"
            product_artifact.parent.mkdir(parents=True, exist_ok=True)
            product_artifact.write_text("# ProductPlan\n", encoding="utf-8")
            write_application_lifecycle(directory, create_application_lifecycle(
                application_id="app-1", application_name="任务中心"))
            now = datetime.now(timezone.utc)
            asyncio.run(
                insert_execution(
                    DurableExecutionRecord(
                        run_id="original-run",
                        thread_id="planning-thread",
                        workspace=directory,
                        project_id="app-1",
                        execution_kind="application_planning",
                        workflow_scope="application_planning",
                        first_node="requirements",
                        current_node="product_planning",
                        status=DurableExecutionStatus.AWAITING_USER,
                        started_at=now,
                        updated_at=now,
                    )
                )
            )
            graph = RecoveryGraph()
            graph.values = {
                "active_run_id": "original-run",
                "phase": "requirement_document",
                "status": "requires_user_input",
                "timeline": ["requirements"],
                "requirement_spec": {
                    "confirmation_status": "pending_user_confirmation",
                    "app_info": {"name": "任务中心"},
                },
                # 待确认阶段应恢复 checkpoint 指向的草稿工件。
                "requirements_confirmed": False,
                "requirement_spec_path": str(artifact),
                "product_plan_path": str(product_artifact),
                "clarification": {
                    "mode": "requirement_document_confirmation",
                    "status": "requires_user_input",
                    "questions": [],
                },
            }
            stream = build_application_page_planning_ag_ui_stream(
                graph=graph,
                payload={
                    "threadId": "planning-thread",
                    "runId": "recovery-run",
                    "forwardedProps": {
                        "applicationPlanningRecovery": {
                            "action": "get",
                            "workspaceRoot": directory,
                            "applicationId": "app-1",
                        }
                    },
                },
            )

            async def collect() -> str:
                """消费只读恢复事件流。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())

        self.assertEqual(
            graph.config,
            {"configurable": {"thread_id": "planning-thread", "checkpoint_ns": ""}},
        )
        self.assertIn("workflow-run", frames)
        self.assertIn("requirement_document_confirmation", frames)
        self.assertIn("confirmationArtifact", frames)
        self.assertIn("待确认需求", frames)
        self.assertIn("RUN_FINISHED", frames)

    def test_requirement_spec_draft_save_uses_ag_ui_without_running_graph(self) -> None:
        """草稿保存应返回完整 AG-UI 生命周期，并保持需求处于待确认状态。"""

        spec = create_requirement_spec("创建任务中心")
        spec["confirmation_status"] = "pending_user_confirmation"
        edited = {
            **spec,
            "app_info": {**spec["app_info"], "name": "协作任务中心"},
        }

        with tempfile.TemporaryDirectory() as directory:
            _write_application_config(Path(directory))
            write_requirement_spec_draft_document({"workspace": directory}, spec)
            stream = build_application_page_planning_ag_ui_stream(
                graph=object(),
                payload={
                    "threadId": "draft-thread",
                    "runId": "draft-run",
                    "forwardedProps": {
                        "requirementSpecDraft": {
                            "action": "save",
                            "workspaceRoot": directory,
                            "spec": edited,
                        }
                    },
                },
            )

            async def collect() -> str:
                """消费测试事件流并合并为可断言文本。"""

                return "".join([frame async for frame in stream])

            frames = asyncio.run(collect())
            saved = json.loads(
                (Path(directory) / ".devagentstudio/drafts/specs/requirement-spec.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertIn("requirement-spec-draft", frames)
        self.assertIn("RUN_STARTED", frames)
        self.assertIn("RUN_FINISHED", frames)
        self.assertEqual(saved["app_info"]["name"], "协作任务中心")
        self.assertEqual(saved["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(
            [page["pageId"] for page in saved["pages"]],
            [page["pageId"] for page in spec["pages"]],
        )

    def test_creation_requirements_expose_clarification_tool(self) -> None:
        """新建应用需求不足时应允许模型集中提出关键澄清问题。"""

        class FakeModel:
            """记录模型工具绑定与提示词，避免测试发起真实模型调用。"""

            def __init__(self) -> None:
                self.bound = False
                self.prompt = ""

            def bind_tools(self, _tools: list[object]) -> "FakeModel":
                """记录是否暴露了工具。"""

                self.bound = True
                return self

            def invoke(self, prompt: str) -> AIMessage:
                """模拟模型发现角色信息不足并调用澄清工具。"""

                self.prompt = prompt
                return AIMessage(
                    # 即使工具调用消息夹带了与需求无关的页面 JSON，也不应在提问阶段采用。
                    content=json.dumps(
                        {
                            "feature_modules": [
                                {
                                    "id": "core_management",
                                    "name": "核心业务管理",
                                }
                            ],
                            "pages": [
                                {
                                    "pageId": "dashboard_page",
                                    "name": "概览页",
                                    "path": "/page/home",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    tool_calls=[{
                        "name": "ask_user",
                        "args": {
                            "questions": [{
                                "header": "用户角色",
                                "question": "哪些角色会使用任务中心？",
                                "type": "text",
                            }]
                        },
                        "id": "creation-clarification-1",
                        "type": "tool_call",
                    }],
                )

        model = FakeModel()
        settings = type("Settings", (), {"model_name": "test-model"})()
        with (
            patch.object(requirements_analyzer.Settings, "from_env", return_value=settings),
            patch.object(requirements_analyzer, "_classify_authorization_evidence", return_value={"hasAuthorizationRequirement": False, "evidence": []}),
            patch.object(requirements_analyzer, "create_chat_model", return_value=model),
        ):
            result = requirements_analyzer.analyze_requirements_with_chat_model(
                "创建任务中心",
            )

        self.assertTrue(model.bound)
        self.assertNotIn("Do not call ask_user", model.prompt)
        self.assertIn("call ask_user once", model.prompt.lower())
        self.assertEqual(result["clarification"]["status"], "requires_user_input")
        self.assertEqual(result["clarification"]["questions"][0]["header"], "用户角色")
        self.assertEqual(result["requirement_spec"]["pages"], [])
        self.assertEqual(result["requirement_spec"]["feature_modules"], [])
        self.assertEqual(result["requirement_spec"]["entities"], [])
        self.assertEqual(result["requirement_spec"]["business_flows"], [])

    def test_streaming_requirements_merge_chunked_ask_user_tool_call(self) -> None:
        """流式模型拆分 ask_user 参数时仍应恢复成可展示的澄清问题。"""

        class FakeStreamingModel:
            """模拟工具调用参数分块到达的聊天模型。"""

            def bind_tools(self, _tools: list[object]) -> "FakeStreamingModel":
                """保持与 LangChain ChatModel bind_tools 接口兼容。"""

                return self

            def stream(self, _prompt: str):
                """返回分块的 ask_user 工具调用。"""

                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[{
                        "id": "call-stream-1",
                        "name": "ask_user",
                        "args": '{"questions":[{"header":"角色",',
                        "index": 0,
                    }],
                )
                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[{
                        "id": None,
                        "name": None,
                        "args": '"question":"主要使用者是谁？","type":"text"}]}',
                        "index": 0,
                    }],
                )

        settings = type("Settings", (), {"model_name": "test-model"})()
        with (
            patch.object(requirements_analyzer.Settings, "from_env", return_value=settings),
            patch.object(requirements_analyzer, "_classify_authorization_evidence", return_value={"hasAuthorizationRequirement": False, "evidence": []}),
            patch.object(requirements_analyzer, "create_chat_model", return_value=FakeStreamingModel()),
        ):
            result = requirements_analyzer.analyze_requirements_with_chat_model(
                "创建任务中心",
                on_token=lambda _token: None,
            )

        self.assertEqual(result["clarification"]["status"], "requires_user_input")
        self.assertEqual(result["clarification"]["questions"][0]["header"], "角色")
        self.assertEqual(result["clarification"]["questions"][0]["question"], "主要使用者是谁？")

    def test_routes_cover_design_and_independent_planning_stages(self) -> None:
        """独立创建 Graph 应把技术规划放在设计与开发之间的独立规划阶段。"""

        self.assertEqual(_route_start({}), "requirements")
        with self.assertRaisesRegex(
            ApplicationLifecycleConflictError,
            "不支持恢复入口",
        ):
            _route_start({"resume_from": "project_planning"})
        self.assertEqual(_route_start({"resume_from": "product_planning"}), "product_planning")
        self.assertEqual(_route_start({"resume_from": "ui_confirmation"}), "ui_confirmation")
        self.assertEqual(
            _route_start({"resume_from": "planning_stage_entry"}),
            "planning_stage_entry",
        )
        with self.assertRaisesRegex(
            ApplicationLifecycleConflictError,
            "不支持恢复入口",
        ):
            _route_start({"resume_from": "detail_confirmation"})
        self.assertEqual(
            _route_ui_confirmation({"clarification": {"status": "clear", "skipped": True}}),
            "planning_stage_entry",
        )
        self.assertEqual(
            _route_requirements(
                {
                    "requirement_spec": {"confirmation_status": "pending_user_input"},
                    "clarification": {
                        "status": "requires_user_input",
                        "mode": "ask_user_question",
                    }
                }
            ),
            "requirements_review",
        )
        self.assertEqual(
            _route_requirements(
                {
                    "clarification": {
                        "status": "requires_user_input",
                        "mode": "requirement_document_confirmation",
                    }
                }
            ),
            "product_planning",
        )

    def test_new_input_without_resume_ignores_old_planning_lifecycle(self) -> None:
        """普通新输入从需求入口处理，旧元数据不能要求额外恢复凭据。"""

        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",

            )
            lifecycle = lifecycle.model_copy(update={"revision": lifecycle.revision + 1})
            write_application_lifecycle(directory, lifecycle)

            self.assertEqual(_route_start({"workspace": directory, "resume_from": ""}), "requirements")

    def test_explicit_node_reentry_is_not_blocked_by_lifecycle_stage(self) -> None:
        """显式节点重入由当前线程和入口合同控制，生命周期阶段不代替线程归属校验。"""

        with tempfile.TemporaryDirectory() as directory:
            lifecycle = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",

            )
            write_application_lifecycle(directory, lifecycle)

            self.assertEqual(_route_start({"workspace": directory, "resume_from": "requirements"}), "requirements")

    def test_requirement_failure_and_retry_leave_lifecycle_untouched(self) -> None:
        """需求生成失败应持久化错误，同一阶段重试后可恢复到待澄清。"""

        with tempfile.TemporaryDirectory() as directory:
            state = {
                "workspace": directory,
                "project_id": "app-1",
                "application_name": "任务中心",
                "active_thread_id": "thread-1",
                "active_run_id": "run-1",
            }
            with patch(
                "app.graph.application_planning_workflow.nodes.requirements",
                side_effect=RuntimeError("model unavailable"),
            ):
                with self.assertRaisesRegex(RuntimeError, "model unavailable"):
                    _requirements(state)
            self.assertIsNone(load_application_lifecycle(directory))

            with patch(
                "app.graph.application_planning_workflow.nodes.requirements",
                return_value={
                    "phase": "requirements",
                    "status": "requires_user_input",
                    "requirement_spec": {
                        "confirmation_status": "pending_user_input",
                    },
                    "clarification": {
                        "mode": "ask_user_question",
                        "status": "requires_user_input",
                        "questions": [{"id": "role", "header": "角色"}],
                    },
                },
            ):
                retried = _requirements({**state, "active_run_id": "run-2"})

            self.assertEqual(retried["status"], "requires_user_input")
            self.assertNotIn("lifecycle", retried)
            self.assertIsNone(load_application_lifecycle(directory))

    def test_requirement_confirmation_status_drives_lifecycle_mapping(self) -> None:
        """RequirementSpec 草稿完成后仍需生成 ProductPlan，再进入联合文档确认门。"""

        with tempfile.TemporaryDirectory() as directory:
            state = {
                "workspace": directory,
                "project_id": "app-1",
                "application_name": "任务中心",
            }
            with patch(
                "app.graph.application_planning_workflow.nodes.requirements",
                return_value={
                    "phase": "requirements",
                    "status": "requires_user_input",
                    "requirement_spec": {
                        "confirmation_status": "pending_user_confirmation",
                    },
                    "clarification": {
                        "mode": "requirement_document_confirmation",
                        "status": "requires_user_input",
                        "questions": [{"id": "confirmation", "header": "需求确认"}],
                    },
                },
            ):
                result = _requirements(state)

            self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_confirmation")
            self.assertNotIn("lifecycle", result)

    def test_requirement_cancellation_is_recoverable(self) -> None:
        """取消需求生成应保留阶段并写入 cancelled，而不是伪装成完成。"""

        with tempfile.TemporaryDirectory() as directory:
            state = {
                "workspace": directory,
                "project_id": "app-1",
                "application_name": "任务中心",
            }
            with patch(
                "app.graph.application_planning_workflow.nodes.requirements",
                side_effect=asyncio.CancelledError,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    _requirements(state)
            self.assertIsNone(load_application_lifecycle(directory))

    def test_confirmed_plan_only_validates_planning_artifacts(self) -> None:
        """项目规划确认后只应校验 specs/plans 产物，不改写 application.json。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            target = workspace / ".devagentstudio" / "application.json"
            target.parent.mkdir()
            target.write_text(json.dumps({"appName": "任务中心", "preserved": True}), encoding="utf-8")

            original = target.read_text(encoding="utf-8")
            confirmation = confirm_application_planning_artifacts(_confirmed_state(workspace))
            saved = json.loads(target.read_text(encoding="utf-8"))

            self.assertEqual(target.read_text(encoding="utf-8"), original)
            self.assertTrue(saved["preserved"])
            self.assertEqual(
                confirmation["artifacts"]["requirementSpec"]["markdown"]["path"],
                ".devagentstudio/specs/requirement-spec.md",
            )
            self.assertEqual(
                confirmation["artifacts"]["technicalPlan"]["json"]["path"],
                ".devagentstudio/plans/technical-plan.json",
            )
            self.assertNotIn("markdown", confirmation["artifacts"]["technicalPlan"])
            self.assertFalse((workspace / ".devagentstudio/plans/technical-plan.md").exists())
            self.assertEqual(set(confirmation), {"confirmedAt", "directories", "artifacts"})

    def test_technical_planning_confirmation_validates_without_detail_node(self) -> None:
        """技术规划确认完成时应直接校验四阶段正式产物。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            _write_planning_stage_entry_lifecycle(workspace)
            state["application_planning_interaction"] = {
                "action": "enter_planning",
                "artifact": "ui_designs",
            }
            update = {
                "phase": "technical_planning",
                "status": "completed",
                "technical_plan": state["technical_plan"],
                "technical_plan_json_path": state["technical_plan_json_path"],
            }

            with patch(
                "app.graph.application_planning_workflow.nodes.project_planning",
                return_value=update,
            ) as project_planning:
                result = _technical_planning({**state, "workflow_scope": "application_planning"})

            project_planning.assert_called_once_with({**state, "workflow_scope": "application_planning"})
            self.assertEqual(result["status"], "completed")
            self.assertNotIn("lifecycle", result)
            self.assertIn("application_planning_confirmation", result)
            self.assertEqual(result["revision_continuation"], {})
            lifecycle = load_application_lifecycle(workspace)
            assert lifecycle is not None
            self.assertNotIn('initialization', lifecycle.model_dump(by_alias=True))

    def test_old_confirmed_plan_does_not_advance_lifecycle_before_regeneration(self) -> None:
        """进入规划时旧 confirmed TechnicalPlan 不能提前触发待确认生命周期。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            _write_planning_stage_entry_lifecycle(workspace)
            state["application_planning_interaction"] = {
                "action": "enter_planning",
                "artifact": "ui_designs",
            }
            observed_metadata: list[dict] = []

            def project_planning(_state: dict[str, object]) -> dict[str, object]:
                """确认生成中也不写规划阶段，返回本轮新待确认计划。"""

                current = load_application_lifecycle(workspace)
                assert current is not None
                observed_metadata.append(current.model_dump(by_alias=True))
                return {
                    "phase": "technical_planning",
                    "status": "requires_user_input",
                    "technical_plan": {
                        **state["technical_plan"],
                        "confirmation_status": "pending_user_confirmation",
                    },
                    "clarification": {
                        "status": "requires_user_input",
                        "mode": "technical_plan_confirmation",
                    },
                }

            with patch(
                "app.graph.application_planning_workflow.nodes.project_planning",
                side_effect=project_planning,
            ):
                _technical_planning(
                    {**state, "workflow_scope": "application_planning"}
                )

            self.assertEqual(len(observed_metadata), 1)
            self.assertNotIn("initialization", observed_metadata[0])
            lifecycle = load_application_lifecycle(workspace)
            assert lifecycle is not None
            self.assertNotIn('initialization', lifecycle.model_dump(by_alias=True))

    def test_existing_template_updates_without_formal_revision(self) -> None:
        """已有模板即走更新；没有 A 的正式修订身份也可完成并进入工作台。"""
        from tests.test_template_capability_reconcile import _application, _state
        from app.services.template_reconcile.state_v3 import write_template_state_v3
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            _write_planning_stage_entry_lifecycle(workspace)
            (workspace / ".devagentstudio/application.json").write_text(json.dumps(_application(False, False)))
            write_template_state_v3(workspace, _state({}))
            state["application_planning_interaction"] = {"action": "enter_planning", "artifact": "ui_designs"}
            with patch("app.graph.application_planning_workflow.nodes.project_planning", return_value={
                "phase": "technical_planning", "status": "completed", "technical_plan": state["technical_plan"],
            }):
                confirmed = _technical_planning(state)
            self.assertTrue(confirmed["template_reconcile_pending"])
            with patch("app.services.template_reconcile.service.TemplateEngineClient", side_effect=AssertionError("能力一致不得下载")):
                completed = _reconcile_confirmed_revision({**state, **confirmed})
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(completed["revision_continuation"], {})
            self.assertNotIn('initialization', load_application_lifecycle(workspace).model_dump(by_alias=True))

    def test_missing_template_state_uses_initial_generation_even_with_revision(self) -> None:
        """没有模板状态文件即首次生成，不再用正式修订身份选择更新。"""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            _write_planning_stage_entry_lifecycle(workspace)
            lifecycle = load_application_lifecycle(workspace)
            active = ActiveFormalRevision(changeId="change", formalBranch="design_stage_revision",
                sourceThreadId="source", sourceRunId="run", request="修改", target=RevisionTarget(type="application"),
                impactInteractionId="impact", planningThreadId="planning-thread", status="design_planning",
                currentArtifact="technical-plan")
            write_application_lifecycle(workspace, lifecycle.model_copy(update={"active_formal_revision": active}))
            state["application_planning_interaction"] = {"action": "enter_planning", "artifact": "ui_designs"}
            with patch("app.graph.application_planning_workflow.nodes.project_planning", return_value={
                "phase": "technical_planning", "status": "completed", "technical_plan": state["technical_plan"],
            }):
                confirmed = _technical_planning(state)
            self.assertFalse(confirmed["template_reconcile_pending"])
            self.assertNotIn('initialization', load_application_lifecycle(workspace).model_dump(by_alias=True))

    def test_design_revision_confirmation_commits_before_template_reconcile(self) -> None:
        """二次修改确认先提交 TechnicalPlan，下一节点才执行模板收口。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            (workspace / ".devagentstudio/template-state.json").write_text("{}")
            _write_planning_stage_entry_lifecycle(
                workspace,

            )
            state["change_id"] = "design-change"
            state["formal_revision"] = {"changeId": "design-change", "formalBranch": "design_stage_revision"}
            state["application_planning_interaction"] = {
                "action": "enter_planning",
                "artifact": "ui_designs",
            }
            update = {
                "phase": "technical_planning",
                "status": "completed",
                "technical_plan": state["technical_plan"],
                "technical_plan_json_path": state["technical_plan_json_path"],
            }

            with patch(
                "app.graph.application_planning_workflow.nodes.project_planning",
                return_value=update,
            ):
                result = _technical_planning(
                    {**state, "workflow_scope": "application_planning"}
                )

            self.assertEqual(result["revision_continuation"], {})
            self.assertTrue(result["template_reconcile_pending"])
            self.assertEqual(result["application_planning_interaction"], {})
            lifecycle = load_application_lifecycle(workspace)
            assert lifecycle is not None
            self.assertIsNone(lifecycle.active_formal_revision)
            self.assertNotIn('initialization', lifecycle.model_dump(by_alias=True))

    def test_revision_reconcile_preserves_business_sources_and_issues_continuation(self) -> None:
        """两类修订在模板无变化或更新后均不生成业务文件，并可正常消费续接。"""

        for branch in ("design_stage_revision", "workbench_plan_revision"):
            for outcome in ("NO_CHANGE", "CHANGED"):
                with self.subTest(branch=branch, outcome=outcome), tempfile.TemporaryDirectory() as directory:
                    workspace = Path(directory)
                    state = _confirmed_state(workspace)
                    plan_path = Path(state["technical_plan_json_path"]).with_suffix(".json")
                    plan = state["technical_plan"]
                    plan["entities"] = [
                        {"id": name, "fields": [{"name": "id", "type": "string"}]}
                        for name in ("Order", "Customer")
                    ]
                    plan_path.write_text(json.dumps(plan), encoding="utf-8")
                    lifecycle = create_application_lifecycle(
                        application_id="app-no-scaffold", application_name="修订源码保护",
                    )
                    active = ActiveFormalRevision(
                        changeId="chg-no-scaffold", formalBranch=branch,
                        sourceThreadId="source-thread", sourceRunId="source-run",
                        request="调整订单接口", target=RevisionTarget(type="application"),
                        impactInteractionId="impact-no-scaffold", planningThreadId="planning-thread",
                        status="design_planning" if branch == "design_stage_revision" else "awaiting_user",
                        currentArtifact="technical-plan",
                    )
                    write_application_lifecycle(
                        workspace,
                        lifecycle.model_copy(update={"revision": 1, "active_formal_revision": active}),
                        expected_revision=0,
                    )
                    backend = workspace / "backend"
                    existing = backend / "src/main/java/com/cmbchina/backend/order/domain/entity/Order.java"
                    existing.parent.mkdir(parents=True)
                    existing.write_bytes(b"// custom business implementation\n")
                    mapper = backend / "src/main/resources/mapper/order/OrderMapper.xml"
                    mapper.parent.mkdir(parents=True)
                    mapper.write_bytes(b"<!-- custom SQL -->\n")
                    before = {str(path.relative_to(backend)): path.read_bytes()
                              for path in backend.rglob("*") if path.is_file()}
                    extension = backend / "src/main/java/com/cmbchina/backend/auth/extension/Capability.java"

                    async def reconcile_capabilities(root: str) -> str:
                        """隔离引擎授权的模板扩展写入，使业务文件副作用可独立比较。"""

                        self.assertEqual(root, str(workspace))
                        if outcome == "CHANGED":
                            extension.parent.mkdir(parents=True)
                            extension.write_bytes(b"// template-owned extension\n")
                        return outcome

                    state["formal_revision"] = active.model_dump(mode="json", by_alias=True)
                    state["change_id"] = active.change_id
                    state["active_thread_id"] = "planning-thread"
                    ensure = AsyncMock(side_effect=reconcile_capabilities)
                    with patch.object(TemplateReconcileService, "reconcile_capabilities", ensure):
                        result = _reconcile_confirmed_revision(state)
                    ensure.assert_awaited_once_with(str(workspace))
                    after = {str(path.relative_to(backend)): path.read_bytes()
                             for path in backend.rglob("*") if path.is_file() and path != extension}
                    self.assertEqual(after, before)
                    self.assertEqual(extension.exists(), outcome == "CHANGED")
                    self.assertFalse(result["template_reconcile_pending"])
                    continuation = result["revision_continuation"]
                    self.assertEqual(continuation["action"], "continue_revision_build")
                    self.assertEqual(continuation['planningThreadId'], 'planning-thread')
                    self.assertNotIn('token', continuation)
                    self.assertNotIn('technicalPlanSha256', continuation)
                    self.assertEqual(load_application_lifecycle(workspace).revision, 1)

    def test_reconcile_retry_reuses_confirmed_plan_without_confirm_interaction(self) -> None:
        """模板失败只重跑本节点，失败事实不写 lifecycle，也不加 Run 或 hash 门槛。"""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            _write_planning_stage_entry_lifecycle(workspace)
            metadata = workspace / ".devagentstudio/application-lifecycle.json"
            before = metadata.read_bytes()
            with patch.object(TemplateReconcileService, "reconcile_capabilities", AsyncMock(side_effect=ValueError("engine update failed"))):
                with self.assertRaisesRegex(ValueError, "engine update failed"):
                    _reconcile_confirmed_revision(state)
            self.assertEqual(metadata.read_bytes(), before)
            self.assertEqual(_route_start({"resume_from": "template_reconcile"}), "template_reconcile")
            with patch.object(TemplateReconcileService, "reconcile_capabilities", AsyncMock(return_value="NO_CHANGE")) as reconcile:
                result = _reconcile_confirmed_revision(state)
            reconcile.assert_awaited_once_with(str(workspace))
            self.assertEqual(result["status"], "completed")
            self.assertEqual(metadata.read_bytes(), before)

    def test_technical_planning_has_no_lifecycle_stage_gate(self) -> None:
        """节点生成不受 lifecycle 阶段限制，原用户确认交互由 Graph 保留。"""
        with tempfile.TemporaryDirectory() as directory:
            state = _confirmed_state(Path(directory))
            with patch("app.graph.application_planning_workflow.nodes.project_planning", return_value={"phase": "technical_planning", "status": "requires_user_input"}) as generate:
                result = _technical_planning({**state, "workflow_scope": "application_planning"})
            generate.assert_called_once()
            self.assertEqual(result["status"], "requires_user_input")
            self.assertIsNone(load_application_lifecycle(directory))

    def test_artifact_gate_rejects_unconfirmed_plan_json(self) -> None:
        """plans 中未确认的 TechnicalPlan JSON 不得通过工作区入口门禁。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            plan_json = workspace / ".devagentstudio" / "plans" / "technical-plan.json"
            plan_json.write_text(json.dumps({"confirmation_status": "pending_user_confirmation"}), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "必须是已确认的 JSON 对象"):
                confirm_application_planning_artifacts(state)

    def test_confirmation_receipt_preserves_existing_ui_contract(self) -> None:
        """回执沿用需求、产品与技术文件合同，UI 用户确认仍由原 Graph 门负责。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _confirmed_state(workspace)
            skipped = {"confirmation_status": "pending_user_confirmation", "pages": []}
            state["ui_designs"] = skipped
            (workspace / ".devagentstudio" / "specs" / "ui-designs.json").write_text(
                json.dumps(skipped),
                encoding="utf-8",
            )

            confirmation = confirm_application_planning_artifacts(state)
            self.assertNotIn("uiDesigns", confirmation["artifacts"])

    def test_capability_exposes_workflow_visualization_contract(self) -> None:
        """页面规划端点应声明标准 Workflow 事件和两阶段。"""

        capability = application_page_planning_capabilities()
        self.assertEqual(capability["customEventName"], "workflow-run")
        self.assertEqual(
            capability["recoveryActionField"],
            "forwardedProps.applicationPlanningRecovery",
        )
        self.assertEqual(capability["recoveryActions"], ["resolve_thread", "get", "continue", "enter_development", "development_entry"])
        self.assertEqual(capability["threadResolution"], {
            "customEventName": "planning-thread-resolved", "stateSnapshotKey": "planningThread", "readOnly": True,
        })
        self.assertEqual(
            capability["phases"],
            [
                "requirements",
                "product_planning",
                "ui_confirmation",
                "planning_stage_entry",
                "technical_planning",
                "template_reconcile",
            ],
        )
        self.assertEqual(
            capability["clarificationModes"]["planningStageEntry"],
            "planning_stage_entry_confirmation",
        )
        self.assertEqual(
            capability["confirmationArtifacts"],
            ["requirement_spec", "product_plan", "ui_designs", "technical_plan"],
        )
        self.assertEqual(capability["artifactSchemas"]["ui_designs"], "ui-manifest.v3")
        self.assertIn("skip", capability["uiDesignActions"])
        self.assertEqual(
            capability["editableArtifacts"]["requirement_spec"]["actions"],
            ["save"],
        )
        self.assertEqual(
            capability["editableArtifacts"]["requirement_spec"]["saveActionField"],
            "forwardedProps.requirementSpecDraft",
        )
        self.assertEqual(
            capability["draftArtifacts"]["product_plan"]["writes"],
            [
                "drafts/plans/product-plan.md",
                "drafts/plans/product-plan.json",
            ],
        )
        self.assertFalse(capability["writesApplicationJsonAfterConfirmation"])
        self.assertEqual(
            capability["artifactDirectories"],
            [
                ".devagentstudio/drafts/specs",
                ".devagentstudio/drafts/plans",
                ".devagentstudio/specs",
                ".devagentstudio/plans",
            ],
        )
        self.assertEqual(capability["workspaceGate"], "planning-artifacts")
        self.assertNotIn("lifecycle", capability)

    def test_joint_requirement_confirmation_projects_only_draft_markdown(self) -> None:
        """联合需求文档待确认时只投影 drafts/plans 下的 Markdown，不暴露内部 JSON。"""

        with tempfile.TemporaryDirectory() as directory:
            draft_path = Path(directory) / ".devagentstudio/drafts/plans/product-plan.md"
            draft_path.parent.mkdir(parents=True, exist_ok=True)
            draft_path.write_text("# 产品规划草稿\n", encoding="utf-8")
            result = {
                "phase": "requirement_document",
                "status": "requires_user_input",
                "product_plan_path": str(draft_path),
                "clarification": {
                    "status": "requires_user_input",
                    "mode": "requirement_document_confirmation",
                },
            }

            artifact = _workflow_confirmation_artifact(result)
            result["product_plan_path"] = str(
                Path(directory) / ".devagentstudio/plans/product-plan.md"
            )

        self.assertIsNotNone(artifact)
        self.assertEqual(artifact["path"], str(draft_path))
        self.assertIsNone(_workflow_confirmation_artifact(result))

    def test_lifecycle_action_is_rejected_without_running_graph(self) -> None:
        """旧页面规划端点应以完整 AG-UI 失败流拒绝 lifecycle 动作。"""

        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "app.protocols.application_page_planning.build_workflow_ag_ui_stream"
            ) as graph_stream:
                stream = build_application_page_planning_ag_ui_stream(
                    graph=object(),
                    payload={
                        "threadId": "legacy-thread",
                        "runId": "legacy-run",
                        "forwardedProps": {
                            "applicationLifecycle": {
                                "action": "create",
                                "workspaceRoot": directory,
                                "application": {
                                    "id": "app-1",
                                    "appName": "任务中心",
                                },
                            }
                        },
                    },
                )

                async def collect() -> str:
                    """消费拒绝事件流并返回全部 SSE 文本。"""

                    return "".join([frame async for frame in stream])

                frames = asyncio.run(collect())

        graph_stream.assert_not_called()
        self.assertIn("unsupported_application_lifecycle", frames)
        self.assertIn("/application-lifecycle/run", frames)
        self.assertIn("RUN_FINISHED", frames)
        self.assertIn('"status":"failed"', frames)

    def test_endpoint_forces_application_planning_scope(self) -> None:
        """专用端点不能依赖前端 forwardedProps 才禁用需求澄清。"""

        sentinel = object()
        with patch(
            "app.protocols.application_page_planning.build_workflow_ag_ui_stream",
            return_value=sentinel,
        ) as stream:
            result = build_application_page_planning_ag_ui_stream(
                graph=object(),
                payload={"workflowScope": "unexpected", "forwardedProps": {}},
            )

        self.assertIs(result, sentinel)
        self.assertEqual(stream.call_args.kwargs["payload"]["workflowScope"], "application_planning")

    def test_template_reconcile_retry_uses_thread_facts_without_lifecycle_or_attempt(self) -> None:
        """模板卡重试只带当前 Thread，不从 lifecycle 恢复原请求或校验 Attempt。"""
        with patch("app.services.application_lifecycle.load_application_lifecycle",
                   side_effect=AssertionError("不能读取 lifecycle 判断继续资格")):
            result = _prepare_retry_template_reconcile_payload({
                "threadId": "current-thread", "request": "继续生成",
                "forwardedProps": {"workspaceRoot": "/workspace/app", "workflowAction": "retry_template_reconcile"},
            })
        self.assertEqual(result["threadId"], "current-thread")
        self.assertEqual(result["forwardedProps"]["applicationPlanningRecovery"], {
            "action": "continue", "workspaceRoot": "/workspace/app", "applicationId": None,
        })


if __name__ == "__main__":
    unittest.main()

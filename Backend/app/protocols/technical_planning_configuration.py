"""在应用规划端点读取、保存和准备当前技术配置，提交密钥不会进入 Graph checkpoint。"""

import asyncio
import inspect
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.protocols.application_planning_run_lock import application_planning_run_lock
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config_orchestrator import application_config_lock
from app.services.planning_contract_questions import Decisions
from app.services.technical_planning_inputs import ApiItem, InputModel, Resource
from app.services.technical_planning_configuration import (
    TechnicalConfiguration, check_planning_configuration, save_technical_configuration,
    technical_configuration_view,
)


class _PlanningRequest(BaseModel):
    """所有规划动作均绑定服务端签发的步骤门、应用及工作区。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    applicationId: str = Field(min_length=1, max_length=256)
    gateId: str = Field(min_length=1, max_length=256)


class BatchTarget(InputModel):
    """仅接收已选接口名称和来源约束，需求和资源结构由服务端读取。"""

    target: str = Field(min_length=1, max_length=128)
    source: Resource | None = None


class SourceApproval(InputModel):
    """确认当前推荐版本及所选资源。"""

    target: str = Field(min_length=1, max_length=128)
    matchId: str = Field(min_length=1, max_length=64)
    source: Resource


class ContractBatchAction(_PlanningRequest):
    """限制选源与契约批量操作的字段，读取进度与真正生成严格分离。"""

    action: Literal["recommendSource", "reviseSource", "confirmSources", "readBatch", "startBatch", "processBatchItem", "retryBatchItem", "saveAnswers", "discardRevision", "cancelQuestion"]
    questionId: str = Field(default="", max_length=64)
    draftId: str = Field(default="", max_length=128)
    reviewId: str = Field(default="", max_length=64)
    decisions: Decisions | None = None
    mode: Literal["generate", "match"] | None = None
    matchId: str = Field(default="", max_length=64)
    approvals: list[SourceApproval] = Field(default_factory=list, max_length=160)
    targets: list[BatchTarget] = Field(default_factory=list, max_length=160)
    batchId: str = Field(default="", max_length=64)
    target: str = Field(default="", max_length=128)
    source: Resource | None = None
    feedback: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def check_operation(self) -> "ContractBatchAction":
        """拒绝空批次、缺失身份或夹带无关动作的参数。"""
        allowed = {"confirmSources": {"approvals"},
                   "reviseSource": {"target", "matchId", "source", "feedback"}, "recommendSource": {"target", "source", "draftId"}, "readBatch": {"mode"}, "startBatch": {"mode", "targets"},
                   "saveAnswers": {"target", "reviewId", "decisions"},
                   "cancelQuestion": {"target", "mode", "questionId"},
                   "discardRevision": {"target", "reviewId", "draftId"},
                   "processBatchItem": {"target", "batchId", "mode"}, "retryBatchItem": {"mode", "target", "source", "feedback"}}
        if self.model_fields_set - {"workspaceRoot", "applicationId", "gateId", "action"} - allowed[self.action]:
            raise ValueError("批量操作参数不匹配。")
        if self.action == "startBatch" and (not self.mode or not self.targets):
            raise ValueError("请指定模式并选择接口。")
        if self.action == "reviseSource" and (not self.target or not self.source):
            raise ValueError("请选择需要处理的接口及来源。")
        if self.action == "confirmSources" and (not self.approvals or len({row.target for row in self.approvals}) != len(self.approvals)):
            raise ValueError("请选择不重复的待确认来源。")
        if self.action == "reviseSource" and not self.feedback.strip():
            raise ValueError("请填写来源修改意见。")
        if self.action == "recommendSource" and not self.target:
            raise ValueError("请选择需要推荐来源的接口。")
        if self.action == "processBatchItem" and (not self.batchId or not self.target):
            raise ValueError("请指定当前批次和接口。")
        if self.action == "retryBatchItem" and not self.target:
            raise ValueError("请指定需要重试的接口。")
        if self.action == "saveAnswers" and not (self.target and self.reviewId and self.decisions):
            raise ValueError("请指定当前接口和问题。")
        if self.action == "cancelQuestion" and not (self.mode and self.target and self.questionId):
            raise ValueError("请指定队列、接口及当前澄清轮次。")
        if self.action == "discardRevision" and not self.target:
            raise ValueError("请指定需要放弃修订的接口。")
        return self


class TableAnswer(InputModel):
    """建表追问仅接收问题与用户提交的答案。"""

    question: str = Field(min_length=1, max_length=4096, pattern=r"\S")
    answer: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class TechnicalPlanningConfigurationAction(_PlanningRequest):
    """校验既有配置、清单、单份契约与表设计动作。"""

    action: Literal["read", "save", "prepare", "inventory", "contract", "designTables", "generateTableSql", "inspectTables", "executeTable", "verifyTables"]
    incremental: bool = False
    saveDraft: bool = False
    replaceSource: bool = False
    reviewId: str = Field(default="", max_length=64)
    decisions: Decisions | None = None
    draftId: str = Field(default="", max_length=128)
    configRevision: int | None = Field(default=None, ge=1)
    values: TechnicalConfiguration | None = None
    items: list[ApiItem] = Field(default_factory=list, max_length=160)
    target: str = Field(default="", max_length=128)
    source: dict = Field(default_factory=dict)
    tableAnswers: list[TableAnswer] = Field(default_factory=list, max_length=30)
    coveredTargets: list[str] = Field(default_factory=list, max_length=24)
    confirmed: bool = False
    table: str = Field(default="", max_length=64)
    proposal: dict | None = None
    previous: dict | None = None
    feedback: str = Field(default="", max_length=4000)


def _check_contract_bindings(data: dict, request: ContractBatchAction | TechnicalPlanningConfigurationAction) -> None:
    """逐项核对当前接口绑定，禁止生成时替换来源或夹带表设计。"""
    refs = {item["name"]: ref for item, ref in zip(data["items"], data["sources"], strict=True)}
    targets = request.targets if request.action == "startBatch" else [request]
    for target in targets:
        saved = refs.get(target.target)
        if not saved or not target.source:
            raise ValueError("请使用已确认的数据来源生成契约。")
        source = Resource.model_validate(target.source).model_dump()
        # 单项编辑器会携带当前数据库标识，持久化的具体绑定只记录表引用。
        if source["kind"] == "table" and source["tables"]:
            if source["sourceId"] and any(t["sourceId"] != source["sourceId"] for t in source["tables"]):
                raise ValueError("所选表不属于当前数据库。")
            source["sourceId"] = ""
        # 仅允许对已有正式契约显式暂存换源。来源和契约在同一次草稿提交中生效。
        if getattr(request, "replaceSource", False):
            if target.target not in data.get("contracts", {}):
                raise ValueError("请先绑定接口来源后再生成。")
            continue
        if source != saved or getattr(request, "proposal", None):
            raise ValueError("来源已变化，请在契约设计中重新配置来源。")


def technical_planning_configuration_stream(*, graph: Any, payload: dict, raw: Any, accept: str | None):
    """通过 AG-UI 返回脱敏后的配置或确定性准备结果。"""

    async def operation() -> AgUiActionResult:
        """在当前线程步骤门和应用配置锁内完成读取或提交。"""
        try:
            if isinstance(raw, dict) and raw.get("action") in ("recommendSource", "reviseSource", "confirmSources", "readBatch", "startBatch", "processBatchItem", "retryBatchItem", "saveAnswers", "discardRevision", "cancelQuestion"):
                request = ContractBatchAction.model_validate(raw)
            else:
                request = TechnicalPlanningConfigurationAction.model_validate(raw)
                if request.tableAnswers:
                    if request.action not in {"designTables", "generateTableSql"}:
                        raise ValueError("只有表设计和 SQL 生成可以提交建表回答。")
                    # 原始建表要求与逐题回答分别校验，避免长要求截断答案。
                    request.feedback += "\n\n## 用户已回答的建表问题\n" + "\n".join(
                        f"问：{row.question}\n答：{row.answer}" for row in request.tableAnswers
                    )
                if request.decisions or request.reviewId:
                    if not (request.saveDraft and request.decisions and request.reviewId):
                        raise ValueError("请关联本轮问题和回答。")
                if request.incremental and (request.action != "inventory" or request.items):
                    raise ValueError("增量核对仅使用服务端的已确认清单。")
                if request.replaceSource and (request.action != "contract" or not request.saveDraft):
                    raise ValueError("只有单份契约修订可暂存新来源。")
                if request.coveredTargets and request.action != "designTables":
                    raise ValueError("只有表方案设计可以指定覆盖接口。")
                if (request.saveDraft and request.action != "contract") or (request.draftId and not request.saveDraft):
                    raise ValueError("仅重新生成契约时可以更新暂存记录。")
        except ValidationError:
            raise ValueError("技术配置请求字段无效。") from None
        root = Path(request.workspaceRoot).expanduser().resolve()
        thread = str(payload.get("threadId") or "")
        active = graph(workspace=str(root), project_id=request.applicationId) if callable(graph) else graph
        if inspect.isawaitable(active):
            active = await active
        async with application_planning_run_lock(thread), application_config_lock(root):
            snapshot = await active.aget_state({"configurable": {"thread_id": thread}})
            state = snapshot.values or {}
            gate = application_planning_interrupt_from_snapshot(snapshot) or {}
            # 浏览已解锁步骤不重建工作流，操作仍绑定当前快照，不能越过尚未确认的前置步骤。
            clarification = gate.get("clarification") or {}
            reached = 0
            if gate.get("phase") == "planning_stage_entry" and clarification.get("technicalPlanningStep"):
                reached = max(clarification["technicalPlanningStep"], state.get("technical_planning_reached_step") or 0)
            elif state.get("technical_planning_inputs") and (
                gate.get("phase") == "technical_planning" or (not gate and state.get("application_planning_confirmation"))
            ):
                reached = state.get("technical_planning_reached_step") or 0
            # 第三步允许匹配来源、选择编排依赖和建表，契约生成及修订必须先确认来源。
            required_step = {"read": 1, "save": 1, "inventory": 2, "readBatch": 3,
                             "recommendSource": 3, "reviseSource": 3, "confirmSources": 3, "designTables": 3,
                             "generateTableSql": 3, "inspectTables": 3, "executeTable": 3,
                             "verifyTables": 3}.get(request.action, 4)
            matching = isinstance(request, ContractBatchAction) and request.mode == "match"
            if matching:
                required_step = 3
            if (not state.get("workspace") or Path(state["workspace"]).resolve() != root
                    or (state.get("project_id") and state["project_id"] != request.applicationId)
                    or state.get("planning_development_entered")
                    or (gate.get("gateId") if gate else state.get("active_run_id")) != request.gateId
                    or reached < required_step):
                raise ValueError("请在当前技术规划步骤操作，过期的配置请求无法提交。")
            if not matching and request.action in {"startBatch", "retryBatchItem", "contract"}:
                _check_contract_bindings(state["technical_planning_inputs"], request)
            config = ApplicationConfigRepository(root).load()
            if isinstance(request, ContractBatchAction) or request.saveDraft:
                from app.services.planning_contract_batches import batch_action

                state = {**state, "active_thread_id": thread}
                result, message = await asyncio.to_thread(batch_action, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]}, message=message)
            if request.action in {"designTables", "generateTableSql", "inspectTables", "executeTable", "verifyTables"}:
                from app.services.planning_table_actions import table_action

                result = await asyncio.to_thread(table_action, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]},
                                        message="请补充建表信息。" if result.get("tableQuestions") else
                                        "请核对生成的 SQL。" if result.get("sql") else "请核对表结构和变更范围。")
            if request.action == "contract":
                from app.services.planning_contracts import preview

                result = await asyncio.to_thread(preview, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]},
                                        message="请处理来源问题。" if result.get("question") else "请审阅并确认接口契约。")
            if request.action == "inventory":
                from app.agents.main.planning_sources import suggest_inventory

                covered: list[str] = []
                items = await asyncio.to_thread(
                    suggest_inventory,
                    state,
                    request.items,
                    request.feedback,
                    incremental=request.incremental,
                    covered_contracts=covered,
                    login_enabled=bool(config["auth"]["enable"]),
                    authorization_enabled=(
                        (config.get("engineering") or {}).get("type") != "frontend"
                        and bool((config.get("authorization") or {}).get("enabled"))
                    ),
                )
                return AgUiActionResult(data={"items": items, "coveredContracts": covered, "configRevision": config["configRevision"]},
                                        message="清单建议已生成，请核对后确认。")
            if request.action == "save":
                if request.values is None or request.configRevision != config["configRevision"]:
                    raise ValueError("应用配置已更新，请重新读取后提交。")
                config = await asyncio.to_thread(save_technical_configuration, root, config, request.values, state)
            elif request.action == "prepare":
                check_planning_configuration(config, state, 4)
                return AgUiActionResult(data={"configRevision": config["configRevision"]}, message="技术配置准备完成。")
            return AgUiActionResult(data=technical_configuration_view(root, config, state=state), message="技术配置已同步。")

    return build_ag_ui_action_stream(
        payload=payload, event_name="technical-planning-configuration", state_key="technicalPlanningConfiguration",
        run_id_prefix="technical-planning-configuration", operation=operation, emit_progress_text=False, accept=accept,
        error_message_prefix="技术配置操作失败", register_workspace_run=False,
    )

"""在内存中重放技术修改，支持修正单项操作或从原稿重新拟定修改。"""

from copy import deepcopy
import json
from threading import RLock
from typing import Callable, Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import LogicalOperation, RevisionOperationBatch, TechnicalPlanChangeSet
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits, read_section
from app.services.technical_plan_logical_patch import read_logical_value
from app.agents.main.technical_plan_revision_activity import TechnicalPlanRevisionActivities


class RevisionBatchInput(BaseModel):
    """基于原稿提交全部局部操作，版本和用户请求始终由平台绑定。"""

    model_config = ConfigDict(extra="forbid")
    operations: list[LogicalOperation] = Field(min_length=1)


class RevisionEditInput(RevisionBatchInput):
    """纠错必须关联当前诊断及一个既有操作槽，不允许另起业务修改批次。"""

    operation_index: int = Field(ge=0, description="要纠正的已有操作槽编号，从 0 开始。")
    error_index: int = Field(ge=0, description="本次纠正所依据的当前诊断编号，从 0 开始。")


class RevisionCheck(BaseModel):
    """逐项记录完整请求的落实位置，不以普通回复冒充完成。"""

    model_config = ConfigDict(extra="forbid")
    requirement: str = Field(min_length=1, description="原始请求中的一项要求，全部要求都必须分别核对。")
    evidence_paths: list[str] = Field(min_length=1, description="最终 Markdown 中证明修改的 /章节标题，删除项引用存活章节。")


class RevisionFinishInput(BaseModel):
    """只有最新草稿通过完整校验且逐项核对后才允许结束。"""

    model_config = ConfigDict(extra="forbid")
    checks: list[RevisionCheck] = Field(min_length=1)


class TechnicalPlanRevisionSession:
    """始终从原基线回放，不写磁盘。首版生成纠错仍限定为修复已有操作。"""

    def __init__(self, document: dict, product: dict, request: str, validate: Callable, *,
                 failed_changeset: TechnicalPlanChangeSet | None, allow_replan: bool = False) -> None:
        """已有规划修订可从原稿起步；可用的 Chat 操作必须与原稿及请求一致。"""

        self.baseline = deepcopy(document)
        self.document = deepcopy(document)
        self.product = deepcopy(product)
        self.request = request
        self.validate_candidate = validate
        self.allow_replan = allow_replan
        self.slots: list[list[LogicalOperation]] = []
        if failed_changeset is not None:
            changeset = TechnicalPlanChangeSet.model_validate(failed_changeset)
            if changeset.base_sha256 != application_planning_sha256(document) or changeset.intents[0].source_text != request:
                raise ValueError("纠错方案必须绑定当前原始规划和完整请求，不能另起生成任务。")
            self.slots = [[operation.model_copy(deep=True)] for operation in changeset.intents[0].operations]
        elif not allow_replan:
            raise ValueError("首版纠错需要已有操作。")
        self.validated = False
        self.completed = False
        self.errors: list[str] = []
        self.seen_reads: set[tuple[str, str, str]] = set()
        self.lock = RLock()
        self.activities = TechnicalPlanRevisionActivities()
        self.validate()
        if self.validated:
            raise ValueError("已有操作已通过校验，无需启动纠错循环。")

    def operation_slots(self) -> list[list[dict]]:
        """按当前批次的槽位展示操作。"""

        return [[operation.model_dump(by_alias=True) for operation in slot] for slot in self.slots]

    def changeset(self):
        """按当前槽位顺序展开操作，交平台独立复验。"""

        return RevisionOperationBatch(
            schemaVersion=1, baseSha256=application_planning_sha256(self.baseline),
            operations=[operation for slot in self.slots for operation in slot],
        ).bind_request(self.request)

    def read(self, path: str, source: str = "draft") -> dict:
        """仅补充读取规划或产品事实，相同内容不重复回灌，不增加读取次数上限。"""

        document = self.document if source == "draft" else self.product
        if source == "draft":
            exists, value = read_section(document, path)
        else:
            exists, value = (True, document) if path == "/" else read_logical_value(document, path)
        if not exists:
            return {"ok": False, "error": f"路径不存在：{path}；请核对上下文中的当前身份。"}
        if len(json.dumps(value, ensure_ascii=False)) > 20000:
            return {"ok": False, "error": "内容过大；原始规划已完整提供，请仅补读错误涉及的子路径。"}
        identity = (source, path, application_planning_sha256(value))
        if identity in self.seen_reads:
            return {"ok": True, "path": path, "unchanged": True, "hint": "该路径内容未变，使用之前的读取结果，不重复读取。"}
        self.seen_reads.add(identity)
        return {"ok": True, "path": path, "value": deepcopy(value)}

    def submit(self, operations: list[LogicalOperation]) -> dict:
        """用完整的新操作批次替代失败方案，逐项编号以便后续单独修正。"""
        if not self.allow_replan or self.validated:
            return {"ok": False, "error": "当前不能重新提交修改方案。"}
        self.slots = [[operation.model_copy(deep=True)] for operation in operations]
        return self.validate()

    def repair(self, operation_index: int, error_index: int, operations: list[LogicalOperation]) -> dict:
        """只替换现有槽的错误操作并立刻复验；不能增加独立操作槽或在无错误时继续生成。"""

        if self.validated or not 0 <= error_index < len(self.errors):
            return {"ok": False, "error": "没有对应的当前诊断；已通过校验时只能核对结束，不能继续修改。"}
        if not 0 <= operation_index < len(self.slots):
            return {"ok": False, "error": "只能纠正当前已有的操作槽，请检查操作编号。"}
        if operations == self.slots[operation_index]:
            return {"ok": False, "error": "纠错操作没有变化，请处理当前诊断，不要重复提交。"}
        self.slots[operation_index] = [operation.model_copy(deep=True) for operation in operations]
        return self.validate()

    def validate(self) -> dict:
        """从原规划回放当前操作槽，保留完整业务诊断；原始数据始终不变。"""

        self.validated = self.completed = False
        if not self.slots:
            self.errors = ["暂无可执行操作，请用 submit_operations 基于原稿提交完整修改。"]
            return {"ok": False, "errors": self.errors}
        try:
            document = apply_markdown_edits(self.baseline, self.changeset(), request=self.request)
            self.document = document
            errors = self.validate_candidate(document)
        except (TypeError, ValueError) as exc:
            # 原子回放失败时没有可用候选，读取明确回到原始规划，不暴露半成品。
            self.document = deepcopy(self.baseline)
            errors = [str(exc)]
        self.errors = list(errors)
        self.validated = not errors
        retry = "修正已有操作，或用 submit_operations 重新提交完整修改。" if self.allow_replan else "仅纠正上述错误涉及的已有操作槽。"
        return {"ok": self.validated, "errors": errors,
                "next": "核对原始要求后调用 finish_revision。" if self.validated else retry}

    def finish(self, checks: list[RevisionCheck]) -> dict:
        """校验最新草稿和核对位置，结束只表示准备审阅，绝不代表用户确认。"""

        if not self.validated:
            return {"ok": False, "error": "先修复当前诊断并通过完整校验，不能跳过校验。"}
        for check in checks:
            for path in check.evidence_paths:
                # 平台直接核对证据是否存在，不触发模型补读，也不向模型返回正文。
                if path != "/" and not read_section(self.document, path)[0]:
                    return {"ok": False, "error": f"核对依据无法读取：{path}；删除项请引用其存活父节点。"}
        self.completed = True
        return {"ok": True, "status": "pending_user_confirmation", "message": "已核对并准备待确认版本，请结束工具调用。"}

    def tools(self) -> list:
        """已有规划修订可重新提交操作，其余流程仅开放原有纠错工具。"""

        def perform(label: str, action: Callable, runtime: ToolRuntime | None = None) -> dict:
            """串行操作同一草稿并发布真实活动，不向 AG-UI 暴露参数或候选正文。"""

            activity = self.activities.start(label, runtime)
            try:
                with self.lock:
                    result = action()
            except Exception:
                self.activities.finish(activity, failed=True, raised=True)
                raise
            self.activities.finish(activity, failed=not result["ok"])
            return result

        @tool
        def read_plan(path: str, runtime: ToolRuntime, source: Literal["draft", "product"] = "draft") -> dict:
            """读取逻辑路径的当前原值。source=draft 为可编辑草稿，product 为只读产品事实；/ 表示根。"""

            return perform("读取技术修改相关内容", lambda: self.read(path, source), runtime)

        @tool(args_schema=RevisionBatchInput)
        def submit_operations(operations: list[LogicalOperation]) -> dict:
            """基于原稿提交全部局部修改，替换之前的失败批次并立即校验。每个操作从 0 起依次编号。"""

            return perform("应用并校验技术修改方案", lambda: self.submit(operations))

        @tool(args_schema=RevisionEditInput)
        def repair_operation(operation_index: int, error_index: int, operations: list[LogicalOperation]) -> dict:
            """根据当前诊断纠正一个已有操作槽，可附带必要引用纠错；不得生成新的业务修改要求。"""

            return perform("修复技术修改操作错误", lambda: self.repair(operation_index, error_index, operations))

        @tool
        def validate_plan() -> dict:
            """对当前全部修改执行平台完整校验；失败后继续修复同一草稿，成功后仍须逐项核对请求。"""

            return perform("校验技术修改", self.validate)

        @tool(args_schema=RevisionFinishInput, return_direct=True)
        def finish_revision(checks: list[RevisionCheck]) -> dict:
            """逐项列出原始请求及最终依据后结束。必须先通过最新草稿校验；结束后仍等待用户正式确认。"""

            return perform("核对本次全部技术修改要求", lambda: self.finish(checks))

        tools = [read_plan, repair_operation, validate_plan, finish_revision]
        if self.allow_replan:
            tools.append(submit_operations)
        return tools

"""技术修订 Agent 的内存草稿工具，沿用当前 ChangeSet 执行和事实源保护。"""

from copy import deepcopy
import json
from threading import RLock
from typing import Callable, Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import LogicalOperation, RevisionOperationBatch
from app.services.technical_plan_changeset import apply_technical_plan_changeset
from app.services.technical_plan_logical_patch import item_identity, read_logical_value
from app.agents.main.technical_plan_revision_activity import TechnicalPlanRevisionActivities


class RevisionEditInput(BaseModel):
    """每次只提交相关操作，基线摘要和完整请求由工具绑定。"""

    model_config = ConfigDict(extra="forbid")
    operations: list[LogicalOperation] = Field(min_length=1)


class RevisionCheck(BaseModel):
    """逐项记录完整请求的落实位置，不以普通回复冒充完成。"""

    model_config = ConfigDict(extra="forbid")
    requirement: str = Field(min_length=1, description="原始请求中的一项要求，全部要求都必须分别核对。")
    evidence_paths: list[str] = Field(min_length=1, description="最终草稿中证明该项已落实的逻辑路径；删除项引用其存活父节点。")


class RevisionFinishInput(BaseModel):
    """只有最新草稿通过完整校验且逐项核对后才允许结束。"""

    model_config = ConfigDict(extra="forbid")
    checks: list[RevisionCheck] = Field(min_length=1)


class TechnicalPlanRevisionSession:
    """同一次 Agent 调用保留成功编辑，失败批次回滚且从不写入磁盘。"""

    def __init__(self, document: dict, product: dict, request: str, validate: Callable) -> None:
        """冻结原草稿和原请求，把可编辑副本与只读产品事实隔离。"""

        self.baseline = deepcopy(document)
        self.document = deepcopy(document)
        self.product = deepcopy(product)
        self.request = request
        self.validate_candidate = validate
        self.operations: list[LogicalOperation] = []
        self.validated = False
        self.completed = False
        self.last_edit_error = ""
        self.lock = RLock()
        self.activities = TechnicalPlanRevisionActivities()

    def changeset(self):
        """将已成功执行的有序操作重新绑定到原始基线供平台独立复验。"""

        return RevisionOperationBatch(
            schemaVersion=1, baseSha256=application_planning_sha256(self.baseline),
            operations=self.operations,
        ).bind_request(self.request)

    def read(self, path: str, source: str = "draft") -> dict:
        """按稳定身份读取当前值，并限制单次回灌大小供模型继续缩小路径。"""

        document = self.document if source == "draft" else self.product
        exists, value = (True, document) if path == "/" else read_logical_value(document, path)
        if not exists:
            return {"ok": False, "error": f"路径不存在：{path}；请搜索当前身份。"}
        if len(json.dumps(value, ensure_ascii=False)) > 20000:
            return {"ok": False, "error": "内容过大，请读取更小的子路径。", "children": self.children(value)}
        return {"ok": True, "path": path, "value": deepcopy(value)}

    @staticmethod
    def children(value) -> list[str]:
        """列出可读取的直接子键或稳定身份，不引入文件系统路径。"""

        if isinstance(value, dict):
            return list(value)[:80]
        if isinstance(value, list):
            return [item_identity(item) for item in value][:80]
        return []

    def search(self, query: str, source: str) -> dict:
        """在当前草稿或只读产品中搜索字面量，返回最多四十个稳定逻辑路径。"""

        if not query.strip():
            return {"ok": False, "error": "搜索词不能为空。"}
        matches = []

        def walk(value, path: str) -> None:
            """身份数组沿逻辑身份遍历，无身份数组整体返回避免生成数字下标。"""

            if len(matches) >= 40:
                return
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = path + "/" + str(key).replace("~", "~0").replace("/", "~1")
                    if query in str(key):
                        matches.append({"path": child_path, "preview": json.dumps(child, ensure_ascii=False)[:250]})
                    else:
                        walk(child, child_path)
                    if len(matches) >= 40:
                        break
            elif isinstance(value, list) and all(item_identity(item) for item in value):
                for item in value:
                    identity = item_identity(item).replace("~", "~0").replace("/", "~1")
                    walk(item, path + "/" + identity)
            elif query in json.dumps(value, ensure_ascii=False):
                matches.append({"path": path or "/", "preview": json.dumps(value, ensure_ascii=False)[:250]})

        walk(self.document if source == "draft" else self.product, "")
        return {"ok": True, "matches": matches, "limit": 40}

    def apply(self, operations: list[LogicalOperation]) -> dict:
        """原子应用本批修改，成功内容保留供下一次读取和修复使用。"""

        self.validated = self.completed = False
        try:
            batch = RevisionOperationBatch(
                schemaVersion=1, baseSha256=application_planning_sha256(self.document), operations=operations,
            ).bind_request(self.request)
            updated, effects = apply_technical_plan_changeset(self.document, batch, request=self.request)
        except (TypeError, ValueError) as exc:
            self.last_edit_error = str(exc)
            return {"ok": False, "error": str(exc), "draftChanged": False,
                    "hint": "读取当前值后只修正失败批次；切换接口引用请 replace .../旧接口ID/endpoint_id 字段。"}
        self.document = updated
        self.operations.extend(operations)
        self.last_edit_error = ""
        return {"ok": True, "changed_paths": sorted(effects), "next": "继续处理关联引用；全部完成后调用 validate_plan。"}

    def validate(self) -> dict:
        """复验累计操作、实际效果和完整业务约束，错误返回同一 Agent 继续修复。"""

        self.validated = self.completed = False
        try:
            document, effects = apply_technical_plan_changeset(self.baseline, self.changeset(), request=self.request)
            errors = self.validate_candidate(document, effects)
        except (TypeError, ValueError) as exc:
            errors = [str(exc)]
        self.validated = not errors
        # 失败批次未写入草稿；最新完整校验通过后，旧编辑错误不再阻塞结束。
        if self.validated:
            self.last_edit_error = ""
        return {"ok": self.validated, "errors": errors,
                "next": "逐项核对完整原始请求后调用 finish_revision。" if self.validated else "保留成功修改，按诊断继续读取和编辑当前草稿。"}

    def finish(self, checks: list[RevisionCheck]) -> dict:
        """校验最新草稿和核对位置，结束只表示准备审阅，绝不代表用户确认。"""

        if not self.validated or self.last_edit_error:
            return {"ok": False, "error": "先解决编辑错误并对最新草稿调用 validate_plan，不能跳过校验。"}
        for check in checks:
            for path in check.evidence_paths:
                if not self.read(path)["ok"]:
                    return {"ok": False, "error": f"核对依据无法读取：{path}；删除项请引用其存活父节点。"}
        self.completed = True
        return {"ok": True, "status": "pending_user_confirmation", "message": "已核对并准备待确认版本，请结束工具调用。"}

    def tools(self) -> list:
        """只暴露内存读取、搜索、原子编辑、完整校验和结束核对五项工具。"""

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

        @tool
        def search_plan(query: str, runtime: ToolRuntime, source: Literal["draft", "product"] = "draft") -> dict:
            """按字面量查找接口、字段或引用，返回当前逻辑路径；不支持正则或多个关键词。"""

            return perform("定位技术修改相关引用", lambda: self.search(query, source), runtime)

        @tool(args_schema=RevisionEditInput)
        def apply_plan_changes(operations: list[LogicalOperation]) -> dict:
            """对当前草稿原子执行有序操作。失败本批不生效；成功内容留在草稿，expectedBefore 使用读取的当前值。"""

            return perform("应用技术修改", lambda: self.apply(operations))

        @tool
        def validate_plan() -> dict:
            """对当前全部修改执行平台完整校验；失败后继续修复同一草稿，成功后仍须逐项核对请求。"""

            return perform("校验技术修改", self.validate)

        @tool(args_schema=RevisionFinishInput)
        def finish_revision(checks: list[RevisionCheck]) -> dict:
            """逐项列出原始请求及最终依据后结束。必须先通过最新草稿校验；结束后仍等待用户正式确认。"""

            return perform("核对本次全部技术修改要求", lambda: self.finish(checks))

        return [read_plan, search_plan, apply_plan_changes, validate_plan, finish_revision]

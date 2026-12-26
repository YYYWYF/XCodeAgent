"""页面、接口与实体开发状态的当前持久化合同。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DevelopmentArtifactModel(BaseModel):
    """读取产物状态并保留额外字段，统一使用公开 camelCase 字段。"""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class DevelopmentArtifactTarget(DevelopmentArtifactModel):
    """用稳定标识绑定唯一产物，禁止索引和展示路径替代身份。"""

    type: Literal["page", "endpoint", "entity"]
    entity_id: str | None = Field(default=None, alias="entityId", min_length=1)
    page_id: str | None = Field(default=None, alias="pageId", min_length=1)
    api_contract_id: str | None = Field(default=None, alias="apiContractId", min_length=1)
    endpoint_id: str | None = Field(default=None, alias="endpointId", min_length=1)

    @model_validator(mode="after")
    def validate_identity(self) -> "DevelopmentArtifactTarget":
        """确保三类目标只能携带各自完整的标识。"""

        if self.type == "entity":
            if not self.entity_id or self.page_id or self.api_contract_id or self.endpoint_id:
                raise ValueError("实体开发目标必须且只能提供 entityId。")
            return self
        if self.entity_id:
            raise ValueError("页面和接口目标不能携带 entityId。")
        if self.type == "page":
            if not self.page_id or self.api_contract_id or self.endpoint_id:
                raise ValueError("页面开发目标必须且只能提供 pageId。")
        elif self.page_id or not self.api_contract_id or not self.endpoint_id:
            raise ValueError("接口开发目标必须提供 apiContractId 和 endpointId。")
        return self


class CompletedBuildReference(DevelopmentArtifactModel):
    """引用已完成的实际构建，页面内完成的接口共用同一条执行记录。"""

    build_run_id: str = Field(alias="buildRunId", pattern=r"^build-[a-f0-9]{32}$")
    execution_run_id: str = Field(alias="executionRunId", min_length=1)
    plan_sha256: str = Field(alias="planSha256", pattern=r"^[a-f0-9]{64}$")
    source_page_id: str | None = Field(default=None, alias="sourcePageId", min_length=1)


class DeletionReceipt(DevelopmentArtifactModel):
    """删除的复查结果只属于本轮变更，不借用普通开发或单测记录。"""

    snapshot: str
    status: Literal["completed", "blocked"]
    referenced_by: list[str] = Field(default_factory=list, alias="referencedBy")


class DevelopmentArtifactProgress(DevelopmentArtifactModel):
    """保存不可被二次修改覆盖的初次完成事实。"""

    initial_development_status: Literal["pending", "in_progress", "completed"] = Field(
        default="pending", alias="initialDevelopmentStatus"
    )
    # 只保存节点得出的稳定结论，正在检查或测试由当前内存执行提供。
    prerequisite_status: Literal["pending", "passed", "blocked", "failed"] = Field(
        default="pending", alias="prerequisiteStatus"
    )
    unit_test_status: Literal["pending", "completed", "skipped", "failed"] = Field(
        default="pending", alias="unitTestStatus"
    )
    completed_at: datetime | None = Field(default=None, alias="completedAt")
    completed_run_id: str | None = Field(default=None, alias="completedRunId")
    completed_thread_id: str | None = Field(default=None, alias="completedThreadId")
    # 首次完成时所在的分支名（= 用户看到的版本号，如 v1.0）。
    # 用途：发起新迭代后，界面上要能区分"哪些产物是以前迭代做过的、哪些是本轮的"——
    # completed 事实会被继承，只靠状态三档分不出来。归属**只增不改**：一旦在 v1.0 完成，
    # 后续迭代继承时保留原值，不会被改写成新分支。
    completed_branch_name: str | None = Field(default=None, alias="completedBranchName")
    # 最近一次"开发完成"（含重新开发）的运行与线程。
    # 与上面三个字段的区别：那三个是**首次**完成事实，用于产物归属标签，不会被覆盖；
    # 这两个每轮开发成功都会刷新，供前端判断"本轮运行是否完成了这个目标"——
    # 否则重新开发一个已完成目标时，前端看到的是别的运行 id，会误以为本轮没有完成，
    # 从而不展示"继续开发其他目标"的引导。
    last_completed_run_id: str | None = Field(default=None, alias="lastCompletedRunId")
    last_completed_thread_id: str | None = Field(default=None, alias="lastCompletedThreadId")
    last_completed_build: CompletedBuildReference | None = Field(default=None, alias="lastCompletedBuild")
    # 当前正式合同的增量分析结果独立于首次完成事实，重新开发成功后才清除。
    change_status: Literal["unchanged", "changed", "unavailable"] = Field(default="unchanged", alias="changeStatus")
    change_reason: str | None = Field(default=None, alias="changeReason")
    checked_change_id: str | None = Field(default=None, alias="checkedChangeId")
    deletion_receipt: DeletionReceipt | None = Field(default=None, alias="deletionReceipt")

    @model_validator(mode="after")
    def validate_completion(self) -> "DevelopmentArtifactProgress":
        """完成记录必须带齐首次完成证据，未完成记录不允许携带完成字段。"""

        evidence = (self.completed_at, self.completed_run_id, self.completed_thread_id)
        if self.initial_development_status == "completed":
            if not all(evidence):
                raise ValueError("初次开发完成必须提供时间、runId 和 threadId。")
        elif self.last_completed_build is not None or any(item is not None for item in evidence):
            raise ValueError("未完成产物不能携带完成证据。")
        return self


class EntityDevelopmentProgress(DevelopmentArtifactModel):
    """实体完成以当前正式绑定的确认状态为证据，不伪造 Build 执行记录。"""

    initial_development_status: Literal["pending", "in_progress", "completed", "skipped"] = Field(
        default="pending", alias="initialDevelopmentStatus"
    )
    skipped_at: datetime | None = Field(default=None, alias="skippedAt")
    skip_reason: str | None = Field(default=None, alias="skipReason", min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_skip(self) -> "EntityDevelopmentProgress":
        """跳过实体必须保存明确理由和时间，不能伪装成正式绑定完成。"""

        if self.initial_development_status == "skipped":
            if self.skipped_at is None or self.skip_reason is None:
                raise ValueError("跳过实体必须提供 skippedAt 和 skipReason。")
        elif self.skipped_at is not None or self.skip_reason is not None:
            raise ValueError("未跳过的实体不能携带跳过证据。")
        return self
    # 同 DevelopmentArtifactProgress.completed_branch_name：首次完成所在的分支名。
    # 实体完成状态每次 reconcile 都重算，所以这个标签必须显式从上一份状态继承。
    completed_branch_name: str | None = Field(default=None, alias="completedBranchName")


class DevelopmentArtifacts(DevelopmentArtifactModel):
    """保存当前已确认目录及其开发状态；目录错误时禁止测试。"""

    pages: dict[str, DevelopmentArtifactProgress] = Field(default_factory=dict)
    entities: dict[str, EntityDevelopmentProgress] = Field(default_factory=dict)
    endpoints: dict[str, dict[str, DevelopmentArtifactProgress]] = Field(default_factory=dict)
    # 目录错误只描述本次读取；共享元数据和嵌套快照均不持久化该诊断。
    catalog_error: str | None = Field(default=None, alias="catalogError", exclude=True)
    # 记录当前 Build 计划范围外的产物，仅作执行范围诊断；测试门禁仍检查完整目录。
    out_of_scope: list[str] = Field(default_factory=list, alias="outOfScope")


class TestEntryGate(DevelopmentArtifactModel):
    """只投影、不重复持久化的应用级测试门禁。"""

    allowed: bool
    total: int = Field(ge=0)
    completed: int = Field(ge=0)
    pending: int = Field(ge=0)
    in_progress: int = Field(alias="inProgress", ge=0)
    blockers: list[DevelopmentArtifactTarget]
    reason: str | None = None

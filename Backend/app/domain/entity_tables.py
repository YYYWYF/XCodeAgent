"""实体建表动作与 SaaS 安全结果投影。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EntityTableRequest(BaseModel):
    """接受实体身份及受控动作，DDL 修订和确认只引用后端签发的草稿。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", strict=True)
    action: Literal["read_ddl", "generate_ddl", "generate_ddl_from_current", "import_ddl_from_database",
                    "revise_ddl", "confirm_ddl",
                    "prepare", "execute", "rebuild", "refresh", "preview_upgrade", "execute_upgrade"]
    workspace_root: str = Field(alias="workspaceRoot", min_length=1, max_length=4096)
    entity_id: str = Field(alias="entityId", min_length=1, max_length=256)
    preview_hash: str | None = Field(default=None, alias="previewHash", pattern=r"^[0-9a-f]{64}$")
    confirmed: bool = False
    allow_data_loss: bool = Field(default=False, alias="allowDataLoss")
    draft_id: str | None = Field(default=None, alias="draftId", pattern=r"^[0-9a-f]{32}$")
    feedback: str | None = Field(default=None, max_length=2000)
    upgrade_sql: str | None = Field(default=None, alias="upgradeSql", min_length=1, max_length=65536)
    remove_columns: list[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_]{1,64}$")]] = Field(
        default_factory=list, alias="removeColumns", max_length=4096,
    )

    @model_validator(mode="after")
    def validate_ddl_action(self) -> "EntityTableRequest":
        """修订和确认必须绑定审核版本，确认必须携带显式确认标记。"""
        if self.action in {"revise_ddl", "confirm_ddl"} and self.draft_id is None:
            raise ValueError("请先读取待确认的 DDL 草稿。")
        if self.action == "revise_ddl" and (not self.feedback or not self.feedback.strip()):
            raise ValueError("请输入 DDL 修改意见。")
        if self.action == "confirm_ddl" and not self.confirmed:
            raise ValueError("请明确确认保存当前 DDL 草稿。")
        if self.action not in {"revise_ddl", "generate_ddl_from_current"} and self.feedback is not None:
            raise ValueError("只有基于已有建表语句生成时可以提交 DDL 修改意见。")
        if self.action == "execute_upgrade" and (not self.confirmed or not self.upgrade_sql):
            raise ValueError("请明确确认本次保留数据升级预览。")
        if self.action == "execute_upgrade" and self.allow_data_loss:
            raise ValueError("执行 ALTER 保留现有记录，不能同时授权清空。")
        if self.remove_columns and (self.action not in {"preview_upgrade", "execute_upgrade"}
                                    or len(set(self.remove_columns)) != len(self.remove_columns)):
            raise ValueError("请选择有效且不重复的待移除字段。")
        return self


class PreviousEntityDdl(BaseModel):
    """保留这次变更对应的上一份正式建表语句。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    table_name: str = Field(min_length=1, max_length=64)
    draft_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    sql: str = Field(min_length=1, max_length=65536)


class EntityDdlRecord(PreviousEntityDdl):
    """同一不可变内容由待确认草稿提升为工作区正式记录。"""

    entity_id: str = Field(min_length=1, max_length=256)
    previous: PreviousEntityDdl | None = None
    imported_column_names: tuple[str, ...] | None = Field(default=None, max_length=4096)


class SafeSaasModel(BaseModel):
    """仅返回明确允许的 SaaS 字段，忽略未展示的审计与内部信息。"""

    model_config = ConfigDict(extra="ignore", strict=True)


class OperationReceipt(SafeSaasModel):
    """受理仅代表运行中，不当成已建表。"""

    operationId: str = Field(pattern=r"^[1-9][0-9]*$")
    status: Literal["RUNNING"]


class ActualTableDdl(SafeSaasModel):
    """数据库读回的 CREATE 原文及其资源身份。"""

    datasourceKey: str = Field(pattern=r"^[0-9a-f]{12}$")
    tableName: str = Field(min_length=1, max_length=64)
    sql: str = Field(min_length=1, max_length=65536)


class TableDifference(SafeSaasModel):
    """当前实体字段或约束的结构差异。"""

    category: str
    target: str
    expected: str | None = None
    actual: str | None = None


class TableCheckEntry(SafeSaasModel):
    """一张真实表的本次检查状态。"""

    tableName: str
    status: Literal["SYNCED", "NOT_CREATED", "STRUCTURE_MISMATCH", "TABLE_CONFLICT"]
    differences: list[TableDifference]


class TableReadiness(SafeSaasModel):
    """仅对本次提交的目标表检查，不投射为整个应用启动通过。"""

    ready: bool
    datasourceId: int
    reason: str | None = None
    operationId: str | None = None
    operationStatus: str | None = None
    tables: list[TableCheckEntry]

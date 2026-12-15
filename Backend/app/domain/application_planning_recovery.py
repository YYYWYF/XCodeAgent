"""Application Planning 业务事务恢复边界的当前领域合同。"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ApplicationPlanningArtifact(StrEnum):
    """定义当前 Application Planning Recovery Contract 支持的正式产物。"""

    TECHNICAL_PLAN = "technical_plan"


class ApplicationPlanningOperation(StrEnum):
    """区分首次生成、正式修订、局部修复和用户重试触发的整份生成。"""

    INITIAL = "initial"
    REVISE = "revise"
    REPAIR = "repair"
    REGENERATE = "regenerate"


class ApplicationPlanningRecoveryBoundary(StrEnum):
    """定义 TechnicalPlan 事务可以安全重放的 durable 业务边界。"""

    INPUT_COMMITTED = "input_committed"
    GENERATION_READY = "generation_ready"
    CANDIDATE_COMMITTED = "candidate_committed"
    ARTIFACT_COMMITTED = "artifact_committed"
    REVIEW_READY = "review_ready"


class ApplicationPlanningBoundary(BaseModel):
    """保存由 Backend 写入 Graph State 的业务恢复边界，不接受前端反向构造。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    schema_version: Literal["application-planning-boundary.v1"] = Field(
        alias="schemaVersion",
    )
    operation_id: str = Field(alias="operationId", min_length=1, max_length=256)
    artifact: ApplicationPlanningArtifact
    operation: ApplicationPlanningOperation
    boundary: ApplicationPlanningRecoveryBoundary
    # 仅当前失败审阅携带定位结果，下一次生成会创建新的操作记录。
    repair_unlocated: bool = Field(default=False, alias="repairUnlocated")
    gate_id: str | None = Field(default=None, alias="gateId", max_length=256)
    artifact_revision: str | None = Field(
        default=None,
        alias="artifactRevision",
        max_length=128,
    )
    candidate_sha256: str | None = Field(
        default=None,
        alias="candidateSha256",
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )


def canonical_application_planning_json(value: Any) -> str:
    """为生成候选提供稳定 JSON 表示，不参与恢复输入的一致性判断。"""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def application_planning_sha256(value: Any) -> str:
    """计算当前生成候选的完整 SHA-256，不作为继续执行的输入凭据。"""

    encoded = canonical_application_planning_json(value).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def application_planning_boundary_payload(
    *,
    operation_id: str,
    operation: ApplicationPlanningOperation,
    boundary: ApplicationPlanningRecoveryBoundary,
    gate_id: str | None = None,
    artifact_revision: str | None = None,
    candidate: Any | None = None,
    repair_unlocated: bool = False,
) -> dict[str, Any]:
    """由服务端事实构造可写入 Graph State 的 camelCase boundary payload。"""

    # 这里只记录节点事务进度；请求和当前磁盘基线不生成一致性凭据。
    model = ApplicationPlanningBoundary(
        schemaVersion="application-planning-boundary.v1",
        operationId=operation_id,
        artifact=ApplicationPlanningArtifact.TECHNICAL_PLAN,
        operation=operation,
        boundary=boundary,
        repairUnlocated=repair_unlocated,
        gateId=gate_id,
        artifactRevision=artifact_revision,
        candidateSha256=(
            application_planning_sha256(candidate) if candidate is not None else None
        ),
    )
    return model.model_dump(mode="json", by_alias=True, exclude_defaults=True)


def parse_application_planning_boundary(
    value: Any,
) -> ApplicationPlanningBoundary | None:
    """严格解析当前 checkpoint 中的 boundary，缺失或非法内容按未声明处理。"""

    if not isinstance(value, dict):
        return None
    try:
        return ApplicationPlanningBoundary.model_validate(value)
    except Exception:
        return None


__all__ = [
    "ApplicationPlanningArtifact",
    "ApplicationPlanningBoundary",
    "ApplicationPlanningOperation",
    "ApplicationPlanningRecoveryBoundary",
    "application_planning_boundary_payload",
    "application_planning_sha256",
    "canonical_application_planning_json",
    "parse_application_planning_boundary",
]

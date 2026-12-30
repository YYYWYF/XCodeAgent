"""接口映射的业务正文摘要，供任务复用与业务验收使用同一口径。"""

from collections.abc import Mapping
from typing import Any

from app.workspace.legacy_endpoint_designs import comparable_design


def api_design_content(design: Mapping[str, Any]) -> dict[str, Any]:
    """去除确认签名与全局依赖声明，实际字段、规则和来源快照全部参与摘要。"""
    # 比较时统一旧任务冻结的静态直接映射与新版正文，不改写已确认的任务或执行文件。
    return {key: value for key, value in comparable_design(design).items()
            if key not in {"artifactRevision", "confirmedAt", "basedOn", "status", "confirmationStatus"}}

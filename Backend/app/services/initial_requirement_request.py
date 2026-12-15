"""尚无需求文档时，把应用表单作为首次需求输入的基线。"""

import json
from pathlib import Path

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_config import read_application_config


def merge_initial_requirement_request(workspace: str, request: str, original_request: str) -> str:
    """仅在需求文档尚未落盘时合并表单和新要求，首次完整表单请求不重复拼接。"""
    if not workspace or request == original_request:
        return request
    root = Path(workspace) / WORKSPACE_ARTIFACT_DIR
    # 正式需求和修订草稿都属于文档基线，后续修改不能再混入初始表单描述。
    if any((root / relative).is_file() for relative in (
        "specs/product.json", "drafts/specs/product.json", "specs/requirement-spec.json",
    )) or not (root / "application.json").is_file():
        return request
    application = read_application_config(workspace)
    layout = application.get("layout") or {}
    authorization = application.get("authorization") or {}
    facts = {
        "应用名称": application.get("appName") or "未命名应用",
        "应用场景": application.get("senario") or "",
        "目标终端": application.get("terminal") or "PC",
        "导航布局": {
            "类型": layout.get("type") or "由计划阶段确定",
            "页头": layout.get("useHeader", True), "页脚": layout.get("useFooter", False),
        },
        "数据源类型": (application.get("datasource") or {}).get("type") or "database",
        "启用认证": (application.get("auth") or {}).get("enable", False),
        "涉及权限控制": authorization.get("enabled", False),
        "初始管理员成员标识": authorization.get("initialAdministratorSubjects", []) if authorization.get("enabled") else [],
    }
    return "\n\n".join((
        "初始应用表单（来自 application.json）：",
        json.dumps(facts, ensure_ascii=False, indent=2),
        "请结合初始表单和本次输入生成需求文档。本次明确修改优先覆盖冲突的初始描述，其余要求保留。",
        "本次用户输入：\n" + request,
    ))

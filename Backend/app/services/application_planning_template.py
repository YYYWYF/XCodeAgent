"""按工程自身的模板事实决定开发前的模板处理，不读取修订身份判断新增或更新。"""

from pathlib import Path

from app.domain.application_lifecycle import ApplicationLifecycleStage, ApplicationLifecycleStatus
from app.services.application_lifecycle import load_application_lifecycle, write_application_lifecycle, utc_now
from app.services.application_config import read_application_config
from app.services.template_reconcile.desired import compile_template_capabilities
from app.services.template_state import effective_capabilities, load_template_state, template_state_path


def pending_template_node(workspace: str | Path) -> str:
    """没有状态文件就首次生成；已有状态按所需与已安装能力决定更新或完成。"""
    if not template_state_path(workspace).is_file():
        return "template_preparation"
    desired = compile_template_capabilities(read_application_config(workspace))
    applied = effective_capabilities(load_template_state(workspace))
    return "completed" if applied == desired else "template_reconcile"

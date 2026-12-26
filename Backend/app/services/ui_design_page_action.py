"""把开发阶段的单页设计稿操作连接到现有生成池和生成器。"""

from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from app.agents.model_business_context import current_model_action_run_id
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.error_reporting import design as design_errors
from app.services.ui_design_generation_pool import get_ui_design_generation_pool
from app.services.ui_design_generation_task import UiDesignGenerationTask, run_ui_design_thread
from app.services.ui_design_generator import derive_page_key
from app.services.ui_design_project_setup import setup_ui_design_project
from app.services.ui_design_feedback import resolve_ui_design_feedback

if TYPE_CHECKING:
    from app.workspace.prd_documents import PrdBundle


def read_design_page(root: Path, page_id: str) -> tuple["PrdBundle", dict[str, Any]]:
    """普通对话和提交时都按页面 ID 读取正式规划，避免模型猜测页名或跨页改稿。"""
    from app.workspace.prd_documents import read_prd

    bundle = read_prd(root / WORKSPACE_ARTIFACT_DIR, max_file_bytes=16 * 1024 * 1024)
    if bundle.plan.get("confirmation_status") != "confirmed":
        raise ValueError("请先确认产品规划，再生成页面设计稿。")
    matches = [page for page in bundle.plan.get("pages", [])
        if isinstance(page, dict) and page.get("pageId") == page_id]
    if len(matches) != 1 or matches[0].get("_change_status") == "deleted":
        raise ValueError("当前产品规划中没有可操作的对应页面，请刷新目录。")
    return bundle, matches[0]


async def submit_page_design(
    workspace: str, page_id: str, action: str, *, template_id: str = "", instruction: str = "",
    on_ui_ready: Callable[[], Awaitable[None]] | None = None,
    thread_id: str | None = None, classified_by_conversation: bool = False,
) -> dict[str, Any]:
    """只从当前正式产品规划取得单页输入，复用原池的排队、写盘和停止语义。"""
    root = Path(workspace).expanduser().resolve()
    bundle, page = read_design_page(root, page_id)
    if action == "select_template" and not template_id:
        raise ValueError("请选择页面模板。")
    if action == "adjust_pages" and not instruction.strip():
        raise ValueError("请填写设计稿修改意见。")
    # 普通对话的 Graph 已按当前设计稿完成意图识别。独立单页协议不接受此内部标记。
    if action == "adjust_pages" and not classified_by_conversation:
        manifest = get_ui_design_generation_pool()._read_manifest(str(root), "")
        feedback = await resolve_ui_design_feedback(instruction,
                requirement_spec=bundle.spec,
                product_plan=bundle.plan, ui_designs=manifest)
        if feedback["transferToProduct"]:
            # 只返回交接意图，不入生成池、不写产品文档；由原正式修改流程处理确认与回退。
            return {"pageId": page_id, **feedback, "instruction": instruction}
        if on_ui_ready:
            await on_ui_ready()
    setup = await run_ui_design_thread(setup_ui_design_project, str(root))
    if setup["status"] != "ready":
        raise ValueError(setup["message"])
    # 生成池会把模型调用绑定到本页代次，因此在入队前保留提交动作的原始 Run。
    report_context = await design_errors.capture_page_context(
        str(root), thread_id=thread_id, run_id=current_model_action_run_id(),
    )
    # 目录准备会让出事件循环，随后读取最新清单再派生名称，保留其他页刚提交的键。
    pool = get_ui_design_generation_pool()
    manifest = pool._read_manifest(str(root), "")
    pages = manifest.get("pages", [])
    current = next((page for page in pages if page.get("pageId") == page_id), {})
    used_keys = {"DefaultPage", *(str(page.get("page_key") or "") for page in pages)}
    page_key = str(current.get("page_key") or "") or derive_page_key(page, used_keys)
    task = UiDesignGenerationTask(
        workspace=str(root), project_id="", project_dir=str(setup["project_dir"]),
        page_id=page_id, spec_page=page, page_key=page_key, action=action,
        template_id=template_id, instruction=instruction, design_report_context=report_context,
        # 修改保留实际原稿的来源标识；不为开发阶段重生成新增截图绑定能力。
        screenshot_material_ids=tuple(current.get("screenshot_material_ids") or ()) if action == "adjust_pages" else (),
    )
    accepted = await pool.submit([task])
    return {"pageId": page_id, "accepted": page_id in accepted,
        "pageStatus": "queued" if page_id in accepted else "generating"}

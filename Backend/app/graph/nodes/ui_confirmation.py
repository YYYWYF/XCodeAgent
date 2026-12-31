"""UI确认节点：为需求 spec 中每个页面生成 React 设计稿代码并等待用户逐页确认。

节点位于 requirements 与 project_planning 之间。首次进入时准备设计稿落盘目录
（工作区 .devagentstudio/ui-design/），再为每个页面调用 antd-ui-design 技能生成
真实视觉的 React + antd5 设计稿 .tsx，写入 .devagentstudio/ui-design/pages/<PageKey>/
index.tsx，并把源码内联到 ui_designs.pages[].code 供前端 DesignRenderer 编译渲染；
随后返回 ui_design_confirmation 待确认交互，用户逐页确认全部通过后才放行进入
项目规划。

方案 B：不再 clone 模板工程、不再启动 dev server、不再注册 BIZ_MENUS——渲染由
前端 DesignRenderer（同源 iframe + 预打包 antd5 runtime + sucrase 编译）完成。
"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.error_reporting import design as design_errors

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from langgraph.config import get_stream_writer

from app.graph.nodes.confirmation import (
    extract_confirmation_answer,
    user_confirmed_text,
)
from app.graph.state import ProjectState
from app.services.product_plan import (
    deleted_page_ids_from_spec,
    require_current_product_plan,
)
from app.services.requirement_material_images import read_ui_reference_images
from app.services.ui_design_html_reference import enrich_html_reference_results
from app.services.requirement_material_matching import apply_default_reference_bindings
from app.services.requirement_materials import (
    list_unbound_reference_matching_inputs,
    visual_references_by_page,
)
from app.services.ui_design_generation_pool import (
    UI_DESIGN_STATUS_GENERATING,
    UI_DESIGN_STATUS_QUEUED,
    UiDesignGenerationTask,
    get_ui_design_generation_pool,
)
from app.services.ui_design_generation_task import run_ui_design_thread
from app.services.ui_design_generator import (
    derive_page_key,
    generate_adjusted_page_react_code,
    generate_page_react_code,
    load_page_code,
    persist_page_code,
    resolve_adjust_target_pages,
)
from app.services.ui_design_manifest import (
    UI_MANIFEST_SCHEMA_VERSION,
    build_ui_page_manifest,
    inspect_ui_code_bindings,
    present_ui_pages,
    validate_ui_design_code,
)
from app.services.ui_design_carryover import read_ui_design_carryover
from app.services.iteration_artifacts import (
    iteration_origins_for_pages,
    record_iteration_artifacts,
)
from app.services.ui_design_project_setup import (
    setup_ui_design_project,
    ui_design_project_dir,
)
from app.tools.ask_user import AskUserQuestion, build_ask_user_payload
from app.workspace.spec_documents import (
    load_ui_designs_json,
    ui_designs_json_path,
    workspace_root,
    write_ui_designs_json,
)


logger = logging.getLogger(__name__)


def _page_list(state: ProjectState) -> list[dict[str, Any]]:
    """只从当前 ProductPlan.pages 读取 UI 设计页面。"""

    product_plan = state.get("product_plan")
    if not isinstance(product_plan, dict):
        return []
    pages = product_plan.get("pages")
    return [page for page in pages if isinstance(page, dict)] if isinstance(pages, list) else []


def _deleted_page_ids(state: ProjectState) -> set[str]:
    """取本轮标记为删除的页面 ID。

    ProductPlan 里的删除页已带 `_change_status="deleted"`（产品规划阶段追加），
    `requirement_spec_diff` 是同一事实的另一处来源，两处任一命中即可。
    """

    ids: set[str] = set()
    product_plan = state.get("product_plan")
    if isinstance(product_plan, dict):
        for page in _page_dicts(product_plan.get("pages")):
            if str(page.get("_change_status") or "") == "deleted":
                pid = _page_id(page)
                if pid:
                    ids.add(pid)
    diff = state.get("requirement_spec_diff")
    if isinstance(diff, dict):
        for page in _page_dicts(diff.get("pages")):
            if str(page.get("_change_status") or "") == "deleted":
                pid = _page_id(page)
                if pid:
                    ids.add(pid)
    return ids


def _page_dicts(value: Any) -> list[dict[str, Any]]:
    """把未知值收敛成字典条目列表。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _page_id(page: dict[str, Any]) -> str:
    """返回 UI 设计目标的稳定 pageId。"""

    return str(page.get("pageId") or page.get("id") or "").strip()


def _product_plan_hash(state: ProjectState) -> str:
    """生成 UiDesign 对已确认 ProductPlan 的直接依赖哈希。"""

    product_plan = state.get("product_plan")
    if not isinstance(product_plan, dict):
        return ""
    return hashlib.sha256(
        json.dumps(product_plan, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _ui_design_confirmation_payload(
    state: ProjectState,
    ui_designs: dict[str, Any],
    product_plan_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 UI确认待确认交互载荷，附带页面设计稿摘要供前端渲染。

    调整时传入本次引用的已确认产品视图，确保页面摘要与设计稿使用同一份规划。
    """

    product_plan = (
        product_plan_override
        if isinstance(product_plan_override, dict)
        else state.get("product_plan")
    )
    product_plan = product_plan if isinstance(product_plan, dict) else {}
    pages = present_ui_pages(ui_designs, product_plan)
    # 注入本轮需求变更状态（added/modified/unchanged），仅锁定历史迭代未变更旧页，
    # 本轮首次创建或同一版本内修订需求时仍允许重新生成全部本轮页面。
    origins = _with_iteration_origins(state, pages)
    pages = _with_change_status(state, pages, iteration_origins=origins)
    # 已删除页面不需要生成/确认，不能计入待确认数，否则用户永远无法通过本门禁。
    pending_count = sum(
        1
        for page in (pages or [])
        if isinstance(page, dict)
        and page.get("status") != "confirmed"
        and page.get("change_status") != "deleted"
    )
    payload = build_ask_user_payload(
        [
            AskUserQuestion(
                header="UI确认",
                question=(
                    "请逐页审核已生成的设计稿并确认。"
                    "全部页面确认后，回复“确认全部设计稿”继续项目规划；"
                    "如需调整某页，可先在下方操作后再确认。"
                ),
                type="text",
                placeholder="例如：确认全部设计稿 / 第2页需要改成表格布局。",
            )
        ]
    )
    payload["mode"] = "ui_design_confirmation"
    payload["message"] = "请逐页确认设计稿后再继续项目规划。"
    payload["pending_count"] = pending_count
    payload["pages"] = pages
    # 每页在历史迭代里的归属（designedIn / plannedButUndesignedIn），供界面标注。
    payload["iteration_origins"] = origins
    # 产品事实变更检测：两个来源任一命中即认为 stale —
    # 1. ui_designs 清单顶层已被 _build_pending_ui_designs 标记（基于继承被拒事实，
    #    这是**权威来源**——它在清单重建时持久化，覆盖所有恢复路径）；
    # 2. hash 兜底：恢复路径里磁盘 manifest 是旧版本（二次修改跳回时），hash 不等
    #    也是 stale 信号。
    # 透传给前端在确认卡顶部加黄色提示条 —— **提示而非阻断**，用户审视后可继续。
    expected_hash = _product_plan_hash_for(product_plan)
    recorded_hash = str(ui_designs.get("product_plan_sha256") or "").strip()
    hash_mismatch = bool(expected_hash and recorded_hash and expected_hash != recorded_hash)
    manifest_marked_stale = bool(ui_designs.get("product_plan_stale"))
    if hash_mismatch or manifest_marked_stale:
        payload["product_plan_stale"] = True
    # 结构性变更（新增/删除整个页面）超出 UI 调整范畴，需要走产品意图识别路径。
    # 透传 structural_change / structural_change_instruction 让前端弹出「转交产品
    # Agent」按钮，把同一段指令作为 design_change_request 提交到下方输入框对应的
    # 意图识别路径。
    if ui_designs.get("structural_change"):
        payload["structural_change"] = True
        payload["structural_change_instruction"] = str(
            ui_designs.get("structural_change_instruction") or ""
        )
    return payload


def _with_iteration_origins(state: ProjectState, pages: list[dict[str, Any]]) -> dict[str, Any]:
    """算出这些页面在历史迭代里的归属，供前端标注"旧迭代 / 本轮新增"。

    单独成函数是为了让确认中/已确认两条 payload 用同一份口径；数据读不出来时
    返回空字典，前端退化成"本轮新增"，不会误标。
    """

    page_ids = [_page_id(page) for page in pages]
    return iteration_origins_for_pages(workspace_root(state), [pid for pid in page_ids if pid])


def _with_change_status(
    state: ProjectState,
    pages: list[dict[str, Any]],
    *,
    iteration_origins: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """把 requirement_spec_diff 里每页的 _change_status 注入到 ui_designs pages 上。

    让前端能区分"本轮需求变更的页面"（added/modified，允许生成设计稿）与
    "继承自历史版本未变更的旧页面"（unchanged，禁用生成）。
    同一版本内的需求修订（非跨版本历史继承页，即不在 iteration_origins 中）不把本轮
    页面误锁成“旧页面”，保留重新配置与重新生成能力。
    """

    diff = state.get("requirement_spec_diff")
    if not isinstance(diff, dict):
        return [{**page, "change_status": "added"} for page in pages]
    diff_pages = diff.get("pages")
    status_by_id: dict[str, str] = {}
    if isinstance(diff_pages, list):
        for item in diff_pages:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("pageId") or "").strip()
            status = str(item.get("_change_status") or "").strip()
            if pid and status:
                status_by_id[pid] = status
    # diff 有值但映射为空（异常情况）时按"有基线"处理，兜底 unchanged。
    has_baseline = bool(status_by_id)
    origins = iteration_origins if iteration_origins is not None else _with_iteration_origins(state, pages)
    result: list[dict[str, Any]] = []
    for page in pages:
        pid = _page_id(page)
        status = status_by_id.get(pid) or ("unchanged" if has_baseline else "added")
        # 仅真正来自上一迭代的历史页面在未变更时保持 unchanged；本轮新建/同版本修订页保持可重新生成。
        if status == "unchanged" and pid not in origins:
            status = "added"
        result.append({**page, "change_status": status})
    return result


def _ui_design_confirmed_payload(
    state: ProjectState,
    ui_designs: dict[str, Any],
) -> dict[str, Any]:
    """构造只用于前端展示的已确认 UI 页面投影。"""

    product_plan = state.get("product_plan")
    product_plan = product_plan if isinstance(product_plan, dict) else {}
    pages = present_ui_pages(ui_designs, product_plan)
    # 注入本轮需求变更状态，与确认中 payload 同口径。
    origins = _with_iteration_origins(state, pages)
    pages = _with_change_status(state, pages, iteration_origins=origins)
    return {
        "mode": "ui_design_confirmation",
        "status": "clear",
        "question_schema": "gemini_cli.ask_user.v1",
        "questions": [],
        "assumptions": [],
        "message": "所有页面设计稿已确认，可以继续项目规划。",
        "pages": pages,
        "iteration_origins": origins,
    }


def _user_confirmed_all_designs(request: str) -> bool:
    """判断用户本轮是否明确确认全部设计稿。"""

    return user_confirmed_text(
        request,
        positive_signals=(
            "确认全部设计稿",
            "确认所有设计稿",
            "设计稿确认",
            "全部确认",
            "确认设计稿",
        ),
        negative_signals=(
            "修改",
            "调整",
            "换一换",
            "重新生成",
            "不是",
            "需要改",
        ),
    )


def _application_planning_interaction(state: ProjectState) -> dict[str, Any]:
    """读取当前创建规划的结构化 UI 动作，不再从确认文案猜分支。"""

    value = state.get("application_planning_interaction")
    return value if isinstance(value, dict) and value else {}


def _has_explicit_user_submission(state: ProjectState) -> bool:
    """创建规划只接受原生中断恢复写入的 UI 交互。"""

    return (
        state.get("workflow_scope") != "application_planning"
        or bool(state.get("application_planning_interaction"))
    )


def _emit_progress(message: str, **detail: object) -> None:
    """向 LangGraph custom stream 推送 UI确认进度，供前端流式展示。"""

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer(
        {
            "type": "ui_confirmation.progress",
            "node_name": "ui_confirmation",
            "message": message,
            "detail": detail,
        }
    )


async def _build_pending_ui_designs(state: ProjectState) -> dict[str, Any]:
    """首次进入 UI 确认节点：为每个页面准备骨架条目。

    上一轮已确认、且设计稿仍与当前 ProductPlan 一致的页面**直接继承**（标记 confirmed），
    不必让用户每轮把同样的页面重新生成一遍；其余页面只带 pageId、page_key、预览路径和空
    验证记录，用户逐页"选模板"（套用模板代码）或"换一换"（调 LLM 生成）后才产生设计稿——
    通过 ui_design_action 单页动作路径即时回填。确认全部后放行项目规划。
    """

    workspace = str(workspace_root(state))
    pages = _page_list(state)
    valid_pages = [page for page in pages if _page_id(page)]
    total = len(valid_pages)
    # 准备设计稿落盘目录（方案 B：仅 mkdir，无 clone/install/launch）。
    setup = await run_ui_design_thread(setup_ui_design_project, workspace)
    project_dir = str(setup.get("project_dir") or "")
    carried = read_ui_design_carryover(workspace)
    used_keys: set[str] = {"DefaultPage"}
    # 先占用继承页的 PageKey：本轮必须沿用同一个目录名，否则找不到那份设计稿代码。
    used_keys.update(record["pageKey"] for record in carried.values())
    entries: list[dict[str, Any]] = []
    inherited = 0
    deleted_ids = _deleted_page_ids(state)
    for page in valid_pages:
        if _page_id(page) in deleted_ids:
            # 本轮删除的页面：保留条目让用户看到"已删除"，但不参与生成与确认统计。
            # PageKey 优先沿用上一轮的，构建阶段据此找到并清理对应页面代码。
            carried_key = str((carried.get(_page_id(page)) or {}).get("pageKey") or "").strip()
            entry = build_ui_page_manifest(
                page,
                page_key=carried_key or derive_page_key(page, used_keys),
                status="deleted",
            )
            entries.append(entry)
            continue
        entry, was_inherited = _ui_page_entry(page, project_dir, carried, used_keys)
        entries.append(entry)
        inherited += 1 if was_inherited else 0
    _emit_progress(
        (
            f"已准备 {total} 个页面（其中 {inherited} 个沿用上一轮设计稿），"
            "请逐页选择模板或换一换生成设计稿"
        )
        if inherited
        else f"已准备 {total} 个页面，请逐页选择模板或换一换生成设计稿",
        ready=inherited,
        total=total,
        pages=list(entries),
    )
    # 产品事实变更检测有两条路径：
    # 1. actions/items 的 ID 已变化，旧稿无法通过绑定校验，继承被明确拒绝；
    # 2. 只修改展示文案等事实，ID 未变化，旧稿仍能通过绑定校验并被直接继承。
    #    第二种也必须标记 stale——“校验通过”只证明结构兼容，不代表旧稿已反映新需求。
    # 标记随清单持久化，前端据此显示“检测到产品规划已更新”的提示，但不强制阻断确认。
    has_rejected_carryover = any(
        isinstance(entry, dict) and entry.get("inheritance_rejected") for entry in entries
    )
    entries_with_status = _with_change_status(state, entries)
    has_stale_inherited_page = any(
        _page_id(entry) in carried
        and entry.get("status") == "confirmed"
        and entry.get("change_status") == "modified"
        for entry in entries_with_status
    )
    return {
        "schema_version": UI_MANIFEST_SCHEMA_VERSION,
        "confirmation_status": "pending_user_confirmation",
        "product_plan_sha256": _product_plan_hash(state),
        "pages": entries,
        **(
            {"product_plan_stale": True}
            if has_rejected_carryover or has_stale_inherited_page
            else {}
        ),
    }


def _ui_page_entry(
    page: dict[str, Any],
    project_dir: str,
    carried: dict[str, dict[str, str]],
    used_keys: set[str],
) -> tuple[dict[str, Any], bool]:
    """构造这一页本轮的清单条目，返回 `(条目, 是否继承自上一轮)`。

    PageKey 的取舍有一条硬约束：**只要上一轮为这一页登记过 PageKey，本轮就必须沿用**。
    这一页还是同一页，换个 key 会让磁盘上那份保留下来准备继承的设计稿变成谁也指不到的
    孤儿，而清单指向一个不存在的目录。

    只有全新页面（交接记录里没有）才派生新 key，并靠 `used_keys` 避开碰撞。
    """

    carried_entry = _carried_ui_page_manifest(page, project_dir, carried)
    if carried_entry is not None:
        return carried_entry, True
    carried_key = str((carried.get(_page_id(page)) or {}).get("pageKey") or "").strip()
    if carried_key:
        # 继承被拒（页面定义变了）但这一页上一轮做过：复用旧 key，等重新生成覆盖它。
        # 在条目上加 inheritance_rejected 标记，让 _build_pending_ui_designs 能识别
        # "这一页因为产品事实变更没能继承"，再透传给前端显示提示条 —— 否则用户看到的
        # 是一个普通的"待生成"页面，不知道原本可以继承但被产品变更打回了。
        entry = build_ui_page_manifest(page, page_key=carried_key)
        entry["inheritance_rejected"] = True
        return entry, False
    return build_ui_page_manifest(page, page_key=derive_page_key(page, used_keys)), False


def _carried_ui_page_manifest(
    page: dict[str, Any],
    project_dir: str,
    carried: dict[str, dict[str, str]],
) -> dict[str, Any] | None:
    """上一轮设计过、且仍与当前 ProductPlan 一致的页面，按已确认直接继承。

    继承必须过一致性校验：新迭代可能增删了这一页的信息项/操作，旧设计稿的
    `data-information-item-id` / `data-action-id` 标记就对不上了。那种情况退回
    "未生成"让用户重新设计，而不是把一份对不上的设计稿带进计划阶段 —— 后者会在
    用户点"进入计划阶段"时才以校验错误暴露，且那时已经无从判断该改哪一页。

    返回 None 表示不继承，调用方按常规 pending 处理。
    """

    record = carried.get(_page_id(page))
    if not record:
        return None
    page_key = record["pageKey"]
    code = load_page_code(project_dir, page_key)
    if not code:
        # 目录被清掉或写入失败：没有代码可继承。
        return None
    # 跨迭代继承必须**严格**校验：新一轮 ProductPlan 可能新增 action / item（用户
    # 改了产品需求），旧设计稿没这些标记就是"不能代表新需求"，必须退回 pending
    # 让用户重新生成 —— 不能用 allow_missing=True 放行，否则用户看到的是一份
    # 缺了新动作的"已确认"设计稿，下游构建会拿它当参考实现出错的页面。
    #
    # allow_missing=True 的设计意图只适用于「UI 调整」场景（用户在当前迭代的卡片
    # 里主动删除某个元素），那里的"用户意图"由 ui_design_action 的单页动作路径
    # 单独处理；跨迭代继承这条路径上没有"用户主动删除"的语义，必须严格比对。
    if validate_ui_design_code(page, code):
        return None
    return build_ui_page_manifest(
        page,
        page_key=page_key,
        code=code,
        status="confirmed",
        template_id=record["templateId"],
        template_source_path=record["templateSourcePath"],
    )

def _diff_adjusted_page_product_facts(
    spec_page: dict[str, Any],
    new_code: str,
) -> tuple[list[str], list[str]]:
    """找出调整稿缺失的已确认操作和信息，不能据此反向删减产品规划。"""

    inspection = inspect_ui_code_bindings(new_code)
    actual_actions = set(inspection.get("actions") or {})
    actual_items = set(inspection.get("information_items") or {})

    declared_actions = {
        str(item.get("actionId") or "").strip()
        for item in spec_page.get("actions") or []
        if isinstance(item, dict) and str(item.get("actionId") or "").strip()
    }
    declared_items = {
        str(item.get("itemId") or "").strip()
        for item in spec_page.get("information_items") or []
        if isinstance(item, dict) and str(item.get("itemId") or "").strip()
    }
    removed_actions = sorted(declared_actions - actual_actions)
    removed_items = sorted(declared_items - actual_items)
    return removed_actions, removed_items


def _product_plan_hash_for(plan: dict[str, Any]) -> str:
    """与 _product_plan_hash 同一口径，但接受显式 plan（调整路径里 state 还没刷新）。"""

    if not isinstance(plan, dict):
        return ""
    return hashlib.sha256(
        json.dumps(plan, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


_UI_DRAWER_PREFIX_RE = re.compile(
    r"^请修改页面“([^”]+)”（([^）]+)）的\s*UI\s*设计稿[：:]\s*"
)


def _normalize_structural_transfer_instruction(instruction: str) -> str:
    """转交上游产品修订时剥离右侧 UI 抽屉附带的纯 UI 前缀，保留页面名称与 ID 语境。"""

    return _UI_DRAWER_PREFIX_RE.sub(r"关于页面“\1”（\2）：", instruction.strip(), count=1)


async def _apply_adjust_pages(
    state: ProjectState,
    pages: list[dict[str, Any]],
    project_dir: str,
    action: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """多页调整：顺序遍历 pageIds，对每页基于现有设计稿 + 调整指令重新生成。

    一个 run 内顺序处理（不并发，避免 LLM 限流/写冲突），每页完成推送流式进度，
    前端显示"正在调整第 X/N 页"。失败的页标记 generation_failed，继续处理其他页。

    返回调整后的设计稿和原有产品视图。业务范围变化必须回到需求文档联合确认。
    """

    raw_ids = action.get("pageIds")
    page_ids = (
        [str(pid).strip() for pid in raw_ids if str(pid).strip()]
        if isinstance(raw_ids, list)
        else []
    )
    instruction = str(action.get("instruction") or "").strip()
    product_plan = state.get("product_plan") if isinstance(state.get("product_plan"), dict) else {}
    if not instruction:
        return (
            {
                "schema_version": UI_MANIFEST_SCHEMA_VERSION,
                "confirmation_status": "pending_user_confirmation",
                "product_plan_sha256": _product_plan_hash_for(product_plan),
                "pages": pages,
            },
            product_plan,
        )

    # 两个入口使用同一业务边界；指定页面只限定 UI 目标，不能绕过需求变更识别。
    from app.services.ui_design_feedback import requires_product_flow
    if await requires_product_flow(instruction,
            requirement_spec=state.get("requirement_spec") if isinstance(state.get("requirement_spec"), dict) else None,
            product_plan=product_plan, ui_designs={"pages": pages}):
        _emit_progress(
            "检测到页面级新增/删除请求，需要走产品意图识别",
            ready=0,
            total=0,
            pages=list(pages),
            adjust_total=0,
            adjust_ready=0,
        )
        return (
            {
                "schema_version": UI_MANIFEST_SCHEMA_VERSION,
                "confirmation_status": "pending_user_confirmation",
                "product_plan_sha256": _product_plan_hash_for(product_plan),
                "pages": pages,
                # 告知前端：这条请求超出 UI 调整范围，应转交产品 Agent。
                # 前端据此弹出「转交产品 Agent」按钮，把同一段指令作为
                # design_change_request 提交到产品意图识别路径。
                "structural_change": True,
                "structural_change_instruction": _normalize_structural_transfer_instruction(instruction),
            },
            product_plan,
        )
    if not page_ids:
        _emit_progress(
            "正在分析需要调整的页面…",
            ready=0,
            total=0,
            pages=list(pages),
            adjust_total=0,
            adjust_ready=0,
        )
        spec_pages = _page_list(state)
        page_ids = await run_ui_design_thread(
            resolve_adjust_target_pages, spec_pages, instruction
        )
        if not page_ids:
            _emit_progress(
                "未能从指令中识别出需要调整的页面",
                ready=0,
                total=0,
                pages=list(pages),
                adjust_total=0,
                adjust_ready=0,
            )
            return (
                {
                    "schema_version": UI_MANIFEST_SCHEMA_VERSION,
                    "confirmation_status": "pending_user_confirmation",
                    "product_plan_sha256": _product_plan_hash_for(product_plan),
                    "pages": pages,
                },
                product_plan,
            )

    total = len(page_ids)

    # pageId → 页面条目索引，便于按 id 定位。
    index_by_id: dict[str, int] = {}
    for i, p in enumerate(pages):
        pid = _page_id(p) or str(p.get("pageId") or "")
        if pid:
            index_by_id[pid] = i

    _emit_progress(
        f"开始调整 {total} 个页面的设计稿",
        ready=0,
        total=total,
        pages=list(pages),
        adjust_total=total,
        adjust_ready=0,
    )

    for seq, page_id in enumerate(page_ids):
        idx = index_by_id.get(page_id)
        if idx is None:
            _emit_progress(
                f"跳过未知页面：{page_id}（第 {seq + 1}/{total} 页）",
                ready=seq,
                total=total,
                pages=list(pages),
                adjust_total=total,
                adjust_ready=seq,
            )
            continue
        target = pages[idx]
        page_key = str(target.get("page_key") or "").strip()
        spec_page = next(
            (item for item in _page_list(state) if _page_id(item) == page_id),
            {"pageId": page_id},
        )
        name = str(spec_page.get("name") or page_id)
        # 现有设计稿：优先落盘文件，其次条目内联 code。
        prev_code = ""
        if page_key and project_dir:
            prev_code = load_page_code(project_dir, page_key) or ""
        if not prev_code:
            prev_code = str(target.get("code") or "")
        if not prev_code and state.get("design_conversation_target") != "ui_confirmation":
            _emit_progress(
                f"跳过无设计稿的页面：{name}（第 {seq + 1}/{total} 页）",
                ready=seq,
                total=total,
                pages=list(pages),
                adjust_total=total,
                adjust_ready=seq,
            )
            continue

        _emit_progress(
            f"正在调整设计稿（第 {seq + 1}/{total} 页）：{name}",
            ready=seq,
            total=total,
            pages=list(pages),
            adjust_total=total,
            adjust_ready=seq,
            adjust_current=page_id,
        )
        try:
            # 显式回退遇到未生成/已跳过的页面时，正文进入初次生成；已有稿仍增量调整。
            if prev_code:
                code = await run_ui_design_thread(
                    generate_adjusted_page_react_code,
                    spec_page, page_key, project_dir, prev_code, instruction,
                )
            else:
                code = await run_ui_design_thread(
                    generate_page_react_code,
                    spec_page, page_key, project_dir, instruction=instruction,
                )
            # 先验证再替换文件。设计稿漏画不能改变已确认的原稿、覆盖关系或验收基线。
            removed_actions, removed_items = _diff_adjusted_page_product_facts(spec_page, code)
            if removed_actions or removed_items:
                missing = "、".join([*removed_actions, *removed_items])
                raise ValueError(f"调整稿缺少已确认的操作或信息项 {missing}。若需删除，请先修订需求文档。")
            code_path = persist_page_code(project_dir, page_key, code)
            pages[idx] = build_ui_page_manifest(
                spec_page,
                page_key=page_key,
                code_path=code_path,
                code=code,
                status="confirmed",
                screenshot_material_ids=tuple(target.get("screenshot_material_ids") or ()) if prev_code else (),
            )
            _emit_progress(
                f"设计稿已调整：{name}（第 {seq + 1}/{total} 页完成）",
                ready=seq + 1,
                total=total,
                pages=list(pages),
                adjust_total=total,
                adjust_ready=seq + 1,
            )
        except Exception as exc:
            logger.exception("ui_design_adjust_failed page_id=%s", page_id)
            design_errors.report(design_errors.capture_context(state, "ui_confirmation"),
                                 "ui_design_adjust_failed", exc=exc, page_id=page_id, action="adjust_pages")
            pages[idx] = build_ui_page_manifest(
                spec_page,
                page_key=page_key,
                code_path=str(target.get("code_path") or ""),
                code=str(target.get("code") or ""),
                status="generation_failed",
                screenshot_material_ids=tuple(target.get("screenshot_material_ids") or ()) if prev_code else (),
                error=str(exc),
            )
            _emit_progress(
                f"设计稿调整失败：{name}（第 {seq + 1}/{total} 页）",
                ready=seq + 1,
                total=total,
                pages=list(pages),
                adjust_total=total,
                adjust_ready=seq + 1,
            )

    return (
        {
            "schema_version": UI_MANIFEST_SCHEMA_VERSION,
            "confirmation_status": "pending_user_confirmation",
            "product_plan_sha256": _product_plan_hash_for(product_plan),
            "pages": pages,
        },
        product_plan,
    )


async def _latest_ui_designs(
    state: ProjectState, existing: dict[str, Any]
) -> dict[str, Any]:
    """只读工作区最新 UI Manifest，刷新不能隐式启动中断的生成任务。

    前端通过「无操作 resume」轮询进度：池在后台把每页状态（queued/generating/
    confirmed/generation_failed）写进 specs/ui-designs.json，这里直接读文件拿到
    最新状态。已失去后台 owner 的生成页只在展示投影中标为中断，用户显式生成才入队。
    返回的 ui_designs 仅供重放确认卡，不落盘（避免与池写文件竞争）。
    """

    manifest = load_ui_designs_json(ui_designs_json_path(state))
    if not isinstance(manifest, dict) or not manifest.get("pages"):
        return existing if isinstance(existing, dict) else {}

    workspace = str(workspace_root(state))
    pool = get_ui_design_generation_pool()
    active_ids = pool.pending_page_ids(workspace)

    # 只改变返回的展示对象，不回写磁盘；显式停止会由控制服务核对指纹后落盘收口。
    for page in manifest["pages"]:
        if not isinstance(page, dict):
            continue
        status = str(page.get("status") or "")
        if status not in {UI_DESIGN_STATUS_QUEUED, UI_DESIGN_STATUS_GENERATING, "stopping"}:
            continue
        page_id = str(page.get("pageId") or "")
        if not page_id or page_id in active_ids:
            continue
        page["status"] = "generation_failed"
        page["error"] = "生成已中断，可重新生成；刷新不会自动启动生成。"

    # 回填内联 code：manifest 落盘时剥离了 code（persisted_ui_manifest），但前端
    # isPageConfirmed 要求 page.code 非空才显示「已确认」。no-op resume 走此路径，
    # 若不回填 code，生成成功的页会显示「未生成」，直到用户点另一页触发入队动作
    # 才偶然回填。这里从 .tsx 文件读回 code，让 no-op resume 也能正确反映终态。
    pages = manifest.get("pages") if isinstance(manifest, dict) else None
    if isinstance(pages, list) and pages:
        ui_design_root = str(workspace_root(state) / WORKSPACE_ARTIFACT_DIR / "ui-design")
        for page in pages:
            if not isinstance(page, dict):
                continue
            if str(page.get("status") or "") != "confirmed":
                continue
            if page.get("code"):
                continue
            page_key = str(page.get("page_key") or "").strip()
            if not page_key:
                continue
            code = load_page_code(ui_design_root, page_key)
            if code:
                page["code"] = code

    return manifest


async def _enqueue_ui_design_generation(
    state: ProjectState,
    pages: list[dict[str, Any]],
    action: dict[str, Any],
) -> dict[str, Any]:
    """把单页或批量「换一换/选模板」动作登记到后台生成池，返回最新 ui_designs。

    不再在当前 Graph run 内同步调 LLM：先把目标页标记 queued 并写入 ui-designs.json，
    池的 worker 异步生成后回写 confirmed/generation_failed。这里立即返回最新状态，
    前端随后通过「无操作 resume」轮询看到生成进度。所有被点击的页最终都会被处理，
    不再受单 run Semaphore(3) 或前端 3 页 acting 上限的丢页影响。
    """

    workspace = str(workspace_root(state))
    project_dir = str(ui_design_project_dir(workspace))
    spec_pages = {_page_id(p): p for p in _page_list(state) if _page_id(p)}
    # 只为本次显式重生成读取绑定；选模板不能因为无关材料损坏而失败。
    raw_actions = action.get("actions") if isinstance(action.get("actions"), list) else [action]
    references_by_page = visual_references_by_page(
        workspace, state.get("active_thread_id", ""), list(spec_pages.values()), _deleted_page_ids(state),
    ) if any(isinstance(item, dict) and item.get("action") == "regenerate" for item in raw_actions) else {}
    reference_image_cache: dict[tuple[str, ...], tuple[dict[str, Any], ...]] = {}
    reference_results_cache: dict[tuple[str, ...], tuple[dict[str, Any], ...]] = {}
    existing_pages = {str(p.get("pageId") or ""): p for p in pages}

    # 解析 action：支持单页 {pageId, action, templateId?} 或批量 {actions:[...]}。
    raw_actions = (
        action.get("actions") if isinstance(action.get("actions"), list) else [action]
    )
    # 复用条目已有 page_key，避免换一换后 page_key 漂移导致 .tsx 写错目录。
    used_keys: set[str] = {"DefaultPage"}
    for p in pages:
        key = str(p.get("page_key") or "").strip()
        if key:
            used_keys.add(key)

    tasks: list[UiDesignGenerationTask] = []
    report_context = design_errors.capture_context(state, "ui_confirmation")
    for item in raw_actions:
        if not isinstance(item, dict):
            continue
        page_id = str(item.get("pageId") or "").strip()
        sub_type = str(item.get("action") or "").strip()
        if not page_id or sub_type not in {"regenerate", "select_template"}:
            continue
        spec_page = spec_pages.get(page_id)
        if not spec_page:
            _emit_progress(
                f"未找到待操作页面：{page_id}",
                ready=len(pages),
                total=len(pages),
                pages=list(pages),
            )
            continue
        target = existing_pages.get(page_id) or {}
        page_key = str(target.get("page_key") or "").strip()
        if not page_key:
            page_key = derive_page_key(spec_page, used_keys)
            used_keys.add(page_key)
        selection = references_by_page.get(page_id) if sub_type == "regenerate" else None
        material_ids = selection["materialIds"] if selection else ()
        image_material_ids = selection["imageMaterialIds"] if selection else ()
        if image_material_ids and image_material_ids not in reference_image_cache:
            try:
                images = await asyncio.to_thread(read_ui_reference_images, Path(workspace), list(image_material_ids))
            except (OSError, ValueError):
                raise ValueError("页面引用的截图无法读取，请重新选择后再生成。") from None
            reference_image_cache[image_material_ids] = tuple(images)
        recognition_results: tuple[dict[str, Any], ...] = ()
        if selection:
            if material_ids not in reference_results_cache:
                reference_results_cache[material_ids] = await asyncio.to_thread(
                    enrich_html_reference_results,
                    workspace,
                    state.get("active_thread_id", ""),
                    selection["recognitionResults"],
                )
            recognition_results = reference_results_cache[material_ids]
        tasks.append(
            UiDesignGenerationTask(
                workspace=workspace,
                project_id=str(state.get("project_id") or ""),
                project_dir=project_dir,
                page_id=page_id,
                spec_page=spec_page,
                page_key=page_key,
                action=sub_type,
                template_id=str(item.get("templateId") or "").strip(),
                instruction=str(item.get("instruction") or "").strip(),
                screenshot_visual_notes=selection["visualNotes"] if selection else (),
                screenshot_material_ids=material_ids,
                screenshot_reference_images=reference_image_cache.get(image_material_ids, ()),
                reference_material_results=recognition_results,
                design_report_context=report_context,
            )
        )

    if not tasks:
        return {
            "schema_version": UI_MANIFEST_SCHEMA_VERSION,
            "confirmation_status": "pending_user_confirmation",
            "product_plan_sha256": _product_plan_hash(state),
            "pages": pages,
        }

    pool = get_ui_design_generation_pool()
    accepted = await pool.submit(tasks)
    _emit_progress(
        f"已提交 {len(accepted)} 个页面设计稿生成任务，后台并发生成中",
        ready=0,
        total=len(pages),
        pages=list(pages),
        queued=accepted,
    )
    # 池已写入 queued 状态，读回最新文件作为本轮 ui_designs（不落盘，避免竞争）。
    return await _latest_ui_designs(
        state,
        {"schema_version": UI_MANIFEST_SCHEMA_VERSION, "pages": pages},
    )


def _skip_ui_page(existing: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    """将指定未生成页标记为已跳过并留在当前 UI 审阅门，保留其余页面及材料来源。"""

    page_id = str(action.get("pageId") or "").strip()
    pages = [page for page in existing.get("pages") or [] if isinstance(page, dict)]
    target = next((page for page in pages if _page_id(page) == page_id), None)
    status = str(target.get("status") or "") if isinstance(target, dict) else ""
    if (
        not page_id
        or target is None
        or target.get("change_status") == "deleted"
        or status not in {"", "pending", "generation_failed", "cancelled"}
    ):
        raise ValueError("只能跳过当前设计清单中尚未生成的页面。")
    skipped = {**target, "status": "skipped"}
    skipped.pop("error", None)
    return {
        **existing,
        "confirmation_status": "pending_user_confirmation",
        "pages": [skipped if page is target else page for page in pages],
    }


def _restore_skipped_ui_page(existing: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    """只恢复指定跳过页并保留其他页面、源码路径和材料来源，重开同一 UI 审阅门。"""

    page_id = str(action.get("pageId") or "").strip()
    pages = [page for page in existing.get("pages") or [] if isinstance(page, dict)]
    target = next((page for page in pages if _page_id(page) == page_id), None)
    if not page_id or target is None or target.get("status") != "skipped":
        raise ValueError("只能恢复当前设计清单中已跳过的页面。")
    restored = {**target, "status": "pending"}
    restored.pop("error", None)
    return {
        **existing,
        "confirmation_status": "pending_user_confirmation",
        "pages": [restored if page is target else page for page in pages],
    }


async def _apply_ui_design_action(
    state: ProjectState, existing: dict[str, Any], action: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """把用户逐页「选模板 / 重新生成 / 多页调整」动作交给后台生成池或顺序调整。

    regenerate/select_template（单页与 multi）走后台并发生成池：登记即返回，不再
    阻塞在 Graph run 内同步调 LLM。adjust_pages 保持一个 run 内顺序处理（基于现有
    设计稿 + 指令逐页改写），因为它是显式的多页调整请求而非并发生成。

    调整返回设计稿和本次引用的原规划，其他动作保留当前规划。设计稿不改写产品事实。
    """

    workspace = str(workspace_root(state))
    project_dir = str(ui_design_project_dir(workspace))
    action_type = str(action.get("action") or "").strip()
    pages = existing.get("pages") if isinstance(existing, dict) else None
    pages = [p for p in (pages or []) if isinstance(p, dict)]

    # 显式恢复只进入既有孤立任务自愈；不重做活跃页，不确认产物或推进下游。
    if action_type == "refresh":
        return (await _latest_ui_designs(state, existing), None)

    # 单页跳过只改变目标页状态并留在当前 UI 审阅门，共用工作区锁防止覆盖后台池写盘结果。
    if action_type == "skip_ui_design":
        async with get_ui_design_generation_pool().workspace_lock(workspace):
            latest = await _latest_ui_designs(state, existing)
            skipped = _skip_ui_page(latest, action)
            _persist_ui_designs(state, skipped)
            return (skipped, None)

    # 从设计阶段或计划入口恢复跳过页只改变审阅状态，不启动生成，也不丢弃现有设计稿和材料。
    if action_type == "restore_ui_design":
        async with get_ui_design_generation_pool().workspace_lock(workspace):
            latest = await _latest_ui_designs(state, existing)
            restored = _restore_skipped_ui_page(latest, action)
            _persist_ui_designs(state, restored)
            return (restored, None)

    # 多页调整：顺序遍历 pageIds，对每页基于现有设计稿 + 调整指令重新生成。
    # adjust_pages 不落盘，需在此持久化；换一换/选模板由池落盘，这里不重复写。
    if action_type == "adjust_pages":
        adjusted, product_plan = await _apply_adjust_pages(
            state, _adjust_base_pages(state, pages), project_dir, action
        )
        _persist_ui_designs(state, adjusted)
        return (adjusted, product_plan)

    # 单页 / multi「换一换 / 选模板」：登记到后台并发池。
    return (await _enqueue_ui_design_generation(state, pages, action), None)


def _adjust_base_pages(
    state: ProjectState, checkpoint_pages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """取多页调整的基准页面清单：优先磁盘最新 manifest，退回 checkpoint 快照。

    **不能直接用 checkpoint**：后台生成池只写磁盘、不写 checkpoint，所以 checkpoint 里
    可能还留着某页入队时的 queued/generating，而池早已把它写成 confirmed。
    `_apply_adjust_pages` 的语义是"选中页调整、其余页原样保留"，拿过期的 checkpoint
    当基准会把池已完成的页**回退**成 queued —— 池里没有对应任务，那一页就永远卡在
    「生成中」，用户点刷新也救不回来（自愈重入队依赖的就是这份状态）。

    磁盘读不出来（首轮、或从未落盘）时才退回 checkpoint。
    """

    latest = load_ui_designs_json(ui_designs_json_path(state))
    latest_pages = latest.get("pages") if isinstance(latest, dict) else None
    if isinstance(latest_pages, list) and latest_pages:
        return [page for page in latest_pages if isinstance(page, dict)]
    return checkpoint_pages


async def _reopen_ui_review(
    state: ProjectState, existing: object,
) -> dict[str, Any] | None:
    """上游需求修订后合并保留现有设计稿：未受影响的已生成页保持 confirmed，仅结构失效页或新增页回退待生成。"""

    if not isinstance(existing, dict) or not existing.get("pages"):
        return None
    existing_pages = _page_dicts(existing.get("pages"))
    existing_by_id = {pid: page for page in existing_pages if (pid := _page_id(page))}
    if not existing_by_id:
        return None
    valid_pages = [page for page in _page_list(state) if _page_id(page)]
    if not valid_pages:
        return None

    workspace = str(workspace_root(state))
    setup = await run_ui_design_thread(setup_ui_design_project, workspace)
    project_dir = str(setup.get("project_dir") or "")
    carried = read_ui_design_carryover(workspace)
    deleted_ids = _deleted_page_ids(state)
    used_keys: set[str] = {"DefaultPage"}
    used_keys.update(record["pageKey"] for record in carried.values())
    for item in existing_by_id.values():
        key = str(item.get("page_key") or "").strip()
        if key:
            used_keys.add(key)

    merged_pages: list[dict[str, Any]] = []
    has_invalidated = False
    has_preserved_confirmed = False
    for page in valid_pages:
        pid = _page_id(page)
        prev = existing_by_id.get(pid)
        if pid in deleted_ids:
            prev_key = str((prev or {}).get("page_key") or (carried.get(pid) or {}).get("pageKey") or "").strip()
            merged_pages.append(
                build_ui_page_manifest(
                    page,
                    page_key=prev_key or derive_page_key(page, used_keys),
                    status="deleted",
                )
            )
            continue
        if prev is not None and prev.get("status") != "deleted":
            if prev.get("status") == "confirmed":
                prev_key = str(prev.get("page_key") or "").strip()
                prev_code = str(prev.get("code") or "") or (
                    load_page_code(project_dir, prev_key) if prev_key and project_dir else ""
                )
                # 仅当已有 TSX 代码不再满足新版 ProductPlan 绑定边界时，才将该页降为待重新生成；
                # 未受影响或绑定仍兼容的已生成页面继续保持 confirmed，不因其他页面增删整表清空。
                if prev_code and validate_ui_design_code(page, prev_code):
                    has_invalidated = True
                    rebuilt = build_ui_page_manifest(
                        page,
                        page_key=prev_key or derive_page_key(page, used_keys),
                        status="pending",
                        template_id=str(prev.get("template_id") or ""),
                        screenshot_material_ids=tuple(prev.get("screenshot_material_ids") or ()),
                    )
                    rebuilt["inheritance_rejected"] = True
                    merged_pages.append(rebuilt)
                    continue
                has_preserved_confirmed = True
            merged_pages.append(prev)
            continue
        entry, _ = _ui_page_entry(page, project_dir, carried, used_keys)
        merged_pages.append(entry)

    current_hash = _product_plan_hash(state)
    recorded_hash = existing.get("product_plan_sha256")
    return {
        "schema_version": UI_MANIFEST_SCHEMA_VERSION,
        "confirmation_status": "pending_user_confirmation",
        # 仍有沿用的已生成旧稿时保留原依赖摘要，便于前端提示“检测到产品规划已更新”；无沿用稿时同步最新摘要。
        "product_plan_sha256": recorded_hash if has_preserved_confirmed and recorded_hash else current_hash,
        "pages": merged_pages,
        **({"product_plan_stale": True} if has_invalidated else {}),
    }


async def ui_confirmation(state: ProjectState) -> dict:
    """展示可选 React 设计稿，用户可直接确认继续，不校验设计稿就绪程度。"""

    requirement_spec = state.get("requirement_spec")
    if not isinstance(requirement_spec, dict):
        raise ValueError("UI 设计必须读取已确认的 RequirementSpec。")
    product_plan = require_current_product_plan(
        state.get("product_plan"), requirement_spec,
        deleted_page_ids=deleted_page_ids_from_spec(
            requirement_spec, state.get("requirement_spec_diff")
        ),
    )
    if product_plan.get("confirmation_status") != "confirmed":
        raise ValueError("UI 设计必须基于已确认 ProductPlan 生成。")
    existing = state.get("ui_designs")
    interaction = _application_planning_interaction(state)
    application_planning_scope = state.get("workflow_scope") == "application_planning"
    interaction_action = str(interaction.get("action") or "")
    request = str(state.get("request") or "")
    action = state.get("ui_design_action")
    skip_designs = isinstance(action, dict) and action.get("action") == "skip"
    upstream_revision = (
        application_planning_scope
        and state.get("design_change_generation_target") == "ui_confirmation"
        and state.get("design_change_target") in {"requirements", "product_planning"}
        and not interaction
    )
    if upstream_revision:
        # 先合入磁盘最新状态再按新版 ProductPlan 增量保留已生成设计稿，
        # 不因其他页面的增删把未受影响的已生成页面重置为待生成。
        latest_existing = await _latest_ui_designs(state, existing if isinstance(existing, dict) else {})
        ui_designs = await _reopen_ui_review(state, latest_existing)
        if ui_designs is None:
            ui_designs = await _build_pending_ui_designs(state)
        _persist_ui_designs(state, ui_designs)
        await _prepare_default_screenshot_bindings(state, ui_designs)
        return {
            "phase": "ui_confirmation",
            "status": "requires_user_input",
            "ui_designs": ui_designs,
            "ui_design_action": None,
            "design_conversation_target": None,
            "clarification": _ui_design_confirmation_payload(state, ui_designs),
            "timeline": ["ui_confirmation"],
        }

    # 恢复路径：已有待确认设计稿且本轮无新提交，直接重放确认卡。
    # 前端用「无操作 resume」轮询生成进度：这里读工作区最新 ui-designs.json（池在
    # 后台写入 queued/generating/confirmed/generation_failed），而非只重放 checkpoint。
    if (
        isinstance(existing, dict)
        and existing.get("confirmation_status") == "pending_user_confirmation"
        and not _has_explicit_user_submission(state)
    ):
        latest = await _latest_ui_designs(state, existing)
        # [poll-diag] 轮询恢复路径：打印磁盘读到的 page status，确认是否反映最新生成结果
        _pages = latest.get("pages") if isinstance(latest, dict) else []
        print(
            f"[poll-diag] resume_path confirmation_status={latest.get('confirmation_status') if isinstance(latest, dict) else 'n/a'} "
            f"pages={[(p.get('pageId'), p.get('status')) for p in (_pages or []) if isinstance(p, dict)]}",
            flush=True,
        )
        return {
            "phase": "ui_confirmation",
            "status": "requires_user_input",
            "ui_designs": latest,
            "clarification": _ui_design_confirmation_payload(state, latest),
            "timeline": ["ui_confirmation"],
        }

    # 单页动作路径：用户逐页"选模板"或"重新生成"，登记到后台池后立即重放确认卡。
    # 计划入口的恢复动作例外地接收已确认清单，只重开审阅而不进入生成池。
    # 不推进到 project_planning——只有"确认全部设计稿"才放行。动作处理完清除
    # ui_design_action，避免下次恢复时残留动作被重复执行。池已写入最新状态，
    # _apply_ui_design_action 返回的 ui_designs 无需在此重复落盘。
    if (
        isinstance(action, dict)
        and not skip_designs
        and isinstance(existing, dict)
        and (
            existing.get("confirmation_status") == "pending_user_confirmation"
            or (
                action.get("action") == "restore_ui_design"
                and existing.get("confirmation_status") in {"confirmed", "skipped"}
            )
        )
        and (
            interaction_action == "ui_action"
            if application_planning_scope
            else _has_explicit_user_submission(state)
        )
    ):
        ui_designs, updated_product_plan = await _apply_ui_design_action(
            state, existing, action
        )
        result: dict[str, Any] = {
            "phase": "ui_confirmation",
            "status": "requires_user_input",
            "ui_designs": ui_designs,
            "ui_design_action": None,
            "clarification": _ui_design_confirmation_payload(
                state, ui_designs, product_plan_override=updated_product_plan
            ),
            "timeline": ["ui_confirmation"],
        }
        return result

    # 用户显式确认即可继续；设计稿缺失或还在生成都不构成前置要求。
    if (
        (interaction_action == "confirm" or (interaction_action == "ui_action" and skip_designs))
        if application_planning_scope
        else (_user_confirmed_all_designs(request) or skip_designs)
    ):
        latest = await _latest_ui_designs(state, existing if isinstance(existing, dict) else {})
        # 用户确认只表达继续流程，不附加页面数量、生成状态、代码或摘要校验。
        # 未处于已生成、已删除或已跳过状态的页面记为明确跳过，计划入口据此提供恢复。
        pages = [
            page if page.get("status") in {"confirmed", "deleted", "skipped"} else {**page, "status": "skipped"}
            for page in latest.get("pages") or []
            if isinstance(page, dict)
        ]
        ui_designs = {
            **latest,
            "confirmation_status": "confirmed",
            "pages": pages,
        }
        _persist_ui_designs(state, ui_designs)
        return {
            "phase": "ui_confirmation",
            "status": "completed",
            "ui_designs": ui_designs,
            "clarification": _ui_design_confirmed_payload(state, ui_designs),
            "timeline": ["ui_confirmation"],
        }

    # 首次进入：只准备页面骨架，不生成设计稿。用户在前端逐页"选模板"或
    # "换一换"后才产生设计稿（经 ui_design_action 单页动作路径回填）。
    ui_designs = await _build_pending_ui_designs(state)
    _persist_ui_designs(state, ui_designs)
    await _prepare_default_screenshot_bindings(state, ui_designs)
    updated_product_plan = None
    if (state.get("design_conversation_target") == "ui_confirmation"
            and interaction_action == "ui_action" and isinstance(action, dict)
            and action.get("action") == "adjust_pages"):
        # 首次骨架落盘后执行 @ 携带的正文，返回仍是 UI 审阅门，不能直接放行计划阶段。
        ui_designs, updated_product_plan = await _apply_ui_design_action(state, ui_designs, action)
    return {
        "phase": "ui_confirmation",
        "status": "requires_user_input",
        "ui_designs": ui_designs,
        "ui_design_action": None,
        "clarification": _ui_design_confirmation_payload(state, ui_designs, product_plan_override=updated_product_plan),
        **({"product_plan": updated_product_plan} if updated_product_plan is not None else {}),
        "timeline": ["ui_confirmation"],
    }


async def _prepare_default_screenshot_bindings(state: ProjectState, ui_designs: dict[str, Any]) -> None:
    """首次进入或上游变更后，仅对尚无设计稿且未设绑定的待生成页尝试匹配截图，失败不阻断设计阶段。"""

    if state.get("workflow_scope") != "application_planning":
        return
    workspace = workspace_root(state)
    thread_id = str(state.get("active_thread_id") or "")
    pages = _page_list(state)
    deleted_ids = _deleted_page_ids(state)
    if not thread_id or not pages:
        return
    design_pages = [item for item in (ui_designs.get("pages") or []) if isinstance(item, dict)]
    pending_ids = {
        _page_id(item) for item in design_pages
        if _page_id(item)
        and item.get("status") == "pending"
        and not item.get("code")
        and not item.get("template_id")
    }
    if not pending_ids:
        return
    candidate_pages = [page for page in pages if _page_id(page) in pending_ids]
    try:
        unbound, images, html_docs = list_unbound_reference_matching_inputs(
            workspace, thread_id, candidate_pages, deleted_ids,
        )
    except (OSError, ValueError):
        return
    if not unbound or (not images and not html_docs):
        return
    ready_count = sum(1 for item in design_pages if item.get("status") == "confirmed")
    _emit_progress(
        "正在分析上传的原型/截图与页面的默认参考关系…",
        ready=ready_count,
        total=len(design_pages),
        pages=design_pages,
        matching_screenshots=True,
    )
    await asyncio.to_thread(apply_default_reference_bindings, workspace, thread_id, candidate_pages, deleted_ids)


def _persist_ui_designs(state: ProjectState, ui_designs: dict[str, Any]) -> None:
    """把 ui_designs 落盘到工作区 specs/ui-designs.json，供主 workflow build 阶段读取。

    写盘失败只记日志不中断节点：设计稿代码文件已落盘，索引缺失时 build 阶段降级
    为不读设计稿，不影响主流程。
    """

    if not isinstance(ui_designs, dict) or not ui_designs:
        return
    try:
        write_ui_designs_json(state, ui_designs)
    except Exception:
        logger.exception("ui_designs_persist_failed")
    _record_iteration_ui_pages(state, ui_designs)


def _record_iteration_ui_pages(state: ProjectState, ui_designs: dict[str, Any]) -> None:
    """把本轮的"计划页面"与"已产出设计稿的页面"记进迭代产物记录。

    这是**唯一**的 UI 设计写盘点（`_persist_ui_designs`），所以放在这里能一次覆盖
    全部路径：首次进入、逐页换一换、确认。

    - plannedPageIds：来自当前 ProductPlan（`_page_list`）—— 本轮计划要设计哪些页面
    - designedPageIds：本轮真正产出设计稿的页面（有 code 的）

    用户从未触发生成时 designedPageIds 为空，后续迭代就能算出"这一轮该设计却没设计"。
    写失败不影响设计流程（见 `record_iteration_artifacts`）。
    """

    planned = [page_id for item in _page_list(state) if (page_id := _page_id(item))]
    # 有 code 才算真的产出了设计稿：只有页面骨架（pending/queued）不算。
    raw_pages = ui_designs.get("pages")
    pages = [item for item in raw_pages if isinstance(item, dict)] if isinstance(raw_pages, list) else []
    designed = [page_id for item in pages if (page_id := _page_id(item)) and item.get("code")]
    record_iteration_artifacts(
        workspace_root(state),
        planned_page_ids=planned,
        designed_page_ids=designed,
    )

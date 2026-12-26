"""二次修改按选中目标组装少量入口，按需读取已确认的业务内容。"""

import json
from pathlib import Path

from langchain_core.tools import ToolException, tool

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.build_scheduler import resolve_execution_slice
from app.services.development_artifacts import read_confirmed_technical_plan
from app.services.direct_modification import coding_path_allowed
from app.services.direct_validation import direct_frontend_diagnostic_paths
from app.services.page_development_files import page_build_record, page_scope
from app.services.preview_diagnostics import sanitize_diagnostic_text
from app.workspace.prd_documents import read_prd

from .files import CodingFiles


def _build_paths(root: Path, target: dict) -> list[str]:
    """按当前页面或接口的 Build 身份筛选目标任务，不注入其他页面或整个依赖闭包。"""
    contract = target.get("apiContractId") if target.get("type") == "endpoint" else None
    key = target.get("endpointId") if contract else target.get("pageId")
    if not key:
        return []
    try:
        result = page_build_record(root, key, contract)
        if not result:
            return []
        record, plan = result
        scope = resolve_execution_slice(
            build_task_plan=plan, tasks=list(plan["task_registry"].values()),
            build_execution_scope=page_scope(key, contract),
        )
        tasks = [task for task in scope["tasks"] if task["unit_id"] in scope["target_unit_ids"]]
        ids = {task["id"] for task in tasks}
        progress = record.get("progress") or {}
        actual = [path for item in progress.get("build_results", []) if item.get("task_id") in ids
                  for path in item.get("changed_files", [])]
        return [path for task in tasks for path in task.get("target_files", [])] + actual
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        # 目标没有完整开发记录时退回代码图和搜索，提示信息不能阻断实际查找。
        return []


def _diagnosis(item: dict, root: Path) -> dict:
    """保留失败位置和命令结果，排除与定位无关的报告、宿主路径和凭据。"""
    check = item.get("failed_check") or item
    execution = check.get("execution") or {}

    def excerpt(value, limit: int) -> str:
        """脱敏后保留诊断开头和结尾，兼顾编译报错与启动异常。"""
        text = sanitize_diagnostic_text(str(value or "")).replace(str(root), ".")
        return text if len(text) <= limit else text[:limit // 2] + "…" + text[-limit // 2:]

    return {
        "检查": check.get("id"), "命令": excerpt(check.get("command"), 300),
        "退出码": execution.get("returncode"),
        "错误": excerpt(check.get("evidence") or item.get("reason"), 1400),
        "输出": excerpt(execution.get("stdout_tail"), 1400),
        "错误输出": excerpt(execution.get("stderr_tail"), 1400),
    }


def _source_path(files: CodingFiles, path: str | None) -> str | None:
    """用本轮文件工具的路径检查筛选入口，仅向模型展示可直接读取的虚拟路径。"""
    if not isinstance(path, str) or not coding_path_allowed(path):
        return None
    try:
        source = files.resolve(path)
        if source.is_file():
            return "/" + source.relative_to(files.root).as_posix()
    except (OSError, ToolException):
        # 入口可能过期或命中链接，不能让单条线索阻断其他文件的定位。
        return None
    return None


def project_entries(files: CodingFiles) -> list[str]:
    """复用文件工具的权限过滤，只列工程顶层的真实入口，不读取内容或授予编辑权限。"""
    paths = []
    for name in sorted(files.roots):
        if name not in files.directories:
            continue
        try:
            entries = files.ls(name).entries or []
        except (OSError, ToolException):
            continue
        for entry in entries[:24]:
            path = entry["path"] + ("/" if entry["is_dir"] else "")
            if path.isprintable() and len(path) <= 120:
                paths.append(path)
    return paths


def coding_prompt(state: dict, files: CodingFiles) -> str:
    """仅发送一次当前需求，失败重试保留前次修改结果和裁剪脱敏的真实诊断。"""
    root = files.root
    repair_paths = files.repair
    target = state.get("change_target") or {}
    element = dict(state.get("element_context") or {})
    selected = element.pop("workspacePath", None)
    if source := _source_path(files, selected):
        element["workspacePath"] = source
    scan = state.get("change_impact_code_scan") or {}
    diagnostics = direct_frontend_diagnostic_paths(state) if repair_paths else []
    candidates = [
        *(path for path in diagnostics if path in repair_paths),
        *sorted(repair_paths or []), selected, *_build_paths(root, target),
        *(item.get("path") for item in scan.get("findings", []) if isinstance(item, dict)),
        *state.get("direct_modification_target_paths", []),
        *state.get("direct_modification_approved_paths", []),
    ]
    paths = []
    for candidate in candidates:
        path = _source_path(files, candidate)
        if path and path not in paths:
            paths.append(path)
            if len(paths) == 6:
                break
    directories = sorted(files.directories)
    data = {
        "需求": state.get("request"), "目标": target, "选中元素": element,
        "应用根目录": "/", "优先查看": paths,
        "工程入口": project_entries(files),
        "可写目录": ["/" + files.directories[name] for name in directories if name in files.roots],
        "工程说明": [doc for name in directories if (doc := _source_path(files, name + "/AGENTS.md"))],
        "历史摘要": str(state.get("direct_modification_summary") or "")[-1800:],
    }
    if answers := state.get("direct_coding_answers"):
        data["补充问答"] = answers
    if answers or repair_paths is not None:
        data["之前的修改"] = [
            {"摘要": str(item.get("summary") or "")[:400],
             "实际改动": ["/" + path for path in item.get("changedFiles", [])[:15] if coding_path_allowed(path)]}
            for item in state.get("direct_stage_results", {}).values() if isinstance(item, dict)
        ][-4:]
    if repair_paths is not None:
        data["本轮仅可返修"] = ["/" + path for path in sorted(repair_paths)]
        data["返修轮次"] = int(state.get("repair_iteration") or 0) + 1
        data["未通过的验收"] = [
            _diagnosis(item, root)
            for item in state.get("revision_requests", [])[:3] if isinstance(item, dict)
        ]
    return json.dumps({key: value for key, value in data.items() if value or key == "可写目录"}, ensure_ascii=False)


def project_context_tool(root: Path, target: dict):
    """按稳定 ID 精确读取正式业务资料，只提供与所查目标匹配的部分。"""

    @tool
    def project_context(page_id: str = "", api_contract_id: str = "", endpoint_id: str = "") -> str:
        """查阅已确认的页面或 API 定义，省略参数时查当前选择。"""
        if not (page_id or api_contract_id or endpoint_id):
            page_id = target.get("pageId", "")
            api_contract_id = target.get("apiContractId", "")
            endpoint_id = target.get("endpointId", "")
        try:
            if page_id:
                product = read_prd(root / WORKSPACE_ARTIFACT_DIR).plan
                if product.get("confirmation_status") != "confirmed":
                    return "产品计划未确认。"
                entries = [item for item in product["pages"] if item["pageId"] == page_id]
            else:
                plan = read_confirmed_technical_plan(root)
                entries = [item for contract in plan["api_contracts"] if contract["id"] == api_contract_id
                           for item in contract["endpoints"] if item["id"] == endpoint_id]
            if entries:
                return json.dumps(entries[0], ensure_ascii=False)[:6000]
        except (OSError, KeyError, ValueError, TypeError, RuntimeError):
            return "当前正式文档不可用，请直接核对源码。"
        return "未找到对应页面或接口，请检查目标标识。"

    return project_context

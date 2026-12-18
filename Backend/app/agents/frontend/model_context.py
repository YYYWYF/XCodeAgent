"""从已验证的执行输入生成模型专用实施视图。"""

from copy import deepcopy

from app.agents.frontend.model_page_context import project_model_page
from app.agents.frontend.task_packet import API, PAGE, SHARED, virtual_file

INITIAL_TASKS_ID = "frontend-build-initial-tasks"


def _merge_design_files(files: list[dict], design: dict) -> list[dict]:
    """按精确路径迁移设计职责，将未获当前写入授权的文件留作参考。"""
    records = design.get("files")
    if not isinstance(records, list):
        return []
    indexed = {virtual_file(record["path"]): record for record in records}
    # 如有冲突，保留完整设计清单，当前操作仍由任务操作决定。
    if len(indexed) != len(records) or any(
        (record := indexed.get(file["path"])) and (
            record["operation"] == "reuse" or (record.keys() & file.keys()) - {"path", "operation"}
        )
        for file in files
    ) or any("design_operation" in record for record in records):
        return []
    for file in files:
        record = indexed.pop(file["path"], None)
        if record is None:
            continue
        if record["operation"] != file["operation"]:
            file["design_operation"] = record["operation"]
        for key, value in record.items():
            if key not in {"path", "operation"}:
                file[key] = value
    del design["files"]
    references = []
    for path, record in indexed.items():
        operation = record.pop("operation")
        references.append({**record, "path": path, "design_operation": operation})
    return references


def _project_files(model: dict, implementation: dict) -> None:
    """合并同源文件清单及入口，保留含独立含义的读取路径。"""
    design = implementation.get("frontend_design", {})
    if "page_entry" in implementation and design.get("entry") and (
        virtual_file(design["entry"]) == virtual_file(implementation["page_entry"])
    ):
        del design["entry"]
    if "change_scope" not in model:
        return
    changes = [{**item, "path": virtual_file(item["path"])} for item in model.pop("change_scope")]
    paths = [item["path"] for item in changes]
    for key in ("target_files", "allowed_paths"):
        if key in model and model[key] == paths:
            del model[key]
    writable = [item for item in changes if item["operation"] != "read"]
    read_only = [item for item in changes if item["operation"] == "read"]
    reference_files = _merge_design_files(writable, design)
    # 已授权读操作和冻结职责分别核对，避免把参考文件当成写入目标。
    references = {item["path"]: item for item in reference_files}
    for item in read_only:
        record = references.get(item["path"], {})
        references[item["path"]] = {**record, **item}
    model["files"] = writable
    if references:
        model["design_files"] = list(references.values())


def project_frontend_model_packet(packet: dict) -> dict:
    """保留实施与验收事实，只在独立副本中收拢确定性重复。"""
    model = deepcopy(packet)
    implementation = model["implementation_contract"]
    shared_owners = model.pop("_verified_shared_api_owners", [])
    for key in ("unit_id", "owner"):
        model.pop(key, None)
    if model.get("stage") == model["kind"].rsplit(".", 1)[-1]:
        del model["stage"]
    if model.get("execution_steps") == list(model.get("step_contracts", {})):
        model.pop("execution_steps", None)
    _project_files(model, implementation)
    if model["kind"] == PAGE:
        delegated = {}
        if "approved_revision" not in implementation and "repair_instructions" not in implementation:
            delegated = {(item["api_contract_id"], item["endpoint_id"]): item["module_ids"] for item in shared_owners}
        project_model_page(implementation, delegated)
    elif model["kind"] in {API, SHARED}:
        # 正式投影中这两类任务的空页面列表不承载任何实施义务。
        for key in ("pages", "frontend_pages", "page_implementation_contracts"):
            if implementation.get(key) == []:
                del implementation[key]
    return model


def project_frontend_model_context(packets: list[dict]) -> list[dict]:
    """维持已派发任务顺序，逐项生成独立模型视图。"""
    return [project_frontend_model_packet(packet) for packet in packets]

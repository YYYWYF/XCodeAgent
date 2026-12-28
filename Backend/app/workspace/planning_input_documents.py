"""技术规划固定清单、按接口 ID 保存的契约及恢复引用。"""

import json
from pathlib import Path
from threading import RLock
from typing import Any
from urllib.parse import quote

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.workspace.prd_documents import _replace


LOCK = RLock()
INPUT_REFERENCE_KEY = "$planningInputs"
WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL",
                        *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _paths(workspace: str, *parts: str) -> Path:
    """限制所有读写在规划草稿目录内，并拒绝 Windows 目录联接和软链接。"""
    root = Path(workspace).resolve()
    path = root
    for name in (*WORKSPACE_ARTIFACT_DIR.parts, "drafts", "plans", *parts):
        path = path / name
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("技术规划产物路径不能使用链接。")
    return path


def _interface_files(workspace: str, endpoint_id: str) -> tuple[Path, Path]:
    """按接口 ID 定位文件，转义非法字符和 Windows 保留名。"""
    if not isinstance(endpoint_id, str) or not endpoint_id:
        raise ValueError("接口契约缺少有效的接口 ID。")
    stem = quote(endpoint_id, safe="")
    if stem.split(".", 1)[0].upper() in WINDOWS_DEVICE_NAMES:
        stem = f"%{ord(stem[0]):02X}" + stem[1:]
    if len(stem) > 235:
        raise ValueError("接口 ID 过长，无法保存契约文件。")
    return (_paths(workspace, "contracts", stem + ".json"),
            _paths(workspace, "contracts", stem + ".md"))


def _json_bytes(value: dict) -> bytes:
    """按 UTF-8 写入可读的工作区 JSON。"""
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _read_object(path: Path) -> dict:
    """读取工作区 JSON 对象，损坏文件不能视为空清单。"""
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取技术规划文件 {path.name}。") from exc
    if not isinstance(value, dict):
        raise ValueError(f"技术规划文件 {path.name} 的格式无效。")
    return value


def planning_capabilities(config: dict) -> dict[str, Any]:
    """从当前应用配置投影规划界面与后端消费者所需的开关及纯前端接口域绑定。"""
    engineering = config.get("engineering") if isinstance(config.get("engineering"), dict) else {}
    frontend_only = engineering.get("type") == "frontend"
    return {
        "builtin": bool(((config.get("datasource") or {}).get("db") or {}).get("useBuiltin")),
        "runiu": bool((config.get("runiu") or {}).get("enabled")),
        "loginEnabled": bool((config.get("auth") or {}).get("enable")),
        "authorizationEnabled": (not frontend_only) and bool((config.get("authorization") or {}).get("enabled")),
        # 纯前端模式只依据 application.json 的 engineering.type 判定，不单独固化到清单文件。
        "frontendOnly": frontend_only,
        "backendSourceId": str(engineering.get("backendSourceId") or "") if frontend_only else "",
    }


def _source_fields(source: dict) -> dict:
    """只写入当前数据来源类型实际使用的引用字段。"""
    fields = {
        "table": ("tables",), "external": ("sourceId", "directoryId", "operationId"),
        "compose": tuple(k for k in ("rules", "tables", "operations") if source.get(k)),
    }
    kind = source["kind"]
    if kind == "table" and not source.get("tables") and source.get("sourceId"):
        return {"kind": kind, "sourceId": source["sourceId"]}
    stored = {"kind": kind, **{key: source[key] for key in fields[kind]}}
    if source.get("usageRules"):
        stored["usageRules"] = source["usageRules"]
    return stored


def _table_files(workspace, ref):
    """以连接、库和表划分文件，所有目录分量加前缀避免保留名及路径穿越。"""
    import re

    table = ref["table"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9_]{0,63}", table):
        raise ValueError("规划表名无效。")
    parts = ["tables", "db-" + quote(ref["sourceId"], safe=""), "schema-" + quote(ref["schema"], safe="")]
    if any(len(part) > 220 or part.endswith(".") for part in parts):
        raise ValueError("规划表路径无效。")
    stem = "_" + table if table.upper() in WINDOWS_DEVICE_NAMES else table
    return _paths(workspace, *parts, stem + ".json"), _paths(workspace, *parts, stem + ".sql")


def _table_ref(plan):
    """清单中只记录物理位置。"""
    return {k: plan[k] for k in ("sourceId", "schema", "table")}


def _read_table(workspace, ref):
    """检查结构、物理位置与 SQL 原文是否一致。"""
    from app.services.planning_tables import validated_columns

    index, script = _table_files(workspace, ref)
    design = _read_object(index)
    sql = script.read_text(encoding="utf-8")
    if _table_ref(design) != ref:
        raise ValueError("规划表结构与 SQL 不一致。")
    validated_columns({**design, "sql": sql})
    return {**design, "sql": sql}


def endpoint_planning_source(workspace: str, contract_id: str, endpoint: dict) -> dict | None:
    """仅读取当前接口已确认契约对应的来源，避免其他接口草稿影响开发。"""
    from app.services.technical_planning_inputs import Resource

    with LOCK:
        manifest = _paths(workspace, "planning-inputs.json")
        if not manifest.is_file():
            return None
        rows = [row for row in _read_object(manifest)["items"]
                if row.get("contractId") == endpoint["id"] and row.get("name") == endpoint["name"]]
        if not rows or not rows[0].get("source"):
            return None
        index, _ = _interface_files(workspace, endpoint["id"])
        group = _read_object(index)["group"]
        # 正式修订可能复用接口 ID，不能将其他路由的来源带入当前映射。
        if group["id"] != contract_id or len(group["endpoints"]) != 1:
            return None
        planned = group["endpoints"][0]
        if any(planned.get(key) != endpoint.get(key) for key in ("id", "name", "method", "path")):
            return None
        if any(row.get("source") != rows[0]["source"] for row in rows):
            return None
        return _source_fields(Resource.model_validate(rows[0]["source"]).model_dump())


def scoped_inventory(workspace: str, scope_id: str) -> dict:
    """技术规划重新入场时仅接续同一规划作用域的已确认清单。"""
    with LOCK:
        path = _paths(workspace, "planning-inputs.json")
        if not scope_id or not path.is_file():
            return {}
        basis = _read_object(path).get("inventoryBasis")
        if not basis or basis["scope"] != scope_id:
            return {}
        return read_planning_inputs(workspace)


def read_planning_inputs(workspace: str) -> dict:
    """从固定清单和当前引用的契约文件恢复规划步骤输入。"""
    from app.services.application_config.repository import ApplicationConfigRepository
    from app.services.technical_planning_inputs import Resource

    with LOCK:
        manifest = _read_object(_paths(workspace, "planning-inputs.json"))
        manifest.pop("lastConfirmation", None)
        manifest.pop("fileRevision", None)
        manifest.pop("revision", None)
        if "sources" in manifest or "contracts" in manifest:
            raise ValueError("技术规划清单使用旧格式，请重新生成。")
        if "tablePlans" in manifest:
            manifest["tablePlans"] = [_read_table(workspace, ref) for ref in manifest["tablePlans"]]
        rows = manifest.pop("items", None)
        if not isinstance(rows, list):
            raise ValueError("技术规划清单缺少接口条目。")
        items, sources = [], []
        contract_ids = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise ValueError("技术规划接口条目格式无效。")
            source = row.get("source")
            sources.append(Resource.model_validate(source).model_dump() if source is not None else None)
            items.append({key: value for key, value in row.items() if key not in {"source", "contractId"}})
            if "contractId" in row:
                name, endpoint_id = row["name"], row["contractId"]
                if contract_ids.setdefault(name, endpoint_id) != endpoint_id:
                    raise ValueError("共用接口引用了不同的契约。")
        contracts = {}
        for name, endpoint_id in contract_ids.items():
            index, manuscript = _interface_files(workspace, endpoint_id)
            record = _read_object(index)
            try:
                endpoint, = record["group"]["endpoints"]
                if endpoint["id"] != endpoint_id or endpoint["name"] != name:
                    raise ValueError("接口契约与清单不一致。")
                contracts[name] = {**record, "markdown": manuscript.read_bytes().decode("utf-8")}
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"接口「{name}」的契约正文或索引不可用。") from exc
        capabilities = planning_capabilities(ApplicationConfigRepository(workspace).load())
        if not capabilities["runiu"]:
            manifest.pop("usage", None)
        return {**manifest, **capabilities, "items": items, "sources": sources, "contracts": contracts}


def save_planning_inputs(workspace: str, before: dict, inputs: dict, *, discard_plan: bool = False) -> dict:
    """写入本轮已确认契约，最后替换清单；失败时恢复本次已改写的文件。"""
    from app.services.application_config.repository import ApplicationConfigRepository

    path = _paths(workspace, "planning-inputs.json")
    with LOCK:
        current = read_planning_inputs(workspace) if path.is_file() else {}
        config = ApplicationConfigRepository(workspace).load()
        normalized = {**inputs, **planning_capabilities(config), "contracts": inputs.get("contracts", {})}
        normalized.setdefault("sources", [None] * len(normalized["items"]))
        if not normalized.get("runiu") or not normalized.get("usage", "").strip():
            normalized.pop("usage", None)
        if current == normalized and not discard_plan:
            return current
        if before and current != {**before, "contracts": before.get("contracts", {})}:
            raise ValueError("技术规划清单已更新，请刷新后重新确认。")
        files: dict[Path, bytes | None] = {}
        ids = {}
        file_names = set()
        for name, record in normalized["contracts"].items():
            endpoint, = record["group"]["endpoints"]
            endpoint_id = endpoint["id"]
            index, manuscript = _interface_files(workspace, endpoint_id)
            file_key = index.name.casefold()
            if file_key in file_names:
                raise ValueError("接口 ID 在工作区文件名中发生冲突。")
            file_names.add(file_key)
            ids[name] = endpoint_id
            if record != current.get("contracts", {}).get(name):
                files[manuscript] = record["markdown"].encode("utf-8")
                files[index] = _json_bytes({key: value for key, value in record.items() if key != "markdown"})
        rows = normalized["items"]
        sources = normalized.get("sources", [None] * len(rows))
        if len(sources) != len(rows):
            raise ValueError("技术规划来源与接口清单不一致。")
        # 文件内用接口条目关联来源与契约，读取时恢复原有步骤数据结构。
        manifest = {key: value for key, value in normalized.items()
                    if key not in {"builtin", "runiu", "frontendOnly", "loginEnabled", "authorizationEnabled", "items", "sources", "contracts"}}
        manifest["items"] = [
            {**row, **({"source": _source_fields(source)} if source else {}),
             **({"contractId": ids[row["name"]]} if row["name"] in ids else {})}
            for row, source in zip(rows, sources, strict=True)
        ]
        # 表设计及 SQL 与契约共同回滚，清单最后发布。
        active = set()
        if manifest.get("tablePlans"):
            manifest["tablePlans"] = [_table_ref(plan) for plan in normalized["tablePlans"]]
        for plan in normalized.get("tablePlans", []):
            index, script = _table_files(workspace, plan)
            if str(index).casefold() in active:
                raise ValueError("规划表文件名冲突。")
            active.add(str(index).casefold())
            if plan not in current.get("tablePlans", []):
                files[index] = _json_bytes({k: v for k, v in plan.items() if k != "sql"})
                files[script] = plan["sql"].encode("utf-8")
        for old in current.get("tablePlans", []):
            index, script = _table_files(workspace, old)
            if str(index).casefold() not in active:
                files[index] = files[script] = None
        files[path] = _json_bytes(manifest)
        # 仅清理由旧清单引用、且新清单已经不再引用的契约文件。
        for record in current.get("contracts", {}).values():
            endpoint_id = record["group"]["endpoints"][0]["id"]
            index, manuscript = _interface_files(workspace, endpoint_id)
            if index.name.casefold() not in file_names:
                files[index] = files[manuscript] = None
        if discard_plan:
            files[_paths(workspace, "technical-plan.json")] = None
            files[_paths(workspace, "technical-plan.md")] = None
        originals = {target: target.read_bytes() if target.is_file() else None for target in files}
        written = []
        try:
            for target, content in files.items():
                if content is None:
                    target.unlink(missing_ok=True)
                else:
                    _replace(target, content)
                written.append(target)
        except OSError:
            for target in reversed(written):
                previous = originals[target]
                if previous is None:
                    target.unlink(missing_ok=True)
                else:
                    _replace(target, previous)
            raise
        return normalized

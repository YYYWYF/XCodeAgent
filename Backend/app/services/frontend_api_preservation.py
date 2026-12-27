"""在 API 模块增量写入和最终验收时复用同一份公开导出与路由检查。"""

from pathlib import Path

from app.services.business_acceptance_verifiers.typescript_ast import inspect_typescript_sources
from app.services.business_acceptance_verifiers.typescript_inspection import service_imports
from app.services.frontend_design_verification import _facts, read_design_source


def other_endpoints(task: dict) -> list[dict]:
    """只告知同一模块的其他合法路由，不向本任务下发其请求体、响应或实施职责。"""
    return [
        {key: ep[key] for key in ("api_contract_id", "endpoint_id", "method", "path")}
        for check in task.get("business_acceptance_checks", [])
        if check.get("kind") == "frontend.api_contract"
        for ep in check["expected"].get("allowed_existing_endpoints", [])
    ]


def api_surface(path: str, source: str, others: list[dict], service_path: str, *, model=None) -> dict:
    """保留公开名称，另外绑定文件中实际存在的范围外 HTTP 方法、路径及调用函数。"""
    names = _facts(path, source, {path})[1]
    routes = set()
    if others:
        model = model or inspect_typescript_sources({path: source}, include_default_imports=True)
        clients = service_imports(model, path, service_path)
        allowed = {(ep["method"].upper(), ep["path"]) for ep in others}
        for fn in model.functions:
            for call in fn.calls:
                route = call.method.upper(), call.url.get("template")
                if (call.object_name in clients and not call.object_shadowed and call.url.get("supported")
                        and route in allowed):
                    routes.add((fn.export_symbol, *route))
    return {"names": names, "routes": routes}


def preservation_error(before: dict, after: dict) -> str:
    """仅要求原来存在的导出和调用继续存在，未实现的其他接口不变成本任务要求。"""
    missing = sorted(before["names"] - after["names"])
    missing.extend(f"{name} ({method} {path})" for name, method, path in sorted(before["routes"] - after["routes"])
                   if name not in missing)
    if missing:
        return "本次增量修改不能删除或破坏已有 API 导出，请保留：" + "、".join(missing)
    return ""


def verification_task(task: dict, workspace: str, service_path: str) -> dict:
    """派发前单独冻结验收基线，禁止模型修改或回填正式任务计划。"""
    from app.agents.frontend.task_packet import _target_operations, API

    operations = _target_operations(task, API)
    virtual, = operations
    if operations[virtual] == "delete":
        return task
    path = virtual[1:]
    try:
        source = read_design_source(Path(workspace).expanduser().resolve(strict=True), path)
    except FileNotFoundError:
        return task
    before = api_surface(path, source, other_endpoints(task), service_path)
    checks = [
        {**check, "expected": {**check["expected"], "preserve_api": before}}
        if check.get("kind") == "frontend.api_contract" else check
        for check in task.get("business_acceptance_checks", [])
    ]
    return {**task, "business_acceptance_checks": checks}

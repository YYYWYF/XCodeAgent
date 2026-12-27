"""在 API 模块增量写入和最终验收时复用同一份公开导出与路由检查。"""

from hashlib import sha256
from pathlib import Path

from app.services.business_acceptance_verifiers.typescript_api_bindings import header_binding, request_bindings
from app.services.business_acceptance_verifiers.typescript_ast import TypeScriptAstError, inspect_typescript_sources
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


def _request_behavior(fn, call) -> tuple:
    """按形参位置规范化实参来源，允许改名和对象字段重排，不把相同类型的不同入参混为一谈。"""
    positions = {p["name"]: p["position"] for p in fn.parameters}
    signature = [(p["required"], p["shape"] or p["type"]) for p in fn.parameters]

    def binding(value):
        """沿用契约验收的绑定树，无法追踪的局部计算或常量只接受原函数。"""
        kind = value["kind"]
        if kind == "missing":
            return None
        if kind == "reference":
            root, *path = value["parts"]
            if root in positions:
                return (positions[root], *path)
        if kind == "encoded":
            return ("encoded", binding(value["value"]))
        if kind == "object":
            return {key: binding(item) for key, item in value["fields"].items()}
        return fn.source_digest

    body, query = request_bindings(call)
    path = [binding(item["expression"]) for item in call.url["bindings"]]
    return (signature, fn.response_shape or fn.response_type, call.result_shape, path,
            binding(body), binding(query), binding(header_binding(call)))


def api_surface(path: str, source: str, others: list[dict], service_path: str, *, model=None) -> dict:
    """保留公开名称，另外绑定文件中实际存在的范围外 HTTP 方法、路径及调用函数。"""
    names = _facts(path, source, {path})[1]
    routes = {}
    if others:
        model = model or inspect_typescript_sources({path: source}, include_default_imports=True)
        clients = service_imports(model, path, service_path)
        allowed = {(ep["method"].upper(), ep["path"]) for ep in others}
        for fn in model.functions:
            for call in fn.calls:
                route = call.method.upper(), call.url.get("template")
                if (call.object_name in clients and not call.object_shadowed and call.url.get("supported")
                        and route in allowed):
                    routes.setdefault((fn.export_symbol, *route), []).append(_request_behavior(fn, call))
    return {"names": names, "routes": routes}


def preservation_error(before: dict, after: dict) -> str:
    """仅要求原来存在的导出和调用继续存在，未实现的其他接口不变成本任务要求。"""
    missing = sorted(before["names"] - after["names"])
    removed = before["routes"].keys() - after["routes"].keys()
    missing.extend(f"{name} ({method} {path})" for name, method, path in sorted(removed)
                   if name not in missing)
    if missing:
        return "本次增量修改不能删除或破坏已有 API 导出，请保留：" + "、".join(missing)
    for (name, method, path), behavior in before["routes"].items():
        if behavior != after["routes"][name, method, path]:
            return f"请保留范围外接口 {name} ({method} {path}) 的原有签名、请求参数绑定和响应类型。"
    return ""


class ApiBaselineError(ValueError):
    """已有源码无法建立保护基线，重试执行器不能解决。"""


def verification_task(task: dict, workspace: str, service_path: str, results: list[dict],
                      recovery: dict[str, str]) -> dict:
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
    except (OSError, ValueError) as exc:
        raise ApiBaselineError(f"无法安全读取 {path}，请核对文件状态和编码后重试。") from exc
    try:
        before = api_surface(path, source, other_endpoints(task), service_path)
    except TypeScriptAstError as exc:
        # 只接受本次 Build 中同一任务或其直接修复来源的排他创建回执。add 声明本身不证明归属。
        owner = task.get("repairs", {}).get("task_id") or task["id"]
        latest = next((r for r in reversed(results) if r.get("task_id") == owner), {})
        digest = sha256(source.encode("utf-8")).hexdigest()
        if latest.get("status") == "failed" and latest.get("api_creation") == {"path": virtual, "sha256": digest}:
            recovery[task["id"]] = digest
            return task
        raise ApiBaselineError(f"{path} 存在语法错误，无法确认已有接口。请先修复该文件后重试。") from exc
    checks = [
        {**check, "expected": {**check["expected"], "preserve_api": before}}
        if check.get("kind") == "frontend.api_contract" else check
        for check in task.get("business_acceptance_checks", [])
    ]
    return {**task, "business_acceptance_checks": checks}

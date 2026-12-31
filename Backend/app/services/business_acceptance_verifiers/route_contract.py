"""Build 接口路由的必检范围和正式契约核对。"""

from pathlib import Path, PurePosixPath


ROUTE_CHECKS = {
    "frontend.api_module": "frontend.api_contract",
    "backend.endpoint_controller": "backend.endpoint_contract",
}


def blocks_business_acceptance(item: dict) -> bool:
    """区分已证实的接口错误和前端 AST 不能判定的结果，保留原始检查证据。"""
    if item.get("verification_source") != "typescript_ast":
        return True
    if item.get("kind") != "frontend.api_contract":
        return False
    facts = item.get("facts") or {}
    # 只放行明确标记的静态分析局限，不能把契约、文件或检查器异常降级。
    if item.get("status") == "blocked" and facts.get("reason_code") == "verifier_unsupported_syntax":
        return False
    return facts.get("routes_verified") is not True


def required_route_checks(task: dict) -> set[str]:
    """同时识别交付物和继承检查，缺失检查的接口任务仍必须进入验收。"""
    required = {
        ROUTE_CHECKS[item["kind"]] for item in task.get("deliverables") or []
        if isinstance(item, dict) and item.get("kind") in ROUTE_CHECKS
    }
    return required | {
        item["kind"] for item in task.get("business_acceptance_checks") or []
        if isinstance(item, dict) and item.get("kind") in ROUTE_CHECKS.values()
    }


def route_contract_error(check: dict, contracts: list[dict], sources: set[tuple[str, str]]) -> str:
    """确认检查项与已校验哈希的正式接口一一对应，避免空预期或改写路径绕过检查。"""
    routes = {
        (contract["id"], endpoint["id"]): (endpoint.get("method"), endpoint.get("path"))
        for contract in contracts if contract.get("id")
        for endpoint in contract.get("endpoints") or []
        if isinstance(endpoint, dict) and endpoint.get("id")
    }
    expected = check["expected"]
    groups = [expected.get("endpoints")]
    if check["kind"] == "frontend.api_contract":
        groups.append(expected.get("required_endpoints"))
    for endpoints in groups:
        if not isinstance(endpoints, list) or not endpoints:
            return "缺少必检接口的方法和路径。"
        seen = set()
        for endpoint in endpoints:
            if not isinstance(endpoint, dict):
                return "必检接口格式无效。"
            key = (endpoint.get("api_contract_id"), endpoint.get("endpoint_id"))
            method, path = routes.get(key, (None, None))
            if (not method or not path or str(method).upper() != endpoint.get("method")
                    or path != endpoint.get("path")):
                return f"接口 {key[1]} 的方法或路径与当前正式契约不一致。"
            seen.add(key)
        if seen != sources:
            return "必检接口范围与正式契约来源不一致。"
    return ""


def controller_context_path(workspace_root: str | Path, files: dict[str, str]) -> str:
    """按验收文件的工程根目录复用 Java 生成阶段读取的 Servlet 前缀。"""
    from app.agents.data_source.workspace_context import backend_servlet_context_path

    roots = {PurePosixPath(path).parts[0] for path in files if path.endswith(".java")}
    if len(roots) != 1:
        raise ValueError("无法确定 Controller 所属的后端工程目录。")
    return backend_servlet_context_path(str(workspace_root), roots.pop())

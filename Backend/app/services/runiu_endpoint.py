"""从正式来源快照识别模板提供的孺牛能力。"""

from pathlib import Path

from app.services.spring_servlet_config import RUNIU_CONTEXT_PATH


RUNIU_API_BASE_PATH = RUNIU_CONTEXT_PATH + "/runiu"
RUNIU_FAILURE_CODE = "FAILRUNIU"
RUNIU_SUCCESS_CODE = "SUC0000"
RUNIU_RESPONSE_JAVA_TYPE = "com.cmbchina.backend.runiu.application.dto.RuNiuResponse"


def require_runiu_response_template(workspace: str | Path) -> None:
    """在进入代码生成前检查已物化的孺牛响应类，缺失时明确阻断。"""
    root = Path(workspace).resolve()
    relative = Path("backend/src/main/java", *RUNIU_RESPONSE_JAVA_TYPE.split(".")).with_suffix(".java")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(
            f"当前工程的孺牛模板缺少 {relative.as_posix()}。"
            "请使用包含 RuNiuResponse 的模板发布版本，或从该版本同步孺牛模板文件后再继续开发。"
        )


def runiu_response_envelope() -> dict:
    """定义 Controller 两种调用结果在 HTTP 层的精确响应。"""
    return {
        "success": {"returnCode": RUNIU_SUCCESS_CODE, "errorMsg": "发起孺牛成功", "body": None},
        "failure": {"returnCode": RUNIU_FAILURE_CODE, "errorMsg": "发起孺牛失败", "body": None},
    }


def is_runiu_launch_contract(endpoint: dict) -> bool:
    """用孺牛路径、方法和专用错误码识别空业务体契约。"""
    return (
        endpoint.get("method") == "POST"
        and str(endpoint.get("path") or "").startswith(RUNIU_API_BASE_PATH + "/")
        and endpoint.get("error_codes") == [RUNIU_FAILURE_CODE]
    )


def is_runiu_snapshot(snapshot) -> bool:
    """孺牛与外部接口共用映射协议，正式快照的关联 Key 区分实现方式。"""
    return snapshot.get("sourceType") == "external_api" and bool(
        (snapshot.get("details") or {}).get("runiuRelatedKey")
    )


def runiu_snapshot(design):
    """按已确认的完整来源身份定位当前 Endpoint 所选的孺牛流程。"""
    binding = design.get("sourceBinding") or {}
    if binding.get("sourceType") != "external_api":
        return None
    for snapshot in design.get("sourceSnapshots", ()):
        details = snapshot.get("details") or {}
        operation = details.get("operation") or {}
        if (is_runiu_snapshot(snapshot)
                and snapshot.get("sourceId") == binding.get("sourceId")
                and details.get("directoryId") == binding.get("directoryId")
                and operation.get("id") == binding.get("operationId")):
            return snapshot
    return None


def runiu_request(design, snapshot) -> dict:
    """按正式请求字段顺序投影一一映射，仅向 Business 传入模板构造所需事实。"""
    details = snapshot["details"]
    binding = design["sourceBinding"]
    targets = [field["path"] for field in details.get("fields", ()) if field["section"] == "request_body"]
    configured = {}
    used = set()
    for item in design.get("externalApiBindings", ()):
        target, right = item["externalField"], item["right"]
        field = right.get("endpointField") or {}
        key = target["path"]
        request = f"{field.get('location')}.{field.get('path')}"
        if (any(target.get(name) != binding[name] for name in ("sourceType", "sourceId", "directoryId", "operationId"))
                or target["section"] != "request_body" or key not in targets or key in configured
                or right.get("kind") != "endpoint" or field.get("side") != "request" or request in used):
            raise ValueError("孺牛正式映射必须将每个请求字段绑定到不同的应用入参。")
        configured[key] = request
        used.add(request)
    if not targets or set(targets) != configured.keys():
        raise ValueError("孺牛正式映射缺少已配置的请求字段，无法创建流程工单。")
    return {"relatedKey": details["runiuRelatedKey"],
            "fields": [{"key": key, "request": configured[key]} for key in targets]}

"""从正式来源快照识别模板提供的孺牛能力。"""


def runiu_result_schema() -> dict:
    """定义应用接口向调用方返回的孺牛结果。"""
    return {
        "type": "object", "required": ["success", "message"],
        "properties": {
            "success": {"type": "boolean", "description": "是否发起孺牛成功"},
            "message": {"type": "string", "description": "成功时为发起孺牛成功，失败时为发起孺牛失败"},
        },
    }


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

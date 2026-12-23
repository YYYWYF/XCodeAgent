"""在数据源锁内重新检查目标并一次追加外部接口。"""

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.services.data_sources import (
    DATA_SOURCE_LOCK, MAX_OPERATIONS, ApiOperation, DataSourceError,
    DataSourceCatalogPublic, _read_catalog, mutate_catalog,
)


class ExternalImport(BaseModel):
    """仅接受确认后的接口定义，禁止提交域配置或原始文件。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    workspace_root: str = Field(alias="workspaceRoot", min_length=1, max_length=4096)
    source_id: str = Field(alias="sourceId", min_length=1, max_length=128)
    directory_id: str = Field(alias="directoryId", min_length=1, max_length=128)
    base_url: str = Field(alias="baseUrl", min_length=1, max_length=2048)
    operations: list[ApiOperation] = Field(min_length=1, max_length=MAX_OPERATIONS)


def _identity(method: str, path: str) -> tuple[str, str]:
    """忽略占位符名称，保持路径大小写和末尾斜杠。"""
    return method, re.sub(r"\{[^/{}]+\}", "{}", path)


def import_operations(request: ExternalImport) -> DataSourceCatalogPublic:
    """基于最新目录检查跨目录重复、容量和地址，复用现有整批写入。"""
    with DATA_SOURCE_LOCK:
        sources = _read_catalog(request.workspace_root)
        source = next((s for s in sources if s["id"] == request.source_id), None)
        if not source or source["type"] != "external_api" or source.get("runiuRelatedKey"):
            raise DataSourceError("目标接口域不存在或不允许导入。")
        url = urlsplit(request.base_url)
        if (source["baseUrl"] != request.base_url or url.scheme not in {"http", "https"}
                or not url.hostname or url.username is not None or url.query or url.fragment):
            raise DataSourceError("域地址无效或已改变，请重新选择接口域。")
        directories = source["directories"]
        target = next((d for d in directories if d["id"] == request.directory_id and d["name"] == "默认目录"), None)
        if not target:
            raise DataSourceError("目标默认目录已变更，请重新选择接口域。")
        existing = [op for d in directories for op in d["operations"]]
        if len(existing) + len(request.operations) > MAX_OPERATIONS:
            raise DataSourceError(f"当前域最多还能导入 {MAX_OPERATIONS - len(existing)} 条接口。")
        keys = {_identity(op["method"], op["path"]) for op in existing}
        ids = {op["id"] for op in existing}
        for op in request.operations:
            key = _identity(op.method, op.path)
            if key in keys or op.id in ids:
                raise DataSourceError(f"{op.method} {op.path} 已存在或重复，请刷新预览。")
            if (not op.id or not re.fullmatch(r"[a-zA-Z0-9_-]+", op.id) or not op.name.strip()
                    or not op.path.startswith("/") or op.path.startswith("//")
                    or re.search(r"[?#\\\s]|(?:^|/)(?:\.|%2[eE]){1,2}(?:/|$)", op.path)):
                raise DataSourceError("接口标识、名称或相对路径无效。")
            keys.add(key)
            ids.add(op.id)
            target["operations"].append(op.model_dump(by_alias=True, exclude_none=True))
        return mutate_catalog(request.workspace_root, action="update", source=source, source_id=request.source_id)

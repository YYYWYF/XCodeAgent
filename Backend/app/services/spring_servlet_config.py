"""读取 Spring Servlet 上下文并在孺牛模板基线中补齐默认前缀。"""

from pathlib import Path

import yaml
from yaml.events import DocumentEndEvent

from app.services.template_reconcile.yaml_config_merge import merge_capability_yaml

RUNIU_CONTEXT_PATH = "/api"
APPLICATION_YAML = Path("src/main/resources/application.yml")


def servlet_context_path(content: str, *, require_consistent: bool = False) -> str | None:
    """读取 Spring 支持的嵌套、点分隔及驼峰配置，保留显式空路径。"""
    matches = []
    for document in yaml.safe_load_all(content):
        node = document or {}
        for parent in ("server", "servlet"):
            if not isinstance(node, dict):
                break
            prefix = "server.servlet" if parent == "server" else "servlet"
            matches.extend(node[f"{prefix}.{key}"] for key in ("context-path", "contextPath")
                           if f"{prefix}.{key}" in node)
            node = node.get(parent)
        if isinstance(node, dict):
            matches.extend(node[key] for key in ("context-path", "contextPath") if key in node)
    if not matches:
        return None
    paths = []
    for value in matches:
        path = "" if value is None else value
        if not isinstance(path, str) or (path and not path.startswith("/")) or "${" in path:
            raise ValueError("application.yml 的 Servlet context path 必须是确定的路径。")
        paths.append(path.rstrip("/"))
    if require_consistent and len(set(paths)) != 1:
        raise ValueError("application.yml 的 Servlet context path 在不同配置中不一致。")
    return paths[-1]


def ensure_runiu_servlet_context(backend: Path) -> None:
    """在隔离的模板目录补入 /api，保留已有匹配配置和其他 YAML 内容。"""
    path = backend / APPLICATION_YAML
    original = path.read_bytes() if path.is_file() else b""
    content = original.decode("utf-8-sig")
    configured = servlet_context_path(content, require_consistent=True)
    if configured == RUNIU_CONTEXT_PATH:
        return
    if configured is not None:
        raise ValueError("孺牛模板的 application.yml 已设置其他 Servlet context path，请将其配置为 /api。")
    fragment = f"server:\n  servlet:\n    context-path: {RUNIU_CONTEXT_PATH}\n"
    end = next((event.start_mark.index for event in yaml.parse(content) if isinstance(event, DocumentEndEvent)), len(content))
    first, rest = content[:end], content[end:]
    if yaml.safe_load(first) is None:
        newline = "\r\n" if "\r\n" in content else "\n"
        separator = newline if first and not first.endswith("\n") else ""
        first = first + separator + fragment.replace("\n", newline)
    else:
        first = merge_capability_yaml(first, fragment)
    updated = first + rest
    if servlet_context_path(updated, require_consistent=True) != RUNIU_CONTEXT_PATH:
        raise ValueError("application.yml 的 Servlet context path 写入校验失败。")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(updated.encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"))

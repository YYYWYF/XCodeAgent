"""在开发阶段清理本轮已删除页面的代码、路由与设计稿。

**为什么需要它**：删除一个页面只改变了计划层面的目录，基线里那份已生成的页面代码
和设计稿并不会自己消失。而这些产物又恰好都"本轮没有变更"，在开发入口被禁用后，
用户没有任何路径能把它们清理掉 —— 需求上是删除，产物却永久残留。

本模块把删除做成一个**确定性的本地操作**：
- 目标文件由 pageId 确定推出（`frontend/src/pages/<PageKey>/`、路由条目、
  `.devagentstudio/ui-design/pages/<PageKey>/`），不需要调用模型；
- 先在只读预演里返回"将要删什么"，用户确认后才真正执行；
- 只清理能确认归属的内容。其余页面的引用交给批次预演判定，忽略注释。
"""

from __future__ import annotations

import re
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.development_change_snapshot import read_change_snapshot
from app.services.development_deletion import checked_path
from tree_sitter_language_pack import get_parser
from app.services.page_identity import page_id_to_page_key as page_directory_name
from app.services.ui_design_carryover import read_ui_design_carryover

# 页面路由的唯一配置来源（与前端 `utils/pageIdentity.ts` 的约定一致）。
ROUTES_FILE_RELATIVE = Path("frontend/src/constants/routes.tsx")
PAGES_DIR_RELATIVE = Path("frontend/src/pages")
UI_DESIGN_DIR_RELATIVE = Path(WORKSPACE_ARTIFACT_DIR / "ui-design/pages")


@dataclass
class DeletionPreview:
    """描述一次页面删除将影响哪些文件，供确认界面展示。"""

    page_id: str
    page_label: str
    directories: list[str] = field(default_factory=list)
    route_entries: list[str] = field(default_factory=list)
    referenced_by: list[str] = field(default_factory=list)
    edits: dict[Path, str | None] = field(default_factory=dict, repr=False)

    @property
    def removable(self) -> bool:
        """至少命中一个可删除目标时才允许执行，避免空操作被当成成功。"""

        return bool(self.directories or self.route_entries)

    def to_payload(self) -> dict[str, Any]:
        """转换为 AG-UI 状态的 camelCase 载荷。"""

        return {
            "pageId": self.page_id,
            "pageLabel": self.page_label,
            "directories": list(self.directories),
            "routeEntries": list(self.route_entries),
            "referencedBy": list(self.referenced_by),
            "removable": self.removable,
        }


def deleted_page_targets(workspace: str | Path) -> dict[str, str]:
    """从本轮变更快照取已删除页面（pageId → 名称）。

    名称来自 ProductPlan，缺失时退回 pageId，仅用于让确认界面可读。
    """

    snapshot = read_change_snapshot(workspace) or {}
    deleted = {
        str(page_id): "deleted"
        for page_id, status in (snapshot.get("pages") or {}).items()
        if status == "deleted"
    }
    if not deleted:
        return {}
    labels: dict[str, str] = {}
    from app.workspace.plan_documents import load_project_plan_json

    product_path = Path(workspace).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "specs/product.json"
    if product_path.is_file():
        try:
            product = load_project_plan_json(product_path)
        except (OSError, ValueError):
            product = {}
        for page in product.get("pages") or []:
            if isinstance(page, dict) and str(page.get("pageId") or "") in deleted:
                labels[str(page["pageId"])] = str(page.get("name") or page["pageId"])
    return {page_id: labels.get(page_id, page_id) for page_id in sorted(deleted)}


def _route_changes(content: str, page_id: str) -> tuple[str, list[str], set[str]]:
    """按模板的层级路由解析实际 URL，只移除唯一的目标叶节点。"""
    source = content.encode("utf-8")
    tree = get_parser("tsx").parse(source).root_node
    if tree.has_error:
        raise ValueError("路由文件无法解析，已停止删除。")
    variables = {}
    for statement in tree.named_children:
        declaration = statement.child_by_field_name("declaration") or statement
        for item in declaration.named_children:
            name = item.child_by_field_name("name")
            if name:
                variables[name.text] = item.child_by_field_name("value")
    routes = variables.get(b"PAGE_ROUTES")
    base = variables.get(b"PAGE_ROUTE")
    if not routes or routes.type != "array" or (base and base.type != "string"):
        raise ValueError("无法确认页面路由范围，请先核对路由配置。")
    prefix = base.text[1:-1].decode().strip("/") if base else "page"
    spans = []
    urls = set()

    def walk(items, parent: str) -> None:
        """只接受静态路由树，动态拼接、重复身份和目录节点均需人工核对。"""
        for route in items.named_children:
            if route.type == "comment":
                continue
            fields = {pair.child_by_field_name("key").text.strip(b"'\""): pair.child_by_field_name("value")
                      for pair in route.named_children if pair.type == "pair"}
            path, children = fields.get(b"path"), fields.get(b"children")
            if (not path or path.type != "string" or (children and children.type != "array")
                    or any(item.type == "spread_element" for item in route.named_children)):
                raise ValueError("存在无法确定归属的页面路由，请先核对。")
            key = path.text[1:-1].decode()
            url = parent + "/" + key.replace("_", "-")
            if key == page_id:
                if children or spans:
                    raise ValueError("页面标识重复或指向菜单目录，已停止删除。")
                comma = route.next_sibling
                end = comma.end_byte if comma and comma.type == "," else route.end_byte
                spans.append((route.start_byte, end))
                urls.add(url)
            elif children:
                walk(children, url)

    walk(routes, "/" + prefix if prefix else "")
    entries = [" ".join(source[start:end].decode().split()) for start, end in spans]
    for start, end in spans:
        source = source[:start] + source[end:]
    return source.decode(), entries, urls


def _page_locations(root: Path, page_id: str) -> tuple[str, set[str]]:
    """从正式页面和设计稿清单取得自定义路径、碰撞消歧后的目录名，并保护其它页面。"""
    from app.workspace.prd_documents import PRODUCT, read_prd
    base = root / WORKSPACE_ARTIFACT_DIR
    # 首轮规划发布前也会预演以判断是否有实际文件需要清理。
    pages = read_prd(base).plan["pages"] if (base / PRODUCT).is_file() else []
    key = page_directory_name(page_id)
    manifest = checked_path(root, base / "specs/ui-designs.json")
    designs = read_ui_design_carryover(root)
    if manifest.is_file():
        for page in json.loads(manifest.read_bytes()).get("pages", []):
            if page.get("page_key"):
                designs[page["pageId"]] = {"pageKey": page["page_key"]}
    design = designs.get(page_id, {}).get("pageKey", key)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", design):
        raise ValueError("设计稿目录标识无效。")
    others = {page["pageId"] for page in pages} | set(deleted_page_targets(root))
    others.discard(page_id)
    if (any(page_directory_name(other).casefold() == key.casefold() for other in others)
            or any(str(designs.get(other, {}).get("pageKey") or page_directory_name(other)).casefold() == design.casefold()
                   for other in (others | set(designs)) - {page_id})):
        raise ValueError("其它页面共用此目录，无法确认独占归属。")
    return design, {p["path"] for p in pages if p["pageId"] == page_id and p.get("path")}


def preview_page_deletion(workspace: str | Path, page_id: str, *, routes: str | None = None) -> DeletionPreview:
    """只读预演：列出该页面会被删除的目录与路由条目，不做任何修改。"""

    root = Path(workspace).expanduser().resolve()
    directory_name = page_directory_name(page_id)
    preview = DeletionPreview(
        page_id=page_id,
        page_label=deleted_page_targets(root).get(page_id, page_id),
    )
    design, urls = _page_locations(root, page_id)
    for relative in (PAGES_DIR_RELATIVE / directory_name, UI_DESIGN_DIR_RELATIVE / design):
        if checked_path(root, root / relative).is_dir():
            preview.directories.append(relative.as_posix())
    routes_path = checked_path(root, root / ROUTES_FILE_RELATIVE)
    if routes_path.is_file():
        content = routes if routes is not None else routes_path.read_bytes().decode("utf-8")
        remaining, preview.route_entries, actual = _route_changes(content, page_id)
        urls.update(actual)
        if preview.route_entries:
            preview.edits[routes_path] = remaining
        routes = remaining
    urls.add("/page/" + page_id.replace("_", "-"))
    preview.referenced_by = _referencing_files(root, page_id, directory_name, urls, routes)
    return preview


def _referencing_files(root: Path, page_id: str, directory_name: str, urls: set[str], routes: str | None) -> list[str]:
    """在预演后的源码中扫描菜单、导入和实际跳转，不修改其它页面。"""
    frontend = checked_path(root, root / "frontend/src")
    own_page = root / PAGES_DIR_RELATIVE / directory_name
    paths = "|".join(re.escape(url) for url in urls if url != "/")
    pattern = re.compile(
        rf"\b(?:{re.escape(page_id)}|{re.escape(directory_name)})\b|"
        rf"(?:{paths})(?![\w-])"
    )
    found = []
    for path in sorted(frontend.rglob("*")):
        if path.suffix.lower() not in {".tsx", ".ts", ".js", ".jsx", ".json"} or path.is_relative_to(own_page):
            continue
        content = checked_path(root, path).read_bytes().decode("utf-8")
        if path == root / ROUTES_FILE_RELATIVE and routes is not None:
            content = routes
        if not pattern.search(content):
            continue
        # 忽略纯注释，保留菜单、常量、组件导入和带查询参数的真实跳转。
        source = content.encode("utf-8")
        tree = get_parser("tsx").parse(source).root_node
        stack = [tree]
        while stack:
            node = stack.pop()
            if node.type == "comment":
                continue
            if not node.named_child_count and pattern.search(source[node.start_byte:node.end_byte].decode("utf-8")):
                found.append(path.relative_to(root).as_posix())
                break
            stack.extend(node.named_children)
    return found

"""产品原文和唯一校验索引的联合保存、回读及确认。"""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import uuid4

from app.workspace.legacy_planning import SPEC, PLAN, legacy_product, read_product_pair
from app.services.prd_parser import parse_prd
from app.services.prd_projection import project_prd

LOCK = RLock()
PRD = "specs/product.md"
PRODUCT = "specs/product.json"
REJECTED_PRD = "specs/product.rejected.md"
PENDING = "pending_user_confirmation"


@dataclass
class PrdBundle:
    """工作流消费内存视图，文件只保留原稿、索引和必要的绑定信息。"""

    text: str
    index: dict
    spec: dict
    plan: dict
    legacy: bool = False

    def fields(self, root: Path) -> dict:
        """两个节点引用同一份用户可编辑的正文。"""
        if self.legacy:
            return {"requirement_spec": self.spec, "product_plan": self.plan,
                    "requirement_spec_path": "", "product_plan_path": "",
                    "requirement_spec_json_path": str(root / SPEC), "product_plan_json_path": str(root / PLAN)}
        return {"requirement_spec": self.spec, "product_plan": self.plan,
                "requirement_spec_path": str(root / PRD), "product_plan_path": str(root / PRD),
                "requirement_spec_json_path": str(root / PRODUCT),
                "product_plan_json_path": str(root / PRODUCT)}

    def files(self, root: Path) -> dict[Path, bytes]:
        """固定 UTF-8，保留原稿换行，不让系统自动转换回车。"""
        return {
            root / PRD: self.text.encode("utf-8"),
            root / PRODUCT: (json.dumps(self.index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        }


def compile_prd(text: str, *, app_name: str = "未命名应用", confirmed: bool = False, menus: dict | None = None,
                generated_at: str = "", deleted: list | None = None, runiu_enabled: bool = False,
                routes: dict | None = None) -> PrdBundle:
    """从源文档生成同版索引和视图，绝不从旧 JSON 补写缺失条件。"""
    doc = parse_prd(text)
    meta = {"confirmation_status": "confirmed" if confirmed else PENDING,
            "generated_at": generated_at or datetime.now(UTC).isoformat(),
            "sourceSha256": sha256(text.encode("utf-8")).hexdigest()}
    if menus:
        meta["menus"] = menus
        prefix = menus.get("route_root_path", "").rstrip("/")
        for page in doc.requirements["pages"]:
            if prefix and not page["path"].startswith(prefix + "/") and page["path"] != prefix:
                page["path"] = prefix + page["path"]
    if routes is not None:
        if not isinstance(routes, dict) or any(not isinstance(path, str) or not path.startswith("/")
                or path.startswith("//") for path in routes.values()):
            raise ValueError("原有页面路由无效。")
        # 旧应用路由未必由页面 ID 派生。只保留仍存在且不同于默认值的原路由。
        retained = {}
        for page in doc.requirements["pages"]:
            pid = page["pageId"]
            if pid in routes and routes[pid] != page["path"]:
                page["path"] = retained[pid] = routes[pid]
        if retained:
            meta["retainedRoutes"] = retained
    if deleted:
        meta["deletedPages"] = deleted
    spec, plan = project_prd(doc, meta, app_name=app_name, runiu_enabled=runiu_enabled)
    # 每页只保存一次，路由、原文位置、操作和覆盖关系不能串页。
    pages = []
    for route, page in zip(doc.requirements["pages"], doc.product["pages"], strict=True):
        if route["pageId"] != page["pageId"]:
            raise ValueError("需求与产品页面标识不一致。")
        pages.append({**route, **page})
    index = {**doc.requirements, **doc.product, "pages": pages, **meta}
    return PrdBundle(text, index, spec, plan)


def validate_prd_paths(root: Path) -> None:
    """原文和索引应位于同一个工作区，拒绝目录链接将读写引到其他应用。"""
    base = root.parent if root.name == "drafts" else root
    workspace = base.parent.resolve()
    for name in (PRD, PRODUCT, REJECTED_PRD):
        path = root / name
        if path.resolve() != workspace / path.relative_to(base.parent):
            raise ValueError(f"需求文档路径不属于当前工作区的固定位置：{name}")


def _prd_config(root: Path) -> tuple[str, dict, bool]:
    """生成与回读统一取应用名、菜单和孺牛开关。"""
    path = (root.parent if root.name == "drafts" else root) / "application.json"
    config = json.loads(path.read_bytes()) if path.is_file() else {}
    if not isinstance(config, dict) or not isinstance(config.get("menus") or {}, dict):
        raise ValueError("应用菜单配置格式错误。")
    name = config.get("appName") or "未命名应用"
    if not isinstance(name, str):
        raise ValueError("应用名称配置格式错误。")
    runiu = config.get("runiu")
    auth = config.get("auth")
    runiu_enabled = (isinstance(runiu, dict) and runiu.get("enabled") is True
                     and isinstance(auth, dict) and auth.get("enable") is True)
    return name.strip() or "未命名应用", config.get("menus") or {}, runiu_enabled


def prepare_prd(root: Path, text: str, *, confirmed: bool = False, generated_at: str = "") -> PrdBundle:
    """名称和菜单来自应用配置，删除记录仅以已确认页面为基线。"""
    validate_prd_paths(root)
    app_name, menu, runiu_enabled = _prd_config(root)
    menus = {"menu_enabled": bool(menu.get("enable"))}
    prefix = str(menu.get("rootPath") or "/").strip().rstrip("/")
    if prefix:
        menus["route_root_path"] = prefix
    previous = read_prd(root) if (root / PRODUCT).is_file() or legacy_product(root) else None
    routes = previous.index.get("retainedRoutes") if previous else None
    if previous and previous.legacy:
        routes = {p["pageId"]: p["path"] for p in previous.plan["pages"] if p.get("_change_status") != "deleted"}
    candidate = compile_prd(text, app_name=app_name, confirmed=confirmed, menus=menus,
                            generated_at=generated_at, runiu_enabled=runiu_enabled, routes=routes)
    if previous:
        baseline = previous.spec
        ids = {p["pageId"] for p in candidate.spec["pages"]}
        deleted = [p for p in baseline["pages"] if p["pageId"] not in ids and p.get("_change_status") != "deleted"]
        if deleted and previous.legacy:
            # 同名页面被模型换了标识时，继续确认会误删旧页面并丢失原路由和设计绑定。
            added_names = {p["name"] for p in candidate.plan["pages"] if p["pageId"] not in routes}
            for page in deleted:
                if page.get("name") in added_names:
                    raise ValueError(f"旧页面「{page['name']}」需要沿用原有 ID {page['pageId']}，请重新生成。")
        if deleted:
            candidate = compile_prd(text, app_name=app_name, confirmed=confirmed, menus=menus,
                                    deleted=deleted, generated_at=generated_at, runiu_enabled=runiu_enabled, routes=routes)
    return candidate


def read_prd(root: Path, *, max_file_bytes: int | None = None) -> PrdBundle:
    """核对原文摘要和确认信息，按原文重新生成索引和视图。"""
    with LOCK:
        validate_prd_paths(root)
        if legacy_product(root):
            return read_product_pair(root, max_file_bytes)
        if max_file_bytes is not None and any((root / name).stat().st_size > max_file_bytes for name in (PRD, PRODUCT)):
            raise ValueError("产品文档过大，无法完整读取。")
        text = (root / PRD).read_bytes().decode("utf-8")
        req = json.loads((root / PRODUCT).read_bytes())
        if not isinstance(req, dict) or not isinstance(req.get("sourceSha256"), str) or len(req["sourceSha256"]) != 64:
            raise ValueError("产品索引格式无效，请重新生成需求文档。")
        if not isinstance(req.get("generated_at"), str) or not req["generated_at"]:
            raise ValueError("需求索引缺少生成时间，请重新生成需求文档。")
        draft = root.name == "drafts"
        if req.get("confirmation_status") != (PENDING if draft else "confirmed"):
            raise ValueError("需求文档状态与文件位置不一致。")
        if draft and "legacyBaseSha256" in req:
            if not legacy_product(root.parent) or read_prd(root.parent).index["sourceSha256"] != req["legacyBaseSha256"]:
                raise ValueError("旧版需求或产品规划已变化，请重新生成草稿。")
        actual = sha256(text.encode("utf-8")).hexdigest()
        if actual != req.get("sourceSha256"):
            if draft:
                # 外部编辑只用来重新审阅，确认节点需先重新派生并返回确认卡。
                return prepare_prd(root.parent, text)
            raise ValueError("正式需求原文与确认版不一致，请重新审阅。")
        menus = req.get("menus", {})
        deleted = req.get("deletedPages", [])
        if (not isinstance(menus, dict) or set(menus) - {"menu_enabled", "route_root_path"}
                or not isinstance(menus.get("menu_enabled", False), bool)
                or not isinstance(menus.get("route_root_path", ""), str)):
            raise ValueError("需求索引的菜单配置无效。")
        if not isinstance(deleted, list) or not all(
            isinstance(page, dict) and isinstance(page.get("pageId"), str) and page["pageId"]
            for page in deleted
        ):
            raise ValueError("需求索引的删除记录无效。")
        app_name, _, runiu_enabled = _prd_config(root)
        bundle = compile_prd(text, app_name=app_name, confirmed=not draft, generated_at=req["generated_at"],
                             menus=req.get("menus"), deleted=req.get("deletedPages"), runiu_enabled=runiu_enabled,
                             routes=req.get("retainedRoutes"))
        ids = [page["pageId"] for page in bundle.spec["pages"]]
        if len(set(ids)) != len(ids):
            raise ValueError("页面或删除记录重复。")
        return bundle


def read_prd_index(path: Path) -> PrdBundle:
    """只从指定的产品索引和同目录原文恢复两份内存视图。"""
    if path != path.parent.parent / PRODUCT and not (
        path in {path.parent.parent / SPEC, path.parent.parent / PLAN} and legacy_product(path.parent.parent)
    ):
        raise ValueError("请指定 specs/product.json。")
    return read_prd(path.parent.parent)


def require_saved_prd_view(root: Path, key: str, value: dict, *, markdown: str | None = None) -> dict:
    """单个视图只能引用联合保存的同版文件，不能独立发布或覆盖产品文档。"""
    with LOCK:
        validate_prd_paths(root)
        if not (root / PRD).is_file() or not (root / PRODUCT).is_file():
            raise ValueError("缺少联合保存的产品文档，不能单独写入需求或产品规划。")
        current = read_prd(root)
        fields = current.fields(root)
        if value != fields[key] or (markdown is not None and markdown != current.text):
            raise ValueError("不能单独写入需求或产品规划，请修改 product.md 并联合确认。")
        return fields


def _replace(path: Path, data: bytes) -> None:
    """使用同目录临时文件并在关闭文件句柄后替换，兼容 Windows。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def retain_rejected_prd(root: Path, text: str) -> Path:
    """失败原文单独存放，不能被下次审阅误判成有效草稿。"""
    path = root / "drafts" / REJECTED_PRD
    with LOCK:
        validate_prd_paths(root / "drafts")
        _replace(path, text.encode("utf-8"))
    return path


def read_rejected_prd(root: Path, started: datetime, ended: datetime) -> str:
    """只读取失败运行期间写入的原稿，避免把其他会话的文件或新编辑当成修复输入。"""
    draft = root / "drafts"
    path = draft / REJECTED_PRD
    changed = "本次失败的需求原稿已变化或不存在，请重新提交需求。"
    with LOCK:
        validate_prd_paths(draft)
        validate_prd_paths(root)
        if not path.is_file():
            raise ValueError(changed)
        before = path.stat()
        if not started.timestamp() <= before.st_mtime <= ended.timestamp():
            raise ValueError(changed)
        for document in (root / PRD, draft / PRD):
            if document.is_file() and document.stat().st_mtime > started.timestamp():
                raise ValueError("需求文档已更新，不能用上次失败的原稿覆盖。")
        with path.open("rb") as stream:
            # Windows 的路径和句柄时间字段含义可能不同，跨接口只核对文件身份。
            if not before.st_ino or not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError(changed)
            data = stream.read()
        after = path.stat()
        if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns or len(data) != before.st_size or len(data) != after.st_size):
            raise ValueError(changed)
        return data.decode("utf-8")


def persist_prd(root: Path, bundle: PrdBundle, *, promote: bool = False,
                expected_source: str = "") -> dict:
    """提交前比对编辑版本。任一步失败均恢复整组文件和草稿。"""
    draft = root / "drafts"
    target = root if promote else draft
    files = bundle.files(target)
    with LOCK:
        validate_prd_paths(draft)
        if promote:
            validate_prd_paths(root)
        if promote != (bundle.spec["confirmation_status"] == "confirmed"):
            raise ValueError("需求文档确认状态不匹配。")
        if expected_source and sha256((draft / PRD).read_bytes()).hexdigest() != expected_source:
            raise ValueError("需求草稿已更新，请重新审阅后再操作。")
        if not promote and legacy_product(root):
            index = {**bundle.index, "legacyBaseSha256": read_prd(root).index["sourceSha256"]}
            files[target / PRODUCT] = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        cleanup = list(bundle.files(draft)) if promote else []
        originals = {p: p.read_bytes() if p.is_file() else None for p in [*files, *cleanup]}
        changed = []
        try:
            for path, data in files.items():
                _replace(path, data)
                changed.append(path)
            saved = read_prd(target)
            if saved != bundle:
                raise ValueError("需求文档联合回读校验失败。")
            for path in cleanup:
                path.unlink(missing_ok=True)
                changed.append(path)
        except Exception:
            for path in reversed(changed):
                if originals[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    _replace(path, originals[path])
            raise
        return saved.fields(target)

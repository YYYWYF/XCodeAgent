"""旧版 JSON 的只读入口。已出现新版索引的产物始终走原校验。"""

from hashlib import sha256
import json
from pathlib import Path

from app.branding import WORKSPACE_ARTIFACT_DIR

SPEC = "specs/requirement-spec.json"
PLAN = "plans/product-plan.json"


def legacy_product(root: Path) -> bool:
    """只在没有新版原文或索引时选择旧文件，残缺新版不能回退。"""
    return (root.name == str(WORKSPACE_ARTIFACT_DIR)
            and not any((root / name).exists() or (root / name).is_symlink()
                        for name in ("specs/product.json", "specs/product.md"))
            and all((root / name).is_file() for name in (SPEC, PLAN)))


def product_path(root: Path, key: str = "product_plan") -> Path:
    """让存在性检查、依赖摘要和读取使用同一份正式文件。"""
    if legacy_product(root):
        return root / (SPEC if key == "requirement_spec" else PLAN)
    return root / "specs/product.json"


def product_sources(root: Path) -> tuple[Path, Path]:
    """返回需求与产品联合审阅时必须跟踪的两个文件。"""
    return (root / SPEC, root / PLAN) if legacy_product(root) else (root / "specs/product.json", root / "specs/product.md")


def _records(value: object, key: str) -> bool:
    """目录必须具有唯一的非空标识。"""
    return (isinstance(value, list) and all(isinstance(row, dict) and isinstance(row.get(key), str)
            and row[key].strip() for row in value) and len({row[key] for row in value}) == len(value))


def read_product_pair(root: Path, limit: int | None):
    """保留原确认内容及其摘要，页面验收信息仅投影到内存，不能回写旧文件。"""
    from app.workspace.prd_documents import PrdBundle
    from app.services.product_plan import requirement_spec_sha256
    values = []
    digest = sha256()
    for name in (SPEC, PLAN):
        path = root / name
        if path.resolve() != root.parent.resolve() / root.name / name:
            raise ValueError("旧版规划文件路径无效。")
        if limit is not None and path.stat().st_size > limit:
            raise ValueError("产品文档过大，无法完整读取。")
        raw = path.read_bytes()
        digest.update(sha256(raw).digest())
        value = json.loads(raw)
        if (not isinstance(value, dict) or "sourceSha256" in value or not value.get("pages")
                or not _records(value["pages"], "pageId") or value.get("confirmation_status") != "confirmed"):
            raise ValueError(f"旧版规划无效或尚未确认：{name}")
        values.append(value)
    spec, plan = values
    if plan.get("requirement_spec_sha256") != requirement_spec_sha256(spec):
        raise ValueError("旧版产品规划与已确认需求不一致。")
    if {p["pageId"] for p in spec["pages"]} != {p["pageId"] for p in plan["pages"]}:
        raise ValueError("旧版需求与产品规划的页面不一致。")
    if any(not isinstance(p.get("path"), str) or not p.get("name") for p in plan["pages"]):
        raise ValueError("旧版产品规划缺少页面名称或路由。")
    rules = spec.get("authorization_requirements") or {}
    index = {"sourceSha256": digest.hexdigest(), "confirmation_status": "confirmed",
             "pages": plan["pages"], "permissionRules": [
                 *rules.get("restrictedPages", []), *rules.get("restrictedOperations", [])]}
    return PrdBundle("", index, spec, plan, legacy=True)


def page_features(page: dict) -> list[dict]:
    """仅沿用该页原有的验收条件，不推测旧版未记录的跨页功能。"""
    checks = [{"id": f"criterion_{i}", "text": text} for i, text in enumerate(page.get("acceptance_criteria", []), 1)
              if isinstance(text, str) and text.strip()]
    if not checks:
        return []
    link = {"pageId": page["pageId"], "items": [item["label"] for item in page.get("information_items", [])],
            "actions": [action["name"] for action in page.get("actions", [])]}
    return [{"id": page["pageId"], "name": page["name"], "description": page.get("goal", ""),
             "links": [link], "acceptance": checks}]


def legacy_technical(path: Path, plan: object) -> bool:
    """旧文件必须是完整技术规划，缺失原文的新版索引不能作为技术规划使用。"""
    if not isinstance(plan, dict) or "sourceSha256" in plan:
        return False
    root = path.parent.parent
    if root.name == "drafts":
        if plan.get("confirmation_status") != "pending_user_confirmation":
            return False
        root = root.parent
    return (path.name == "technical-plan.json" and path.parent.name == "plans"
            and root.name == str(WORKSPACE_ARTIFACT_DIR)
            and plan.get("artifact_type") == "technical-plan" and isinstance(plan.get("architecture"), dict)
            and plan.get("confirmation_status") in ("confirmed", "pending_user_confirmation")
            and _records(plan.get("pages"), "pageId") and _records(plan.get("entities"), "id")
            and _records(plan.get("api_contracts"), "id")
            and all(_records(group.get("endpoints"), "id") for group in plan["api_contracts"]))

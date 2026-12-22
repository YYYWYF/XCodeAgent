"""按已确认的验收项依赖和各页最新 Build 确定本轮功能验收的唯一执行页。"""

import re
from dataclasses import dataclass
from pathlib import Path

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.page_development_files import completed_page_builds
from app.workspace.prd_documents import PrdBundle, read_prd


@dataclass(frozen=True)
class VerificationScope:
    """同一次判断中共用关联页面、暂缓原因和每个验收项对应的 Build 身份。"""

    product: PrdBundle
    page_id: str
    features: list[dict]
    builds: dict[str, str]
    dependencies: dict[str, list[str]]
    owners: dict[str, str]
    waiting: dict[str, list[str]]

    @property
    def assigned(self) -> dict[str, dict[str, str]]:
        """逐项绑定，避免一个依赖其他页的条件阻塞整个功能。"""
        return {key: {pid: self.builds[pid] for pid in self.dependencies[key]}
                for key, owner in self.owners.items() if owner == self.page_id}

    @property
    def build_id(self) -> str:
        """执行验收必须有当前页面的有效开发结果，概览允许尚未开发。"""
        if self.page_id not in self.builds:
            raise ValueError("当前页面没有已完成的代码开发记录。")
        return self.builds[self.page_id]


def _dependencies(feature: dict, text: str, pages: list[dict]) -> list[str]:
    """保留明确关联，再补上原文点名的页面和同一流程中提供字段初值的页面。"""
    targets = [link["pageId"] for link in feature["links"]]
    linked_pages = set(targets)
    initial = re.search(r"默认|初始|尚未|从未|未曾|未经", text)
    for page in pages:
        pid = page["pageId"]
        if pid in targets:
            continue
        named = page.get("name", "")
        if (len(named) >= 3 and named.endswith(("页", "页面")) and named in text
                or re.search(rf"(?<![\w-]){re.escape(pid)}(?![\w-])", text, flags=re.ASCII)):
            targets.append(pid)
            continue
        # 只在同一模块、相同字段且另一页明确声明初值时补依赖，纯展示或排序不据此推断。
        if (not initial or not feature.get("moduleId") or feature["moduleId"] != page.get("module_id")
                or re.search(r"排序|倒序|升序", text)):
            continue
        # 同名字段在无关页面也可能存在，仅考虑与本功能有实际跳转关系的页面。
        linked = any(p["pageId"] in linked_pages and pid in p.get("navigation_targets", []) for p in pages)
        if not linked and not linked_pages.intersection(page.get("navigation_targets", [])):
            continue
        for item in page.get("information_items", []):
            label = item.get("label", "")
            field = re.split(r"[→：:]", label, maxsplit=1)[0].strip()
            if (len(field) >= 2 and field in text and re.search(r"默认|初始", label + item.get("description", ""))):
                targets.append(pid)
                break
    return targets


def verification_scope(root: Path, page_id: str, product: PrdBundle | None = None) -> VerificationScope:
    """所有参与页都从同一份产品规划计算依赖，最后完成的页面承接该项。"""
    product = product or read_prd(root / WORKSPACE_ARTIFACT_DIR)
    page = next((p for p in product.index["pages"] if p["pageId"] == page_id), None)
    if not page:
        raise ValueError("当前页面不在已确认的产品规划中。")
    if product.legacy:
        from app.workspace.legacy_planning import page_features
        candidates = page_features(page)
    else:
        by_id = {feature["id"]: feature for feature in product.spec["features"]}
        local = [entry["featureId"] for entry in page["coverage"]]
        candidates = [by_id[fid] for fid in dict.fromkeys([*local, *by_id])]
    features, related = [], {}
    for feature in candidates:
        if not feature["links"]:
            continue
        checks = []
        for item in feature["acceptance"]:
            pages = _dependencies(feature, item["text"], product.plan["pages"])
            if page_id in pages:
                related[f"{feature['id']}.{item['id']}"] = pages
                checks.append(item)
        if checks:
            features.append({**feature, "acceptance": checks})
    builds = completed_page_builds(root, {pid for pages in related.values() for pid in pages})
    owners, waiting = {}, {}
    for key, pages in related.items():
        missing = [pid for pid in pages if pid not in builds]
        if missing:
            waiting[key] = missing
        else:
            owners[key] = next(pid for pid in builds if pid in pages)
    return VerificationScope(product, page_id, features, builds, related, owners, waiting)

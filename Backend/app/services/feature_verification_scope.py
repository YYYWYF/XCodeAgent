"""按已确认的功能关联和各页最新 Build 确定本轮功能验收的唯一执行页。"""

from dataclasses import dataclass
from pathlib import Path

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.page_development_files import completed_page_builds
from app.workspace.prd_documents import PrdBundle, read_prd


@dataclass(frozen=True)
class VerificationScope:
    """同一次判断中共用关联页面、暂缓原因和每个可验功能对应的 Build 身份。"""

    product: PrdBundle
    page_id: str
    features: list[dict]
    builds: dict[str, str]
    owners: dict[str, str]
    waiting: dict[str, list[str]]

    @property
    def assigned(self) -> dict[str, dict[str, str]]:
        """只绑定本次由当前页验收的功能，其他功能状态变化不影响本页已有结论。"""
        return {
            feature["id"]: {link["pageId"]: self.builds[link["pageId"]] for link in feature["links"]}
            for feature in self.features if self.owners.get(feature["id"]) == self.page_id
        }

    @property
    def build_id(self) -> str:
        """执行验收必须有当前页面的有效开发结果，概览允许尚未开发。"""
        if self.page_id not in self.builds:
            raise ValueError("当前页面没有已完成的代码开发记录。")
        return self.builds[self.page_id]


def verification_scope(root: Path, page_id: str, product: PrdBundle | None = None) -> VerificationScope:
    """只认需求文档中明确承接该功能的页面，包括只提供入口的页面。"""
    product = product or read_prd(root / WORKSPACE_ARTIFACT_DIR)
    page = next((p for p in product.index["pages"] if p["pageId"] == page_id), None)
    if not page:
        raise ValueError("当前页面不在已确认的产品规划中。")
    if product.legacy:
        from app.workspace.legacy_planning import page_features
        features = page_features(page)
    else:
        by_id = {feature["id"]: feature for feature in product.spec["features"]}
        features = [by_id[row["featureId"]] for row in page["coverage"]]
    related = {feature["id"]: [link["pageId"] for link in feature["links"]] for feature in features}
    builds = completed_page_builds(root, {pid for pages in related.values() for pid in pages})
    owners, waiting = {}, {}
    for fid, pages in related.items():
        missing = [pid for pid in pages if pid not in builds]
        if missing:
            waiting[fid] = missing
            continue
        # 沿页面开发共用的最新执行顺序选择最后完成的一页，避免受需求文档中的页面顺序影响。
        owners[fid] = next(pid for pid in builds if pid in pages)
    return VerificationScope(product, page_id, features, builds, owners, waiting)

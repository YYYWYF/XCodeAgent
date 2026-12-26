"""为删除回归在临时工作区写入当前格式的正式产物。"""

from pathlib import Path

from app.workspace.prd_documents import compile_prd
from tests.dag_planning_baseline_fixtures import write_json


def write_product(root: Path, pages: dict[str, str]) -> None:
    """编译当前产品文档，页面清单与待删目标由每个用例指定。"""
    markdown = """# 产品概述
查看目录内容。
# 业务参与者
- `visitor` 访客
# 功能需求
## 模块 `catalog` 目录
### 功能 `view` 浏览
查看摘要。
验收项
- `visible` 显示摘要。
# 页面规划
"""
    for page, label in pages.items():
        markdown += f"""## 页面 `{page}` {label}
查看摘要。
### 功能 `view` 浏览
- 信息 `summary` 摘要
"""
    markdown += "# 权限要求\n无\n# 业务流程\n1. 查看摘要。\n# 跨页验收\n无"
    for path, data in compile_prd(markdown, confirmed=True).files(root / ".devagentstudio").items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def write_technical(root: Path, plan: dict) -> None:
    """用生产渲染器及索引写入器同步技术规划。"""
    write_json(root, ".devagentstudio/plans/technical-plan.json", {**plan, "artifact_type": "technical-plan"})


def apply_files(root: Path, target: str, contract: str | None = None) -> dict:
    """文件级用例也使用生产预演、删除锁及恢复流程。"""
    from app.services.development_deletion import deletion_plan
    from app.services.deletion_transaction import apply_deletion, deletion_lock
    with deletion_lock(root) as workspace:
        _, plan = deletion_plan(workspace, target, contract)
        with apply_deletion(workspace, plan):
            return plan.result

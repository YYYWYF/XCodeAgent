"""在后端模块批次交接前核对工作区文件和之前批次的创建计划。"""

from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from stat import S_ISREG
from typing import Any

from app.services.planning_issues import ValidationIssue
from app.services.unit_generation_contracts import UnitGenerationContext


def planned_file_exists(workspace: Path, path: str) -> bool:
    """只探测工作区内的精确文件，链接、目录和访问异常均不能视作空闲路径。"""
    target = workspace / path
    if not target.is_relative_to(workspace) or target.resolve() != target or target.is_symlink():
        raise ValueError("目标经过链接或目录重定向，请使用真实工程路径")
    try:
        mode = target.stat().st_mode
    except FileNotFoundError:
        return False
    if not S_ISREG(mode):
        raise ValueError("目标不是普通文件")
    return True


class BackendModulePaths:
    """每次模块尝试只构造一次索引，批次共享，不把路径表重复发送给模型。"""

    def __init__(self, context: UnitGenerationContext, workspace: Path | None):
        """从冻结工程清单取得真实拼写和 Spring 入口所在的包。"""
        self.unit_id = context.unit_id
        self.workspace = workspace
        snapshot = context.workspace_context
        files = snapshot.get("backend", {}).get("source_paths", ())
        self.files = {path.casefold(): path for path in files}
        self.packages = {
            PurePosixPath(entry["path"]).parent for entry in snapshot.get("entrypoints", ())
            if entry.get("kind") == "spring_application"
        }

    def _check(self, path: str, operation: str, earlier: dict[str, str], created: set[str]) -> str:
        """只检查本批明确声明的路径，不猜测应当选择哪个同名文件。"""
        key = path.casefold()
        actual = earlier.get(key) or self.files.get(key)
        if actual and actual != path:
            return f"路径大小写不一致，请使用 {actual}"
        if key in earlier:
            # 完整模块编译会把后续复用同一文件的操作统一为 modify。
            if path in created:
                return ""
            operation = "modify"
        exists = bool(actual)
        if self.workspace is not None:
            # 只探测目标，兼顾扫描截断、生成期间变动及 Windows 目录别名。
            try:
                exists = planned_file_exists(self.workspace, path)
            except ValueError as error:
                return str(error)
            except (OSError, RuntimeError):
                return "无法核对工作区目标，请检查路径"
        if operation == "modify" and not exists:
            return "没有此文件，前面批次也未计划创建。请核对完整目录，确需新建才使用 add"
        if operation == "add" and exists:
            return "文件已存在，请使用 modify"
        if operation == "add" and path.endswith(".java") and self.packages:
            if not self.packages.intersection(PurePosixPath(path).parents):
                return "新增 Java 文件应位于工程包下：" + "、".join(sorted(map(str, self.packages)))
        return ""

    def validate(self, tasks: Sequence[Mapping[str, Any]], drafts: list[dict]) -> tuple[ValidationIssue, ...]:
        """把本批全部问题作为一次可重试反馈返回，错误草稿不进入后续批次。"""
        earlier = {item["path"].casefold(): item["path"] for draft in drafts for item in draft["files"]}
        created = {item["path"] for draft in drafts for item in draft["files"]
                   if item["operation"] == "add" and item["path"].casefold() not in self.files}
        problems = []
        for task in tasks:
            for change in task["change_scope"]:
                path, operation = change["path"], change["operation"]
                reason = self._check(path, operation, earlier, created)
                if not reason:
                    continue
                name = path.rsplit("/", 1)[-1].casefold()
                matches = [p for key, p in (self.files | earlier).items()
                           if key.rsplit("/", 1)[-1] == name and p != path]
                problems.append({"path": path, "operation": operation, "reason": reason,
                                 "same_name_paths": matches[:5]})
        if not problems:
            return ()
        first = problems[0]
        return (ValidationIssue(
            code="BACKEND_BATCH_PATH_MISMATCH", level="unit", category="generation",
            unit_ids=(self.unit_id,), retry_unit_ids=(self.unit_id,), retryable=True,
            message=f"有 {len(problems)} 个文件路径或操作与工程不符。{first['path']}：{first['reason']}。",
            details={"files": problems},
        ),)

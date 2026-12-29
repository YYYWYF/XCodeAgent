"""在模块批次、页面和接口任务进入下一阶段前核对文件操作。"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from app.services.frontend_design_contracts import design_source_path
from app.services.planning_issues import ValidationIssue
from app.services.task_execution_preflight import execution_issues
from app.services.unit_generation_contracts import UnitGenerationContext


def planned_file_exists(workspace: Path, path: str) -> bool:
    """只探测工作区内的精确文件，链接、目录和访问异常均不能视作空闲路径。"""
    target = design_source_path(workspace, path, label="任务路径")
    try:
        target.stat()
    except FileNotFoundError:
        return False
    return True


def _file_creators(pending: Mapping[str, Mapping]) -> dict[str, dict[str, str]]:
    """按虚拟路径归集待执行的创建任务，保留原拼写用于精确匹配和冲突检查。"""
    creators = defaultdict(dict)
    for key, task in pending.items():
        for item in task.get("change_scope", ()):
            if item["operation"] == "add":
                creators[item["path"].casefold()][key] = item["path"]
    return creators


def file_creation_dependencies(pending: Mapping[str, Mapping]) -> dict[str, set[str]]:
    """为同模块内修改新文件的任务找出唯一创建者，不把修改任务彼此串行化。"""
    creators = _file_creators(pending)
    dependencies = defaultdict(set)
    for key, task in pending.items():
        for item in task.get("change_scope", ()):
            if item["operation"] != "modify":
                continue
            # 大小写别名和多任务创建仍由文件校验拒绝，不能任选一个创建者。
            owners = creators.get(item["path"].casefold(), {})
            if len(owners) != 1:
                continue
            owner, path = next(iter(owners.items()))
            if owner != key and path == item["path"] and pending[owner]["unit_id"] == task["unit_id"]:
                dependencies[key].add(owner)
    return dependencies


class PlanningPaths:
    """批次、普通候选和待确认计划共用工作区快照及精确文件检查。"""

    def __init__(self, snapshot: Mapping, workspace: Path | None):
        """从冻结工程清单取得真实拼写和 Spring 入口所在的包。"""
        self.workspace = workspace
        files = snapshot.get("backend", {}).get("source_paths", ())
        self.files = {path.casefold(): path for path in files}
        frontend = snapshot.get("frontend", {})
        for group in ("pages", "components", "api_clients"):
            for item in frontend.get(group, ()):
                if isinstance(item, Mapping) and isinstance(path := item.get("path"), str):
                    self.files[path.casefold()] = path
        self.packages = {
            PurePosixPath(entry["path"]).parent for entry in snapshot.get("entrypoints", ())
            if entry.get("kind") == "spring_application"
        }

    def check(self, path: str, operation: str, *, created: bool = False) -> str:
        """磁盘是最终依据，只有明确的前置创建任务允许修改尚不存在的文件。"""
        key = path.casefold()
        actual = self.files.get(key)
        if actual and actual != path:
            return f"路径大小写不一致，请使用 {actual}"
        exists = bool(actual)
        if self.workspace is not None:
            # 只探测目标，兼顾扫描截断、生成期间变动及 Windows 目录别名。
            try:
                exists = planned_file_exists(self.workspace, path)
            except ValueError as error:
                return str(error)
            except (OSError, RuntimeError):
                return "无法核对工作区目标，请检查路径"
        if operation in {"modify", "delete"} and not (exists or created):
            return "没有此文件，前置任务也未计划创建。请核对完整目录和操作"
        if operation == "add" and (exists or created):
            return "文件已存在，请使用 modify"
        if operation == "add" and path.endswith(".java") and self.packages:
            if not self.packages.intersection(PurePosixPath(path).parents):
                return "新增 Java 文件应位于工程包下：" + "、".join(sorted(map(str, self.packages)))
        return ""

    def same_name_paths(self, path: str, earlier: Mapping | None = None) -> list[str]:
        """复用当前工程清单，不额外遍历工作区或根据文件名猜测唯一位置。"""
        name = path.rsplit("/", 1)[-1].casefold()
        files = self.files | earlier if earlier else self.files
        return [p for key, p in files.items() if key.rsplit("/", 1)[-1] == name and p != path]

    def problem(self, path: str, operation: str, reason: str, earlier: Mapping | None = None) -> dict:
        """同名候选只作反馈，不自动改写模型的文件操作。"""
        return {"path": path, "operation": operation, "reason": reason,
                "same_name_paths": self.same_name_paths(path, earlier)[:5]}

    def issues(self, tasks: Sequence[Mapping], *, assembled: bool = False) -> tuple[ValidationIssue, ...]:
        """仅校验本轮待执行任务。模块的阶段依赖由组装器生成，组装后必须有真实依赖边。"""
        pending = {task["id"]: task for task in tasks if task.get("status", "pending") == "pending"}
        creators = _file_creators(pending)
        issues, earlier = [], set()
        for key, task in pending.items():
            unit = task["unit_id"]
            ancestors = set()
            queue = list(task.get("dependencies", ()))
            while queue:
                dep = queue.pop()
                if dep in pending and dep not in ancestors:
                    ancestors.add(dep)
                    queue.extend(pending[dep].get("dependencies", ()))
            # 局部模块候选的阶段依赖尚未编译，只承认已经通过的前序批次。
            if not assembled and unit.startswith("backend:module:"):
                ancestors = earlier.copy()
            earlier.add(key)
            problems = []
            changes = task.get("change_scope", ())
            if not changes and task.get("platform_executor"):
                # 平台投影允许首次生成或覆盖，只核对固定目标的文件边界。
                changes = [{"path": path, "operation": "write"} for path in task["target_files"]]
            for item in changes:
                path, operation = item["path"], item["operation"]
                owners = creators.get(path.casefold(), {})
                created = any(owner in ancestors and name == path for owner, name in owners.items())
                reason = self.check(path, operation, created=created)
                if operation == "add" and len(owners) > 1:
                    reason = "多个任务重复创建同一文件，请指定唯一创建任务"
                if reason:
                    problems.append(self.problem(path, operation, reason))
            if problems:
                first = problems[0]
                issues.append(ValidationIssue(
                    code="GLOBAL_CONTRACT_VIOLATION" if assembled else "UNIT_PATH_MISMATCH",
                    level="global" if assembled else "unit", category="generation",
                    unit_ids=(unit,), task_ids=(key,), retry_unit_ids=(unit,), retryable=True,
                    message=f"{task.get('title') or key}：{first['path']}（{first['operation']}）{first['reason']}。",
                    details={"files": problems},
                ))
        return tuple(issues)


def pending_path_errors(plan: Mapping, snapshot: Mapping, workspace: Path, project: Mapping) -> list[str]:
    """修订发布与确认共用相同的作用域，不把其他范围或已完成任务重新当作创建计划。"""
    provenance = plan["planning_provenance"]
    keys = dict.fromkeys([*provenance["review_task_ids"], *provenance["new_task_ids"]])
    tasks = [plan["task_registry"][key] for key in keys]
    issues = PlanningPaths(snapshot, workspace).issues(tasks, assembled=True) or execution_issues(tasks, project=project)
    return [issue.message for issue in issues]


class BackendModulePaths(PlanningPaths):
    """保留后端逐批交接规则和失败批次的局部重试。"""

    def __init__(self, context: UnitGenerationContext, workspace: Path | None):
        """从当前模块上下文构建可复用索引。"""
        super().__init__(context.workspace_context, workspace)
        self.unit_id = context.unit_id

    def validate(self, tasks: Sequence[Mapping[str, Any]], drafts: list[dict]) -> tuple[ValidationIssue, ...]:
        """把本批全部问题作为一次可重试反馈返回，错误草稿不进入后续批次。"""
        earlier = {item["path"].casefold(): item["path"] for draft in drafts for item in draft["files"]}
        created = {item["path"] for draft in drafts for item in draft["files"]
                   if item["operation"] == "add" and item["path"].casefold() not in self.files}
        problems = []
        for task in tasks:
            for change in task["change_scope"]:
                path, operation = change["path"], change["operation"]
                prior = earlier.get(path.casefold())
                if prior and prior != path:
                    reason = f"路径大小写不一致，请使用 {prior}"
                else:
                    # 模块合并时前批已经声明的文件统一编译为修改。
                    reason = self.check(path, "modify" if prior else operation, created=path in created)
                if reason:
                    problems.append(self.problem(path, operation, reason, earlier))
        if not problems:
            return execution_issues(tasks)
        first = problems[0]
        return (ValidationIssue(
            code="BACKEND_BATCH_PATH_MISMATCH", level="unit", category="generation",
            unit_ids=(self.unit_id,), retry_unit_ids=(self.unit_id,), retryable=True,
            message=f"有 {len(problems)} 个文件路径或操作与工程不符。{first['path']}：{first['reason']}。",
            details={"files": problems},
        ),)

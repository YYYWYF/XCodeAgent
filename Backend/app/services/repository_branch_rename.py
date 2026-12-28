"""安全重命名当前未发布应用分支：前置校验 + 本地 Git / 配置 / 数据库脚本 / 迭代归属同步。"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_lifecycle import rename_development_artifact_branch
from app.services.database_delivery import (
    rename_database_delivery_branch,
    validate_database_delivery_branch_rename,
)
from app.services.git_branch import GitBranchError, validate_branch_name
from app.services.iteration_artifacts import rename_current_iteration_branch
from app.services.repository_branch import (
    _failure_detail,
    _run_git,
    assert_remote_branch_available,
)


def _list_local_branch_names(root: Path) -> set[str]:
    """读取本地 Git 仓库的全部分支名；尚无 .git 目录时返回空集合。"""

    if not (root / ".git").exists():
        return set()
    completed = _run_git(
        root,
        ["branch", "--list", "--format=%(refname:short)"],
        timeout=15,
    )
    if completed.returncode != 0:
        raise GitBranchError(f"无法读取本地分支列表：{_failure_detail(completed)}")
    return {line.strip() for line in completed.stdout.splitlines() if line.strip()}


def _rename_local_git_branch(root: Path, old_branch: str, new_branch: str) -> None:
    """重命名本地 Git 分支（兼容当前已检出与未检出分支，使用 -- 防止参数歧义）。"""

    completed = _run_git(root, ["branch", "-m", "--", old_branch, new_branch], timeout=30)
    if completed.returncode != 0:
        raise GitBranchError(f"本地分支重命名失败：{_failure_detail(completed)}")


def rename_workspace_branch(
    workspace_root: str | Path,
    new_branch_name: str,
) -> dict[str, Any]:
    """校验安全边界后，将当前未发布分支原子重命名为新分支名并同步工作区关联元数据。

    安全边界：
    - 仅允许修改当前正在开发的分支（application.json.branchName）；
    - 已成功推送发布（存在 gitRef.commitSha）或已被后续迭代派生的分支禁止改名；
    - 新分支名在本地应用分支表、本地 Git、数据库交付历史和远端仓库均不得已存在；
    - 任意写入失败时回滚本地 Git 与数据库交付目录，不留分裂状态。
    """

    root = Path(workspace_root).expanduser().resolve()
    new_branch = validate_branch_name(new_branch_name)
    repository = ApplicationConfigRepository(root)
    config = repository.load()

    old_branch = str(config.get("branchName") or "").strip()
    if not old_branch:
        raise GitBranchError("当前应用尚未配置分支名，无法重命名。")
    if new_branch == old_branch:
        raise GitBranchError("新分支名与当前分支名相同，请输入其他名称。")

    raw_branches = config.get("branches")
    branches = list(raw_branches) if isinstance(raw_branches, list) else []
    current_record = next(
        (item for item in branches if isinstance(item, dict) and item.get("name") == old_branch),
        None,
    )
    if isinstance(current_record, dict):
        git_ref = current_record.get("gitRef")
        if isinstance(git_ref, dict) and str(git_ref.get("commitSha") or "").strip():
            raise GitBranchError(
                f"当前分支 {old_branch} 已成功推送发布，不支持直接改名；如需新分支请发起新迭代。"
            )
    if any(isinstance(item, dict) and item.get("baseBranch") == old_branch for item in branches):
        raise GitBranchError(f"分支 {old_branch} 已有后续迭代分支派生，不允许改名。")
    if any(isinstance(item, dict) and item.get("name") == new_branch for item in branches):
        raise GitBranchError(f"分支 {new_branch} 已存在于当前应用，请换一个名称。")

    local_branches = _list_local_branch_names(root)
    if new_branch in local_branches:
        raise GitBranchError(f"本地仓库已存在分支 {new_branch}，请换一个名称。")
    has_local_old_branch = old_branch in local_branches

    try:
        validate_database_delivery_branch_rename(root, old_branch, new_branch)
    except ValueError as exc:
        raise GitBranchError(str(exc)) from exc

    repo_url = str(config.get("repoUrl") or "").strip()
    if repo_url:
        assert_remote_branch_available(repo_url, new_branch)

    # 准备更新后的 application.json（保留 configRevision，改分支名不涉及模板能力变更）。
    updated_config = deepcopy(config)
    updated_config["branchName"] = new_branch
    updated_branches: list[Any] = []
    for item in branches:
        if isinstance(item, dict) and item.get("name") == old_branch:
            renamed_item = deepcopy(item)
            renamed_item["name"] = new_branch
            # 清除旧分支遗留的推送失败标记，避免改名后继续误报旧冲突。
            if isinstance(renamed_item.get("repositoryBranch"), dict):
                renamed_item["repositoryBranch"] = {
                    **renamed_item["repositoryBranch"],
                    "branchName": new_branch,
                }
            updated_branches.append(renamed_item)
        else:
            updated_branches.append(item)
    if isinstance(raw_branches, list):
        updated_config["branches"] = updated_branches

    local_renamed = False
    db_renamed = False
    try:
        if has_local_old_branch:
            _rename_local_git_branch(root, old_branch, new_branch)
            local_renamed = True
        try:
            db_renamed = rename_database_delivery_branch(root, old_branch, new_branch)
        except ValueError as exc:
            raise GitBranchError(str(exc)) from exc
        repository.save(updated_config)
    except BaseException:
        if db_renamed:
            try:
                rename_database_delivery_branch(root, new_branch, old_branch)
            except Exception:
                pass
        if local_renamed:
            try:
                _rename_local_git_branch(root, new_branch, old_branch)
            except Exception:
                pass
        raise

    # 辅助归属元数据随新分支名同步，失败不回滚已提交的主分支更名。
    rename_current_iteration_branch(root, old_branch, new_branch)
    try:
        rename_development_artifact_branch(root, old_branch, new_branch)
    except Exception:
        pass

    return {
        "previousBranchName": old_branch,
        "branchName": new_branch,
        "status": "renamed",
        "localBranchRenamed": local_renamed,
        "message": f"当前分支已从 {old_branch} 重命名为 {new_branch}。",
    }

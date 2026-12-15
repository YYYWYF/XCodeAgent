"""应用版本发布服务：在工作区执行真实 Git 提交并普通推送到应用分支。"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse, urlunparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.services.git_branch import is_non_fast_forward_rejection, validate_branch_name
from app.services.git_commit_message import ensure_board_number
from app.services.git_credentials import (
    git_env,
    git_failure_detail,
    uses_local_credentials,
)
from app.services.version_effort_store import (
    ApplicationVersion,
    EffortEntry,
    EffortSyncState,
    VersionEffortBusyError,
    VersionEffortInput,
    VersionEffortPersistenceError,
    VersionEffortStore,
    read_application_version,
)
from app.services.workspace_process_registry import workspace_process_registry

logger = logging.getLogger(__name__)


class VersionPublishError(ValueError):
    """表示当前工作区不能完成版本发布动作。"""


class VersionPublishConflictError(VersionPublishError):
    """表示远端同名分支已分叉，需要用户改名或处理远端历史。"""


class VersionPublishEffortError(VersionPublishError):
    """在发布弹窗中显示字段错误或恢复待确认推送的原始耗时。"""

    def __init__(self, message: str, *, field_errors: dict[str, str] | None = None,
                 draft: VersionEffortInput | None = None) -> None:
        """携带前端可直接使用的字段提示和重试草稿。"""
        super().__init__(message)
        self.field_errors = field_errors
        self.draft = draft


class VersionPublishRequest(BaseModel):
    """校验一次「提交并推送」请求。"""

    model_config = ConfigDict(populate_by_name=True)

    action: Literal["publish"]
    workspace_root: str = Field(alias="workspaceRoot", min_length=1)
    repo_url: str = Field(alias="repoUrl", min_length=1)
    # 应用在远端仓库中的分支名；推送目标就是它，不再打 Tag。
    branch_name: str = Field(alias="branchName", min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    effort: dict[str, Any] | None = None


class VersionPublishResult(BaseModel):
    """返回成功提交后的仓库事实与 Git 引用。"""

    model_config = ConfigDict(populate_by_name=True)

    action: Literal["publish"] = "publish"
    workspace_root: str = Field(alias="workspaceRoot")
    repository_root: str = Field(alias="repositoryRoot")
    branch: str
    commit_sha: str = Field(alias="commitSha", min_length=7)
    effort_sync_state: EffortSyncState | None = Field(default=None, alias="effortSyncState")


ProgressCallback = Callable[[str, str, int], None]


def publish_version(
    request: VersionPublishRequest,
    *,
    report_progress: ProgressCallback | None = None,
    effort_store: VersionEffortStore | None = None,
) -> VersionPublishResult:
    """发布当前分支，在 Git 写入前校验并持久化首次发布的耗时。"""

    def report(stage: str, message: str, percent: int) -> None:
        """把实际发布阶段进度交给当前 AG-UI 动作。"""

        if report_progress is not None:
            report_progress(stage, message, percent)

    workspace_root = _resolve_workspace_root(request.workspace_root)
    repository_root = _resolve_repository_root(workspace_root)
    branch = validate_branch_name(request.branch_name)
    if effort_store is None:
        effort_store = VersionEffortStore()

    version = read_application_version(workspace_root, branch)
    if version.repo_url != request.repo_url.strip():
        raise VersionPublishError("提交仓库与应用配置不一致，请重新打开工作台。")
    with effort_store.publication_lock(version.key):
        entry = effort_store.read(version.key)
        if entry and entry.state == "pushing":
            if entry.remote_digest != version.remote_digest:
                raise VersionPublishError("待核对的版本推送与当前仓库地址不一致。")
            if _published_effort_is_confirmed(repository_root, version, entry):
                effort_store.confirm_push(version.key)
                entry = effort_store.read(version.key)
        sync_state = entry.sync_state if entry else None
        if sync_state or version.published_sha:
            result = _publish_git_version(request, repository_root, branch, report)
            result.effort_sync_state = sync_state
            return result

        effort = entry.effort if request.effort is None and entry else _validate_publication_effort(request.effort or {})
        if entry and entry.state == "pushing" and effort != entry.effort:
            raise VersionPublishEffortError("上次推送待核对，已恢复原耗时。请确认后重试。", draft=entry.effort)
        effort_store.save_draft(version, workspace_root, effort)
        return _publish_git_version(request, repository_root, branch, report, effort_store=effort_store,
                                    effort_key=version.key)


def _validate_publication_effort(draft: dict[str, Any]) -> VersionEffortInput:
    """首次发布时检查原始表单，单独标记每个需要用户修正的字段。"""
    try:
        return VersionEffortInput.model_validate(draft)
    except ValidationError as exc:
        fields: dict[str, str] = {}
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            field = error["loc"][0]
            if field == "baselineMethod":
                fields[field] = "请选择开发方式"
            elif field in ("studioPersonDays", "baselinePersonDays"):
                fields[field] = "请输入耗时" if draft.get(field) in (None, "") else "请输入以 0.5 递增的人天"
        raise VersionPublishEffortError("请填写有效的开发耗时、以往开发耗时及以往开发方式。",
                                        field_errors=fields) from exc


def _publish_git_version(
    request: VersionPublishRequest,
    repository_root: Path,
    branch: str,
    report: ProgressCallback,
    *,
    effort_store: VersionEffortStore | None = None,
    effort_key: tuple[str, str] | None = None,
) -> VersionPublishResult:
    """提交工作区并普通推送到应用分支，必要时为首次发布记录 Git 事实。"""

    # 1. 打包：校验工作区是 Git 仓库、读取基线、解除 .devagentstudio 排除。
    report("package", "正在打包工作区变更…", 10)
    head = _read_head(repository_root)
    if head == "UNBORN":
        raise VersionPublishError("当前仓库还没有基线提交，不能直接发布版本。")
    # 移除 .git/info/exclude 中对 .devagentstudio 的排除，确保规划产物随版本提交。
    _ensure_devagentstudio_tracked(repository_root)
    # 确保 .gitignore 排除 node_modules 等依赖/构建产物：旧工作区的 baseline .gitignore
    # 只排了 .devagentstudio 运行时目录，没有排 node_modules；发布时 git add -A 会把
    # 数万 node_modules 文件加进暂存区，stderr 同时被 LF/CRLF warning 塞满，导致整个
    # add 超时或返回非零（用户看到"无法暂存工作区变更"+大量 warning）。
    _ensure_dependencies_ignored(repository_root)
    # 把 application.json 从 git 索引移除：它是跨分支共享的应用配置 + 分支表，
    # 每次发布后前端又会写入 commitSha，留下未提交改动挡住后续「基于此版本迭代」
    # 的 checkout。从索引移除后它回到未追踪状态，.gitignore 才会生效。
    # 新工作区本就未追踪，此调用幂等无副作用。
    _ensure_platform_state_untracked(repository_root)
    # 把本轮迭代的 AGENTS.md 摘要追加**在 git add -A 之前** —— 摘要会被一起 commit，
    # 工作区不会留下未提交改动。AGENTS.md 必须进 git（按分支隔离），
    # 不能加进 .gitignore，否则 checkout -b 到历史分支时它不会被切回对应版本，
    # 新分支的 LLM 会读到其他分支的迭代摘要。
    try:
        # 推送失败后的干净工作区仅重推已有 HEAD；不能再次追加摘要造成重复提交。
        if _run_git_checked(repository_root, ["status", "--porcelain"], "无法检查发布变更").strip():
            from app.services.iteration_service import generate_agents_context

            generate_agents_context(
                repository_root,
                branch_name=branch,
                description=request.description,
            )
    except Exception:
        # AGENTS.md 生成失败不影响发布结果。
        pass

    # 2. 提交：git add -A + git commit。
    report("commit", "正在提交变更到本地仓库…", 30)
    _run_git_checked(
        repository_root,
        ["add", "-A"],
        "无法暂存工作区变更",
        # 首次发布/大量变更时 15s 默认超时不够；与下方 commit 一致放宽到 60s。
        # 超时被强杀后 git 可能来不及清理 .git/index.lock，导致下一次 add 报
        # "Unable to create index.lock: File exists"——见 _run_git 的清理逻辑。
        timeout=60,
    )
    # 运行时产物（日志、缓存、checkpoint）不得进入版本提交；
    # .gitignore 通常已排除，这里兜底从暂存区移除，避免大文件阻塞推送。
    _unstage_runtime_artifacts(repository_root)
    # 工作区干净时跳过提交（基于当前 HEAD 打 Tag）。
    has_changes = _has_staged_changes(repository_root)
    if has_changes:
        # 说明为空时回退到分支名。这里原先是 request.version_label —— 版本号模型
        # 去掉后该字段已不存在，说明为空时会抛 AttributeError（前端禁用了空说明提交，
        # 所以没暴露出来，但直接调接口就会中招）。
        # 统一补看板编号：提交入口不止一处，且看板要求每次提交都带编号。
        commit_message = ensure_board_number(request.description.strip() or branch)
        _run_git_checked(
            repository_root,
            ["commit", "-m", commit_message],
            "Git 提交失败",
            timeout=60,
        )
    commit_sha = _run_git_checked(
        repository_root,
        ["rev-parse", "HEAD"],
        "无法读取提交结果",
    ).strip()

    # 3. 推送到应用自己的分支。
    #    推送目标是**请求里带来的应用分支**（已在上面校验过），不是本地当前分支 ——
    #    过去所有应用都推本地 main，导致共用一个远端仓库时互相覆盖。
    report("push", "正在推送到应用分支…", 60)

    remote_url = build_authenticated_remote_url(request.repo_url)
    remote_name = PUBLISH_REMOTE_NAME
    _ensure_remote(repository_root, remote_name, remote_url)
    if effort_store is not None and effort_key is not None:
        effort_store.prepare_push(effort_key, commit_sha, created_commit=has_changes)

    pushed = False
    try:
        _run_git_checked(
            repository_root,
            # 必须用全限定 refspec：仓库里可能同时存在同名的分支与**标签**
            # （旧版本号体系给每个版本打过 tag，如 v1.0），`HEAD:v1.0` 会被 git
            # 判成"匹配到多个"直接拒绝（dst refspec v1.0 matches more than one）。
            ["push", remote_name, f"{commit_sha if effort_key else 'HEAD'}:refs/heads/{branch}"],
            "普通推送到远程仓库失败，本地提交已保留；若远端已更新，请先处理分叉后重试",
            timeout=120,
        )
        pushed = True
    except VersionPublishError as exc:
        if is_non_fast_forward_rejection(str(exc)):
            if effort_store is not None and effort_key is not None:
                try:
                    effort_store.reject_push(effort_key)
                except VersionEffortPersistenceError:
                    logger.warning("版本耗时的推送拒绝状态未写入，原记录保留。")
            raise VersionPublishConflictError(
                f"远端分支 {branch} 与本地提交历史已分叉，本地提交已保留；"
                f"如确认不再需要远端该分支，可在发布弹窗中显式删除后重试。{exc}"
            ) from exc
        raise
    finally:
        if not pushed:
            # 推送失败时仅清理临时 remote，本地提交保留便于用户手动重推。
            _run_git(repository_root, ["remote", "remove", remote_name])

    # 4. AGENTS.md 的当次摘要已在「git add -A 之前」由 generate_agents_context 追加
    #    并随本轮提交一起进 git；不再需要在 push 后处理。

    effort_sync_state = None
    if effort_store is not None and effort_key is not None:
        effort_sync_state = "pending"
        try:
            effort_store.confirm_push(effort_key)
        except VersionEffortPersistenceError:
            # Git 已成功时保留原本机记录，后续用远端/本机发布事实恢复。
            logger.warning("版本耗时的推送确认暂无法写入，原记录保留待恢复。")
    report("done", "提交并推送完成。", 100)

    return VersionPublishResult(
        workspaceRoot=str(repository_root),
        repositoryRoot=str(repository_root),
        branch=branch,
        commitSha=commit_sha,
        effortSyncState=effort_sync_state,
    )


def recover_version_effort_push(store: VersionEffortStore, entry: EffortEntry) -> None:
    """重启后核实不确定的远端推送，仅在证据成立时进入上报队列。"""
    try:
        with store.publication_lock(entry.key):
            current = store.read(entry.key)
            if current != entry:
                return
            try:
                version = read_application_version(entry.workspace_root, entry.key[1], require_current=False)
                confirmed = version.key == entry.key and version.remote_digest == entry.remote_digest and (
                    _published_effort_is_confirmed(entry.workspace_root, version, entry)
                )
            except (ValueError, OSError, subprocess.TimeoutExpired):
                confirmed = False
            if confirmed:
                store.confirm_push(entry.key)
            else:
                store.defer(entry)
    except VersionEffortBusyError:
        return


def _published_effort_is_confirmed(
    repository_root: Path, version: ApplicationVersion, entry: EffortEntry
) -> bool:
    """核对已知发布凭据，或确认本次新提交已到达同一远端分支。"""
    if not entry.target_sha:
        return False
    if version.published_sha == entry.target_sha:
        return True
    if not entry.recoverable:
        return False
    branch_ref = f"refs/heads/{version.branch}"
    try:
        remote_url = build_authenticated_remote_url(version.repo_url)
        # 远端读取无须修改工作区，也不清理其他 Git 操作的索引锁。
        result = workspace_process_registry.run(
            ["git", "ls-remote", "--refs", "--", remote_url, branch_ref],
            workspace=repository_root, cwd=str(repository_root), env=git_env(),
            encoding="utf-8", errors="replace", capture_output=True, check=False, timeout=5,
        )
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and f"{entry.target_sha}\t{branch_ref}" in result.stdout.splitlines()


# 发布用的远端名。version_control 读取"远端已到哪"来界定本次推送范围，必须与此一致。
PUBLISH_REMOTE_NAME = "devagentstudio-publish"

_RUNTIME_ARTIFACT_PATHS = (
    ".devagentstudio/runtime",
    ".devagentstudio/observability",
    ".devagentstudio/cache",
    ".devagentstudio/checkpoints",
    # LangGraph checkpoint SQLite 数据库；旧工作区的 .gitignore 没排它，
    # 这里在 git add -A 之后兜底移除暂存条目，避免几十 MB 的状态文件被推到远端。
    ".devagentstudio/recovery",
    # 构建调度的内容寻址材料库（artifacts/sha256/<hash>.json）。一次构建会写几十
    # 到上百个小文件，累积数轮迭代后总量爆炸，曾触发码云推送限制；它们是工作区
    # 本地的执行缓存，被 checkpoint 通过 $artifact 占位符引用，磁盘上不能删，
    # 但也不该进 git。
    ".devagentstudio/artifacts",
    # 平台落盘的会话上下文调试文件。旧工作区没有排除它时可能已被提交进历史，
    # 这里兜底从暂存区移除；它的正文含行尾空白，进仓库会让后续提交前检查失败。
    "conversation_history",
)


def _unstage_runtime_artifacts(repository_root: Path) -> None:
    """从暂存区移除运行时产物，防止大文件（如 checkpoint sqlite）阻塞推送。

    .gitignore 通常已排除这些路径，这里兜底处理漏配或旧工作区；
    移除暂存区条目不影响工作区文件本身。
    """

    for path in _RUNTIME_ARTIFACT_PATHS:
        _run_git(
            repository_root,
            ["rm", "-r", "--cached", "--ignore-unmatch", path],
        )


def _ensure_devagentstudio_tracked(repository_root: Path) -> None:
    """移除 .git/info/exclude 中对 .devagentstudio 的排除，确保规划产物随版本提交。

    旧工作区在 baseline 初始化时写过 `.devagentstudio/` 到 info/exclude；
    新工作区不再写。这里统一清理，保证发布时 git add -A 能包含 .devagentstudio。
    """

    exclude = repository_root / ".git" / "info" / "exclude"
    if not exclude.exists():
        return
    try:
        lines = exclude.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    filtered = [line for line in lines if line.strip() not in {".devagentstudio/", ".devagentstudio"}]
    if len(filtered) == len(lines):
        return
    try:
        exclude.write_text("\n".join(filtered) + ("\n" if filtered else ""), encoding="utf-8")
    except OSError as exc:
        raise VersionPublishError(f"无法更新 Git exclude 配置：{exc}") from exc


# 发布时必须被 .gitignore 排除的依赖/构建产物。缺了 node_modules，git add -A 会把
# 数万依赖文件加进暂存区，stderr 同时被 LF/CRLF warning 塞满，导致 add 超时或失败。
_REQUIRED_GITIGNORE_PATTERNS = (
    "node_modules/",
    "dist/",
    "build/",
    "target/",
    "__pycache__/",
    ".venv/",
    # application.json 是跨分支共享的应用配置 + 分支表，每次发布后前端又会写入
    # commitSha，留下未提交改动挡住后续 checkout -b。它不是用户维护的业务代码，
    # 不应进 git。AGENTS.md 相反：必须进 git（按分支隔离），见 publish_version。
    ".devagentstudio/application.json",
    # artifacts/ 是构建调度的内容寻址材料库（artifacts/sha256/<hash>.json）。
    # 一次构建会写几十到上百个小文件，累积数轮迭代后总量爆炸，曾触发码云推送限制；
    # 它是工作区本地的执行缓存，被 checkpoint 通过 $artifact 占位符引用，
    # 磁盘上不能删，但也不该进 git。这条 pattern 让旧工作区在下次发布时把
    # artifacts/ 加进 .gitignore，配套 _unstage_runtime_artifacts 把暂存条目兜底移除。
    ".devagentstudio/artifacts/",
    ".devagentstudio/observability/",
    # 平台落盘的会话上下文调试文件（超长 prompt 的转录），写在**工作区根目录**。
    # 它不是用户维护的业务代码；正文里含 Markdown 硬换行的行尾空格，一旦被
    # `git add -A` 暂存，提交前的 `git diff --check` 会因 trailing whitespace 失败，
    # 表现为"代码尚未自动保存"却看不出原因。文件本身保留在工作区供排查，只是不进 git。
    "conversation_history/",
    ".DS_Store",
)


def _ensure_dependencies_ignored(repository_root: Path) -> None:
    """确保 .gitignore 包含依赖/构建产物排除项；缺失则追加，不动已有内容。

    旧工作区 baseline 的 .gitignore 只排了 .devagentstudio 运行时目录，没排
    node_modules 等。逐条检查所需 pattern 是否已存在（按行精确匹配），缺的追加
    到文件末尾；已有则跳过保持幂等。
    """

    gitignore = repository_root / ".gitignore"
    try:
        existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    except OSError:
        return
    existing_lines = {line.strip() for line in existing.splitlines()}
    missing = [pattern for pattern in _REQUIRED_GITIGNORE_PATTERNS if pattern not in existing_lines]
    if not missing:
        return
    # 追加到文件末尾，保留原内容；若原文件非空且末行没换行，先补一个换行。
    separator = "" if not existing or existing.endswith("\n") else "\n"
    try:
        with gitignore.open("a", encoding="utf-8") as handle:
            handle.write(separator + "\n".join(missing) + "\n")
    except OSError:
        # 写不进去不阻塞发布——git add 仍会带 node_modules，可能慢但不至于失败。
        # 只在 stderr 留一句提示，便于排查"为什么这次发布还是很慢"。
        import sys

        print(f"[version_publish] 无法更新 .gitignore 排除依赖目录：{gitignore}", file=sys.stderr)


# 平台运行时文件：application.json 是应用配置 + 分支表，跨所有分支共享（分支表
# 应始终反映"当前最新"，切到历史分支时不该被切回旧版本）。每次发布后前端会写入
# commitSha，留下未提交改动挡住后续 checkout -b。
# AGENTS.md 相反：必须进 git（按分支隔离），不能从这里移除。
_PLATFORM_STATE_FILES = (
    ".devagentstudio/application.json",
)


def _ensure_platform_state_untracked(repository_root: Path) -> None:
    """把 application.json 从 git 索引中移除，让它回到未追踪状态。

    这个文件在旧工作区已经被 `git add -A` 提交进历史。仅写 .gitignore 不会
    生效（gitignore 只对未追踪文件生效）—— 必须 `git rm --cached` 把它从索引
    移除，之后工作区的修改就不会再出现在 git status 里。

    本函数幂等：文件本就未追踪时 `git rm --cached` 会报错，但 `--ignore-unmatch`
    让其静默成功。失败也不阻断发布。
    """

    result = _run_git(
        repository_root,
        ["rm", "-r", "--cached", "--ignore-unmatch", *_PLATFORM_STATE_FILES],
    )
    if result.returncode != 0:
        import sys

        print(
            f"[version_publish] 无法把 application.json 从 git 索引移除：{result.stderr or result.stdout}",
            file=sys.stderr,
        )


def _resolve_workspace_root(value: str) -> Path:
    """解析并校验版本发布指定的工作区根目录。"""

    root = Path(value).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise VersionPublishError("工作目录不存在或不是文件夹。")
    return root


def _resolve_repository_root(workspace_root: Path) -> Path:
    """要求工作区本身就是 Git 根目录。"""

    if not shutil.which("git"):
        raise VersionPublishError("未检测到 Git，无法发布版本。")
    completed = _run_git(workspace_root, ["rev-parse", "--show-toplevel"])
    if completed.returncode != 0:
        raise VersionPublishError("当前工作目录还不是 Git 仓库。")
    repository_root = Path(completed.stdout.strip()).resolve()
    if repository_root != workspace_root:
        raise VersionPublishError("工作区必须使用自己的 Git 仓库，不能提交到父目录仓库。")
    return repository_root


def _read_head(repository_root: Path) -> str:
    """读取当前 HEAD；未建立基线时返回占位值。"""

    completed = _run_git(repository_root, ["rev-parse", "HEAD"])
    return completed.stdout.strip() if completed.returncode == 0 else "UNBORN"


def _read_branch(repository_root: Path) -> str:
    """读取当前分支名称，detached HEAD 时回退 main。"""

    completed = _run_git(repository_root, ["branch", "--show-current"])
    branch = completed.stdout.strip() if completed.returncode == 0 else ""
    return branch or "main"


def _has_staged_changes(repository_root: Path) -> bool:
    """检查暂存区是否有待提交内容。"""

    completed = _run_git(repository_root, ["diff", "--cached", "--quiet"])
    # git diff --cached --quiet 退出码 1 表示有差异，0 表示无差异。
    return completed.returncode == 1


def _ensure_remote(repository_root: Path, name: str, url: str) -> None:
    """配置或更新临时 remote 指向带认证的远程地址。"""

    existing = _run_git(repository_root, ["remote"])
    if name in existing.stdout.split():
        _run_git_checked(
            repository_root, ["remote", "set-url", name, url], "无法更新远程仓库地址"
        )
    else:
        _run_git_checked(
            repository_root, ["remote", "add", name, url], "无法配置远程仓库"
        )


def build_authenticated_remote_url(repo_url: str) -> str:
    """把 repo_url 变成可推送的远端地址。

    远端分支动作（services/repository_branch.py）与版本发布共用这一处地址拼装，
    避免两份实现各自处理凭证。凭证来源由 services/git_credentials 决定：
    helper 模式下原样返回，认证交给本机 git 凭证助手；env 模式下注入 .env 里的
    用户名与 token。
    """

    if uses_local_credentials():
        # URL 里一旦内嵌用户名，git 就不再询问本机凭证助手 —— 这正是 helper 模式要避免的。
        # 同时原始地址也不会把 token 写进工作区的 .git/config。
        return repo_url

    username = os.getenv("DEVAGENTSTUDIO_GIT_USERNAME", "").strip()
    token = os.getenv("DEVAGENTSTUDIO_GIT_TOKEN", "").strip()
    if not username or not token:
        raise VersionPublishError(
            "未配置 Git 凭证，请在 .env 设置 DEVAGENTSTUDIO_GIT_USERNAME 与 DEVAGENTSTUDIO_GIT_TOKEN。"
        )

    parsed = urlparse(repo_url)
    if not parsed.scheme or not parsed.hostname:
        raise VersionPublishError(f"仓库地址格式无效：{repo_url}")

    # 重组为 https://username:token@host/path
    netloc = f"{username}:{token}@{parsed.hostname}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))


def _run_git(
    repository_root: Path,
    arguments: list[str],
    *,
    timeout: int = 15,
) -> subprocess.CompletedProcess[str]:
    """以固定参数和超时执行无 shell 的 Git 子命令。

    超时强杀后清理 `.git/index.lock`：`workspace_process_registry` 在超时时会
    force-kill 子进程，git 来不及走 atexit 清理，残留 lock 会让下一次 add/commit
    报 "Unable to create ... index.lock: File exists"。lock 只在进程活着时有意义，
    进程已死则锁是死的，删掉安全。
    """

    try:
        return workspace_process_registry.run(
            ["git", *arguments],
            workspace=repository_root,
            cwd=str(repository_root),
            # 禁用交互式提问：无 TTY 时等输入会把发布流程挂住（见 services/git_credentials）。
            env=git_env(),
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        _cleanup_stale_index_lock(repository_root)
        raise


def _cleanup_stale_index_lock(repository_root: Path) -> None:
    """删除超时被杀的 git 进程留下的 `.git/index.lock`，让下一次 add/commit 不被阻塞。"""

    lock_path = repository_root / ".git" / "index.lock"
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        # 删不掉也不掩盖原始 TimeoutExpired——下一次 git 自己会报"File exists"，
        # 日志能看到原始超时，运维按 git 提示手动清理即可。
        pass


def _run_git_checked(
    repository_root: Path,
    arguments: list[str],
    error_prefix: str,
    *,
    timeout: int = 15,
) -> str:
    """执行必须成功的 Git 子命令，并把错误转换为稳定业务异常。"""

    completed = _run_git(repository_root, arguments, timeout=timeout)
    if completed.returncode != 0:
        # 认证类失败（缺凭证 / 无权限）在原文前附上可操作提示，用户才知道该去做什么。
        raise VersionPublishError(f"{error_prefix}：{git_failure_detail(completed)}")
    return completed.stdout

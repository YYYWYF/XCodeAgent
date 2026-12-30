"""将 Git 分支检出到独立 worktree，并从该目录启动历史前后端。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePath
from typing import Any, Callable

from app.services.backend_process_registry import backend_launch_lock
from app.services.backend_project_launcher import (
    find_backend_project_root, launch_backend_project, stop_workspace_backend_project,
)
from app.services.backend_runtime_jar import BACKEND_PROCESS_FILENAME, read_backend_process_record
from app.services.frontend_project_launcher import (
    SERVER_READY_INTERVAL_SECONDS,
    _dev_server_log_is_ready,
    _dev_server_stderr_is_fatal,
    _preview_is_ready,
    _resolve_actual_preview_url,
    _resolve_reachable_preview_url,
    _running_pids,
    launch_frontend_project,
    stop_frontend_project,
)
from app.services.frontend_node_runtime import (
    FrontendNodeError, frontend_operation_lock, has_matching_frontend_dependencies,
    read_node_record, resolve_frontend_node, write_node_record,
)
from app.services.run_workers import bind_run_workers
from app.services.version_control import _run_git

ProgressCallback = Callable[[str, str, int], None]

# 物化目录放在工作区运行时目录下：`.devagentstudio/runtime/` 已被 .gitignore 排除，
# 不会污染 `git status`，且随工作区一起被清理。
REVISION_PREVIEW_ROOT = ".devagentstudio/runtime/revision-preview"
REVISION_PREVIEW_RUNTIME_SUBDIR_PREFIX = "launch-revision-"
_PREVIEW_OWNER_FILENAME = "preview-owner.json"

# 等该分支的 dev server 真正就绪的上限。比常规预览宽松：历史分支的首次启动要现编译
# 该分支的树，比"服务已经在跑"的常规场景慢。
REVISION_PREVIEW_READY_TIMEOUT_SECONDS = 120
REVISION_PREVIEW_INSTALL_TIMEOUT_SECONDS = 600

# 目录名只保留安全字符；分支名可以含 `/`（如 feature/login），不能直接当目录名。
_UNSAFE_DIR_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_REVISION_RUNTIME_SLUG = re.compile(r"[A-Za-z0-9._-]{1,60}-[0-9a-f]{8}")
_WINDOWS_EXTENDED_PATH_PREFIX = "\\\\?\\"
# Porcelain 每条记录先输出路径，再输出 HEAD 或 bare，路径本身可以包含空格和换行。
_WORKTREE_PATH_FIELD = re.compile(
    r"(?:\A|\n\n)worktree (.+?)\n(?=HEAD (?:[0-9a-f]{40}|[0-9a-f]{64})\n|bare\n)",
    re.DOTALL,
)


class RevisionPreviewError(ValueError):
    """表示历史分支预览无法安全启动。"""


def revision_preview_runtime_subdir(revision: str) -> str:
    """该分支的独立运行时目录名，用于进程登记与 PID 文件隔离。"""

    return f"{REVISION_PREVIEW_RUNTIME_SUBDIR_PREFIX}{_revision_slug(revision)}"


def _revision_slug(revision: str) -> str:
    """把 revision 压成安全且稳定的目录名片段。"""

    slug = _UNSAFE_DIR_CHARS.sub("-", str(revision or "").strip()).strip("-")
    # 极端情况下（全是非法字符）slug 可能为空，用内容哈希兜底，保证目录名非空且唯一。
    digest = hashlib.sha256(str(revision or "").encode("utf-8")).hexdigest()[:8]
    return f"{slug[:60] or 'rev'}-{digest}"


def revision_preview_dir(workspace_root: str | Path, revision: str) -> Path:
    """该分支的物化目录。"""

    root = Path(workspace_root).expanduser().resolve()
    return root / REVISION_PREVIEW_ROOT / _revision_slug(revision)


def _preview_worktree_arguments(*arguments: str) -> list[str]:
    """为 Windows 检出和清理单次启用 Git 长路径支持。"""

    config = ["-c", "core.longpaths=true"] if os.name == "nt" else []
    return [*config, "worktree", *arguments]


def _preview_cleanup_path(path: PurePath) -> str:
    """将已规范化的绝对路径转换为 Windows 文件系统可递归访问的扩展路径。"""

    value = str(path)
    if os.name != "nt" or value.startswith(_WINDOWS_EXTENDED_PATH_PREFIX):
        return value
    if value.startswith("\\\\"):
        return f"{_WINDOWS_EXTENDED_PATH_PREFIX}UNC\\{value[2:]}"
    return f"{_WINDOWS_EXTENDED_PATH_PREFIX}{value}"


def _is_preview_directory_link(path: Path) -> bool:
    """识别可能把历史目录重定向到工作区之外的链接和 Windows junction。"""

    return path.is_symlink() or path.is_junction()


def _validate_worktree_directory(target: Path) -> None:
    """拒绝在被重定向的预览根目录或分支目录中检出、停机或删除。"""

    if _is_preview_directory_link(target.parent) or _is_preview_directory_link(target):
        raise RevisionPreviewError(f"历史分支 worktree 不能经过目录链接：{target}")


def materialize_revision(workspace_root: str | Path, revision: str) -> Path:
    """把指定分支物化到独立目录，返回该目录。

    已物化且指向同一 commit 时直接复用，避免每次点预览都重建树。
    """

    root = Path(workspace_root).expanduser().resolve()
    revision = str(revision or "").strip()
    if not revision:
        raise RevisionPreviewError("缺少要预览的分支标识。")

    target = revision_preview_dir(root, revision)
    _validate_worktree_directory(target)
    expected_commit = _resolve_revision_commit(root, revision)

    if target.is_dir() and _worktree_commit(target) == expected_commit:
        return target

    # 目录缺失时仍可能有 Git 登记，只处理当前预览路径。
    if target.exists() or target.name in _registered_preview_worktrees(root):
        _remove_worktree(root, target)

    target.parent.mkdir(parents=True, exist_ok=True)
    completed = _run_git(
        root, _preview_worktree_arguments("add", "--detach", str(target), expected_commit), timeout=120,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "未知错误"
        raise RevisionPreviewError(f"无法物化分支 {revision} 的代码：{detail}")
    return target


def _resolve_revision_commit(root: Path, revision: str) -> str:
    """把 tag/分支/commit 解析成确定的 commit 哈希；不存在时报明确错误。"""

    completed = _run_git(root, ["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"])
    commit = completed.stdout.strip() if completed.returncode == 0 else ""
    if not commit:
        raise RevisionPreviewError(f"分支 {revision} 在仓库中不存在，无法预览。")
    return commit


def _worktree_commit(directory: Path) -> str:
    """读取已物化目录当前指向的 commit；不是合法 worktree 时返回空串。"""

    completed = _run_git(directory, ["rev-parse", "--verify", "--quiet", "HEAD"])
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _remove_worktree(root: Path, target: Path) -> None:
    """移除指定 Git worktree，只有本应用登记的未注册目录才允许单独删除。"""

    if not target.is_dir() and target.name not in _registered_preview_worktrees(root):
        return
    completed = _run_git(root, _preview_worktree_arguments("remove", "--force", str(target)), timeout=60)
    if completed.returncode == 0:
        return
    if target.is_dir() and target.name not in _registered_preview_worktrees(root):
        if read_node_record(_preview_owner_path(root, target)):
            # Git 即使只删掉部分文件也可能已移除登记；用扩展路径回收余下的 pnpm 目录。
            _validate_worktree_directory(target)
            try:
                shutil.rmtree(_preview_cleanup_path(target))
            except OSError as exc:
                raise RevisionPreviewError(f"无法清理历史分支 worktree：{target}。{exc}") from exc
            return
    detail = completed.stderr.strip() or completed.stdout.strip() or "未知错误"
    raise RevisionPreviewError(f"无法清理历史分支 worktree：{target}。{detail}")


def _registered_preview_worktrees(root: Path) -> set[str]:
    """查找当前工作区登记的历史 worktree，包括目录已丢失的登记。"""

    if not (root / ".git").exists():
        return set()
    # Git 2.36 才引入 -z，历史预览统一使用各版本已有的 porcelain 格式。
    result = _run_git(root, ["worktree", "list", "--porcelain"])
    if result.returncode != 0:
        raise RevisionPreviewError(f"无法读取历史预览的 Git worktree 登记：{result.stderr.strip()}")
    parent = os.path.normcase(str(root / REVISION_PREVIEW_ROOT))
    worktrees: set[str] = set()
    for field in _WORKTREE_PATH_FIELD.findall(result.stdout):
        path = Path(field)
        if os.path.normcase(str(path.parent)) == parent and _REVISION_RUNTIME_SLUG.fullmatch(path.name):
            worktrees.add(path.name)
    return worktrees


def _preview_owner_path(root: Path, target: Path) -> Path:
    """定位与前端 PID 同目录的轮次登记，使 Backend 重启后仍可校验停止请求。"""

    return root / WORKSPACE_ARTIFACT_DIR / "runtime" / (
        f"{REVISION_PREVIEW_RUNTIME_SUBDIR_PREFIX}{target.name}"
    ) / _PREVIEW_OWNER_FILENAME


def _unlink_reused_dependencies(target: Path) -> None:
    """先摘掉依赖软链再删目录。

    `node_modules` 是指向工作区的软链，删除目录本身不会跟着删目标，但先摘掉更明确 ——
    也避免 `git worktree remove` 把软链当作待清理内容处理时出现意外。
    """

    link = target / "frontend" / "node_modules"
    if link.is_symlink():
        link.unlink(missing_ok=True)


def _can_reuse_dependencies(workspace_root: Path, revision_dir: Path) -> bool:
    """工作区已装依赖且与目标分支的依赖声明一致时，可以复用。

    按 `package.json` 判定而不是锁文件：锁文件可能因为安全 override 修复而不同
    （线上 v1.0 就是这样），但声明的依赖一致就足以支撑渲染。历史预览的目的是看当时
    的界面，不是校验锁文件。
    """

    workspace_package = workspace_root / "frontend" / "package.json"
    revision_package = revision_dir / "frontend" / "package.json"
    if not workspace_package.is_file() or not revision_package.is_file():
        return False
    if not (workspace_root / "frontend" / "node_modules").is_dir():
        return False
    try:
        return workspace_package.read_bytes() == revision_package.read_bytes()
    except OSError:
        return False


def _link_reused_dependencies(workspace_root: Path, revision_dir: Path) -> bool:
    """把工作区的 node_modules 软链进物化目录，返回是否成功复用。"""

    link = revision_dir / "frontend" / "node_modules"
    source = workspace_root / "frontend" / "node_modules"
    if link.exists() or link.is_symlink():
        return link.is_symlink() and link.resolve() == source.resolve()
    try:
        link.symlink_to(source, target_is_directory=True)
    except OSError:
        return False
    return True


def start_revision_preview(
    workspace_root: str | Path,
    revision: str,
    *,
    preview_id: str,
    process_run_id: str = "",
    report_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """先清空同工作区的历史预览，再启动新轮次，失败时回收本轮目录和进程。"""

    root = Path(workspace_root).expanduser().resolve()
    revision = str(revision or "").strip()
    revision_dir = revision_preview_dir(root, revision)
    with backend_launch_lock(revision_dir.parent):
        if report_progress is not None:
            report_progress("cleanup", "正在清理上一次历史预览…", 10)
        stop_workspace_revision_previews(root)
        try:
            owner = _preview_owner_path(root, revision_dir)
            if _is_preview_directory_link(owner.parent):
                raise RevisionPreviewError(f"历史预览进程登记目录不能是目录链接：{owner.parent}")
            write_node_record(owner, {"previewId": preview_id})
            with bind_run_workers(process_run_id, str(root)):
                result = _start_revision_preview(root, revision, report_progress)
            return {**result, "previewId": preview_id}
        except Exception as exc:
            try:
                _stop_revision_directory(root, revision_dir)
                _remove_preview_parent_if_empty(revision_dir.parent)
            except (RevisionPreviewError, OSError) as cleanup_error:
                raise RevisionPreviewError(f"{exc}；回收失败：{cleanup_error}") from exc
            raise


def _start_revision_preview(
    root: Path, revision: str, report_progress: ProgressCallback | None,
) -> dict[str, Any]:
    """先启动 worktree 内的 Java 服务，再用它的实际端口启动分支前端。"""

    def report(stage: str, message: str, percent: int) -> None:
        """将本轮启动进度发给 AG-UI 调用方。"""
        if report_progress is not None:
            report_progress(stage, message, percent)

    report("materialize", f"正在准备分支 {revision} 的代码…", 20)
    revision_dir = materialize_revision(root, revision)
    server_config = None
    if find_backend_project_root(revision_dir) is not None:
        backend = launch_backend_project(
            revision_dir,
            preview_application_workspace=root,
            on_progress=lambda message: report("backend", message, 30),
        )
        port = (backend.get("server") or {}).get("port")
        if backend.get("status") != "running" or type(port) is not int or not 0 < port <= 65535:
            message = backend.get("message") or "没有获取到 Java 后端端口。"
            diagnostics = backend.get("diagnostics") or []
            excerpt = str(diagnostics[0].get("excerpt") or "")[-400:] if diagnostics else ""
            raise RevisionPreviewError(f"分支 {revision} 的 Java 后端启动失败：{message} {excerpt}".rstrip())
        server_config = _revision_frontend_config(revision_dir / "frontend", port)

    with frontend_operation_lock(root):
        try:
            node_runtime = resolve_frontend_node(root)
        except FrontendNodeError as exc:
            raise RevisionPreviewError(str(exc)) from exc
        reused = (
            _can_reuse_dependencies(root, revision_dir)
            and has_matching_frontend_dependencies(
                root / WORKSPACE_ARTIFACT_DIR / "runtime/launch", root / "frontend", node_runtime,
            )
            and _link_reused_dependencies(root, revision_dir)
        )
        if not reused:
            _unlink_reused_dependencies(revision_dir)
        if reused:
            report("install", "依赖与当前工作区一致，复用已安装的依赖。", 45)
        else:
            report("install", "正在安装该分支的依赖…", 45)

        report("launch", "正在启动该分支的前端服务…", 70)
        runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime" / revision_preview_runtime_subdir(revision)
        # 清掉上一次启动的 stdout 日志再启动：下面的地址解析是从日志里找 `Local:` 行，
        # 留着旧内容就可能解析出上一次那个已经失效的端口。
        (runtime_root / "frontend.stdout.log").unlink(missing_ok=True)
        launch = launch_frontend_project(
            root,
            project_dir=revision_dir / "frontend",
            node_runtime=node_runtime,
            runtime_subdir=revision_preview_runtime_subdir(revision),
            server_config=server_config,
            install_timeout_seconds=REVISION_PREVIEW_INSTALL_TIMEOUT_SECONDS,
            # 复用依赖时跳过安装；否则让启动器正常安装该分支的依赖。
            skip_install=reused,
            # 复用的方式是把工作区的 node_modules 软链进来，要一并告诉包管理器别去"纠正"它。
            linked_dependencies=reused,
            # 必须绕开"服务已在运行就直接复用"这条捷径。它按运行时目录里的 PID 文件判断，
            # 再探测脚本里写死的端口（本模板是 3000）—— 而那个端口是工作区预览在占着，于是
            # 只要上次留下过一个 PID 文件，这里就会把**工作区的应用**当成该分支的预览返回，
            # 界面上就又看到了当前分支。历史分支预览要的是自己那个 dev server，宁可重启。
            force_restart=True,
        )
    if str(launch.get("status") or "failed") != "running":
        raise RevisionPreviewError(
            str(launch.get("message") or "历史分支前端服务启动失败。")
        )

    # 不信启动器返回的地址。它按脚本里写死的端口（3000）做健康检查，而那个端口正是
    # 工作区预览在监听，于是检查会立刻通过、返回的还是工作区那个地址 —— 预览就又会显示
    # 当前分支。这里只认该分支自己日志里的实际监听地址（vite 在端口被占用时会递增）。
    preview_url = _await_revision_preview_url(runtime_root)
    if not preview_url:
        detail = _launch_failure_detail(runtime_root)
        raise RevisionPreviewError(f"分支 {revision} 的前端服务未就绪。{detail}")

    report("ready", "该分支的预览已就绪。", 100)
    return {
        "status": "running",
        "revision": revision,
        "preview_url": preview_url,
        "reused_dependencies": reused,
        "runtime_subdir": revision_preview_runtime_subdir(revision),
        "materialized_path": str(revision_dir),
    }


def _revision_frontend_config(frontend: Path, backend_port: int) -> Path:
    """生成仅供本轮 dev server 使用的代理配置，保留 Git 中的配置与其他代理项。"""

    source = next((
        frontend / f"{framework}.config.{extension}"
        for framework in ("rsbuild", "vite")
        for extension in ("ts", "mts", "js", "mjs", "cts", "cjs")
        if (frontend / f"{framework}.config.{extension}").is_file()
    ), None)
    if source is None:
        raise RevisionPreviewError("历史分支缺少 Rsbuild 或 Vite 配置，无法设置独立后端代理。")
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=frontend, prefix=".devagent-preview-", suffix=".mts", delete=False,
    ) as config:
        config.write(f'''import original from {json.dumps('./' + source.name)};

// 保留历史分支的构建配置，仅在预览运行时重定向业务 API。
export default async function configurePreview(env) {{
  const base = typeof original === 'function' ? await original(env) : original;
  const proxy = base.server?.proxy ?? {{}};
  if (Array.isArray(proxy)) throw new Error('历史预览需要对象形式的 API 代理配置。');
  const api = typeof proxy['/api'] === 'object' ? proxy['/api'] : {{}};
  return {{
    ...base,
    server: {{
      ...base.server,
      proxy: {{ ...proxy, '/api': {{ changeOrigin: true, ...api, target: 'http://127.0.0.1:{backend_port}' }} }},
    }},
  }};
}}
''')
        return Path(config.name)


def _await_revision_preview_url(runtime_root: Path) -> str:
    """轮询该分支自己的启动日志，返回已就绪进程的实际监听地址；超时返回空串。"""

    stdout_log = runtime_root / "frontend.stdout.log"
    stderr_log = runtime_root / "frontend.stderr.log"
    deadline = time.monotonic() + REVISION_PREVIEW_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        preview_url = _resolve_actual_preview_url(
            stdout_log=stdout_log, stdout_offset=0, fallback_url=""
        )
        running_pids = _running_pids(_runtime_pid(runtime_root))
        # 桌面后端在部分环境中无法主动访问 Renderer 启动的 loopback 端口；通用前端
        # 启动器已经使用同一受限降级：仅当本轮 PID 存活、stdout 有标准就绪标志且
        # stderr 没有致命编译错误时，才允许用日志代替 HTTP 探测。
        log_ready = bool(
            preview_url
            and running_pids
            and _dev_server_log_is_ready(stdout_log, 0)
            and not _dev_server_stderr_is_fatal(stderr_log)
        )
        reachable_url = (
            _resolve_reachable_preview_url(preview_url, probe=_preview_is_ready)
            if (preview_url and running_pids)
            else None
        )
        if preview_url and running_pids and (reachable_url is not None or log_ready):
            return reachable_url or preview_url
        # 进程已退出就不必再等：日志不会再长出新的监听地址。
        if not running_pids:
            return ""
        time.sleep(SERVER_READY_INTERVAL_SECONDS)
    return ""


def _runtime_pid(runtime_root: Path) -> list[int]:
    """读取该分支运行时目录里登记的 PID；缺失或非法时返回空列表。"""

    try:
        return [int((runtime_root / "frontend.pid").read_text(encoding="utf-8").strip())]
    except (OSError, ValueError):
        return []


def _launch_failure_detail(runtime_root: Path) -> str:
    """摘出启动日志的尾部，让失败原因能在界面上直接看到。"""

    for name in ("frontend.stderr.log", "frontend.stdout.log"):
        try:
            tail = (runtime_root / name).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if tail:
            return f"（{name} 末尾：{tail[-400:]}）"
    return ""


def stop_revision_preview(workspace_root: str | Path, revision: str, *, preview_id: str) -> dict[str, Any]:
    """停止与轮次登记匹配的历史预览，忽略已经被替换的停止请求。"""

    root = Path(workspace_root).expanduser().resolve()
    revision = str(revision or "").strip()
    target = revision_preview_dir(root, revision)
    result = {"status": "stopped", "revision": revision, "previewId": preview_id}
    with backend_launch_lock(target.parent):
        if read_node_record(_preview_owner_path(root, target)).get("previewId") == preview_id:
            _stop_revision_directory(root, target)
            _remove_preview_parent_if_empty(target.parent)
            result["removed_path"] = str(target)
    return result


def stop_workspace_revision_previews(workspace_root: str | Path) -> None:
    """按磁盘登记回收该工作区的全部历史预览，覆盖 Backend 重启前遗留的进程。"""

    root = Path(workspace_root).expanduser().resolve()
    worktrees = root / REVISION_PREVIEW_ROOT
    with backend_launch_lock(worktrees):
        targets = _revision_directories(worktrees) | _registered_preview_worktrees(root)
        targets.update(_revision_directories(worktrees.parent, prefix=REVISION_PREVIEW_RUNTIME_SUBDIR_PREFIX))
        failures: list[str] = []
        for slug in sorted(targets):
            try:
                _stop_revision_directory(root, worktrees / slug)
            except Exception as exc:
                failures.append(f"{slug}：{exc}")
        if failures:
            raise RevisionPreviewError("；".join(failures))
        _remove_preview_parent_if_empty(worktrees)
        if worktrees.exists():
            raise RevisionPreviewError(f"历史预览目录仍有未识别的内容：{worktrees}")


def _remove_preview_parent_if_empty(worktrees: Path) -> None:
    """确认没有剩余内容后删除空目录，保留外部创建的文件。"""

    if worktrees.is_dir() and not _is_preview_directory_link(worktrees) and not any(worktrees.iterdir()):
        worktrees.rmdir()


def _revision_directories(directory: Path, *, prefix: str = "") -> set[str]:
    """只使用启动器生成的分支目录标识，忽略其他运行时目录和符号链接。"""

    if _is_preview_directory_link(directory):
        raise RevisionPreviewError(f"历史预览目录不能是目录链接：{directory}")
    try:
        return {
            item.name.removeprefix(prefix)
            for item in directory.iterdir()
            if item.name.startswith(prefix)
            and _REVISION_RUNTIME_SLUG.fullmatch(item.name.removeprefix(prefix))
            and item.is_dir() and not _is_preview_directory_link(item)
        }
    except FileNotFoundError:
        return set()


def _stop_revision_directory(root: Path, target: Path) -> None:
    """在工作区锁内确认服务退出，再删除 worktree 和本轮日志目录。"""

    _validate_worktree_directory(target)
    runtime = _preview_owner_path(root, target).parent
    if runtime.resolve() != runtime:
        raise RevisionPreviewError(f"历史预览运行时目录不能经过符号链接：{runtime}")
    _stop_revision_services(root, target)
    if target.exists() or target.name in _registered_preview_worktrees(root):
        _remove_worktree(root, target)
    if runtime.is_dir():
        try:
            shutil.rmtree(_preview_cleanup_path(runtime))
        except OSError as exc:
            raise RevisionPreviewError(f"无法删除历史预览日志目录：{runtime}。{exc}") from exc


def _stop_revision_services(root: Path, target: Path) -> None:
    """仅清理该分支登记的进程，避免删掉还在运行的 Java 工作目录。"""

    runtime_subdir = f"{REVISION_PREVIEW_RUNTIME_SUBDIR_PREFIX}{target.name}"
    runtime = root / WORKSPACE_ARTIFACT_DIR / "runtime" / runtime_subdir
    if runtime.is_symlink() or (runtime / "frontend.pid").is_symlink():
        frontend = {"status": "failed", "message": f"历史预览进程登记不能是符号链接：{runtime}"}
    else:
        frontend = stop_frontend_project(root, runtime_subdir=runtime_subdir)
    backend = stop_workspace_backend_project(target)
    failures: list[str] = []
    for result in (frontend, backend):
        if result.get("status") == "failed":
            detail = (result.get("cleanup") or {}).get("error") or ""
            failures.append(f"{result['message']} {detail}".rstrip())
    if failures:
        raise RevisionPreviewError("；".join(failures))


def revision_preview_state(workspace_root: str | Path, revision: str) -> dict[str, Any]:
    """查询该分支预览的当前状态，供前端决定是否需要重新启动。

    地址来源与启动器一致：从本次启动的 stdout 日志里解析 dev server 实际监听地址
    （vite 在端口被占用时会自动递增，推算值不可靠）。不用 `preview-runtime.json` ——
    那个文件由预览协议写、字段是 camelCase，且启动路径不保证写它。
    """

    root = Path(workspace_root).expanduser().resolve()
    revision = str(revision or "").strip()
    if not revision:
        return {"status": "idle", "revision": revision}

    runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime" / revision_preview_runtime_subdir(revision)
    target = revision_preview_dir(root, revision)

    pid = 0
    try:
        pid = int((runtime_root / "frontend.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pid = 0

    preview_url = _resolve_actual_preview_url(
        stdout_log=runtime_root / "frontend.stdout.log",
        stdout_offset=0,
        fallback_url="",
    )
    # 必须确认进程还活着：日志里的地址会一直留在文件里，只看地址会把已经退出的服务
    # 报成 running，前端便不会重新拉起，用户对着一个死地址看空白。
    running = target.is_dir() and pid > 0 and bool(preview_url) and bool(_running_pids([pid]))
    if running and find_backend_project_root(target) is not None:
        try:
            record = read_backend_process_record(target / WORKSPACE_ARTIFACT_DIR / "runtime" / "launch" / BACKEND_PROCESS_FILENAME)
        except (ValueError, OSError):
            record = None
        running = record is not None and bool(_running_pids([record.pid]))
    if running and preview_url:
        reachable_url = _resolve_reachable_preview_url(preview_url, probe=_preview_is_ready)
        if reachable_url:
            preview_url = reachable_url
    return {
        "status": "running" if running else "idle",
        "revision": revision,
        "pid": pid,
        "preview_url": preview_url if running else "",
        "materialized": target.is_dir(),
    }

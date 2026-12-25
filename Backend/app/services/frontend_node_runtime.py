"""为用户工程命令解析并锁定本轮 Node 和包管理器。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from _thread import RLock
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from app.services.workspace_process_registry import workspace_process_registry
from app.utils.subprocess_output import subprocess_output_text

FRONTEND_NODE_FILE = "frontend-node.json"
FRONTEND_DEPENDENCIES_NODE_FILE = "frontend-dependencies-node.json"
_NODE_EXPRESSION = "JSON.stringify([process.execPath, process.version])"
_PROBE_TIMEOUT = 20
_REGISTRY_ENV_KEYS = ("npm_config_registry", "pnpm_config_registry", "COREPACK_NPM_REGISTRY")
_npm_user_config_lock = threading.Lock()
_operation_locks: WeakValueDictionary[str, RLock] = WeakValueDictionary()
_operation_locks_guard = threading.Lock()


class FrontendNodeError(RuntimeError):
    """表示用户工程的 Node 工具链缺失或不一致。"""


@dataclass(frozen=True)
class FrontendNodeRuntime:
    """保存本轮 Node 的真实路径、版本和独立子进程环境。"""

    executable: Path
    version: str
    source: str
    env: Mapping[str, str]

    def configure_npm_registry(self, *, workspace: Path, cwd: Path) -> FrontendNodeRuntime:
        """写入用户级 .npmrc，并将同一个源传给本轮包管理器。"""
        registry = self.env.get("DEVAGENTSTUDIO_NPM_REGISTRY", "").strip().rstrip("/")
        if not registry:
            return self

        self._write_user_npm_registry(registry, workspace=workspace, cwd=cwd)
        # Windows 环境变量名不区分大小写，先移除继承的同名配置再设置。
        registry_keys = {key.lower() for key in _REGISTRY_ENV_KEYS}
        env = {key: value for key, value in self.env.items() if key.lower() not in registry_keys}
        # pnpm 8 读取 npm 的配置，pnpm 11 读取自己的配置，Corepack 独立下载包管理器。
        env.update(dict.fromkeys(_REGISTRY_ENV_KEYS, registry))
        return replace(self, env=env)

    def _write_user_npm_registry(self, registry: str, *, workspace: Path, cwd: Path) -> None:
        """通过 npm 修改用户配置，隔离项目 .npmrc 对目标路径的影响。"""
        npm = Path(self.command("npm"))
        argv = [str(npm)]
        if sys.platform == "win32" and npm.suffix.lower() in {".cmd", ".bat"}:
            # 直接调用 npm CLI，避免 Windows 批处理解释 registry 参数中的字符。
            cli = npm.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
            if not cli.is_file():
                raise FrontendNodeError("未在当前 npm 安装中找到 npm-cli.js，无法写入用户级 .npmrc。")
            argv = [str(self.executable), str(cli)]

        env = dict(self.env)
        for key, value in self.env.items():
            if key.lower() == "npm_config_userconfig" and value and not Path(value).is_absolute():
                env[key] = str(cwd / value)
        try:
            # 同一 Backend 的不同工作区共用用户配置，避免同时读写该文件。
            with _npm_user_config_lock, TemporaryDirectory(prefix="studio-npm-config-") as directory:
                completed = workspace_process_registry.run(
                    [*argv, "config", "set", f"registry={registry}", "--location=user"],
                    workspace=workspace, cwd=directory, env=env,
                    capture_output=True, timeout=_PROBE_TIMEOUT, check=False,
                )
        except subprocess.TimeoutExpired:
            raise FrontendNodeError("写入用户级 .npmrc 超时。") from None
        except OSError:
            raise FrontendNodeError("无法执行 npm 写入用户级 .npmrc。") from None
        if completed.returncode != 0:
            raise FrontendNodeError(
                f"无法写入用户级 .npmrc（npm 退出码 {completed.returncode}）。请检查该文件的访问权限和 npm 配置。"
            )

    def evidence(self) -> dict[str, str]:
        """返回可安全记录到启动或测试证据的运行时身份。"""
        return {"path": str(self.executable), "version": self.version, "source": self.source}

    def describe(self) -> str:
        """格式化当前 Node，供诊断和运行日志使用。"""
        return f"Node {self.version} ({self.source}) {self.executable}"

    def matches(self, evidence: Any) -> bool:
        """用真实路径与完整版本匹配既有运行时证据。"""
        return (
            isinstance(evidence, dict)
            and isinstance(evidence.get("path"), str)
            and os.path.normcase(evidence["path"]) == os.path.normcase(str(self.executable))
            and evidence.get("version") == self.version
        )

    def command(self, name: str) -> str:
        """在选定 Node 的 PATH 中查找包管理器，保留其启动脚本入口。

        Corepack 会在 Node 安装目录写入 pnpm/yarn 等 shim，任何子命令都可能触发
        Corepack 联网解析版本；企业内网无法访问 registry.npmjs.org 时容易失败。
        这里跨平台扫描 PATH 中所有候选，优先返回非 Corepack shim 的真实可执行文件；
        找不到时退而返回第一个候选。
        """
        candidates = _path_commands_all(name, self.env["PATH"])
        if not candidates:
            raise FrontendNodeError(f"未找到包管理器命令：{name}。当前选择 {self.describe()}。")
        for candidate in candidates:
            if not _is_corepack_shim(candidate):
                return candidate
        return candidates[0]

    def verify(
        self, command: str | list[str], *, workspace: Path, cwd: Path,
        npx: bool = False, before_install: bool = False,
    ) -> None:
        """从包管理器的脚本环境检查实际 Node，发现被项目或启动器替换时显式失败。"""
        launcher = [command] if isinstance(command, str) else command
        args = ["--offline", "-c", f'node -p "{_NODE_EXPRESSION}"'] if npx else [
            "exec", "node", "-p", _NODE_EXPRESSION,
        ]
        try:
            if before_install and Path(launcher[0]).stem.lower() == "yarn":
                actual_path, actual_version = _probe_yarn_launcher(launcher[0], self.env, workspace, cwd)
            else:
                # pnpm 新版的 exec 默认可能安装依赖。探测时禁用，由调用方显式安装并记录日志。
                env = {**self.env, "pnpm_config_verify_deps_before_run": "false"} if before_install else self.env
                actual_path, actual_version = _probe_node([*launcher, *args], env, workspace, cwd)
        except (FrontendNodeError, OSError) as exc:
            raise FrontendNodeError(f"无法核对包管理器的 Node。当前选择 {self.describe()}。{exc}") from exc
        if not self.matches({"path": str(actual_path), "version": actual_version}):
            raise FrontendNodeError(
                f"包管理器使用 Node {actual_version} {actual_path}，与当前选择的 {self.describe()} 不一致。"
                "请检查包管理器路径及项目的 Node 版本配置。"
            )


def frontend_package_manager(cwd: Path, package_json: dict[str, Any]) -> str:
    """优先采用用户声明的受支持包管理器，否则沿用锁文件与默认值。"""
    declaration = package_json.get("packageManager")
    if isinstance(declaration, str):
        name, _, version = declaration.partition("@")
        if name in {"pnpm", "yarn"} and version:
            return name
    if (cwd / "pnpm-lock.yaml").is_file():
        return "pnpm"
    return "yarn" if (cwd / "yarn.lock").is_file() else "pnpm"


def frontend_package_manager_argv(
    node: FrontendNodeRuntime, name: str, declaration: Any, *, workspace: Path, cwd: Path,
) -> list[str]:
    """优先复用版本匹配的 pnpm，必要时用 Corepack 启动工程声明的版本。"""
    pinned = re.fullmatch(r"pnpm@(\d+\.\d+\.\d+(?:-[\w.-]+)?)(?:\+[\w.-]+)?", str(declaration or ""))
    if name != "pnpm" or pinned is None:
        return [node.command(name)]
    expected = pinned[1]
    actual = "不可用"
    try:
        command = node.command(name)
        completed = workspace_process_registry.run(
            [command, "--version"], workspace=workspace, cwd=cwd, env=node.env,
            capture_output=True, timeout=_PROBE_TIMEOUT, check=False,
        )
        if completed.returncode == 0:
            versions = subprocess_output_text(completed.stdout).strip().splitlines()
            actual = versions[-1] if versions else actual
            if actual == expected:
                return [command]
    except (OSError, FrontendNodeError, subprocess.TimeoutExpired):
        pass
    try:
        return [node.command("corepack"), pinned[0]]
    except FrontendNodeError as exc:
        raise FrontendNodeError(
            f"工程要求 pnpm {expected}，当前 pnpm {actual}。请在 {node.describe()} 环境提供该版本或 Corepack。"
        ) from exc


def resolve_frontend_node(workspace: Path) -> FrontendNodeRuntime:
    """按 Windows NVM、POSIX NVM、继承的 PATH 或 Linux 常见安装目录锁定一次操作的 Node。"""
    env = dict(os.environ)
    windows = sys.platform == "win32"
    nvm_key = "NVM_SYMLINK" if windows else "NVM_BIN"
    configured = env.get(nvm_key, "")
    node_name = "node.exe" if windows else "node"
    source = nvm_key if configured else "PATH"
    if configured:
        candidate = Path(configured) / node_name
        if not candidate.is_absolute() or not candidate.is_file():
            raise FrontendNodeError(f"{nvm_key} 指向的 Node 无效：{candidate}。请先执行 nvm use 选择已安装版本。")
    else:
        located = _path_command(node_name, env.get("PATH", os.defpath))
        if located:
            candidate = Path(located)
        elif sys.platform == "linux":
            fallback = _scan_linux_node_candidates()
            if fallback is None:
                raise FrontendNodeError("未在 PATH 中找到 Node。请安装 Node 或使用 nvm use 选择已安装版本。")
            candidate = fallback
            source = "LINUX_FALLBACK"
        else:
            raise FrontendNodeError("未在 PATH 中找到 Node。请安装 Node 或使用 nvm use 选择已安装版本。")
    try:
        executable = candidate.resolve(strict=True)
        actual_path, version = _probe_node([str(executable), "-p", _NODE_EXPRESSION], env, workspace, workspace)
    except (OSError, RuntimeError) as exc:
        raise FrontendNodeError(f"无法使用 {source} 选择的 Node {candidate}。{exc}") from exc
    if configured and actual_path != executable:
        raise FrontendNodeError(f"{nvm_key} 选择的 Node {executable} 实际转发到 {actual_path}。请检查 nvm 配置。")

    # Windows 的 NVM 链接会随 nvm use 变化，子进程只保留选定版本的真实目录。
    excluded = {os.path.normcase(str(actual_path.parent))}
    if configured:
        excluded.add(os.path.normcase(os.path.normpath(configured)))
    entries = env.get("PATH", os.defpath).split(os.pathsep)
    extra_entries = _linux_extra_package_manager_dirs(env) if sys.platform == "linux" else []
    merged_entries: list[str] = [str(actual_path.parent)]
    seen = {os.path.normcase(os.path.normpath(str(actual_path.parent)))}
    for entry in [*entries, *extra_entries]:
        cleaned = entry.strip('"') if windows else entry
        if not cleaned:
            continue
        key = os.path.normcase(os.path.normpath(cleaned))
        if key in excluded or key in seen:
            continue
        seen.add(key)
        merged_entries.append(entry)
    env["PATH"] = os.pathsep.join(merged_entries)
    return FrontendNodeRuntime(actual_path, version, source, env)


def _path_command(name: str, path: str) -> str | None:
    """在 Windows 只按指定 PATH 查询，避免 shutil.which 额外搜索 Studio 工作目录。"""
    if sys.platform != "win32":
        return shutil.which(name, path=path)
    for entry in path.split(os.pathsep):
        if entry:
            command = shutil.which(str(Path(entry.strip('"')).absolute() / name))
            if command:
                return command
    return None


def _path_commands_all(name: str, path: str) -> list[str]:
    """按 PATH 顺序收集所有命中该命令的候选路径，跨平台支持跳过 Corepack shim。"""
    seen: set[str] = set()
    candidates: list[str] = []
    if sys.platform == "win32":
        for entry in path.split(os.pathsep):
            if not entry:
                continue
            command = shutil.which(str(Path(entry.strip('"')).absolute() / name))
            if command:
                key = os.path.normcase(command)
                if key not in seen:
                    seen.add(key)
                    candidates.append(command)
        return candidates
    for entry in path.split(os.pathsep):
        if not entry:
            continue
        command = shutil.which(name, path=entry)
        if command:
            key = os.path.normcase(command)
            if key not in seen:
                seen.add(key)
                candidates.append(command)
    return candidates


def _is_corepack_shim(command: str) -> bool:
    """识别 Corepack 生成的 pnpm/yarn shim，避免内网环境触发外网下载。"""
    target = Path(command)
    if sys.platform != "win32":
        try:
            # POSIX 上 Corepack shim 通常是软链到 node_modules/corepack/dist/*.js 或小型脚本。
            if target.is_symlink() and "corepack" in str(target.resolve()).lower():
                return True
            raw = target.read_bytes()[:2048]
            if raw.startswith(b"\x7fELF") or raw.startswith((b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")):
                return False
            return "corepack" in raw.decode("utf-8", errors="ignore").lower()
        except OSError:
            return False
    try:
        head = target.read_text(encoding="utf-8", errors="ignore")[:2048]
    except OSError:
        return False
    return "corepack" in head.lower()


def _scan_linux_node_candidates() -> Path | None:
    """在 Linux 常见安装目录（nvm、fnm、~/opt、/usr/local、/opt）兜底定位 Node，优先 20.19~22。"""
    home = Path.home()
    candidates: list[Path] = []
    nvm_root = home / ".nvm"
    default_alias = nvm_root / "alias" / "default"
    if default_alias.is_file():
        try:
            alias_value = default_alias.read_text(encoding="utf-8", errors="ignore").strip().lstrip("v")
        except OSError:
            alias_value = ""
        if alias_value:
            for match in sorted((nvm_root / "versions" / "node").glob(f"v{alias_value}*/bin/node"), reverse=True):
                if match.is_file() and os.access(match, os.X_OK):
                    candidates.append(match)
    for pattern_root, pattern in (
        (nvm_root / "versions" / "node", "v*/bin/node"),
        (home / ".fnm", "aliases/default/bin/node"),
        (home / ".local" / "share" / "fnm", "aliases/default/bin/node"),
        (home / "opt", "*node*/bin/node"),
        (Path("/usr/local"), "*node*/bin/node"),
        (Path("/opt"), "*node*/bin/node"),
    ):
        if not pattern_root.is_dir():
            continue
        for match in sorted(pattern_root.glob(pattern), reverse=True):
            if match.is_file() and os.access(match, os.X_OK) and match not in candidates:
                candidates.append(match)
    for direct in (Path("/usr/local/bin/node"), Path("/usr/bin/node")):
        if direct.is_file() and os.access(direct, os.X_OK) and direct not in candidates:
            candidates.append(direct)
    if not candidates:
        return None
    # 优先选择满足模板引擎区间（>=20.19 <23）的版本目录。
    preferred = [path for path in candidates if _is_preferred_node_dir(path.parent.parent.name)]
    return preferred[0] if preferred else candidates[0]


def _is_preferred_node_dir(directory_name: str) -> bool:
    """判断目录名中的 Node 主次版本是否落在模板推荐区间（20.19+ 至 22.x）。"""
    match = re.search(r"v?(\d+)\.(\d+)(?:\.(\d+))?", directory_name)
    if not match:
        return False
    major, minor = int(match.group(1)), int(match.group(2))
    return (major == 20 and minor >= 19) or (21 <= major < 23)


def _linux_extra_package_manager_dirs(env: Mapping[str, str]) -> list[str]:
    """收集 Linux 用户级全局包管理器目录（仅追加实际存在的目录）。"""
    home = Path.home()
    candidates = [
        Path(env["PNPM_HOME"]).expanduser() if env.get("PNPM_HOME", "").strip() else None,
        home / ".local" / "share" / "pnpm",
        home / ".npm-global" / "bin",
        home / ".volta" / "bin",
        home / ".local" / "bin",
    ]
    return [str(path) for path in candidates if path is not None and path.is_dir()]


def _probe_yarn_launcher(
    command: str, env: Mapping[str, str], workspace: Path, cwd: Path,
) -> tuple[Path, str]:
    """Yarn exec 需要可用的依赖状态，安装前先检查 Yarn 启动脚本实际调用的 Node。"""
    with TemporaryDirectory(prefix="studio-node-") as directory:
        probe = Path(directory) / "probe.cjs"
        probe.write_text(
            f"require('fs').writeSync(1, {_NODE_EXPRESSION} + '\\n'); process.exit(0);",
            encoding="utf-8",
        )
        quoted_probe = json.dumps(probe.as_posix(), ensure_ascii=False)
        node_options = f'{env.get("NODE_OPTIONS", "")} --require {quoted_probe}'.strip()
        return _probe_node([command, "--version"], {**env, "NODE_OPTIONS": node_options}, workspace, cwd)


def _probe_node(
    argv: list[str], env: Mapping[str, str], workspace: Path, cwd: Path,
) -> tuple[Path, str]:
    """读取短命令返回的实际 Node 路径与版本，并复用工作区进程取消边界。"""
    try:
        completed = workspace_process_registry.run(
            argv, workspace=workspace, cwd=str(cwd), env=env, capture_output=True,
            timeout=_PROBE_TIMEOUT, check=False,
        )
        if completed.returncode != 0:
            detail = (subprocess_output_text(completed.stderr) or subprocess_output_text(completed.stdout)).strip()
            raise FrontendNodeError(detail[-1200:] or f"Node 探测退出码 {completed.returncode}。")
        lines = subprocess_output_text(completed.stdout).strip().splitlines()
        path, version = json.loads(lines[-1]) if lines else (None, None)
        if not isinstance(path, str) or not isinstance(version, str) or not re.fullmatch(r"v\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version):
            raise ValueError("Node 探测结果无效")
        return Path(path).resolve(strict=True), version
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise FrontendNodeError(f"Node 探测失败。{exc}") from exc


def read_node_record(path: Path) -> dict[str, Any]:
    """读取本轮前端进程或依赖安装的运行时记录。"""
    try:
        if path.is_symlink():
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_node_record(path: Path, value: dict[str, Any]) -> None:
    """原子写入运行时记录，避免并发读取看到半份证据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".frontend-node-{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def has_matching_frontend_dependencies(runtime_root: Path, cwd: Path, node: FrontendNodeRuntime) -> bool:
    """验证已安装依赖属于相同工程和 Node。"""
    return node.matches(frontend_dependencies_node(runtime_root, cwd))


def frontend_dependencies_node(runtime_root: Path, cwd: Path) -> dict[str, Any] | None:
    """读取当前工程最近一次成功安装依赖所使用的 Node。"""
    record = read_node_record(runtime_root / FRONTEND_DEPENDENCIES_NODE_FILE)
    node = record.get("nodeRuntime")
    return node if record.get("cwd") == str(cwd) and isinstance(node, dict) else None


def record_frontend_dependencies(runtime_root: Path, cwd: Path, node: FrontendNodeRuntime | None) -> None:
    """安装前清除旧证据，安装和 Node 校验通过后才发布新证据。"""
    path = runtime_root / FRONTEND_DEPENDENCIES_NODE_FILE
    if node is None:
        path.unlink(missing_ok=True)
    else:
        write_node_record(path, {"cwd": str(cwd), "nodeRuntime": node.evidence()})


def frontend_build_check(state: dict[str, Any]) -> dict[str, Any]:
    """读取本轮前端构建事实，供独立性能检查核对 Node。"""
    return next(
        (item for item in state.get("test_results", [])
         if isinstance(item, dict) and item.get("id") == "frontend_build"),
        {},
    )


def frontend_operation_lock(workspace: Path) -> RLock:
    """串行化同一工作区的安装与使用，防止另一轮覆盖依赖证据。"""
    key = os.path.normcase(str(workspace.resolve()))
    with _operation_locks_guard:
        lock = _operation_locks.get(key)
        if lock is None:
            lock = RLock()
            _operation_locks[key] = lock
        return lock

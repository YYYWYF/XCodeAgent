"""统一解析后端构建与启动所需的 JDK 和 Maven 命令及一致环境变量。"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

_MAVEN_HOME_ENV_KEYS = ("MAVEN_HOME", "M2_HOME", "MVN_HOME")
_JDK8_NAME_PATTERN = re.compile(r"(?:^|[^0-9])(?:1\.8|jdk-?8|java-?8)(?:[^0-9]|$)", re.IGNORECASE)


def resolve_java_command(
    env: Mapping[str, str] | None = None,
    *,
    which_fn=shutil.which,
) -> tuple[str | None, dict[str, str]]:
    """优先按 JAVA_HOME、PATH 和 Linux 常见安装目录定位 java，并返回补齐后的环境变量。"""

    resolved_env = dict(os.environ if env is None else env)
    current_path = resolved_env.get("PATH", "")
    prefix_dirs: list[str] = []
    suffix_dirs: list[str] = []

    java_home = resolved_env.get("JAVA_HOME", "").strip()
    if java_home:
        java_bin = Path(java_home).expanduser() / "bin"
        if java_bin.is_dir() and (sys.platform == "linux" or not _path_contains(current_path, str(java_bin))):
            # Linux 下将 JAVA_HOME/bin 置于搜索路径最前，避免系统自带 OpenJDK 11 抢占模板要求的 JDK 8。
            prefix_dirs.append(str(java_bin))

    if sys.platform == "linux":
        suffix_dirs.extend(_scan_linux_java_dirs())

    search_path = _compose_search_path(current_path, prefix_dirs, suffix_dirs)
    located = _call_which(which_fn, "java", search_path, current_path)
    if not located:
        return None, resolved_env

    candidate = Path(located)
    if candidate.is_absolute() and candidate.parent.is_dir():
        if not _path_contains(current_path, str(candidate.parent)):
            resolved_env["PATH"] = _prepend_path(current_path, str(candidate.parent))
        elif prefix_dirs and os.path.normcase(os.path.normpath(str(candidate.parent))) == os.path.normcase(
            os.path.normpath(prefix_dirs[0])
        ):
            resolved_env["PATH"] = _prepend_path(current_path, str(candidate.parent))
        _ensure_java_home(resolved_env, candidate)
    return located, resolved_env


def resolve_maven_command(
    backend_root: Path,
    env: Mapping[str, str] | None = None,
    *,
    which_fn=shutil.which,
) -> tuple[str | None, dict[str, str]]:
    """优先使用可用的项目 Maven wrapper，再依次检查 MAVEN_HOME/M2_HOME、PATH 和 Linux 常见安装目录。"""

    resolved_env = dict(os.environ if env is None else env)
    wrapper = _usable_maven_wrapper(backend_root)
    if wrapper is not None:
        return str(wrapper), resolved_env

    current_path = resolved_env.get("PATH", "")
    prefix_dirs: list[str] = []
    suffix_dirs: list[str] = []

    for home_key in _MAVEN_HOME_ENV_KEYS:
        maven_home = resolved_env.get(home_key, "").strip()
        if not maven_home:
            continue
        maven_bin = Path(maven_home).expanduser() / "bin"
        if maven_bin.is_dir() and not _path_contains(current_path, str(maven_bin)):
            prefix_dirs.append(str(maven_bin))

    if sys.platform == "linux":
        suffix_dirs.extend(_scan_linux_maven_dirs())

    search_path = _compose_search_path(current_path, prefix_dirs, suffix_dirs)
    located = _call_which(which_fn, "mvn", search_path, current_path)
    if not located:
        return None, resolved_env

    candidate = Path(located)
    if candidate.is_absolute() and candidate.parent.is_dir() and not _path_contains(current_path, str(candidate.parent)):
        resolved_env["PATH"] = _prepend_path(current_path, str(candidate.parent))
    return located, resolved_env


def resolve_backend_toolchain(
    backend_root: Path,
    env: Mapping[str, str] | None = None,
    *,
    which_fn=shutil.which,
) -> tuple[str | None, str | None, dict[str, str]]:
    """同时解析 Maven 与 Java 命令，确保构建与启动共享一致的 JAVA_HOME 和 PATH。"""

    maven_command, merged_env = resolve_maven_command(backend_root, env, which_fn=which_fn)
    java_command, merged_env = resolve_java_command(merged_env, which_fn=which_fn)
    return maven_command, java_command, merged_env


def _call_which(which_fn, name: str, search_path: str, baseline_path: str) -> str | None:
    """仅当搜索路径超出当前默认 PATH 时传递 path 参数，保持与既有测试桩的调用形态一致。"""

    if search_path == baseline_path and baseline_path == os.environ.get("PATH", ""):
        return which_fn(name)
    try:
        return which_fn(name, path=search_path)
    except TypeError:
        return which_fn(name)


def _compose_search_path(current_path: str, prefix_dirs: list[str], suffix_dirs: list[str]) -> str:
    """按前缀目录、当前 PATH、兜底目录的顺序去重拼接查找路径。"""

    if not prefix_dirs and not suffix_dirs:
        return current_path
    seen: set[str] = set()
    entries: list[str] = []
    for raw in (*prefix_dirs, *current_path.split(os.pathsep), *suffix_dirs):
        cleaned = raw.strip('"') if os.name == "nt" else raw
        if not cleaned:
            continue
        key = os.path.normcase(os.path.normpath(cleaned))
        if key in seen:
            continue
        seen.add(key)
        entries.append(raw)
    return os.pathsep.join(entries)


def _path_contains(current_path: str, directory: str) -> bool:
    """判断目录是否已存在于 PATH 字符串中。"""

    target = os.path.normcase(os.path.normpath(directory))
    for entry in current_path.split(os.pathsep):
        cleaned = entry.strip('"') if os.name == "nt" else entry
        if cleaned and os.path.normcase(os.path.normpath(cleaned)) == target:
            return True
    return False


def _usable_maven_wrapper(backend_root: Path) -> Path | None:
    """校验项目自带的 Maven wrapper；POSIX 下拒绝 CRLF shebang 并在缺执行位时自动补权。"""

    if os.name == "nt":
        wrapper = backend_root / "mvnw.cmd"
        return wrapper if wrapper.is_file() else None

    wrapper = backend_root / "mvnw"
    if not wrapper.is_file() or wrapper.is_symlink():
        return None
    try:
        # Windows 检出的 mvnw 若携带 CRLF 行尾，Linux 执行时会报 `/bin/sh^M: bad interpreter`。
        first_line = wrapper.read_bytes().splitlines(keepends=True)[:1]
        if first_line and first_line[0].endswith(b"\r\n"):
            return None
        if not os.access(wrapper, os.X_OK):
            wrapper.chmod(wrapper.stat().st_mode | 0o100)
        return wrapper if os.access(wrapper, os.X_OK) else None
    except OSError:
        return None


def _is_executable_file(path: Path) -> bool:
    """确认路径是普通可执行文件（Windows 检查文件存在，POSIX 检查执行权限）。"""

    try:
        if not path.is_file():
            return False
        return True if os.name == "nt" else os.access(path, os.X_OK)
    except OSError:
        return False


def _ensure_java_home(env: dict[str, str], java_path: Path) -> None:
    """当环境未配置有效 JAVA_HOME 时，从真实 java 可执行路径反推 JAVA_HOME。"""

    existing = env.get("JAVA_HOME", "").strip()
    if existing and (Path(existing).expanduser() / "bin").is_dir():
        return
    try:
        resolved = java_path.resolve(strict=True)
    except OSError:
        resolved = java_path
    if resolved.parent.name == "bin":
        candidate_home = resolved.parent.parent
        # JRE 位于 <jdk>/jre/bin/java 时向上取 JDK 根目录。
        if candidate_home.name == "jre" and (candidate_home.parent / "bin").is_dir():
            candidate_home = candidate_home.parent
        env["JAVA_HOME"] = str(candidate_home)


def _prepend_path(current_path: str, directory: str) -> str:
    """将工具 bin 目录前置并去重，保证优先命中已解析版本。"""

    normalized = os.path.normcase(os.path.normpath(directory))
    entries = [entry for entry in current_path.split(os.pathsep) if entry]
    filtered = [
        entry
        for entry in entries
        if os.path.normcase(os.path.normpath(entry.strip('"'))) != normalized
    ]
    return os.pathsep.join([directory, *filtered])


def _scan_linux_java_dirs() -> list[str]:
    """在 Linux 常见安装目录与用户 opt 目录中兜底扫描 JDK bin 目录，优先排列 JDK 8。"""

    search_roots = (
        Path.home() / "opt",
        Path("/usr/lib/jvm"),
        Path("/opt"),
        Path("/usr/local"),
    )
    candidates: list[Path] = []
    for base in search_roots:
        if not base.is_dir():
            continue
        for pattern in ("*jdk*/bin/java", "*java*/bin/java", "*/bin/java"):
            for candidate in sorted(base.glob(pattern)):
                if _is_executable_file(candidate) and candidate not in candidates:
                    candidates.append(candidate)
    jdk8 = [str(path.parent) for path in candidates if _JDK8_NAME_PATTERN.search(str(path.parent.parent))]
    others = [str(path.parent) for path in candidates if str(path.parent) not in jdk8]
    return [*jdk8, *others]


def _scan_linux_maven_dirs() -> list[str]:
    """在 Linux 常见安装目录与用户 opt 目录（如 ~/opt/apache-maven-*）中兜底扫描 Maven bin 目录。"""

    search_roots = (
        Path.home() / "opt",
        Path("/opt"),
        Path("/usr/local"),
        Path("/usr/share"),
    )
    dirs: list[str] = []
    for base in search_roots:
        if not base.is_dir():
            continue
        for pattern in ("*maven*/bin/mvn", "mvn*/bin/mvn"):
            for candidate in sorted(base.glob(pattern), reverse=True):
                if _is_executable_file(candidate):
                    parent = str(candidate.parent)
                    if parent not in dirs:
                        dirs.append(parent)
    return dirs

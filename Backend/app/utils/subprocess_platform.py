from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from typing import Any


WINDOWS_CREATE_NEW_PROCESS_GROUP = int(
    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
)
WINDOWS_CREATE_NO_WINDOW = int(
    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
)


def sanitized_subprocess_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """清理 Linux PyInstaller 注入的动态库路径，避免外部工具加载冻结内置共享库。"""

    resolved = dict(os.environ if env is None else env)
    if sys.platform != "linux" or not getattr(sys, "frozen", False):
        return resolved
    # PyInstaller Linux bootloader 启动时会覆盖 LD_LIBRARY_PATH，并把原值备份至 LD_LIBRARY_PATH_ORIG。
    original_ld_path = resolved.get("LD_LIBRARY_PATH_ORIG")
    if original_ld_path is not None:
        resolved["LD_LIBRARY_PATH"] = original_ld_path
    else:
        resolved.pop("LD_LIBRARY_PATH", None)
    return resolved


def apply_sanitized_subprocess_env(kwargs: dict[str, Any]) -> None:
    """仅在 Linux 冻结后端中净化 Popen/run 的 env，避免影响其他平台的调用约定。"""

    if sys.platform == "linux" and getattr(sys, "frozen", False):
        kwargs["env"] = sanitized_subprocess_env(kwargs.get("env"))


def preview_process_creation_options(platform_name: str | None = None) -> dict[str, Any]:
    """为长期预览服务构造跨平台且不污染宿主控制台的启动参数。"""

    current_platform = platform_name or os.name
    if current_platform == "nt":
        # Windows 的 start_new_session 参数不会创建进程组；显式隔离控制台，
        # 防止 pnpm、Node 或 Java 的控制信号传播到 DevAgent Studio 后端。
        return {
            "creationflags": (
                WINDOWS_CREATE_NEW_PROCESS_GROUP | WINDOWS_CREATE_NO_WINDOW
            )
        }
    # macOS/POSIX 保留现有进程组继承语义，应用退出时仍可统一回收。
    return {}

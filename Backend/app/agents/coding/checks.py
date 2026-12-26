"""Coding Agent 的按需检查仅运行当前工程的固定验证命令。"""

import shutil
import subprocess
from typing import Literal

from langchain_core.tools import ToolException, tool

from app.services.integration_test_runner import _find_frontend_package, _maven_command
from app.services.preview_diagnostics import sanitize_diagnostic_text
from app.services.workspace_process_registry import workspace_process_registry

from .files import CodingFiles


def verification_tool(files: CodingFiles):
    """禁止自由命令，使用运行注册表管理超时、取消和项目目录。"""

    @tool
    def run_check(check: Literal["typecheck", "build", "test", "maven_compile", "maven_test"]) -> str:
        """仅用于中途诊断、用户指定或平台未覆盖的必要检查（如 Maven 编译）。前端收尾类型检查和构建由平台统一执行。最长 120 秒。"""
        with files.lock:
            files.require_active()
            layer = "backend" if check.startswith("maven_") else "frontend"
            if layer not in files.roots:
                raise ToolException("工程不在当前允许操作的范围。")
            cwd = files.resolve(layer, directory=True)
            if layer == "backend":
                files.resolve("backend/pom.xml")
                command = _maven_command(cwd)
                if not (cwd / "pom.xml").is_file() or not command:
                    raise ToolException("当前工程缺少 Maven 或 pom.xml。")
                if any((cwd / script).is_symlink() for script in ("mvnw", "mvnw.cmd")):
                    raise ToolException("不执行链接脚本。")
                args = [*command, "-B", "test" if check == "maven_test" else "compile"]
            else:
                files.resolve("frontend/package.json")
                package = _find_frontend_package(files.root)
                if not package or package.cwd.resolve() != cwd.resolve():
                    raise ToolException("未找到当前工程 package.json。")
                manager = shutil.which(package.package_manager)
                if not manager:
                    raise ToolException("未安装工程指定的包管理器。")
                if check == "typecheck":
                    args = [manager, "exec", "tsc", "-b"]
                elif check in (package.package_json.get("scripts") or {}):
                    args = [manager, "run", check]
                else:
                    raise ToolException("工程未声明该验证脚本。")
            try:
                result = workspace_process_registry.run(
                    args, workspace=files.root, cwd=cwd, timeout=120, shell=False,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    stdin=subprocess.DEVNULL,
                )
            except subprocess.TimeoutExpired as exc:
                raise ToolException("检查超过 120 秒，已终止。") from exc
            output = sanitize_diagnostic_text(f"{result.stdout}\n{result.stderr}").replace(str(files.root), ".")
            if len(output) > 6000:
                output = output[:3000] + "\n…\n" + output[-3000:]
            if result.returncode:
                raise ToolException(f"检查失败，退出码 {result.returncode}\n{output}")
            return f"检查通过\n{output}"

    return run_check

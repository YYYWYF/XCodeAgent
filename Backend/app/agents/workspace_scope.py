from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Literal

from app.agents.auto_dedup_backend import AutoDedupFilesystemBackend
from deepagents.backends import CompositeBackend, StateBackend
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.permissions import FilesystemPermission

from app.services.agent_memory_runtime import AGENT_MEMORY_VIRTUAL_ROOT
from app.services.builtin_skills import (
    BUILTIN_SKILLS_VIRTUAL_ROOT,
    validate_required_builtin_skills,
)
from app.services.user_skill_runtime import USER_SKILLS_VIRTUAL_ROOT
from app.workspace.virtual_paths import host_workspace_virtual_deny_patterns
from app.workspace.workspace import DEFAULT_IGNORED_DIRS, SENSITIVE_FILE_NAMES


AgentWorkspaceMode = Literal[
    "frontend",
    "data_source",
    "database",
    "code_analyze",
    "code_analyze_diff",
    "code_review_repair",
    "repair_planner",
    "small_task",
    "test_generation",
    "workspace_assistant",
]

_DATA_SOURCE_IGNORED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".gradle",
        ".hg",
        ".idea",
        ".settings",
        ".svn",
        ".vscode",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "out",
    }
)
_WORKSPACE_ASSISTANT_IGNORED_DIRECTORY_NAMES = frozenset(
    {
        *DEFAULT_IGNORED_DIRS,
        ".cache",
        ".gradle",
        ".tox",
        "bower_components",
        "coverage",
        "jspm_packages",
        "out",
        "target",
        "vendor",
        "venv",
    }
)


def resolve_workspace_root(workspace_root: str | None) -> Path | None:
    if not workspace_root:
        return None

    root = Path(workspace_root).expanduser().resolve()
    if not root.exists():
        raise ValueError(f"Workspace root does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"Workspace root is not a directory: {root}")
    return root


def create_workspace_backend(
    workspace_root: str | None,
    *,
    include_builtin_skills: bool = False,
    builtin_skill_names: Sequence[str] | None = None,
    user_skills_backend: BackendProtocol | None = None,
    agent_memory_backend: BackendProtocol | None = None,
    workspace_backend: BackendProtocol | None = None,
) -> BackendProtocol:
    """创建工作区后端，并可按精确白名单构造只读技能子挂载。"""

    root = resolve_workspace_root(workspace_root)
    default_backend = workspace_backend if workspace_backend is not None else (
        StateBackend()
        if root is None
        else AutoDedupFilesystemBackend(root_dir=root, virtual_mode=True)
    )
    routes: dict[str, BackendProtocol] = {}
    if include_builtin_skills:
        skills_root = validate_required_builtin_skills()
        routes[BUILTIN_SKILLS_VIRTUAL_ROOT] = _builtin_skills_backend(
            skills_root,
            builtin_skill_names,
        )
    if user_skills_backend is not None:
        routes[USER_SKILLS_VIRTUAL_ROOT] = user_skills_backend
    if agent_memory_backend is not None:
        routes[AGENT_MEMORY_VIRTUAL_ROOT] = agent_memory_backend
    if not routes:
        return default_backend

    return CompositeBackend(
        default=default_backend,
        routes=routes,
    )


def _builtin_skills_backend(
    skills_root: Path,
    skill_names: Sequence[str] | None,
) -> BackendProtocol:
    """未给白名单时挂载完整技能根，否则只挂载选中技能的独立只读目录。"""

    if skill_names is None:
        return AutoDedupFilesystemBackend(
            root_dir=skills_root,
            virtual_mode=True,
        )

    available = {
        child.name
        for child in skills_root.iterdir()
        if child.is_dir() and (child / "SKILL.md").is_file()
    }
    selected = list(
        dict.fromkeys(
            str(name).strip()
            for name in skill_names
            if str(name).strip()
        )
    )
    missing = [name for name in selected if name not in available]
    if missing:
        raise ValueError(f"未找到指定的内置技能：{', '.join(missing)}。")

    # 虚拟根使用空默认后端，只把本次选中技能作为独立只读子目录路由。
    skill_routes = {
        f"/{name}/": AutoDedupFilesystemBackend(
            root_dir=skills_root / name,
            virtual_mode=True,
        )
        for name in selected
    }
    return CompositeBackend(
        default=StateBackend(),
        routes=skill_routes,
    )


def create_workspace_permissions(
    workspace_root: str | None,
    *,
    mode: AgentWorkspaceMode,
    include_builtin_skills: bool = False,
    include_user_skills: bool = False,
    include_agent_memory: bool = False,
    frontend_design_paths: Sequence[str] = (),
    frontend_only: bool = False,
) -> list[FilesystemPermission]:
    root = resolve_workspace_root(workspace_root)
    skill_permissions: list[FilesystemPermission] = []
    if include_builtin_skills:
        skill_permissions.extend(_read_only_virtual_permissions(BUILTIN_SKILLS_VIRTUAL_ROOT))
    if include_user_skills:
        skill_permissions.extend(_read_only_virtual_permissions(USER_SKILLS_VIRTUAL_ROOT))
    if include_agent_memory:
        skill_permissions.extend(_read_only_virtual_permissions(AGENT_MEMORY_VIRTUAL_ROOT))
    if root is None:
        return [
            *skill_permissions,
            FilesystemPermission(
                operations=["read", "write"],
                paths=["/**"],
                mode="deny",
            )
        ]

    permissions = [
        FilesystemPermission(
            operations=["read", "write"],
            paths=[*_sensitive_virtual_paths(), "/.devagentstudio/observability", "/.devagentstudio/observability/**"],
            mode="deny",
        )
    ]
    host_path_patterns = host_workspace_virtual_deny_patterns(root)
    if host_path_patterns:
        permissions.append(
            FilesystemPermission(
                operations=["read", "write"],
                paths=host_path_patterns,
                mode="deny",
            )
        )
    permissions.extend(skill_permissions)
    if mode == "data_source":
        # DataSource Agent 只实现后端任务；平台技能与记忆已由前面的精确规则放行。
        permissions.extend(
            [
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=_data_source_ignored_virtual_paths(),
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=[
                        "/backend",
                        "/backend/**",
                        "/backend/**/.*",
                        "/backend/**/.*/**",
                        "/Backend",
                        "/Backend/**",
                        "/Backend/**/.*",
                        "/Backend/**/.*/**",
                    ],
                    mode="allow",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=["/**", "/.*", "/.*/**", "/**/.*", "/**/.*/**"],
                    mode="deny",
                ),
            ]
        )
        return permissions

    if mode == "workspace_assistant":
        permissions.extend(
            [
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=_workspace_assistant_ignored_virtual_paths(),
                    mode="deny",
                ),
                FilesystemPermission(operations=["read"], paths=["/**"], mode="allow"),
                FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
            ]
        )
        return permissions

    if mode in {"database", "repair_planner"}:
        permissions.extend(
            [
                FilesystemPermission(operations=["read"], paths=["/**"], mode="allow"),
                FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
            ]
        )
        return permissions

    if mode == "test_generation":
        permissions.extend(
            [
                FilesystemPermission(operations=["read"], paths=["/**"], mode="allow"),
                FilesystemPermission(
                    operations=["write"],
                    paths=[
                        "/frontend/tests",
                        "/frontend/tests/**",
                        "/Frontend/tests",
                        "/Frontend/tests/**",
                        "/backend/src/test/java",
                        "/backend/src/test/java/**",
                        "/Backend/src/test/java",
                        "/Backend/src/test/java/**",
                    ],
                    mode="allow",
                ),
                FilesystemPermission(operations=["write"], paths=["/**"], mode="deny"),
            ]
        )
        return permissions

    if mode in {"code_analyze", "code_analyze_diff"}:
        # Diff 模式还需读取 Build 计划明确列出的后端配置与资源文件；纯前端模式禁止开放后端目录。
        backend_read_paths = (
            []
            if frontend_only
            else (
                ["/backend", "/backend/**"]
                if mode == "code_analyze_diff"
                else ["/backend/src/main/java", "/backend/src/main/java/**"]
            )
        )
        permissions.extend(
            [
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=[
                        "/frontend/node_modules",
                        "/frontend/node_modules/**",
                    ],
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["read"],
                    paths=[
                        "/frontend",
                        "/frontend/**",
                        *backend_read_paths,
                    ],
                    mode="allow",
                ),
                FilesystemPermission(
                    operations=["write"],
                    paths=["/**"],
                    mode="deny",
                ),
            ]
        )
        return permissions

    if mode == "code_review_repair":
        # 审查修复可处理前端项目文件；纯前端模式不开放后端目录写权限，依赖目录与 lockfile 仍受限。
        backend_repair_paths = (
            []
            if frontend_only
            else [
                "/backend/src/main/java",
                "/backend/src/main/java/**",
            ]
        )
        permissions.extend(
            [
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=[
                        "/frontend/node_modules",
                        "/frontend/node_modules/**",
                    ],
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["write"],
                    paths=["/frontend/pnpm-lock.yaml"],
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=[
                        "/frontend",
                        "/frontend/**",
                        *backend_repair_paths,
                    ],
                    mode="allow",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=["/**"],
                    mode="deny",
                ),
            ]
        )
        return permissions

    if mode == "frontend":
        if frontend_design_paths:
            # 仅预先编译的确认设计稿只读放行，实际访问仍由当前步骤再次核对。
            permissions.append(FilesystemPermission(
                operations=["read"], paths=list(frontend_design_paths), mode="allow",
            ))
        # 前端编码 Agent：默认在前端目录读写；后端目录只读 —— 看 API 契约/服务代码
        # 是合理诉求（避免凭空实现客户端），但**不能写**。`.devagentstudio` 平台产物
        # 既不能读也不能写：那不是业务代码，读了会让 LLM 把上一轮规划草稿当成
        # 真相源，写了会污染分支表 / spec / plan 等关键状态。
        permissions.extend(
            [
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=[
                        "/frontend/node_modules",
                        "/frontend/node_modules/**",
                        "/.devagentstudio",
                        "/.devagentstudio/**",
                    ],
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["write"],
                    paths=["/frontend/pnpm-lock.yaml"],
                    mode="deny",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=["/frontend", "/frontend/**"],
                    mode="allow",
                ),
                FilesystemPermission(
                    operations=["read"],
                    paths=["/backend", "/backend/**"],
                    mode="allow",
                ),
                FilesystemPermission(
                    operations=["read", "write"],
                    paths=["/**"],
                    mode="deny",
                ),
            ]
        )
        return permissions

    permissions.append(
        FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="allow")
    )
    return permissions


def is_data_source_backend_path(virtual_path: str) -> bool:
    """判断虚拟绝对路径是否位于 DataSource Agent 可操作的后端源码范围。"""

    parts = PurePosixPath(str(virtual_path or "").replace("\\", "/")).parts
    return (
        len(parts) >= 2
        and parts[0] == "/"
        and parts[1] in {"backend", "Backend"}
        and ".." not in parts
        and not any(
            part.casefold() in _DATA_SOURCE_IGNORED_DIRECTORY_NAMES
            for part in parts[2:]
        )
    )


def _data_source_ignored_virtual_paths() -> list[str]:
    """生成 DataSource Agent 项目路径中 IDE 元数据和构建产物的拒绝规则。"""

    paths: list[str] = []
    for root in ("backend", "Backend"):
        for name in sorted(_DATA_SOURCE_IGNORED_DIRECTORY_NAMES):
            paths.extend(
                [
                    f"/{root}/**/{name}",
                    f"/{root}/**/{name}/**",
                ]
            )
    return paths


def _workspace_assistant_ignored_virtual_paths() -> list[str]:
    """生成只读工程问答对依赖、构建输出和缓存目录的拒绝规则。"""

    paths = [
        "/.devagentstudio/cache",
        "/.devagentstudio/cache/",
        "/.devagentstudio/cache/**",
    ]
    for name in sorted(_WORKSPACE_ASSISTANT_IGNORED_DIRECTORY_NAMES):
        paths.extend(
            [
                f"/{name}",
                f"/{name}/",
                f"/{name}/**",
                f"/**/{name}",
                f"/**/{name}/",
                f"/**/{name}/**",
            ]
        )
    return paths


def _read_only_virtual_permissions(virtual_root: str) -> list[FilesystemPermission]:
    route_root = virtual_root.rstrip("/")
    route_paths = [route_root, f"{route_root}/**"]
    return [
        FilesystemPermission(
            operations=["write"],
            paths=route_paths,
            mode="deny",
        ),
        FilesystemPermission(
            operations=["read"],
            paths=route_paths,
            mode="allow",
        ),
    ]


def _sensitive_virtual_paths() -> list[str]:
    paths: list[str] = []
    for name in sorted(SENSITIVE_FILE_NAMES):
        paths.extend([f"/{name}", f"/**/{name}"])
    return paths

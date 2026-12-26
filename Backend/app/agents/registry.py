import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import Any

from app.agents.database import create_database_agent
from app.agents.code_analyze import create_code_analyze_agent
from app.agents.code_review_repair import create_code_review_repair_agent
from app.agents.data_source import create_data_source_agent
from app.agents.frontend import create_frontend_agent
from app.agents.model_factory import create_chat_model
from app.agents.repair_planner import create_repair_planner_agent
from app.agents.small_task import create_small_task_agent
from app.agents.small_task.agent import create_integration_repair_agent
from app.agents.test_generation import create_test_generation_agent
from app.agents.workspace_assistant import create_workspace_assistant_agent
from app.agents.workspace_scope import resolve_workspace_root
from app.config import Settings
from app.services.agent_memory_runtime import (
    AgentMemorySnapshotChangedError,
    create_agent_memory_runtime_snapshot,
    get_agent_memory_runtime_revision,
)
from app.services.user_skill_runtime import (
    UserSkillSnapshotChangedError,
    build_required_user_skills_prompt,
    create_user_skill_runtime_snapshot,
    get_user_skill_runtime_revision,
)

logger = logging.getLogger(__name__)
_MAX_SNAPSHOT_ATTEMPTS = 3


@dataclass(frozen=True)
class AgentBundle:
    code_analyze: Any
    code_review_repair: Any
    code_review_repair_with_pnpm: Any
    frontend: Any
    data_source: Any
    database: Any
    repair_planner: Any
    small_task: Any
    workspace_assistant: Any
    selected_skill_names: tuple[str, ...] = ()
    user_skills_revision: str = ""
    data_source_builtin_skill_names: tuple[str, ...] = ()
    test_generation: Any = None
    _file_repair_factory: Callable[..., Any] | None = None
    coding_factory: Callable[..., Any] | None = None
    frontend_build_factory: Callable[[Any], Any] | None = None

    @property
    def integration_repair(self) -> Any:
        """每个集成修复任务独立记录读取版本和进度，不在并行任务或复测轮次间复用。"""
        if self._file_repair_factory is None:
            raise RuntimeError("集成修复 Agent 未配置。")
        return self._file_repair_factory(False)

    @cached_property
    def unit_test_code_repair(self) -> Any:
        """按需创建只使用文件工具的单测修复 Agent。"""
        if self._file_repair_factory is None:
            raise RuntimeError("单测代码修复 Agent 未配置。")
        return self._file_repair_factory(True)

    @cached_property
    def feature_repair(self) -> Any:
        """仅在功能验收明确发现缺漏时创建受限的页面修复 Agent。"""
        if self._file_repair_factory is None:
            raise RuntimeError("页面功能修复 Agent 未配置。")
        return self._file_repair_factory(False, feature_repair=True)


def create_agent_bundle(
    workspace_root: str | None = None,
    selected_skill_names: Sequence[str] | None = None,
    *,
    data_source_builtin_skill_names: tuple[str, ...] = (),
) -> AgentBundle:
    """按工作区、用户技能及阶段白名单创建或复用 Deep Agent。"""

    root = resolve_workspace_root(workspace_root)
    workspace_key = str(root) if root else ""
    selected_skill_key = _normalize_selected_skill_key(selected_skill_names)
    builtin_skill_key = tuple(
        sorted(
            {
                str(name).strip()
                for name in data_source_builtin_skill_names
                if str(name).strip()
            },
            key=lambda name: (name.casefold(), name),
        )
    )
    for _attempt in range(_MAX_SNAPSHOT_ATTEMPTS):
        user_skills_revision = get_user_skill_runtime_revision()
        agent_memory_revision = get_agent_memory_runtime_revision()
        try:
            bundle = _create_agent_bundle_for_workspace(
                workspace_key,
                selected_skill_key,
                user_skills_revision,
                agent_memory_revision,
                builtin_skill_key,
            )
        except (UserSkillSnapshotChangedError, AgentMemorySnapshotChangedError):
            continue
        if (
            get_user_skill_runtime_revision() == user_skills_revision
            and get_agent_memory_runtime_revision() == agent_memory_revision
        ):
            return bundle
    raise RuntimeError(
        "用户技能或 AGENTS.md 持续变化，无法创建稳定的 Agent 运行时快照。"
    )


@lru_cache(maxsize=16)
def _create_agent_bundle_for_workspace(
    workspace_key: str,
    selected_skill_names: tuple[str, ...],
    user_skills_revision: str,
    agent_memory_revision: str,
    data_source_builtin_skill_names: tuple[str, ...] = (),
) -> AgentBundle:
    """使用技能、记忆快照及阶段白名单构建隔离缓存。"""

    workspace_root = workspace_key or None
    user_skills = create_user_skill_runtime_snapshot(
        user_skills_revision,
        selected_skill_names=selected_skill_names or None,
    )
    agent_memory = create_agent_memory_runtime_snapshot(agent_memory_revision)
    required_user_skills_prompt = build_required_user_skills_prompt(
        getattr(user_skills, "prompt_documents", ())
    )
    if user_skills.issues:
        logger.warning(
            "User skill runtime snapshot skipped %d entry or entries: %s",
            len(user_skills.issues),
            [
                {
                    "relative_path": issue.relative_path,
                    "code": issue.code,
                    "message": issue.message,
                }
                for issue in user_skills.issues
            ],
        )
    settings = Settings.from_env()
    chat_model = create_chat_model(settings)
    frontend = create_frontend_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        agent_memory_backend=agent_memory.backend,
        required_user_skills_prompt=required_user_skills_prompt,
    )

    def coding_factory(*, files, target) -> Any:
        """按次绑定二次修改的真实工作区、用户限制及精确返修范围。"""
        from app.agents.coding import create_coding_agent

        return create_coding_agent(
            chat_model, files=files, target=target, user_skills_backend=user_skills.backend,
            agent_memory_backend=agent_memory.backend,
            required_user_skills_prompt=required_user_skills_prompt,
        )

    def frontend_build_factory(scope) -> Any:
        """复用已验证的快照，为本次前端 Build 创建独立步骤状态。"""
        return create_frontend_agent(
            chat_model,
            workspace_root=workspace_root,
            user_skills_backend=user_skills.backend,
            agent_memory_backend=agent_memory.backend,
            required_user_skills_prompt=required_user_skills_prompt,
            build_scope=scope,
        )

    code_analyze = create_code_analyze_agent(
        chat_model,
        workspace_root=workspace_root,
    )
    code_review_repair = create_code_review_repair_agent(
        chat_model,
        workspace_root=workspace_root,
    )
    code_review_repair_with_pnpm = create_code_review_repair_agent(
        chat_model,
        workspace_root=workspace_root,
        allow_pnpm_install=True,
    )
    data_source = create_data_source_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        required_user_skills_prompt=required_user_skills_prompt,
        builtin_skill_names=data_source_builtin_skill_names,
    )
    database = create_database_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        agent_memory_backend=agent_memory.backend,
        required_user_skills_prompt=required_user_skills_prompt,
    )
    repair_planner = create_repair_planner_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        agent_memory_backend=agent_memory.backend,
        required_user_skills_prompt=required_user_skills_prompt,
    )
    small_task = create_small_task_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        agent_memory_backend=agent_memory.backend,
        required_user_skills_prompt=required_user_skills_prompt,
    )

    def file_repair_factory(unit_test: bool, *, feature_repair: bool = False) -> Any:
        """复用本 Bundle 已验证的技能与记忆，不引入其他场景的模型客户端。"""
        return create_integration_repair_agent(
            create_chat_model(settings, max_retries_override=0),
            workspace_root,
            user_skills_backend=user_skills.backend,
            agent_memory_backend=agent_memory.backend,
            required_user_skills_prompt=required_user_skills_prompt,
            unit_test=unit_test,
            feature_repair=feature_repair,
        )

    try:
        from app.services.template_reconcile.desired import is_frontend_only_workspace

        test_generation = create_test_generation_agent(
            chat_model,
            workspace_root=workspace_root,
            user_skills_backend=user_skills.backend,
            agent_memory_backend=agent_memory.backend,
            required_user_skills_prompt=required_user_skills_prompt,
            frontend_only=is_frontend_only_workspace(workspace_root),
        )
    except Exception as exc:
        # 测试生成是尽力而为；模型或 Agent 初始化失败不应阻断主工程检查。
        logger.warning("TestGeneration Agent 初始化失败，将按零测试文件继续：%s", exc)
        test_generation = None
    workspace_assistant = create_workspace_assistant_agent(
        chat_model,
        workspace_root=workspace_root,
        user_skills_backend=user_skills.backend,
        agent_memory_backend=agent_memory.backend,
        required_user_skills_prompt=required_user_skills_prompt,
    )
    return AgentBundle(
        code_analyze=code_analyze,
        code_review_repair=code_review_repair,
        code_review_repair_with_pnpm=code_review_repair_with_pnpm,
        frontend=frontend,
        frontend_build_factory=frontend_build_factory,
        coding_factory=coding_factory,
        data_source=data_source,
        database=database,
        repair_planner=repair_planner,
        small_task=small_task,
        _file_repair_factory=file_repair_factory,
        test_generation=test_generation,
        workspace_assistant=workspace_assistant,
        selected_skill_names=selected_skill_names,
        user_skills_revision=user_skills_revision,
        data_source_builtin_skill_names=data_source_builtin_skill_names,
    )


def clear_agent_bundle_cache() -> None:
    """清理所有按工作区和技能集合缓存的 Agent bundle。"""

    _create_agent_bundle_for_workspace.cache_clear()


def _normalize_selected_skill_key(
    selected_skill_names: Sequence[str] | None,
) -> tuple[str, ...]:
    """把调用方提供的技能名称规范化为稳定缓存键。"""

    if not selected_skill_names:
        return ()
    normalized = {
        str(name).strip() for name in selected_skill_names if str(name).strip()
    }
    return tuple(sorted(normalized, key=lambda name: (name.casefold(), name)))

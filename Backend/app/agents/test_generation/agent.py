"""创建只负责单元测试文件的 Deep Agent。"""

from collections.abc import Awaitable, Callable
from typing import Any

from app.agents.execution_control import create_deep_agent
from deepagents.backends.protocol import BackendProtocol
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse

from app.agents.test_generation.scope import ScopedTestGenerationBackend
from app.agents.frontend_test_instructions import FRONTEND_TEST_INSTRUCTIONS
from app.agents.workspace_scope import create_workspace_backend, create_workspace_permissions
from app.services.agent_memory_runtime import AGENT_MEMORY_VIRTUAL_PATH
from app.services.user_skill_runtime import USER_SKILLS_VIRTUAL_ROOT
from app.workspace.virtual_paths import VIRTUAL_WORKSPACE_PATH_INSTRUCTIONS


class TestGenerationMiddleware(AgentMiddleware):
    """从默认 Deep Agent 工具集中硬性移除命令和子 Agent 能力。"""

    _DISABLED_TOOLS = frozenset({"execute", "task", "write_todos"})

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        """同步模型调用前过滤越权工具。"""

        return handler(request.override(tools=_without_disabled_tools(request.tools)))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """异步模型调用前过滤越权工具。"""

        return await handler(request.override(tools=_without_disabled_tools(request.tools)))


def _without_disabled_tools(tools: list[Any]) -> list[Any]:
    """按稳定工具名移除命令、todo 和子 Agent 工具。"""

    return [
        tool
        for tool in tools
        if str(
            (tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", ""))
            or ""
        )
        not in TestGenerationMiddleware._DISABLED_TOOLS
    ]


def _test_generation_system_prompt(*, frontend_only: bool = False) -> str:
    """构造 TestGeneration Agent 系统提示词；纯前端模式剔除后端 Java 单测规则。"""

    shared_prefix = (
        "You are the TestGeneration Agent. Generate or update only the smallest set of "
        "unit tests for the current business-code change. Use the supplied diff and related "
        "tests first. Read targeted source or contract windows only to resolve missing facts. "
        "Do not modify production code, "
        "package manifests, build configuration, formal .devagentstudio artifacts, CSS, "
        "snapshots, or end-to-end tests. Frontend tests must be flat under frontend/tests "
        "and end in .test.ts or .test.tsx; do not impose an additional filename separator "
        "convention. Use only npm packages already declared by the current frontend project. "
        "If the existing Jest configuration requires missing test helpers, you may also write "
        "frontend/tests/setupTests.ts, frontend/tests/__mocks__/styleMock.cjs and "
        "frontend/tests/__mocks__/fileMock.cjs. These are helpers, not runnable test files; "
        "do not include them in test_files or create other helper paths. "
        "Never introduce, request, or assume a new npm dependency for a generated test. "
    )
    if frontend_only:
        tail = (
            "This workspace is frontend-only and contains no backend project. "
            "Generate or update only frontend unit tests under frontend/tests/*.test.ts(x) "
            "and never read, create, or reference backend test files. "
            "Cover only the main path and one important branch. "
            "If all changed files are excluded, or there is no suitable frontend target, "
            "return a skipped JSON result. Do not run commands. "
            "Return one JSON object with status, "
            "summary, affected_layers, test_files, mappings, warnings and behaviors. "
            f"{VIRTUAL_WORKSPACE_PATH_INSTRUCTIONS}"
        )
        return shared_prefix + tail
    backend_section = (
        "Backend tests must mirror the Java package under backend/src/test/java and use "
        "<Class>Test.java. Use only testing libraries already available from the current "
        "backend build and existing tests; never add a build dependency for generated tests. "
        "When JUnit 5 and Mockito are available, use them for every Java unit test, "
        "including controllers. Use @ExtendWith(MockitoExtension.class), instantiate the "
        "class under test with Mockito @InjectMocks and collaborators with Mockito @Mock. "
        "When a changed route or validation contract must be exercised and Spring Test is "
        "already available, build MockMvc with "
        "MockMvcBuilders.standaloneSetup; never load a Spring application context. Never use "
        "@WebMvcTest, @SpringBootTest, @MockBean, @Autowired or SpringExtension. If the "
        "current build has no compatible unit-test capability, return a skipped result "
        "instead of changing dependencies. Cover only the main path and one "
        "important branch. Backend tests must remain Java 8 compatible "
        "(no var, record, List.of, text blocks or modern APIs). Prefer pure Service tests; "
        "never create tests for mapping-only classes such as *Assembler, *Converter or "
        "*Mapper, including MapStruct generated implementations, DTOs, entities, "
        "configuration or simple getters/setters. If all changed files are excluded, "
        "or there is no suitable target, return a skipped JSON result. Do not run commands. "
        "Return one "
        "JSON object with status, "
        "summary, affected_layers, test_files, mappings, warnings and behaviors. "
        f"{VIRTUAL_WORKSPACE_PATH_INSTRUCTIONS}"
    )
    return shared_prefix + backend_section


def create_test_generation_agent(
    model,
    workspace_root: str | None = None,
    *,
    user_skills_backend: BackendProtocol,
    agent_memory_backend: BackendProtocol,
    required_user_skills_prompt: str = "",
    frontend_only: bool = False,
):
    """创建只允许读源码和写测试文件的 TestGeneration Agent。"""

    system_prompt = _test_generation_system_prompt(frontend_only=frontend_only)
    backend = ScopedTestGenerationBackend(
        create_workspace_backend(
            workspace_root,
            user_skills_backend=user_skills_backend,
            agent_memory_backend=agent_memory_backend,
        ),
        frontend_only=frontend_only,
    )
    return create_deep_agent(
        name="test-generation-agent",
        model=model,
        system_prompt="\n\n".join(
            part for part in (system_prompt, FRONTEND_TEST_INSTRUCTIONS, required_user_skills_prompt) if part
        ),
        middleware=[TestGenerationMiddleware()],
        skills=[USER_SKILLS_VIRTUAL_ROOT],
        memory=[AGENT_MEMORY_VIRTUAL_PATH],
        backend=backend,
        permissions=create_workspace_permissions(
            workspace_root,
            mode="test_generation",
            include_user_skills=True,
            include_agent_memory=True,
        ),
    )

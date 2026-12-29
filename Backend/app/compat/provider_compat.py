"""可选模型 SDK 的按需加载与 deepagents 占位兼容层。

行内打包产物不携带 anthropic 与 langchain-anthropic 发行包；
行外本地开发环境若自行安装真实 SDK，本模块保持透明直通。
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from types import ModuleType
from typing import Any

ANTHROPIC_UNAVAILABLE_MESSAGE = (
    "当前运行环境未包含 Anthropic SDK，请改用 MODEL_PROVIDER=openai 或 MODEL_TRANSPORT=transmit；"
    "如需行外直连 Anthropic，请在本地 Python 环境单独安装 anthropic 与 langchain-anthropic。"
)


class AnthropicSdkUnavailableError(RuntimeError):
    """当前构建或环境未安装 Anthropic SDK 时抛出的明确业务配置异常。"""


def _is_shim_module(module: Any) -> bool:
    """判断已加载模块是否为本仓库注册的占位模块。"""

    return bool(getattr(module, "__devagentstudio_shim__", False))


def _spec_exists(module_name: str) -> bool:
    """安全探测模块是否存在于当前环境，避免因异常路径或导入器抛出错误。"""

    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def has_anthropic_sdk() -> bool:
    """检查当前环境是否安装了真实的 anthropic SDK（排除占位模块）。"""

    existing = sys.modules.get("anthropic")
    if existing is not None:
        return not _is_shim_module(existing)
    return _spec_exists("anthropic")


def has_langchain_anthropic() -> bool:
    """检查当前环境是否同时安装了真实的 langchain_anthropic 与底层 anthropic SDK。"""

    if not has_anthropic_sdk():
        return False
    existing = sys.modules.get("langchain_anthropic")
    if existing is not None:
        return not _is_shim_module(existing)
    return _spec_exists("langchain_anthropic")


def optional_anthropic() -> ModuleType | None:
    """按需导入真实 anthropic 模块；未安装时返回 None。"""

    if not has_anthropic_sdk():
        return None
    try:
        module = importlib.import_module("anthropic")
    except ModuleNotFoundError:
        return None
    return None if _is_shim_module(module) else module


def require_anthropic() -> ModuleType:
    """要求当前环境具备真实 anthropic 模块，否则抛出明确中文提示。"""

    module = optional_anthropic()
    if module is None:
        raise AnthropicSdkUnavailableError(ANTHROPIC_UNAVAILABLE_MESSAGE)
    return module


def optional_anthropic_exceptions(*names: str) -> tuple[type[BaseException], ...]:
    """返回真实 anthropic 模块中指定异常类组成的元组；未安装时返回空元组。"""

    module = optional_anthropic()
    if module is None:
        return ()
    result: list[type[BaseException]] = []
    for name in names:
        candidate = getattr(module, name, None)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            result.append(candidate)
    return tuple(result)


def optional_anthropic_submodule(submodule: str) -> ModuleType | None:
    """按需导入真实 anthropic 的指定子模块；未安装时返回 None。"""

    if not has_anthropic_sdk():
        return None
    try:
        module = importlib.import_module(f"anthropic.{submodule}")
    except ModuleNotFoundError:
        return None
    return None if _is_shim_module(module) else module


def optional_langchain_anthropic_submodule(submodule: str) -> ModuleType | None:
    """按需导入真实 langchain_anthropic 的指定子模块；未安装时返回 None。"""

    if not has_langchain_anthropic():
        return None
    try:
        module = importlib.import_module(f"langchain_anthropic.{submodule}")
    except ModuleNotFoundError:
        return None
    return None if _is_shim_module(module) else module


def optional_chat_anthropic() -> type[Any] | None:
    """按需返回真实 ChatAnthropic 类；未安装时返回 None。"""

    if not has_langchain_anthropic():
        return None
    try:
        module = importlib.import_module("langchain_anthropic")
    except ModuleNotFoundError:
        return None
    if _is_shim_module(module):
        return None
    return getattr(module, "ChatAnthropic", None)


def require_chat_anthropic() -> type[Any]:
    """要求当前环境具备真实 ChatAnthropic 类，否则抛出明确中文提示。"""

    cls = optional_chat_anthropic()
    if cls is None:
        raise AnthropicSdkUnavailableError(ANTHROPIC_UNAVAILABLE_MESSAGE)
    return cls


def optional_prompt_caching_middleware() -> type[Any] | None:
    """按需返回真实 AnthropicPromptCachingMiddleware；未安装时返回 None。"""

    if not has_langchain_anthropic():
        return None
    try:
        module = importlib.import_module("langchain_anthropic.middleware")
    except ModuleNotFoundError:
        return None
    if _is_shim_module(module):
        return None
    return getattr(module, "AnthropicPromptCachingMiddleware", None)


class _UnavailableChatAnthropic:
    """无 Anthropic SDK 时供 deepagents 类型引用与 isinstance 检查使用的占位类。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """阻止意外实例化默认 Anthropic 模型并给出清晰配置提示。"""

        raise AnthropicSdkUnavailableError(ANTHROPIC_UNAVAILABLE_MESSAGE)


def _build_noop_prompt_caching_middleware() -> type[Any]:
    """延迟构造继承自 AgentMiddleware 的空操作缓存中间件，避免启动期提前加载 langchain。"""

    from langchain.agents.middleware.types import AgentMiddleware

    class _NoopAnthropicPromptCachingMiddleware(AgentMiddleware):
        """无 Anthropic SDK 时的空操作缓存中间件，与非 Anthropic 模型运行行为一致。"""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """接受并忽略原中间件参数，保持 deepagents 默认组装流程正常。"""

            super().__init__()

    _NoopAnthropicPromptCachingMiddleware.__name__ = "AnthropicPromptCachingMiddleware"
    _NoopAnthropicPromptCachingMiddleware.__qualname__ = "AnthropicPromptCachingMiddleware"
    return _NoopAnthropicPromptCachingMiddleware


def install_langchain_anthropic_shim() -> bool:
    """在缺少真实 langchain_anthropic 或 anthropic 时注册轻量占位模块。

    仅承接 deepagents 顶层静态导入，不干扰已安装真实 SDK 的行外开发环境。
    """

    if has_langchain_anthropic():
        return False

    existing_root = sys.modules.get("langchain_anthropic")
    existing_middleware = sys.modules.get("langchain_anthropic.middleware")
    if (
        existing_root is not None
        and _is_shim_module(existing_root)
        and existing_middleware is not None
        and _is_shim_module(existing_middleware)
    ):
        return True

    root_module = ModuleType("langchain_anthropic")
    # 声明为包，支持解析其 middleware 子模块。
    root_module.__path__ = []
    root_module.__devagentstudio_shim__ = True
    root_module.ChatAnthropic = _UnavailableChatAnthropic
    root_module.__all__ = ["ChatAnthropic"]

    middleware_module = ModuleType("langchain_anthropic.middleware")
    middleware_module.__devagentstudio_shim__ = True
    middleware_module.__all__ = ["AnthropicPromptCachingMiddleware"]

    def _middleware_getattr(name: str) -> Any:
        """首次访问中间件类时按需构造 AgentMiddleware 子类并缓存到模块属性。"""

        if name == "AnthropicPromptCachingMiddleware":
            cls = _build_noop_prompt_caching_middleware()
            setattr(middleware_module, name, cls)
            return cls
        raise AttributeError(
            f"module 'langchain_anthropic.middleware' has no attribute {name!r}"
        )

    middleware_module.__getattr__ = _middleware_getattr
    root_module.middleware = middleware_module

    sys.modules["langchain_anthropic"] = root_module
    sys.modules["langchain_anthropic.middleware"] = middleware_module
    return True

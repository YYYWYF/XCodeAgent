"""PyInstaller 运行时钩子：在业务入口启动前安装可选模型占位兼容层。"""

from app.compat.provider_compat import install_langchain_anthropic_shim


def _bootstrap_provider_compat() -> None:
    """在冻结后端加载 deepagents 之前注册缺失的可选依赖占位模块。"""

    install_langchain_anthropic_shim()


_bootstrap_provider_compat()

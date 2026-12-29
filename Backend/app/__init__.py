"""Local LangGraph agent backend."""

from app.compat.provider_compat import install_langchain_anthropic_shim

# 尽早承接 deepagents 的可选 Anthropic 顶层导入；本地已安装真实 SDK 时不介入。
install_langchain_anthropic_shim()


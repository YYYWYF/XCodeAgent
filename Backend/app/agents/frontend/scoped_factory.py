"""锁定 DeepAgents 工厂的运行内配置；不改变其他 Agent 的工具或指令。"""

from dataclasses import replace

from deepagents import graph as deep_graph
from deepagents.middleware.filesystem import DEFAULT_READ_LIMIT, FilesystemMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from deepagents.middleware.memory import MemoryMiddleware
from deepagents.profiles.harness.harness_profiles import GeneralPurposeSubagentProfile

from app.agents.frontend.capabilities import registered_tool_names


FILE_PROMPT = (
    "文件工具只接受工作区虚拟绝对路径，必须遵守平台当前步骤和精确授权。"
    f"read_file 的 offset 从 0 开始，limit 默认 {DEFAULT_READ_LIMIT}；输出带 1 起始行号，长行可能截断。"
    "需要核对完整交付文件时显式设置足够的 limit 或连续分页，达到上限不能当作文件末尾。"
    "write_file 创建文件；受控页面允许覆盖获准目标，已有 API/共享模块必须 edit_file。"
    "edit_file 的 old_string 必须精确匹配；默认仅允许唯一匹配，replace_all=true 才替换全部。"
    "写入必须保留完整必要内容；工具错误按原反馈修正，不能用其他路径绕过授权。"
    "大工具输出可能被卸载到返回的文件引用；引用不授予额外读取权限。"
)
DESCRIPTIONS = {
    "read_file": f"读取获准虚拟绝对路径。offset 为 0 起始行偏移，limit 默认 {DEFAULT_READ_LIMIT} 行；达到上限不表示文件结束，完整核对请显式设置 limit 或连续分页。返回 1 起始行号，长行可能截断。可读取受支持的图片/PDF；错误原样返回。",
    "write_file": "向获准虚拟绝对路径写入完整 UTF-8 内容并创建必要父目录。受控页面可覆盖获准目标；已有 API/共享模块用 edit_file。失败返回错误。",
    "edit_file": "在获准虚拟文件内精确替换 old_string 为 new_string；默认要求唯一匹配，replace_all=true 替换全部。保留范围外内容，无匹配或歧义返回错误。",
    "grep": "在获准虚拟路径搜索字面量文本（非正则）。支持 glob 文件过滤及 files_with_matches/content/count 输出模式，遵守当前步骤及文件范围。",
}


class ScopedFilesystemMiddleware(FilesystemMiddleware):
    """保留原权限、工具实现和卸载职责，仅配置本图的说明与注册集合。"""

    def __init__(self, scope, **kwargs):
        """使用原参数模型和函数，避免修改共享工具对象。"""
        descriptions = {**DESCRIPTIONS, **(kwargs.pop("custom_tool_descriptions", None) or {})}
        super().__init__(**kwargs, system_prompt=FILE_PROMPT, custom_tool_descriptions=descriptions)
        allowed = registered_tool_names(scope)
        self.tools = [item for item in self.tools if item.name in allowed]


def scoped_profile(model, model_spec):
    """只关闭默认委派和通用 BASE，保留显式模型配置及未知扩展规则。"""
    profile = deep_graph._harness_profile_for_model(model, model_spec)
    return replace(profile, general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
                   base_system_prompt=profile.base_system_prompt if profile.base_system_prompt is not None else "")


def tool_name(tool):
    """统一读取实例及供应商字典工具名称。"""
    return tool.name if hasattr(tool, "name") else tool.get("function", tool).get("name")


class SourceTrackingMixin:
    """记录注入块的来源摘要，不添加 Prompt 标签或留存正文副本。"""

    def __init__(self, scope, **kwargs):
        """绑定运行作用域，所有加载、缓存和错误处理沿用原中间件。"""
        self.scope = scope
        super().__init__(**kwargs)

    def modify_request(self, request):
        """在真实构造点登记新增文本，保留 Memory 缓存标记。"""
        from app.agents.frontend.request_history import fingerprint
        from app.observability import telemetry

        prepared = super().modify_request(request)
        if not telemetry.enabled():
            return prepared
        before = len(request.system_message.content_blocks) if request.system_message else 0
        for block in (prepared.system_message.content_blocks if prepared.system_message else [])[before:]:
            self.scope.system_source_hashes[fingerprint(block.get("text"))] = self.source
        return prepared


class ScopedSkillsMiddleware(SourceTrackingMixin, SkillsMiddleware):
    """保留用户 Skill 发现及读取，仅绑定其系统注入来源。"""

    source = "skills"


class ScopedMemoryMiddleware(SourceTrackingMixin, MemoryMiddleware):
    """保留独有 Memory 事实及原缓存行为，仅绑定注入来源。"""

    source = "memory"

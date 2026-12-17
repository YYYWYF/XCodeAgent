"""提供限定 Markdown 格式的离线前端设计模型响应。"""

import json
from pathlib import Path
from types import SimpleNamespace

from app.workspace.frontend_design_documents import render_design


def page_design_fields(entry, *, operation="add", private=None, dependency=None, dependency_path=None):
    """生成简单页面或共用模块页面的最小正式设计字段。"""
    files = [f"| {entry} | {operation} | 页面入口 |"]
    edges = []
    if private:
        files.append(f"| {private} | add | 页面列配置 |")
        edges.append(f"| {entry} | {private} |")
    if dependency and dependency_path:
        edges.append(f"| {private or entry} | {dependency_path} |")
    return {
        "Files": "\n".join(files),
        "Dependencies": f"| {dependency} |" if dependency else "none",
        "Imports": "\n".join(edges) or "none",
        "Technical Decisions": "使用当前模板的列表组件。",
        "State and Data Flow": "查询与分页状态由页面管理。",
        "Verification": "核对页面列表与查询状态。",
    }


class SimpleFrontendDesignModel:
    """根据真实工程入口提供确定的模拟模型结果，可用于重复生成。"""

    def __init__(self, workspace, custom=None):
        """保存模型请求次数及可选的公共模块和页面增量。"""
        self.workspace = Path(workspace)
        self.custom = custom
        self.calls = []

    async def ainvoke(self, messages, config=None):
        """读取实际 Prompt 中的当前页面身份并模拟限定的 Markdown 响应。"""
        data = json.loads(messages[-1].content)
        self.calls.append(data)
        sections = {}
        for key, page in data["pages"].items():
            path = page["entry"]
            sections[("Page", key)] = page_design_fields(
                path, operation="modify" if (self.workspace / path).is_file() else "add",
            )
        if self.custom:
            self.custom(sections, data)
        return SimpleNamespace(content=render_design(sections))

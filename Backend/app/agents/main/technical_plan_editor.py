"""复用 DeepAgents 文件工具，在隔离的内存候选上局部修订技术规划。"""

from __future__ import annotations

from copy import deepcopy
import json
from threading import Lock
from typing import Any, Callable

from deepagents.backends.protocol import EditResult, GrepResult, ReadResult, WriteResult
from deepagents.backends.state import StateBackend
from deepagents.backends.utils import create_file_data, file_data_to_string
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain.agents import create_agent
from langchain_core.callbacks import BaseCallbackHandler

from app.agents.execution_control import RunCancellationMiddleware
from app.agents.messages import _coerce_content_text
from app.agents.main.technical_plan_feedback import technical_plan_feedback_prompt
from app.agents.main.technical_plan_edit_context import technical_plan_edit_context
from app.agents.main.technical_plan_file_tools import TechnicalPlanFileMiddleware
from app.agents.main.technical_plan_review import TechnicalPlanReview
from app.agents.model_factory import create_chat_model, thinking_disabled_kwargs
from app.config import Settings
from app.workspace.technical_plan_source import parse_source, render_source
from app.workspace.technical_plan_projection import business
from app.agents.main.technical_plan_whole_prompt import plan_markdown_rules


TECHNICAL_PLAN_CANDIDATE_PATH = "/technical-plan.md"
PRODUCT_CONTEXT_PATH = "/context/product-plan.json"
CONSTRAINTS_CONTEXT_PATH = "/context/constraints.json"
TECHNICAL_PLAN_EDIT_SECTIONS = ("architecture", "entities", "api_contracts", "pages")


class TechnicalPlanCandidateError(ValueError):
    """携带已解析但尚未通过平台物化的候选，供下一轮继续局部修复。"""

    def __init__(self, message: str, candidate: dict[str, Any]) -> None:
        """复制失败候选，避免异常处理期间回写模型输出或正式基线。"""

        super().__init__(message)
        self.candidate = deepcopy(candidate)


def has_editable_technical_plan_candidate(value: Any) -> bool:
    """只接纳四段结构完整的候选，语义错误仍交给编辑器和全量校验处理。"""

    return (
        isinstance(value, dict)
        and isinstance(value.get("architecture"), dict)
        and all(
            isinstance(value.get(key), list)
            and all(isinstance(item, dict) for item in value[key])
            for key in ("entities", "api_contracts", "pages")
        )
    )


class TechnicalPlanCandidateBackend(StateBackend):
    """使用现成内存文件后端，只允许精确编辑本轮技术规划候选。"""

    def __init__(self) -> None:
        """为每次独立修订记录真正应用成功的局部修改次数。"""

        super().__init__()
        self.successful_edits = 0
        self.last_edit_error: str | None = None
        self._edit_lock = Lock()
        self._latest_candidate: dict | None = None

    def _read_files(self) -> dict[str, Any]:
        """向同批工具提供最新候选，避免各工具任务仍读取批次开始时的状态快照。"""

        files = dict(super()._read_files())
        if self._latest_candidate is not None:
            files[TECHNICAL_PLAN_CANDIDATE_PATH] = self._latest_candidate
        return files

    def _send_files_update(self, update: dict[str, Any]) -> None:
        """沿用原生状态写入，并在本次隔离运行内同步最新候选。"""

        super()._send_files_update(update)
        if TECHNICAL_PLAN_CANDIDATE_PATH in update:
            self._latest_candidate = update[TECHNICAL_PLAN_CANDIDATE_PATH]

    def candidate_text(self) -> str:
        """读取最终候选，避免 Graph 按工具声明顺序合并快照时覆盖较晚完成的修改。"""

        if self._latest_candidate is None:
            raise ValueError("技术规划候选尚未经过局部编辑。")
        return file_data_to_string(self._latest_candidate)

    def candidate_feedback(self) -> str:
        """确定性检查编辑后完整候选的语法，模型只需读回相关窗口核对业务改动。"""

        if self._latest_candidate is None:
            return ""
        try:
            parse_source(self.candidate_text())
        except ValueError as exc:
            return f"候选 Markdown 尚未通过：{exc}。请继续局部修复。"
        return "完整候选 Markdown 语法检查通过，尚未执行正式合同校验或用户确认。"

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        """按有界窗口读取候选或只读上下文，避免一次回灌完整大规划。"""

        return super().read(file_path, offset=offset, limit=min(limit, 120))

    def grep(
        self, pattern: str, path: str | None = None, glob: str | None = None,
        *, max_count: int | None = None,
    ) -> GrepResult:
        """复用原生搜索并限制匹配数量，模型可缩小搜索范围继续定位。"""

        # 使用 0.6.12 与 0.7 的共有接口，结果上限由候选后端统一执行。
        result = super().grep(pattern, path, glob)
        if result.matches is not None:
            result.matches = result.matches[:min(max_count or 40, 40)]
        return result

    def edit(
        self, file_path: str, old_string: str, new_string: str,
        replace_all: bool = False,
    ) -> EditResult:
        """串行应用同一候选的编辑，关联片段始终基于上一项已成功的修改。"""

        with self._edit_lock:
            return self._edit_candidate(file_path, old_string, new_string, replace_all)

    def _edit_candidate(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool,
    ) -> EditResult:
        """仅允许对候选执行唯一文本匹配，拒绝写上游或批量误替换。"""

        error = None
        if file_path != TECHNICAL_PLAN_CANDIDATE_PATH:
            error = "只能编辑 /technical-plan.md；上游上下文只读。"
        elif replace_all:
            error = "请提供能唯一匹配的上下文，不能使用 replace_all。"
        elif not old_string:
            error = "old_string 不能为空，请先读取需要修改的原文。"
        else:
            current = self._read_files().get(file_path)
            if current and old_string.strip() == file_data_to_string(current).strip():
                error = "不能替换整份候选，请只提交需要修改的局部片段。"
        result = EditResult(error=error) if error else super().edit(file_path, old_string, new_string, replace_all=False)
        if result.error and not error:
            # 精确匹配仍由 DeepAgents 执行；只在失败反馈中提示可唯一定位的短片段，不自动模糊替换。
            compact = old_string.strip()
            source = file_data_to_string(self._read_files()[file_path])
            if compact and compact != old_string and source.count(compact) == 1:
                result = EditResult(error=result.error + "\n去掉展示缩进后，下列原文片段可唯一匹配，请用它重新提交："
                                    + json.dumps(compact, ensure_ascii=False))
            else:
                result = EditResult(error=result.error + "\n请复制 read_file 代码块内的原始文本和缩进；"
                                    "优先使用唯一的表格行，仍有多处匹配时再加入原文上下文。")
        self.last_edit_error = result.error
        if result.error is None and old_string != new_string:
            self.successful_edits += 1
        return result

    def write(self, file_path: str, content: str) -> WriteResult:
        """拒绝整文件写入及上下文驱逐写入，所有候选修改必须通过 edit_file。"""

        return WriteResult(error="局部技术规划修订只支持 edit_file，不支持整文件写入。")


class _PlanningTokenCallback(BaseCallbackHandler):
    """沿用既有规划 token 通道，不向外发布候选文件或工具参数。"""

    def __init__(self, on_token: Callable[[str], None]) -> None:
        """保存现有规划节点提供的文本回调。"""

        self.on_token = on_token

    def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        """仅转发模型正文，工具参数仍保留在内部工具循环。"""

        if isinstance(token, str) and token:
            text = _coerce_content_text(token)
            if text:
                self.on_token(text)


def _candidate_files(requirement_spec: dict[str, Any], existing_plan: dict[str, Any]) -> dict:
    """生成四段技术候选和只读上下文，不把应用连接配置或凭据交给模型。"""

    from app.services.template_reconcile.desired import is_frontend_only_application

    candidate = requirement_spec.get("technical_plan_repair_source") or render_source(business(existing_plan))
    config = requirement_spec.get("application_config") or {}
    frontend_only = is_frontend_only_application(config)
    constraints = (
        {
            "engineering_mode": "frontend_only",
            "auth_enabled": False,
            "authorization_enabled": False,
        }
        if frontend_only
        else {
            "backend_stack": "Java8 + Springboot; MySQL8 + Redis",
            "auth_enabled": bool((config.get("auth") or {}).get("enable")),
            "authorization_enabled": bool((config.get("authorization") or {}).get("enabled")),
        }
    )
    documents = {
        PRODUCT_CONTEXT_PATH: requirement_spec["confirmed_product_plan"],
        CONSTRAINTS_CONTEXT_PATH: constraints,
    }
    return {
        TECHNICAL_PLAN_CANDIDATE_PATH: create_file_data(candidate),
        **{path: create_file_data(json.dumps(value, ensure_ascii=False, indent=2))
           for path, value in documents.items()},
    }


def _editor_system_prompt(requirement_spec: dict[str, Any]) -> str:
    """提供局部编辑规则和持续有效的原始修改要求，不注入完整规划正文。"""

    return (
        "你负责修复本轮技术规划原稿。只用 grep、read_file、edit_file 操作 /technical-plan.md。"
        "产品事实 /context/product-plan.json 和应用能力 /context/constraints.json 只读。"
        "先按 ID 定位，再复制读到的唯一旧表格行作为 old_string，新行作为 new_string。"
        "精确修改有关原文，禁止 replace_all、整份替换或修改无关章节。可多次编辑，最后读回相关窗口。"
        "每个接口的参数、类型与页面引用须一致。保留架构、未涉及的稳定标识、全部约束和用户排版。"
        "不要写入派生权限或配置。若原文已满足要求可调用 finish_review。"
        "以下为原文章节格式，仅用于定位和修复。\n"
        + plan_markdown_rules(requirement_spec) + technical_plan_feedback_prompt(requirement_spec)
    )


def edit_technical_plan_with_agent(
    requirement_spec: dict[str, Any], existing_plan: dict[str, Any], *,
    settings: Settings, on_token: Callable[[str], None] | None = None, output: dict | None = None,
) -> dict[str, Any]:
    """运行受控的原生工具循环，读取内存候选，始终不写工作区正式文件。"""

    model = create_chat_model(settings, extra_model_kwargs=thinking_disabled_kwargs())
    backend = TechnicalPlanCandidateBackend()
    files = _candidate_files(requirement_spec, existing_plan)
    review = TechnicalPlanReview(backend)
    filesystem = FilesystemMiddleware(
        backend=backend,
        # 编辑规则已由上面的专用提示完整提供，避免默认提示宣称拥有已移除的写入和执行工具。
        system_prompt="",
        custom_tool_descriptions={
            "read_file": "读取候选或只读上下文的原始文本窗口。offset 从0开始，每次最多120行；"
            "代码块不含行号或额外展示缩进，可直接复制给 edit_file。",
            "edit_file": "精确替换内存候选中的唯一片段。先读取相关原文；优先提交最短唯一键值或文字，"
            "多行片段保留 read_file 代码块中的原始缩进。old_string 不匹配时按错误反馈修正后再试，"
            "多处匹配时扩大原文上下文。只允许 /technical-plan.md，replace_all 必须为 false。",
        },
        tool_token_limit_before_evict=None,
        human_message_token_limit_before_evict=None,
    )
    # 0.6.12 尚无 tools 构造参数；注册 Agent 前裁剪工具，同时限制模型绑定和实际调度能力。
    filesystem.tools = [tool for tool in filesystem.tools if tool.name in {"grep", "read_file", "edit_file"}]
    agent = create_agent(
        name="technical-plan-fragment-editor",
        model=model,
        tools=[review.completion_tool()],
        system_prompt=_editor_system_prompt(requirement_spec),
        middleware=[
            RunCancellationMiddleware(model),
            TechnicalPlanFileMiddleware(backend, backend.candidate_feedback),
            filesystem,
        ],
    )
    callbacks = [_PlanningTokenCallback(on_token)] if on_token else []
    # 从与文件工具完全相同的候选序列化文本预载，不引入第二份候选或额外模型调用。
    context = technical_plan_edit_context(
        requirement_spec.get("technical_plan_revision_scope"),
        file_data_to_string(files[TECHNICAL_PLAN_CANDIDATE_PATH]),
    )
    # 读取方式由模型按需选择，调用次数和图步数沿用框架原有运行限制。
    agent.invoke(
        {"messages": [{"role": "user", "content": "请核对原始要求与本轮反馈，需要修改时局部编辑并读回；已满足要求且无需修改时，说明结论并调用 finish_review。\n" + context}],
         "files": files},
        config={"callbacks": callbacks},
    )
    if review.completed and backend.successful_edits:
        raise ValueError("技术规划无变更复核与候选编辑冲突，不能把混合工具结果当作完成。")
    if backend.last_edit_error:
        raise ValueError("技术规划局部修改尚有未解决的工具错误：" + backend.last_edit_error)
    if not backend.successful_edits:
        if not review.completed:
            raise ValueError("技术规划模型没有应用任何局部修改；不能用回复文字冒充已修改候选。")
    source = backend.candidate_text() if backend.successful_edits else file_data_to_string(files[TECHNICAL_PLAN_CANDIDATE_PATH])
    candidate = parse_source(source)
    if output is not None:
        output["source"] = source
    return candidate

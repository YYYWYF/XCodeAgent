"""技术修订同批读取和搜索的展示活动，不参与工具执行或草稿修改。"""

from dataclasses import dataclass
from threading import Lock

from langchain.tools import ToolRuntime

from app.services.technical_planning_output import emit_technical_planning_activity


@dataclass
class _Activity:
    """记录一条展示活动的真实调用总数、返回数与失败数。"""

    label: str
    identity: str
    total: int = 1
    completed: int = 0
    failed: int = 0


class TechnicalPlanRevisionActivities:
    """同一模型回复内同类只读调用共用活动，其他操作仍单独展示。"""

    def __init__(self) -> None:
        """仅在本次修订会话中保存当前批次的展示分组。"""

        self.batch_id: str | None = None
        self.groups: dict[str, _Activity] = {}
        self.lock = Lock()

    def start(self, label: str, runtime: ToolRuntime | None = None) -> _Activity:
        """按原生模型消息与工具名称分组，不改变工具数量、参数或执行方式。"""

        with self.lock:
            if runtime is not None:
                message = runtime.state["messages"][-1]
                if self.batch_id != message.id:
                    self.batch_id = message.id
                    self.groups = {}
                name = next(call["name"] for call in message.tool_calls if call["id"] == runtime.tool_call_id)
                calls = [call for call in message.tool_calls if call["name"] == name]
                if len(calls) > 1:
                    if name not in self.groups:
                        identity = emit_technical_planning_activity(f"{label}（{len(calls)}次）")
                        self.groups[name] = _Activity(label, identity, total=len(calls))
                    return self.groups[name]
            return _Activity(label, emit_technical_planning_activity(label))

    def finish(self, activity: _Activity, *, failed: bool, raised: bool = False) -> None:
        """每次真实返回后原位更新活动，未全部返回前保持运行并保留失败次数。"""

        with self.lock:
            activity.completed += 1
            activity.failed += int(failed)
            if activity.total == 1:
                suffix = "失败" if raised else "未通过，等待修正" if failed else "完成"
                text = activity.label + suffix
                status = "failed" if failed else "completed"
            else:
                failures = f"，{activity.failed}次失败" if activity.failed else ""
                if activity.completed < activity.total:
                    text = f"{activity.label}（已完成{activity.completed}/{activity.total}次{failures}）"
                    status = "running"
                else:
                    suffix = "未全部成功" if activity.failed else "完成"
                    text = f"{activity.label}{suffix}（{activity.total}次{failures}）"
                    status = "failed" if activity.failed else "completed"
            emit_technical_planning_activity(text, call_id=activity.identity, status=status)

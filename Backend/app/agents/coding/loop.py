"""按实际工具反馈控制二次修改的重复探索和上下文大小。"""

import json
import logging
from hashlib import sha256
from threading import Lock
from time import monotonic

from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import ToolException

from .files import CodingFiles
from .history import project_history
from .reading import Observation, SourceRead, observation

logger = logging.getLogger(__name__)
_WRITES = {"write_file", "edit_file", "edit_file_batch", "delete_file"}
_IDLE_LIMIT = 420


class CodingProgress(AgentMiddleware):
    """按运行隔离记录相同操作、实际修改和验证结果，无进展时先纠偏再明确停止。"""

    def __init__(self, files: CodingFiles):
        """创建单次调用的进度记录。"""
        self.lock = Lock()
        self.files = files
        self.observations: dict[str, Observation] = {}
        self.visible = {}
        self.versions = {}
        self.gained = False
        self.evidence = self.checked = False
        self.search_hits = set()
        self.start = self.last_change = monotonic()
        self.calls = self.read_rounds = self.repeats = self.failures = self.writes = 0
        self.keys = set()
        self.latest = ""
        self.changed = False

    def _record_result(self, call: dict, view: Observation, result):
        """以实际可见行和结果判断信息增量，同一批内的工具只共同推进一轮。"""
        name = call["name"]
        if name in _WRITES:
            # 只刷新本轮已读区间，废弃修改前的搜索结果。外部改动必须通过新的读取才能建立版本。
            path = view.written
            for previous in self.observations.values():
                if path in previous.hits:
                    previous.invalidated = True
                if path and previous.source == path and path in self.files.documents:
                    previous.version = self.files.seen[path]
            self.writes += 1
            self.changed = True
            self.last_change = monotonic()
            self.keys.clear()
            self.search_hits.clear()
            self.failures = 0
            self.latest = ""
            logger.info("Coding Agent 已落盘，累计修改 %d 次，用时 %.1fs", self.writes, monotonic() - self.start)
            if view.receipt:
                return result.model_copy(update={"content": f"{result.content}\n{view.receipt}"})
            return result
        self.observations[call["id"]] = view
        if view.source:
            path = view.source
            shown = self.visible.get(path, set())
            end = min(len(self.files.documents.get(path, "").splitlines()), view.offset + view.limit)
            if view.version != self.versions.get(path) or any(i not in shown for i in range(view.offset, end)):
                self.gained = self.evidence = True
                return result
            # 仍然通过原生读取校验磁盘版本，不能在确认版本前按参数直接拦截。
            return result.model_copy(update={"content": f"重复读取，当前上下文已有第 {view.offset + 1}–{end} 行。"})
        digest = sha256(str(result.content).encode("utf-8")).digest()
        key = (name, digest)
        if key not in self.keys:
            self.gained = True
            self.keys.add(key)
            # 路径清单变化可帮助定位，但不能据此认定已拿到新源码。搜索命中从 1 开始计行。
            if name == "grep":
                hits = {(path, line) for path, lines in view.hits.items() for line in lines
                        if line - 1 not in self.visible.get(path, set())}
                self.evidence |= bool(hits - self.search_hits)
                self.search_hits.update(hits)
            elif name not in {"ls", "glob"}:
                self.evidence = True
        return result

    def wrap_tool_call(self, request, handler):
        """补充本实例的省略参数，并隔离并发工具对应的版本和行号。"""
        call = request.tool_call
        name = call["name"]
        args = dict(call["args"])
        if name == "read_file":
            args.setdefault("limit", SourceRead.model_fields["limit"].default)
        elif name == "grep":
            args.setdefault("output_mode", "content")
        view = Observation(content_search=name == "grep" and args.get("output_mode") == "content")
        token = observation.set(view)
        try:
            result = handler(request.override(tool_call={**call, "args": args}))
        except (ToolException, OSError, ValueError) as exc:
            if isinstance(exc, FileExistsError):
                reason = "文件已存在，请先读取再精确编辑。"
            elif isinstance(exc, OSError):
                reason = f"无法操作文件或运行命令，{type(exc).__name__}"
            else:
                reason = str(exc)
            result = ToolMessage(content=reason, name=name, tool_call_id=call["id"], status="error")
        finally:
            observation.reset(token)
        with self.lock:
            if name == "run_check":
                self.checked = True
            # 成功位置和失败诊断都只对应工具真正操作过的文件版本。
            if name in {"edit_file", "edit_file_batch"} and view.edit_version:
                self.observations[call["id"]] = view
            if getattr(result, "status", "") == "error":
                self.failures += 1
                self.latest = str(result.content)[:240]
                return result
            return self._record_result(call, view, result)

    def wrap_model_call(self, request, handler):
        """保留原始需求、完整工具调用配对和近期结果，压缩历史读取内容。"""
        self.calls += 1
        # 重复结果沿用原停止条件。新证据只影响探索提示，允许复杂任务继续跨目录定位。
        self.repeats = 0 if self.gained or self.changed or self.calls == 1 else self.repeats + 1
        if self.changed or self.checked:
            self.read_rounds = 0
        elif self.calls > 1:
            self.read_rounds += 1
        evidence = self.evidence
        self.changed = self.checked = self.gained = self.evidence = False
        elapsed = monotonic() - self.last_change
        if (self.repeats >= 5 or self.failures >= 6
                or elapsed > _IDLE_LIMIT or self.calls > 64):
            reason = (
                "已达到本轮模型调用上限，尚未完成修改。" if self.calls > 64 else
                f"已停止重复排查，最近 {self.read_rounds} 轮没有新的文件改动。"
            )
            if self.latest:
                reason += "最近一次工具错误为 " + self.latest
            logger.warning("Coding Agent 停止，轮数 %d，重复 %d，失败 %d", self.calls, self.repeats, self.failures)
            return ModelResponse(result=[AIMessage(content=json.dumps({
                "status": "failed", "summary": reason, "failureReason": reason, "stalled": True,
            }, ensure_ascii=False))])
        messages, self.visible = project_history(request, self.files, self.observations)
        self.versions = dict(self.files.seen)
        if self.read_rounds and (not evidence or self.read_rounds >= 2 or elapsed >= 30 or self.failures >= 3):
            if messages and isinstance(messages[-1], ToolMessage):
                item = messages[-1]
                progress = "本轮有新线索。" if evidence else "本轮未获得新信息或仅发现路径，请收窄搜索。"
                messages[-1] = item.model_copy(update={"content": str(item.content) +
                    f"\n已连续查阅 {self.read_rounds} 轮，当前可见 {sum(map(bool, self.visible.values()))} 个源码文件。"
                    f"{progress}距无修改时限还剩约 {int(_IDLE_LIMIT - elapsed)} 秒。"
                    "本轮先完成依据充分、可独立验证的修改，无需等其他问题全部查清。已满足则按要求提交结果。"
                    "仍需查证时，先用一句话说明缺少的具体事实，同轮沿相关符号或引用定向补齐。"
                    "避免重新遍历目录和无关配置。无法推进时说明卡点。"})
        return handler(request.override(messages=messages))

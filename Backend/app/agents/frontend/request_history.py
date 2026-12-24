"""仅投影模型可见历史；原始消息、工具审计和摘要事件均不修改。"""

import json
import os
from hashlib import sha256
from pathlib import PurePosixPath
from deepagents.middleware.filesystem import DEFAULT_READ_LIMIT, DEFAULT_READ_OFFSET

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.frontend.read_ledger import ReadCoverage
from app.agents.frontend.file_backend import file_revision, file_views_match


def fingerprint(value):
    """用稳定摘要绑定实际调用和返回正文，不复制源码。"""
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class FrontendRequestHistory:
    """以运行内可信回执绑定任务、步骤、文件版本及实际可见正文。"""

    def __init__(self, scope):
        """建立独享回执；恢复时缺失回执将保留历史并允许真实重读。"""
        self.scope = scope
        self.receipts = {}
        self.visible = set()
        self.reused = set()
        self.stats = {"removed_groups": 0, "completed_page": 0, "same_source_duplicate": 0,
                      "conservative_fallback": 0, "restore_reads": 0, "reused_reads": 0}
        self.omitted_reads = set()
        self.projected_reads = set()
        self.successors = {}
        self.source_versions = {}

    def clear(self):
        """运行结束释放回执及可见性，避免跨运行复用。"""
        self.receipts.clear()
        self.visible.clear()
        self.reused.clear()
        self.omitted_reads.clear()
        self.projected_reads.clear()
        self.successors.clear()
        self.source_versions.clear()
        getattr(self.scope, "system_source_hashes", {}).clear()
        self.stats = {"removed_groups": 0, "completed_page": 0, "same_source_duplicate": 0,
                      "conservative_fallback": 0, "restore_reads": 0, "reused_reads": 0}

    def projection_fallback(self):
        """撤销本轮投影计数，避免原历史回退后继续上报前一轮的裁剪收益。"""
        self.stats.update(removed_groups=0, completed_page=0, same_source_duplicate=0, isolated_failure_count=0,
                          conservative_fallback=1, candidates=None, removed_kind_counts={},
                          blocked_reason_counts={"projection_fallback": 1},
                          blocked_estimated_tokens={"projection_fallback": None}, elapsed_ms=None)
        self.projected_reads.clear()

    def observe(self, request, result, task, step, path, physical, before):
        """仅登记成功工具交换及已实际推进的步骤边界。"""
        if not isinstance(result, ToolMessage) or result.status != "success":
            return
        call = request.tool_call
        name = call["name"]
        calls = getattr(request.state.get("messages", [])[-1], "tool_calls", []) if getattr(request, "state", {}).get("messages") else []
        solo = len(calls) == 1 and calls[0] == call
        advanced = (solo and name == "advance_frontend_step" and self.scope.step == step + 1
                    and self.scope.current and self.scope.current["id"] == task)
        completed = (solo and name == "complete_frontend_task" and step == 4 and self.scope.step == 0
                     and self.scope.index > 0 and self.scope.packets[self.scope.index - 1]["id"] == task
                     and self.scope.completed_reports.get(task) == call["args"])
        version = self.scope.reads.version(physical)
        if name in {"write_file", "edit_file"}:
            version = self._written_version(path, physical)
            notice = self.scope.mutation_notice or {}
            # 前置版本必须同时来自授权边界和实际写入句柄检查，不能连接外部改动。
            if (before is not None and notice.get("before_version") == before
                    and version and version[1] and len(before) == 5
                    and before[:2] == version[:2]):
                self.successors[(task, path, before)] = version
        if name == "read_file" and (before is None or before != version):
            return
        if name not in {"read_file", "write_file", "edit_file", "grep", "code_graph_context"} and not (advanced or completed):
            return
        if name == "read_file" and any(self.receipts[key]["path"] == path
                                       and self.receipts[key]["task"] == task
                                       and self.receipts[key]["version"] == before for key in self.omitted_reads):
            self.stats["restore_reads"] += 1
        self.receipts[call["id"]] = {
            "task": task, "step": step, "name": name, "path": path,
            "call": fingerprint(call), "body": fingerprint(result.content),
            "metadata": fingerprint(result.additional_kwargs),
            "version": version, "advanced": bool(advanced), "completed": bool(completed),
            "before": before,
            "args": {key: call["args"].get(key, default)
                     for key, default in (("offset", DEFAULT_READ_OFFSET), ("limit", DEFAULT_READ_LIMIT))},
        }
        return self.receipts[call["id"]]

    def _written_version(self, path, physical):
        """将写入回执绑定到实际候选字节，不能把并发外部修改的版本记为写入结果。"""
        digest = (self.scope.mutation_notice or {}).get("content_sha256")
        if not physical or not digest:
            return None
        try:
            before = physical.stat()
            fd = os.open(physical, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not file_views_match(before, opened):
                    return None
                actual = sha256()
                for chunk in iter(lambda: stream.read(65536), b""):
                    actual.update(chunk)
                if file_revision(os.fstat(stream.fileno())) != file_revision(opened):
                    return None
            if (actual.hexdigest() != digest or
                    self.scope.reads.version(self.scope.physical_path(path)) != file_revision(before)):
                return None
            return file_revision(before)
        except (OSError, ValueError):
            return None

    def _receipt(self, call, result):
        """未知、被截断或已替换的交换不得借用旧回执。"""
        receipt = self.receipts.get(call["id"])
        if (receipt and isinstance(result, ToolMessage) and isinstance(result.content, str) and result.status == "success"
                and result.tool_call_id == call["id"] and receipt["call"] == fingerprint(call)
                and receipt["body"] == fingerprint(result.content)
                and receipt["metadata"] == fingerprint(result.additional_kwargs)
                and not result.response_metadata
                and not (result.additional_kwargs.keys() - {"changed", "no_change", "revert_detected"})):
            return receipt
        return None

    def project(self, messages, *, with_platform_state=False):
        """以独立推进证据构造幂等视图，保持原消息和严格读取复用。"""
        from app.agents.frontend.history_projection import project_history

        return project_history(self, messages, with_platform_state=with_platform_state)

    def is_private_page_target(self, task, path):
        """仅判断正式页面归属及跨页消费者，物理版本由当次投影统一验证。"""
        if not task or path not in task["target_files"]:
            return False
        entry = task["implementation_contract"].get("page_entry")
        if not entry or not PurePosixPath(path).is_relative_to(PurePosixPath(entry).parent):
            return False
        known_packet = {"id", "unit_id", "kind", "owner", "stage", "target_files", "allowed_paths",
                        "change_scope", "execution_steps", "step_contracts", "_verified_shared_api_owners",
                        "implementation_contract", "acceptance_rules"}
        known_contract = {"app", "pages", "frontend_pages", "page_implementation_contracts", "api_contracts",
                          "entities", "data_sources", "authorization_manifest", "authorization_actions",
                          "template_context", "frontend_standards", "frontend_design", "design_read_paths",
                          "approved_revision", "repair_instructions", "page_entry", "api_dependencies",
                          "type_and_constant_files", "template_read_dependencies", "confirmed_design", "page_template"}
        for packet in self.scope.packets:
            implementation = packet["implementation_contract"]
            if (packet.keys() - known_packet or implementation.keys() - known_contract
                    or implementation.get("approved_revision") or implementation.get("repair_instructions")):
                return False
            if packet["id"] != task["id"]:
                serialized = json.dumps(packet, ensure_ascii=False)
                # 冻结设计使用相对虚拟路径，任务引用也可能只携带前序任务身份。
                if (path.lstrip("/") in serialized
                        or json.dumps(task["id"], ensure_ascii=False) in serialized):
                    return False
        return True

    def commit_visible(self, messages, *, source_versions=None):
        """以最终请求正文更新可复用读取集合，摘要或截断立即使旧正文失效。"""
        self.visible = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)
                        and m.tool_call_id in self.receipts
                        and fingerprint(m.content) == self.receipts[m.tool_call_id]["body"]}
        self.omitted_reads = (self.omitted_reads | self.projected_reads) - self.visible
        self.source_versions = dict(source_versions or {})

    def reuse_read(self, request, path, physical, version):
        """权限通过后，仅复用最终请求仍完整覆盖的同版本正文；连续再读放行恢复。"""
        args = request.tool_call["args"]
        offset, limit = args.get("offset", DEFAULT_READ_OFFSET), args.get("limit", DEFAULT_READ_LIMIT)
        if (type(offset) is not int or type(limit) is not int or offset < 0 or limit <= 0
                or not version or not version[1]):
            return None
        key = (self.scope.retry.identity(), path, version, offset, limit)
        if key in self.reused:
            return None
        if (self.source_versions.get(path) == version
                and self.scope.reads.version(physical) == version):
            self.reused.add(key)
            self.stats["reused_reads"] += 1
            return ToolMessage(content="该文件同版本完整正文已在平台源码快照中，请复用；确需补读时再次调用将真实读取。",
                               name="read_file", tool_call_id=request.tool_call["id"])
        if not self.visible:
            return None
        messages = request.state.get("messages", [])
        coverage = ReadCoverage(version)
        for message in messages:
            if not isinstance(message, ToolMessage) or message.tool_call_id not in self.visible:
                continue
            receipt = self.receipts.get(message.tool_call_id)
            if (receipt and receipt["task"] == key[0] and receipt["name"] == "read_file"
                    and receipt["path"] == path and receipt["version"] == version
                    and fingerprint(message.content) == receipt["body"] and isinstance(message.content, str)):
                coverage.record(**receipt["args"], content=message.content, step=self.scope.step)
        end = min(offset + limit, coverage.eof) if coverage.eof is not None else offset + limit
        if end <= offset or not any(a <= offset and end <= b for a, b in coverage.ranges):
            return None
        if self.scope.reads.version(physical) != version:
            return None
        self.reused.add(key)
        self.stats["reused_reads"] += 1
        return ToolMessage(content="本范围同版本正文已完整保留在当前上下文，请复用。若确需恢复正文，再次读取将执行真实读取。",
                           name="read_file", tool_call_id=request.tool_call["id"])

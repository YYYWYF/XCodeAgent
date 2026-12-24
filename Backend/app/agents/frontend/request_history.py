"""仅投影模型可见历史；原始消息、工具审计和摘要事件均不修改。"""

import json
import os
from hashlib import sha256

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

    def clear(self):
        """运行结束释放回执及可见性，避免跨运行复用。"""
        self.receipts.clear()
        self.visible.clear()
        self.reused.clear()

    def observe(self, request, result, task, step, path, physical, before):
        """仅登记成功工具交换及已实际推进的步骤边界。"""
        if not isinstance(result, ToolMessage) or result.status != "success":
            return
        call = request.tool_call
        name = call["name"]
        advanced = (name == "advance_frontend_step" and self.scope.step == step + 1
                    and self.scope.current and self.scope.current["id"] == task)
        version = self.scope.reads.version(physical)
        if name in {"write_file", "edit_file"}:
            version = self._written_version(path, physical)
        if name == "read_file" and (before is None or before != version):
            return
        if name not in {"read_file", "write_file", "edit_file"} and not advanced:
            return
        self.receipts[call["id"]] = {
            "task": task, "step": step, "name": name, "path": path,
            "call": fingerprint(call), "body": fingerprint(result.content),
            "version": version, "advanced": bool(advanced),
            "args": {key: call["args"].get(key, default)
                     for key, default in (("offset", 0), ("limit", 2000))},
        }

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
                and receipt["body"] == fingerprint(result.content)):
            return receipt
        return None

    def project(self, messages):
        """只在完整成功推进之后压缩无正文说明的已完成写入交换。"""
        groups = []
        index = 0
        while index < len(messages):
            message = messages[index]
            calls = message.tool_calls if isinstance(message, AIMessage) else []
            results = messages[index + 1:index + 1 + len(calls)]
            receipts = [self._receipt(call, result) for call, result in zip(calls, results)]
            safe = (calls and len(results) == len(calls) and all(receipts)
                    and not message.content and not (message.additional_kwargs.keys() - {"tool_calls"})
                    and len({call["id"] for call in calls}) == len(calls))
            if safe:
                groups.append((index, index + len(calls) + 1, receipts))
                index += len(calls) + 1
            else:
                index += 1
        boundaries = {(r["task"], r["step"]): end for _, end, receipts in groups
                      for r in receipts if r["advanced"] and len(receipts) == 1}
        replacements = {}
        seen_reads = set()
        for start, end, receipts in groups:
            if self.scope.retry.failures:
                continue  # 未解决错误可能需要原操作对照，保守保留完整交换。
            if not all(end <= boundaries.get((r["task"], r["step"]), -1) for r in receipts):
                continue
            if any(r["task"] != (self.scope.current or {}).get("id") for r in receipts):
                continue
            if any(not r["version"] or not r["version"][1] or r["version"] != self.scope.reads.version(
                    self.scope.physical_path(r["path"])) for r in receipts):
                continue
            if all(r["name"] in {"write_file", "edit_file"} for r in receipts):
                facts = [{key: r[key] for key in ("task", "step", "name", "path", "version")}
                         | {"result": "success", "source_body": "omitted; read current file if needed"}
                         for r in receipts]
                replacements[start] = (end, HumanMessage(
                    content="平台工具事实（不是当前源码或业务验收）：" + json.dumps(facts, ensure_ascii=False),
                    id=f"frontend-facts-{messages[start].id or start}"))
            elif all(r["name"] == "read_file" for r in receipts):
                keys = [(r["task"], r["path"], r["version"], r["body"], fingerprint(r["args"])) for r in receipts]
                if all(key in seen_reads for key in keys):
                    replacements[start] = (end, None)
                else:
                    seen_reads.update(keys)
        projected = []
        index = 0
        while index < len(messages):
            if index in replacements:
                index, fact = replacements[index]
                if fact:
                    projected.append(fact)
            else:
                projected.append(messages[index])
                index += 1
        return projected

    def commit_visible(self, messages):
        """以最终请求正文更新可复用读取集合，摘要或截断立即使旧正文失效。"""
        self.visible = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)
                        and m.tool_call_id in self.receipts
                        and fingerprint(m.content) == self.receipts[m.tool_call_id]["body"]}

    def reuse_read(self, request, path, physical, version):
        """权限通过后，仅复用最终请求仍完整覆盖的同版本正文；连续再读放行恢复。"""
        args = request.tool_call["args"]
        offset, limit = args.get("offset", 0), args.get("limit", 2000)
        if (type(offset) is not int or type(limit) is not int or offset < 0 or limit <= 0
                or not version or not version[1]):
            return None
        key = (self.scope.retry.identity(), path, version, offset, limit)
        if key in self.reused or not self.visible:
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
        return ToolMessage(content="本范围同版本正文已完整保留在当前上下文，请复用。若确需恢复正文，再次读取将执行真实读取。",
                           name="read_file", tool_call_id=request.tool_call["id"])

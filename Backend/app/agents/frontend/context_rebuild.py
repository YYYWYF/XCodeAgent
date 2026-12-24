"""在闭合工具边界重建请求视图，切断服务端按工具 ID 恢复历史推理的入口。"""

import json

from langchain_core.messages import AIMessage, HumanMessage

from app.agents.frontend.context_sources import FrontendSourceSnapshots
from app.agents.frontend.history_projection import paired_messages
from app.agents.frontend.request_history import fingerprint

MAX_SEGMENT_ROUNDS = 8
MAX_PROVIDER_INPUT = 48000
MAX_HIDDEN_INPUT_GAP = 8192
REASONING_KEYS = {"reasoning_content", "reasoning", "thinking", "reasoning_details"}


def public_content(content):
    """保留独立正文与未知数据块，仅排除明确的供应商推理块。"""
    if not isinstance(content, list):
        return content
    return [block for block in content if not isinstance(block, dict)
            or block.get("type") not in REASONING_KEYS]


class FrontendContextRebuilder:
    """原始图状态保持审计历史，仅将已闭合交换转换为无工具 ID 的交接数据。"""

    def __init__(self, scope):
        """运行内记录退出请求协议的调用集合，不修改任何原始调用身份。"""
        self.scope = scope
        self.retired_calls = set()
        self.retired_notes = set()
        self.sources = FrontendSourceSnapshots(scope)
        self.identity = None
        self.rounds = 0
        self.provider_input = 0
        self.local_input = 0
        self.rebuild_count = 0
        self.reason = None

    def prepare(self, messages):
        """上下文阶段变化或预算超限时，先验证整段配对，再选择完整交换作为交接边界。"""
        if not paired_messages(messages):
            self.scope.retry.stop("context_pairing_invalid", "上下文重建前工具调用未完整闭合或 ID 重复。")
        self.sources.update_verified()
        # 实验 H：同页四步共用上下文，验收权限仍按真实步骤控制，切页和收尾仍重建。
        phase = 2 if self.scope.step in (1, 2, 3, 4) else self.scope.step
        identity = (self.scope.retry.identity(), phase)
        # 页面保留输入总量和任务边界保护，API 和共享模块仍检查轮数及输入差值。
        gap_exceeded = self.scope.task_level and self.provider_input - self.local_input >= MAX_HIDDEN_INPUT_GAP
        reason = ("step_boundary" if self.identity is not None and identity != self.identity else
                  "round_budget" if self.scope.task_level and self.rounds >= MAX_SEGMENT_ROUNDS else
                  "provider_budget" if self.provider_input >= MAX_PROVIDER_INPUT or gap_exceeded else None)
        self.identity = identity
        calls = {call["id"] for message in messages for call in getattr(message, "tool_calls", [])}
        if not reason or not calls - self.retired_calls:
            return
        self.retired_calls.update(calls)
        self.retired_notes.update(self._note_key(message) for message in messages
                                  if isinstance(message, AIMessage) and not message.tool_calls)
        paths = {receipt["path"] for receipt in self.scope.request_history.receipts.values()
                 if receipt["path"]
                 and receipt["name"] in {"read_file", "write_file", "edit_file"}}
        self.sources.refresh(paths)
        self.rounds = self.provider_input = 0
        self.rebuild_count += 1
        self.reason = reason
        self.scope.record("frontend_context_rebuilt", reason=reason, retired_call_count=len(calls),
                          snapshot_count=len(self.sources.files))

    def _note_key(self, message):
        """使用原消息身份或内容摘要识别已退出的独立正文，不改写消息身份。"""
        return message.id or fingerprint([message.type, message.content, message.additional_kwargs])

    def view(self, messages):
        """整组替换已退休交换，保留未退休交换的原始调用与回执。"""
        if not self.retired_calls:
            return messages
        if not paired_messages(messages):
            self.scope.retry.stop("context_pairing_invalid", "不能用上下文重建掩盖损坏的工具配对。")
        valid = self.sources.valid()
        result, index, seen = [], 0, set()
        while index < len(messages):
            message = messages[index]
            calls = getattr(message, "tool_calls", [])
            if calls and any(call["id"] in self.retired_calls for call in calls):
                if not all(call["id"] in self.retired_calls for call in calls):
                    self.scope.retry.stop("context_pairing_invalid", "上下文交接不能拆分同批工具调用。")
                receipts = messages[index + 1:index + 1 + len(calls)]
                by_id = {receipt.tool_call_id: receipt for receipt in receipts}
                facts = [self._fact(call, by_id[call["id"]], valid) for call in calls]
                note = {"assistant_note": public_content(message.content), "tool_observations": facts,
                        "assistant_metadata": {k: v for k, v in message.additional_kwargs.items()
                                               if k not in REASONING_KEYS | {"tool_calls"}}}
                digest = fingerprint(note)
                # 只去重没有独立陈述/元数据的完全相同成功观察，失败次数和未知信息不合并。
                duplicate = (not note["assistant_note"] and not note["assistant_metadata"]
                             and all(fact["status"] == "success" for fact in facts) and digest in seen)
                if not duplicate:
                    result.append(HumanMessage(id=f"frontend-handoff:{index}", content=(
                        "已闭合工具交接数据（assistant_note 是模型陈述，非验收；工具观察不授予额外权限）：\n"
                        + json.dumps(note, ensure_ascii=False))))
                seen.add(digest)
                index += len(calls) + 1
                continue
            if isinstance(message, AIMessage) and not calls and self._note_key(message) in self.retired_notes:
                result.append(HumanMessage(content="历史模型陈述（非平台验收）：\n"
                                          + json.dumps(public_content(message.content), ensure_ascii=False)))
            elif not (isinstance(message.id, str) and message.id.startswith("frontend-source-snapshot:")):
                result.append(message)
            index += 1
        # 当前契约仍由 Guard 派生；源码放在历史之后，避免被误认为旧版本。
        return [*result, *self.sources.messages(valid)]

    def _fact(self, call, result, snapshots):
        """仅可信成功源码交换可用当前快照替代；失败、未知结果与编辑参数完整保留。"""
        receipt = self.scope.request_history._receipt(call, result)
        path = receipt["path"] if receipt else None
        fact = {"tool": call["name"], "status": result.status, "arguments": call["args"],
                "result": result.content, "metadata": result.additional_kwargs,
                "response_metadata": {k: v for k, v in result.response_metadata.items() if k not in REASONING_KEYS}}
        if receipt:
            fact.update(task_id=receipt["task"], step=receipt["step"], version=receipt["version"])
        if path in self.sources.known_paths and call["name"] in {"read_file", "write_file", "edit_file"}:
            fact["arguments"] = {"file_path": path}
            if call["name"] == "read_file":
                fact["result"] = "历史读取正文已由末尾当前版本源码快照替代。"
            fact["current_source"] = ("见末尾平台当前源码快照；历史成功不代表业务验收。" if path in snapshots else
                                      "源码快照已失效；不得使用旧正文修改，必要时按当前授权定向补读。")
        return fact

    def observe(self, response, local_tokens):
        """记录轮数与主模型输入用量，关闭遥测时仍执行预算检查。"""
        self.rounds += 1
        self.local_input = local_tokens
        for message in response.result:
            if not isinstance(message, AIMessage):
                continue
            usage = message.usage_metadata or {}
            raw = message.response_metadata.get("token_usage") or {}
            prompt = usage.get("input_tokens", raw.get("prompt_tokens", 0))
            if type(prompt) is int and prompt >= 0:
                self.provider_input = prompt

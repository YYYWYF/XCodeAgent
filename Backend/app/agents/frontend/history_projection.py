"""从已闭合真实交换派生请求视图，不保存第二份运行状态。"""

import json
from collections import Counter, defaultdict, deque
from functools import cache
from time import perf_counter

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.frontend.control_projection import redundant_step_control
from app.agents.frontend.request_history import fingerprint
from app.agents.frontend.source_working_set import active_source_groups
from app.agents.frontend.task_packet import PAGE


def paired_messages(messages):
    """核对唯一调用 ID 和完整回执，不接受孤立、重复或跨轮悬空的调用。"""
    seen, pending = set(), set()
    for message in messages:
        calls = getattr(message, "tool_calls", [])
        if calls and pending:
            return False
        for call in calls:
            if not call.get("id") or call["id"] in seen:
                return False
            seen.add(call["id"])
            pending.add(call["id"])
        if isinstance(message, ToolMessage):
            if message.tool_call_id not in pending:
                return False
            pending.remove(message.tool_call_id)
        elif pending and not calls:
            return False
    return not pending


def _groups(history, messages):
    """单次扫描配对并独立识别推进；AI 正文和元数据不影响真实边界。"""
    groups, boundaries, completed = [], {}, {}
    ids = Counter(call["id"] for message in messages if isinstance(message, AIMessage) for call in message.tool_calls)
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.tool_calls if isinstance(message, AIMessage) else []
        if not calls:
            index += 1
            continue
        end = index + len(calls) + 1
        results = messages[index + 1:end]
        receipts = [history._receipt(call, result) for call, result in zip(calls, results)]
        paired = len(results) == len(calls) and all(ids[c["id"]] == 1 for c in calls)
        trusted = paired and all(receipts)
        if trusted and len(receipts) == 1:
            receipt = receipts[0]
            if receipt["advanced"]:
                boundaries[(receipt["task"], receipt["step"])] = end
            if receipt["completed"] and history.scope.outcomes.get(receipt["task"]) in {"completed", "already_satisfied"}:
                completed[receipt["task"]] = end
        reason = None
        if not paired:
            reason = "invalid_pair"
        elif not trusted:
            reason = "unknown_receipt"
        elif message.additional_kwargs.keys() - {"tool_calls"}:
            reason = "unknown_metadata"
        elif not isinstance(message.content, str):
            reason = "provider_protocol"
        elif message.content:
            reason = "independent_content"
        groups.append((index, end, receipts, reason))
        index = end if trusted else index + 1
    return groups, boundaries, completed


def _versions(history, groups):
    """每路径只采样一次当前版本，反向遍历可信写入链，线性计算可继承版本。"""
    current, reverse = {}, defaultdict(list)
    for _, _, receipts, reason in groups:
        for receipt in receipts:
            if receipt and receipt["path"] and receipt["path"] not in current:
                try:
                    current[receipt["path"]] = history.scope.reads.version(history.scope.physical_path(receipt["path"]))
                except (ValueError, OSError):
                    current[receipt["path"]] = None
    for (task, path, before), after in history.successors.items():
        reverse[(task, path, after)].append((task, path, before))
    reachable = set()
    queue = deque((receipt["task"], receipt["path"], current.get(receipt["path"]))
                  for _, _, receipts, _ in groups for receipt in receipts if receipt and receipt["path"])
    while queue:
        key = queue.popleft()
        if key in reachable or not key[2] or not key[2][1]:
            continue
        reachable.add(key)
        queue.extend(reverse.get(key, ()))
    return current, reachable


def _failure_reason(history, receipts, private, current, completed_candidate):
    """仅隔离能证明独立的跨页读取失败，同页、共享和未知失败继续保护。"""
    scope = history.scope
    for key in scope.retry.failures:
        if len(key) < 2 or key[0] == "@call":
            return "unknown_failure_scope"
        category = key[1]
        if category in {"file_version_conflict", "content_match_failed"} and len(key) == 3:
            return "active_related_failure"  # 写入冲突可能依赖旧参数或回滚对照。
        if category not in {"permission_denied", "tool_result_error"} or len(key) != 4:
            return "unknown_failure_scope"
        tool, path = key[2:]
        if tool != "read_file" or not isinstance(path, str) or not path.startswith("/"):
            return "unknown_failure_scope"
        if any(r["task"] == key[0] or path == r["path"] for r in receipts):
            return "active_related_failure"
        if not private(key[0], path):
            return "unknown_failure_scope"
        # 两侧均为独占文件时，失败页从活动变为完成也不应使前页源码回流。
        finished = scope.outcomes.get(key[0]) in {"completed", "already_satisfied"}
        if completed_candidate and (finished or key[0] == (scope.current or {}).get("id")):
            continue
        if not finished:
            return "unknown_failure_scope"
        if path not in current:
            try:
                current[path] = scope.reads.version(scope.physical_path(path))
            except (ValueError, OSError):
                current[path] = None
        if not current[path] or not current[path][1]:
            return "unknown_failure_scope"
    return None


def _live_writes(scope, groups, current):
    """只索引当前普通页面本步中能与最终物理版本对齐的真实成功写入。"""
    task = scope.current
    if not task or task["kind"] != PAGE or scope.step not in {2, 3}:
        return {}
    contract = task["implementation_contract"]
    if contract.get("approved_revision") or contract.get("repair_instructions"):
        return {}
    targets = set(task["target_files"]) & scope.readable()
    return {r["path"]: start for start, _, receipts, reason in groups
            if not reason and all(item["name"] in {"write_file", "edit_file"} for item in receipts)
            for r in receipts if r["task"] == task["id"] and r["step"] == scope.step
            and r["path"] in targets and r["version"] and r["version"] == current.get(r["path"])}


def project_history(history, messages, *, with_platform_state):
    """按正式完成、步骤推进或本步可信后继精简源码，保留未知和混合交换。"""
    started = perf_counter()
    groups, boundaries, completed = _groups(history, messages)
    current, reachable = _versions(history, groups)
    replacements, seen_reads = {}, set()
    blocked, kinds = Counter(), Counter()
    blocked_tokens = {}
    counts = {"completed_page": 0, "same_source_duplicate": 0, "conservative_fallback": 0,
              "isolated_failure_count": 0}
    tasks = {packet["id"]: packet for packet in history.scope.packets}
    live_writes = _live_writes(history.scope, groups, current)
    source_groups = active_source_groups(history, messages, groups, current)
    source_reads = {(r["task"], r["path"], r["version"], r["body"], fingerprint(r["args"]))
                    for start, _, receipts, _ in groups if start in source_groups
                    for r in receipts if r and r["name"] == "read_file"}

    @cache
    def private(task_id, path):
        """同一轮每个文件只检查一次独占性，切页或合同变化后重新判断。"""
        return history.is_private_page_target(tasks.get(task_id), path)

    failure_cache = {}
    for start, end, receipts, reason in groups:
        names = {r["name"] for r in receipts if r}
        # 先完成全历史边界索引，再移除整组；仅摘要预算和最终请求含权威证据。
        if (with_platform_state and not reason and len(receipts) == 1 and receipts[0]["advanced"]
                and redundant_step_control(history.scope, receipts[0], messages[start], messages[start + 1])):
            replacements[start] = (end, None)
            kinds["redundant_step_control"] += 1
            continue
        if not reason and "read_file" in names and len(names) > 1:
            reason = "mixed_exchange"
        if not reason and start in source_groups:
            reason = "active_source_dependency"
        completed_candidate = not reason and all(
            end < completed.get(r["task"], -1) and r["name"] in {"read_file", "write_file", "edit_file"}
            and (r["task"], r["path"], r["version"]) in reachable and private(r["task"], r["path"])
            for r in receipts)
        if not reason:
            key = (completed_candidate, tuple((r["task"], r["path"], r["name"]) for r in receipts))
            if key not in failure_cache:
                failure_cache[key] = _failure_reason(history, receipts, private, current, completed_candidate)
            reason = failure_cache[key]
        if not reason and completed_candidate:
            replacements[start] = (end, None)
            counts["completed_page"] += 1
            inherited = any(r["version"] != current[r["path"]] for r in receipts)
            kinds["completed_page_successor" if inherited else "other"] += 1
            continue
        same_step = False
        if not reason and not all(end <= boundaries.get((r["task"], r["step"]), -1) for r in receipts):
            # 不拆同批调用，必须存在严格位于本组之后的当前版本写入，且下方仍要验证整条链。
            same_step = all(r["step"] == history.scope.step and end <= live_writes.get(r["path"], -1)
                            and r["version"] != current.get(r["path"]) for r in receipts)
            if not same_step:
                reason = "missing_committed_boundary"
        if not reason and any(r["task"] != (history.scope.current or {}).get("id") for r in receipts):
            reason = "missing_committed_boundary"
        if not reason and not names <= {"read_file", "write_file", "edit_file"}:
            reason = "mixed_exchange"
        if not reason and any((r["task"], r["path"], r["version"]) not in reachable for r in receipts):
            reason = "invalid_version_chain"
        kind = None
        if not reason and names <= {"write_file", "edit_file"}:
            # 当前源码必须可按原权限恢复；修订/Repair 保留原始对照。
            task = history.scope.current
            if (any(r["path"] not in history.scope.readable() for r in receipts)
                    or task["implementation_contract"].get("approved_revision")
                    or task["implementation_contract"].get("repair_instructions")):
                reason = "required_source_unavailable"
            else:
                facts = [{key: r[key] for key in ("task", "step", "name", "path")}
                         | {"result": "success", "superseded": r["version"] != current.get(r["path"]),
                            "source_body": "omitted; not current source or acceptance"}
                         | messages[start + 1 + index].additional_kwargs for index, r in enumerate(receipts)]
                replacements[start] = (end, HumanMessage(
                    content="平台工具事实（不是当前源码或业务验收）：" + json.dumps(facts, ensure_ascii=False),
                    id=f"frontend-facts-{messages[start].id or start}"))
                kind = "same_step_stale_write" if same_step else "write_arguments"
        elif not reason and names == {"read_file"}:
            keys = [(r["task"], r["path"], r["version"], r["body"], fingerprint(r["args"])) for r in receipts]
            stale = all(r["version"] != current.get(r["path"]) and r["path"] in history.scope.readable()
                        and r["path"] in history.scope.current["target_files"] for r in receipts)
            if stale or all(key in seen_reads or key in source_reads for key in keys):
                replacements[start] = (end, None)
                kind = "same_step_stale_read" if same_step else ("stale_read" if stale else "duplicate_read")
                counts["same_source_duplicate"] += int(not stale)
            else:
                seen_reads.update(keys)
                reason = "required_source_unavailable"
        if kind:
            kinds[kind] += 1
        if reason:
            blocked[reason] += 1
            # 禁用观测时不序列化额外正文或计数 Token。
            from app.observability import telemetry
            if telemetry.enabled():
                counter = getattr(history, "token_counter", None)
                try:
                    tokens = counter(messages[start:end]) if counter else None
                except Exception:
                    tokens = None
                if tokens is None or reason in blocked_tokens and blocked_tokens[reason] is None:
                    blocked_tokens[reason] = None
                else:
                    blocked_tokens[reason] = blocked_tokens.get(reason, 0) + tokens
    counts["conservative_fallback"] = sum(blocked.values())
    # 一次投影中只有所有失败均被证明独立才可能裁剪，每条失败只计一次。
    if replacements:
        counts["isolated_failure_count"] = len(history.scope.retry.failures)
    history.stats.update(counts, removed_groups=len(replacements), candidates=len(groups),
                         blocked_reason_counts=dict(blocked), removed_kind_counts=dict(kinds),
                         blocked_estimated_tokens=blocked_tokens, elapsed_ms=(perf_counter() - started) * 1000)
    history.projected_reads = {call["id"] for start, (end, _) in replacements.items()
                               for message in messages[start:end] if isinstance(message, AIMessage)
                               for call in message.tool_calls if history.receipts[call["id"]]["name"] == "read_file"}
    projected, index = [], 0
    while index < len(messages):
        if index in replacements:
            index, fact = replacements[index]
            if fact:
                projected.append(fact)
        else:
            projected.append(messages[index])
            index += 1
    return projected

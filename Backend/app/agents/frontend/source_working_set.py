"""从实际消息中的完整源码和成功增量选择活动页不可裁剪的工作集。"""

from app.agents.frontend.read_ledger import ReadCoverage
from app.agents.frontend.task_packet import PAGE


def active_source_groups(history, messages, groups, current):
    """反向保护当前文件所需的源码基线与编辑链，不主动读取磁盘或合成源码。"""
    scope = history.scope
    task = scope.current
    if not task or task["kind"] != PAGE or scope.step not in {2, 3, 4}:
        return set()
    targets = set(task["target_files"]) & scope.readable()
    protected = set()
    for path in targets:
        required = current.get(path)
        coverage = ReadCoverage(required)
        chain = set()
        candidates = set()
        resolved = False
        for start, end, receipts, reason in reversed(groups):
            # 未知组由原投影保守保留；这里只使用已有可信回执，不借用模型自由正文。
            for index, receipt in enumerate(receipts):
                if (not receipt or receipt["task"] != task["id"] or receipt["path"] != path
                        or receipt["name"] not in {"read_file", "write_file", "edit_file"}):
                    continue
                candidates.add(start)
                if resolved or not required or not required[1] or receipt["version"] != required:
                    continue
                call = messages[start].tool_calls[index]
                result = messages[start + 1 + index]
                name = receipt["name"]
                if name == "read_file":
                    offset, limit = receipt["args"]["offset"], receipt["args"]["limit"]
                    if type(offset) is not int or type(limit) is not int or offset < 0 or limit <= 0:
                        continue
                    chain.add(start)
                    covered = coverage.record(offset, limit, result.content, scope.step)
                    resolved = covered["full_read"]
                elif name == "write_file" and isinstance(call["args"].get("content"), str):
                    # write 的回执已在原观察边界绑定实际落盘字节和文件身份。
                    chain.add(start)
                    resolved = True
                elif name == "edit_file":
                    before = receipt["before"]
                    if result.additional_kwargs.get("no_change") is True:
                        continue
                    chain.add(start)
                    if (before and before != required
                            and history.successors.get((task["id"], path, before)) == required):
                        # 当前源码需要前一个完整版本和本次编辑；不能仅因旧版仍可从磁盘恢复就删除。
                        required = before
                        coverage = ReadCoverage(required)
        # 摘要、外部改动或缺少完整基线时，不把剩余的局部源码和增量继续裁成空壳事实。
        protected.update(chain if resolved else candidates)
    return protected

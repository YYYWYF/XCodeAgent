"""管理 Contract 片段身份及完整输出截断后的批次预算。"""

from hashlib import sha256
import json
import math


def fragment_digest(value) -> str:
    """用稳定内容身份缓存任务，批次重排不依赖数组序号。"""

    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def contract_part_prefix(contract_id: str) -> str:
    """对子片段的 Contract 归属编码，避免 ID 含冒号时前缀误匹配。"""

    return f"contract-part:{fragment_digest(contract_id)}:"


def approximate_tokens(value) -> int:
    """以紧凑 JSON 的 UTF-8 字节数保守估量，结果不是供应商真实 token 计数。"""

    return math.ceil(len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) / 2)


def batch_output_target(max_output_tokens: int) -> int:
    """明确截断后，每批使用最多三千五或模型输出预算的四分之一。"""

    if max_output_tokens <= 0:
        raise ValueError("技术规划输出预算必须为正数。")
    return min(3500, max_output_tokens // 4)


def pack_groups(items: list, *, limit: int, target: int, weight) -> list[list]:
    """按稳定输入顺序装箱，同时限制条目数和保守输出体量。"""

    groups, current, total = [], [], 0
    for item in items:
        cost = weight(item)
        if current and (len(current) >= limit or total + cost > target):
            groups.append(current)
            current, total = [], 0
        current.append(item)
        total += cost
    if current:
        groups.append(current)
    return groups

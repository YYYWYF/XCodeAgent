"""技术规划的 Markdown 原文与验收索引。所有读取均校验同一版原文，写入失败时整组回滚。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import RLock

from app.branding import WORKSPACE_ARTIFACT_DIR

from app.workspace.prd_documents import _replace
from app.workspace.technical_plan_source import parse_source, render_source
from app.workspace.technical_plan_projection import (
    assemble, business, index_bytes as serialize_index, index_for, workflow_state,
)

LOCK = RLock()


@dataclass(frozen=True)
class TechnicalDocument:
    """同一次编译得到的原文、执行索引与可视化所需的完整技术规划。"""

    text: str
    index: dict
    plan: dict
    legacy_digest: str = ""

    @property
    def digest(self) -> str:
        """原文字节摘要同时用于编辑和确认时的并发校验。"""
        return self.legacy_digest or self.index["sourceSha256"]


def _validate_paths(path: Path) -> None:
    """在读取和替换前拒绝软链接及目录联接，防止把编辑操作引出文档目录。"""
    # 工作区上级可能是系统临时目录的别名，只检查产物目录之内的各级路径。
    root = next((parent for parent in path.parents if parent.name == str(WORKSPACE_ARTIFACT_DIR)), path.parent)
    directories = []
    for parent in path.parents:
        directories.append(parent)
        if parent == root:
            break
    for item in (path, path.with_suffix(".md"), *directories):
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("技术规划路径不能是符号链接或目录联接。")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    """拒绝同一对象内的重复键，避免解析时后一个值覆盖前一个值。"""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("技术规划验收索引包含重复字段，请重新审阅。")
    return result


def _reject_constant(value: str) -> None:
    """JSON 不允许 NaN 或无穷值，不能将其当作可用的规划数据。"""
    raise ValueError(f"技术规划验收索引包含无效数值 {value}。")


def _same_rules(expected: object, actual: object) -> bool:
    """按 JSON 值比较，忽略对象键顺序，保留数组顺序，避免 Python 将 true 和 1 视为相等。"""
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and expected.keys() == actual.keys()
                and all(_same_rules(value, actual[key]) for key, value in expected.items()))
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(expected) == len(actual)
                and all(_same_rules(left, right) for left, right in zip(expected, actual)))
    return isinstance(expected, bool) == isinstance(actual, bool) and expected == actual


def read_technical(path: Path, *, index_bytes: bytes | None = None) -> TechnicalDocument:
    """从原文解析业务内容，索引提供流程信息。缺少任一文件时不推断确认状态。"""
    with LOCK:
        _validate_paths(path)
        try:
            raw = path.read_bytes() if index_bytes is None else index_bytes
            index = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
            from app.workspace.legacy_planning import legacy_technical
            if legacy_technical(path, index):
                return TechnicalDocument("", index, index, sha256(raw).hexdigest())
            source = path.with_suffix(".md").read_bytes()
            if not isinstance(index, dict) or not isinstance(index.get("sourceSha256"), str):
                raise ValueError("技术规划验收索引格式无效。")
            if path.parent.parent.name == "drafts" and "legacyBaseSha256" in index:
                formal = path.parents[2] / "plans" / path.name
                if read_technical(formal).legacy_digest != index["legacyBaseSha256"]:
                    raise ValueError("旧版技术规划已变化，请重新生成草稿。")
            digest = sha256(source).hexdigest()
            if digest != index["sourceSha256"]:
                raise ValueError("技术规划原文与索引不一致，请重新审阅。")
            if path.parent.parent.name == "drafts" and index.get("confirmation_status") == "confirmed":
                raise ValueError("技术规划草稿不能标记为已确认。")
            text = source.decode("utf-8")
            plan = assemble(parse_source(text), workflow_state(index), index.get("authorization_manifest"))
            expected = index_for(plan, digest)
            # 只核对原文能派生的业务规则，未参与当前规划的顶层附注不进入执行索引。
            for key, label in (("entities", "实体"), ("api_contracts", "接口"), ("pages", "页面")):
                if not _same_rules(expected[key], index.get(key)):
                    raise ValueError(f"技术规划原文与校验规则不一致，请重新审阅并确认{label}部分。")
            return TechnicalDocument(text, expected, plan)
        except (KeyError, IndexError, TypeError, AttributeError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"技术规划原文或索引缺失或损坏：{path.name}") from exc


def prepare_technical(plan: dict, text: str | None = None) -> TechnicalDocument:
    """从原文生成索引，比较候选避免未表达的业务约束静默丢失。"""
    source = render_source(business(plan)) if text is None else text
    parsed = assemble(parse_source(source), workflow_state(plan), plan.get("authorization_manifest"))
    if parsed != plan:
        raise ValueError("技术规划原文与待保存内容无法完整对应，请检查修改。")
    digest = sha256(source.encode("utf-8")).hexdigest()
    return TechnicalDocument(source, index_for(parsed, digest), parsed)


def persist_technical(path: Path, plan: dict, *, text: str | None = None,
                      draft: Path | None = None, expected_source: str = "", expected_plan: dict | None = None) -> TechnicalDocument:
    """校验旧版本并事务发布，确认时连同草稿一起保护，任一文件失败都恢复原状。"""
    with LOCK:
        _validate_paths(path)
        if expected_source:
            previous = read_technical(draft or path)
            if previous.digest != expected_source or (expected_plan is not None and previous.plan != expected_plan):
                raise ValueError("技术规划草稿已更新，请重新打开当前版本。")
            if draft is not None:
                text = previous.text or None
        document = prepare_technical(plan, text)
        index = document.index
        if path.parent.parent.name == "drafts" and path.name == "technical-plan.json":
            # 旧版原稿只在 JSON 中。将原始字节摘要留在草稿，确认后正式索引无需再依赖它。
            formal = path.parents[2] / "plans" / path.name
            if formal.is_file() and not formal.with_suffix(".md").exists():
                legacy_base = read_technical(formal).legacy_digest
                if legacy_base:
                    index = {**index, "legacyBaseSha256": legacy_base}
        files = {path.with_suffix(".md"): document.text.encode("utf-8"), path: serialize_index(index)}
        cleanup = [draft, draft.with_suffix(".md")] if draft and draft != path else []
        if cleanup:
            _validate_paths(draft)
        originals = {p: p.read_bytes() if p.is_file() else None for p in [*files, *cleanup]}
        changed = []
        try:
            for target, data in files.items():
                _replace(target, data)
                changed.append(target)
            if read_technical(path) != document:
                raise ValueError("技术规划保存后回读不一致。")
            for target in cleanup:
                target.unlink(missing_ok=True)
                changed.append(target)
        except Exception:
            for target in reversed(changed):
                if originals[target] is None:
                    target.unlink(missing_ok=True)
                else:
                    _replace(target, originals[target])
            raise
        return document

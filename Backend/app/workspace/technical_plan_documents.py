"""技术规划按同版原文和索引校验，旧版完整 JSON 只读，写入失败时整组回滚。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import RLock

from app.branding import WORKSPACE_ARTIFACT_DIR

from app.workspace.legacy_planning import legacy_technical
from app.workspace.prd_documents import _replace
from app.workspace.technical_plan_source import parse_source, render_source
from app.workspace.technical_plan_tables import table
from app.workspace.technical_plan_projection import (
    assemble, business, index_bytes as serialize_index, index_for, workflow_state,
)

LOCK = RLock()
RESOURCE_SECTION = "\n## 资源引用\n"


@dataclass(frozen=True)
class TechnicalDocument:
    """同一次编译得到的原文、执行索引与可视化所需的完整技术规划。"""

    text: str
    index: dict
    plan: dict
    appendix: str = ""
    legacy_digest: str = ""

    @property
    def markdown(self) -> str:
        """在业务正文后展示由平台校验的数据来源和建表预览。"""
        return self.text + self.appendix

    @property
    def digest(self) -> str:
        """旧版以完整 JSON 的原始字节为准，新版沿用已核验的原文摘要。"""
        return self.legacy_digest or self.index["sourceSha256"]


def append_resource_review(source: str, resources: dict) -> str:
    """将资源审阅与建表预览写入 Markdown 正文，无需复制到 JSON 索引。"""
    rows = [{"类型": row["kind"], "数据源": row.get("name"), "表": row.get("table"),
             "上游接口": " ".join(filter(None, (row.get("method"), row.get("path")))),
             "应用接口": row.get("apis", [])}
            for row in resources.get("resources", [])]
    designs = {r["ddlKey"]: r for r in resources.get("resources", []) if r.get("ddlKey")}
    ddl = [{"表": name, "说明": designs.get(name, {}).get("description", ""), "SQL": sql} for name, sql in sorted(resources.get("ddl", {}).items())]
    fields = [{"表": name, "列": field["name"], "类型": field["type"],
               "主键": "是" if field.get("primaryKey") else "否", "可空": "否" if field.get("required") else "是",
               "说明": field.get("description", "")}
              for name, row in designs.items() for field in row["fields"]]
    configuration = (
        [{"工程模式": "纯前端（仅外部 API）"}]
        if resources.get("frontendOnly")
        else [{"数据库类型": "模拟数据库" if resources.get("builtin") else "自备数据库",
               "孺牛用途": resources.get("usage", "")}]
    )
    ddl_section = "" if resources.get("frontendOnly") else table("建表 DDL", ddl) + "\n\n"
    mappings = [{"应用接口": row["api"], "方向": row["direction"], "应用字段": row["applicationField"],
                 "孺牛字段": row["runiuField"]} for row in resources.get("runiuMappings", [])]
    return (source.rstrip() + "\n\n" + table("资源引用", rows) + "\n\n"
            + (table("孺牛字段映射", mappings) + "\n\n" if mappings else "")
            + (table("目标表结构", fields) + "\n\n" if fields else "")
            + ddl_section + table("资源配置", configuration) + "\n")


def _split_markdown(markdown: str) -> tuple[str, str]:
    """资源附录随 Markdown 校验，业务编译只读取正式规划章节。"""
    text, section, remainder = markdown.partition(RESOURCE_SECTION)
    return text, section + remainder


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
    """先识别自包含的旧版 JSON，新版索引必须与原文共同校验。"""
    with LOCK:
        _validate_paths(path)
        try:
            raw = path.read_bytes() if index_bytes is None else index_bytes
            index = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
            if legacy_technical(path, index):
                # 保留旧版字段和确认状态，不反排 Markdown，也不改写项目文件。
                return TechnicalDocument("", index, index, legacy_digest=sha256(raw).hexdigest())
            source = path.with_suffix(".md").read_bytes()
            if not isinstance(index, dict) or not isinstance(index.get("sourceSha256"), str):
                raise ValueError("技术规划验收索引格式无效。")
            digest = sha256(source).hexdigest()
            if digest != index["sourceSha256"]:
                raise ValueError("技术规划原文与索引不一致，请重新审阅。")
            if path.parent.parent.name == "drafts" and index.get("confirmation_status") == "confirmed":
                raise ValueError("技术规划草稿不能标记为已确认。")
            if path.parent.parent.name == "drafts" and "legacyBaseSha256" in index:
                formal = path.parents[2] / "plans" / path.name
                if not index["legacyBaseSha256"] or read_technical(formal).legacy_digest != index["legacyBaseSha256"]:
                    raise ValueError("旧版技术规划已变化，请重新生成草稿。")
            markdown = source.decode("utf-8")
            text, appendix = _split_markdown(markdown)
            plan = assemble(parse_source(text), workflow_state(index), index.get("authorization_manifest"))
            expected = index_for(plan, digest)
            # 只核对原文能派生的业务规则，未参与当前规划的顶层附注不进入执行索引。
            for key, label in (("entities", "实体"), ("api_contracts", "接口"), ("pages", "页面")):
                if not _same_rules(expected[key], index.get(key)):
                    raise ValueError(f"技术规划原文与校验规则不一致，请重新审阅并确认{label}部分。")
            return TechnicalDocument(text, expected, plan, appendix)
        except (KeyError, IndexError, TypeError, AttributeError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"技术规划原文或索引缺失或损坏：{path.name}") from exc


def prepare_technical(plan: dict, text: str | None = None) -> TechnicalDocument:
    """从原文生成索引，比较候选避免未表达的业务约束静默丢失。"""
    markdown = render_source(business(plan)) if text is None else text
    source, appendix = _split_markdown(markdown)
    parsed = assemble(parse_source(source), workflow_state(plan), plan.get("authorization_manifest"))
    if parsed != plan:
        raise ValueError("技术规划原文与待保存内容无法完整对应，请检查修改。")
    digest = sha256(markdown.encode("utf-8")).hexdigest()
    return TechnicalDocument(source, index_for(parsed, digest), parsed, appendix)


def persist_technical(path: Path, plan: dict, *, text: str | None = None,
                      draft: Path | None = None, expected_source: str = "", expected_plan: dict | None = None,
                      planning_inputs: dict | None = None,
                      endpoint_designs: list[dict] | None = None) -> TechnicalDocument:
    """校验旧版本并事务发布，确认时连同草稿一起保护，任一文件失败都恢复原状。"""
    with LOCK:
        _validate_paths(path)
        if expected_source:
            previous = read_technical(draft or path)
            if previous.digest != expected_source or (expected_plan is not None and previous.plan != expected_plan):
                raise ValueError("技术规划草稿已更新，请重新打开当前版本。")
            if draft is not None:
                text = previous.markdown or None
        # 不涉及选源的正式修订只能沿用完全相同的接口；草稿与其他工件不携带正式目录。
        carried = None
        registry = path.with_name("application-tables.json")
        if (planning_inputs is None and path.name == "technical-plan.json" and path.parent.name == "plans"
                and plan.get("confirmation_status") == "confirmed" and registry.exists()):
            from app.services.application_tables import read_registry
            previous = read_technical(path)
            if business(previous.plan)["api_contracts"] != business(plan)["api_contracts"]:
                raise ValueError("接口已变化，请返回 API 契约设计重新确认来源。")
            carried = read_registry(path.parents[2])
            if carried["pending"]:
                raise ValueError("请先核验开发阶段已提交的表变更。")
            original = render_source(business(plan)) if text is None else text
            if previous.appendix:
                text = _split_markdown(original)[0].rstrip() + "\n" + previous.appendix
        document = prepare_technical(plan, text)
        index = document.index
        if path.parent.parent.name == "drafts" and path.name == "technical-plan.json":
            # 旧版正式文件没有 Markdown，草稿单独绑定其原始字节，确认后不带入正式索引。
            formal = path.parents[2] / "plans" / path.name
            if formal.is_file() and not formal.with_suffix(".md").exists():
                index = {**index, "legacyBaseSha256": read_technical(formal).legacy_digest}
        files = {path.with_suffix(".md"): document.markdown.encode("utf-8"), path: serialize_index(index)}
        cleanup = [draft, draft.with_suffix(".md")] if draft and draft != path else []
        if cleanup:
            _validate_paths(draft)
        if endpoint_designs is not None:
            if plan.get("confirmation_status") != "confirmed":
                raise ValueError("只有正式技术规划可发布 Endpoint 字段映射。")
            from datetime import UTC, datetime
            from uuid import uuid4

            from app.domain.api_design import EndpointFieldMappingDesign
            from app.services.runiu_endpoint import runiu_snapshot
            from app.workspace.endpoint_design_documents import endpoint_design_path, read_endpoint_design

            workspace = path.parent.parent.parent
            stamp = sha256(files[path]).hexdigest()
            confirmed_at = datetime.now(UTC)
            for payload in endpoint_designs:
                design = EndpointFieldMappingDesign.model_validate({
                    **payload, "artifactRevision": uuid4().hex, "confirmedAt": confirmed_at,
                    "basedOn": [{"artifactKey": "technical-plan", "sha256": stamp}],
                })
                target = endpoint_design_path(workspace, design.api_contract_id, design.endpoint_id)
                _validate_paths(target)
                files[target] = (json.dumps(design.model_dump(mode="json", by_alias=True, exclude_none=True),
                                            ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            # 当前选源已改回其他类型时，清理上次正式孺牛映射，避免开发沿用原流程。
            for group in plan["api_contracts"]:
                for endpoint in group["endpoints"]:
                    target = endpoint_design_path(workspace, group["id"], endpoint["id"])
                    if target in files or not target.is_file():
                        continue
                    _validate_paths(target)
                    existing = read_endpoint_design(workspace, group["id"], endpoint["id"], require_current=False)
                    if existing and runiu_snapshot(existing):
                        cleanup.append(target)
        plan_digest = sha256(files[path]).hexdigest()
        is_formal_confirmed = (
            path.name == "technical-plan.json"
            and path.parent.name == "plans"
            and plan.get("confirmation_status") == "confirmed"
        )
        if carried is not None:
            from app.services.application_tables import encoded
            from app.services.planning_inputs_carryover import (
                planning_inputs_carryover_path,
                update_carryover_plan_hash,
            )

            files[registry] = encoded({**carried, "planHash": plan_digest})
            carryover_bytes = update_carryover_plan_hash(
                path.parents[2],
                expected_plan_hash=str(carried.get("planHash") or ""),
                new_plan_hash=plan_digest,
            )
            if carryover_bytes is not None:
                carryover_target = planning_inputs_carryover_path(path.parents[2])
                _validate_paths(carryover_target)
                files[carryover_target] = carryover_bytes
        if planning_inputs is not None:
            # 与正式规划同一事务发布，开发阶段不能从可编辑草稿读取表设计。
            from app.services.application_tables import planning_registry

            _validate_paths(registry)
            files[registry] = planning_registry(path.parents[2], plan, planning_inputs, plan_digest)
            if is_formal_confirmed:
                # 同步在事务内写入已确认规划输入基线，供二次修改与新迭代承接来源和契约。
                from app.services.planning_inputs_carryover import (
                    planning_inputs_carryover_path,
                    serialize_planning_inputs_carryover,
                )

                carryover_target = planning_inputs_carryover_path(path.parents[2])
                _validate_paths(carryover_target)
                files[carryover_target] = serialize_planning_inputs_carryover(
                    planning_inputs,
                    plan_hash=plan_digest,
                )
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
        # 只有新迭代正式规划发布成功后，才可按新契约复核上轮的映射。草稿不触碰正式文件。
        if is_formal_confirmed and (path.parents[1] / "endpoint-design-carryover.json").is_file():
            from app.services.endpoint_design_upgrade import upgrade_inherited_designs
            upgrade_inherited_designs(path.parents[2], document.plan)
        return document

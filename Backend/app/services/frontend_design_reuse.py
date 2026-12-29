"""在设计冻结前核对已有公共源码和页面声明，不给只读文件分配写任务。"""

import re

from app.services.frontend_design_compilation import SHARED_UNIT_PREFIX, writable_design_files
from app.services.frontend_design_contracts import design_source_path, public_exports, slice_digest, table_rows
from app.services.frontend_design_verification import (
    _facts, module_candidates, module_exports, read_design_source, verify_frontend_design,
)
from app.services.frontend_request_acceptance import _workspace_module
from app.workspace.frontend_design_documents import design_digest


class MissingSharedDependency(ValueError):
    """缓存设计缺少真实公共依赖，需要重新生成而非重复接受同一设计。"""

    def __init__(self, owner, symbol, path):
        """保留真实符号和路径，供开发失败时核对同一条引用。"""
        self.symbol = symbol
        self.path = path
        super().__init__(
            f"{owner} 的技术决策引用了 {symbol}，但未声明公共模块 {path}。"
            "请补充公共模块的文件、契约和公开接口，在依赖中填写模块 ID；原样使用的已有文件标为 reuse。"
        )


def reuse_shared_contract(previous, candidate):
    """模型重复描述只读依赖时，沿用原契约；不把模型的说明当作新授权。"""
    files = table_rows(candidate.get("Files", "none"), 3)
    if not files or any(action != "reuse" for _, action, _ in files):
        return candidate
    original = table_rows(previous["Files"], 3)
    if (sorted(row[0] for row in files) != sorted(row[0] for row in original)
            or set(table_rows(previous.get("Dependencies", "none"), 1))
            != set(table_rows(candidate.get("Dependencies", "none"), 1))
            or set(public_exports(previous)) != set(public_exports(candidate))):
        return candidate
    # 只保留本次明确的只读操作，避免沿用旧的 add/modify。源码、导出和依赖仍由编译器逐项验证。
    return {**previous, "Files": "\n".join(f"| {path} | reuse | {role} |" for path, _, role in original)}


def check_shared_references(root, record, index):
    """只核对设计明确点名、且有实际导出或源码引用支撑的公共依赖。"""
    from app.agents.frontend.task_packet import SHARED, _business_path

    text = record["technical_decisions"]
    names = set(re.findall(r"`([\w$./@-]+)`", text))
    # 无反引号时只扩展到模块路径、驼峰符号和常量，避免把普通说明文字当成代码依赖。
    for word in re.findall(r"(?<![\w$])(?:@/|frontend/src/)[\w$./-]+|[a-zA-Z_$][\w$]*", text, re.ASCII):
        if word.startswith(("@/", "frontend/src/")) or re.search(r"[a-z][A-Z]|[A-Z]_[A-Z]", word):
            names.add(word)
    if not names:
        return
    owned = {item["path"] for item in record["files"]}
    declared = owned | {path for dep in record["shared_dependencies"] for path in dep["paths"]}
    names.difference_update(item["symbol"] for item in record["exports"])
    names.difference_update(item["symbol"] for dep in record["shared_dependencies"] for item in dep["exports"])
    if not names:
        return
    # 索引有采样上限。对改建页面再从原有导入补齐候选，不强制保留已放弃的引用。
    imported = set()
    for path in sorted(owned):
        if not path.endswith((".ts", ".tsx")) or not design_source_path(root, path).is_file():
            continue
        try:
            unresolved = _facts(path, read_design_source(root, path), declared)[3]
        except ValueError:
            continue  # 旧源码语法错误仍允许本轮重写，最终源码由开发验收严格核对。
        for ref in unresolved:
            for candidate in module_candidates(ref):
                if _business_path("/" + candidate, SHARED) and design_source_path(root, candidate).is_file():
                    imported.add(candidate)
                    break
    candidates = {}
    # 路径也可以直接指向默认导出，不通过同名猜测模块归属。
    for name in sorted(names):
        if name.startswith(("@/", "frontend/src/")):
            for path in module_candidates(_workspace_module("", name)):
                if path in declared:
                    break
                if path in imported or path in index:
                    if module_exports(root, path):
                        candidates[name] = {path}
                    break
    for path in sorted((set(index) | imported) - declared):
        if path not in imported and not names.intersection(index[path]):
            continue
        for symbol in sorted(names.intersection(module_exports(root, path)) - {"default"}):
            candidates.setdefault(symbol, set()).add(path)
    for symbol, paths in candidates.items():
        matches = paths & imported or paths
        if len(matches) == 1:
            raise MissingSharedDependency(record["id"], symbol, next(iter(matches)))


def bind_source_proofs(root, slices, registry):
    """按编译器的拓扑顺序校验没有实施任务的只读模块，将源码摘要绑定到直接消费者。"""
    proofs = {}
    for unit, record in slices.items():
        for shared in record["shared_dependencies"]:
            if proof := proofs.get(shared["module_id"]):
                shared["source_proof"] = proof
        if any("source_proof" in dep for dep in record["shared_dependencies"]):
            record["slice_digest"] = slice_digest(record)
        if (not unit.startswith(SHARED_UNIT_PREFIX) or writable_design_files(record)
                or f"{unit}::implementation" in registry):
            continue
        sources = {}

        def read(path):
            """同一份已验证正文用于导出检查和摘要计算。"""
            if path not in sources:
                sources[path] = read_design_source(root, path)
            return sources[path]

        if errors := verify_frontend_design(record, read):
            raise ValueError(f"公共模块 {record['id']} 无法复用：{'；'.join(errors)}")
        digests = {item["path"]: design_digest(read(item["path"])) for item in record["files"]}
        for dep in record["shared_dependencies"]:
            if "source_proof" not in dep:
                raise ValueError(f"只读模块 {record['id']} 依赖实施任务，请改为 modify 后按依赖顺序验证。")
            digests.update(dep["source_proof"]["digests"])
        proofs[record["id"]] = {"digests": digests, "api_dependencies": record["api_dependencies"]}

"""单页功能验收。清单只来自已确认的产品索引，结论按本次 Build 与取证源码绑定。"""

from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.feature_unit_evidence import with_unit_evidence
from app.services.feature_verification_context import verification_context
from app.services.feature_verification_guidance import Guidance
from app.services.feature_verification_scope import VerificationScope, verification_scope
from app.services.stage_execution_artifacts import _file_digest
from app.workspace.json_documents import write_json_atomic


class Evidence(BaseModel):
    """只保存工作区相对路径、内容摘要和行号，原文由用户按需打开。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    path: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Check(BaseModel):
    """一条确认原文的执行状态；模型不能更改标识和原文。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    title: str
    status: Literal["pending", "running", "passed", "failed", "review", "conflict"] = "pending"
    detail: str = ""
    cause: Evidence | None = None
    unitAssertion: str = ""
    guidance: Guidance | None = None
    needsReview: bool = False
    evidence: list[Evidence] = Field(default_factory=list)


class SourceFile(BaseModel):
    """按实际取证验收项记录源码摘要，保留模型读取但未在最终结论中引用的文件。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    criteria: set[str]


class Report(BaseModel):
    """页面的最近一次核验记录，人工核对与模型通过分开记录。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    pageId: str
    buildId: str
    productHash: str
    contextHashes: dict[str, str]
    criterionBuilds: dict[str, dict[str, str]]
    rows: list[Check] = Field(min_length=1)
    elapsedMs: int = Field(default=0, ge=0)
    repairRound: int = Field(default=0, ge=0, le=2)
    repairNote: str = ""
    pendingFinalization: bool = False
    reviewIds: frozenset[str] = frozenset()
    reviewed: bool = False
    error: str = ""
    files: dict[str, SourceFile] = Field(default_factory=dict)

    def keep_checks(self, assigned: dict[str, dict[str, str]]) -> None:
        """只在内存裁剪已转交其他页的验收项及其独用源码，共用文件和实际引用仍须完整校验。"""
        self.rows = [row for row in self.rows if row.id in assigned]
        self.contextHashes = {pid: self.contextHashes[pid] for builds in assigned.values() for pid in builds
                              if pid in self.contextHashes}
        self.reviewIds = self.reviewIds.intersection(row.id for row in self.rows)
        self.criterionBuilds = {fid: self.criterionBuilds[fid] for fid in assigned}
        referenced = {ref.path for row in self.rows for ref in row.evidence}
        self.files = {path: source for path, source in self.files.items()
                      if path in referenced or not source.criteria.isdisjoint(assigned)}
        # 核对操作只接受用户实际看到的那份清单，移出条目后旧核对按钮失效。
        self.id = sha256(f"{self.id}:{','.join(assigned)}".encode("utf-8")).hexdigest()[:32]

    def complete(self) -> bool:
        """只有完整、有出处的结论才能进入结果核对。"""
        return not self.pendingFinalization and not self.error and all(
            not row.needsReview and row.status in {"passed", "failed", "review", "conflict"} and row.detail
            and (row.evidence or row.status in {"review", "conflict"}) for row in self.rows
        )

    def ready(self) -> bool:
        """存疑或失败项必须经过用户对当前版本的明确核对。"""
        return self.complete() and (self.reviewed or all(row.status == "passed" for row in self.rows))

    def public(self) -> dict:
        """工作台只读取展示数据和本次核对标识。"""
        result = self.model_dump(exclude={"files", "buildId", "productHash", "criterionBuilds",
                                          "pendingFinalization", "reviewIds", "contextHashes", "rows"})
        result["rows"] = []
        for check in self.rows:
            row = check.model_dump(exclude={"cause", "needsReview", "unitAssertion", "guidance"})
            if check.needsReview:
                row.update(status="rechecking" if not self.pendingFinalization and not self.error else "pending",
                           detail="正在独立复核" if not self.pendingFinalization and not self.error else "", evidence=[])
            else:
                if check.unitAssertion:
                    row["unitAssertion"] = check.unitAssertion
                if check.guidance:
                    row["guidance"] = check.guidance.model_dump()
            result["rows"].append(row)
        return result

    def matches_inputs(self, root: Path, scope: VerificationScope | None = None, *,
                       refresh_progress: bool = False) -> bool:
        """修复前与展示时校验每个参与页面的 Build，防止原样重建后仍沿用旧结论。"""
        scope = scope or verification_scope(root, self.pageId)
        if (scope.build_id != self.buildId or self.productHash != scope.product.index["sourceSha256"]
                or self.criterionBuilds != scope.assigned):
            return False
        if verification_context(root, scope)[1] != self.contextHashes:
            return False
        rows, _ = checklist(scope)
        if [(r.id, r.title) for r in rows] != [
                (r.id, r.title) for r in self.rows]:
            return False
        changed = {path for path, source in self.files.items() if _file_digest(root, path) != source.sha256}
        if changed:
            if not refresh_progress or not self.pendingFinalization:
                return False
            # 仅在回读未结束的进度时重置受影响的验收项，包含读过但未直接引用的源码。
            affected = {fid for path in changed for fid in self.files[path].criteria}
            self.rows = [
                Check(id=row.id, title=row.title)
                if row.id in affected or any(ref.path in changed for ref in row.evidence)
                else row for row in self.rows
            ]
            for path in changed:
                del self.files[path]
        return all(ref.start <= ref.end and ref.path in self.files and self.files[ref.path].sha256 == ref.sha256
                   for row in self.rows for ref in row.evidence)


class SkippedVerification(BaseModel):
    """跳过仅对应一次页面 Build，不生成验收项、源码证据或通过结论。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    pageId: str
    buildId: str
    skipped: Literal[True]


_RESULT = TypeAdapter(Report | SkippedVerification)


def checklist(scope: VerificationScope) -> tuple[list[Check], str]:
    """仅将本轮可验功能的原文和各页职责交给模型，暂缓功能不进入验收或修复。"""
    pages = {p["pageId"]: p for p in scope.product.plan["pages"]}
    spec = scope.product.spec
    context = [f"本次验收发起页：{scope.page_id}", "业务范围：" + str(spec.get("summary", ""))[:1600]]
    for flow in spec.get("business_flows", []):
        if flow.get("id") == "main":
            context.append("业务流程：" + str(flow.get("steps", []))[:1500])
    rows = []
    for feature in scope.features:
        fid = feature["id"]
        selected = [item for item in feature["acceptance"]
                    if scope.owners.get(f"{fid}.{item['id']}") == scope.page_id]
        if not selected:
            continue
        context.append(f"功能 {fid} {feature['name']} {feature.get('description', '')}")
        for link in feature["links"]:
            page = pages[link["pageId"]]
            actions = "、".join(link["items"] + link["actions"])
            context.append(f"- {page['name']} ({link['pageId']}) {page['path']}，{page['goal']}，承接 {actions}")
        for item in selected:
            key = f"{fid}.{item['id']}"
            rows.append(Check(id=key, title=item["text"]))
    if (not rows and scope.assigned) or len({row.id for row in rows}) != len(rows):
        raise ValueError("页面验收项为空或标识重复，请核对需求文档。")
    return rows, "\n".join(context)


def _path(root: Path, page_id: str) -> Path:
    """文件名使用页面身份摘要，拒绝链接或目录重定向。"""
    root = root.resolve()
    name = sha256(page_id.encode("utf-8")).hexdigest() + ".json"
    path = root / WORKSPACE_ARTIFACT_DIR / "reports" / "feature-verification" / name
    if path.resolve() != path:
        raise ValueError("验收报告路径无效。")
    return path


def save_report(root: Path, report: Report | SkippedVerification) -> None:
    """原子替换本页最近一次报告，不把事件流或源码写入项目。"""
    write_json_atomic(_path(root, report.pageId), report.model_dump(mode="json"))


def save_progress(root: Path, report: Report) -> None:
    """只存已提交的结论。最后一项提交后仍需检查输入并处理修复，不能提前放行。"""
    rows = [Check(id=row.id, title=row.title) if row.status == "running" else row for row in report.rows]
    save_report(root, report.model_copy(update={"rows": rows, "pendingFinalization": True}))


def current_verification(root: Path, page_id: str, build_id: str = "", *,
                         scope: VerificationScope | None = None) -> Report | SkippedVerification | None:
    """跳过记录按页面和 Build 核对，实际报告还要核对产品和取证源码。"""
    try:
        path = _path(root, page_id)
        if not path.is_file():
            return None
        report = _RESULT.validate_json(path.read_bytes())
        if report.pageId != page_id or not report.buildId or (build_id and report.buildId != build_id):
            return None
        scope = scope or verification_scope(root, page_id)
        assigned = scope.assigned
        if not assigned or report.buildId != scope.build_id:
            return None
        if isinstance(report, SkippedVerification):
            return report
        if assigned.keys() < report.criterionBuilds.keys():
            report.keep_checks(assigned)
        return report if report.matches_inputs(root, scope, refresh_progress=True) else None
    except (ValueError, OSError, RuntimeError):
        return None


def current_report(root: Path, page_id: str, build_id: str = "") -> Report | None:
    """重新核对只能操作真实报告，不能将跳过当成已通过。"""
    result = current_verification(root, page_id, build_id)
    return result if isinstance(result, Report) else None


def verification_flow(root: Path, page_id: str, build_id: str, unit_status: str) -> dict:
    """项目重开、停止或重试时仍按真实成果定位步骤，不把失败等同于单测失败。"""
    scope = verification_scope(root, page_id)
    result = current_verification(root, page_id, build_id, scope=scope)
    report = result if isinstance(result, Report) else None
    data = {"verification": with_unit_evidence(root, report)} if report else {}
    if isinstance(result, SkippedVerification):
        data = {"verificationSkipped": True}
    deferred = scope.build_id == build_id and not scope.assigned
    if deferred or isinstance(result, SkippedVerification) or (report and report.ready()):
        return {"stage": "unit_test", "action": "unit_test",
                "status": "passed" if unit_status == "completed" else unit_status, **data}
    if report and report.error:
        return {"stage": "feature_verification", "action": "verify", "status": "failed",
                "failureReason": report.error, **data}
    return {"stage": "feature_verification", "action": "verify",
            "status": "blocked" if report and report.complete() else "pending", **data}

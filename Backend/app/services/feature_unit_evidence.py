"""功能验收向现有单测交接局部断言，只附加可对应到具体用例的执行证据。"""

import re
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from app.services.stage_execution_artifacts import _file_digest

if TYPE_CHECKING:
    from app.services.feature_verification import Check, Report


def local_assertion(row: "Check") -> bool:
    """只允许一个可隔离的业务源码目标，拒绝把联调、数据隔离和数据库效果交给 Mock。"""
    paths = {ref.path for ref in row.evidence}
    if row.status != "review" or not row.unitAssertion or len(paths) != 1:
        return False
    path = next(iter(paths))
    return (path.endswith((".ts", ".tsx", ".js", ".jsx", ".java"))
            and not path.endswith(("Mapper.java", "Assembler.java", "Converter.java", ".d.ts"))
            and not re.search(r"跨页|网络|联调|真实接口|数据库|持久化|隔离|他人|本人|权限|重新进入|"
                              r"端到端|浏览器|SQL|Mapper|E2E", row.title + row.unitAssertion, re.I))


def unit_hints(workspace: str, context: dict, sources: list[str]) -> list[dict]:
    """仅在用户进入原有单测生成步骤后，从当页已核对且仍有效的报告取建议。"""
    from app.services.feature_verification import current_report

    scope = context.get("build_execution_scope") or {}
    if scope.get("type") != "page" or not scope.get("targetId"):
        return []
    report = current_report(Path(workspace).resolve(), scope["targetId"])
    if not report or not report.reviewed or not report.ready():
        return []
    hints = {}
    for row in report.rows:
        if not local_assertion(row) or len(report.criterionBuilds[row.id]) != 1:
            continue
        ref = row.evidence[0]
        if ref.path not in sources:
            continue
        token = _token(row, ref.sha256)
        hints[token] = {"case": token, "source": ref.path, "expected": row.unitAssertion}
    return list(hints.values())[:10]


def _token(row: "Check", digest: str) -> str:
    """将输入预期与对应源码版本绑定，同一目标和断言复用一个用例。"""
    data = f"{row.evidence[0].path}\n{digest}\n{row.unitAssertion}"
    return "fv_" + sha256(data.encode("utf-8")).hexdigest()[:16]


def _reported_case(check: dict, token: str) -> bool:
    """只认本次执行日志明确列出的成功用例，套件总数或零测试放行均不能作证。"""
    execution = check.get("execution") or {}
    if (check.get("skipped") is not False or not check.get("passed") or execution.get("returncode") != 0
            or not check.get("passed_tests") or execution.get("error") or execution.get("timed_out")):
        return False
    output = "\n".join(str(execution.get(key) or "") for key in ("stdout_tail", "stderr_tail"))
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
    return bool(re.search(rf"(?m)^\s*[✓✔√]\s+{token}\b", plain))


def _direct_test(root: Path, name: str, source: str, token: str) -> bool:
    """保守识别具名单测及断言，无法区分模拟和真实目标时不提供运行证据。"""
    if not name.startswith(source.split("/")[0] + "/") or not _file_digest(root, name):
        return False
    try:
        text = (root / name).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    if re.search(r"mock|spyOn|@Disabled|\.skip\(|\.todo\(", text, re.I) or text.count(token) != 1:
        return False
    stem = Path(source).stem
    if stem == "index":
        stem = Path(source).parent.name
    if stem not in text:
        return False
    # 仅采用本用例内实际出现的断言，不借用相邻单测。
    match = re.search(rf"""(?:\b(?:it|test)\(\s*['"]|@Test\s+(?:public )?void ){token}\b""", text)
    if not match:
        return False
    body = re.split(r"\n\s*(?:it\(|test\(|@Test|\}\);?\s*$)", text[match.end():], maxsplit=1, flags=re.M)[0]
    return bool(re.search(r"\b(?:expect\(.+\)\.(?:to\w+|not\.to\w+)|assert\w+)\(", body))


def with_unit_evidence(root: Path, report: "Report") -> dict:
    """概览只读叠加当前单测证据，保持验收结论、确认记录和单测门禁独立。"""
    from app.services.page_development_files import page_build_record, page_unit_report

    view = report.public()
    if not report.reviewed or not any(row.unitAssertion for row in report.rows):
        return view
    saved = page_build_record(root, report.pageId)
    if not saved or saved[0]["build_run_id"] != report.buildId:
        return view
    result = page_unit_report(root, report.pageId, saved[1])
    if not result or result["artifact_context"].get("verificationId") != report.id:
        return view
    files = result["artifact_context"]["files"]
    for row, item in zip(report.rows, view["rows"]):
        if not local_assertion(row) or len(report.criterionBuilds[row.id]) != 1:
            continue
        ref = row.evidence[0]
        if files.get(ref.path) != ref.sha256:
            continue
        token = _token(row, ref.sha256)
        layer = ref.path.split("/")[0]
        if any(check.get("id") == f"{layer}_unit_tests" and _reported_case(check, token)
               for check in result.get("checks", [])):
            for path in files:
                if (path.startswith(("frontend/tests/", "backend/src/test/java/"))
                        and _direct_test(root, path, ref.path, token)):
                    item["unitEvidence"] = f"关联单测已执行通过（{path}），保留原验收结论。"
                    break
    return view

"""页面 Build 之后的功能验收。沿原工作流执行，待核对时不启动单测。"""

from pathlib import Path
from time import monotonic
from uuid import uuid4

from langgraph.config import get_stream_writer

from app.agents.feature_verification import VerificationExecutionError, verify_features
from app.services.feature_repair import repair_missing_features
from app.services.feature_verification import (
    Report, SkippedVerification, checklist, current_report, current_verification, save_progress, save_report,
)
from app.services.feature_verification_context import verification_context
from app.services.feature_verification_scope import verification_scope
from app.services.run_workers import is_run_cancelled_error, run_worker
from app.workspace.code_changes import merge_code_change_sets

NODE = "feature_verification"


def feature_verification(state: dict) -> dict:
    """每次从正式索引重新列清单，用户核对只接受其眼前那份完整且未失效的结果。"""
    root = Path(state["workspace"]).resolve()
    scope = state.get("build_execution_scope") or {}
    page_id = scope.get("targetId")
    fields = {"phase": NODE, "timeline": [NODE], "clarification": {}, "error": None,
              "verification_decision": "", "review_verification_id": "",
              "unit_test_decision": "", "unit_test_gate_passed": False}
    report = None
    changes = []

    def collect_changes() -> None:
        """即使复验受阻，实际修改也纳入本次开发变更，保留 Build 的已有记录。"""
        if changes:
            fields["code_change_sets"] = changes
            fields["code_changes"] = merge_code_change_sets([state.get("code_changes") or {}, *changes])

    try:
        if scope.get("type") != "page" or not page_id:
            raise ValueError("功能验收缺少页面身份。")
        selection = verification_scope(root, page_id)
        build_id = selection.build_id
        review_id = state.get("review_verification_id")
        choice = state.get("verification_decision")
        # 全部暂缓时直接交给单测，既不伪造通过或跳过，也不接受过期的验收操作。
        if not selection.assigned:
            if review_id or choice:
                raise ValueError("当前页面的可验收功能已变化。")
            return {**fields, "status": "completed"}
        # 新 Build 到达此处只等待选择，不启动模型或修复。
        if not review_id and not choice:
            return {**fields, "status": "requires_user_input",
                    "clarification": {"mode": "feature_verification_confirmation",
                                      "message": "代码开发已完成，请选择是否执行功能验收。"}}
        if review_id:
            saved = current_report(root, page_id, build_id)
            if not saved or saved.id != review_id or not saved.complete() or saved.ready():
                raise ValueError("验收结果已变化，请刷新后重新核对。")
            saved.reviewed = True
            with run_worker():
                save_report(root, saved)
            return {**fields, "status": "completed"}
        if choice == "skip":
            with run_worker():
                previous = current_report(root, page_id, build_id)
                if previous and previous.complete():
                    raise ValueError("已有验收结果，请刷新后核对。")
                save_report(root, SkippedVerification(pageId=page_id, buildId=build_id, skipped=True))
            return {**fields, "status": "completed"}
        if choice != "run":
            raise ValueError("功能验收选择无效。")
        rows, context = checklist(selection)
        supplement, hashes = verification_context(root, selection)
        context += supplement
        saved = current_verification(root, page_id, build_id, scope=selection)
        # 只续接已校验的中途进度。已结束报告上的“重新验收”始终创建新一轮。
        if isinstance(saved, Report) and saved.pendingFinalization:
            report = saved
            report.pendingFinalization = False
        else:
            report = Report(id=uuid4().hex, pageId=page_id, buildId=build_id, rows=rows, contextHashes=hashes,
                            productHash=selection.product.index["sourceSha256"], criterionBuilds=selection.assigned)
        prior_ms = report.elapsedMs
        started = monotonic()
        try:
            writer = get_stream_writer()
        except (KeyError, RuntimeError):
            writer = None

        def publish(repairing: set[str] | None = None, *, record: bool = False) -> None:
            """先原子保存新结论，再展示进度，避免用户看到已通过后停止却丢失结果。"""
            report.elapsedMs = prior_ms + int((monotonic() - started) * 1000)
            if record:
                with run_worker():
                    save_progress(root, report)
            if writer:
                view = report.public()
                for row in view["rows"]:
                    if repairing and row["id"] in repairing:
                        row.update(status="repairing", evidence=[])
                    elif report.repairRound and row["status"] == "running":
                        row["status"] = "rechecking"
                writer({"type": "feature-verification.progress", "scope": scope, "report": view})

        while True:
            publish(record=True)
            verify_features(root, report, publish, context, review_ids=report.reviewIds)
            with run_worker():
                if not report.complete() or not report.matches_inputs(root):
                    raise ValueError("验收未完整结束，或产品、源码与开发记录已变化。")
                decision = repair_missing_features(root, state, report, context, publish, changes)
                if not decision.recheck:
                    break
            # 修复后重验本轮功能，关联页面重新开发时不能把新一轮功能夹带进来。
            fresh = verification_scope(root, page_id)
            if fresh.product.index["sourceSha256"] != report.productHash or fresh.assigned != report.criterionBuilds:
                raise ValueError("修复期间规划或开发记录已变化。")
            report.rows, context = checklist(fresh)
            supplement, hashes = verification_context(root, fresh)
            if report.contextHashes != hashes:
                raise ValueError("复验期间应用能力或规划已变化。")
            context += supplement
            report.files.clear()
            report.reviewIds = decision.review_ids
        collect_changes()
        with run_worker():
            report.elapsedMs = prior_ms + int((monotonic() - started) * 1000)
            save_report(root, report)
            if not current_report(root, page_id, build_id):
                raise ValueError("验收期间产品或源码已变化。")
        if not report.ready():
            return {**fields, "status": "requires_user_input",
                    "clarification": {"mode": "feature_verification_review",
                                      "message": "功能验收有需要核对的项目，请在开发进度中查看。"}}
        return {**fields, "status": "completed"}
    except Exception as error:
        if is_run_cancelled_error(error):
            raise
        collect_changes()
        # 传输层异常可能带原始请求；面板只显示可操作的诊断，不把它转成业务未通过。
        message = (str(error) if isinstance(error, VerificationExecutionError)
                   else "功能验收未完成，请检查产品文档、应用源码和开发记录后重试。")
        if report:
            report.error = message
            report.elapsedMs = prior_ms + int((monotonic() - started) * 1000)
            for row in report.rows:
                if row.status == "running":
                    row.status, row.detail = "pending", ""
            with run_worker():
                save_report(root, report)
        return {**fields, "status": "failed", "error": message, "message": message}


def route_feature_verification(state: dict) -> str:
    """只有已通过或由用户核对的结果才接续原单测流程。"""
    if state.get("status") == "requires_user_input":
        return "await_user_input"
    return "unit_test" if state.get("status") == "completed" else "handle_failure"

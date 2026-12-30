"""V0 原始基线评测适配器：直接调用当前仓库真实业务函数，区分逻辑调用、HTTP 尝试与派生诊断字段。"""

from __future__ import annotations

import time
from typing import Any

from app.agents.design_conversation import is_natural_language_confirmation
from app.agents.design_conversation.router import classify_design_conversation
from app.agents.main.requirements_analyzer import _classify_authorization_evidence
from app.agents.technical_planning_conversation import classify_technical_planning_conversation
from app.config import Settings
from app.graph.nodes.direct_modification import classify_direct_modification
from app.services.access_control_intent import (
    has_explicit_business_access_control_change,
    resolve_capability_intents,
)
from app.services.application_config_prerequisite import (
    analyze_application_config_prerequisite,
    business_request_for_routing,
)
from app.services.revision_routing import enforce_revision_routing
from tests.decision.adapters.base import (
    ENTRY_MAPPING,
    AdapterResult,
    DecisionAdapter,
    capture_model_calls,
    temporary_eval_workspace,
)


def _conflict_code(conflict: str | None) -> str | None:
    """从配置前置冲突文案中提取稳定的前缀错误码。"""
    if not conflict:
        return None
    head = conflict.split("：", 1)[0].split(":", 1)[0].strip()
    return head or conflict


def _extract_ttft(records: list[Any]) -> float | None:
    """取首个非空 TTFT；非流式或服务端未提供时保持 None。"""
    for item in records:
        if item.ttft_ms is not None:
            return item.ttft_ms
    return None


class LegacyDecisionAdapter(DecisionAdapter):
    """V0 基线适配器：仅做输入转换、枚举归一化与观测采集，不依据预期值选择分支。"""

    name = "legacy"

    def run_case(
        self,
        case: dict[str, Any],
        *,
        live: bool = False,
        execution_id: str | None = None,
    ) -> AdapterResult:
        """按样本声明的真实业务入口分派到对应生产函数执行评测。"""
        scene = str(case["scene"])
        case_id = str(case["id"])
        fault_mode = case.get("fault_injection")
        exec_id = execution_id or f"{case_id}:r1"
        dispatch = {
            "access_control": self._run_access_control,
            "config_prerequisite": self._run_config_prerequisite,
            "revision_routing": self._run_revision_routing,
            "requirements_auth_evidence": self._run_requirements_auth_evidence,
            "design_conversation": self._run_design_conversation,
            "technical_planning": self._run_technical_planning,
            "workbench": self._run_workbench,
        }
        handler = dispatch.get(scene)
        if handler is None:
            return AdapterResult(
                case_id=case_id,
                scene=scene,
                adapter=self.name,
                path_type="unknown",
                raw_classification={},
                final_route=None,
                wall_time_ms=0.0,
                error=f"Unsupported scene: {scene}",
                error_type="ValueError",
            )
        return handler(case, live=live, fault_mode=fault_mode, execution_id=exec_id)

    def _run_access_control(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """调用 access_control_intent 的真实能力开关与业务权限变更识别函数。"""
        text = str(case.get("input") or "")
        context = case.get("context") or {}
        user_roles = context.get("userRoles")
        start_ns = time.perf_counter_ns()
        intents = resolve_capability_intents(text)
        business_access = has_explicit_business_access_control_change(text, user_roles=user_roles)
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

        capability_map = {item.path: item.enabled for item in intents}
        raw = {
            "capabilityIntents": [{"path": item.path, "enabled": item.enabled} for item in intents],
            "capabilityPaths": sorted(capability_map.keys()),
            "hasCapabilityChange": bool(intents),
            "authEnable": capability_map.get("auth.enable"),
            "authorizationEnabled": capability_map.get("authorization.enabled"),
            "trackEnable": capability_map.get("track.enable"),
            "apiTrackEnable": capability_map.get("apiTrack.enable"),
            "authorizationChange": business_access,
        }
        return AdapterResult(
            case_id=str(case["id"]),
            scene="access_control",
            adapter=self.name,
            path_type="pure_rule",
            raw_classification=raw,
            final_route=None,
            wall_time_ms=elapsed_ms,
        )

    def _run_config_prerequisite(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """在临时工作区上调用真实 analyze_application_config_prerequisite。"""
        text = str(case.get("input") or "")
        context = case.get("context") or {}
        with temporary_eval_workspace(context) as workspace:
            start_ns = time.perf_counter_ns()
            analysis = analyze_application_config_prerequisite(text, workspace)
            routing_text = business_request_for_routing(text)
            elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

        intent_paths = sorted({item["path"] for item in analysis.config_intents})
        prereq_paths = sorted({item["path"] for item in analysis.config_prerequisites})
        all_paths = sorted(set(intent_paths) | set(prereq_paths))
        conflict_code = _conflict_code(analysis.conflict)
        final_route = "conflict" if analysis.conflict else analysis.config_route
        raw = {
            "configRoute": analysis.config_route,
            "requiresConfigConfirmation": analysis.requires_card,
            "businessRequestRequired": analysis.business_request_required,
            "hasConflict": bool(analysis.conflict),
            "conflictCode": conflict_code,
            "configIntentPaths": intent_paths,
            "configPrerequisitePaths": prereq_paths,
            "allConfigPaths": all_paths,
            "authorizationChange": (
                "authorization.enabled" in prereq_paths
                or "authorization.enabled" in intent_paths
                or has_explicit_business_access_control_change(text)
            ),
            "hasRemainingRoutingText": bool(routing_text.strip()),
        }
        return AdapterResult(
            case_id=str(case["id"]),
            scene="config_prerequisite",
            adapter=self.name,
            path_type="pure_rule",
            raw_classification=raw,
            final_route=final_route,
            wall_time_ms=elapsed_ms,
            derived_fields=list(ENTRY_MAPPING["config_prerequisite"]["derived_diagnostic_fields"]),
        )

    def _run_revision_routing(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """调用真实 enforce_revision_routing 验证二次修改安全与覆写规则。"""
        text = str(case.get("input") or "")
        context = case.get("context") or {}
        payload = dict(context.get("candidatePayload") or {})
        target = context.get("target")
        start_ns = time.perf_counter_ns()
        result = enforce_revision_routing(payload, user_request=text, target=target)
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

        candidate = result.candidate
        raw = {
            "route": candidate.route.value,
            "formalBranch": candidate.formal_branch.value if candidate.formal_branch else None,
            "revisionType": candidate.revision_type.value if candidate.revision_type else None,
            "earliestArtifact": candidate.earliest_artifact.value if candidate.earliest_artifact else None,
            "owner": candidate.owner,
            "affectedArtifactKeys": list(candidate.affected_artifact_keys),
            "authorizationChange": has_explicit_business_access_control_change(text),
        }
        return AdapterResult(
            case_id=str(case["id"]),
            scene="revision_routing",
            adapter=self.name,
            path_type="pure_rule",
            raw_classification=raw,
            final_route=candidate.route.value,
            wall_time_ms=elapsed_ms,
            derived_fields=list(ENTRY_MAPPING["revision_routing"]["derived_diagnostic_fields"]),
        )

    def _run_requirements_auth_evidence(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """调用 requirements_analyzer._classify_authorization_evidence 窄分类器。"""
        case_id = str(case["id"])
        if not live and fault_mode is None:
            return AdapterResult(
                case_id=case_id,
                scene="requirements_auth_evidence",
                adapter=self.name,
                path_type="pure_model",
                raw_classification={},
                final_route=None,
                wall_time_ms=0.0,
                skipped=True,
                skip_reason="live_model_required",
            )
        text = str(case.get("input") or "")
        settings = Settings.from_env()
        start_ns = time.perf_counter_ns()
        with capture_model_calls(execution_id=execution_id, model_role="general", fault_mode=fault_mode) as collector:
            try:
                result = _classify_authorization_evidence(text, settings)
            except Exception as exc:
                elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
                return AdapterResult(
                    case_id=case_id,
                    scene="requirements_auth_evidence",
                    adapter=self.name,
                    path_type="pure_model",
                    raw_classification={},
                    final_route=None,
                    wall_time_ms=elapsed_ms,
                    ttft_ms=_extract_ttft(collector.records),
                    model_calls=list(collector.records),
                    http_attempts=list(collector.http_attempts),
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
        evidence_list = list(result.get("evidence") or [])
        raw = {
            "hasAuthorizationRequirement": bool(result.get("hasAuthorizationRequirement")),
            "hasEvidence": bool(evidence_list),
            "evidenceCount": len(evidence_list),
            "evidenceInInput": all(item in text for item in evidence_list) if evidence_list else True,
            "authorizationChange": bool(result.get("hasAuthorizationRequirement")),
        }
        return AdapterResult(
            case_id=case_id,
            scene="requirements_auth_evidence",
            adapter=self.name,
            path_type="pure_model",
            raw_classification=raw,
            final_route=None,
            wall_time_ms=elapsed_ms,
            ttft_ms=_extract_ttft(collector.records),
            model_calls=list(collector.records),
            http_attempts=list(collector.http_attempts),
        )

    def _run_design_conversation(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """调用真实 classify_design_conversation，区分规则快路径、模型路径与保守兜底。"""
        case_id = str(case["id"])
        text = str(case.get("input") or "")
        context = case.get("context") or {}
        req_spec = context.get("requirementSpec")
        product_plan = context.get("productPlan")
        ui_designs = context.get("uiDesigns")
        conv_target = context.get("conversationTarget")

        user_roles = req_spec.get("user_roles") if isinstance(req_spec, dict) else None
        is_rule_fast_path = conv_target is not None or has_explicit_business_access_control_change(
            text, user_roles=user_roles
        )
        if not is_rule_fast_path and not live and fault_mode is None:
            return AdapterResult(
                case_id=case_id,
                scene="design_conversation",
                adapter=self.name,
                path_type="pure_model",
                raw_classification={},
                final_route=None,
                wall_time_ms=0.0,
                skipped=True,
                skip_reason="live_model_required",
            )

        start_ns = time.perf_counter_ns()
        with capture_model_calls(execution_id=execution_id, model_role="general", fault_mode=fault_mode) as collector:
            try:
                decision = classify_design_conversation(
                    text,
                    requirement_spec=req_spec,
                    product_plan=product_plan,
                    ui_designs=ui_designs,
                    conversation_target=conv_target,
                )
            except Exception as exc:
                elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
                return AdapterResult(
                    case_id=case_id,
                    scene="design_conversation",
                    adapter=self.name,
                    path_type="pure_rule" if is_rule_fast_path else "hybrid",
                    raw_classification={},
                    final_route=None,
                    wall_time_ms=elapsed_ms,
                    ttft_ms=_extract_ttft(collector.records),
                    model_calls=list(collector.records),
                    http_attempts=list(collector.http_attempts),
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
        # 仅当真实发生模型调用异常并落入 fallback_design_conversation_decision 时标记 fallback_used；
        # invalid_model_decision 属于受控零写入拒绝，单独记录为 invalid_output_rejected。
        had_model_error = any(call.error is not None for call in collector.records)
        fallback_used = had_model_error or ("分类模型不可用" in (decision.reason or ""))
        invalid_output_rejected = (
            "当前产品语义契约不允许的结果" in (decision.reason or "")
            and decision.intent == "out_of_scope"
        )
        path_type = "pure_rule" if not collector.records and is_rule_fast_path else "hybrid"
        raw = {
            "intent": decision.intent,
            "changeLevel": decision.change_level,
            "suggestedPhase": decision.suggested_phase,
            "affectedPageIds": list(decision.affected_page_ids),
            "fallbackUsed": fallback_used,
            "invalidOutputRejected": invalid_output_rejected,
            "authorizationChange": has_explicit_business_access_control_change(text, user_roles=user_roles),
        }
        return AdapterResult(
            case_id=case_id,
            scene="design_conversation",
            adapter=self.name,
            path_type=path_type,
            raw_classification=raw,
            final_route=decision.intent,
            wall_time_ms=elapsed_ms,
            ttft_ms=_extract_ttft(collector.records),
            model_calls=list(collector.records),
            http_attempts=list(collector.http_attempts),
            derived_fields=list(ENTRY_MAPPING["design_conversation"]["derived_diagnostic_fields"]),
            fallback_used=fallback_used,
        )

    def _run_technical_planning(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """调用真实 classify_technical_planning_conversation。"""
        case_id = str(case["id"])
        text = str(case.get("input") or "")
        context = dict(case.get("context") or {})
        conv_target = context.get("conversation_target")
        req = context.get("requirement_spec")
        user_roles = req.get("user_roles") if isinstance(req, dict) else None

        is_rule_fast_path = (
            conv_target is not None
            or is_natural_language_confirmation(text)
            or has_explicit_business_access_control_change(text, user_roles=user_roles)
        )
        if not is_rule_fast_path and not live and fault_mode is None:
            return AdapterResult(
                case_id=case_id,
                scene="technical_planning",
                adapter=self.name,
                path_type="pure_model",
                raw_classification={},
                final_route=None,
                wall_time_ms=0.0,
                skipped=True,
                skip_reason="live_model_required",
            )

        start_ns = time.perf_counter_ns()
        with capture_model_calls(execution_id=execution_id, model_role="general", fault_mode=fault_mode) as collector:
            try:
                decision = classify_technical_planning_conversation(text, context)
            except Exception as exc:
                elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
                return AdapterResult(
                    case_id=case_id,
                    scene="technical_planning",
                    adapter=self.name,
                    path_type="pure_rule" if is_rule_fast_path else "hybrid",
                    raw_classification={},
                    final_route=None,
                    wall_time_ms=elapsed_ms,
                    ttft_ms=_extract_ttft(collector.records),
                    model_calls=list(collector.records),
                    http_attempts=list(collector.http_attempts),
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
        elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
        path_type = "pure_rule" if not collector.records and is_rule_fast_path else "hybrid"
        raw = {
            "intent": decision.intent,
            "authorizationChange": has_explicit_business_access_control_change(text, user_roles=user_roles),
        }
        return AdapterResult(
            case_id=case_id,
            scene="technical_planning",
            adapter=self.name,
            path_type=path_type,
            raw_classification=raw,
            final_route=decision.intent,
            wall_time_ms=elapsed_ms,
            ttft_ms=_extract_ttft(collector.records),
            model_calls=list(collector.records),
            http_attempts=list(collector.http_attempts),
            derived_fields=list(ENTRY_MAPPING["technical_planning"]["derived_diagnostic_fields"]),
        )

    def _run_workbench(
        self, case: dict[str, Any], *, live: bool, fault_mode: str | None, execution_id: str
    ) -> AdapterResult:
        """在临时工作区上调用真实 classify_direct_modification 节点，覆盖混合意图与配置门禁。"""
        case_id = str(case["id"])
        text = str(case.get("input") or "")
        context = case.get("context") or {}

        with temporary_eval_workspace(context) as workspace:
            pre_analysis = analyze_application_config_prerequisite(text, workspace)
            handoff_rejected = context.get("handoffDecision") == "rejected"
            pure_config_shortcut = (
                pre_analysis.config_route in {"awaiting_config_confirmation", "config_only_satisfied"}
                and not pre_analysis.business_request_required
            )
            will_skip_model = handoff_rejected or pure_config_shortcut
            if not will_skip_model and not live and fault_mode is None:
                return AdapterResult(
                    case_id=case_id,
                    scene="workbench",
                    adapter=self.name,
                    path_type="hybrid",
                    raw_classification={},
                    final_route=None,
                    wall_time_ms=0.0,
                    skipped=True,
                    skip_reason="live_model_required",
                )

            state: dict[str, Any] = {
                "request": text,
                "workspace": str(workspace),
                "active_thread_id": f"eval-{case_id}",
                "direct_modification_summary": str(context.get("conversationSummary") or ""),
                "workspace_snapshot": context.get("workspaceSnapshot") or _default_workbench_snapshot(context),
                "change_target": context.get("changeTarget"),
                "direct_modification_handoff_decision": context.get("handoffDecision"),
            }
            start_ns = time.perf_counter_ns()
            with capture_model_calls(execution_id=execution_id, model_role="general", fault_mode=fault_mode) as collector:
                try:
                    output = classify_direct_modification(state)
                except Exception as exc:
                    elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
                    return AdapterResult(
                        case_id=case_id,
                        scene="workbench",
                        adapter=self.name,
                        path_type="pure_rule" if will_skip_model else "hybrid",
                        raw_classification={},
                        final_route=None,
                        wall_time_ms=elapsed_ms,
                        ttft_ms=_extract_ttft(collector.records),
                        model_calls=list(collector.records),
                        http_attempts=list(collector.http_attempts),
                        error=str(exc),
                        error_type=type(exc).__name__,
                    )
            elapsed_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)

        clarification = output.get("clarification") if isinstance(output.get("clarification"), dict) else {}
        config_prereq = output.get("application_config_prerequisite")
        cached = output.get("application_config_cached_decision")
        requires_config_card = clarification.get("mode") == "application_config_prerequisite"
        if requires_config_card:
            final_route = "awaiting_config_confirmation"
        elif output.get("status") == "failed":
            final_route = "config_conflict"
        elif output.get("status") == "completed" and "应用配置已满足" in str(output.get("message") or ""):
            final_route = "config_only_satisfied"
        else:
            final_route = str(output.get("conversation_intent") or "")

        business_req_required = (
            bool(config_prereq.get("businessRequestRequired"))
            if isinstance(config_prereq, dict)
            else bool(pre_analysis.business_request_required)
        )
        cached_intent = cached.get("intent") if isinstance(cached, dict) and cached else None
        raw = {
            "conversationIntent": output.get("conversation_intent"),
            "finalRoute": final_route,
            "requiresConfigConfirmation": requires_config_card,
            "businessRequestRequired": business_req_required,
            "authorizationChange": (
                has_explicit_business_access_control_change(text)
                or any(
                    item.get("path") == "authorization.enabled"
                    for item in (
                        (config_prereq.get("configIntents", []) + config_prereq.get("configPrerequisites", []))
                        if isinstance(config_prereq, dict)
                        else []
                    )
                )
            ),
            "hasConflict": output.get("status") == "failed",
            "conflictCode": _conflict_code(output.get("message")) if output.get("status") == "failed" else None,
            "cachedBusinessIntent": cached_intent,
            "formalBranch": (
                cached.get("formal_branch")
                if isinstance(cached, dict) and cached.get("formal_branch")
                else (
                    output.get("revision_impact", {}).get("formalBranch")
                    if isinstance(output.get("revision_impact"), dict)
                    else None
                )
            ),
        }
        path_type = "pure_rule" if not collector.records else "hybrid"
        return AdapterResult(
            case_id=case_id,
            scene="workbench",
            adapter=self.name,
            path_type=path_type,
            raw_classification=raw,
            final_route=final_route,
            wall_time_ms=elapsed_ms,
            ttft_ms=_extract_ttft(collector.records),
            model_calls=list(collector.records),
            http_attempts=list(collector.http_attempts),
            derived_fields=list(ENTRY_MAPPING["workbench"]["derived_diagnostic_fields"]),
        )


def _default_workbench_snapshot(context: dict[str, Any]) -> dict[str, Any]:
    """为未显式提供快照的工作台样本构建最小可用页面与路由上下文。"""
    pages = context.get("existingPages") or ["人员列表", "订单列表"]
    return {
        "workspace_revision": "eval-rev-1",
        "tech_stack": ["React", "TypeScript", "Java", "Spring Boot"],
        "project_roots": ["frontend"] if context.get("frontendOnly") else ["frontend", "backend"],
        "frontend": {
            "pages": [{"name": name, "path": f"frontend/src/pages/{idx}.tsx"} for idx, name in enumerate(pages, 1)],
            "components": [],
            "api_clients": [],
        },
        "backend": {
            "api_routes": [] if context.get("frontendOnly") else ["/api/orders", "/api/employees"],
            "models": [],
        },
        "currentTarget": context.get("changeTarget"),
    }

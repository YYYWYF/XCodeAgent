"""阶段入口从当前磁盘加载业务产物，不以旧 Graph State 充当资产来源。"""

from functools import wraps
from dataclasses import replace
from inspect import iscoroutinefunction
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.run_workers import WorkerStateGraph
from app.services.generation_baseline import prepare_generation_baseline
from app.workspace.plan_documents import load_project_plan_json, current_technical_plan_json_path
from app.workspace.spec_documents import load_ui_designs_json
from langgraph.types import Command


_STAGES = {
    "requirements", "product_planning", "ui_confirmation",
    "technical_planning_begin", "technical_planning_generate", "technical_planning_commit",
    "technical_planning_confirm", "template_reconcile",
    "api_design_readiness_gate", "project_planning", "inspect_workspace", "prepare_build_tasks",
    "authorization_bootstrap", "builtin_authorization_bootstrap", "build", "unit_test", "unit_test_repair",
    "integration_test", "small_task_repair", "code_review", "acceptance",
    "test_phase_confirmation", "review_phase_confirmation", "acceptance_phase_confirmation",
    "scan_workspace_code", "scan_change_impact_code", "classify_intent", "execute_frontend",
    "execute_backend", "validate_direct_fix", "direct_modification_repair",
    "finalize_direct_modification", "finalize_project",
}
_REQUIREMENT_STAGES = {"requirements", "product_planning"}
_RUNTIME_STAGES = {
    "api_design_readiness_gate", "prepare_build_tasks", "authorization_bootstrap", "builtin_authorization_bootstrap",
    "build", "unit_test", "unit_test_repair", "integration_test", "small_task_repair", "code_review",
    "acceptance", "test_phase_confirmation", "review_phase_confirmation", "acceptance_phase_confirmation", "finalize_project",
}
_ARTIFACTS = {
    "requirement_spec": "specs/product.json",
    "product_plan": "specs/product.json",
    "ui_designs": "specs/ui-designs.json",
    "technical_plan": "plans/technical-plan.json",
}
# 只声明节点实际消费的产物；扫描和二次修改节点自行读取工作区源码，无正式规划依赖。
_PLANNING_INPUTS = {
    "requirements": {"requirement_spec"},
    "product_planning": {"requirement_spec", "product_plan"},
    "ui_confirmation": {"requirement_spec", "product_plan", "ui_designs"},
}
_TECHNICAL_STAGES = {
    "technical_planning_begin", "technical_planning_generate", "technical_planning_commit",
    "technical_planning_confirm", "template_reconcile", "project_planning",
}
_TASK_PLAN_STAGES = _RUNTIME_STAGES - {"api_design_readiness_gate", "authorization_bootstrap", "builtin_authorization_bootstrap"}
_REVIEW_FILE_STAGES = _TASK_PLAN_STAGES - {"prepare_build_tasks", "build"}
# 仅生成节点的自身旧输出是可选基线，确认及下游执行仍严格读取必需输入。
_GENERATED_BASELINES = {
    "requirements": "requirement_spec", "product_planning": "product_plan",
    "ui_confirmation": "ui_designs", "technical_planning_begin": "technical_plan",
    "technical_planning_generate": "technical_plan",
}


def load_stage_artifacts(state: dict[str, Any], node: str) -> dict[str, Any]:
    """按当前阶段读取正式文件和需求联合草稿，缺失时清除旧资产快照。"""
    workspace = str(state.get("workspace") or state.get("workspace_path") or "").strip()
    if not workspace or node not in _STAGES:
        return {}
    from app.services.stage_prerequisites import require_stage_inputs, endpoint_development
    require_stage_inputs(state, node)
    root = Path(workspace) / WORKSPACE_ARTIFACT_DIR
    required = (
        set(_ARTIFACTS) if node in _TECHNICAL_STAGES | _RUNTIME_STAGES
        else set(_PLANNING_INPUTS.get(node, set()))
    )
    if node == "requirements" and (
        (state.get("application_planning_interaction") or {}).get("action") == "revise"
        or state.get("requirement_changeset_context")
        or state.get("design_change_generation_target") == "requirements"
    ):
        # 联合需求卡的修改必须读取当前产品草稿，不能清掉它后再整份生成。
        required.add("product_plan")
    if node in _RUNTIME_STAGES and endpoint_development(state):
        required.discard("ui_designs")
    fields: dict[str, Any] = {}
    from app.workspace.legacy_planning import product_path
    product_bundles = {}
    for key, relative in _ARTIFACTS.items():
        path = product_path(root, key) if key in {"requirement_spec", "product_plan"} else root / relative
        # 技术规划阶段消费当前草稿；模板及开发阶段继续只读正式计划。
        if key == "technical_plan" and node in _TECHNICAL_STAGES - {"template_reconcile"}:
            path = current_technical_plan_json_path(state)
        if (node in _REQUIREMENT_STAGES and key in required
                and (node == "product_planning" or key not in (state.get("formal_revision_pending_artifacts") or []))):
            draft = root / "drafts" / relative
            if draft.is_file() or (key == "technical_plan" and draft.with_suffix(".md").is_file()):
                path = draft
        # 未消费的下游产物只清空 State 投影，绝不检查或解析磁盘，损坏文件也不能挡住上游。
        exists = key in required and (path.is_file() or (
            key == "technical_plan" and path.with_suffix(".md").is_file()
        ))
        if (exists and _GENERATED_BASELINES.get(node) == key and key not in {"product_plan", "technical_plan"}
                and path.name != "requirement-spec.json"):
            exists = prepare_generation_baseline(path)
        # 联合需求文档的产品节点可消费同轮已生成、尚未落盘的需求候选。
        # 新二次修改尚未生成需求时仍只读正式输入，不借用上一轮草稿。
        candidate = state.get("requirement_spec") or {}
        if (node == "product_planning" and key == "requirement_spec" and candidate
                and candidate.get("confirmation_status") != "confirmed"
                and key not in (state.get("formal_revision_pending_artifacts") or [])):
            value, exists = candidate, False
        elif exists and key in {"requirement_spec", "product_plan"}:
            # 同一个文件只读取一次，两份运行时视图必须来自同版原文。
            from app.workspace.prd_documents import read_prd_index
            source_root = path.parent.parent
            if source_root not in product_bundles:
                product_bundles[source_root] = read_prd_index(path)
            bundle = product_bundles[source_root]
            value = bundle.spec if key == "requirement_spec" else bundle.plan
        else:
            # 其它输入继续读取当前磁盘，UI 仍只作为可选设计参考。
            value = (load_ui_designs_json(path) if key == "ui_designs" else
                     load_project_plan_json(path, hydrate_detail_designs=True)) if exists else {}
        if not isinstance(value, dict):
            raise ValueError(f"阶段产物不是有效对象：{path.name}")
        fields[key] = value
        # 标记该字段是"磁盘自动加载"而非"本轮 LLM 生成"——requirements 节点据此
        # 识别"上一轮 confirmed 旧产物"，避免误走"已确认直接复用"分支跳过 LLM。
        fields[f"{key}_loaded_from_disk"] = exists
        fields[f"{key}_json_path"] = str(path) if key in required else ""
        document_path = (path.parent.parent / "specs/product.md" if key in {"requirement_spec", "product_plan"}
                         else path if key == "technical_plan" else path.with_suffix(".md"))
        has_source = path.name not in {"requirement-spec.json", "product-plan.json"}
        fields[f"{key}_path"] = str(document_path) if key in required and has_source else ""
    if node == "requirements" and (state.get("application_planning_interaction") or {}).get("action") == "answer":
        # 保留连续澄清的原始请求，尚未形成文档时不能被空磁盘值覆盖。
        if (state.get("requirement_spec") or {}).get("confirmation_status") == "pending_user_input":
            fields["requirement_spec"] = state["requirement_spec"]
    # ProjectPlan 是当前正式 TechnicalPlan 的运行时投影，不是另一份历史资产。
    from app.services.page_implementation_contract import (
        current_ui_design_reference, materialize_technical_plan_runtime,
    )
    if node in _RUNTIME_STAGES:
        # 执行 Agent 与页面合同采用同一参考；摘要不匹配时不保留旧 State 的设计稿。
        fields["ui_designs"] = current_ui_design_reference(fields["product_plan"], fields["ui_designs"])
    plan = fields["technical_plan"]
    fields["project_plan"] = (
        materialize_technical_plan_runtime(plan, fields["requirement_spec"], fields["product_plan"], fields["ui_designs"])
        if plan and node in _RUNTIME_STAGES and fields["product_plan"] else plan
    )
    fields["project_plan_json_path"] = fields["technical_plan_json_path"] if "technical_plan" in required else ""
    if "technical_plan" not in required:
        fields["project_plan_path"] = ""
    from app.services.development_artifacts import completed_deletion_target
    deletion_test = completed_deletion_target(state) is not None
    if node in _TASK_PLAN_STAGES:
        from app.workspace.task_documents import load_confirmed_build_task_plan, build_task_plan_json_path
        if node == "prepare_build_tasks":
            prepare_generation_baseline(build_task_plan_json_path({"workspace": workspace}))
        # 删除没有生成 DAG，测试阶段不能借用其他开发目标遗留的计划。
        from app.services.page_development_files import completed_page_build
        completed_build = completed_page_build(state, node)
        fields["build_task_plan"] = ({} if deletion_test else completed_build[0] if completed_build
                                     else load_confirmed_build_task_plan(workspace) or {})
    if node in _REVIEW_FILE_STAGES:
        from app.services.development_review_files import development_review_files
        # 下游测试/审查以当前已完成模块和 Git 文件为准，不依赖旧 Run 的内存变更集合。
        fields["development_review_files"] = development_review_files(workspace)
    from app.services.development_artifacts import completed_deletion_target
    deletion_test = completed_deletion_target(state) is not None
    if node in {"unit_test", "unit_test_repair", "test_phase_confirmation"} and not deletion_test:
        from app.services.stage_execution_artifacts import load_stage_execution_artifacts
        from app.services.page_development_files import completed_page_build
        completed_build = completed_page_build(state, node)
        if completed_build:
            fields.update(completed_build[1])
        else:
            fields.update(load_stage_execution_artifacts({**state, **fields}, fields["build_task_plan"], node))
    if state.get("retry_source_run_id") and node in {"classify_intent", "execute_frontend", "execute_backend", "unit_test", "integration_test"}:
        from app.graph.nodes.workspace_inspection import inspect_workspace
        # 阶段入口的内部扫描仍属于当前节点，不得把测试或执行进度改成任务规划。
        scanned = inspect_workspace({**state, **fields}, progress_node=node)
        fields.update({key: value for key, value in scanned.items() if key.startswith("workspace_")})
    return fields


def _stage_result(fields: dict[str, Any], result: Any, state: dict[str, Any], node: str) -> Any:
    """合并磁盘资产；本轮写出草稿后使用本轮草稿，保留原确认和路由。"""
    generated = "technical_plan" if node == "technical_planning_commit" else _GENERATED_BASELINES.get(node)
    pending = state.get("formal_revision_pending_artifacts") or []
    update = (result.update or {}) if isinstance(result, Command) else result
    if node == "requirements" and isinstance(update, dict) and update.get("product_plan_json_path"):
        fields = {**fields, "formal_revision_pending_artifacts": [
            key for key in pending if key not in {"requirement_spec", "product_plan"}]}
    elif generated in pending and isinstance(update, dict) and update.get(generated):
        fields = {**fields, "formal_revision_pending_artifacts": [key for key in pending if key != generated]}
    if isinstance(result, Command):
        return replace(result, update={**fields, **(result.update or {})})
    return {**fields, **result}


class ArtifactStateGraph(WorkerStateGraph):
    """把磁盘读取放在业务节点入口，正常执行和重新执行使用同一套输入。"""

    def add_node(self, node, action=None, **kwargs):
        """仅包装业务阶段函数，保留节点配置注入签名和真实工作退出登记。"""
        target = action if action is not None else node
        name = node if isinstance(node, str) else getattr(node, "__name__", "")
        if name in _STAGES and hasattr(target, "ainvoke"):
            async def hydrated_subgraph(state, config):
                """子图也在阶段入口刷新磁盘资产，并保留父图运行配置。"""
                fields = load_stage_artifacts(state, name)
                result = await target.ainvoke({**state, **fields}, config)
                return _stage_result(fields, result, state, name)
            return super().add_node(name, hydrated_subgraph, **kwargs)
        if name in _STAGES and callable(target):
            if iscoroutinefunction(target):
                @wraps(target)
                async def hydrated(state, *args, **call_kwargs):
                    """异步阶段先读取当前资产，再保留节点返回的最新修改。"""
                    fields = load_stage_artifacts(state, name)
                    result = await target({**state, **fields}, *args, **call_kwargs)
                    return _stage_result(fields, result, state, name)
            else:
                @wraps(target)
                def hydrated(state, *args, **call_kwargs):
                    """同步阶段先读取当前资产，再保留节点返回的最新修改。"""
                    fields = load_stage_artifacts(state, name)
                    result = target({**state, **fields}, *args, **call_kwargs)
                    return _stage_result(fields, result, state, name)
            return super().add_node(name, hydrated, **kwargs)
        return super().add_node(node, action, **kwargs)

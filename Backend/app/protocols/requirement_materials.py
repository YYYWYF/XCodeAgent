"""独立材料 AG-UI 操作：识别、合并、只读浏览及 UI 审阅布局参考关联。"""

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import Settings
from app.protocols.ag_ui_action_stream import (
    AgUiActionProgress, AgUiActionResult, ProgressReporter, build_ag_ui_action_stream,
)
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.protocols.application_planning_run_lock import application_planning_run_lock
from app.protocols.workflow.run_control import workflow_run_registry
from app.services.material_live_stream import MaterialLiveStreamEmitter, bind_material_live_stream
from app.services.material_recognition import (
    IMAGE_MIME_TYPES, MAX_SOURCE_BYTES, ImageRecognitionRequest, recognize_requirement_image,
    recognize_requirement_images,
)
from app.services.product_plan import deleted_page_ids_from_spec
from app.services.document_review_assets import require_current_document_review
from app.services.recovery_checkpoint import checkpoint_thread_exists
from app.services.requirement_document_parser import MaterialFileRequest
from app.services.requirement_document_recognition import recognize_requirement_file
from app.services.requirement_material_files import prepare_requirement_files
from app.services.requirement_material_merge import (
    RequirementMaterialMergeRequest, merge_requirement_materials,
)
from app.services.requirement_materials import (
    MAX_REQUIREMENT_IMAGES, MAX_STORED_REQUIREMENT_IMAGES, RequirementMaterialBinding,
    add_requirement_reference_html, add_requirement_reference_image, requirement_material_references,
)
from app.services.requirement_material_images import (
    RequirementImageUpload, prepare_requirement_images, read_requirement_image,
)
from app.services.requirement_material_browser import browse_requirement_materials

_EVENT = "requirement-material"
_STATE = "requirementMaterial"
_REFERENCE_EVENT = "requirement-material-references"
_REFERENCE_STATE = "requirementMaterialReferences"
_BROWSER_EVENT = "requirement-material-browser"
_BROWSER_STATE = "requirementMaterialBrowser"


class _MaterialBrowserRequest(BaseModel):
    """仅接受应用身份、清单材料标识及可选同包资源路径，不接受聊天正文或写入字段。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)
    action: Literal["list", "read"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    applicationId: str = Field(min_length=1, max_length=256)
    materialId: str | None = Field(default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    assetPath: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_read_action(self):
        """列表不能携带读取目标，查看必须明确指定真实清单中的材料身份。"""
        if (self.action == "read") != (self.materialId is not None):
            raise ValueError("材料浏览动作与目标材料不匹配。")
        if self.assetPath is not None and self.action != "read":
            raise ValueError("材料工程文件路径仅可用于读取动作。")
        return self


class _ImagesRecognitionRequest(BaseModel):
    """同一批上传的截图共享用户背景，并由一次视觉请求联合理解。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    images: list[ImageRecognitionRequest] = Field(min_length=1, max_length=MAX_REQUIREMENT_IMAGES)
    context: str = Field(default="", max_length=100_000)


class _MaterialReferenceRequest(BaseModel):
    """只接受当前规划审阅门身份及单页的截图或 HTML 原型关联操作。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)
    action: Literal["get", "set_binding", "get_image", "add_image", "add_html"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    planningThreadId: str = Field(min_length=1, max_length=256)
    gateId: str = Field(min_length=1, max_length=256)
    artifactRevision: str = Field(min_length=1, max_length=64)
    binding: RequirementMaterialBinding | None = None
    imageIndex: int | None = Field(default=None, ge=0, lt=MAX_STORED_REQUIREMENT_IMAGES)
    pageId: str | None = Field(default=None, min_length=1, max_length=256)
    image: RequirementImageUpload | None = None
    file: MaterialFileRequest | None = None

    @model_validator(mode="after")
    def validate_binding_action(self):
        """查询、绑定、读图、新增截图与新增 HTML 原型分别携带且只携带各自字段。"""
        if (self.action == "set_binding") != (self.binding is not None):
            raise ValueError("材料关联动作与提交内容不匹配。")
        if (self.action == "get_image") != (self.imageIndex is not None):
            raise ValueError("查看截图需要明确的图片索引。")
        if self.action == "add_image":
            if not self.pageId or self.image is None or self.file is not None or self.binding is not None or self.imageIndex is not None:
                raise ValueError("新增截图必须携带目标页面和一份已识别图片。")
        elif self.action == "add_html":
            if (not self.pageId or self.file is None or self.file.kind != "html" or not self.file.entries
                    or self.image is not None or self.binding is not None or self.imageIndex is not None):
                raise ValueError("新增 HTML 原型必须携带目标页面和一份已识别的 HTML 或原生工程压缩包。")
        elif self.pageId is not None or self.image is not None or self.file is not None:
            raise ValueError("目标页面和新材料只能用于新增截图或 HTML 原型动作。")
        return self


def requirement_material_capabilities() -> dict[str, Any]:
    """发布唯一图片识别入口，以及当前输入、事件和状态约定。"""
    return {
        "endpoint": "/requirement-materials/run", "transport": "ag-ui-sse",
        "inputField": f"forwardedProps.{_STATE}", "mediaTypes": list(IMAGE_MIME_TYPES),
        "multiImageInputField": "forwardedProps.requirementImages",
        "fileInputField": "forwardedProps.requirementFile",
        "mergeInputField": "forwardedProps.requirementMaterialMerge",
        "maxImageBytes": MAX_SOURCE_BYTES, "customEventName": _EVENT, "stateSnapshotKey": _STATE,
        "workflowIndependent": True,
        "browser": {
            "inputField": f"forwardedProps.{_BROWSER_STATE}", "actions": ["list", "read"],
            "customEventName": _BROWSER_EVENT, "stateSnapshotKey": _BROWSER_STATE,
            "authority": "workspace-application-manifest", "readOnly": True,
            "identityFields": ["workspaceRoot", "applicationId"], "readTargetField": "materialId",
            "htmlPreview": "sandbox-without-scripts-or-external-resources",
        },
        "uiDesignReferences": {
            "inputField": f"forwardedProps.{_REFERENCE_STATE}",
            "actions": ["get", "set_binding", "get_image", "add_image", "add_html"],
            "bindingModes": ["images", "materials", "none"],
            "customEventName": _REFERENCE_EVENT, "stateSnapshotKey": _REFERENCE_STATE,
            "authority": "current-ui-design-review", "getIsReadOnly": True,
            "appliedOn": "next-regenerate-only",
        },
    }


async def _run_material_reference_action(request: _MaterialReferenceRequest) -> AgUiActionResult:
    """核对当前确认门后读取或保存材料绑定，不执行 Graph，也不修改正式产物。"""
    from app.graph.application_planning_workflow import application_planning_graph_for_request

    workspace = Path(request.workspaceRoot).expanduser()
    if not workspace.is_absolute():
        raise ValueError("读取截图关联需要有效的应用工作区。")
    workspace = str(workspace.resolve())
    thread_id = request.planningThreadId
    inactive = "当前 UI 设计稿不在该审阅版本，请返回最新确认卡后重试。"
    # 串行核对审阅门及保存，不能与同线程的正式确认或重新生成跨越彼此的版本。
    async with application_planning_run_lock(thread_id):
        if workflow_run_registry.is_workspace_deleting(workspace) or not await checkpoint_thread_exists(workspace, thread_id):
            raise ValueError(inactive)
        graph = await application_planning_graph_for_request(workspace=workspace)
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        state = snapshot.values
        gate = application_planning_interrupt_from_snapshot(snapshot) or {}
        plan = state.get("product_plan") or {}
        spec = state.get("requirement_spec") or {}
        source_workspace = state.get("workspace")
        if (
            not source_workspace or Path(source_workspace).resolve() != Path(workspace)
            or state.get("active_thread_id") != thread_id
            or state.get("workflow_scope") != "application_planning"
            or gate.get("phase") != "ui_confirmation" or gate.get("artifact") != "ui_designs"
            or gate.get("gateId") != request.gateId or gate.get("artifactRevision") != request.artifactRevision
            or spec.get("confirmation_status") != "confirmed" or plan.get("confirmation_status") != "confirmed"
            or workflow_run_registry.is_workspace_deleting(workspace)
        ):
            raise ValueError(inactive)
        # 文档重建的审阅身份必须仍对应当前磁盘资料，不能只相信 checkpoint 的确认标记。
        require_current_document_review(state)
        pages = [page for page in plan.get("pages", []) if isinstance(page, dict)]
        deleted = deleted_page_ids_from_spec(spec, state.get("requirement_spec_diff"))
        if request.action == "add_image":
            # 前端已完成识别；这里只复核原图并原子保存识别结果和本页绑定，不重复调用模型。
            prepared = await asyncio.to_thread(prepare_requirement_images, [request.image])
            projection = await asyncio.to_thread(
                add_requirement_reference_image, workspace, thread_id, pages, deleted,
                request.pageId, prepared[0],
            )
        elif request.action == "add_html":
            # 前端已完成 HTML/ZIP 识别；这里复核原文件、验证非 React/Vue 工程并原子落盘和绑定本页。
            prepared_batches = await asyncio.to_thread(prepare_requirement_files, [request.file])
            projection = await asyncio.to_thread(
                add_requirement_reference_html, workspace, thread_id, pages, deleted,
                request.pageId, prepared_batches[0],
            )
        else:
            projection = requirement_material_references(
                workspace, thread_id, pages, deleted, binding=request.binding,
            )
        if request.action == "get_image":
            # 图片索引先由当前线程清单确认，不接受任意路径，也不返回其它图片。
            reference = next(
                (item for item in projection["references"] if item["imageIndex"] == request.imageIndex), None,
            )
            if reference is None:
                raise ValueError("当前规划中不存在这张截图。")
            image = await asyncio.to_thread(read_requirement_image, Path(workspace), request.imageIndex)
            return AgUiActionResult(data={"image": image}, message="已读取本地原图。")
    return AgUiActionResult(
        data=projection,
        message=(
            "截图及识别结果已保存，本次生成即可使用。"
            if request.action == "add_image"
            else "HTML 原型及识别结果已保存，本次生成即可使用。"
            if request.action == "add_html"
            else "参考材料关联已保存，下次生成时生效。" if request.binding else "已读取参考材料关联。"
        ),
    )


def _build_reference_stream(*, payload: dict[str, Any], raw: Any, accept: str | None) -> AsyncIterator[str]:
    """用独立材料运行返回完整生命周期，业务校验失败不改动原规划运行。"""
    async def operation() -> AgUiActionResult:
        """拒绝无效请求且不在错误事件中回显请求数据或本机路径。"""
        try:
            request = _MaterialReferenceRequest.model_validate(raw)
        except ValidationError:
            raise ValueError("截图关联请求无效，请从当前设计稿重新操作。") from None
        try:
            return await _run_material_reference_action(request)
        except (OSError, RuntimeError):
            raise ValueError("无法访问当前设计稿的截图关联，请重试。") from None

    return build_ag_ui_action_stream(
        payload=payload, event_name=_REFERENCE_EVENT, state_key=_REFERENCE_STATE,
        run_id_prefix=_REFERENCE_EVENT, operation=operation,
        error_message_prefix="截图关联操作失败", accept=accept, register_workspace_run=False,
    )


def _build_browser_stream(*, payload: dict[str, Any], raw: Any, accept: str | None) -> AsyncIterator[str]:
    """沿独立 AG-UI 生命周期返回清单和原文，不进入模型、Graph 或材料绑定。"""
    async def operation() -> AgUiActionResult:
        """校验只读动作，失败不回显文件内容或本机绝对路径。"""
        try:
            request = _MaterialBrowserRequest.model_validate(raw)
        except ValidationError:
            raise ValueError("需求材料浏览请求无效，请从当前应用重新操作。") from None
        props = payload.get("forwardedProps") or {}
        if {"requirementImages", "requirementFile", "requirementMaterialMerge", _STATE, _REFERENCE_STATE} & props.keys():
            raise ValueError("材料浏览不能与识别、合并或绑定动作一起提交。")
        try:
            result = await asyncio.to_thread(
                browse_requirement_materials,
                request.workspaceRoot,
                request.applicationId,
                request.materialId,
                request.assetPath,
            )
        except (OSError, RuntimeError):
            raise ValueError("无法读取当前应用的需求材料，请检查工作区后重试。") from None
        return AgUiActionResult(result, "已读取需求材料。" if request.action == "read" else "已读取需求材料清单。")

    return build_ag_ui_action_stream(
        payload=payload, event_name=_BROWSER_EVENT, state_key=_BROWSER_STATE,
        run_id_prefix=_BROWSER_EVENT, operation=operation,
        error_message_prefix="需求材料浏览失败", accept=accept, register_workspace_run=False,
    )


def build_requirement_material_stream(
    *, payload: dict[str, Any], settings: Settings, accept: str | None = None,
) -> AsyncIterator[str]:
    """分发独立材料动作；只读浏览、识图与 UI 绑定均不推进原规划 Graph。"""
    forwarded = payload.get("forwardedProps")
    props = forwarded if isinstance(forwarded, dict) else {}
    if _BROWSER_STATE in props:
        return _build_browser_stream(payload=payload, raw=props[_BROWSER_STATE], accept=accept)
    if _REFERENCE_STATE in props:
        return _build_reference_stream(payload=payload, raw=props[_REFERENCE_STATE], accept=accept)

    async def operation(report: ProgressReporter) -> AgUiActionResult:
        """按唯一输入字段分发识图、文件识别或合并，失败不写入新材料。"""
        selected_actions = {"requirementImages", "requirementFile", "requirementMaterialMerge", _STATE} & props.keys()
        if len(selected_actions) > 1:
            raise ValueError("每次只能提交一种材料操作。")

        live_stream = MaterialLiveStreamEmitter(report)

        async def image_progress(stage: str, message: str, percent: int) -> None:
            """通过既有 AG-UI 进度帧投影真实响应阶段，并保留已接收的模型尾流。"""
            await live_stream.report_stage(stage, message, percent)

        with bind_material_live_stream(live_stream):
            if "requirementImages" in props:
                try:
                    request = _ImagesRecognitionRequest.model_validate(props["requirementImages"])
                except ValidationError:
                    raise ValueError("请提交一至四张有效的截图及必要的用户背景。") from None

                async def retry_images() -> None:
                    """联合识图瞬态重试只投影状态，不重复展示文件名或图片。"""
                    await live_stream.report_stage("retrying", "识图服务响应异常，正在缩小派生图后重试…", 65)

                await live_stream.report_stage("recognizing", "正在联合识别本批截图…", 15)
                evidence = await recognize_requirement_images(
                    request.images, settings, request.context, on_retry=retry_images, on_progress=image_progress,
                )
                return AgUiActionResult({"evidence": evidence}, "本批截图联合识别完成，请核对结果。")
            if "requirementFile" in props:
                try:
                    request = MaterialFileRequest.model_validate(props["requirementFile"])
                except ValidationError:
                    raise ValueError("请提交受支持的 Word、Markdown、HTML 或 ZIP 文件。") from None
                await live_stream.report_stage("parsing", "正在安全解析文档或原型…", 10)
                last_percent = 10

                async def file_progress(progress: dict[str, Any]) -> None:
                    """把真实分段、补试和汇总投影到原材料行，并保留实时模型尾流快照。"""
                    nonlocal last_percent
                    total, completed = progress["total"], progress["completed"]
                    phase = progress["phase"]
                    part, parts = progress.get("part", 0), progress.get("parts", 0)
                    finished_parts = progress.get("finished_parts", 0)
                    reason = progress.get("reason")
                    retry_reason = {
                        "first_text_timeout": "模型未及时返回正文",
                        "text_idle_timeout": "模型正文长时间未更新",
                        "stream_interrupted": "模型响应中途断开",
                        "connect_timeout": "连接模型服务超时",
                        "read_timeout": "模型服务响应超时",
                    }.get(reason, "材料模型响应异常")
                    within_entry = 0.0
                    if phase in {"segment", "refining", "retrying"} and parts:
                        within_entry = 0.75 * finished_parts / parts
                        count = f"已完成 {finished_parts}/{parts} 段"
                        if phase == "segment":
                            message = f"正在识别材料，{count}…"
                        elif phase == "refining":
                            cause = retry_reason if reason == "first_text_timeout" else "模型输出超限"
                            message = f"{cause}，正在缩小第 {part} 段后重试（{count}）…"
                        else:
                            message = f"{retry_reason}，正在补试第 {part} 段（{count}）…"
                    elif phase in {"summarizing", "summary_retrying"}:
                        within_entry = 0.85
                        message = "正在汇总各段识别结果…" if phase == "summarizing" else f"{retry_reason}，正在补试汇总…"
                    elif phase == "refining":
                        cause = retry_reason if reason == "first_text_timeout" else "模型输出超限"
                        message = f"{cause}，正在将材料拆分为较小片段后重试…"
                    elif phase == "retrying":
                        message = f"{retry_reason}，正在补试…"
                    elif phase == "recognizing":
                        message = "正在识别材料…"
                    else:
                        message = f"已处理 {completed}/{total} 份材料。"
                    if total > 1 and phase in {"recognizing", "segment", "refining", "retrying", "summarizing", "summary_retrying"}:
                        message = f"第 {completed + 1}/{total} 份材料：{message}"
                    last_percent = max(last_percent, 15 + round((completed + within_entry) / total * 75))
                    await live_stream.report_stage(phase, message, last_percent)

                result = await recognize_requirement_file(request, settings, on_progress=file_progress)
                return AgUiActionResult(result, "文档或原型识别完成，请核对展开结果。")
            if "requirementMaterialMerge" in props:
                try:
                    request = RequirementMaterialMergeRequest.model_validate(props["requirementMaterialMerge"])
                except ValidationError:
                    raise ValueError("材料合并请求无效，请检查识别结果后重试。") from None
                await live_stream.report_stage("merging", "正在将材料整理为连贯的需求描述…", 15)

                async def retry_merge() -> None:
                    """把需求整理过程中的瞬态补试直接投影到原表单。"""
                    await live_stream.report_stage("retrying", "需求整理服务响应异常，正在重试…", 65)

                result = await merge_requirement_materials(request, settings, on_retry=retry_merge)
                return AgUiActionResult(result.model_dump(), "材料内容已整理并回填需求描述，可继续编辑。")
            try:
                request = ImageRecognitionRequest.model_validate(props.get(_STATE))
            except ValidationError:
                raise ValueError("请提交一张不超过 8 MB 的 PNG、JPG 或 WebP 图片。") from None

            async def retry() -> None:
                """只投影提示，不把上游错误、源文件名或原图放进事件。"""
                await live_stream.report_stage("retrying", "识别服务响应异常，正在缩小图片后重试…", 65)

            await live_stream.report_stage("recognizing", "正在识别截图中的页面和布局…", 15)
            evidence = await recognize_requirement_image(request, settings, on_retry=retry, on_progress=image_progress)
            return AgUiActionResult({"evidence": evidence.model_dump(by_alias=True)}, "截图识别完成，请核对结果。")

    return build_ag_ui_action_stream(
        payload=payload, event_name=_EVENT, state_key=_STATE, run_id_prefix=_EVENT,
        progress_operation=operation, error_message_prefix="材料操作失败", accept=accept,
        register_workspace_run=False,
    )

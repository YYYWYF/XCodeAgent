"""新应用先在隔离暂存区完成初始化，成功后才提交目标工作区。"""

from __future__ import annotations

import json
import hashlib
import logging
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any
from copy import deepcopy
from dataclasses import replace

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.application_lifecycle import ApplicationLifecycle
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config.schema import validate_application_configuration
from app.services.application_config.initial_administrators import validate_new_admins
from app.services.application_lifecycle import ensure_application_lifecycle, load_application_lifecycle
from app.services.managed_database_registration import ensure_managed_database_registration
from app.services.repository_branch import assert_remote_branch_available
from app.services.requirement_document_parser import MaterialFileRequest
from app.services.requirement_material_files import prepare_requirement_files, write_requirement_files
from app.services.requirement_materials import RequirementImageRecord, write_requirement_materials
from app.services.requirement_material_images import (
    PreparedRequirementImage, RequirementImageUpload, prepare_requirement_images, write_requirement_image,
)

_CREATION_LOCK = threading.Lock()
_LOGGER = logging.getLogger(__name__)


# 注册已返回成功但本地提交失败时保留暂存区，重试复用原身份和绑定。


def _assert_empty_target(target: Path) -> None:
    """只读校验目标是未占用的真实目录，不更改已有项目。"""

    if target.is_symlink():
        raise ValueError("新应用项目目录不能是符号链接。")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("新应用项目目录必须是不存在或为空的独立目录。")
    if not target.parent.is_dir():
        raise ValueError("项目创建位置的上级目录不存在。")


def _images_with_configuration(
    images: list[PreparedRequirementImage], configuration: dict[str, Any],
) -> list[PreparedRequirementImage]:
    """创建配置是权限开关的唯一事实，截图候选不能自行开启或填写限制规则。"""
    enabled = configuration.get("authorization", {}).get("enabled") is True
    material_ids = [image.material_id for image in images]
    if len(set(material_ids)) != len(material_ids):
        raise ValueError("相同内容的截图不能重复添加，请移除重复项。")
    result = []
    for image in images:
        recognition = deepcopy(image.evidence.recognition)
        authorization = recognition.get("authorization_requirements")
        if isinstance(authorization, dict):
            authorization.update(enabled=enabled, restrictedPages=[], restrictedOperations=[])
        configured = replace(image, evidence=image.evidence.model_copy(update={"recognition": recognition}))
        result.append(configured)
    return result


def initialize_application(
        workspace: str, *, application_id: str, application_name: str,
        configuration: dict[str, Any], thread_id: str,
        requirement_images: list[RequirementImageUpload] | None = None,
        requirement_files: list[MaterialFileRequest] | None = None,
) -> tuple[ApplicationLifecycle, dict[str, Any]]:
    """隔离应用配置、生命周期和数据库注册，全部就绪才原子提交元数据目录。"""

    validate_application_configuration(configuration)
    configuration = deepcopy(configuration)
    configuration["authorization"]["initialAdministratorSubjects"] = validate_new_admins(
        configuration["authorization"]["initialAdministratorSubjects"])
    if "managedDatabase" in configuration:
        raise ValueError("创建请求不能提供模拟数据库注册结果。")
    if configuration.get("appName") != application_name:
        raise ValueError("应用名称与创建配置不一致。")
    raw_target = Path(workspace).expanduser().absolute()
    if raw_target.is_symlink():
        raise ValueError("新应用项目目录不能是符号链接。")
    target = raw_target.resolve()
    with _CREATION_LOCK:
        existing = load_application_lifecycle(target)
        if existing is not None and existing.application.id == application_id:
            return existing, ApplicationConfigRepository(target).load()
        _assert_empty_target(target)
        # 提前验证全部材料，失败不能留下注册事务；原始字节不会写入 application.json。
        prepared_images = _images_with_configuration(
            prepare_requirement_images(requirement_images or []), configuration,
        )
        prepared_files = prepare_requirement_files(requirement_files or [])
        # 在注册数据库、创建暂存目录或占用目标前复检，客户端校验不能授权覆盖。
        repo_url = str(configuration.get("repoUrl") or "").strip()
        if repo_url:
            assert_remote_branch_available(repo_url, str(configuration.get("branchName") or ""))
        database = configuration.get("datasource", {}).get("db") or {}
        uses_managed_database = (
                configuration.get("datasource", {}).get("type") == "database"
                and database.get("useBuiltin") is True
        )
        # 固定事务目录让进程重启后仍能识别未知的远端注册，避免重新申请。
        key = hashlib.sha256(str(target).encode()).hexdigest()
        # 无模拟库创建不依赖远端注册，独立暂存以免被旧注册锁住，同时保留原注册证据。
        if not uses_managed_database:
            key += "-local"
        staging = Path(tempfile.gettempdir()) / f"devagentstudio-create-{key}"
        request_file = staging / "request.json"
        if request_file.exists():
            pending = json.loads(request_file.read_text(encoding="utf-8"))
            if pending["configuration"] != configuration:
                raise ValueError("该创建请求的数据库注册尚未收口，请保持原配置重试。")
            # 数据库重试沿用原应用身份，图片摘要仍绑定本次窗口要启用的规划线程。
            application_id = pending["applicationId"]
        else:
            staging.mkdir(mode=0o700, exist_ok=True)
            request_file.write_text(json.dumps({
                "configuration": configuration, "applicationId": application_id,
                "threadId": thread_id,
            }), encoding="utf-8")
        committed = False

        # 新增：只记录本次注册调用是否抛出异常。
        registration_call_failed = False

        def mark_registration_failure() -> None:
            """标记本次注册调用失败，供创建事务收尾清理暂存目录。"""

            nonlocal registration_call_failed
            registration_call_failed = True

        try:
            metadata = staging / WORKSPACE_ARTIFACT_DIR
            metadata.mkdir(exist_ok=True)
            repository = ApplicationConfigRepository(staging)
            if not (metadata / "application.json").exists():
                repository.save(configuration)
            state = ensure_application_lifecycle(
                staging, application_id=application_id,
                application_name=application_name,
            )
            if uses_managed_database:
                saved = ensure_managed_database_registration(
                    staging, on_registration_failure=mark_registration_failure,
                )
            else:
                saved = repository.load()
                # 暂存区可能位于另一磁盘；在目标同级准备完整副本后只提交一次 rename。
            with tempfile.TemporaryDirectory(prefix=".devagentstudio-create-", dir=target.parent) as local:
                prepared = Path(local) / WORKSPACE_ARTIFACT_DIR
                prepared.mkdir()
                for name in ("application.json", "application-lifecycle.json"):
                    (prepared / name).write_bytes((metadata / name).read_bytes())
                image_records = [
                    RequirementImageRecord(
                        **image.evidence.model_dump(by_alias=True),
                        materialId=image.material_id, name=image.source_name,
                        relativePath=image.relative_path, mediaType=image.media_type,
                        sha256=image.sha256, size=len(image.raw),
                    )
                    for image in prepared_images
                ]
                document_records = write_requirement_files(prepared, prepared_files)
                for image in prepared_images:
                    write_requirement_image(prepared, image)
                write_requirement_materials(prepared, thread_id, image_records, document_records)
                _assert_empty_target(target)
                created_target = not target.exists()
                if created_target:
                    target.mkdir()
                try:
                    prepared.rename(target / WORKSPACE_ARTIFACT_DIR)
                except BaseException:
                    if created_target:
                        target.rmdir()
                    raise
            committed = True
            return state, saved
        finally:
            if registration_call_failed:
                # 新增：注册调用失败后，只删除本次创建的暂存目录。
                try:
                    shutil.rmtree(staging)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    # 删除失败只记录日志，不覆盖原始注册异常。
                    _LOGGER.warning(
                        "清理注册失败的创建暂存目录失败，目录=%s，异常类型=%s",
                        staging, type(exc).__name__,
                    )
            else:
                # 未发生注册调用失败时，完全沿用原来的收尾规则。
                current_file = staging / WORKSPACE_ARTIFACT_DIR / "application.json"
                registration = json.loads(current_file.read_text(encoding="utf-8")).get("managedDatabase",
                                                                                        {}) if current_file.exists() else {}
                retain = not committed and registration.get("status") in {"REGISTERING", "UNKNOWN", "REGISTERED"}
                if not retain:
                    shutil.rmtree(staging, ignore_errors=True)

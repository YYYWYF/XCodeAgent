"""新应用先在隔离暂存区完成初始化，成功后才提交目标工作区。"""

from __future__ import annotations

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
from app.services.application_lifecycle import ensure_application_lifecycle, load_application_lifecycle
from app.services.repository_branch import assert_remote_branch_available
from app.services.requirement_document_parser import MaterialFileRequest
from app.services.requirement_material_files import prepare_requirement_files, write_requirement_files
from app.services.requirement_materials import RequirementImageRecord, write_requirement_materials
from app.services.requirement_material_images import (
    PreparedRequirementImage, RequirementImageUpload, prepare_requirement_images, write_requirement_image,
)

_CREATION_LOCK = threading.Lock()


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
    """创建配置是权限开关的唯一事实，截图候选不能自行启用或填写限制规则。"""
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
    """先准备应用配置和生命周期，再在目标同级原子提交元数据目录。"""

    validate_application_configuration(configuration)
    capabilities = (
        configuration["auth"]["enable"], configuration["authorization"]["enabled"],
        (configuration.get("runiu") or {}).get("enabled"),
        ((configuration.get("datasource") or {}).get("db") or {}).get("useBuiltin"),
    )
    if "managedDatabase" in configuration or any(capabilities):
        raise ValueError("模拟数据库、登录、孺牛和权限控制请在技术配置中提交。")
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
        # 材料必须在占用目标前全部通过校验。
        prepared_images = _images_with_configuration(
            prepare_requirement_images(requirement_images or []), configuration,
        )
        prepared_files = prepare_requirement_files(requirement_files or [])
        if (prepared_images or prepared_files) and not thread_id.strip():
            raise ValueError("保存需求材料必须提供当前规划线程。")
        # 在创建暂存目录或占用目标前复检，客户端校验不能授权覆盖。
        repo_url = str(configuration.get("repoUrl") or "").strip()
        if repo_url:
            assert_remote_branch_available(repo_url, str(configuration.get("branchName") or ""))
        with tempfile.TemporaryDirectory(prefix=".devagentstudio-create-", dir=target.parent) as local:
            staging = Path(local)
            metadata = staging / WORKSPACE_ARTIFACT_DIR
            metadata.mkdir()
            repository = ApplicationConfigRepository(staging)
            repository.save(configuration)
            saved = repository.load()
            state = ensure_application_lifecycle(staging, application_id=application_id, application_name=application_name)
            image_records = [
                RequirementImageRecord(
                    **image.evidence.model_dump(by_alias=True),
                    materialId=image.material_id, name=image.source_name,
                    relativePath=image.relative_path, mediaType=image.media_type,
                    sha256=image.sha256, size=len(image.raw),
                )
                for image in prepared_images
            ]
            document_records = write_requirement_files(metadata, prepared_files)
            for image in prepared_images:
                write_requirement_image(metadata, image)
            write_requirement_materials(metadata, thread_id, image_records, document_records)
            _assert_empty_target(target)
            created_target = not target.exists()
            if created_target:
                target.mkdir()
            try:
                metadata.rename(target / WORKSPACE_ARTIFACT_DIR)
            except BaseException:
                if created_target:
                    target.rmdir()
                raise
        return load_application_lifecycle(target) or state, saved

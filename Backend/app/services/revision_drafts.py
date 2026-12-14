"""工作台结构化修订草稿的创建、确认和放弃协调服务。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from app.domain.application_revision import (
    RevisionArtifactReference,
    RevisionDraftMetadata,
)
from app.services.artifact_invalidation import canonical_sha256
from app.workspace.revision_draft_documents import (
    discard_revision_draft,
    load_revision_draft,
    write_revision_draft,
)


ArtifactPreparer = Callable[[dict[str, Any]], dict[str, Any]]
ArtifactValidator = Callable[[dict[str, Any]], None]
EMPTY_CANONICAL_SHA256 = hashlib.sha256(b"").hexdigest()


def create_revision_draft(
    workspace: str | Path,
    *,
    change_id: str,
    artifact_key: str,
    kind: str,
    target_id: str,
    canonical_json_path: str | Path,
    artifact: dict[str, Any],
    markdown: str | None = None,
    based_on_paths: dict[str, str | Path],
) -> RevisionDraftMetadata:
    """基于当前 canonical 与直接上游哈希创建唯一当前草稿。"""

    metadata = RevisionDraftMetadata(
        changeId=change_id,
        artifactKey=artifact_key,
        kind=kind,
        targetId=target_id,
        baseCanonicalSha256=_canonical_or_empty_sha256(canonical_json_path),
        basedOnCanonical=[
            RevisionArtifactReference(
                artifactKey=upstream_key,
                sha256=canonical_sha256(upstream_path),
            )
            for upstream_key, upstream_path in sorted(based_on_paths.items())
        ],
        generatedAt=datetime.now(UTC),
    )
    draft_artifact = {
        **artifact,
        "confirmation_status": "pending_user_confirmation",
        "basedOn": [
            reference.model_dump(mode="json", by_alias=True)
            for reference in metadata.based_on_canonical
        ],
    }
    write_revision_draft(
        workspace,
        metadata=metadata,
        artifact=draft_artifact, markdown=markdown,
    )
    return metadata


def confirm_revision_draft(
    workspace: str | Path,
    *,
    change_id: str,
    artifact_key: str,
    canonical_json_path: str | Path,
    based_on_paths: dict[str, str | Path],
    prepare_artifact: ArtifactPreparer,
    validate_artifact: ArtifactValidator,
) -> dict[str, Any]:
    """校验原有基线和上游约束，确认当前结构化草稿并原子提交。"""

    metadata, artifact = load_revision_draft(
        workspace,
        change_id=change_id,
        artifact_key=artifact_key,
    )
    if _canonical_or_empty_sha256(canonical_json_path) != metadata.base_canonical_sha256:
        raise ValueError("当前 canonical 已变化，请重新生成 revision 草稿。")
    expected_upstream = {
        reference.artifact_key: reference.sha256
        for reference in metadata.based_on_canonical
    }
    actual_upstream = {
        upstream_key: canonical_sha256(upstream_path)
        for upstream_key, upstream_path in based_on_paths.items()
    }
    if expected_upstream != actual_upstream:
        raise ValueError("草稿直接上游已变化，请重新生成 revision 草稿。")
    prepared = prepare_artifact(dict(artifact))
    confirmed = {
        **prepared,
        "confirmation_status": "confirmed",
        "basedOn": [
            {"artifactKey": key, "sha256": value}
            for key, value in sorted(actual_upstream.items())
        ],
    }
    validate_artifact(confirmed)
    json_path = Path(canonical_json_path)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    if artifact_key == "technical-plan":
        from app.workspace.technical_plan_documents import persist_technical
        from app.workspace.revision_draft_documents import revision_draft_directory
        from app.workspace.technical_plan_documents import read_technical
        source = read_technical(revision_draft_directory(
            workspace, change_id=change_id, artifact_key=artifact_key) / "artifact.json")
        if source.plan != artifact:
            raise ValueError("技术规划修订原稿已更新，请重新审阅。")
        persist_technical(json_path, confirmed, text=source.text)
    else:
        temporary_name = _temporary_text(
            json_path, json.dumps(confirmed, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        )
        try:
            os.replace(temporary_name, json_path)
        finally:
            Path(temporary_name).unlink(missing_ok=True)
    discard_revision_draft(
        workspace,
        change_id=change_id,
        artifact_key=artifact_key,
    )
    return {
        "artifactKey": artifact_key,
        "confirmationStatus": "confirmed",
        "canonicalSha256": canonical_sha256(canonical_json_path),
        "artifact": confirmed,
    }


def discard_current_revision_draft(
    workspace: str | Path,
    *,
    change_id: str,
    artifact_key: str,
) -> None:
    """放弃当前未确认草稿，不读取或改写 canonical。"""

    discard_revision_draft(
        workspace,
        change_id=change_id,
        artifact_key=artifact_key,
    )


def _temporary_text(path: Path, value: str) -> str:
    """在目标目录创建已 fsync 的临时正文文件并返回路径。"""

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    return temporary_name


def _canonical_or_empty_sha256(path: str | Path) -> str:
    """以空正文哈希表示尚不存在的 canonical，支持新增正式 endpoint 的首次确认。"""

    candidate = Path(path)
    if candidate.name == "technical-plan.json" and candidate.with_suffix(".md").is_file():
        from app.workspace.technical_plan_documents import read_technical
        read_technical(candidate)
    return canonical_sha256(candidate) if candidate.is_file() else EMPTY_CANONICAL_SHA256

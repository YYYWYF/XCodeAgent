"""隔离保存技术生成的已验证片段和待修复原稿，不授予正式产物或工作流推进权限。"""

from pathlib import Path
import json
import logging
import os
import re
import tempfile
from threading import RLock
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.workspace.content_artifacts import put_artifact, read_artifact


_LOCK = RLock()
_LOG = logging.getLogger("uvicorn.error")


class TechnicalPlanFragmentStore:
    """一个工作区只保留当前输入的片段目录，正文复用已有内容寻址存储。"""

    def __init__(self, workspace: str | Path):
        """把候选存储固定在受管运行目录，禁止符号链接越界。"""

        self.workspace = Path(workspace).expanduser().resolve()
        self.directory = self.workspace / WORKSPACE_ARTIFACT_DIR / "runtime"
        self.path = self.directory / "technical-plan-generation.json"
        for path in (self.directory.parent, self.directory, self.path):
            if path.is_symlink():
                raise ValueError("技术规划片段目录不能使用符号链接。")

    def _read(self) -> dict[str, Any] | None:
        """严格读取唯一当前目录，不扫描历史文件或猜测损坏格式。"""

        if not self.path.exists():
            return None
        if self.path.is_symlink():
            raise ValueError("技术规划片段文件不能使用符号链接。")
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or set(value) != {"inputSha256", "completed", "pending"}
                or not isinstance(value["pending"], dict)
                or not isinstance(value["inputSha256"], str)
                or re.fullmatch(r"[0-9a-f]{64}", value["inputSha256"]) is None
                or not isinstance(value["completed"], dict)
                or any(not isinstance(key, str) or not isinstance(ref, dict) for key, ref in value["completed"].items())):
            raise ValueError("技术规划片段目录不符合当前合同。")
        return value

    def _sync_directory(self) -> None:
        """同步目录条目，避免成功回执先于原子替换真正持久化。"""

        if os.name != "nt":
            descriptor = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _rejected_copy(self, draft: dict | None = None) -> None:
        """整稿和最终校验的待修原文提供只读用途的副本，恢复只读取原有内容引用。"""
        from app.workspace.prd_documents import _replace
        from app.workspace.technical_plan_documents import _validate_paths

        path = self.directory.parent / "drafts" / "plans" / "technical-plan.rejected.md"
        try:
            # 复用正式技术文档的逐级路径检查及关闭句柄后原子替换，保留原始行尾。
            _validate_paths(path)
            if draft is not None and draft["key"] in {"whole", "final"}:
                _replace(path, draft["original"].encode("utf-8"))
            else:
                path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            # Windows 文件被占用等副本故障不能破坏已成功持久化的续修依据。
            _LOG.warning("技术规划失败原稿副本同步失败：%s", exc)

    def _write(self, value: dict) -> None:
        """完整写入临时文件、同步字节并原子替换当前片段目录。"""

        self.directory.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".technical-plan-generation-", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            self._sync_directory()
        finally:
            Path(name).unlink(missing_ok=True)

    def load(self, input_sha256: str, *, pending: dict | None = None) -> dict[str, dict]:
        """仅复用完全相同的当前输入，变化时原子替换目录并清空旧引用。"""

        if re.fullmatch(r"[0-9a-f]{64}", input_sha256) is None:
            raise ValueError("技术规划片段输入摘要无效。")
        with _LOCK:
            value = self._read()
            if pending is not None:
                pending.clear()
            if value is None or value["inputSha256"] != input_sha256:
                self._write({"inputSha256": input_sha256, "completed": {}, "pending": {}})
                if value and value["pending"]:
                    self._rejected_copy()
                return {}
            if pending is not None and value["pending"]:
                draft = read_artifact(self.workspace, value["pending"])
                if (not isinstance(draft, dict) or set(draft) != {"key", "original", "text"}
                        or not all(isinstance(item, str) for item in draft.values())):
                    raise ValueError("技术规划待修复原稿损坏。")
                pending.update(draft)
            result = {key: read_artifact(self.workspace, reference) for key, reference in value["completed"].items()}
            if any(not isinstance(fragment, dict) for fragment in result.values()):
                raise ValueError("技术规划片段必须是完整对象。")
            return result

    def retain(self, input_sha256: str, draft: dict) -> None:
        """先保存可靠的待修引用，再同步可查看的失败原文。"""
        with _LOCK:
            current = self._read()
            if current is None or current["inputSha256"] != input_sha256:
                raise ValueError("技术规划生成输入已改变，拒绝写入迟到修复稿。")
            current["pending"] = put_artifact(self.workspace, draft)
            self._write(current)
            self._rejected_copy(draft)

    def save(self, input_sha256: str, key: str, fragment: dict) -> None:
        """先发布已验证正文，再持久化引用；下一次模型调用必须等待本次保存完成。"""

        with _LOCK:
            current = self._read()
            if current is None or current["inputSha256"] != input_sha256:
                raise ValueError("技术规划生成输入已改变，拒绝写入迟到片段。")
            reference = put_artifact(self.workspace, fragment)
            current["completed"][key] = reference
            consumed = bool(current["pending"]) and read_artifact(self.workspace, current["pending"])["key"] == key
            if consumed:
                current["pending"] = {}
            self._write(current)
            if consumed and key in {"whole", "final"}:
                self._rejected_copy()

    def clear(self, input_sha256: str) -> None:
        """正式提交成功后只清理对应输入的当前目录，不删除已引用的不可变正文。"""

        if not input_sha256:
            return
        with _LOCK:
            current = self._read()
            if current is not None and current["inputSha256"] == input_sha256:
                self.path.unlink()
                self._sync_directory()
                self._rejected_copy()

    def replace(self, input_sha256: str, fragments: dict[str, dict]) -> None:
        """原子发布目录修复及依赖失效，进程退出后不能读到混合版本。"""

        with _LOCK:
            current = self._read()
            if current is None or current["inputSha256"] != input_sha256:
                raise ValueError("技术规划生成输入已改变，拒绝写入迟到片段。")
            references = {key: put_artifact(self.workspace, fragment) for key, fragment in fragments.items()}
            # 联合回复保存和替换目录是两个步骤。只有目录真正更新才清掉第二侧的待修原稿。
            if any(":joint:" in key and key not in references for key in current["completed"]):
                current["pending"] = {}
            self._write({**current, "completed": references})

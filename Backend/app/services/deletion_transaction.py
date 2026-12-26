"""删除前持久化原始文件，按已确认的结果复核，生命周期回执是提交点。"""

import hashlib
import json
import re
import stat
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import portalocker

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_lifecycle import (
    _application_lifecycle_lock, _read_application_lifecycle, application_lifecycle_path,
)
from app.services.development_deletion import CleanupPlan, checked_path
from app.services.template_reconcile.executor_v3 import WorkingCopyStoreV3
from app.services.template_reconcile.transaction_v4 import _atomic_replace
from app.utils.atomic_json import atomic_write_json

_RUNTIME = Path(WORKSPACE_ARTIFACT_DIR) / "runtime"
_JOURNAL = _RUNTIME / "development-deletion"
_ROOTS = (Path("frontend/src/pages"), Path("frontend/src/apis"), Path("backend/src/main/java"),
          Path("backend/src/main/resources"), Path(WORKSPACE_ARTIFACT_DIR) / "ui-design/pages")


def _target(root: Path, name: str) -> Path:
    """恢复清单也只能触碰允许的业务目录内部和路由文件。"""
    from app.services.page_deletion import ROUTES_FILE_RELATIVE

    relative = Path(name)
    if (relative != ROUTES_FILE_RELATIVE and not any(parent in relative.parents for parent in _ROOTS)
            or relative.is_absolute() or relative.drive or relative.as_posix() != name):
        raise ValueError(f"删除清单路径无效：{name}")
    return checked_path(root, root / relative)


def _digest(data: bytes | None) -> str | None:
    """明确区分删除与写入空文件。"""
    return None if data is None else hashlib.sha256(data).hexdigest()


def _current(target: Path) -> str | None:
    """只按原始字节判断文件是否仍是本次事务处理的版本。"""
    return _digest(target.read_bytes()) if target.exists() else None


def _discard(journal: Path) -> None:
    """清除已经结束的本次备份，遇到未知文件不递归删除。"""
    (journal / "manifest.json").unlink(missing_ok=True)
    for path in journal.iterdir():
        if path.is_file() and not path.is_symlink() and re.fullmatch(
                r"\d+|\.\d+\.v4\.\w+|\.manifest\.json\.\w+\.tmp", path.name):
            path.unlink()
    journal.rmdir()


def _committed(root: Path, record: dict) -> bool:
    """进度整体原子提交后即使进程退出也不能回滚已经成功的清理。"""
    state = _read_application_lifecycle(application_lifecycle_path(root))
    if not state or not record["run"]:
        return False
    artifacts = state.development_artifacts
    for contract, key in record["targets"]:
        progress = artifacts.endpoints.get(contract, {}).get(key) if contract else artifacts.pages.get(key)
        receipt = progress.deletion_receipt if progress else None
        if not receipt or receipt.status != "completed" or progress.last_completed_run_id != record["run"]:
            return False
    return bool(record["targets"])


def _recover(root: Path, journal: Path) -> None:
    """先核对全部目标和备份，外部编辑发生时保留现场，不能覆盖用户新内容。"""
    manifest = checked_path(root, journal / "manifest.json")
    if not journal.exists():
        return
    if manifest.exists():
        record = json.loads(manifest.read_bytes())
        if not _committed(root, record):
            restore = []
            for index, entry in enumerate(record["files"]):
                path = _target(root, entry["path"])
                original = checked_path(root, journal / str(index)).read_bytes()
                current = _current(path)
                if _digest(original) != entry["before"] or current not in (entry["before"], entry["after"]):
                    raise ValueError(f"删除恢复冲突，已保留备份，请核对 {entry['path']}")
                if current != entry["before"]:
                    restore.append((path, original, entry))
            for name in record["directories"]:
                _target(root, name).mkdir(exist_ok=True, parents=True)
            for path, data, entry in restore:
                if _current(path) != entry["after"]:
                    raise ValueError(f"恢复期间文件已变化：{path.name}")
                _atomic_replace(path, data, mode=entry["mode"])
    _discard(journal)


@contextmanager
def deletion_lock(workspace: str | Path):
    """工作区接入和删除串行处理，先恢复上次未提交的写入。"""
    root = Path(workspace).resolve()
    journal = checked_path(root, root / _JOURNAL)
    lock = checked_path(root, root / _RUNTIME / "development-deletion.lock")
    lock.parent.mkdir(exist_ok=True, parents=True)
    with portalocker.Lock(str(lock), mode="a", timeout=5), _application_lifecycle_lock(application_lifecycle_path(root)):
        _recover(root, journal)
        yield root


def recover_deletion(workspace: str | Path) -> None:
    """只在存在未收尾的删除时进入恢复流程，常规打开不产生文件。"""
    if (Path(workspace) / _JOURNAL).exists():
        with deletion_lock(workspace):
            pass


@contextmanager
def apply_deletion(root: Path, plan: CleanupPlan, *, run_id: str = "",
                   on_verify: Callable[[], None] | None = None):
    """调用方持有删除锁。写入、文件复查和完成登记中任一步失败均按原清单恢复。"""
    if plan.referenced_by:
        raise ValueError("仍有外部引用，请处理后重新确认删除。")
    store = WorkingCopyStoreV3(root)
    directories = []
    for name in plan.directories:
        folder = _target(root, name)
        for path in (folder, *folder.rglob("*")):
            relative = path.relative_to(root).as_posix()
            _target(root, relative)
            if path.is_dir():
                directories.append(relative)
            elif path.is_file():
                store.entry(relative).working = None
            else:
                raise ValueError(f"删除范围内有特殊文件：{relative}")
    for path, content in plan.edits.items():
        name = path.relative_to(root).as_posix()
        _target(root, name)
        store.entry(name).working = None if content is None else content.encode("utf-8")
    files = store.changed()
    if ({e.path: _digest(e.original) for e in files} != plan.originals
            or sorted(directories) != plan.folders):
        raise ValueError("删除范围已变化，请刷新并重新确认。")
    journal = root / _JOURNAL
    journal.mkdir(mode=0o700)
    try:
        records = []
        for index, entry in enumerate(files):
            path = _target(root, entry.path)
            mode = stat.S_IMODE(path.stat().st_mode)
            _atomic_replace(journal / str(index), entry.original, mode=0o600)
            records.append({"path": entry.path, "before": _digest(entry.original),
                            "after": _digest(entry.working), "mode": mode})
        atomic_write_json(journal / "manifest.json", {"run": run_id, "targets": plan.targets,
                          "directories": directories, "files": records})
        for entry, info in zip(files, records, strict=True):
            path = _target(root, entry.path)
            if _current(path) != info["before"]:
                raise ValueError(f"删除期间文件已变化：{entry.path}")
            if entry.working is None:
                path.unlink()
            else:
                _atomic_replace(path, entry.working, mode=info["mode"])
        # 只移除清单里的空目录；确认后新增的文件会令 rmdir 失败并触发恢复。
        for name in sorted(directories, key=lambda name: len(Path(name).parts), reverse=True):
            _target(root, name).rmdir()
        if on_verify:
            on_verify()
        for info in records:
            if _current(_target(root, info["path"])) != info["after"]:
                raise ValueError(f"删除复查未通过：{info['path']}")
        if any(_target(root, name).exists() for name in directories):
            raise ValueError("删除目录复查未通过。")
        yield
    except Exception:
        _recover(root, journal)
        raise
    _discard(journal)

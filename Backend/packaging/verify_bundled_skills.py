from __future__ import annotations

import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.builtin_skills import validate_required_builtin_skills  # noqa: E402
from app.services.page_templates import (  # noqa: E402
    SOURCE_PAGE_TEMPLATES_DIR,
    validate_page_templates,
)

EXCLUDED_PACKAGE_PREFIXES = (
    "anthropic",
    "langchain_anthropic",
    "langchain-anthropic",
)
EXCLUDED_MODULE_ROOTS = frozenset({"anthropic", "langchain_anthropic"})


def _is_excluded_artifact_name(name: str) -> bool:
    """判断文件名或目录名是否命中禁打包的 Anthropic 相关组件。"""

    lowered = name.lower()
    for prefix in EXCLUDED_PACKAGE_PREFIXES:
        if lowered == prefix or lowered.startswith((f"{prefix}-", f"{prefix}.")):
            return True
    return False


def _find_excluded_pyz_modules(bundle_root: Path) -> list[str]:
    """检查冻结可执行文件的 PYZ 归档中是否混入被排除的顶层模块。"""

    executables = [
        candidate
        for candidate in (
            bundle_root / "devagentstudio-backend",
            bundle_root / "devagentstudio-backend.exe",
        )
        if candidate.is_file()
    ]
    if not executables:
        return []
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError:
        return []

    matches: list[str] = []
    for executable in executables:
        archive = CArchiveReader(str(executable))
        for entry_name in archive.toc:
            if not entry_name.lower().endswith(".pyz"):
                continue
            pyz = archive.open_embedded_archive(entry_name)
            for module_name in pyz.toc:
                root_name = module_name.split(".", 1)[0].lower()
                if root_name in EXCLUDED_MODULE_ROOTS:
                    matches.append(f"{executable.name}:{entry_name}:{module_name}")
    return sorted(matches)


def validate_excluded_packages(bundle_root: Path) -> None:
    """校验打包目录及冻结 PYZ 中不存在 anthropic 或 langchain-anthropic 残留。"""

    disk_hits = sorted(
        str(path.relative_to(bundle_root))
        for path in bundle_root.rglob("*")
        if _is_excluded_artifact_name(path.name)
    )
    pyz_hits = _find_excluded_pyz_modules(bundle_root)
    if disk_hits or pyz_hits:
        samples = (disk_hits + pyz_hits)[:10]
        raise RuntimeError(
            "打包产物包含已排除的 Anthropic 依赖：" + ", ".join(samples)
        )


def resolve_bundled_skills_root(bundle_root: Path) -> Path:
    """定位 PyInstaller 包中随附的内置技能目录。"""

    candidates = [
        bundle_root / "_internal" / "app" / "builtin_skills",
        bundle_root / "app" / "builtin_skills",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def template_files(root: Path) -> dict[Path, bytes]:
    """读取模板清单和 TSX 源码，以便比对源码与冻结资源。"""

    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.name in {"manifest.json", "index.tsx"}
    }


def main() -> None:
    """在暂存后端前校验内置技能和页面模板资源完整一致。"""

    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify_bundled_skills.py <pyinstaller-bundle-root>")

    bundle_root = Path(sys.argv[1]).expanduser().resolve()
    skills_root = resolve_bundled_skills_root(bundle_root)
    templates_root = bundle_root / "_internal" / "app" / "page_templates"
    try:
        validate_required_builtin_skills(skills_root)
        validate_page_templates(SOURCE_PAGE_TEMPLATES_DIR)
        validate_page_templates(templates_root)
        if template_files(SOURCE_PAGE_TEMPLATES_DIR) != template_files(templates_root):
            raise RuntimeError("打包页面模板与前端源码不一致。")
        validate_excluded_packages(bundle_root)
    except (OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Bundled built-in skills verified at {skills_root}")
    print(f"Bundled page templates verified at {templates_root}")
    print(f"Excluded Anthropic packages verified absent at {bundle_root}")


if __name__ == "__main__":
    main()

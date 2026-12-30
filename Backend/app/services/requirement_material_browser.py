"""只读浏览工作区真实需求材料，复用有界文件读取与静态格式解析。"""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.application_lifecycle import ApplicationLifecycle
from app.protocols.workflow.run_control import workflow_run_registry
from app.services.requirement_document_archive import MAX_ARCHIVE_ENTRIES, _is_os_metadata_entry, safe_virtual_path
from app.services.requirement_document_formats import _decode_html, parse_document, parse_html, render_docx_markdown
from app.services.requirement_document_parser import MAX_MATERIAL_FILE_BYTES, _media_type
from app.services.requirement_html_bundle import _decode_text_asset, build_inlined_html_bundle
from app.services.requirement_material_images import (
    _StoredImage, _directory_identities, _safe_read, read_requirement_image,
)
from app.services.requirement_materials import (
    RequirementDocumentRecord, RequirementImageRecord, read_requirement_material_manifest,
)


def _workspace_root(workspace: str, application_id: str) -> Path:
    """核对绝对工作区及正式应用身份，不创建状态或读取聊天与历史线程。"""
    root = Path(workspace).expanduser()
    if not root.is_absolute() or any(part == ".." for part in root.parts):
        raise ValueError("读取需求材料需要有效的应用工作区。")
    try:
        # resolve 前检查整条目录链，不能把链接工作区悄悄规范化为其它应用。
        _directory_identities(tuple(reversed((root, *root.parents))))
        root = root.resolve(strict=True)
        if workflow_run_registry.is_workspace_deleting(str(root)):
            raise ValueError("应用正在删除，无法读取需求材料。")
        metadata = root / WORKSPACE_ARTIFACT_DIR
        raw = _safe_read(
            metadata / "application-lifecycle.json", lambda: (root, metadata), 16 * 1024 * 1024,
        )
        lifecycle = ApplicationLifecycle.model_validate_json(raw)
        if lifecycle.application.id != application_id:
            raise ValueError("需求材料与当前应用身份不匹配。")
        return root
    except FileNotFoundError:
        raise ValueError("应用工作区或正式应用身份不存在。") from None
    except (OSError, ValidationError):
        raise ValueError("无法验证需求材料所属应用，请检查工作区后重试。") from None


def _document_path(root: Path, record: RequirementDocumentRecord) -> tuple[Path, tuple[Path, ...]]:
    """只接受当前清单的材料路径，逐段拒绝穿越、Windows 特殊路径及链接目录。"""
    try:
        source_path = safe_virtual_path(record.name)
        parts = record.relative_path.split("/")
        if parts[:2] != ["inputs", "materials"] or len(parts) < 4:
            raise ValueError("材料路径不属于当前材料目录。")
        batch_id = parts[2]
        if len(batch_id) != 64 or any(char not in "0123456789abcdef" for char in batch_id):
            raise ValueError("材料批次路径无效。")
        if record.relative_path != f"inputs/materials/{batch_id}/{source_path}":
            raise ValueError("材料名称与保存路径不一致。")
        virtual = PurePosixPath(record.relative_path)
        suffix = virtual.suffix.lower()
        expected_media = {".md": "text/markdown", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                          ".html": "text/html"}
        if suffix not in expected_media or record.media_type != expected_media[suffix] or (
            (record.kind == "html") != (suffix == ".html")
        ):
            raise ValueError("材料格式与清单不一致。")
        metadata = root / WORKSPACE_ARTIFACT_DIR
        target = metadata.joinpath(*virtual.parts)
        directories = (root, metadata, *(metadata.joinpath(*virtual.parts[:index]) for index in range(1, len(virtual.parts))))
        _directory_identities(directories)
        target.resolve(strict=False).relative_to((metadata / "inputs" / "materials").resolve(strict=True))
        return target, directories
    except FileNotFoundError:
        raise
    except (OSError, ValueError):
        raise ValueError("材料保存路径无效或不安全。") from None


def _metadata(record: RequirementDocumentRecord | RequirementImageRecord) -> dict[str, Any]:
    """返回真实清单中的展示元数据，不附送原图或文档正文。"""
    return {
        "materialId": record.material_id, "name": record.name,
        "kind": record.kind if isinstance(record, RequirementDocumentRecord) else "image",
        "relativePath": record.relative_path, "mediaType": record.media_type, "size": record.size,
    }


class _StaticHtmlPreview(HTMLParser):
    """用静态标签白名单保留布局，剔除脚本、事件、导航和所有资源地址。"""

    _TAGS = set("html head body title style div span main section article aside header footer nav p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table thead tbody tfoot tr th td caption colgroup col br hr pre code blockquote strong em b i u s small mark img figure figcaption a button input label select option textarea details summary".split())
    _VOID = {"br", "hr", "col", "img", "input"}
    _VISIBLE_VOID_OR_CONTROL = {"img", "input", "select", "textarea", "button", "hr"}
    _ATTRS = {"id", "class", "style", "title", "width", "height", "colspan", "rowspan", "alt", "aria-label", "role", "type", "value", "placeholder"}

    def __init__(self) -> None:
        """初始化输出缓冲、脚本原始文本标记与正文可见性判定，不加载外部解析器。"""
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.in_script = False
        self.in_style = False
        self.in_head = False
        self.in_title = False
        self.has_visible_content = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """只输出静态标签与展示属性，所有表单控件保持禁用。"""
        if tag == "script":
            self.in_script = True
        if tag == "head":
            self.in_head = True
        if tag == "title":
            self.in_title = True
        if tag not in self._TAGS or self.in_script:
            return
        if not self.in_head and tag in self._VISIBLE_VOID_OR_CONTROL:
            self.has_visible_content = True
        values = "".join(f' {key}="{escape(value, quote=True)}"' for key, value in attrs
                         if key in self._ATTRS and value is not None)
        if tag in {"button", "input", "select", "textarea"}:
            values += ' disabled="disabled"'
        self.parts.append(f"<{tag}{values}>")
        self.in_style = tag == "style"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """自闭合标签复用白名单，不让原始自闭合脚本残留执行语义。"""
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        """只关闭已允许标签，脚本内容始终不进入预览正文。"""
        if tag == "script":
            self.in_script = False
            return
        if tag == "head":
            self.in_head = False
        if tag == "title":
            self.in_title = False
        if tag in self._TAGS and tag not in self._VOID and not self.in_script:
            self.parts.append(f"</{tag}>")
        if tag == "style":
            self.in_style = False

    def handle_data(self, data: str) -> None:
        """正文转义为文本，样式仅保留静态声明并由 iframe CSP 阻断外部地址。"""
        if not self.in_script:
            if not self.in_style and not self.in_head and not self.in_title and data.strip():
                self.has_visible_content = True
            self.parts.append(data if self.in_style else escape(data, quote=False))


def _static_html_preview(content: str) -> tuple[str, bool]:
    """返回白名单静态 HTML 及其是否含可见正文；空壳脚本渲染页不再展示纯空白画布。"""
    parser = _StaticHtmlPreview()
    parser.feed(content)
    parser.close()
    return "".join(parser.parts), parser.has_visible_content


def _read_batch_resource(root: Path, batch_id: str, virtual_path: str, max_bytes: int) -> bytes | None:
    """在当前材料同一 batch 目录内安全读取随包静态资源；缺失返回 None，链接或篡改明确报错。"""
    if max_bytes <= 0:
        return None
    try:
        clean_path = safe_virtual_path(virtual_path)
    except ValueError:
        return None
    virtual = PurePosixPath("inputs", "materials", batch_id, *PurePosixPath(clean_path).parts)
    metadata = root / WORKSPACE_ARTIFACT_DIR
    batch_root = metadata / "inputs" / "materials" / batch_id
    target = metadata.joinpath(*virtual.parts)
    directories = (root, metadata, *(metadata.joinpath(*virtual.parts[:index]) for index in range(1, len(virtual.parts))))
    try:
        _directory_identities(directories)
        target.resolve(strict=False).relative_to(batch_root.resolve(strict=True))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError("随包静态资源路径无效或不安全。") from None
    try:
        return _safe_read(target, lambda: directories, min(max_bytes, MAX_MATERIAL_FILE_BYTES))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        if "过大" in str(exc):
            return None
        raise


_BITMAP_ASSET_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
_MAX_ASSET_IMAGE_BYTES = 8 * 1024 * 1024


def _list_batch_files(root: Path, batch_id: str) -> list[dict[str, Any]] | None:
    """安全遍历当前 HTML 材料同 batch 目录内的真实文件列表；单文件 HTML 返回 None，多文件工程返回排序清单。"""
    metadata = root / WORKSPACE_ARTIFACT_DIR
    batch_root = metadata / "inputs" / "materials" / batch_id
    base_dirs = (root, metadata, metadata / "inputs", metadata / "inputs" / "materials", batch_root)
    try:
        _directory_identities(base_dirs)
        resolved_batch = batch_root.resolve(strict=True)
    except (FileNotFoundError, OSError, ValueError):
        return None

    files: list[dict[str, Any]] = []
    stack: list[tuple[Path, tuple[Path, ...]]] = [(batch_root, base_dirs)]
    while stack:
        current, current_dirs = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                child = Path(entry.path)
                if entry.is_symlink():
                    raise ValueError("材料工程目录包含不安全的符号链接。")
                st = os.lstat(child)
                reparse = bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
                if reparse:
                    raise ValueError("材料工程目录包含不安全的重解析点。")
                if stat.S_ISDIR(st.st_mode):
                    next_dirs = (*current_dirs, child)
                    _directory_identities(next_dirs)
                    stack.append((child, next_dirs))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if os.name != "nt" and st.st_nlink > 1:
                    raise ValueError("材料工程目录包含不安全的硬链接文件。")
                child.resolve(strict=False).relative_to(resolved_batch)
                rel = child.relative_to(batch_root).as_posix()
                if _is_os_metadata_entry(rel):
                    continue
                clean_rel = safe_virtual_path(rel)
                files.append({
                    "path": clean_rel,
                    "size": st.st_size,
                    "mediaType": _media_type(clean_rel),
                })
                if len(files) >= MAX_ARCHIVE_ENTRIES:
                    break
        if len(files) >= MAX_ARCHIVE_ENTRIES:
            break
    if len(files) <= 1:
        return None
    files.sort(key=lambda item: item["path"].casefold())
    return files


def _read_batch_asset_view(root: Path, record: RequirementDocumentRecord, asset_path: str) -> dict[str, Any]:
    """在当前 HTML 工程的隔离 batch 目录内安全读取指定源码或图片文件用于只读展示。"""
    if record.kind != "html":
        raise ValueError("仅 HTML 工程材料支持按目录浏览工程文件。")
    # 先复核主清单材料自身路径与目录链合法性，防止借用受损材料身份访问磁盘。
    _document_path(root, record)
    clean_path = safe_virtual_path(asset_path)
    batch_id = record.relative_path.split("/")[2]
    raw = _read_batch_resource(root, batch_id, clean_path, MAX_MATERIAL_FILE_BYTES)
    if raw is None:
        raise FileNotFoundError("指定的工程文件不存在或超出读取大小上限。")
    mime = _media_type(clean_path)
    suffix = PurePosixPath(clean_path).suffix.lower()
    image_mime = _BITMAP_ASSET_MIMES.get(suffix)
    if image_mime and len(raw) <= _MAX_ASSET_IMAGE_BYTES:
        return {
            "path": clean_path,
            "size": len(raw),
            "mediaType": image_mime,
            "dataUrl": f"data:{image_mime};base64,{base64.b64encode(raw).decode('ascii')}",
        }
    text = _decode_text_asset(raw)
    if text is not None:
        return {
            "path": clean_path,
            "size": len(raw),
            "mediaType": mime,
            "content": text,
        }
    return {
        "path": clean_path,
        "size": len(raw),
        "mediaType": mime,
        "binary": True,
    }


def _read_document(root: Path, record: RequirementDocumentRecord) -> dict[str, Any]:
    """复核原始字节摘要并沿当前解析器提取文本；HTML 同包静态资源仅在隔离 batch 目录内安全内联供预览。"""
    target, directories = _document_path(root, record)
    raw = _safe_read(target, lambda: directories, MAX_MATERIAL_FILE_BYTES)
    if len(raw) != record.size or hashlib.sha256(raw).hexdigest() != record.sha256:
        raise ValueError("材料原文件与清单摘要不一致。")
    identity = hashlib.sha256(record.name.encode("utf-8") + b"\0" + raw).hexdigest()
    if identity != record.material_id:
        raise ValueError("材料原文件与清单身份不一致。")
    parsed = parse_html(record.name, raw) if record.kind == "html" else parse_document(record.name, raw)
    result = {
        **_metadata(record),
        "extractedText": parsed.content,
        "issues": parsed.issues,
        "observations": record.observations,
        "visualNotes": record.visual_notes,
    }
    if record.kind == "html":
        result["content"] = _decode_html(raw)
        preview_html, has_visible_content = _static_html_preview(result["content"])
        result["previewHtml"] = preview_html
        result["previewHasContent"] = has_visible_content
        batch_id = record.relative_path.split("/")[2]
        bundle_html = build_inlined_html_bundle(
            record.name,
            result["content"],
            lambda asset_path, limit: _read_batch_resource(root, batch_id, asset_path, limit),
        )
        if bundle_html is not None:
            result["bundleHtml"] = bundle_html
        project_files = _list_batch_files(root, batch_id)
        if project_files is not None:
            result["projectFiles"] = project_files
    elif PurePosixPath(record.name).suffix.lower() == ".md":
        # 原文按字节解码，保留 CRLF；提取文本是供模型阅读的带位置版本。
        result["content"] = raw.decode("utf-8-sig")
    elif PurePosixPath(record.name).suffix.lower() == ".docx":
        # 将 Word 标题、段落、列表与表格还原为无机器标号的易读 Markdown 原文。
        result["content"] = render_docx_markdown(raw)
    return result


def browse_requirement_materials(
    workspace: str,
    application_id: str,
    material_id: str | None = None,
    asset_path: str | None = None,
) -> dict[str, Any]:
    """列出或读取当前应用已落盘材料及 HTML 工程随包文件；清单缺失为空，原文件缺失与损坏明确失败。"""
    root = _workspace_root(workspace, application_id)
    directories = tuple(reversed((root, *root.parents)))
    identities = _directory_identities(directories)

    def validated_result(result: dict[str, Any]) -> dict[str, Any]:
        """返回前再次核对应用归属、删除状态及目录实体，拒绝跨应用的并发替换。"""
        if _workspace_root(str(root), application_id) != root or _directory_identities(directories) != identities:
            raise ValueError("应用工作区在材料读取期间发生变化，请重新打开应用后重试。")
        return result

    manifest = read_requirement_material_manifest(root)
    if manifest is None:
        if material_id is not None:
            raise ValueError("当前应用没有已落盘的需求材料清单。")
        return validated_result({"materials": [], "empty": True})
    records = [*manifest.documents, *manifest.images]
    if len({record.material_id for record in records}) != len(records):
        raise ValueError("材料清单包含重复身份，无法安全浏览。")
    # 列表只投影清单，但仍验证其路径合同，避免把任意文件伪装为需求材料。
    for record in records:
        if isinstance(record, RequirementDocumentRecord):
            try:
                _document_path(root, record)
            except FileNotFoundError:
                pass  # 保留真实清单项；用户查看时再明确报告原文件缺失。
        else:
            try:
                _StoredImage.model_validate(record.model_dump())
            except ValidationError:
                raise ValueError("截图清单身份或路径无效。") from None
    if material_id is None:
        if asset_path is not None:
            raise ValueError("读取工程文件必须指定所属材料身份。")
        return validated_result({"materials": [_metadata(record) for record in records], "empty": not records})
    record = next((item for item in records if item.material_id == material_id), None)
    if record is None:
        raise ValueError("当前应用材料清单中不存在这份材料。")
    try:
        if asset_path is not None:
            if not isinstance(record, RequirementDocumentRecord):
                raise ValueError("仅 HTML 工程材料支持按目录浏览工程文件。")
            return validated_result({"asset": _read_batch_asset_view(root, record, asset_path)})
        if isinstance(record, RequirementDocumentRecord):
            material = _read_document(root, record)
        else:
            image = read_requirement_image(root, manifest.images.index(record))
            if (image["mediaType"] != record.media_type or
                    hashlib.sha256(base64.b64decode(image["data"], validate=True)).hexdigest() != record.sha256):
                raise ValueError("截图原文件与当前材料身份不一致。")
            material = {
                **_metadata(record),
                "dataUrl": f"data:{image['mediaType']};base64,{image['data']}",
                "extractedText": record.observations,
                "observations": record.observations,
                "visualNotes": record.visual_notes,
                "pageName": record.page_name,
                **({"recognition": record.recognition} if record.recognition else {}),
            }
        return validated_result({"material": material})
    except FileNotFoundError:
        raise ValueError("该材料的本地原文件不存在，无法查看内容。") from None
    except OSError:
        raise ValueError("无法安全读取材料原文件，请检查工作区后重试。") from None

"""统一分析管道的互斥 LOCAL / HTTP 输出。"""

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic.alias_generators import to_camel

from app.branding import PROJECT_OBSERVABILITY_DIR
from app.observability.telemetry_pipeline import now


def experiment_tag() -> str:
    """将实验标签限制在安全的目录名字符范围内。"""
    tag = os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT", "default")
    return tag if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", tag) else "default"


class LocalSink:
    """按进程写唯一文件，保留每条事件的嵌套 snake_case 结构。"""

    success = "written"
    failure = "local_write_failed"

    def __init__(self):
        """生成文件名，实际解析目录和打开文件只在工作线程进行。"""
        self.filename = f"events-{uuid4().hex}.jsonl"
        self.tag = experiment_tag()

    def destination(self, workspace, expected_project_id):
        """解析已存在的项目目录，并核验来自外部协议的项目身份。"""
        if not workspace or not Path(workspace).is_absolute():
            raise ValueError("missing project workspace")
        root = Path(workspace).resolve(strict=True)
        directory = root / PROJECT_OBSERVABILITY_DIR
        metadata = directory.parent
        if not metadata.is_dir() or metadata.resolve(strict=True) != metadata:
            raise ValueError("invalid project metadata directory")
        if expected_project_id is not None:
            lifecycle = metadata / "application-lifecycle.json"
            if (not expected_project_id or not lifecycle.is_file()
                    or lifecycle.resolve(strict=True) != lifecycle):
                raise ValueError("invalid project lifecycle")
            with lifecycle.open(encoding="utf-8") as stream:
                if json.load(stream)["application"]["id"] != expected_project_id:
                    raise ValueError("mismatched project identity")
        return directory / self.tag

    def write(self, records, directory):
        """按项目追加一批 JSONL，拒绝绕到其他项目的链接和目录重定向。"""
        # 逐级检查再创建，避免 mkdir(parents=True) 穿越已有链接。
        for folder in (directory.parent, directory):
            if folder.resolve() != folder or folder.is_symlink():
                raise ValueError("redirected observability directory")
            folder.mkdir(mode=0o700, exist_ok=True)
        path = directory / self.filename
        if path.resolve() != path or path.is_symlink():
            raise ValueError("redirected observability file")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as stream:
            stream.writelines(json.dumps(record, ensure_ascii=False) + "\n" for record in records)


def _camel(value):
    """只转换传输字段名，保留显式空值和数组语义。"""
    if isinstance(value, dict):
        return {to_camel(key): _camel(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_camel(item) for item in value]
    return value


class HttpSink:
    """从内存发送既有 camelCase 批次合同。"""

    success = "sent"
    failure = "http_failed"

    def __init__(self):
        """固定进程级地址，兼容旧 URL 配置。"""
        self.legacy = os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_MODE") is None
        old = os.getenv("DEVAGENTSTUDIO_TELEMETRY_URL", "")
        self.url = (old if self.legacy else os.getenv("DEVAGENTSTUDIO_OBSERVABILITY_URL", old)).strip()

    def write(self, records):
        """在后台直接 POST 一次，失败由同一管道计数。"""
        url = urlsplit(self.url)
        if (url.scheme not in {"http", "https"} or not url.hostname
                or url.username is not None or url.password is not None or url.fragment):
            raise ValueError("invalid telemetry URL")
        if self.legacy:
            for record in records:
                identity = record.setdefault("identity", {})
                if identity is not None:
                    identity.setdefault("user_id", "Hupy/test")
        body = _camel({"schema_version": 1, "batch_id": uuid4().hex,
                       "sent_at": now(), "records": records})
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", self.url, json=body) as response:
                response.raise_for_status()

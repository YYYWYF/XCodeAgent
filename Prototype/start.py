"""在本机运行 DevAgent Studio 静态原型。"""

import argparse
import base64
import json
import os
import re
from functools import partial
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

HOST = "127.0.0.1"
PORT = 11350
ROOT = Path(__file__).resolve().parent
IMPORT = re.compile(r"""^(import\s+.*?\s+from\s+['"])(\.[^'"]+)""", re.MULTILINE)
STYLE = re.compile(r'<link rel="stylesheet" href="((?:styles|showcase)/[\w.-]+\.css)">')


def module_map() -> str:
    """把本地模块交给浏览器原生 import map 解析，保留模块作用域和循环引用。"""
    modules = {}
    for folder in ("src", "showcase"):
        for path in sorted((ROOT / folder).rglob("*.js")):
            name = path.relative_to(ROOT).as_posix()
            # data URL 没有相对目录，把静态导入统一指向同一份模块，避免重复初始化。
            source = path.read_text(encoding="utf-8")
            source = IMPORT.sub(lambda m: m[1] + "prototype/" + urljoin(name, m[2]), source)
            encoded = base64.b64encode(f"{source}\n//# sourceURL={name}\n".encode("utf-8"))
            modules["prototype/" + name] = "data:text/javascript;base64," + encoded.decode("ascii")
    imports = json.dumps({"imports": modules}).replace("<", r"\u003c")
    return f'<script type="importmap">{imports}</script>'


def preview_index() -> bytes:
    """一次响应交付首屏，按钮出现前已收到所有启动资源。"""
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    html = STYLE.sub(lambda m: "<style>" + (ROOT / m[1]).read_text(encoding="utf-8") + "</style>", html)
    html = html.replace("import './src/app.js'", "import 'prototype/src/app.js'")
    return html.replace("</head>", module_map() + "</head>").encode("utf-8")


class PreviewHandler(SimpleHTTPRequestHandler):
    """让浏览器每次刷新都读取本地原型的最新文件。"""

    def send_head(self):
        """只改写入口页，模块的相对引用会自动沿用预览路径。"""
        if urlsplit(self.path).path not in ("/", "/index.html"):
            return super().send_head()
        content = preview_index()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        return BytesIO(content)

    def end_headers(self) -> None:
        """禁用预览响应缓存。"""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class PreviewServer(ThreadingHTTPServer):
    """在 Windows 上避免复用其他进程占用的监听地址。"""

    allow_reuse_address = os.name != "nt"


def is_running(port: int) -> bool:
    """只有端口实际返回当前原型首页时才复用。"""
    index = preview_index()
    connection = HTTPConnection(HOST, port, timeout=0.5)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        return response.status == 200 and response.read(len(index) + 1) == index
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def main() -> int:
    """运行单个静态服务，重复启动时检查已有服务。"""
    parser = argparse.ArgumentParser(description="启动 DevAgent Studio 静态原型")
    parser.add_argument("--port", type=int, default=PORT, help=f"默认 {PORT}，传 0 由系统分配")
    port = parser.parse_args().port
    if not 0 <= port <= 65535:
        parser.error("端口必须在 0 到 65535 之间")

    handler = partial(PreviewHandler, directory=str(ROOT))
    try:
        server = PreviewServer((HOST, port), handler)
    except OSError as error:
        if port and is_running(port):
            print(f"原型已在运行：http://{HOST}:{port}/#home")
            return 0
        parser.exit(1, f"无法监听端口 {port}：{error}\n请检查该端口的占用情况。\n")

    with server:
        print(f"原型地址：http://{HOST}:{server.server_port}/#home", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

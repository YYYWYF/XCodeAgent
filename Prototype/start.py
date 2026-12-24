"""在本机运行 DevAgent Studio 静态原型。"""

import argparse
import os
from functools import partial
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

HOST = "127.0.0.1"
PORT = 11350
ROOT = Path(__file__).resolve().parent
ASSET_PREFIX = "/_preview/"


def preview_index() -> bytes:
    """把预览资源放在独立路径下，避免命中普通静态服务曾缓存的模块和样式。"""
    html = (ROOT / "index.html").read_bytes()
    for target in (b'src="src/', b'href="styles/', b'href="showcase/'):
        html = html.replace(target, target.replace(b'"', b'"' + ASSET_PREFIX.encode("ascii")))
    return html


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

    def translate_path(self, path: str) -> str:
        """移除预览前缀后，仍由标准库在原型目录内解析静态文件。"""
        if path.startswith(ASSET_PREFIX):
            path = "/" + path.removeprefix(ASSET_PREFIX)
        return super().translate_path(path)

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

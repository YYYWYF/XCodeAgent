"""在本机运行 DevAgent Studio 静态原型。"""

import argparse
import os
from functools import partial
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = 11350
ROOT = Path(__file__).resolve().parent


class PreviewHandler(SimpleHTTPRequestHandler):
    """让浏览器每次刷新都读取本地原型的最新文件。"""

    def end_headers(self) -> None:
        """禁用预览响应缓存。"""
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class PreviewServer(ThreadingHTTPServer):
    """在 Windows 上避免复用其他进程占用的监听地址。"""

    allow_reuse_address = os.name != "nt"


def is_running(port: int) -> bool:
    """只有端口实际返回当前原型首页时才复用。"""
    index = (ROOT / "index.html").read_bytes()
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

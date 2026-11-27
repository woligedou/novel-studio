"""HTTP 服务器与命令行入口。

只绑定 loopback（127.0.0.1 / localhost / ::1）；端口被占用时退回到系统
分配的临时端口，并在启动日志里输出真实 URL 与 PID，便于调用方读取。
"""

from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import REPO_ROOT, VERSION
from .ai import DEFAULT_GENERATION_TIMEOUT
from .http_api import MAX_BODY, App, Response, with_security_headers
from .service import Service

LOGGER = logging.getLogger("novel_studio.server")

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _error_body(code: str, message: str) -> bytes:
    return json.dumps(
        {"error": {"code": code, "message": message, "details": None}},
        ensure_ascii=False,
    ).encode("utf-8")


class BackendServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, handler, app: App) -> None:
        self.app = app
        super().__init__(address, handler)

    def handle_error(self, request, client_address) -> None:
        exc_type = sys.exc_info()[0]
        # 客户端主动断开（刷新/关闭页面、探测端口）不是服务端错误，不打完整堆栈。
        if exc_type is not None and issubclass(
            exc_type, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)
        ):
            LOGGER.debug("客户端连接提前断开：%s", client_address)
            return
        super().handle_error(request, client_address)


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "novel-studio/" + VERSION
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:  # pragma: no cover - 由 _log 替代
        return

    def _handle(self, method: str) -> None:
        target = self.path or "/"
        path = target.split("?", 1)[0]
        try:
            length_header = self.headers.get("Content-Length")
            length = int(length_header) if length_header else 0
        except ValueError:
            self._send(
                Response(
                    400,
                    _error_body("BAD_REQUEST", "Content-Length 无效。"),
                    [("Content-Type", "application/json; charset=utf-8")],
                )
            )
            return
        if length > MAX_BODY:
            self._send(
                Response(
                    413,
                    _error_body("PAYLOAD_TOO_LARGE", "请求体超过 2MB 上限。"),
                    [("Content-Type", "application/json; charset=utf-8")],
                ),
                close=True,
            )
            return
        body = b""
        if length:
            try:
                body = self.rfile.read(length)
            except OSError:
                return
            if len(body) != length:
                self._send(
                    Response(
                        400,
                        _error_body("BAD_REQUEST", "请求体不完整。"),
                        [("Content-Type", "application/json; charset=utf-8")],
                    )
                )
                return
        headers = {key: value for key, value in self.headers.items()}
        response = self.server.app.dispatch(method, target, headers, body)
        self._send(response)
        LOGGER.info("%s %s %s", method, path, response.status)

    def _send(self, response: Response, *, close: bool = False) -> None:
        response = with_security_headers(response)
        try:
            self.send_response(response.status)
            for key, value in response.headers:
                self.send_header(key, value)
            self.end_headers()
            if response.body:
                self.wfile.write(response.body)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover
            self.close_connection = True
        if close:
            self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")


def create_server(
    host: str, port: int, app: App, *, allow_fallback: bool = True
) -> BackendServer:
    if host not in LOOPBACK:
        raise SystemExit(f"只允许绑定 loopback 地址，收到：{host}")
    try:
        return BackendServer((host, port), RequestHandler, app)
    except OSError as exc:
        in_use = exc.errno in {errno.EADDRINUSE, 10048}
        if not (allow_fallback and in_use):
            raise
        LOGGER.warning("端口 %s 已被占用，改用系统分配的空闲端口。", port)
        server = BackendServer((host, 0), RequestHandler, app)
        return server


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="novel-studio",
        description=f"novel-studio v{VERSION} 本地后端（无登录、单用户、loopback）",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("NOVEL_STUDIO_DATA_DIR", str(REPO_ROOT / "data")),
        help="数据目录（默认：项目下的 data/）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="绑定地址（仅 loopback）")
    parser.add_argument("--port", type=int, default=8765, help="端口（默认 8765；占用时自动退让）")
    parser.add_argument(
        "--web-dist",
        default=str(REPO_ROOT / "web" / "dist"),
        help="前端构建产物目录（默认 web/dist）",
    )
    parser.add_argument(
        "--ai-timeout", type=float, default=DEFAULT_GENERATION_TIMEOUT,
        help="正文生成的网络等待超时（秒，默认 300；模型列表最多等待 20 秒）",
    )
    parser.add_argument("--no-seed", action="store_true", help="空库时不初始化演示工程")
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    # 日志/启动 JSON 统一用 UTF-8，避免 Windows 重定向到文件时按 GBK 写出乱码。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    data_dir = Path(args.data_dir).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    service = Service(data_dir, ai_timeout=args.ai_timeout)
    seeded = False
    if not args.no_seed:
        try:
            from . import seed

            seeded = seed.seed_if_empty(service.db, data_dir)
        except Exception as exc:  # 演示初始化失败不应阻止后端提供 API
            LOGGER.warning("演示工程初始化失败（库保持为空，可下次重试）：%s", exc)
            seeded = False
    web_dist = Path(args.web_dist).expanduser().resolve()
    app = App(service, web_dist=web_dist if web_dist.is_dir() else None)
    try:
        server = create_server(args.host, args.port, app)
    except OSError as exc:
        LOGGER.error("无法启动服务：%s", exc)
        service.close()
        return 2
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}"
    info = {
        "ok": True,
        "url": url,
        "host": actual_host,
        "port": actual_port,
        "pid": os.getpid(),
        "version": VERSION,
        "data_dir": str(data_dir),
        "web_dist": str(web_dist) if web_dist.is_dir() else None,
        "seeded": seeded,
        "python": sys.version.split()[0],
    }
    print(json.dumps(info, ensure_ascii=False), flush=True)
    LOGGER.info("novel-studio v%s 已启动：%s（data=%s）", VERSION, url, data_dir)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.close()
    return 0

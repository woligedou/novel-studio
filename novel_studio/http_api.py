"""纯标准库 HTTP API 层（可测试的 ``App.dispatch`` + 静态文件服务）。

安全边界（docs/DEV_SPEC.md / API_CONTRACT.md）：

* 默认只绑定 loopback；Host 头必须是本机地址；
* 写请求只接受同源来源：带 Origin 时必须与 Host 同源，带 Sec-Fetch-Site
  时不允许 cross-site；不发送任何 CORS 响应头；
* 错误统一 ``{"error": {"code", "message", "details"}}``；
* 请求体上限 2MB；请求日志只记录 method/path/status，不记录正文与密钥；
* web/dist 不存在时只返回 API 运行提示，不伪造前端页面。
"""

from __future__ import annotations

import json
import logging
import mimetypes
import traceback
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import API_VERSION
from .errors import ApiError, bad_request, not_found, validation
from .service import Service

LOGGER = logging.getLogger("novel_studio.http")

MAX_BODY = 2 * 1024 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    ),
]

API_ONLY_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>novel-studio 后端</title></head>
<body><h1>novel-studio 后端已运行</h1>
<p>前端构建产物 web/dist 不存在，当前仅提供 API。</p>
<p><a href="/api/health">/api/health</a> · <a href="/api/bootstrap">/api/bootstrap</a></p>
</body></html>"""


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: list[tuple[str, str]] = field(default_factory=list)

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        for key, value in self.headers:
            if key.lower() == lowered:
                return value
        return None


@dataclass
class Handler:
    method: str
    pattern: str
    callback: Callable[..., Any]


def _json_body(payload: dict, status: int = 200) -> Response:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return Response(
        status,
        body,
        [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
        ],
    )


def _text_body(text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> Response:
    return Response(
        status,
        text.encode("utf-8"),
        [("Content-Type", content_type), ("Cache-Control", "no-store")],
    )


def _markdown_body(text: str, *, filename: str | None = None) -> Response:
    headers = [("Content-Type", "text/markdown; charset=utf-8"), ("Cache-Control", "no-store")]
    if filename:
        quoted = urllib.parse.quote(filename)
        headers.append(
            ("Content-Disposition", f"attachment; filename=\"novel-export.md\"; filename*=UTF-8''{quoted}")
        )
    return Response(200, text.encode("utf-8"), headers)


class App:
    def __init__(self, service: Service, *, web_dist: Path | None = None) -> None:
        import uuid
        self.launcher_instance_id = uuid.uuid4().hex
        self.service = service
        self.web_dist = Path(web_dist).resolve() if web_dist else None
        self._routes: list[tuple[str, Any, str]] = []
        self._register_routes()

    # ------------------------------------------------------------------
    def _route(self, method: str, pattern: str, name: str) -> None:
        import re

        self._routes.append((method.upper(), re.compile("^" + pattern + "$"), name))

    def _register_routes(self) -> None:
        self._route("GET", r"/api/health", "health")
        self._route("GET", r"/api/launcher-instance", "launcher_instance")
        self._route("GET", r"/api/bootstrap", "bootstrap")
        self._route("GET", r"/api/projects", "list_projects")
        self._route("POST", r"/api/projects", "create_project")
        self._route("GET", r"/api/projects/(?P<pid>[^/]+)", "get_project")
        self._route("PUT", r"/api/projects/(?P<pid>[^/]+)", "update_project")
        self._route("POST", r"/api/projects/(?P<pid>[^/]+)/activate", "activate_project")
        self._route("POST", r"/api/projects/(?P<pid>[^/]+)/chapters", "create_chapter")
        self._route(
            "GET", r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)", "get_chapter"
        )
        self._route(
            "PUT", r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)", "save_chapter"
        )
        self._route(
            "POST",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/check",
            "check_chapter",
        )
        self._route(
            "POST",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/commit",
            "commit_chapter",
        )
        self._route(
            "POST",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/generate",
            "generate",
        )
        self._route(
            "GET",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/candidates",
            "list_candidates",
        )
        self._route(
            "POST",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/candidates/(?P<cand>[^/]+)/adopt",
            "adopt_candidate",
        )
        self._route(
            "POST",
            r"/api/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)/candidates/(?P<cand>[^/]+)/discard",
            "discard_candidate",
        )
        self._route("GET", r"/api/projects/(?P<pid>[^/]+)/export", "export")
        self._route("GET", r"/api/projects/(?P<pid>[^/]+)/report", "report")
        self._route("GET", r"/api/projects/(?P<pid>[^/]+)/memory", "memory")
        self._route("GET", r"/api/settings/ai", "get_ai_settings")
        self._route("PUT", r"/api/settings/ai", "put_ai_settings")
        self._route("POST", r"/api/settings/ai/models", "list_ai_models")

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------
    def dispatch(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        body: bytes,
    ) -> Response:
        method = method.upper()
        lowered = {key.lower(): value for key, value in headers.items()}
        try:
            self._check_host(lowered)
            parsed = urllib.parse.urlsplit(target)
            path = urllib.parse.unquote(parsed.path or "/")
            if not path.startswith("/"):
                path = "/" + path
            if method in WRITE_METHODS:
                self._check_same_origin(lowered)
            if path == "/api/v2" or path.startswith("/api/v2/"):
                body_data = self._parse_body(method, lowered, body)
                return self._dispatch_v2(method, path, parsed.query, body_data)
            if path == "/api" or path.startswith("/api/"):
                return self._dispatch_api(method, path, parsed.query, lowered, body)
            return self._static(path)
        except ApiError as exc:
            return _json_body(exc.to_payload(), exc.status)
        except Exception:  # pragma: no cover - 兜底，不泄漏堆栈
            LOGGER.error("unhandled error\n%s", traceback.format_exc())
            return _json_body(
                {
                    "error": {
                        "code": "INTERNAL_ERROR",
                        "message": "服务内部错误。",
                        "details": None,
                    }
                },
                500,
            )

    # ------------------------------------------------------------------
    def _dispatch_v2(
        self, method: str, path: str, query: str, body: dict
    ) -> Response:
        api = getattr(self, "_v2_api", None)
        if api is None:
            from .v2.api import V2Api

            api = V2Api(self.service.v2)
            self._v2_api = api
        return api.dispatch(method, path, query, body)

    # ------------------------------------------------------------------
    def _check_host(self, headers: dict[str, str]) -> None:
        host = headers.get("host")
        if not host:
            raise bad_request("缺少 Host 头。")
        hostname = urllib.parse.urlsplit("//" + host).hostname or ""
        if hostname.lower() not in LOOPBACK_HOSTS:
            raise BadHost()

    def _check_same_origin(self, headers: dict[str, str]) -> None:
        fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site and fetch_site not in {"same-origin", "none"}:
            raise CrossOrigin()
        origin = headers.get("origin")
        if not origin:
            return
        if origin == "null":
            raise CrossOrigin()
        host = headers.get("host", "")
        parsed_origin = urllib.parse.urlsplit(origin)
        parsed_host = urllib.parse.urlsplit("//" + host)
        if parsed_origin.scheme not in {"http", "https"}:
            raise CrossOrigin()
        origin_host = (parsed_origin.hostname or "").lower()
        host_name = (parsed_host.hostname or "").lower()
        if origin_host != host_name:
            raise CrossOrigin()
        origin_port = parsed_origin.port or (443 if parsed_origin.scheme == "https" else 80)
        host_port = parsed_host.port or (443 if parsed_origin.scheme == "https" else 80)
        if origin_port != host_port:
            raise CrossOrigin()

    # ------------------------------------------------------------------
    def _dispatch_api(
        self, method: str, path: str, query: str, headers: dict[str, str], body: bytes
    ) -> Response:
        if path in {"/api", "/api/"}:
            raise not_found("NOT_FOUND", "接口不存在。")
        allowed: list[str] = []
        for route_method, pattern, name in self._routes:
            match = pattern.match(path)
            if not match:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            params = {key: urllib.parse.unquote(value) for key, value in match.groupdict().items()}
            body_data = self._parse_body(method, headers, body)
            query_data = {key: values[-1] for key, values in urllib.parse.parse_qs(query).items()}
            return self._call(name, params, query_data, body_data)
        if allowed:
            response = _json_body(
                {"error": {"code": "METHOD_NOT_ALLOWED", "message": "方法不允许。", "details": None}},
                405,
            )
            response.headers.append(("Allow", ", ".join(sorted(set(allowed)))))
            return response
        raise not_found("NOT_FOUND", "接口不存在。")

    def _parse_body(self, method: str, headers: dict[str, str], body: bytes) -> dict:
        if method not in WRITE_METHODS:
            return {}
        if not body:
            return {}
        content_type = (headers.get("content-type") or "").lower()
        if content_type and "application/json" not in content_type:
            raise bad_request("请求体必须是 application/json。", details={"content_type": content_type})
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise bad_request("请求体不是合法 JSON。")
        if not isinstance(value, dict):
            raise bad_request("请求体必须是 JSON 对象。")
        return value

    # ------------------------------------------------------------------
    def _call(
        self, name: str, params: dict[str, str], query: dict[str, str], body: dict
    ) -> Response:
        service = self.service
        if name == "health":
            return _json_body({"ok": True, "version": API_VERSION})
        if name == 'launcher_instance':
            import os
            # 公开运行标识，不返回路径、作品、凭据，也不是写操作授权令牌。
            return _json_body({'instance_id':self.launcher_instance_id,'pid':os.getpid()})
        if name == "bootstrap":
            return _json_body(service.bootstrap())
        if name == "list_projects":
            return _json_body(service.list_projects())
        if name == "create_project":
            return _json_body(service.create_project(body), 201)
        if name == "get_project":
            return _json_body(service.get_project(params["pid"]))
        if name == "update_project":
            return _json_body(service.update_project(params["pid"], body))
        if name == "activate_project":
            return _json_body(service.activate_project(params["pid"]))
        if name == "create_chapter":
            return _json_body(service.create_chapter(params["pid"], body), 201)
        if name == "get_chapter":
            return _json_body(service.get_chapter(params["pid"], params["cid"]))
        if name == "save_chapter":
            return _json_body(service.save_chapter(params["pid"], params["cid"], body))
        if name == "check_chapter":
            return _json_body(service.check_chapter(params["pid"], params["cid"], body))
        if name == "commit_chapter":
            return _json_body(service.commit_chapter(params["pid"], params["cid"], body))
        if name == "generate":
            return _json_body(service.generate(params["pid"], params["cid"], body))
        if name == "list_candidates":
            status = query.get("status")
            return _json_body(service.list_candidates(params["pid"], params["cid"], status))
        if name == "adopt_candidate":
            return _json_body(
                service.adopt_candidate(params["pid"], params["cid"], params["cand"], body)
            )
        if name == "discard_candidate":
            return _json_body(
                service.discard_candidate(params["pid"], params["cid"], params["cand"])
            )
        if name == "export":
            text, title = service.export_markdown(params["pid"])
            from .util import download_filename

            return _markdown_body(text, filename=download_filename(title))
        if name == "report":
            text, _title = service.report_markdown(params["pid"])
            return _markdown_body(text)
        if name == "memory":
            chapter_value = query.get("chapter")
            chapter: int | None = None
            if chapter_value not in (None, ""):
                try:
                    chapter = int(chapter_value)
                except ValueError:
                    raise validation("chapter 必须是非负整数。", details={"field": "chapter"})
                if chapter < 0:
                    raise validation("chapter 必须是非负整数。", details={"field": "chapter"})
            holder = (query.get("holder") or "god").strip() or "god"
            return _json_body(
                service.memory_view(params["pid"], chapter=chapter, holder=holder)
            )
        if name == "get_ai_settings":
            return _json_body(service.get_ai_settings())
        if name == "put_ai_settings":
            return _json_body(service.put_ai_settings(body))
        if name == "list_ai_models":
            return _json_body(service.list_ai_models(body))
        raise not_found("NOT_FOUND", "接口不存在。")

    # ------------------------------------------------------------------
    # 静态资源
    # ------------------------------------------------------------------
    def _static(self, path: str) -> Response:
        if path == "/":
            index = self._index_file()
            if index is None:
                return _text_body(API_ONLY_PAGE, content_type="text/html; charset=utf-8")
            return self._file_response(index)
        if self.web_dist is None:
            raise not_found("NOT_FOUND", "前端资源未构建。")
        relative = path.lstrip("/")
        candidate = (self.web_dist / relative).resolve()
        try:
            candidate.relative_to(self.web_dist)
        except ValueError:
            raise not_found("NOT_FOUND", "文件不存在。")
        if candidate.is_file():
            return self._file_response(candidate)
        if "." not in Path(relative).name:
            index = self._index_file()
            if index is not None:
                return self._file_response(index)
        raise not_found("NOT_FOUND", "文件不存在。")

    def _index_file(self) -> Path | None:
        if self.web_dist is None:
            return None
        index = self.web_dist / "index.html"
        return index if index.is_file() else None

    def _file_response(self, path: Path) -> Response:
        try:
            body = path.read_bytes()
        except OSError:
            raise not_found("NOT_FOUND", "文件不存在。")
        content_type, _encoding = mimetypes.guess_type(path.name)
        content_type = content_type or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {
            "application/javascript",
            "application/json",
            "image/svg+xml",
        }:
            content_type += "; charset=utf-8"
        return Response(200, body, [("Content-Type", content_type), ("Cache-Control", "no-store")])


class BadHost(ApiError):
    def __init__(self) -> None:
        super().__init__("BAD_HOST", "只允许通过本机 loopback 地址访问。", status=403)


class CrossOrigin(ApiError):
    def __init__(self) -> None:
        super().__init__("CROSS_ORIGIN_WRITE", "只接受同源写入。", status=403)


def with_security_headers(response: Response) -> Response:
    existing = {key.lower() for key, _ in response.headers}
    for key, value in SECURITY_HEADERS:
        if key.lower() not in existing:
            response.headers.append((key, value))
    if not any(key.lower() == "content-length" for key, _ in response.headers):
        response.headers.append(("Content-Length", str(len(response.body))))
    return response

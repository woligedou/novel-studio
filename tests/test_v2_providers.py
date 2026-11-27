"""v0.2 模型中心：旧设置克隆、密钥不回流、上游发现/测试与路由校验。"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError
from novel_studio.service import Service


class _StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        stub = self.server.stub
        stub.requests.append(
            {
                "method": "GET",
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )
        if stub.status >= 400:
            self._send(stub.status, {"error": {"message": "upstream failed"}})
            return
        if self.path.endswith("/models"):
            self._send(
                200,
                {"data": [{"id": "model-a"}, {"id": "model-b"}, {"id": "sk-secret-value"}]},
            )
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        stub = self.server.stub
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        stub.requests.append(
            {
                "method": "POST",
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": json.loads(raw.decode("utf-8")) if raw else None,
            }
        )
        if stub.status >= 400:
            self._send(stub.status, {"error": {"message": "upstream failed"}})
            return
        self._send(200, {"choices": [{"message": {"content": stub.content}}]})

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


class StubProviderServer:
    def __init__(self, *, status: int = 200, content: str = '{"summary":"ok","issues":[]}') -> None:
        self.status = status
        self.content = content
        self.requests: list[dict] = []
        self.httpd = None
        self.thread = None

    def __enter__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        self.httpd.stub = self  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"


class ProviderSecurityTests(DemoTestCase):
    def _create(self, base_url: str, *, key: str = "sk-secret-value") -> dict:
        return self.service.v2.create_provider(
            {
                "name": "测试上游",
                "base_url": base_url,
                "api_key": key,
                "protocol": "openai-chat",
                "mode": "remote",
                "timeout": 3,
                "temperature": 0.7,
            }
        )["provider"]

    def test_create_and_list_never_return_key(self) -> None:
        with StubProviderServer() as stub:
            provider = self._create(stub.base_url)
        self.assertNotIn("api_key", provider)
        self.assertTrue(provider["has_api_key"])
        listing = self.service.v2.list_providers()
        self.assertNotIn("sk-secret-value", json.dumps(listing, ensure_ascii=False))
        self.assertEqual(listing["providers"][0]["id"], provider["id"])

    def test_update_preserves_or_clears_key(self) -> None:
        with StubProviderServer() as stub:
            provider = self._create(stub.base_url)
        updated = self.service.v2.update_provider(provider["id"], {"name": "改名"})["provider"]
        self.assertTrue(updated["has_api_key"])
        updated = self.service.v2.update_provider(
            provider["id"], {"api_key": "", "mode": "demo", "base_url": ""}
        )["provider"]
        self.assertTrue(updated["has_api_key"])  # 空字符串按“保留”处理
        updated = self.service.v2.update_provider(provider["id"], {"clear_key": True})["provider"]
        self.assertFalse(updated["has_api_key"])

    def test_invalid_provider_inputs(self) -> None:
        for body in (
            {"name": "", "base_url": "http://127.0.0.1:1", "mode": "remote"},
            {"name": "x", "base_url": "javascript:alert(1)", "mode": "remote"},
            {"name": "x", "base_url": "http://127.0.0.1:1", "mode": "other"},
            {"name": "x", "base_url": "http://127.0.0.1:1", "mode": "remote", "timeout": 0},
            {"name": "x", "base_url": "http://127.0.0.1:1", "mode": "remote", "temperature": 3},
            {"name": "x", "base_url": "http://127.0.0.1:1", "mode": "remote", "protocol": "x"},
        ):
            with self.assertRaises(ApiError) as caught:
                self.service.v2.create_provider(body)
            self.assertIn(caught.exception.status, {400, 422})

    def test_demo_models_and_demo_test_do_not_network(self) -> None:
        provider = self.service.v2.create_provider(
            {"name": "演示", "base_url": "", "mode": "demo", "protocol": "openai-chat"}
        )["provider"]
        models = self.service.v2.provider_models(provider["id"])
        self.assertEqual(models["models"][0]["id"], "demo-local")
        result = self.service.v2.test_provider(provider["id"], {"model": "demo-local"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["demo"])
        self.assertIn("演示", result["output"])

    def test_remote_models_and_test_use_real_upstream(self) -> None:
        with StubProviderServer() as stub:
            provider = self._create(stub.base_url)
            models = self.service.v2.provider_models(provider["id"])
            self.assertEqual([item["id"] for item in models["models"]], ["model-a", "model-b"])
            self.assertNotIn("sk-secret", json.dumps(models, ensure_ascii=False))
            result = self.service.v2.test_provider(provider["id"], {"model": "model-a"})
            self.assertTrue(result["ok"])
            self.assertEqual(result["output"], '{"summary":"ok","issues":[]}')
            post = [item for item in stub.requests if item["method"] == "POST"][-1]
            self.assertEqual(post["headers"]["authorization"], "Bearer sk-secret-value")
            self.assertEqual(post["body"]["model"], "model-a")

    def test_upstream_failure_does_not_leak_key(self) -> None:
        with StubProviderServer(status=500) as stub:
            provider = self._create(stub.base_url)
            with self.assertRaises(ApiError) as caught:
                self.service.v2.test_provider(provider["id"], {"model": "model-a"})
        self.assertEqual(caught.exception.status, 502)
        self.assertNotIn("sk-secret-value", str(caught.exception))

    def test_routes_validation_and_roundtrip(self) -> None:
        with StubProviderServer() as stub:
            provider = self._create(stub.base_url)
        nodes = ["skeleton", "action", "scene", "rhetoric", "voice", "final", "actor", "judge"]
        routes = {node: {"provider_id": provider["id"], "model": "model-a"} for node in nodes}
        saved = self.service.v2.put_routes({"routes": routes})["routes"]
        self.assertEqual(set(saved), set(nodes))
        self.assertEqual(saved["skeleton"]["model"], "model-a")
        for bad in (
            {"routes": {"skeleton": {"provider_id": "prv_missing", "model": "m"}}},
            {"routes": {"unknown": {"provider_id": provider["id"], "model": "m"}}},
            {"routes": {"skeleton": {"provider_id": provider["id"], "model": ""}}},
        ):
            with self.assertRaises(ApiError):
                self.service.v2.put_routes(bad)


class LegacyCloneTests(unittest.TestCase):
    def test_clone_old_settings_once_without_moving_them(self) -> None:
        from tests.helpers import make_temp_dir, remove_tree

        data_dir = make_temp_dir()
        try:
            service = Service(data_dir)
            service.put_ai_settings(
                {
                    "mode": "remote",
                    "base_url": "https://api.example.test/v1",
                    "model": "legacy-model",
                    "api_key": "sk-legacy-secret",
                }
            )
            self.assertEqual(service.v2.list_providers()["providers"], [])
            service.close()

            reopened = Service(data_dir)
            providers = reopened.v2.list_providers()
            self.assertEqual(len(providers["providers"]), 1)
            legacy = providers["providers"][0]
            self.assertEqual(legacy["name"], "旧版 AI 设置")
            self.assertTrue(legacy["has_api_key"])
            self.assertEqual(len(providers["routes"]), 8)
            self.assertNotIn("sk-legacy-secret", json.dumps(providers, ensure_ascii=False))
            settings = reopened.get_ai_settings()
            self.assertEqual(settings["base_url"], "https://api.example.test/v1")
            self.assertTrue(settings["has_api_key"])
            self.assertEqual(settings["mode"], "remote")
            # 重复启动不重复克隆
            reopened.close()
            again = Service(data_dir)
            try:
                self.assertEqual(len(again.v2.list_providers()["providers"]), 1)
            finally:
                again.close()
        finally:
            remove_tree(data_dir)


if __name__ == "__main__":
    unittest.main()

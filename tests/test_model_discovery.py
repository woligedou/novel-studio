from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from novel_studio.ai import _endpoint, models_endpoint
from novel_studio.errors import ApiError
from tests.helpers import HttpTestCase


KEY = "sk-discovery-test-only"


class ModelsStub:
    def __init__(self, data=None, *, raw=None, status=200, delay=0, location=None):
        self.raw = raw if raw is not None else json.dumps(
            {"data": [{"id": "upstream-a"}]} if data is None else data
        ).encode()
        self.status, self.delay, self.location = status, delay, location
        self.requests = []

    def __enter__(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                stub.requests.append((self.path, self.headers.get("Authorization")))
                if stub.delay:
                    time.sleep(stub.delay)
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(stub.raw)))
                if stub.location:
                    self.send_header("Location", stub.location)
                self.end_headers()
                try:
                    self.wfile.write(stub.raw)
                except ConnectionError:
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True
        )
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/prefix/v1"
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class EndpointTests(unittest.TestCase):
    def test_preserves_prefix_and_accepts_full_endpoint(self):
        for value in (
            "https://EXAMPLE.com:443/proxy/v1/", "https://example.com/proxy/v1/models",
            "https://example.com/proxy/v1/chat/completions/",
        ):
            self.assertEqual(models_endpoint(value), "https://example.com/proxy/v1/models")
        self.assertEqual(models_endpoint("https://example.com"), "https://example.com/models")
        self.assertEqual(models_endpoint("http://[::1]:8000/v1"), "http://[::1]:8000/v1/models")
        self.assertEqual(_endpoint("https://example.com/proxy/v1/models/"),
                         "https://example.com/proxy/v1/chat/completions")

    def test_rejects_unsafe_or_malformed_addresses(self):
        for value in (
            "file:///private", "https://", "https://u:p@example.com/v1",
            "https://example.com/v1?api_key=secret", "https://example.com/v1#secret",
            "https://example.com:bad/v1", "https://example.com/line\nbreak",
            "https://example.com\\@other.test/v1",
        ):
            with self.subTest(value=value), self.assertRaises(ApiError):
                models_endpoint(value)


class ModelDiscoveryTests(HttpTestCase):
    seed_demo = False

    def discover(self, payload=None, **kwargs):
        return self.json_request("POST", "/api/settings/ai/models", payload or {}, **kwargs)

    def test_unsaved_credentials_no_model_required_and_no_mutation(self):
        before = self.service.get_ai_settings()
        with ModelsStub({"data": [
            {"id": "upstream-b", "owner": "secret-field"}, {"id": "upstream-a"},
            {"id": "upstream-b"}, {"id": ""}, {"id": 42}, {}, "bad",
        ]}) as stub:
            status, headers, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"models": [{"id": "upstream-b"}, {"id": "upstream-a"}]})
            self.assertEqual(stub.requests, [("/prefix/v1/models", f"Bearer {KEY}")])
            self.assertEqual(headers["cache-control"], "no-store")
            self.assertNotIn(KEY, json.dumps(body))
        self.assertEqual(self.service.get_ai_settings(), before)
        self.assertEqual(self.service.list_projects()["projects"], [])

    def test_reuses_saved_key_without_exposing_or_changing_it(self):
        with ModelsStub() as stub:
            self.service.put_ai_settings({"base_url": stub.base, "api_key": KEY})
            before = self.service.get_ai_settings()
            status, _, body = self.discover({"base_url": stub.base + "/chat/completions"})
            self.assertEqual(status, 200)
            self.assertEqual(stub.requests[0][1], f"Bearer {KEY}")
            self.assertNotIn(KEY, json.dumps(body))
            self.assertEqual(self.service.get_ai_settings(), before)

    def test_changed_upstream_needs_explicit_key(self):
        self.service.put_ai_settings({"base_url": "https://previous.example/v1", "api_key": KEY})
        with ModelsStub() as stub:
            status, _, body = self.discover({"base_url": stub.base})
            self.assertEqual(status, 422)
            self.assertIn("地址已改变", body["error"]["message"])
            self.assertEqual(stub.requests, [])
            status, _, _ = self.discover({"base_url": stub.base, "api_key": "explicit-new-key"})
            self.assertEqual(status, 200)
            self.assertEqual(stub.requests[0][1], "Bearer explicit-new-key")

    def test_blank_or_invalid_key_never_makes_request(self):
        with ModelsStub() as stub:
            self.service.put_ai_settings({"base_url": stub.base, "api_key": KEY})
            for key in ("", "bad\nkey", "中文密钥"):
                status, _, _ = self.discover({"base_url": stub.base, "api_key": key})
                self.assertEqual(status, 422)
            self.assertEqual(stub.requests, [])

    def test_empty_upstream_list_is_not_replaced_by_examples(self):
        with ModelsStub({"data": []}) as stub:
            status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"models": []})

    def test_http_errors_are_actionable_and_do_not_echo_body(self):
        for code, word in ((401, "鉴权"), (403, "权限"), (404, "基础地址"), (405, "不支持"), (429, "频繁"), (500, "失败")):
            with self.subTest(code=code), ModelsStub(raw=KEY.encode(), status=code) as stub:
                status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
                self.assertEqual(status, 502)
                self.assertIn(word, body["error"]["message"])
                self.assertEqual(body["error"]["details"]["status"], code)
                self.assertNotIn(KEY, json.dumps(body))

    def test_redirect_does_not_forward_key(self):
        with ModelsStub() as other, ModelsStub(status=302, location=other.base + "/models") as stub:
            status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 502)
            self.assertIn("重定向", body["error"]["message"])
            self.assertEqual(other.requests, [])

    def test_malformed_or_unrecognized_response_is_an_error(self):
        for raw in (b"<html>login</html>", b"null", b'{"data":{}}', b'{"data":[{}]}', b'\xff'):
            with self.subTest(raw=raw), ModelsStub(raw=raw) as stub:
                status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
                self.assertEqual(status, 502)
                self.assertEqual(body["error"]["code"], "AI_REMOTE_ERROR")

    def test_reflected_key_in_model_id_is_never_exposed(self):
        with ModelsStub({"data": [{"id": KEY}, {"id": "safe-model"}]}) as stub:
            status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"models": [{"id": "safe-model"}]})

    def test_timeout_is_reported(self):
        self.service.ai_timeout = .03
        with ModelsStub(delay=.2) as stub:
            status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 502)
            self.assertIn("超时", body["error"]["message"])

    def test_response_size_is_bounded(self):
        with ModelsStub(raw=b" " * (4 * 1024 * 1024 + 1)) as stub:
            status, _, body = self.discover({"base_url": stub.base, "api_key": KEY})
            self.assertEqual(status, 502)
            self.assertIn("过大", body["error"]["message"])

    def test_cross_origin_cannot_trigger_upstream_request(self):
        with ModelsStub() as stub:
            status, _, _ = self.discover(
                {"base_url": stub.base, "api_key": KEY}, headers={"Origin": "https://evil.example"}
            )
            self.assertEqual(status, 403)
            self.assertEqual(stub.requests, [])


if __name__ == "__main__":
    unittest.main()

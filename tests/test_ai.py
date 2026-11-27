from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.helpers import DemoTestCase
from novel_studio import ai
from novel_studio.errors import ApiError


class _StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802
        stub = self.server.stub
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            body = raw.decode("utf-8", "replace")
        stub.requests.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
                "raw": raw,
            }
        )
        if stub.delay:
            time.sleep(stub.delay)
        payload = json.dumps(
            {"choices": [{"message": {"content": stub.content}}]}, ensure_ascii=False
        ).encode("utf-8")
        self.send_response(stub.status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # Expected when the test client deliberately times out.

    def log_message(self, *args) -> None:  # 测试期间不打印访问日志
        return


class StubAI:
    """本地假 AI 服务；只有测试显式配置 remote 时才会被访问。"""

    def __init__(self, *, status: int = 200, content: str = "远端服务生成的候选正文。", delay: float = 0.0):
        self.status = status
        self.content = content
        self.delay = delay
        self.requests: list[dict] = []
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def __enter__(self) -> "StubAI":
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        self.httpd.stub = self  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        assert self.httpd is not None and self.thread is not None
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        assert self.httpd is not None
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"


class SettingsTests(DemoTestCase):
    def test_default_settings_are_unconfigured_and_never_expose_key(self) -> None:
        settings = self.service.get_ai_settings()
        self.assertEqual(settings["mode"], "unconfigured")
        self.assertFalse(settings["has_api_key"])
        self.assertNotIn("api_key", settings)
        bootstrap = self.service.bootstrap()
        self.assertNotIn("api_key", bootstrap["ai"])

    def test_put_settings_validates_and_hides_api_key(self) -> None:
        settings = self.service.put_ai_settings(
            {
                "base_url": "https://api.example.com/v1",
                "model": "example-model",
                "api_key": "sk-secret-value-123",
                "mode": "remote",
            }
        )
        self.assertEqual(settings["mode"], "remote")
        self.assertTrue(settings["has_api_key"])
        self.assertNotIn("api_key", settings)
        self.assertNotIn("sk-secret-value-123", json.dumps(settings))

        # 不传 api_key 时保留已有密钥，仅更新 model。
        settings = self.service.put_ai_settings({"model": "example-model-2"})
        self.assertEqual(settings["model"], "example-model-2")
        self.assertTrue(settings["has_api_key"])

        # 空字符串清除密钥；同时退出 remote，否则配置不完整。
        settings = self.service.put_ai_settings({"api_key": "", "mode": "demo"})
        self.assertEqual(settings["mode"], "demo")
        self.assertFalse(settings["has_api_key"])

    def test_put_settings_rejects_invalid_values(self) -> None:
        from novel_studio.errors import ApiError

        for payload in (
            {"mode": "online"},
            {"base_url": "ftp://example.com/v1"},
            {"mode": "remote", "base_url": "https://api.example.com/v1", "model": "m"},
        ):
            with self.assertRaises(ApiError) as caught:
                self.service.put_ai_settings(payload)
            self.assertEqual(caught.exception.status, 422)


class DemoGenerateTests(DemoTestCase):
    def _enable_demo(self) -> None:
        self.service.put_ai_settings({"mode": "demo", "model": ""})

    def test_unconfigured_never_calls_network(self) -> None:
        with StubAI() as stub:
            with self.assertRaises(ApiError) as caught:
                self.service.generate(
                    self.pid,
                    self.chapter(1)["id"],
                    {"expected_revision": 0, "task": "draft", "instruction": "写一段"},
                )
            self.assertEqual(caught.exception.code, "AI_NOT_CONFIGURED")
            self.assertEqual(caught.exception.status, 422)
            self.assertEqual(stub.requests, [])

    def test_demo_generation_is_marked_deterministic_and_isolated(self) -> None:
        self._enable_demo()
        chapter = self.fresh_chapter(1)
        before_content = chapter["content"]
        first = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "继续写"},
        )
        self.assertEqual(first["mode"], "demo")
        self.assertTrue(first["demo"])
        self.assertEqual(first["model"], "demo-local")
        self.assertTrue(first["content"].startswith(ai.DEMO_HEADER))
        self.assertTrue(first["content"].rstrip().endswith(ai.DEMO_FOOTER))
        self.assertTrue(first["context_summary"])

        second = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "继续写"},
        )
        self.assertEqual(second["content"], first["content"])

        after = self.fresh_chapter(1)
        self.assertEqual(after["revision"], chapter["revision"])
        self.assertEqual(after["content"], before_content)
        self.assertEqual(after["status"], "committed")
        candidates = self.service.list_candidates(self.pid, chapter["id"])["candidates"]
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(item["status"] == "pending" and item["demo"] for item in candidates))

    def test_invalid_task_and_stale_revision(self) -> None:
        self._enable_demo()
        chapter = self.fresh_chapter(1)
        with self.assertRaises(ApiError) as caught:
            self.service.generate(
                self.pid, chapter["id"], {"expected_revision": 0, "task": "rewrite"}
            )
        self.assertEqual(caught.exception.code, "VALIDATION_ERROR")
        with self.assertRaises(ApiError) as caught:
            self.service.generate(
                self.pid,
                chapter["id"],
                {"expected_revision": 9, "task": "draft", "instruction": ""},
            )
        self.assertEqual(caught.exception.code, "STALE_REVISION")

    def test_adopt_and_discard_candidates(self) -> None:
        self._enable_demo()
        chapter = self.fresh_chapter(1)
        candidate = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "写"},
        )
        listed = self.service.list_candidates(self.pid, chapter["id"])["candidates"]
        self.assertEqual(len(listed), 1)
        self.assertFalse(listed[0]["stale"])

        result = self.service.adopt_candidate(
            self.pid,
            chapter["id"],
            candidate["candidate_id"],
            {"expected_revision": chapter["revision"]},
        )
        adopted = result["chapter"]
        self.assertEqual(adopted["revision"], chapter["revision"] + 1)
        self.assertEqual(adopted["content"], candidate["content"])
        self.assertEqual(adopted["status"], "draft")
        self.assertEqual(result["candidate"]["status"], "adopted")

        with self.assertRaises(ApiError) as caught:
            self.service.adopt_candidate(
                self.pid,
                chapter["id"],
                candidate["candidate_id"],
                {"expected_revision": adopted["revision"]},
            )
        self.assertEqual(caught.exception.code, "CANDIDATE_NOT_PENDING")

        second = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": adopted["revision"], "task": "revise", "instruction": "改写"},
        )
        discarded = self.service.discard_candidate(
            self.pid, chapter["id"], second["candidate_id"]
        )
        self.assertEqual(discarded["candidate"]["status"], "discarded")
        # 丢弃是幂等的。
        again = self.service.discard_candidate(self.pid, chapter["id"], second["candidate_id"])
        self.assertEqual(again["candidate"]["status"], "discarded")
        with self.assertRaises(ApiError) as caught:
            self.service.adopt_candidate(
                self.pid,
                chapter["id"],
                second["candidate_id"],
                {"expected_revision": adopted["revision"]},
            )
        self.assertEqual(caught.exception.code, "CANDIDATE_NOT_PENDING")

    def test_candidate_becomes_expired_after_manual_save(self) -> None:
        self._enable_demo()
        chapter = self.fresh_chapter(1)
        candidate = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "写"},
        )
        saved = self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": "作者自己写的新草稿"},
        )
        listed = self.service.list_candidates(self.pid, chapter["id"])["candidates"]
        self.assertTrue(listed[0]["stale"])
        with self.assertRaises(ApiError) as caught:
            self.service.adopt_candidate(
                self.pid,
                chapter["id"],
                candidate["candidate_id"],
                {"expected_revision": saved["revision"]},
            )
        self.assertEqual(caught.exception.code, "CANDIDATE_EXPIRED")

    def test_saving_candidate_content_marks_it_adopted(self) -> None:
        self._enable_demo()
        chapter = self.fresh_chapter(1)
        candidate = self.service.generate(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "写"},
        )
        self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": candidate["content"]},
        )
        listed = self.service.list_candidates(self.pid, chapter["id"])["candidates"]
        self.assertEqual(listed[0]["status"], "adopted")


class RemoteGenerateTests(DemoTestCase):
    def _configure_remote(self, stub: StubAI) -> None:
        self.service.put_ai_settings(
            {
                "base_url": stub.base_url,
                "model": "stub-model",
                "api_key": "sk-secret-value-123",
                "mode": "remote",
            }
        )

    def test_remote_generation_uses_user_settings_and_returns_candidate_only(self) -> None:
        with StubAI(content="来自假远端的正文。") as stub:
            self._configure_remote(stub)
            chapter = self.fresh_chapter(3)
            before = chapter["content"]
            result = self.service.generate(
                self.pid,
                chapter["id"],
                {"expected_revision": chapter["revision"], "task": "draft", "instruction": "写这一章"},
            )
            self.assertEqual(result["mode"], "remote")
            self.assertFalse(result["demo"])
            self.assertEqual(result["content"], "来自假远端的正文。")
            self.assertEqual(result["model"], "stub-model")
            self.assertEqual(len(stub.requests), 1)
            request = stub.requests[0]
            self.assertTrue(request["path"].endswith("/chat/completions"))
            self.assertEqual(request["body"]["model"], "stub-model")
            self.assertEqual(request["headers"]["authorization"], "Bearer sk-secret-value-123")
            prompt = json.dumps(request["body"], ensure_ascii=False)
            self.assertIn("第1章", prompt)  # 只读此前已签收正文
            self.assertNotIn("sk-secret-value-123", json.dumps(result))
            self.assertEqual(self.fresh_chapter(3)["content"], before)
            self.assertEqual(
                self.service.list_candidates(self.pid, chapter["id"])["candidates"][0]["status"],
                "pending",
            )

    def test_remote_http_error_is_reported_without_leaking_key(self) -> None:
        with StubAI(status=500, content="ignored") as stub:
            self._configure_remote(stub)
            chapter = self.fresh_chapter(1)
            with self.assertRaises(ApiError) as caught:
                self.service.generate(
                    self.pid,
                    chapter["id"],
                    {"expected_revision": chapter["revision"], "task": "draft", "instruction": ""},
                )
            self.assertEqual(caught.exception.code, "AI_REMOTE_ERROR")
            self.assertEqual(caught.exception.status, 502)
            self.assertNotIn("sk-secret-value-123", str(caught.exception))
            self.assertNotIn("sk-secret-value-123", json.dumps(caught.exception.to_payload(), ensure_ascii=False))
            self.assertEqual(self.service.list_candidates(self.pid, chapter["id"])["candidates"], [])

    def test_remote_empty_response_is_an_error(self) -> None:
        with StubAI(content="") as stub:
            self._configure_remote(stub)
            chapter = self.fresh_chapter(1)
            with self.assertRaises(ApiError) as caught:
                self.service.generate(
                    self.pid,
                    chapter["id"],
                    {"expected_revision": chapter["revision"], "task": "draft", "instruction": ""},
                )
            self.assertEqual(caught.exception.code, "AI_REMOTE_ERROR")


class RemoteTimeoutTests(DemoTestCase):
    ai_timeout = 0.3

    def test_timeout_is_reported_without_leaking_key(self) -> None:
        with StubAI(content="慢响应", delay=1.0) as stub:
            self.service.put_ai_settings(
                {
                    "base_url": stub.base_url,
                    "model": "stub-model",
                    "api_key": "sk-secret-timeout",
                    "mode": "remote",
                }
            )
            chapter = self.fresh_chapter(1)
            started = time.monotonic()
            with self.assertRaises(ApiError) as caught:
                self.service.generate(
                    self.pid,
                    chapter["id"],
                    {"expected_revision": chapter["revision"], "task": "draft", "instruction": ""},
                )
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.9)
            self.assertEqual(caught.exception.code, "AI_REMOTE_ERROR")
            self.assertEqual(caught.exception.status, 502)
            self.assertNotIn("sk-secret-timeout", str(caught.exception))
            self.assertIn("0.3", caught.exception.message)
            self.assertIn("未自动重试", caught.exception.message)
            self.assertEqual(len(stub.requests), 1)
            self.assertEqual(self.fresh_chapter(1)["content"], chapter["content"])
            self.assertEqual(self.service.list_candidates(self.pid, chapter["id"])["candidates"], [])


if __name__ == "__main__":
    unittest.main()

"""Timeout regression tests: only local stub services, never real API calls."""
from __future__ import annotations

import inspect
import time
import urllib.error
from unittest.mock import patch

from novel_studio import ai
from novel_studio.errors import ApiError
from novel_studio.server import build_arg_parser
from novel_studio.service import Service
from tests.helpers import DemoTestCase
from tests.test_ai import StubAI


class GenerationTimeoutTests(DemoTestCase):
    ai_timeout = ai.DEFAULT_GENERATION_TIMEOUT

    def configure(self, stub):
        self.service.put_ai_settings({
            "base_url": stub.base_url, "model": "local-test-model",
            "api_key": "local-test-secret", "mode": "remote",
        })

    def generate(self):
        chapter = self.fresh_chapter(1)
        return self.service.generate(self.pid, chapter["id"], {
            "expected_revision": chapter["revision"], "task": "draft",
            "instruction": "本地超时回归测试",
        })

    def test_entrypoints_share_long_generation_default(self):
        self.assertEqual(build_arg_parser().parse_args([]).ai_timeout, 300)
        self.assertEqual(inspect.signature(Service).parameters["ai_timeout"].default, 300)
        self.assertEqual(build_arg_parser().parse_args(["--ai-timeout", "45"]).ai_timeout, 45)

    def test_model_discovery_keeps_short_timeout(self):
        with StubAI() as stub:
            self.configure(stub)
            with patch("novel_studio.ai.remote_models", return_value=[]) as remote:
                self.service.list_ai_models({})
            self.assertEqual(remote.call_args.kwargs["timeout"], 20)

    def test_response_after_twenty_seconds_is_kept_as_candidate(self):
        # Deliberately exceed the previous real 20-second socket timeout.
        with StubAI(delay=21, content="超过旧超时阈值后返回的完整候选。") as stub:
            self.configure(stub)
            before = self.fresh_chapter(1)
            started = time.monotonic()
            result = self.generate()
            self.assertGreaterEqual(time.monotonic() - started, 20)
            self.assertEqual(result["content"], stub.content)
            self.assertEqual(len(stub.requests), 1)
            self.assertEqual(self.fresh_chapter(1)["content"], before["content"])
            candidates = self.service.list_candidates(self.pid, before["id"])["candidates"]
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["status"], "pending")

    def test_upstream_timeout_does_not_retry_or_change_draft(self):
        for status in (408, 504):
            with self.subTest(status=status), StubAI(status=status) as stub:
                self.configure(stub)
                before = self.fresh_chapter(1)
                with self.assertRaises(ApiError) as caught:
                    self.generate()
                error = caught.exception
                self.assertIn(f"HTTP {status}", error.message)
                self.assertIn("未自动重试", error.message)
                self.assertEqual(error.details["source"], "upstream")
                self.assertEqual(len(stub.requests), 1)
                self.assertEqual(self.fresh_chapter(1), before)
                self.assertEqual(self.service.list_candidates(self.pid, before["id"])["candidates"], [])

    def test_wrapped_timeout_explains_threshold_without_leaking_key(self):
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError(TimeoutError("local-test-secret"))):
            with self.assertRaises(ApiError) as caught:
                ai.remote_generate(base_url="http://localhost/v1", model="test",
                                   api_key="local-test-secret", prompt="test", timeout=300)
        self.assertIn("300", caught.exception.message)
        self.assertIn("未修改草稿", caught.exception.message)
        self.assertNotIn("local-test-secret", str(caught.exception.to_payload()))
        self.assertEqual(caught.exception.details["source"], "client")

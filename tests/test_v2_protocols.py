"""真实本机 HTTP：三种协议、分页、列表持久化与六阶/样本调用分发。"""
import json
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from novel_studio.errors import ApiError
from novel_studio.v2 import agent_memory, upstream
from tests.helpers import DemoTestCase, prepared_memory_factory


class ProtocolHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        stub = self.server.stub
        stub.requests.append((self.path, dict(self.headers), None))
        if stub.fail:
            return self.reply(401, {"error": "secret-do-not-echo"})
        query = parse_qs(urlsplit(self.path).query)
        if stub.protocol == "gemini":
            if query.get("pageToken"):
                return self.reply(200, {"models": [{"name": "models/model-b", "supportedGenerationMethods": ["generateContent"]}]})
            return self.reply(200, {"models": [
                {"name": "models/model-a", "supportedGenerationMethods": ["generateContent", "countTokens"]},
                {"name": "models/embedding", "supportedGenerationMethods": ["embedContent"]},
            ], "nextPageToken": "page-two"})
        if stub.protocol == "anthropic":
            if query.get("after_id"):
                return self.reply(200, {"data": [{"id": "model-b"}], "has_more": False})
            return self.reply(200, {"data": [{"id": "model-a"}], "has_more": True, "last_id": "model-a"})
        return self.reply(200, {"data": [{"id": "model-a"}, {"id": "model-b"}, {"id": "model-a"}]})

    def do_POST(self):
        stub = self.server.stub
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        stub.requests.append((self.path, dict(self.headers), body))
        if stub.protocol == "anthropic":
            return self.reply(200, {"model": "model-a", "content": [
                {"type": "thinking", "thinking": "not public output"}, {"type": "text", "text": "上游实际正文"}],
                "usage": {"input_tokens": 10, "output_tokens": 20}})
        if stub.protocol == "gemini":
            return self.reply(200, {"modelVersion": "model-a", "candidates": [{"content": {"parts": [
                {"thought": True, "text": "not public output"}, {"text": "上游实际正文"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 20, "totalTokenCount": 30}})
        return self.reply(200, {"choices": [{"message": {"content": "上游实际正文"}}],
                                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}})

    def reply(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class ProtocolServer:
    def __init__(self, protocol):
        self.protocol, self.requests, self.fail = protocol, [], False

    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ProtocolHandler)
        self.server.stub = self
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class ProtocolTests(DemoTestCase):
    def provider(self, stub):
        return self.service.v2.create_provider({"name": stub.protocol, "base_url": stub.base,
            "protocol": stub.protocol, "api_key": "private-test-secret", "mode": "remote", "timeout": 5})["provider"]

    def test_three_protocols_discovery_generation_and_headers(self):
        for protocol in upstream.PROTOCOLS:
            with self.subTest(protocol=protocol), ProtocolServer(protocol) as stub:
                provider = self.provider(stub)
                models = self.service.v2.provider_models(provider["id"])
                self.assertEqual([m["id"] for m in models["models"]], ["model-a", "model-b"])
                result = self.service.v2.test_provider(provider["id"], {"model": "model-a"})
                self.assertEqual(result["output"], "上游实际正文")
                self.assertTrue(result["usage"])
                path, headers, body = stub.requests[-1]
                headers = {k.lower(): v for k, v in headers.items()}
                if protocol == "anthropic":
                    self.assertEqual(path, "/v1/messages")
                    self.assertEqual(headers["x-api-key"], "private-test-secret")
                    self.assertEqual(headers["anthropic-version"], "2023-06-01")
                    self.assertEqual(body["system"], "你是连通性测试助手。")
                    self.assertGreater(body["max_tokens"], 0)
                    self.assertEqual(result["usage"], {"input_tokens": 10, "output_tokens": 20})
                elif protocol == "gemini":
                    self.assertEqual(path, "/v1beta/models/model-a:generateContent")
                    self.assertEqual(headers["x-goog-api-key"], "private-test-secret")
                    self.assertIn("systemInstruction", body)
                    self.assertEqual(body["contents"][0]["parts"][0]["text"], "只回复 OK。")
                else:
                    self.assertEqual(path, "/v1/chat/completions")
                    self.assertEqual(headers["authorization"], "Bearer private-test-secret")
                    self.assertEqual(body["model"], "model-a")
                self.assertNotIn("private-test-secret", path)
                if protocol != "openai-chat":
                    self.assertNotIn("authorization", headers)

    def test_explicit_output_budget_is_forwarded_to_each_protocol(self):
        for protocol in upstream.PROTOCOLS:
            with self.subTest(protocol=protocol), ProtocolServer(protocol) as stub:
                upstream.chat_completion(base_url=stub.base, api_key="local-budget-fixture",
                    protocol=protocol, model="model-a", system_prompt="规则", prompt="正文",
                    timeout=5, temperature=.5, max_output_tokens=1234)
                body = stub.requests[-1][2]
                self.assertEqual(body["generationConfig"]["maxOutputTokens"] if protocol == "gemini"
                                 else body["max_tokens"], 1234)

    def test_usage_retains_cache_and_reasoning_details_without_double_counting(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 40,
                 "prompt_tokens_details": {"cached_tokens": 80},
                 "completion_tokens_details": {"reasoning_tokens": 20}}
        self.assertEqual(upstream._usage({"usage": usage}), usage)

    def test_catalog_survives_reopen_without_upstream_and_is_invalidated(self):
        from novel_studio.service import Service

        with ProtocolServer("anthropic") as stub:
            provider = self.provider(stub)
            self.service.v2.provider_models(provider["id"])
            calls = len(stub.requests)
            self.service.close()
            self.service = Service(self.data_dir)
            data = self.service.v2.list_providers()
            self.assertEqual(len(stub.requests), calls)
            self.assertEqual(len(data["model_catalogs"][provider["id"]]["models"]), 2)
            self.service.v2.update_provider(provider["id"], {"name": "新名字"})
            self.assertIn(provider["id"], self.service.v2.list_providers()["model_catalogs"])
            self.service.v2.update_provider(provider["id"], {"protocol": "gemini"})
            self.assertNotIn(provider["id"], self.service.v2.list_providers()["model_catalogs"])

    def test_failed_refresh_preserves_previous_successful_catalog(self):
        with ProtocolServer("gemini") as stub:
            provider = self.provider(stub)
            self.service.v2.provider_models(provider["id"])
            before = self.service.v2.list_providers()["model_catalogs"]
            stub.fail = True
            with self.assertRaises(ApiError) as error:
                self.service.v2.provider_models(provider["id"])
            self.assertNotIn("secret-do-not-echo", str(error.exception))
            self.assertEqual(before, self.service.v2.list_providers()["model_catalogs"])

    def test_actual_six_stage_and_sample_requests_use_selected_protocol(self):
        reader = patch.object(agent_memory, 'MemorySession', side_effect=prepared_memory_factory(agent_memory.MemorySession))
        reader.start()
        self.addCleanup(reader.stop)
        cid = self.chapter()["id"]
        for protocol in ("anthropic", "gemini"):
            with self.subTest(protocol=protocol), ProtocolServer(protocol) as stub:
                provider = self.provider(stub)
                self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": "model-a"}
                    for node in ("skeleton", "rhetoric")}})
                run = self.service.v2.start_run(self.pid, cid, {"node_id": "skeleton", "sequence": False})["run"]
                self.service.v2.engine.wait(run["id"], timeout=5)
                self.assertEqual(self.service.v2.get_run(self.pid, cid, run["id"])["run"]["status"], "completed")
                sample_run = self.service.v2.start_sample_generation(self.pid, cid, {"kind": "style", "count": 1, "instruction": "克制"})["run"]
                deadline = time.monotonic() + 5
                while self.service.v2.get_sample_run(self.pid, cid, sample_run["id"])["run"]["status"] == "running" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(self.service.v2.get_sample_run(self.pid, cid, sample_run["id"])["run"]["status"], "completed")
                posts = [entry for entry in stub.requests if entry[2] is not None]
                self.assertEqual(len(posts), 2)
                if protocol == "anthropic":
                    self.assertTrue(all(path.endswith("/messages") for path, _, _ in posts))
                else:
                    self.assertTrue(posts[0][0].endswith(":streamGenerateContent?alt=sse"))
                    self.assertTrue(posts[1][0].endswith(":generateContent"))

    def test_full_endpoint_input_does_not_duplicate_paths(self):
        self.assertEqual(upstream._api_base("https://example.test/prefix/v1/chat/completions", "openai-chat"), "https://example.test/prefix/v1")
        self.assertEqual(upstream._api_base("https://example.test/v1/messages", "anthropic"), "https://example.test/v1")
        self.assertEqual(upstream._api_base("https://example.test/v1beta/models", "gemini"), "https://example.test/v1beta")

    def test_clear_routes_actually_removes_saved_assignments(self):
        with ProtocolServer("openai-chat") as stub:
            provider = self.provider(stub)
            route = {"provider_id": provider["id"], "model": "model-a"}
            self.service.v2.put_routes({"routes": {"skeleton": route, "voice": route}})
            self.service.v2.put_routes({"routes": {"scene": route}})
            self.assertEqual(len(self.service.v2.list_providers()["routes"]), 3)
            self.assertEqual(self.service.v2.put_routes({"routes": {}, "replace": True})["routes"], {})

    def test_truncated_outputs_are_rejected_for_all_protocols(self):
        responses = {
            "openai-chat": {"choices": [{"message": {"content": "半段正文"}, "finish_reason": "length"}]},
            "anthropic": {"content": [{"type": "text", "text": "半段正文"}], "stop_reason": "max_tokens"},
            "gemini": {"candidates": [{"content": {"parts": [{"text": "半段正文"}]}, "finishReason": "MAX_TOKENS"}]},
        }
        for protocol, payload in responses.items():
            with self.subTest(protocol=protocol), patch.object(upstream, "_request_json", return_value=(payload, 0.1)):
                with self.assertRaises(ApiError) as error:
                    upstream.chat_completion(base_url="http://127.0.0.1:9", api_key="local-fixture", model="fixture",
                        protocol=protocol, system_prompt="fixture", prompt="fixture", timeout=1, temperature=0.1)
                self.assertEqual(error.exception.details["content"], "半段正文")


if __name__ == "__main__":
    unittest.main()

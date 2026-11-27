"""v0.2 真实 HTTP：/api/v2 路由、同源保护、运行/工作流/日志与错误形状。"""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from tests.helpers import HttpTestCase

NODES = ["skeleton", "action", "scene", "rhetoric", "voice", "final", "actor", "judge"]


class V2HttpTests(HttpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider(
            {"name": "演示上游", "base_url": "", "mode": "demo", "protocol": "openai-chat"}
        )["provider"]
        self.service.v2.put_routes(
            {"routes": {node: {"provider_id": provider["id"], "model": "demo-local"} for node in NODES}}
        )

    def wait_run(self, run_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        path = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/runs/{run_id}"
        while time.monotonic() < deadline:
            status, _, body = self.json_request("GET", path)
            self.assertEqual(status, 200, body)
            if body["run"]["status"] != "running":
                return body["run"]
            time.sleep(0.02)
        raise AssertionError("HTTP 运行超时")

    def wait_sample_run(self, run_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        path = (
            f"/api/v2/projects/{self.pid}/chapters/{self.cid}"
            f"/samples/runs/{run_id}"
        )
        while time.monotonic() < deadline:
            status, _, body = self.json_request("GET", path)
            self.assertEqual(status, 200, body)
            if body["run"]["status"] != "running":
                return body["run"]
            time.sleep(0.02)
        raise AssertionError("样本 HTTP 运行超时")

    # ------------------------------------------------------------------
    def test_health_and_provider_payload_do_not_leak_key(self) -> None:
        status, headers, body = self.json_request("GET", "/api/v2/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "version": "0.4.0"})
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertNotIn("access-control-allow-origin", headers)
        status, _, body = self.json_request("GET", "/api/v2/providers")
        self.assertEqual(status, 200)
        self.assertNotIn("api_key", body["providers"][0])
        self.assertEqual(len(body["routes"]), 8)

    def test_agent_memory_routes_list_and_create_rules(self):
        base = f"/api/v2/projects/{self.pid}/agent-memory"
        status, _, payload = self.json_request("GET", base)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["entries"], [])
        status, _, payload = self.json_request("POST", base + "/rules", {"title": "御剑规则", "content": "御剑必须消耗灵力。", "triggers": ["御剑"]})
        self.assertEqual(status, 200, payload)
        rule = payload["entries"][0]
        self.assertEqual(rule["kind"], "rule")
        status, _, payload = self.json_request("GET", base)
        self.assertEqual(status, 200)
        self.assertEqual(payload["entries"][0]["id"], rule["id"])

    def test_cross_origin_write_is_rejected(self) -> None:
        status, _, body = self.json_request(
            "POST",
            "/api/v2/providers",
            {"name": "x", "base_url": "", "mode": "demo", "protocol": "openai-chat"},
            headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "CROSS_ORIGIN_WRITE")
        status, _, body = self.json_request(
            "POST",
            "/api/v2/providers",
            {"name": "x", "base_url": "", "mode": "demo", "protocol": "openai-chat"},
            headers={"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(status, 200, body)

    def test_observation_logs_require_scope_and_omit_prompt_payload(self):
        from novel_studio.v2 import store

        with self.service.db.tx() as conn:
            store.insert_log(conn, project_id=self.pid, chapter_id=self.cid, run_id="test-observation",
                node_id="scene", output="正文", reasoning="摘要", system_prompt="系统原文", prompt="完整输入",
                observation={"transport": "stream"})
        status, _, _ = self.json_request("GET", "/api/v2/logs?observation_only=1")
        self.assertEqual(status, 422)
        scope = f"project_id={self.pid}&chapter_id={self.cid}&run_id=test-observation"
        status, _, payload = self.json_request("GET", "/api/v2/logs?observation_only=1&" + scope)
        self.assertEqual(status, 200)
        item = payload["logs"][0]
        self.assertEqual((item["reasoning"], item["output"]), ("摘要", "正文"))
        self.assertEqual((item["prompt"], item["system_prompt"]), ("", ""))
        _, _, original = self.json_request("GET", "/api/v2/logs?" + scope)
        self.assertEqual(original["logs"][0]["prompt"], "完整输入")
        _, _, other = self.json_request("GET", "/api/v2/logs?observation_only=1&" + scope.replace(self.cid, self.chapter(2)["id"]))
        self.assertEqual(other["logs"], [])

    def test_delete_provider_http_confirmation_and_same_origin(self) -> None:
        provider = self.service.v2.list_providers()["providers"][0]
        path = "/api/v2/providers/" + provider["id"]
        status, _, _ = self.json_request("DELETE", path, {"confirm": True}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.json_request("DELETE", path, {})
        self.assertEqual(status, 422)
        status, _, body = self.json_request("DELETE", path, {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["deleted"])
        self.assertEqual(len(body["cleared_nodes"]), 8)
        status, _, _ = self.json_request("DELETE", path, {"confirm": True})
        self.assertEqual(status, 404)

    def test_workflow_put_get_and_stale_detection(self) -> None:
        status, _, body = self.json_request(
            "GET", f"/api/v2/projects/{self.pid}/chapters/{self.cid}/workflow"
        )
        self.assertEqual(status, 200)
        workflow = body
        revision = workflow["revision"]
        status, _, body = self.json_request(
            "PUT",
            f"/api/v2/projects/{self.pid}/chapters/{self.cid}/workflow",
            {"expected_revision": revision, "settings": {"max_calls": 5}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["revision"], revision + 1)
        self.assertEqual(body["settings"]["max_calls"], 5)
        status, _, body = self.json_request(
            "PUT",
            f"/api/v2/projects/{self.pid}/chapters/{self.cid}/workflow",
            {"expected_revision": revision, "settings": {"max_calls": 4}},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "STALE_REVISION")

    def test_run_over_http_pause_then_continue_and_logs(self) -> None:
        path = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/runs"
        status, _, body = self.json_request(
            "POST", path, {"node_id": "skeleton", "sequence": True}
        )
        self.assertEqual(status, 200, body)
        run_id = body["run"]["id"]
        paused = self.wait_run(run_id)
        self.assertEqual(paused["status"], "paused")
        status, _, body = self.json_request(
            "POST", path, {"node_id": "action", "sequence": True}
        )
        self.assertEqual(status, 200, body)
        done = self.wait_run(body["run"]["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 7)
        status, _, body = self.json_request(
            "GET", f"/api/v2/projects/{self.pid}/chapters/{self.cid}/runs"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["runs"]), 2)
        status, _, body = self.json_request(
            "GET", f"/api/v2/logs?project_id={self.pid}&chapter_id={self.cid}&status=completed"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(body["logs"]), 8)
        self.assertTrue(all(log["prompt"] for log in body["logs"]))
        # 过滤不合法直接 422，不静默忽略
        status, _, body = self.json_request("GET", "/api/v2/logs?status=bogus")
        self.assertEqual(status, 422)

    def test_cancel_paused_run_over_http(self) -> None:
        path = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/runs"
        status, _, body = self.json_request(
            "POST", path, {"node_id": "skeleton", "sequence": True}
        )
        run_id = body["run"]["id"]
        self.wait_run(run_id)
        status, _, body = self.json_request("POST", f"{path}/{run_id}/cancel")
        self.assertEqual(status, 200)
        self.assertEqual(body["run"]["status"], "cancelled")

    def test_automatic_run_without_node_id_and_complete_rejection(self):
        path = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/runs"
        status, _, body = self.json_request("POST", path, {"automatic": True})
        self.assertEqual(status, 200, body)
        done = self.wait_run(body["run"]["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 8)
        status, _, body = self.json_request("POST", path, {"automatic": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "AUTO_ALREADY_COMPLETE")
        status, _, body = self.json_request("POST", path, {"automatic": "yes"})
        self.assertEqual(status, 422)

    def test_manual_artifact_and_decision_over_http(self) -> None:
        base = f"/api/v2/projects/{self.pid}/chapters/{self.cid}"
        status, _, body = self.json_request("GET", f"{base}/workflow")
        revision = body["revision"]
        status, _, body = self.json_request(
            "POST",
            f"{base}/artifacts",
            {"node_id": "skeleton", "content": "人工骨架", "expected_revision": revision},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["revision"], revision + 1)
        self.assertEqual(body["artifact"]["mode"], "manual")

    def test_samples_http_manual_generate_and_cancel(self) -> None:
        from novel_studio.v2 import samples as samples_mod

        base = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/samples"
        status, _, body = self.json_request(
            "POST",
            base,
            {"kind": "style", "content": "作者导入的文风样本。", "title": "自导入"},
        )
        self.assertEqual(status, 200, body)
        sample_id = body["sample"]["id"]
        status, _, body = self.json_request("GET", base)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["samples"]), 1)
        status, _, body = self.json_request(
            "GET", f"/api/v2/projects/{self.pid}/chapters/{self.cid}/workflow"
        )
        revision = body["revision"]
        status, _, body = self.json_request(
            "POST",
            f"{base}/{sample_id}/select",
            {"selected": True, "expected_revision": revision},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["selection"]["style_sample"], "作者导入的文风样本。")

        real_demo = samples_mod._demo_sample

        def slow_demo(*args, **kwargs):
            time.sleep(0.5)
            return real_demo(*args, **kwargs)

        with mock.patch.object(samples_mod, "_demo_sample", side_effect=slow_demo):
            status, _, body = self.json_request(
                "POST", f"{base}/generate", {"kind": "voice", "character": "沈砚", "count": 2}
            )
            self.assertEqual(status, 200, body)
            run_id = body["run"]["id"]
            self.assertEqual(body["run"]["character"], "沈砚")
            time.sleep(0.1)
            status, _, body = self.json_request(
                "POST", f"{base}/runs/{run_id}/cancel", {}
            )
            self.assertEqual(status, 200, body)
            self.assertIn(body["run"]["status"], {"running", "cancelled"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status, _, body = self.json_request("GET", f"{base}/runs/{run_id}")
                if body["run"]["status"] != "running":
                    break
                time.sleep(0.02)
        self.assertEqual(body["run"]["status"], "cancelled")

    def _remote_voice_provider(self, base_url: str) -> dict:
        return self.service.v2.create_provider(
            {
                "name": "失败上游",
                "base_url": base_url,
                "api_key": "sk-http-failure-secret",
                "protocol": "openai-chat",
                "mode": "remote",
                "timeout": 5,
            }
        )["provider"]

    def _generate_one_voice_over_http(self, provider_id: str) -> dict:
        base = f"/api/v2/projects/{self.pid}/chapters/{self.cid}/samples"
        self.service.v2.put_routes(
            {"routes": {"voice": {"provider_id": provider_id, "model": "broken-model"}}}
        )
        status, _, body = self.json_request(
            "POST",
            f"{base}/generate",
            {"kind": "voice", "character": "沈砚", "count": 1},
        )
        self.assertEqual(status, 200, body)
        run = self.wait_sample_run(body["run"]["id"])
        self.assertEqual(run["status"], "failed")
        status, _, body = self.json_request(
            "GET", f"/api/v2/logs?run_id={run['id']}"
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(len(body["logs"]), 1)
        return body["logs"][0]

    def test_sample_http_upstream_failure_logs_request_context(self) -> None:
        from tests.test_v2_providers import StubProviderServer

        with StubProviderServer(status=500) as stub:
            provider = self._remote_voice_provider(stub.base_url)
            log = self._generate_one_voice_over_http(provider["id"])
        self.assertEqual(log["status"], "failed")
        self.assertEqual(log["provider_name"], "失败上游")
        self.assertEqual(log["model"], "broken-model")
        self.assertGreaterEqual(log["elapsed_seconds"], 0.0)
        self.assertTrue(log["system_prompt"], log)
        self.assertTrue(log["prompt"], log)
        self.assertIn("声线", log["system_prompt"])
        self.assertIn("沈砚", log["prompt"])
        self.assertIn("HTTP 500", log["error"])
        self.assertNotIn("sk-http-failure-secret", log["error"])
        self.assertNotIn("sk-http-failure-secret", log["prompt"])
        self.assertNotIn("sk-http-failure-secret", log["system_prompt"])

    def test_sample_http_invalid_empty_content_is_preserved(self) -> None:
        from tests.test_v2_providers import StubProviderServer

        with StubProviderServer(status=200, content="   ") as stub:
            provider = self._remote_voice_provider(stub.base_url)
            log = self._generate_one_voice_over_http(provider["id"])
        self.assertEqual(log["status"], "failed")
        self.assertIn("空内容", log["error"])
        # 上游实际返回的空白内容必须保留在失败日志中，而不是丢成空字符串。
        self.assertEqual(log["output"], "   ")

    def test_unknown_route_and_method(self) -> None:
        status, _, body = self.json_request("GET", "/api/v2/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "NOT_FOUND")
        status, headers, body = self.json_request("DELETE", "/api/v2/health")
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("allow", ""))
        status, _, body = self.json_request(
            "POST", "/api/v2/providers", body=b"{not json"
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "BAD_REQUEST")

    def test_recover_final_endpoint_revalidates_without_calling_upstream(self):
        from novel_studio.v2 import graph, prompts

        base = f"/api/v2/projects/{self.pid}/chapters/{self.cid}"
        for node in graph.plan_nodes(graph.default_graph(), "skeleton", True)[:-1]:
            wf = self.service.v2.get_workflow(self.pid, self.cid)
            content = json.dumps({"summary": "无重大问题", "issues": []}) if node in {"actor", "judge"} else "她只允一夜。钥匙收回了。"
            self.service.v2.add_artifact(self.pid, self.cid, {"node_id": node, "content": content, "expected_revision": wf["revision"]})
        provider = self.service.v2.create_provider({"name": "恢复HTTP夹具", "base_url": "http://127.0.0.1:9/v1", "mode": "remote", "protocol": "openai-chat", "api_key": "fixture"})["provider"]
        self.service.v2.put_routes({"routes": {"final": {"provider_id": provider["id"], "model": "fixture-final"}}})
        payload = {"content": "她只允一夜。钥匙收回了。", "checks": [
            {"item": key, "status": "checked", "note": "受控核对", "evidence": ["她只允一夜。", "钥匙收回了。"]}
            for key in prompts.FINAL_CHECKS], "decision_coverage": []}
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": json.dumps(payload, ensure_ascii=False)}), \
             mock.patch.object(prompts, "parse_final", side_effect=ValueError("旧校验器不接受多处引文")):
            status, _, data = self.json_request("POST", base + "/runs", {"node_id": "final"})
            self.assertEqual(status, 200)
            run = self.wait_run(data["run"]["id"])
        self.assertEqual(run["status"], "failed")
        path = base + "/runs/" + run["id"] + "/recover-final"
        revision = self.service.v2.get_workflow(self.pid, self.cid)["revision"]
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion") as called:
            status, _, _ = self.json_request("POST", path, {"expected_revision": revision}, headers={"Origin": "https://evil.example"})
            self.assertEqual(status, 403)
            status, _, data = self.json_request("POST", path, {"expected_revision": revision})
        called.assert_not_called()
        self.assertEqual(status, 200, data)
        self.assertEqual(data["artifact"]["content"], payload["content"])
        self.assertEqual(data["runs"][-1]["calls"], 0)


if __name__ == "__main__":
    unittest.main()

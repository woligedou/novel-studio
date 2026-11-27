from __future__ import annotations

import json
import unittest

from tests.helpers import DemoTestCase, HttpTestCase


class HealthAndSecurityTests(HttpTestCase):
    def test_health(self) -> None:
        status, headers, data = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "version": "0.1.0"})
        self.assertIn("application/json", headers["content-type"])
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertIn("content-security-policy", headers)
        self.assertNotIn("access-control-allow-origin", headers)

    def test_bootstrap_does_not_expose_api_key(self) -> None:
        status, _headers, data = self.json_request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertIn("projects", data)
        self.assertEqual(data["active_project_id"], self.pid)
        self.assertNotIn("api_key", data["ai"])
        self.assertFalse(data["ai"]["has_api_key"])

    def test_launcher_identity_is_stable_for_one_app_and_contains_no_private_data(self):
        import os
        from novel_studio.http_api import App
        status, _headers, first = self.json_request('GET','/api/launcher-instance')
        self.assertEqual(status,200)
        self.assertEqual(set(first),{'instance_id','pid'})
        self.assertEqual(first['pid'],os.getpid())
        self.assertEqual(len(first['instance_id']),32)
        self.assertEqual(self.json_request('GET','/api/launcher-instance')[2],first)
        self.assertNotEqual(App(self.service).launcher_instance_id,first['instance_id'])

    def test_cross_origin_writes_are_rejected(self) -> None:
        payload = {"title": "跨源创建"}
        status, headers, data = self.json_request(
            "POST",
            "/api/projects",
            payload,
            headers={
                "Origin": "http://evil.example",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "CROSS_ORIGIN_WRITE")
        # 失败请求不产生作品。
        self.assertEqual(len(self.service.list_projects()["projects"]), 1)
        # 也绝不返回 CORS 放行头。
        self.assertNotIn("access-control-allow-origin", headers)

        status, _headers, data = self.json_request(
            "POST",
            "/api/projects",
            payload,
            headers={"Sec-Fetch-Site": "cross-site", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "CROSS_ORIGIN_WRITE")

        status, _headers, data = self.json_request(
            "POST",
            "/api/projects",
            payload,
            headers={"Origin": "null", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 403)

    def test_same_origin_write_is_allowed(self) -> None:
        origin = f"http://127.0.0.1:{self.port}"
        status, _headers, data = self.json_request(
            "POST",
            "/api/projects",
            {"title": "同源创建"},
            headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["title"], "同源创建")

    def test_bad_host_is_rejected(self) -> None:
        response = self.app.dispatch("GET", "/api/health", {"Host": "evil.example"}, b"")
        self.assertEqual(response.status, 403)
        payload = json.loads(response.body.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "BAD_HOST")

    def test_error_shape_and_statuses(self) -> None:
        status, _headers, data = self.json_request("GET", "/api/projects/proj_missing")
        self.assertEqual(status, 404)
        self.assertEqual(set(data["error"]), {"code", "message", "details"})
        self.assertEqual(data["error"]["code"], "PROJECT_NOT_FOUND")

        status, _headers, data = self.json_request("GET", "/api/does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "NOT_FOUND")

        status, headers, data = self.json_request("DELETE", "/api/health")
        self.assertEqual(status, 405)
        self.assertEqual(data["error"]["code"], "METHOD_NOT_ALLOWED")
        self.assertEqual(headers["allow"], "GET")

        status, _headers, data = self.request(
            "POST",
            "/api/projects",
            headers={"Content-Type": "application/json"},
            body=b"{not json",
        )
        self.assertEqual(status, 400)
        payload = json.loads(data.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "BAD_REQUEST")


class ApiFlowTests(HttpTestCase):
    def test_project_chapter_check_commit_flow_over_http(self) -> None:
        status, _headers, project = self.json_request("POST", "/api/projects", {"title": "HTTP 流程"})
        self.assertEqual(status, 201)
        pid = project["id"]

        status, _headers, data = self.json_request("GET", f"/api/projects/{pid}")
        self.assertEqual(status, 200)
        self.assertEqual(data["chapters"], [])

        status, _headers, chapter = self.json_request(
            "POST", f"/api/projects/{pid}/chapters", {"title": "第一章", "plan": "计划"}
        )
        self.assertEqual(status, 201)
        self.assertEqual(chapter["number"], 1)

        status, _headers, saved = self.json_request(
            "PUT",
            f"/api/projects/{pid}/chapters/{chapter['id']}",
            {"expected_revision": chapter["revision"], "content": "第一章的正文。"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["revision"], 1)

        status, _headers, data = self.json_request(
            "PUT",
            f"/api/projects/{pid}/chapters/{chapter['id']}",
            {"expected_revision": chapter["revision"], "content": "过期保存"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "STALE_REVISION")
        self.assertEqual(data["error"]["details"]["actual_revision"], 1)

        status, _headers, check = self.json_request(
            "POST",
            f"/api/projects/{pid}/chapters/{chapter['id']}/check",
            {"expected_revision": saved["revision"]},
        )
        self.assertEqual(status, 200)
        self.assertIn(check["verdict"], {"clean", "issues_found", "insufficient"})
        self.assertEqual(check["chapter_id"], chapter["id"])

        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{pid}/chapters/{chapter['id']}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["check"]["id"], check["id"])

        status, _headers, data = self.json_request(
            "POST",
            f"/api/projects/{pid}/chapters/{chapter['id']}/commit",
            {
                "expected_revision": saved["revision"],
                "check_id": check["id"],
                "idempotency_key": "http-idem",
                "acknowledge_insufficient": True,
                "acknowledgement_reason": "本地 HTTP 流程测试：标注尚未整理。",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["readiness"], "ready")
        self.assertIn("world_revision", data)

    def test_export_and_report_headers(self) -> None:
        status, headers, raw = self.request("GET", f"/api/projects/{self.pid}/export")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers["content-type"])
        self.assertIn("filename*=UTF-8''", headers["content-disposition"])
        self.assertIn("attachment;", headers["content-disposition"])
        text = raw.decode("utf-8")
        self.assertIn(f"# {self.project['title']}", text)
        self.assertIn("雾灯镇", text)

        status, headers, raw = self.request("GET", f"/api/projects/{self.pid}/report")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers["content-type"])
        self.assertNotIn("content-disposition", headers)
        self.assertIn("检查报告", raw.decode("utf-8"))

    def test_memory_endpoint(self) -> None:
        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{self.pid}/memory?chapter=1&holder=shen"
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["holder"], "shen")
        self.assertEqual(data["facts"], [])
        self.assertTrue(data["units"])

        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{self.pid}/memory?chapter=1&holder=nobody"
        )
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "MEMORY_HOLDER_NOT_FOUND")

        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{self.pid}/memory?chapter=abc"
        )
        self.assertEqual(status, 422)

        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{self.pid}/memory"
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["chapter"], 3)

    def test_ai_settings_put_and_get(self) -> None:
        status, _headers, data = self.json_request(
            "PUT",
            "/api/settings/ai",
            {"mode": "demo", "model": "my-demo", "api_key": "sk-very-secret"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["has_api_key"])
        self.assertNotIn("api_key", data)
        self.assertNotIn("sk-very-secret", json.dumps(data, ensure_ascii=False))

        status, _headers, data = self.json_request("GET", "/api/settings/ai")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "demo")
        self.assertTrue(data["has_api_key"])

    def test_demo_generate_over_http_returns_candidate(self) -> None:
        self.service.put_ai_settings({"mode": "demo", "model": ""})
        chapter = self.chapter(1)
        status, _headers, candidate = self.json_request(
            "POST",
            f"/api/projects/{self.pid}/chapters/{chapter['id']}/generate",
            {"expected_revision": chapter["revision"], "task": "draft", "instruction": "写"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(candidate["demo"])
        self.assertTrue(candidate["content"].startswith("【演示生成"))

        status, _headers, data = self.json_request(
            "GET", f"/api/projects/{self.pid}/chapters/{chapter['id']}/candidates"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(data["candidates"]), 1)
        self.assertEqual(data["candidates"][0]["id"], candidate["candidate_id"])


class StaticHttpTests(HttpTestCase):
    def setUp(self) -> None:
        DemoTestCase.setUp(self)
        self.web_dir = self.data_dir / "webdist"
        (self.web_dir / "assets").mkdir(parents=True)
        (self.web_dir / "index.html").write_text(
            "<!doctype html><html><body>前端测试页</body></html>", encoding="utf-8"
        )
        (self.web_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
        self._start_server(self.web_dir)

    def test_serves_built_frontend_and_spa_fallback(self) -> None:
        status, headers, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn("前端测试页", raw.decode("utf-8"))

        status, headers, raw = self.request("GET", "/assets/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["content-type"])

        # 无扩展名的前端路由回退到 index.html。
        status, _headers, raw = self.request("GET", "/projects/abc")
        self.assertEqual(status, 200)
        self.assertIn("前端测试页", raw.decode("utf-8"))

        # 缺失的静态资源必须 404，不能伪造 index。
        status, _headers, raw = self.request("GET", "/assets/missing.js")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()

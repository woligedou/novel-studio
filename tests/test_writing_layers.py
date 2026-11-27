from __future__ import annotations

import json
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.service import Service
from tests.helpers import DemoTestCase
from tests.test_ai import StubAI


class WritingLayerTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.service.put_ai_settings({"mode": "demo"})
        self.cid = self.chapter(1)["id"]

    def generate(self, task="draft", parent=None):
        payload = {"task": task, "expected_revision": self.fresh_chapter(1)["revision"], "instruction": "测试本层"}
        if parent:
            payload["parent_candidate_id"] = parent
        return self.service.generate(self.pid, self.cid, payload)

    def history(self):
        return self.service.list_candidates(self.pid, self.cid)["candidates"]

    def test_all_layers_keep_inputs_outputs_and_parent_chain_after_restart(self):
        before = self.fresh_chapter(1)
        parent = None
        outputs = []
        for task in ("draft", "expand", "deepen", "polish"):
            result = self.generate(task, parent)
            record = self.history()[0]
            self.assertEqual(record["task"], task)
            self.assertEqual(record["trace"]["parent_candidate_id"], parent)
            self.assertEqual(record["trace"]["input_content"], outputs[-1] if outputs else "")
            if outputs:
                self.assertEqual(record["trace"]["original_content"], outputs[0])
            self.assertIn("演示", result["content"])
            outputs.append(result["content"])
            parent = result["candidate_id"]
        self.assertEqual(self.fresh_chapter(1), before)
        saved = self.history()
        self.service.close()
        self.service = Service(self.data_dir)
        self.assertEqual(self.history(), saved)

    def test_skip_and_branch_preserve_existing_versions(self):
        first = self.generate()
        a = self.generate("polish", first["candidate_id"])
        b = self.generate("expand", first["candidate_id"])
        self.assertNotEqual(a["candidate_id"], b["candidate_id"])
        self.assertEqual(len(self.history()), 3)
        for row in self.history()[:2]:
            self.assertEqual(row["trace"]["input_content"], first["content"])

    def test_missing_wrong_stage_discarded_and_cross_chapter_parents_rejected(self):
        first = self.generate()
        second = self.generate("polish", first["candidate_id"])
        for task, parent in (("expand", None), ("expand", second["candidate_id"]), ("draft", first["candidate_id"])):
            with self.subTest(task=task, parent=parent), self.assertRaises(ApiError):
                self.generate(task, parent)
        with self.assertRaises(ApiError):
            self.service.generate(self.pid, self.chapter(2)["id"], {"task": "expand", "expected_revision": 0,
                "instruction": "", "parent_candidate_id": first["candidate_id"]})
        self.service.discard_candidate(self.pid, self.cid, first["candidate_id"])
        with self.assertRaises(ApiError):
            self.generate("expand", first["candidate_id"])
        self.assertEqual(len(self.history()), 2)

    def test_old_records_do_not_invent_trace(self):
        first = self.generate()
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM candidate_traces WHERE candidate_id=?", (first["candidate_id"],))
        self.assertIsNone(self.history()[0]["trace"])
        child = self.generate("polish", first["candidate_id"])
        self.assertEqual(self.history()[0]["trace"]["original_content"], first["content"])
        self.assertTrue(child["content"])

    def test_edited_chapter_invalidates_old_layer_but_keeps_it_readable(self):
        first = self.generate()
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(self.pid, self.cid, {"expected_revision": chapter["revision"], "content": "人工修改"})
        self.assertTrue(self.history()[0]["stale"])
        with self.assertRaises(ApiError):
            self.generate("expand", first["candidate_id"])
        self.assertEqual(len(self.history()), 1)

    def test_remote_receives_real_parent_and_original_and_preserves_failed_layer(self):
        with StubAI(content="首层正文。") as stub:
            self.service.put_ai_settings({"mode": "remote", "base_url": stub.base_url,
                "model": "local-layer-test", "api_key": "secret-not-in-trace"})
            first = self.generate()
            stub.content = "扩写正文。"
            second = self.generate("expand", first["candidate_id"])
            stub.content = "深化正文。"
            self.generate("deepen", second["candidate_id"])
            prompt = stub.requests[-1]["body"]["messages"][1]["content"]
            self.assertIn(first["content"], prompt)
            self.assertIn(second["content"], prompt)
            self.assertEqual(self.history()[0]["trace"]["request_prompt"], prompt)
            self.assertNotIn("secret-not-in-trace", json.dumps(self.history()))
            before = self.history()
            stub.status = 504
            with self.assertRaises(ApiError):
                self.generate("polish", second["candidate_id"])
            self.assertEqual(self.history(), before)
            self.assertEqual(len(stub.requests), 4)

    def test_revise_includes_saved_body(self):
        before = self.fresh_chapter(1)
        self.generate("revise")
        self.assertIn(before["content"], self.history()[0]["trace"]["request_prompt"])

    def test_changed_world_during_response_is_rejected(self):
        def changed(**kwargs):
            with self.service.db.tx() as conn:
                conn.execute("UPDATE projects SET world_revision=world_revision+1 WHERE id=?", (self.pid,))
            return "过期输出"
        with patch("novel_studio.ai.demo_generate", side_effect=changed):
            with self.assertRaises(ApiError) as caught:
                self.generate()
        self.assertEqual(caught.exception.code, "STALE_CONTEXT")
        self.assertEqual(self.history(), [])

    def test_v1_database_upgrade_preserves_rows(self):
        first = self.generate()
        with self.service.db.tx() as conn:
            conn.execute("DROP TABLE candidate_traces")
            conn.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
        self.service.close()
        self.service = Service(self.data_dir)
        self.assertEqual(self.history()[0]["content"], first["content"])
        self.assertIsNone(self.history()[0]["trace"])
        with self.service.db.read() as conn:
            from novel_studio.db import SCHEMA_VERSION

            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], SCHEMA_VERSION)
            self.assertIn("deleted_at", {r["name"] for r in conn.execute("PRAGMA table_info(projects)")})

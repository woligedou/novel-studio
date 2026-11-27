"""Automatic continuation chooses current valid drafts and keeps author gates."""
import json
import threading
import unittest
from unittest import mock

from tests.helpers import DemoTestCase
from tests import test_v2_engine as engine_tests
from novel_studio.errors import ApiError, ai_remote_error
from novel_studio.v2 import graph, prompts, store


class AutomaticTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider({"name": "自动续写测试", "base_url": "", "mode": "demo", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": "demo-local"} for node in graph.NODE_IDS}})

    wait_run = engine_tests.EngineTestCase.wait_run
    workflow = engine_tests.EngineTestCase.workflow

    def automatic(self, **body):
        return self.service.v2.start_run(self.pid, self.cid, {"automatic": True, **body})["run"]

    def add(self, node, content=None):
        if content is None:
            content = json.dumps({"summary": "无重大问题", "issues": []}, ensure_ascii=False) if node in {"actor", "judge"} else node + "稿件。"
        return self.service.v2.add_artifact(self.pid, self.cid, {"node_id": node, "content": content, "expected_revision": self.workflow()["revision"]})["artifact"]

    def settings(self, **settings):
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": self.workflow()["revision"], "settings": settings})

    def seed(self, through):
        for node in graph.plan_nodes(graph.default_graph(), "skeleton", True):
            self.add(node)
            if node == through:
                break

    def test_empty_chapter_runs_whole_chain_without_changing_pause_setting(self):
        self.assertEqual(self.workflow()["automatic_start"]["node_id"], "skeleton")
        self.assertTrue(self.workflow()["settings"]["pause_after_skeleton"])
        run = self.automatic()
        self.assertEqual(run["node_id"], "skeleton")
        done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual(done["calls"], 8)
        wf = self.workflow()
        self.assertEqual([a["node_id"] for a in wf["artifacts"]], graph.plan_nodes(wf["graph"], "skeleton", True))
        self.assertTrue(wf["settings"]["pause_after_skeleton"])
        self.assertTrue(wf["automatic_start"]["complete"])

    def test_plan_advances_through_each_valid_latest_checkpoint(self):
        path = graph.plan_nodes(graph.default_graph(), "skeleton", True)
        for index, node in enumerate(path):
            selection = self.workflow()["automatic_start"]
            self.assertEqual(selection["node_id"], node)
            self.assertEqual(selection["plan"], path[index:])
            self.add(node)
        self.assertTrue(self.workflow()["automatic_start"]["complete"])

    def test_scene_latest_revision_is_used_and_selected_client_node_is_ignored(self):
        self.seed("scene")
        latest = self.add("scene", "作者最新场景版本。"); original = self.workflow()["artifacts"]
        selection = self.workflow()["automatic_start"]
        self.assertEqual(selection["node_id"], "rhetoric")
        self.assertEqual(selection["anchor"]["artifact_id"], latest["id"])
        run = self.automatic(node_id="skeleton", sequence=False)
        self.assertEqual(run["node_id"], "rhetoric")
        done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 5)
        artifacts = self.workflow()["artifacts"]
        self.assertEqual(artifacts[:len(original)], original)
        first = next(a for a in artifacts if a["run_id"] == run["id"])
        self.assertEqual(first["node_id"], "rhetoric")
        self.assertIn(latest["id"], first["parent_ids"])
        log = self.service.v2.logs(run_id=run["id"], node_id="rhetoric")["logs"][0]
        self.assertIn(latest["content"], log["prompt"])

    def test_new_upstream_invalidates_later_versions_and_resumes_after_new_anchor(self):
        self.seed("final")
        new_action = self.add("action", "修订后的演进稿。")
        selection = self.workflow()["automatic_start"]
        self.assertEqual(selection["node_id"], "scene")
        self.assertEqual(selection["anchor"]["artifact_id"], new_action["id"])
        done = self.wait_run(self.automatic()["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 6)

    def test_author_input_changed_without_workflow_refresh_restarts_at_skeleton(self):
        self.seed("scene")
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(self.pid, self.cid, {"expected_revision": chapter["revision"], "plan": "新的章计划"})
        run = self.automatic()
        self.assertEqual(run["node_id"], "skeleton")
        self.assertEqual(self.wait_run(run["id"])["status"], "completed")

    def test_complete_chain_does_not_create_a_run_or_rewrite_final(self):
        self.seed("final")
        before = self.workflow()
        with self.assertRaises(ApiError) as caught:
            self.automatic()
        self.assertEqual(caught.exception.code, "AUTO_ALREADY_COMPLETE")
        after = self.workflow()
        self.assertEqual(after["runs"], before["runs"])
        self.assertEqual(after["artifacts"], before["artifacts"])

    def test_budget_pause_then_resume_uses_next_missing_stage(self):
        self.settings(max_calls=2)
        first = self.wait_run(self.automatic()["id"])
        self.assertEqual(first["status"], "paused")
        self.assertEqual(first["current_node"], "scene")
        self.assertEqual(first["calls"], 2)
        second = self.automatic()
        self.assertEqual(second["node_id"], "scene")
        done = self.wait_run(second["id"])
        self.assertEqual(done["current_node"], "voice")
        self.assertEqual(done["status"], "paused")
        self.assertEqual([a["node_id"] for a in self.workflow()["artifacts"]], ["skeleton", "action", "scene", "rhetoric"])

    def test_disconnected_optional_review_nodes_are_not_called(self):
        wf = self.workflow()
        value = wf["graph"]
        value["edges"] = [edge for edge in value["edges"] if (edge["source"], edge["target"]) in graph.REQUIRED_PAIRS]
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": wf["revision"], "graph": value})
        self.seed("voice")
        self.assertEqual(self.workflow()["automatic_start"]["plan"], ["final"])
        done = self.wait_run(self.automatic()["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 1)
        self.assertFalse(any(a["node_id"] in {"actor", "judge"} for a in self.workflow()["artifacts"]))

    def test_invalid_latest_review_is_regenerated_not_skipped_for_older_valid_one(self):
        self.seed("judge")
        with self.service.db.tx() as conn:
            store.insert_artifact(conn, project_id=self.pid, chapter_id=self.cid, node_id="judge", content="invalid",
                revision=2, parent_ids=[], stale=False, mode="remote", model="fixture", run_id=None,
                review={"valid": False, "issues": []})
        self.assertEqual(self.workflow()["automatic_start"]["node_id"], "judge")
        done = self.wait_run(self.automatic()["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 2)

    def blocking_report(self):
        return json.dumps({"summary": "需要作者决定", "issues": [{"location": "门口", "evidence": "借宿",
            "problem": "需要确定借宿条件", "severity": "major", "options": [
                {"id": "keep", "label": "维持", "change": "保留条件", "impact": "不改变结果"},
                {"id": "revise", "label": "调整", "change": "调整条件", "impact": "需要检查衔接"}]}]}, ensure_ascii=False)

    def test_major_review_blocks_start_until_author_decides_then_only_final_runs(self):
        self.seed("actor")
        judge = self.add("judge", self.blocking_report())
        selection = self.workflow()["automatic_start"]
        self.assertEqual(selection["node_id"], "final")
        self.assertTrue(selection["blocked"])
        with self.assertRaises(ApiError) as caught:
            self.automatic()
        self.assertEqual(caught.exception.code, "AUTO_AUTHOR_DECISION_REQUIRED")
        self.assertEqual(self.workflow()["runs"], [])
        self.service.v2.add_decision(self.pid, self.cid, {"artifact_id": judge["id"], "reason": "保留", "issue_choices": [{"issue_index": 0, "choice": "keep", "reason": "保留"}]})
        before = self.workflow()["artifacts"]
        run = self.automatic()
        self.assertEqual(run["node_id"], "final")
        self.assertEqual(self.wait_run(run["id"])["calls"], 1)
        self.assertEqual(self.workflow()["artifacts"][:-1], before)

    def test_new_major_review_pauses_automatic_chain_without_calling_final(self):
        self.seed("voice")
        real = prompts.demo_output
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=lambda node_id, **kw: self.blocking_report() if node_id == "judge" else real(node_id, **kw)):
            done = self.wait_run(self.automatic()["id"])
        self.assertEqual(done["status"], "paused")
        self.assertEqual(done["current_node"], "final")
        self.assertEqual(done["calls"], 2)
        self.assertFalse(any(a["node_id"] == "final" for a in self.workflow()["artifacts"]))
        self.assertTrue(self.workflow()["automatic_start"]["blocked"])

    def test_failure_preserves_drafts_and_retry_resumes_failed_node(self):
        self.seed("scene")
        before = self.workflow()["artifacts"]
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=ai_remote_error("受控失败")):
            done = self.wait_run(self.automatic()["id"])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(self.workflow()["artifacts"], before)
        self.assertEqual(self.workflow()["automatic_start"]["node_id"], "rhetoric")
        self.assertEqual(self.wait_run(self.automatic()["id"])["status"], "completed")

    def test_no_duplicate_running_automatic_and_cancel_stops_chain(self):
        self.seed("scene")
        entered, release = threading.Event(), threading.Event()
        def slow(node_id, **kw):
            entered.set()
            release.wait(3)
            return "生成中的修辞稿"
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=slow):
            run = self.automatic()
            self.assertTrue(entered.wait(3))
            try:
                with self.assertRaises(ApiError) as caught:
                    self.automatic()
                self.assertEqual(caught.exception.code, "RUN_ALREADY_ACTIVE")
                self.service.v2.cancel_run(self.pid, self.cid, run["id"])
            finally:
                release.set()
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["calls"], 1)
        self.assertEqual(len(self.workflow()["artifacts"]), 3)

    def test_gap_or_empty_latest_version_is_never_skipped(self):
        self.seed("voice")
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM v2_artifacts WHERE chapter_id=? AND node_id='action'", (self.cid,))
        self.assertEqual(self.workflow()["automatic_start"]["node_id"], "action")
        with self.service.db.tx() as conn:
            store.insert_artifact(conn, project_id=self.pid, chapter_id=self.cid, node_id="skeleton", content=" ",
                revision=2, parent_ids=[], stale=False, mode="manual", model="", run_id=None, review=None)
        selection = self.workflow()["automatic_start"]
        self.assertEqual(selection["node_id"], "skeleton")
        self.assertIsNone(selection["anchor"])


if __name__ == "__main__":
    unittest.main()

"""No-model recovery must preserve prose, provenance, author gates and input versions."""
import json
from unittest import mock

from tests.helpers import DemoTestCase
from tests import test_v2_engine as engine_tests
from novel_studio.errors import ApiError
from novel_studio.v2 import graph, prompts, store


class FinalRecoveryTests(DemoTestCase):
    start = engine_tests.EngineTestCase.start
    wait_run = engine_tests.EngineTestCase.wait_run
    workflow = engine_tests.EngineTestCase.workflow

    def setUp(self):
        super().setUp()
        self.cid = self.chapter(1)["id"]
        for node in graph.plan_nodes(graph.default_graph(), "skeleton", True)[:-1]:
            content = json.dumps({"summary": "未发现重大问题", "issues": []}, ensure_ascii=False) if node in {"actor", "judge"} else "他还了梯子。她收回钥匙，只允一夜。"
            self.add(node, content)
        provider = self.service.v2.create_provider({"name": "定稿恢复受控模型", "base_url": "http://127.0.0.1:9/v1",
            "api_key": "recovery-fixture-secret", "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"final": {"provider_id": provider["id"], "model": "fixture-final"}}})
        self.payload = {"content": "他还了梯子。她收回钥匙，只允一夜。", "checks": [
            {"item": item, "status": "checked", "note": "核对当前底稿。", "evidence": "他还了梯子。/只允一夜。"}
            for item in prompts.FINAL_CHECKS], "decision_coverage": []}

    def add(self, node, content):
        return self.service.v2.add_artifact(self.pid, self.cid, {"node_id": node, "content": content,
            "expected_revision": self.workflow()["revision"]})["artifact"]

    def failed(self, payload=None):
        raw = json.dumps(payload or self.payload, ensure_ascii=False)
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": raw}), \
             mock.patch.object(prompts, "parse_final", side_effect=ValueError("旧版连续引用校验失败")):
            done = self.wait_run(self.start("final", False)["id"])
        self.assertEqual(done["status"], "failed")
        return done

    def recover(self, run, expected=None):
        return self.service.v2.recover_final(self.pid, self.cid, run["id"], {"expected_revision": self.workflow()["revision"] if expected is None else expected})

    def test_revalidates_prose_without_model_call_or_rewriting_source_history(self):
        run = self.failed()
        before = self.workflow()
        old_log = self.service.v2.logs(run_id=run["id"])["logs"]
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion") as model:
            recovered = self.recover(run)
        model.assert_not_called()
        final = recovered["artifact"]
        self.assertEqual(final["content"], self.payload["content"])
        self.assertEqual(final["mode"], "remote")
        self.assertEqual(final["model"], "fixture-final")
        self.assertEqual(final["parent_ids"], old_log[0]["input_artifact_ids"])
        self.assertEqual(final["review"]["recovery"]["source_log_id"], old_log[0]["id"])
        self.assertEqual(recovered["artifacts"][:-1], before["artifacts"])
        self.assertEqual(recovered["runs"][:-1], before["runs"])
        self.assertEqual(recovered["runs"][-1]["calls"], 0)
        self.assertEqual(recovered["runs"][-1]["status"], "completed")
        self.assertEqual(self.service.v2.logs(run_id=run["id"])["logs"], old_log)
        again = self.recover(run)
        self.assertEqual(again["artifact"]["id"], final["id"])
        self.assertEqual(again["runs"], recovered["runs"])

    def test_fabricated_evidence_or_incomplete_record_still_fails_without_a_write(self):
        for defect in ("evidence", "unresolved", "checks", "decision"):
            with self.subTest(defect=defect):
                payload = json.loads(json.dumps(self.payload))
                if defect == "evidence": payload["checks"][0]["evidence"] = "他还了梯子。/不存在的句子。"
                elif defect == "unresolved": payload["checks"][0]["status"] = "unresolved"
                elif defect == "checks": payload["checks"].pop()
                else: payload["decision_coverage"] = [{"decision_id": "fake", "evidence": "她收回钥匙"}]
                run = self.failed(payload)
                before = self.workflow()
                with self.assertRaises(ApiError) as caught:
                    self.recover(run)
                self.assertEqual(caught.exception.code, "INCOMPLETE_FINAL")
                self.assertEqual(self.workflow(), before)

    def test_changed_upstream_is_not_recovered(self):
        run = self.failed()
        self.add("voice", "新的作者声线稿。")
        with self.assertRaises(ApiError) as caught:
            self.recover(run)
        self.assertEqual(caught.exception.code, "STALE_INPUT")

    def test_changed_author_plan_without_workflow_get_is_not_recovered(self):
        run = self.failed()
        revision = self.workflow()["revision"]
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(self.pid, self.cid, {"expected_revision": chapter["revision"], "plan": "新的章计划"})
        with self.assertRaises(ApiError) as caught:
            self.recover(run, revision)
        self.assertEqual(caught.exception.code, "INPUT_CHANGED")

    def test_changed_decision_is_not_applied_to_old_response(self):
        run = self.failed()
        judge = next(a for a in self.workflow()["artifacts"] if a["node_id"] == "judge")
        self.service.v2.add_decision(self.pid, self.cid, {"artifact_id": judge["id"], "choice": "新的决定", "reason": "只住门外"})
        with self.assertRaises(ApiError) as caught:
            self.recover(run)
        self.assertEqual(caught.exception.code, "INPUT_CHANGED")

    def test_new_settings_and_graph_inputs_cannot_be_reused(self):
        run = self.failed()
        wf = self.workflow()
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": wf["revision"], "settings": {"instruction": "新的创作约束"}})
        with self.assertRaises(ApiError):
            self.recover(run)

    def test_layout_budget_and_prompt_version_changes_do_not_invalidate_response(self):
        run = self.failed()
        wf = self.workflow()
        wf["graph"]["nodes"][0]["position"]["x"] += 10
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": wf["revision"], "graph": wf["graph"], "settings": {"max_calls": 12}})
        with mock.patch.object(prompts, "PROMPT_VERSION", "new-validation-version"):
            recovered = self.recover(run)
        self.assertEqual(recovered["artifact"]["content"], self.payload["content"])

    def test_old_run_existing_final_and_wrong_chapter_are_rejected(self):
        first = self.failed()
        second = self.failed()
        with self.assertRaises(ApiError) as caught:
            self.recover(first)
        self.assertEqual(caught.exception.code, "FINAL_NOT_RECOVERABLE")
        other = self.chapter(2)["id"]
        with self.assertRaises(ApiError) as caught:
            self.service.v2.recover_final(self.pid, other, second["id"], {"expected_revision": 0})
        self.assertEqual(caught.exception.code, "RUN_NOT_FOUND")
        self.add("final", "作者已经写了定稿。")
        with self.assertRaises(ApiError) as caught:
            self.recover(second)
        self.assertEqual(caught.exception.code, "RECOVERY_FINAL_EXISTS")

    def test_running_and_revision_conflict_guard_recovery(self):
        run = self.failed()
        with self.assertRaises(ApiError) as caught:
            self.recover(run, self.workflow()["revision"] + 1)
        self.assertEqual(caught.exception.code, "STALE_REVISION")
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v2_runs SET status='running' WHERE id=?", (run["id"],))
        with self.assertRaises(ApiError) as caught:
            self.recover(run)
        self.assertEqual(caught.exception.code, "RUN_ALREADY_ACTIVE")

    def test_regular_final_now_accepts_all_valid_excerpt_locations(self):
        raw = json.dumps(self.payload, ensure_ascii=False)
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": raw}):
            run = self.wait_run(self.start("final", False)["id"])
        self.assertEqual(run["status"], "completed", run["error"])
        self.assertEqual(run["calls"], 1)
        self.assertEqual(self.workflow()["artifacts"][-1]["content"], self.payload["content"])

    def test_recovered_final_validates_attribution_delta_without_model_call(self):
        self.payload["content"] += '\n她说：“一夜后走。”'
        self.payload["dialogue_updates"] = [{"anchor": "“一夜后走。”", "speaker": "七娘",
                                            "status": "attributed", "channel": "speech"}]
        run = self.failed()
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion") as model:
            final = self.recover(run)["artifact"]
        model.assert_not_called()
        self.assertEqual(final["content"], self.payload["content"])
        self.assertEqual(final["review"]["attribution"]["coverage"]["reviewed"], 1)
        self.assertNotIn("_dialogue_updates", final["review"])

    def test_regular_final_saves_attribution_separately_from_prose(self):
        self.payload["content"] += '\n她说：“一夜后走。”'
        self.payload["dialogue_updates"] = [{"anchor": "“一夜后走。”", "speaker": "七娘",
                                            "status": "attributed", "channel": "speech"}]
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={
                "content": json.dumps(self.payload, ensure_ascii=False)}):
            run = self.wait_run(self.start("final", False)["id"])
        self.assertEqual(run["status"], "completed", run["error"])
        final = self.workflow()["artifacts"][-1]
        self.assertEqual(final["content"], self.payload["content"])
        self.assertEqual(final["review"]["attribution"]["coverage"]["reviewed"], 1)
        self.assertNotIn("_dialogue_updates", final["review"])

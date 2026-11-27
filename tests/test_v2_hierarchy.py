"""Rank enforcement, routed consultations, budgets and durable handoffs."""
import json
import unittest
from unittest import mock

from tests.helpers import DemoTestCase
from tests import test_v2_engine as engine_tests
from novel_studio.errors import ai_remote_error
from novel_studio.v2 import graph, prompts, store


class HierarchyTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider({"name": "本地演示", "base_url": "", "mode": "demo", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": "demo-local"} for node in graph.NODE_IDS}})
    start = engine_tests.EngineTestCase.start
    wait_run = engine_tests.EngineTestCase.wait_run
    workflow = engine_tests.EngineTestCase.workflow

    def seed(self, through="action"):
        for node in graph.AUTHORITY_NODES:
            self.service.v2.add_artifact(self.pid, self.cid, {
                "node_id": node, "content": f"{node}：七娘只允借宿一夜，不交钥匙。",
                "expected_revision": self.workflow()["revision"],
            })
            if node == through:
                break
        return {item["node_id"]: item for item in self.workflow()["artifacts"]}

    def remote(self, *nodes):
        provider = self.service.v2.create_provider({"name": "答疑受控上游", "mode": "remote",
            "protocol": "openai-chat", "base_url": "http://127.0.0.1:9/v1", "api_key": "local-hierarchy-test"})["provider"]
        self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": f"model-{node}"} for node in nodes}})

    def question(self, target_artifact, **overrides):
        item = {"kind": "upstream_question", "target": target_artifact["node_id"], "artifact_id": target_artifact["id"],
                "question": "借宿是否允许进入主屋？", "reason": "需要确认移动范围，避免改动借宿条件。",
                "evidence": "只允借宿一夜，不交钥匙。", **overrides}
        return prompts.QUESTION_PREFIX + json.dumps(item, ensure_ascii=False)

    def answer(self, status="answered", **overrides):
        return json.dumps({"status": status, "answer": "仍只住柴房，主屋不开放。",
                           "evidence": "只允借宿一夜，不交钥匙。", **overrides}, ensure_ascii=False)

    def budget(self, count):
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": self.workflow()["revision"], "settings": {"max_calls": count}})

    def execute(self, responses, node="scene", sequence=False):
        def reply(**kwargs):
            value = next(iterator)
            if callable(value):
                value = value(kwargs)
            return {"content": value, "usage": {"total_tokens": 7}}
        iterator = iter(responses)
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=reply) as called:
            run = self.start(node, sequence)
            finished = self.wait_run(run["id"])
        return finished, called.call_args_list

    def test_question_answer_continuation_uses_upper_route_and_propagates(self):
        originals = self.seed()
        self.remote("scene", "skeleton")
        done, calls = self.execute([self.question(originals["skeleton"]), self.answer(), json.dumps({"content": "她让他在柴房歇下。", "dialogue_notes": []})])
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual(done["calls"], 3)
        self.assertEqual([call.kwargs["model"] for call in calls], ["model-scene", "model-skeleton", "model-scene"])
        self.assertEqual([c["call_type"] for c in done["call_details"]], ["question", "answer", "continuation"])
        self.assertIn("世界观与设定", calls[1].kwargs["prompt"])
        self.assertIn(originals["action"]["content"], calls[1].kwargs["prompt"])
        self.assertIn("主屋不开放", calls[2].kwargs["prompt"])
        current = self.workflow()["artifacts"]
        self.assertEqual(current[:2], list(originals.values()))
        self.assertEqual(len(current), 3)
        self.assertEqual(current[-1]["content"], "她让他在柴房歇下。")
        self.assertEqual(current[-1]["review"]["consultations"][0]["target"], "skeleton")
        self.assertEqual(len(self.service.v2.logs(run_id=done["id"])["logs"]), 3)
        logs = list(reversed(self.service.v2.logs(run_id=done["id"])["logs"]))
        self.assertEqual([item["observation"]["call_type"] for item in logs], ["question", "answer", "continuation"])
        self.assertTrue(all(item["observation"]["requester"] == "scene" for item in logs))
        self.assertEqual(len({item["observation"]["call_id"] for item in logs}), 3)
        next_run = self.wait_run(self.start("rhetoric", False)["id"])
        log = self.service.v2.logs(run_id=next_run["id"])["logs"][0]
        self.assertIn("当前版本的上位答疑", log["prompt"])
        self.assertIn("主屋不开放", log["prompt"])

    def test_knowledge_changes_bound_to_scene_and_manual_revision(self):
        from novel_studio.errors import ApiError
        from novel_studio.util import sha256_text
        self.seed();self.remote('scene')
        see,act='沈砚拆信看到暗号。','沈砚按暗号敲门。'
        change=dict(holder='shen',channel='信件',attitude='heard',proposition='敲门暗号',acquisition=see,dependent_action=act)
        def formal_count():
            with self.service.db.read() as conn:return conn.execute('SELECT COUNT(*) FROM v4_memory_records WHERE project_id=?',(self.pid,)).fetchone()[0]
        previous=formal_count()
        done,_=self.execute([json.dumps(dict(content=see+act,dialogue_notes=[],knowledge_changes=[change]))]);self.assertEqual(done['status'],'completed',done)
        art=self.workflow()['artifacts'][-1];self.assertEqual(art['review']['knowledge_content_hash'],sha256_text(see+act))
        for content in (act,act+see):
            with self.assertRaises(ApiError): self.service.v2.add_artifact(self.pid,self.cid,dict(node_id='scene',content=content,expected_revision=self.workflow()['revision'],source_artifact_id=art['id']))
        self.assertEqual(formal_count(),previous)

    def test_action_knowledge_plan_must_reach_scene(self):
        self.seed('skeleton')
        self.remote('action','scene')
        plan=dict(holder='shen',channel='信件',attitude='heard',proposition='敲门暗号')
        action,_=self.execute([json.dumps(dict(content='拆信获知暗号，然后敲门。',knowledge_plan=[plan]))],node='action')
        self.assertEqual(action['status'],'completed',action)
        scene={'content':'他拆信看见暗号。他按暗号敲门。','dialogue_notes':[]}
        bad,calls=self.execute([json.dumps(scene)])
        self.assertNotEqual(bad['status'],'completed')
        self.assertIn('场景遗漏',bad['error'])
        self.assertIn('演进交接的知情安排',calls[0].kwargs['prompt'])
        scene['knowledge_changes']=[dict(plan,acquisition='他拆信看见暗号。',dependent_action='他按暗号敲门。')]
        done,_=self.execute([json.dumps(scene)])
        self.assertEqual(done['status'],'completed',done)

    def test_every_lower_rank_can_target_every_strictly_higher_rank(self):
        inputs = [{"node_id": node, "id": node, "content": "只允借宿一夜，不交钥匙。"} for node in graph.AUTHORITY_NODES]
        for rank, node in enumerate(graph.AUTHORITY_NODES):
            for target_rank, target in enumerate(inputs):
                with self.subTest(node=node, target=target["node_id"]):
                    if target_rank < rank:
                        self.assertEqual(prompts.parse_question(self.question(target), node, inputs)["target"], target["node_id"])
                    else:
                        with self.assertRaises(ValueError):
                            prompts.parse_question(self.question(target), node, inputs)
        for node in ("actor", "judge", "steward"):
            with self.assertRaises(ValueError):
                prompts.parse_question(self.question(inputs[0]), node, inputs)

    def test_invalid_question_never_becomes_manuscript(self):
        originals = self.seed()
        self.remote("scene")
        for overrides in ({"target": "voice"}, {"target": "scene"}, {"target": "judge"},
                          {"artifact_id": "old-version"}, {"evidence": "杜撰原句"}, {"question": ""}):
            done, calls = self.execute([self.question(originals["skeleton"], **overrides)])
            self.assertEqual(done["status"], "failed")
            self.assertIn("INVALID_QUESTION", done["error"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(self.workflow()["artifacts"]), 2)
        done, _ = self.execute([prompts.QUESTION_PREFIX + '{"target":'])
        self.assertIn("INVALID_QUESTION", done["error"])

    def test_nonanswer_pauses_without_changing_upstream(self):
        originals = self.seed()
        self.remote("scene", "action")
        for status in ("needs_author", "requires_revision"):
            done, calls = self.execute([self.question(originals["action"]), self.answer(status)])
            self.assertEqual(done["status"], "paused")
            self.assertEqual(done["current_node"], "scene")
            self.assertEqual(len(calls), 2)
            self.assertEqual(done["calls"], 2)
            self.assertEqual(done["call_details"][-1]["consultation"]["answer"]["status"], status)
            self.assertEqual(self.workflow()["artifacts"], list(originals.values()))

    def test_invalid_answer_and_recursive_request_stop_with_upper_attribution(self):
        originals = self.seed()
        self.remote("scene", "action")
        for answer in (self.answer(evidence="不存在的证据"), self.answer(status="upstream_question"), "同意", self.question(originals["skeleton"])):
            done, calls = self.execute([self.question(originals["action"]), answer])
            self.assertEqual(done["status"], "failed")
            self.assertIn("INVALID_ANSWER", done["error"])
            self.assertEqual(len(calls), 2)
            failed = self.service.v2.logs(run_id=done["id"])["logs"][0]
            self.assertEqual(failed["node_id"], "action")
            self.assertEqual(failed["model"], "model-action")
            self.assertEqual(failed["output"], answer)

    def test_actual_calls_never_exceed_budget_and_budget_edits_keep_drafts_valid(self):
        originals = self.seed()
        self.remote("scene", "action")
        for budget in (1, 2, 3):
            self.budget(budget)
            self.assertTrue(all(not item["stale"] for item in self.workflow()["artifacts"]))
            done, calls = self.execute([self.question(originals["action"]), self.answer(), json.dumps({"content": "续写正文。", "dialogue_notes": []})])
            self.assertEqual(len(calls), 1 if budget<3 else 3)
            self.assertEqual(done["calls"], len(calls))
            self.assertEqual(done["status"], "completed" if budget == 3 else "paused")
            self.assertEqual(len(self.workflow()["artifacts"]), 3 if budget == 3 else 2)
        self.assertEqual(graph.normalize_settings({"max_calls": 32})["max_calls"], 32)

    def test_budget_includes_consultations_before_next_stage(self):
        originals = self.seed()
        self.remote("scene", "skeleton")
        self.budget(3)
        done, calls = self.execute([self.question(originals["skeleton"]), self.answer(), json.dumps({"content": "场景正文。", "dialogue_notes": []})], sequence=True)
        self.assertEqual(done["status"], "paused")
        self.assertEqual(done["current_node"], "scene")
        self.assertEqual(done["calls"], 1)
        self.assertEqual(len(calls), 1)

    def test_question_round_limit_does_not_call_upper_third_time(self):
        originals = self.seed()
        self.remote("scene", "action")
        question = self.question(originals["action"])
        done, calls = self.execute([question, self.answer(), question, self.answer(), question])
        self.assertEqual(done["status"], "paused")
        self.assertIn("QUESTION_LIMIT", done["error"])
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(self.workflow()["artifacts"]), 2)

    def test_cancel_while_upper_answers_preserves_output_without_continuation(self):
        originals = self.seed()
        self.remote("scene", "skeleton")
        def cancel(kwargs):
            run = self.workflow()["runs"][-1]
            self.service.v2.cancel_run(self.pid, self.cid, run["id"])
            return self.answer()
        done, calls = self.execute([self.question(originals["skeleton"]), cancel])
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(len(calls), 2)
        self.assertEqual(done["call_details"][-1]["status"], "cancelled")
        self.assertEqual(len(self.workflow()["artifacts"]), 2)
        logs = self.service.v2.logs(run_id=done["id"])["logs"]
        self.assertTrue(any(item["node_id"] == "skeleton" and item["status"] == "cancelled" and item["output"] for item in logs))

    def test_changed_author_inputs_or_settings_during_answer_reject_continuation(self):
        for mutation in ("plan", "settings"):
            with self.subTest(mutation=mutation):
                originals = self.seed()
                self.remote("scene", "skeleton")
                def change(kwargs):
                    if mutation == "plan":
                        chapter = self.fresh_chapter(1)
                        self.service.save_chapter(self.pid, self.cid, {"expected_revision": chapter["revision"], "plan": "新的作者要求"})
                    else:
                        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": self.workflow()["revision"], "settings": {"locked_facts": "锁定新边界"}})
                    return self.answer()
                done, calls = self.execute([self.question(originals["skeleton"]), change])
                self.assertEqual(done["status"], "failed")
                self.assertIn("INPUT_CHANGED", done["error"])
                self.assertEqual(len(calls), 2)
                self.assertFalse(any(item["node_id"] == "scene" for item in self.workflow()["artifacts"]))

    def test_missing_upper_route_counts_only_question_and_keeps_question(self):
        originals = self.seed()
        self.remote("scene")
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM v2_routes WHERE node_id='action'")
        done, calls = self.execute([self.question(originals["action"])])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["calls"], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(done["call_details"][0]["consultation"]["question"], "借宿是否允许进入主屋？")
        self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["node_id"], "action")

    def test_upper_network_failure_retains_attempt_and_redacts_every_surface(self):
        originals = self.seed()
        self.remote("scene", "skeleton")
        def fail(kwargs):
            raise ai_remote_error("失败 local-hierarchy-test", details={"content": "答复片段 local-hierarchy-test"})
        done, calls = self.execute([self.question(originals["skeleton"]), fail])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["calls"], 2)
        self.assertEqual(len(calls), 2)
        log = self.service.v2.logs(run_id=done["id"])["logs"][0]
        self.assertEqual(log["node_id"], "skeleton")
        self.assertEqual(log["model"], "model-skeleton")
        self.assertNotIn("local-hierarchy-test", json.dumps([done, log]))
        self.assertIn("[REDACTED]", log["output"])
        self.assertEqual(done["call_details"][-1]["status"], "failed")

    def test_upstream_version_change_during_answer_does_not_publish(self):
        originals = self.seed()
        self.remote("scene", "skeleton")
        def change(kwargs):
            # Simulate an external version writer; ordinary API edits are locked during a run.
            with self.service.db.tx() as conn:
                store.insert_artifact(conn, project_id=self.pid, chapter_id=self.cid, node_id="skeleton",
                    content="新的骨架决策", revision=2, parent_ids=[], stale=False, mode="manual", model="", run_id=None, review=None)
            return self.answer()
        done, calls = self.execute([self.question(originals["skeleton"]), change])
        self.assertEqual(done["status"], "failed")
        self.assertIn("STALE_INPUT", done["error"])
        self.assertEqual(len(calls), 2)
        self.assertFalse(any(item["node_id"] == "scene" for item in self.workflow()["artifacts"]))

    def test_demo_upper_is_never_presented_as_a_real_answer(self):
        originals = self.seed()
        self.remote("scene")
        done, calls = self.execute([self.question(originals["skeleton"])])
        self.assertEqual(done["status"], "paused")
        self.assertIn("演示模式", done["error"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(done["calls"], 2)
        self.assertEqual(done["call_details"][-1]["consultation"]["mode"], "demo")

    def test_recovery_keeps_questions_and_marks_inflight_answer_interrupted(self):
        originals = self.seed()
        question = prompts.parse_question(self.question(originals["skeleton"]), "scene", list(originals.values()))
        calls = [{"id": "question-call", "node_id": "scene", "call_type": "question", "status": "completed", "consultation": question},
                 {"id": "answer-call", "node_id": "skeleton", "call_type": "answer", "status": "running"}]
        with self.service.db.tx() as conn:
            conn.execute("INSERT INTO v2_runs(id, project_id, chapter_id, node_id, sequence, instruction, status, current_node, error, cancel_requested, calls, baseline, created_at, updated_at) VALUES('interrupted-question', ?, ?, 'scene', 0, '', 'running', 'skeleton', '', 0, ?, '', '2026-11-13', '2026-11-13')", (self.pid, self.cid, store.dumps(calls)))
        engine_tests.Engine(self.service.db, self.service.v2.providers)
        run = self.service.v2.get_run(self.pid, self.cid, "interrupted-question")["run"]
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["call_details"][0]["consultation"], question)
        self.assertEqual(run["call_details"][1]["status"], "interrupted")
        self.assertEqual(run["calls"], 2)

    def test_stale_or_changed_target_clarifications_do_not_propagate(self):
        originals = self.seed()
        target = originals["skeleton"]
        record = {"id": "consult-test", "target": "skeleton", "artifact_id": target["id"], "answer": {"status": "answered"}}
        child = {**originals["action"], "review": {"consultations": [record]}}
        self.assertEqual(prompts.inherited_consultations([target, child]), [record])
        self.assertEqual(prompts.inherited_consultations([{**target, "stale": True}, child]), [])
        self.assertEqual(prompts.inherited_consultations([{**target, "id": "new-version"}, child]), [])

    def test_final_may_consult_voice_and_still_requires_completion_contract(self):
        originals = self.seed("voice")
        workflow = self.workflow()
        value = workflow["graph"]
        value["edges"] = [edge for edge in value["edges"] if (edge["source"], edge["target"]) in graph.REQUIRED_PAIRS]
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": workflow["revision"], "graph": value})
        originals = self.seed("voice")
        self.remote("final", "voice")
        final = {"content": "只允借宿一夜，不交钥匙。", "checks": [{"item": item, "status": "checked", "note": "核对已有事实", "evidence": "不交钥匙"} for item in prompts.FINAL_CHECKS], "decision_coverage": []}
        done, _ = self.execute([self.question(originals["voice"]), self.answer(), json.dumps(final, ensure_ascii=False)], node="final")
        self.assertEqual(done["status"], "completed", done["error"])
        artifact = self.workflow()["artifacts"][-1]
        self.assertEqual(artifact["review"]["kind"], "completion")
        self.assertEqual(artifact["content"], final["content"])
        self.assertEqual(len(artifact["review"]["consultations"]), 1)

    def test_review_payload_normalization_preserves_consultations(self):
        with self.service.db.tx() as conn:
            artifact = store.insert_artifact(conn, project_id=self.pid, chapter_id=self.cid, node_id="judge",
                content='{"summary":"无问题","issues":[]}', revision=1, parent_ids=[], stale=False,
                mode="remote", model="fixture", run_id=None,
                review={"valid": True, "consultations": [{"id": "consultation"}]})
        self.assertEqual(artifact["review"]["consultations"], [{"id": "consultation"}])


if __name__ == "__main__":
    unittest.main()

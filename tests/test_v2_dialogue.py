"""对白批注的真实保存、版本绑定和跨稿传递；只用临时库与受控上游。"""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from tests.helpers import DemoTestCase
from tests import test_v2_engine as engine_tests
from novel_studio.errors import ApiError, ai_remote_error
from novel_studio.v2 import dialogue, prompts


PROSE = '七娘挡在门口。\n“只住一夜。”她说。陈照点头。'
NOTE = {"id": "D1", "anchor": '“只住一夜。”她说。', "speaker": "七娘", "addressee": "陈照",
        "intent": "限定借宿期限，确认对方接受", "subtext": "不愿放松戒心",
        "knowledge_boundary": "七娘只确认修瓦结果；陈照不知道她未说出的顾虑；读者只知借宿条件",
        "delivery": "可简短，不必解释", "source": "A2：只允一夜，不交钥匙"}


def scene_response(content=PROSE, notes=None):
    return json.dumps({"content": content, "dialogue_notes": [NOTE] if notes is None else notes}, ensure_ascii=False)


class DialogueParserTests(unittest.TestCase):
    def test_split_keeps_exact_prose_and_drops_untrusted_metadata(self):
        raw = scene_response(notes=[{**NOTE, "anchor_status": "fake", "valid": True}])
        content, review = dialogue.parse_scene('```json\n' + raw + '\n```', prompts.PROMPT_VERSION)
        self.assertEqual(content, PROSE)
        self.assertEqual(review["dialogue_notes"][0]["anchor_status"], "exact")
        self.assertNotIn("valid", review["dialogue_notes"][0])

    def test_silent_scene_accepts_empty_annotations(self):
        content, review = dialogue.parse_scene(scene_response("她没有开口。", []), prompts.PROMPT_VERSION)
        self.assertEqual(content, "她没有开口。")
        self.assertEqual(review["dialogue_notes"], [])

    def test_bad_envelope_or_anchors_are_rejected_without_guessing(self):
        bad = [PROSE, '{"content":', json.dumps({"content": PROSE}),
               scene_response(notes=[{**NOTE, "anchor": "不存在。"}]),
               scene_response(PROSE + PROSE), scene_response(notes=[NOTE, NOTE]),
               scene_response(notes=[{**NOTE, "speaker": ""}]),
               scene_response(notes=[{**NOTE, "delivery": {}}]),
               scene_response(notes="wrong"), scene_response(content="【对白批注】待填", notes=[])]
        for raw in bad:
            with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                dialogue.parse_scene(raw, prompts.PROMPT_VERSION)
        self.assertEqual(dialogue.anchor_status("哈哈哈", "哈哈"), "context_required")

    def test_handoff_keeps_note_meaning_and_does_not_invent_new_anchor(self):
        content, review = dialogue.parse_scene(scene_response(), prompts.PROMPT_VERSION)
        scene = {"id": "scene-1", "revision": 1, "content": content, "review": review}
        before = deepcopy(scene)
        result = dialogue.handoff(scene, "她限他天亮就走。")
        self.assertEqual(result["dialogue_notes"][0], {**NOTE, "anchor_status": "context_required"})
        self.assertEqual(result["dialogue_source"]["artifact_id"], "scene-1")
        self.assertEqual(scene, before)
        self.assertIsNone(dialogue.handoff({**scene, "stale": True}, PROSE))
        self.assertIsNone(dialogue.handoff({"id": "old", "content": PROSE}, PROSE))

    def test_final_rejects_working_notes_in_content(self):
        payload = {"content": PROSE + '\n【对白批注】' + NOTE["intent"],
                   "checks": [], "decision_coverage": []}
        with self.assertRaisesRegex(ValueError, "批注"):
            prompts.parse_final(json.dumps(payload), [])


class DialogueFlowTests(DemoTestCase):
    start = engine_tests.EngineTestCase.start
    wait_run = engine_tests.EngineTestCase.wait_run
    workflow = engine_tests.EngineTestCase.workflow

    def setUp(self):
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider({"name": "对白隔离夹具", "mode": "remote", "protocol": "openai-chat",
            "base_url": "http://127.0.0.1:9/v1", "api_key": "local-dialogue-fixture"})["provider"]
        self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": "fixture-" + node}
                                               for node in ("scene", "rhetoric", "voice")}})
        self.add("skeleton", "E1：修瓦后只借宿一夜，不交钥匙。")
        self.add("action", "S1｜门口\nA2：只允一夜，不交钥匙。\n信息边界：她的顾虑暂不说破。")

    def add(self, node, content, **extra):
        return self.service.v2.add_artifact(self.pid, self.cid, {"node_id": node, "content": content,
            "expected_revision": self.workflow()["revision"], **extra})["artifact"]

    def generate(self, node="scene", output=None):
        with patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": output or scene_response()}) as call:
            done = self.wait_run(self.start(node, False)["id"])
        return done, call.call_args.kwargs

    def test_scene_to_rhetoric_to_voice_uses_current_prose_and_unchanged_notes(self):
        done, _ = self.generate()
        self.assertEqual(done["status"], "completed", done["error"])
        scene = self.workflow()["artifacts"][-1]
        self.assertEqual(scene["content"], PROSE)
        self.assertEqual(scene["review"]["dialogue_notes"][0]["intent"], NOTE["intent"])
        self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["output"], scene_response())
        revised = '七娘站在门槛里：“天亮就走。”陈照应了。'
        done, request = self.generate("rhetoric", revised)
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertIn(NOTE["knowledge_boundary"], request["prompt"])
        rhetoric = self.workflow()["artifacts"][-1]
        self.assertEqual(rhetoric["review"]["dialogue_notes"][0]["anchor_status"], "context_required")
        self.assertEqual(rhetoric["review"]["dialogue_source"]["artifact_id"], scene["id"])
        done, request = self.generate("voice", revised)
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertIn(revised, request["prompt"])
        self.assertIn('"anchor_status": "context_required"', request["prompt"])
        self.assertIn(NOTE["intent"], request["prompt"])
        self.assertIn("禁止为匹配引文恢复旧句", request["system_prompt"])
        attribution = self.workflow()["artifacts"][-1]["review"]["attribution"]
        self.assertEqual(attribution["coverage"]["pending"], 1)
        self.assertEqual(self.workflow()["artifacts"][2], scene)

    def test_invalid_new_scene_preserves_previous_and_logs_raw_response(self):
        self.generate()
        before = self.workflow()["artifacts"]
        for raw in (PROSE, scene_response(notes=[{**NOTE, "anchor": "伪造定位"}])):
            done, _ = self.generate(output=raw)
            self.assertEqual(done["status"], "failed")
            self.assertIn("INCOMPLETE_SCENE", done["error"])
            self.assertEqual(self.workflow()["artifacts"], before)
            self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["output"], raw)

    def test_voice_delta_reviews_current_words_in_one_call_and_preserves_raw_usage(self):
        self.generate()
        revised = '七娘站在门槛里：“天亮就走。”陈照应了。'
        self.generate("rhetoric", revised)
        raw = json.dumps({"content": revised, "dialogue_updates": [
            {"anchor": "“天亮就走。”", "speaker": "七娘", "status": "attributed", "channel": "speech"}]},
            ensure_ascii=False)
        usage = {"prompt_tokens": 32, "completion_tokens": 17}
        with patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": raw, "usage": usage}) as call:
            done = self.wait_run(self.start("voice", False)["id"])
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual(call.call_count, 1)
        voice = self.workflow()["artifacts"][-1]
        self.assertEqual(voice["content"], revised)
        self.assertEqual(voice["review"]["attribution"]["coverage"]["reviewed"], 1)
        self.assertEqual(voice["review"]["attribution"]["records"][0]["speaker"], "七娘")
        self.assertEqual(done["usage_summary"]["reported_input_tokens"], 32)
        self.assertEqual(done["call_details"][0]["usage"], usage)
        self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["output"], raw)

    def test_invalid_delta_preserves_old_version_and_failed_call_usage(self):
        self.generate()
        self.add("rhetoric", PROSE)
        self.generate("voice", PROSE)
        before = self.workflow()["artifacts"]
        raw = json.dumps({"content": PROSE, "dialogue_updates": [
            {"anchor": "没有的台词", "speaker": "七娘", "status": "attributed"}]}, ensure_ascii=False)
        with patch("novel_studio.v2.engine.upstream.chat_completion", return_value={
                "content": raw, "usage": {"input_tokens": 15, "output_tokens": 9}}):
            done = self.wait_run(self.start("voice", False)["id"])
        self.assertIn("INCOMPLETE_VOICE", done["error"])
        self.assertEqual(self.workflow()["artifacts"], before)
        self.assertEqual(done["usage_summary"]["reported_output_tokens"], 9)
        self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["output"], raw)

    def test_budget_refuses_before_provider_call_and_keeps_existing_versions_valid(self):
        self.generate()
        before = self.workflow()["artifacts"]
        wf = self.workflow()
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": wf["revision"],
            "settings": {"context_window_tokens": 1000, "max_output_tokens": 900}})
        with patch("novel_studio.v2.engine.upstream.chat_completion") as call:
            done = self.wait_run(self.start("rhetoric", False)["id"])
        call.assert_not_called()
        self.assertIn("CONTEXT_TOKEN_BUDGET", done["error"])
        self.assertEqual(done["calls"], 0)
        self.assertEqual(self.workflow()["artifacts"], before)

    def test_incomplete_buffered_response_preserves_reported_usage(self):
        self.generate()
        with patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=ai_remote_error(
                "输出截断", details={"content": "半段", "usage": {"prompt_tokens": 20, "completion_tokens": 11}})):
            done = self.wait_run(self.start("rhetoric", False)["id"])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["usage_summary"]["reported_output_tokens"], 11)
        self.assertEqual(self.service.v2.logs(run_id=done["id"])["logs"][0]["output"], "半段")

    def test_manual_scene_edit_marks_all_notes_for_review_even_if_anchor_survives(self):
        self.generate()
        scene = self.workflow()["artifacts"][-1]
        changed = self.add("scene", PROSE + "她改变了主意。", source_artifact_id=scene["id"])
        self.assertEqual(changed["review"]["dialogue_status"], "needs_review")
        self.assertEqual(changed["review"]["dialogue_notes"][0]["anchor_status"], "exact")
        self.assertEqual(changed["review"]["dialogue_origin"]["artifact_id"], scene["id"])
        done, request = self.generate("rhetoric", PROSE)
        self.assertEqual(done["status"], "completed")
        self.assertIn('"dialogue_status": "needs_review"', request["prompt"])
        self.assertEqual(self.workflow()["artifacts"][-1]["review"]["dialogue_status"], "needs_review")

    def test_first_manual_rhetoric_gets_scene_notes_and_flags_review_for_voice(self):
        self.generate()
        changed = self.add("rhetoric", "她重新提出条件。")
        self.assertEqual(changed["review"]["dialogue_status"], "needs_review")
        done, request = self.generate("voice", "她重新提出条件。")
        self.assertEqual(done["status"], "completed")
        self.assertIn('"dialogue_status": "needs_review"', request["prompt"])

    def test_editing_old_selected_version_never_takes_latest_notes(self):
        self.generate()
        original = self.workflow()["artifacts"][-1]
        self.generate(output=scene_response(notes=[{**NOTE, "intent": "第二版任务"}]))
        changed = self.add("scene", PROSE + "雨停了。", source_artifact_id=original["id"])
        self.assertEqual(changed["review"]["dialogue_notes"][0]["intent"], NOTE["intent"])
        with self.assertRaises(ApiError):
            self.add("scene", PROSE, source_artifact_id=self.workflow()["artifacts"][0]["id"])
        old_cid = self.cid
        self.cid = self.chapter(2)["id"]
        self.add("skeleton", "另一章")
        self.add("action", "另一章动作")
        with self.assertRaises(ApiError):
            self.add("scene", PROSE, source_artifact_id=original["id"])
        self.cid = old_cid

    def test_old_scene_without_notes_remains_usable_and_is_not_regenerated(self):
        old = self.add("scene", PROSE)
        done, request = self.generate("rhetoric", "修辞正文。")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 1)
        self.assertIn("无独立批注的旧稿或人工稿", request["prompt"])
        self.assertEqual(self.workflow()["artifacts"][2], old)

    def test_voice_and_manual_final_refuse_annotation_leaks(self):
        self.generate()
        self.add("rhetoric", PROSE)
        before = self.workflow()["artifacts"]
        done, _ = self.generate("voice", PROSE + '\n【对白批注】' + NOTE["intent"])
        self.assertIn("ANNOTATION_IN_PROSE", done["error"])
        self.assertEqual(self.workflow()["artifacts"], before)
        with self.assertRaises(ApiError):
            self.add("voice", scene_response())

    def test_upstream_change_does_not_rebind_stale_scene_notes(self):
        self.generate()
        scene = self.workflow()["artifacts"][-1]
        self.add("action", "新动作：拒绝借宿。")
        changed = self.add("scene", "她关上门。", source_artifact_id=scene["id"])
        self.assertIsNone(changed["review"])


if __name__ == "__main__":
    unittest.main()

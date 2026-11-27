"""归属增量、重启持久化和远章召回；全部为隔离数据，不调用真实模型。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

from novel_studio import memory
from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.v2 import attribution, context_budget, steward, store
from tests.helpers import DemoTestCase


CHARACTERS = [{"id": "zhang", "name": "张三", "description": "北行的旅人"},
              {"id": "li", "name": "李四", "description": "同行的向导"}]
PROSE = "张三把包袱放下。\n“往北走。”\n李四摇头。"


def reviewed(content=PROSE, speaker="张三", status="attributed", channel="speech"):
    data = attribution.update(None, content, [{"anchor": "“往北走。”", "speaker": speaker,
                                              "channel": channel, "status": status}], CHARACTERS)
    return {"id": "source", "revision": 1, "node_id": "voice", "content": content,
            "review": {"kind": "dialogue", "valid": True, "attribution": data}}


class AttributionTests(unittest.TestCase):
    def test_neighbor_change_invalidates_unchanged_quote(self):
        base = reviewed()
        copied = attribution.carry(base, PROSE)
        self.assertEqual(copied["coverage"]["reviewed"], 1)
        changed = attribution.carry(base, PROSE.replace("张三", "李四"))
        self.assertEqual(changed["coverage"]["pending"], 1)
        self.assertEqual(base["review"]["attribution"]["coverage"]["reviewed"], 1)
        self.assertIsNone(attribution.memory_records(PROSE.replace("张三", "李四"), changed, CHARACTERS)[0]["speaker_id"])

    def test_changed_quote_can_update_same_id_without_restoring_old_words(self):
        base = reviewed()
        prose = PROSE.replace("往北走。", "北边不能去。")
        result = attribution.update(base, prose, [{"id": "Q1", "anchor": "“北边不能去。”", "speaker": "zhang",
                                                  "status": "attributed", "channel": "speech"}], CHARACTERS)
        self.assertEqual(result["records"][0]["id"], "Q1")
        self.assertEqual(result["records"][0]["speaker_id"], "zhang")
        self.assertEqual(result["coverage"]["reviewed"], 1)

    def test_repeated_quotes_need_unique_context_and_never_share_ids(self):
        prose = "张三说：“是。”\n李四说：“是。”"
        result = attribution.update(None, prose, [{"anchor": "张三说：“是。”", "speaker": "张三", "status": "attributed"},
                                                {"anchor": "李四说：“是。”", "speaker": "李四", "status": "attributed"}], CHARACTERS)
        base = {"content": prose, "review": {"attribution": result}}
        self.assertEqual(attribution.carry(base, prose), result)
        with self.assertRaises(ValueError):
            attribution.update(base, prose, [{"anchor": "“是。”", "speaker": "张三", "status": "attributed"}], CHARACTERS)

    def test_stale_bad_hash_unknown_id_and_duplicate_assignment_are_rejected(self):
        base = reviewed()
        self.assertEqual(attribution.carry({**base, "stale": True}, PROSE)["coverage"]["reviewed"], 0)
        with self.assertRaises(ValueError):
            attribution.update(base, PROSE, [{"id": "Q999", "anchor": "“往北走。”", "speaker": "张三", "status": "attributed"}], CHARACTERS)
        with self.assertRaises(ValueError):
            attribution.update(base, PROSE, [{"anchor": "“往北走。”", "speaker": "张三", "status": "attributed"}] * 2, CHARACTERS)

    def test_duplicate_character_names_do_not_create_false_identity(self):
        base = reviewed()
        chars = [*CHARACTERS, {"id": "other", "name": "张三"}]
        result = attribution.memory_records(PROSE, base["review"]["attribution"], chars)
        self.assertIsNone(result[0]["speaker_id"])

    def test_same_name_replacement_or_new_character_does_not_rebind_old_review(self):
        base = reviewed()
        replaced = [{"id": "new-zhang", "name": "张三"}, CHARACTERS[1]]
        self.assertIsNone(attribution.memory_records(PROSE, base["review"]["attribution"], replaced)[0]["speaker_id"])
        unknown = reviewed(speaker="旅人")
        expanded = [*CHARACTERS, {"id": "traveler", "name": "旅人"}]
        self.assertIsNone(attribution.memory_records(PROSE, unknown["review"]["attribution"], expanded)[0]["speaker_id"])

    def test_pending_quote_does_not_become_reviewed_and_ambiguous_has_model_source(self):
        result = attribution.seed(PROSE, [], CHARACTERS)
        self.assertEqual(result["coverage"]["pending"], 1)
        self.assertEqual(attribution.issues(PROSE, result, 3), [])
        base = reviewed(status="ambiguous", speaker="")
        issues = attribution.issues(PROSE, base["review"]["attribution"], 3)
        self.assertEqual(issues[0]["code"], "DIALOGUE_AMBIGUOUS")
        self.assertEqual(issues[0]["severity"], "warn")
        self.assertEqual(issues[0]["source"], "model_attribution")

    def test_old_plain_voice_is_compatible_but_bad_json_not_silently_accepted(self):
        self.assertEqual(attribution.parse_voice(PROSE), (PROSE, []))
        with self.assertRaises(ValueError):
            attribution.parse_voice('{"content":')

    def test_budget_and_actual_usage_are_separate(self):
        measure = context_budget.measure("规则", PROSE)
        self.assertFalse(measure["model_context_verified"])
        with self.assertRaises(ApiError):
            context_budget.measure("规则", PROSE, {"context_window_tokens": 40})
        result = context_budget.usage_summary([
            {"status": "failed", "usage": {"input_tokens": 10, "output_tokens": 2}},
            {"status": "completed", "usage": {"prompt_tokens": 20, "completion_tokens": 5}},
            {"status": "cancelled", "usage": None}])
        self.assertEqual(result["reported_input_tokens"], 30)
        self.assertEqual(result["reported_output_tokens"], 7)
        self.assertFalse(result["complete"])
        self.assertEqual(result["unreported_calls"], 1)

    def test_reference_dedup_keeps_all_upstream_unique_paragraphs(self):
        shared = "\n".join(f"共同段落{i}：" + "甲" * 60 for i in range(70))
        reference = shared + "\n上位独有：不交钥匙。"
        current = shared + "\n下位底稿结尾。"
        compact = context_budget.reference_text(reference, current)
        self.assertIn("上位独有：不交钥匙。", compact)
        self.assertLess(len(compact), len(reference) / 3)
        self.assertIn("省略重复", context_budget.reference_text(current, current))


class PersistenceTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.service.create_project({"title": "归属持久化隔离", "characters": CHARACTERS})
        self.pid = self.project["id"]
        self.cid = self.service.create_chapter(self.pid, {})["id"]
        self.prose = "旅人把包袱放下。\n“往北走。”\n门外的人摇头。\n\n"
        speaker = self.project["characters"][0]
        self.data = attribution.update(None, self.prose, [{"anchor": "“往北走。”", "speaker": speaker["id"],
                                                         "channel": "speech", "status": "attributed"}], self.project["characters"])

    def adopt_fixture(self):
        with self.service.db.tx() as conn:
            store.ensure_workflow(conn, self.pid, self.cid)
            artifact = store.insert_artifact(conn, project_id=self.pid, chapter_id=self.cid, node_id="final",
                content=self.prose, revision=1, parent_ids=[], stale=False, mode="remote", model="fixture", run_id=None,
                review={"kind": "completion", "valid": True, "attribution": self.data})
        chapter = self.fresh_chapter()
        return self.service.save_chapter(self.pid, self.cid, {"expected_revision": chapter["revision"],
                                                            "content": self.prose, "source_artifact_id": artifact["id"]})

    def test_exact_adoption_checks_after_restart_and_preserves_no_knowledge_grant(self):
        saved = self.adopt_fixture()
        self.service.close()
        self.service = Service(self.data_dir)
        check = self.service.check_chapter(self.pid, self.cid, {"expected_revision": saved["revision"]})
        self.assertNotIn("C1e", [i["code"] for i in check["issues"]])
        self.assertEqual(check["coverage"]["dialogue_attribution"]["reviewed"], 1)
        self.assertNotEqual(check["verdict"], "clean")
        with self.service.db.read() as conn:
            versions = self.service._replay_versions(conn, self.pid, self.cid, {
                "chapter_id": self.cid, "number": 1, "revision": saved["revision"], "title": saved["title"],
                "annotations": "", "content": self.prose, "extraction": "partial", "extraction_confirmed": False,
                "content_hash": saved["content_hash"]})
        with memory.staging_for_check(self.data_dir, versions) as (vault, _):
            self.assertEqual(vault.conn.execute("SELECT COUNT(*) FROM acquisition").fetchone()[0], 0)
            row = vault.conn.execute("SELECT speaker_id FROM assertion").fetchone()
            self.assertEqual(row[0], self.project["characters"][0]["id"])

    def test_neighbor_edit_keeps_history_but_drops_current_review(self):
        saved = self.adopt_fixture()
        changed = self.service.save_chapter(self.pid, self.cid, {"expected_revision": saved["revision"],
            "content": self.prose.replace("旅人把包袱放下", "另一人接过包袱"), "annotations": ""})
        check = self.service.check_chapter(self.pid, self.cid, {"expected_revision": changed["revision"]})
        self.assertIn("C1e", [i["code"] for i in check["issues"]])
        with self.service.db.read() as conn:
            old = attribution.binding(conn, self.pid, {"chapter_id": self.cid, "revision": saved["revision"], "content": self.prose})
            self.assertEqual(old["coverage"]["reviewed"], 1)
            self.assertIsNone(attribution.binding(conn, "other-project", {"chapter_id": self.cid, "revision": saved["revision"], "content": self.prose}))

    def test_signed_version_replays_binding_after_restart(self):
        saved = self.adopt_fixture()
        check = self.service.check_chapter(self.pid, self.cid, {"expected_revision": saved["revision"]})
        self.service.commit_chapter(self.pid, self.cid, self.commit_payload(1, check, "attribution-sign",
            acknowledge_insufficient=True, acknowledgement_reason="隔离夹具，仅确认归属侧车持久化"))
        self.service.close()
        self.service = Service(self.data_dir)
        with self.service.db.read() as conn:
            versions = self.service._replay_versions(conn, self.pid, "", None)
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["revision"], saved["revision"])
        self.assertEqual(versions[0]["dialogue_attributions"][0]["speaker_id"], self.project["characters"][0]["id"])
        with memory.staging_for_check(self.data_dir, versions) as (vault, _):
            self.assertEqual(vault.conn.execute("SELECT COUNT(*) FROM acquisition").fetchone()[0], 0)
            self.assertEqual(vault.conn.execute("SELECT speaker_id FROM assertion").fetchone()[0],
                             self.project["characters"][0]["id"])

    def test_quotation_and_anonymous_are_distinct(self):
        with self.service.db.tx() as conn:
            store.ensure_workflow(conn, self.pid, self.cid)
            for channel, status in [("quotation", "anonymous"), ("speech", "anonymous")]:
                data = attribution.update(None, self.prose, [{"anchor": "“往北走。”", "speaker": "", "channel": channel,
                                                             "status": status}], self.project["characters"])
                records = attribution.memory_records(self.prose, data, self.project["characters"])
                version = {"chapter_id": self.cid, "number": 1, "revision": 0, "title": "引用",
                           "content": self.prose, "annotations": "", "extraction": "partial", "extraction_confirmed": False,
                           "content_hash": "fixture", "dialogue_attributions": records}
                with memory.staging_for_check(self.data_dir, [version]) as (vault, _):
                    codes = [i["code"] for i in vault.check(1)["issues"]]
                    self.assertEqual("C1e" in codes, channel == "speech")


class RetrievalTests(unittest.TestCase):
    def test_old_due_thread_beats_recent_noise_and_never_loads_invalid_snapshot(self):
        snaps = [{"id": "old", "kind": "chapter", "chapter_number": 1, "valid": True,
                  "entries": [{"kind": "foreshadowing", "holder": "author", "text": "铜钥匙尚待回收", "evidence": "铜钥匙", "triggers": ["铜钥匙"], "due_chapter": 50, "status": "open"}]},
                 {"id": "bad", "kind": "chapter", "chapter_number": 2, "valid": False,
                  "entries": [{"kind": "fact", "text": "失效秘密"}]},
                 {"id": "new", "kind": "chapter", "chapter_number": 49, "valid": True,
                  "entries": [{"kind": "fact", "holder": "author", "text": "无关闲话" * 150, "evidence": "闲话"}]}]
        with patch.object(steward, "active_memories", return_value=snaps), patch.object(steward, "project", return_value={"characters": CHARACTERS}):
            text = steward.memory_context(None, "p", 50, query="张三取铜钥匙", budget=350)
        self.assertIn("铜钥匙尚待回收", text)
        self.assertNotIn("失效秘密", text)
        self.assertNotIn("无关闲话", text)
        self.assertIn("未装配", text)

    def test_explicit_resolution_closes_prior_thread_without_deleting_history(self):
        old = {"kind": "promise", "holder": "author", "text": "答应送信", "status": "open"}
        closed = {"kind": "promise", "holder": "author", "text": "信已送到", "status": "resolved", "thread_ref": "first:0"}
        snaps = [{"id": "first", "kind": "chapter", "chapter_number": 1, "valid": True, "entries": [old]},
                 {"id": "last", "kind": "chapter", "chapter_number": 20, "valid": True, "entries": [closed]}]
        before = deepcopy(snaps)
        with patch.object(steward, "active_memories", return_value=snaps):
            text = steward.memory_context(None, "p", 21)
        self.assertIn("信已送到", text)
        self.assertNotIn("答应送信", text)
        self.assertNotIn("未完伏笔/承诺导航", text)
        self.assertEqual(snaps, before)


if __name__ == "__main__":
    unittest.main()

"""S1 隔离库验收；不启动 Service、不调用模型、不接触 data。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from novel_studio.db import Database
from novel_studio.util import canonical_json, sha256_text
from novel_studio.v2 import memory_v2 as memory
from novel_studio.v2 import schema


class Schema15Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="schema15-")
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "isolated.db")
        self.addCleanup(self.db.close)

    def create14(self):
        # 保留真实的既有建表/补列路径，只跳过尚未执行的 15 增量。
        with mock.patch.object(memory, "migrate_schema15"):
            schema.ensure_schema(self.db)
        self.db.meta_set("v2_schema_version", "14")

    def dump(self, tables=None):
        with self.db.read() as conn:
            if tables is None:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='meta'")]
            # FTS5 的部分内部表为 WITHOUT ROWID，逐表全列比较不能假定 rowid。
            return {t: sorted([tuple(r) for r in conn.execute(f'SELECT * FROM "{t}"')], key=repr) for t in tables}

    def entry(self, kind="fact", **extra):
        return {"kind": kind, "holder": "author", "state": "known", "text": "旧确认内容",
                "source": "content", "evidence": "铜钥匙", **extra}

    def baseline(self, conn, bid, number, entries, *, active=1, initial=False, digest=None):
        conn.execute("INSERT INTO v2_memory_baselines VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (bid, "p", None if initial else f"c{number}", number, "initial" if initial else "chapter",
                      digest or sha256_text(canonical_json({"content": "铜钥匙在桌上。重复。重复。"})),
                      canonical_json(entries), bid + "-job", active, "2026-11-17"))

    def fixture(self):
        self.create14()
        with self.db.tx() as conn:
            conn.execute("INSERT INTO projects(id,title,created_at,updated_at,premise,world) VALUES('p','隔离作品','t','t','初始前提','铜钥匙')")
            conn.execute("INSERT INTO v4_memory_sources VALUES('p','keep','fp','prose',1,1,'t')")
            conn.execute("INSERT INTO v4_memory_documents VALUES('keep','p','keep','prose','author',1,'t','旧索引','铜钥匙','{}')")
            conn.execute("INSERT INTO v4_memory_fts(rowid,tokens) SELECT rowid,'c铜' FROM v4_memory_documents")
            for n in range(1, 5):
                # 草稿已变化，迁移只能找快照哈希对应的签收历史。
                conn.execute("INSERT INTO chapters(id,project_id,number,content,revision,draft_hash,committed_revision,updated_at) "
                             "VALUES(?,?,?,'当前草稿',9,'draft',1,'t')", (f"c{n}", "p", n))
                conn.execute("INSERT INTO chapter_versions(id,project_id,chapter_id,number,revision,title,plan,content,"
                             "annotations,content_hash,extraction,world_revision,commit_id,created_at) "
                             "VALUES(?,?,?,?,1,'','',?,'',?,'complete',0,'commit','t')",
                             (f"v{n}", "p", f"c{n}", n, "铜钥匙在桌上。重复。重复。", sha256_text("铜钥匙在桌上。重复。重复。")))
            initial_hash = sha256_text(canonical_json({"premise": "初始前提", "world": "铜钥匙", "characters": "[]"}))
            self.baseline(conn, "initial", 0, [self.entry(source="world")], initial=True, digest=initial_hash)
            self.baseline(conn, "b1", 1, [
                self.entry(), self.entry("relationship"), self.entry("state"),
                *(self.entry("knowledge", holder="lin", state=s) for s in ("known", "unknown", "belief")),
                self.entry("foreshadowing"), self.entry("promise"), self.entry("summary"),
                self.entry("future-kind"), self.entry(evidence="重复"), self.entry("knowledge", holder="author"),
                "坏条目", self.entry(kind=["invalid"]), self.entry("promise", thread_ref="missing:0"),
            ])
            self.baseline(conn, "b2", 2, [self.entry("foreshadowing", thread_ref="b1:6"),
                                          self.entry("promise", thread_ref="b1:7", status="resolved")])
            self.baseline(conn, "b3", 3, [self.entry("foreshadowing", thread_ref="b1:6", status="cancelled")])
            self.baseline(conn, "retired", 4, [self.entry()], active=0, digest="old-unavailable")
            self.baseline(conn, "broken", 4, {"not": "a list"})
            # 任务表中的候选不属于作者确认历史，迁移不能捞取。
            conn.execute("INSERT INTO v2_steward_jobs(id,kind,status,result,created_at,updated_at) "
                         "VALUES('candidate','chapter','completed',?,'t','t')", (canonical_json({"entries": [self.entry()]}),))

    def source(self):
        return {"kind": "chapter", "chapter_id": "c1", "revision": 1, "field": "content", "evidence": "铜钥匙",
                "start": 0, "end": 3, "content_hash": "content-hash", "source_hash": "source-hash", "fingerprint": "fingerprint"}

    def add(self, conn, kind, payload, pos=(1, 0), **kwargs):
        return memory.insert_record(conn, "p", kind, narrative_pos=pos, source=self.source(), payload=payload,
                                    extraction_version="test-v2", **kwargs)

    def entity(self, conn, name="林生", **kwargs):
        return memory.register_entity(conn, "p", "person", name, narrative_pos=(1, 0), source=self.source(),
                                      extraction_version="test-v2", **kwargs)

    def test_empty_database_to15(self):
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get("v2_schema_version"), "18")
        with self.db.read() as conn:
            for name in ("records", "entities", "aliases", "threads", "dependencies", "legacy_map"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM v4_memory_{name}").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migration_preserves_every_old_table_and_maps_content(self):
        self.fixture()
        before = self.dump()
        with self.db.read() as conn:
            meta = dict(conn.execute("SELECT key,value FROM meta"))
        schema.ensure_schema(self.db)
        self.assertEqual(self.dump(before), before)
        with self.db.read() as conn:
            self.assertEqual(dict(conn.execute("SELECT key,value FROM meta")), meta | {"v2_schema_version": "18"})
            rows = memory.read_records(conn, "p")
            self.assertEqual(len(rows), 14)
            self.assertEqual({k: sum(r["kind"] == k for r in rows) for k in memory.KINDS},
                             {"entity": 0, "event": 3, "state_change": 2, "cognition": 3,
                              "utterance": 0, "thread": 5, "world_rule": 1})
            self.assertEqual({r["payload"]["attitude"] for r in rows if r["kind"] == "cognition"}, {"known", "unknown", "belief"})
            for row in rows:
                self.assertEqual(row["branch"], "formal")
                self.assertIsNone(row["narrative_scene"])
                self.assertIsNone(row["story_order"])
                self.assertIn("narrative_scene", row["pending_fields"])
                self.assertEqual(row["confirmation_status"], "retired" if row["legacy_baseline_id"] == "retired" else "confirmed")
                old = conn.execute("SELECT entries FROM v2_memory_baselines WHERE id=?", (row["legacy_baseline_id"],)).fetchone()[0]
                self.assertEqual(row["payload"]["legacy_entry"], json.loads(old)[row["legacy_entry_index"]])
            event = next(r for r in rows if r["legacy_baseline_id"] == "b1" and r["legacy_entry_index"] == 0)
            self.assertEqual((event["source_revision"], event["char_start"], event["char_end"]), (1, 0, 3))
            self.assertEqual(event["content_hash"], sha256_text("铜钥匙在桌上。重复。重复。"))
            repeated = next(r for r in rows if r["legacy_baseline_id"] == "b1" and r["legacy_entry_index"] == 10)
            self.assertIsNone(repeated["char_start"])
            retired = next(r for r in rows if r["legacy_baseline_id"] == "retired")
            self.assertIsNone(retired["source_revision"])
            self.assertIsNone(retired["content_hash"])
            unmapped = memory.unmapped_entries(conn, "p")
            self.assertEqual(len(unmapped), 7)
            self.assertEqual({r["reason"] for r in unmapped}, {"navigation_summary", "unsupported_kind", "knowledge_without_character",
                             "invalid_entry", "invalid_entries_json", "invalid_legacy_fields", "invalid_thread_ref"})
            self.assertEqual(memory.unmapped_entries(conn, "other"), [])
            self.assertEqual(conn.execute("SELECT count(*) FROM v4_memory_legacy_map").fetchone()[0], 21)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migration_is_idempotent_even_when_called_directly(self):
        self.fixture()
        schema.ensure_schema(self.db)
        before = self.dump()
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            memory.migrate_schema15(conn)
        self.assertEqual(before, self.dump())
        with self.db.read() as conn:
            with self.assertRaises(RuntimeError):
                memory.migrate_schema15(conn)

    def test_failure_after_partial_mapping_rolls_back_ddl_rows_and_meta(self):
        self.fixture()
        before = self.dump()
        original = memory._legacy_payload
        calls = 0
        def fail(*args):
            nonlocal calls
            calls += 1
            if calls == 4:
                raise RuntimeError("迁移中途故障")
            return original(*args)
        with mock.patch.object(memory, "_legacy_payload", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "迁移中途"):
                schema.ensure_schema(self.db)
        self.assertEqual(calls, 4)
        self.assertEqual(self.db.meta_get("v2_schema_version"), "14")
        self.assertEqual(before, self.dump())
        with self.db.read() as conn:
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='v4_memory_records'").fetchone())
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get("v2_schema_version"), "18")

    def test_backup_restores_actual14_after15_and_new_writes(self):
        self.fixture()
        before = self.dump()
        backup_path = Path(self.tmp.name) / "pre15-backup.db"
        with self.db.read() as conn, closing(sqlite3.connect(backup_path)) as backup:
            conn.backup(backup)
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            self.entity(conn)
        # 离线恢复演练：先关闭新代码使用的连接，恢复时不运行 ensure_schema。
        self.db.close()
        with closing(sqlite3.connect(backup_path)) as backup, closing(sqlite3.connect(self.db.path)) as restored:
            backup.backup(restored)
        self.db = Database(self.db.path)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.meta_get("v2_schema_version"), "14")
        self.assertEqual(before, self.dump())
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get("v2_schema_version"), "18")

    def test_alias_closed_intervals_rename_ambiguity_and_project_boundary(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            eid = self.entity(conn)
            aid = memory.add_alias(conn, "p", eid, "青衣", 2, 5)
            for n in (2, 5):
                self.assertEqual([e["id"] for e in memory.resolve_entity(conn, "p", "青衣", n)], [eid])
            for n in (1, 6):
                self.assertEqual(memory.resolve_entity(conn, "p", "青衣", n), [])
            memory.update_alias(conn, "p", aid, alias="青衣客", start_chapter=3, end_chapter=6)
            self.assertEqual(memory.resolve_entity(conn, "p", "青衣", 4), [])
            self.assertEqual(memory.resolve_entity(conn, "p", "青衣客", 6)[0]["id"], eid)
            self.assertEqual(memory.resolve_entity(conn, "other", "青衣客", 4), [])
            other = self.entity(conn, name="同名者")
            memory.add_alias(conn, "p", other, "青衣客", 4, 4)
            self.assertEqual({e["id"] for e in memory.resolve_entity(conn, "p", "青衣客", 4)}, {eid, other})
            formal = conn.execute("SELECT id FROM v4_memory_aliases WHERE entity_id=? AND alias='林生'", (eid,)).fetchone()[0]
            memory.update_alias(conn, "p", formal, alias="林生", start_chapter=1, end_chapter=5)
            memory.add_alias(conn, "p", eid, "林川", 6)
            self.assertEqual(memory.resolve_entity(conn, "p", "林生", 6), [])
            self.assertEqual(memory.resolve_entity(conn, "p", "林川", 100)[0]["id"], eid)
            with self.assertRaises(ValueError):
                memory.add_alias(conn, "p", eid, "坏区间", 5, 2)
            with self.assertRaises(ValueError):
                memory.add_alias(conn, "other", eid, "越界", 0)

    def test_state_and_cognition_append_and_narrative_filter_ignores_story_order(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            eid = self.entity(conn)
            place = memory.register_entity(conn, "p", "place", "庭院", narrative_pos=(1, 0), source=self.source(), extraction_version="test-v2")
            for n, value in enumerate(("健康", "受伤", "痊愈"), 1):
                self.add(conn, "state_change", {"entity_id": eid, "attribute": "伤病", "new_value": value}, pos=(n, 1))
            event = self.add(conn, "event", {"description": "林生进入庭院", "participants": [eid], "location": place,
                                              "cause_event_id": None, "result_event_id": None})
            for n, attitude in enumerate(("unknown", "belief", "known", "forgot", "suspect"), 1):
                self.add(conn, "cognition", {"holder": eid, "proposition": "钥匙位置", "attitude": attitude,
                                            "channel": "亲历", "source_event_id": event, "source_utterance_id": None}, pos=(n, 1))
            self.add(conn, "event", {"description": "往事", "participants": [eid], "location": place, "cause_event_id": None,
                                     "result_event_id": None}, pos=(30, 0), story_order=-100, story_time="很久以前")
            states = memory.read_records(conn, "p", kind="state_change")
            self.assertEqual([s["payload"]["new_value"] for s in states], ["健康", "受伤", "痊愈"])
            self.assertEqual(len(memory.read_records(conn, "p", kind="cognition")), 5)
            self.assertEqual(len(memory.read_records(conn, "p", kind="state_change", before=(2, 1))), 1)
            self.assertEqual(len(memory.read_records(conn, "p", kind="event", before=(10, 0))), 1)
            self.assertEqual(memory.read_records(conn, "other"), [])

    def test_thread_history_stable_for_legacy_and_native(self):
        self.fixture()
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            threads = [r for r in memory.read_records(conn, "p", kind="thread") if r["payload"]["thread_kind"] == "foreshadowing"]
            self.assertEqual(len({t["payload"]["thread_id"] for t in threads}), 1)
            self.assertEqual([t["payload"]["action"] for t in threads], ["plant", "advance", "abandon"])
            tid = memory.register_thread(conn, "p", "suspense")
            for n, (action, status) in enumerate((("plant", "open"), ("advance", "advanced"), ("resolve", "resolved"), ("abandon", "abandoned")), 5):
                self.add(conn, "thread", {"thread_id": tid, "thread_kind": "suspense", "first_pos": [5, 0],
                                           "action": action, "status": status}, pos=(n, 0))
            self.assertEqual(sum(r["payload"]["thread_id"] == tid for r in memory.read_records(conn, "p", kind="thread")), 4)

    def test_native_required_position_story_order_nullable_and_all_categories(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            eid = self.entity(conn)
            uid = self.add(conn, "utterance", {"speaker": eid, "listeners": [], "original_text": "铜钥匙"})
            self.add(conn, "world_rule", {"rule": "钥匙唯一", "origin": "prose"}, confirmation_status="confirmed")
            cid = self.add(conn, "cognition", {"holder": eid, "proposition": "钥匙位置", "attitude": "belief", "channel": "告知",
                                              "source_event_id": None, "source_utterance_id": uid})
            record = next(r for r in memory.read_records(conn, "p") if r["id"] == cid)
            self.assertIsNone(record["story_order"])
            self.assertEqual(record["pending_fields"], ["story_time", "story_order"])
            for pos in (None, (1, None), (1,), (-1, 0), (1, True)):
                with self.assertRaises(ValueError):
                    self.add(conn, "world_rule", {"rule": "r", "origin": "prose"}, pos=pos)
            for order in (float("nan"), float("inf"), "1", True):
                with self.assertRaises(ValueError):
                    self.add(conn, "world_rule", {"rule": "r", "origin": "prose"}, story_order=order)
            with self.assertRaises(ValueError):
                self.add(conn, "event", {})
            with self.assertRaises(ValueError):
                self.add(conn, "world_rule", {"rule": "r", "origin": "prose"}, branch="sandbox")
            # 数据库约束也保护章/场景，不能绕过 API 写入原生空位置。
            for column in ("narrative_chapter", "narrative_scene"):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(f"UPDATE v4_memory_records SET {column}=NULL WHERE id=?", (cid,))

    def test_legacy_unknown_scene_conservative_visibility_and_no_fake_confirmation(self):
        self.fixture()
        schema.ensure_schema(self.db)
        with self.db.read() as conn:
            self.assertFalse(any(r["narrative_chapter"] == 1 for r in memory.read_records(conn, "p", before=(1, 999))))
            self.assertTrue(any(r["narrative_chapter"] == 1 for r in memory.read_records(conn, "p", before=(2, 0))))
            self.assertFalse(any(r["legacy_baseline_id"] == "candidate" for r in memory.read_records(conn, "p")))

    def test_failed_entity_registration_leaves_no_partial_rows(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            with self.assertRaises(ValueError):
                self.entity(conn, aliases=[{"alias": "坏区间", "start_chapter": 3, "end_chapter": 1}])
            self.assertEqual(conn.execute("SELECT count(*) FROM v4_memory_entities").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM v4_memory_aliases").fetchone()[0], 0)
            self.assertEqual(memory.read_records(conn, "p"), [])

    def test_dependencies_time_correction_and_confirmation_statuses(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            ids = []
            for status in ("confirmed", "unconfirmed", "rejected", "retired"):
                ids.append(self.add(conn, "world_rule", {"rule": "规则", "origin": "prose"}, confirmation_status=status,
                                    dependencies=[{"kind": "candidate", "id": "candidate-1", "fingerprint": "candidate-hash"}]))
            self.assertEqual({r["confirmation_status"] for r in memory.read_records(conn, "p")}, memory.STATUSES)
            deps = [tuple(r) for r in conn.execute("SELECT dependency_kind,dependency_id,fingerprint FROM v4_memory_dependencies WHERE dependent_kind='memory' AND dependent_id=?", (ids[0],))]
            self.assertEqual(set(deps), {("prose", "c1:1", "fingerprint"), ("candidate", "candidate-1", "candidate-hash")})
            memory.correct_story_time(conn, "p", ids[0], story_time="第一年冬", story_order=-3.5)
            row = next(r for r in memory.read_records(conn, "p") if r["id"] == ids[0])
            self.assertEqual((row["story_time"], row["story_order"], row["pending_fields"]), ("第一年冬", -3.5, []))
            self.assertEqual(row["narrative_pos"], [1, 0])
            self.assertEqual(row["confirmation_status"], "confirmed")
            with self.assertRaises(ValueError):
                memory.correct_story_time(conn, "other", ids[0], story_time=None, story_order=1)
            memory.correct_story_time(conn, "p", ids[0], story_time=None, story_order=None)
            row = next(r for r in memory.read_records(conn, "p") if r["id"] == ids[0])
            self.assertEqual(row["pending_fields"], ["story_time", "story_order"])

    def test_sql_required_payload_and_cross_project_references(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as conn:
            eid = self.entity(conn)
            rid = self.add(conn, "world_rule", {"rule": "r", "origin": "prose"})
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE v4_memory_records SET payload='{}' WHERE id=?", (rid,))
            uid = self.add(conn, "utterance", {"speaker": eid, "listeners": [], "original_text": "铜钥匙"})
            with self.assertRaises(ValueError):
                memory.insert_record(conn, "other", "cognition", narrative_pos=(1, 0), source=self.source(),
                                     payload={"holder": eid, "proposition": "钥匙位置", "attitude": "known", "channel": "亲历",
                                              "source_event_id": None, "source_utterance_id": uid}, extraction_version="test")
            with self.assertRaises(ValueError):
                self.add(conn, "state_change", {"entity_id": eid, "attribute": "伤病", "new_value": None})
            with self.assertRaises(ValueError):
                self.add(conn, "cognition", {"holder": eid, "proposition": "p", "attitude": "known", "channel": "推断",
                                            "source_event_id": None, "source_utterance_id": None})
            with self.assertRaises(ValueError):
                self.add(conn, "event", {"description": "坏地点", "participants": [eid], "location": eid, "cause_event_id": None, "result_event_id": None})
            self.assertEqual(len(memory.read_records(conn, "p")), 3)

    def test_malformed_json_and_ambiguous_historical_revision_are_preserved(self):
        self.fixture()
        with self.db.tx() as conn:
            conn.execute("UPDATE v2_memory_baselines SET entries='not-json' WHERE id='broken'")
            conn.execute("INSERT INTO chapter_versions SELECT 'duplicate-history',project_id,chapter_id,number,2,title,plan,content,"
                         "annotations,content_hash,extraction,extraction_confirmed,world_revision,check_id,commit_id,created_at "
                         "FROM chapter_versions WHERE id='v1'")
        before = self.dump()
        schema.ensure_schema(self.db)
        self.assertEqual(before, self.dump(before))
        with self.db.read() as conn:
            records = [r for r in memory.read_records(conn, "p") if r["legacy_baseline_id"] == "b1"]
            self.assertTrue(records)
            self.assertTrue(all(r["source_revision"] is None for r in records))
            self.assertTrue(all(r["char_start"] is None for r in records))
            broken = next(r for r in memory.unmapped_entries(conn, "p") if r["baseline_id"] == "broken")
            self.assertEqual(broken["raw_entry"], "not-json")


if __name__ == "__main__":
    unittest.main()

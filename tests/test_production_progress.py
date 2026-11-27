"""制作进度只读投影；受控隔离资料，不调用上游、不接触正式作品。"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.util import canonical_json, chapter_payload_hash, new_id, sha256_text, utc_now
from novel_studio.v2 import creation_context, creation_contract, production_progress, store, workflows
from novel_studio.v2.api import V2Api


class ProductionProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="novel-progress-")
        self.addCleanup(self.temp.cleanup)
        self.service = Service(Path(self.temp.name))
        self.addCleanup(self.service.close)
        self.db = self.service.db
        self.pid = self.service.create_project({"title": "制作进度测试"})["id"]
        self.api = V2Api(self.service.v2)

    def state(self, pid=None):
        return production_progress.state(self.db, pid or self.pid)

    def steps(self):
        return {s["id"]: s for g in self.state()["groups"] for s in g["steps"]}

    def plan(self, kind, *, parent="", target="", status="approved", value=None):
        scope = kind if kind in {"direction", "book"} else f"{kind}:{parent}:{target}"
        with self.db.tx() as c:
            rid, jid, now = new_id("plan"), new_id("job"), utc_now()
            n = c.execute("SELECT coalesce(max(revision),0)+1 FROM v3_creation_revisions WHERE project_id=? AND scope_key=?",
                          (self.pid, scope)).fetchone()[0]
            base = creation_context.head(c, self.pid, scope)
            deps = canonical_json({"plans": [parent] if parent else [], "before": 1})
            digest = creation_context.project_hash(c, self.pid)
            c.execute("INSERT INTO v3_creation_jobs(id,project_id,kind,scope_key,parent_id,target_key,context_hash,project_hash,"
                      "dependencies,status,created_at,updated_at,result) VALUES(?,?,?,?,?,?,'',?,?,'completed',?,?,?)",
                      (jid, self.pid, kind, scope, parent or None, target, digest, deps, now, now,
                       canonical_json({"revision_id": rid})))
            c.execute("INSERT INTO v3_creation_revisions(id,project_id,kind,scope_key,parent_id,target_key,revision,content,"
                      "dependencies,project_hash,status,base_head,job_id,mode,model,created_at) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'manual','fixture',?)",
                      (rid, self.pid, kind, scope, parent or None, target, n,
                       canonical_json(value or creation_contract.demo(kind)), deps, digest, status, base, jid, now))
            if status == "approved" and base:
                c.execute("UPDATE v3_creation_revisions SET status='superseded' WHERE id=?", (base,))
        return rid

    def hierarchy(self, *, two_arcs=False):
        direction = self.plan("direction")
        book_data = creation_contract.demo("book")
        if two_arcs:
            book_data["arcs"].append({**book_data["arcs"][0], "key": "G2", "title": "后续阶段"})
        book = self.plan("book", parent=direction, value=book_data)
        arc = self.plan("arc", parent=book, target="G1")
        chapters = self.plan("chapters", parent=arc, target="S1")
        return direction, book, arc, chapters

    def chapter(self, *, text="", signed=False, plan="本章目标"):
        chapter = self.service.create_chapter(self.pid, {"title": "试行章", "plan": plan, "content": text})
        cid = chapter["id"]
        if text and not signed:
            self.service.save_chapter(self.pid, cid, {"expected_revision": chapter["revision"], "content": text})
        if signed:
            with self.db.tx() as c:
                row = store.chapter_row(c, self.pid, cid)
                digest = chapter_payload_hash(row["title"], row["plan"], text, "")
                c.execute("UPDATE chapters SET content=?,draft_hash=?,committed_revision=revision,status='committed' WHERE id=?",
                          (text, digest, cid))
                c.execute("INSERT INTO chapter_versions(id,project_id,chapter_id,number,revision,title,plan,content,annotations,"
                          "content_hash,extraction,world_revision,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,'complete',0,?)",
                          (new_id("version"), self.pid, cid, row["number"], row["revision"], row["title"],
                           row["plan"], text, "", digest, utc_now()))
        return cid

    def extraction(self, cid, *, status="completed", complete=True):
        with self.db.tx() as c:
            row = store.chapter_row(c, self.pid, cid)
            digest = sha256_text(row["content"])
            baseline = sha256_text(canonical_json([self.pid, cid, row["committed_revision"], digest]))
            jid, now = new_id("extract"), utc_now()
            result = dict(complete=complete, parts=[], source_revision=row["committed_revision"])
            c.execute("INSERT INTO v2_steward_jobs(id,project_id,chapter_id,kind,baseline,status,result,created_at,updated_at)"
                      " VALUES(?,?,?,'extract_v2',?,?,?,?,?)",
                      (jid, self.pid, cid, baseline, status, canonical_json(result), now, now))
        return jid

    def test_blank_project_has_ordered_missing_steps_and_no_automatic_check(self):
        result = self.state()
        self.assertEqual(result["groups"][0]["title"], "全书准备")
        self.assertEqual(result["next_step"]["step_id"], "book:direction")
        self.assertEqual(result["summary"]["complete"], 0)
        self.assertEqual(self.steps()["book:plan"]["status"], "missing")
        with self.db.read() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM v2_workflows").fetchone()[0], 0)

    def test_candidate_is_generated_and_confirmation_advances_next_step(self):
        rid = self.plan("direction", status="proposed")
        self.assertEqual(self.steps()["book:direction"]["status"], "generated")
        self.assertEqual(self.state()["next_step"]["target"]["revision_id"], rid)
        self.service.v2.creation.decision(self.pid, rid, {"decision": "approve", "option_key": "D1"})
        self.assertEqual(self.steps()["book:direction"]["status"], "complete")
        self.assertEqual(self.state()["next_step"]["step_id"], "book:plan")

    def test_pending_replacement_shows_candidate_but_keeps_current_lineage(self):
        _, book, arc, _ = self.hierarchy()
        candidate = self.plan("book", parent=self.plan_rows_parent(book), status="proposed")
        result = self.state()
        self.assertEqual(self.steps()["book:plan"]["status"], "generated")
        self.assertEqual(self.steps()["book:plan"]["target"]["revision_id"], candidate)
        self.assertTrue(any(g["id"] == f"arc:{book}:G1" for g in result["groups"]))
        self.assertTrue(any(g["id"] == f"section:{arc}:S1" for g in result["groups"]))

    def plan_rows_parent(self, rid):
        with self.db.read() as c:
            return c.execute("SELECT parent_id FROM v3_creation_revisions WHERE id=?", (rid,)).fetchone()[0]

    def test_rejected_replacement_keeps_approved_state(self):
        old = self.plan("direction")
        self.plan("direction", status="rejected")
        self.assertEqual(self.steps()["book:direction"]["status"], "complete")
        self.assertEqual(self.steps()["book:direction"]["target"]["revision_id"], old)

    def test_all_arcs_precede_current_section_work(self):
        _, book, _, _ = self.hierarchy(two_arcs=True)
        self.assertEqual(self.state()["next_step"]["step_id"], f"arc:{book}:G2:plan")

    def test_section_handoff_and_chapters_follow_actual_links(self):
        _, _, arc, planned = self.hierarchy()
        before = self.state()
        self.assertEqual(before["next_step"]["step_id"], f"section:{arc}:S1:handoff")
        cid = self.service.v2.creation.materialize(self.pid, planned, {})["chapter_ids"][0]
        group = next(g for g in self.state()["groups"] if g.get("chapter_id") == cid)
        self.assertEqual(group["parent_id"], f"section:{arc}:S1")
        self.assertEqual(self.state()["next_step"]["step_id"], f"chapter:{cid}:skeleton")
        self.assertEqual(self.steps()[f"section:{arc}:S2:plan"]["status"], "blocked")

    def test_changed_settings_mark_plans_stale_without_writing_cached_flags(self):
        self.hierarchy()
        self.service.update_project(self.pid, {"world": "新世界规则"})
        self.assertEqual(self.steps()["book:direction"]["status"], "stale")
        self.assertEqual(self.steps()["book:plan"]["status"], "stale")

    def artifact(self, cid, content="有效骨架", *, node="skeleton", parents=None):
        with self.db.tx() as c:
            store.ensure_workflow(c, self.pid, cid)
            return store.insert_artifact(c, project_id=self.pid, chapter_id=cid, node_id=node,
                                         content=content, parent_ids=parents or [], stale=False,
                                         mode="manual", model="fixture", run_id=None, review=None,
                                         revision=store.next_artifact_revision(c, cid, node))

    def test_latest_empty_artifact_does_not_fall_back_to_older_complete(self):
        cid = self.chapter()
        self.artifact(cid)
        self.artifact(cid, "")
        self.assertEqual(self.steps()[f"chapter:{cid}:skeleton"]["status"], "missing")

    def test_workflow_fingerprint_and_parent_invalidations_are_projected_read_only(self):
        cid = self.chapter()
        first = self.artifact(cid)
        self.artifact(cid, "动作", node="action", parents=[first["id"]])
        with self.db.tx() as c:
            c.execute("UPDATE v2_artifacts SET stale=1 WHERE id=?", (first["id"],))
        self.assertEqual(self.steps()[f"chapter:{cid}:action"]["status"], "stale")
        with self.db.read() as c:
            self.assertEqual(store.latest_artifact(c, cid, "action")["stale"], False)
        self.service.update_project(self.pid, {"world": "改变输入"})
        self.assertEqual(self.steps()[f"chapter:{cid}:skeleton"]["status"], "stale")

    def test_signed_legacy_chapter_is_not_forced_to_regenerate_missing_stages(self):
        cid = self.chapter(text="雨落河面。", signed=True, plan="")
        result = self.state()
        self.assertEqual(result["next_step"]["step_id"], f"chapter:{cid}:extract")
        self.assertEqual(self.steps()[f"chapter:{cid}:skeleton"]["status"], "missing")
        self.assertEqual(self.steps()[f"chapter:{cid}:commit"]["status"], "complete")

    def test_unsigned_legacy_prose_next_step_is_signoff_not_generated_stages(self):
        cid = self.chapter(text="雨落河面。", plan="")
        self.assertEqual(self.state()["next_step"]["step_id"], f"chapter:{cid}:commit")

    def test_existing_unlinked_prose_precedes_default_new_section_outline(self):
        cid = self.chapter(text="已导入待签收的正文。")
        direction = self.plan("direction")
        book = self.plan("book", parent=direction)
        self.plan("arc", parent=book, target="G1")
        self.assertEqual(self.state()["next_step"]["step_id"], f"chapter:{cid}:commit")

    def test_unapplied_material_and_unselected_sample_are_generated_not_complete(self):
        cid = self.chapter()
        with self.db.tx() as c:
            jid, now = new_id("planning"), utc_now()
            c.execute("INSERT INTO v2_steward_jobs(id,project_id,kind,baseline,status,result,created_at,updated_at) "
                      "VALUES(?,?,'planning',?,'completed',?,?,?)",
                      (jid, self.pid, creation_context.project_hash(c, self.pid),
                       canonical_json({"settings": {"characters": [{"name": "甲"}], "world": "候选世界", "outline": "候选大纲"}}),
                       now, now))
            c.execute("INSERT INTO v2_samples(id,project_id,chapter_id,kind,content,created_at) VALUES(?,?,?,'style','样本',?)",
                      (new_id("sample"), self.pid, cid, now))
        steps = self.steps()
        self.assertEqual(steps["book:world"]["status"], "generated")
        self.assertEqual(steps["book:world"]["target"]["revision_id"], jid)
        self.assertEqual(steps[f"chapter:{cid}:style_sample"]["status"], "generated")
        self.service.update_project(self.pid, {"premise": "作者已改变设定"})
        self.assertEqual(self.steps()["book:world"]["status"], "stale")

    def test_empty_memory_is_missing_until_successful_complete_extraction(self):
        cid = self.chapter(text="雨落河面。", signed=True)
        self.assertEqual(self.steps()[f"chapter:{cid}:extract"]["status"], "missing")
        self.extraction(cid, status="failed", complete=False)
        self.assertEqual(self.steps()[f"chapter:{cid}:extract"]["status"], "blocked")
        self.extraction(cid)
        steps = self.steps()
        self.assertEqual(steps[f"chapter:{cid}:extract"]["status"], "complete")
        self.assertEqual(steps[f"chapter:{cid}:memory"]["status"], "complete")

    def test_memory_confirmation_is_separate_and_old_source_is_stale(self):
        cid = self.chapter(text="甲来到渡口。", signed=True)
        self.extraction(cid)
        with self.db.tx() as c:
            row = store.chapter_row(c, self.pid, cid)
            c.execute("INSERT INTO v4_extract_candidates(id,project_id,chapter_id,source_revision,dedup_key,kind,data,"
                      "needs_confirmation,status,created_at) VALUES('candidate',?,?,?,'one','entity','{}',1,'pending',?)",
                      (self.pid, cid, row["revision"], utc_now()))
        self.assertEqual(self.steps()[f"chapter:{cid}:memory"]["status"], "generated")
        with self.db.tx() as c:
            c.execute("UPDATE v4_extract_candidates SET status='confirmed' WHERE id='candidate'")
        self.assertEqual(self.steps()[f"chapter:{cid}:memory"]["status"], "complete")
        with self.db.tx() as c:
            c.execute("UPDATE chapters SET needs_review=1 WHERE id=?", (cid,))
        self.assertEqual(self.steps()[f"chapter:{cid}:commit"]["status"], "stale")
        self.assertEqual(self.steps()[f"chapter:{cid}:memory"]["status"], "stale")

    def test_read_endpoint_has_no_writes_and_other_project_data_does_not_leak(self):
        self.hierarchy()
        cid = self.chapter()
        self.artifact(cid, "secret manuscript must not appear")
        other = self.service.create_project({"title": "另一作品"})["id"]
        with self.db.read() as c:
            mutations = []
            def authorize(action, arg1, arg2, database, trigger):
                if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                              sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE}:
                    mutations.append((action, arg1))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            c.set_authorizer(authorize)
            try:
                response = self.api.dispatch("GET", f"/api/v2/projects/{self.pid}/progress", "", {})
            finally:
                c.set_authorizer(None)
        self.assertEqual(response.status, 200)
        self.assertEqual(mutations, [])
        data = json.loads(response.body)
        self.assertNotIn("secret manuscript", json.dumps(data))
        self.assertNotIn(cid, json.dumps(self.state(other)))
        with self.assertRaises(ApiError):
            self.state("missing-project")
        with self.assertRaises(ApiError):
            self.api.dispatch("GET", f"/api/v2/projects/{self.pid}/progress", "project_id=other", {})


if __name__ == "__main__":
    unittest.main()

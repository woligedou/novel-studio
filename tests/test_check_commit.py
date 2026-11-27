from __future__ import annotations

import unittest

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError


class CheckTests(DemoTestCase):
    def test_check_is_stored_and_does_not_touch_formal_memory(self) -> None:
        before = self.service.get_project(self.pid)["project"]
        chapter = self.fresh_chapter(1)
        check = self.check(1)
        self.assertEqual(check["verdict"], "clean")
        self.assertEqual(check["revision"], chapter["revision"])
        self.assertEqual(check["content_hash"], chapter["content_hash"])
        self.assertEqual(check["world_revision"], before["world_revision"])
        self.assertTrue(check["coverage"])
        self.assertTrue(all(issue["severity"] in {"info", "warn", "error"} for issue in check["issues"]))
        self.assertTrue(all({"code", "severity", "message", "evidence", "payload"} <= set(issue) for issue in check["issues"]))

        after = self.service.get_project(self.pid)["project"]
        self.assertEqual(after["world_revision"], before["world_revision"])
        with self.service.db.read() as conn:
            before_path = conn.execute("SELECT memory_path FROM projects WHERE id=?", (self.pid,)).fetchone()[0]
        self.assertTrue(before_path)

    def test_check_requires_current_revision(self) -> None:
        chapter = self.fresh_chapter(1)
        with self.assertRaises(ApiError) as caught:
            self.service.check_chapter(self.pid, chapter["id"], {"expected_revision": chapter["revision"] + 1})
        self.assertEqual(caught.exception.code, "STALE_REVISION")

    def test_error_issue_blocks_commit(self) -> None:
        check = self.check(2)
        self.assertEqual(check["verdict"], "insufficient")
        severities = {issue["severity"] for issue in check["issues"]}
        self.assertIn("error", severities)

        payload = self.commit_payload(2, check, "key-blocked")
        with self.assertRaises(ApiError) as caught:
            self.service.commit_chapter(self.pid, self.chapter(2)["id"], payload)
        self.assertEqual(caught.exception.code, "CHECK_BLOCKING")
        self.assertEqual(caught.exception.status, 422)
        self.assertTrue(any(issue["severity"] == "error" for issue in caught.exception.details["issues"]))
        self.assertEqual(self.fresh_chapter(2)["status"], "committed")
        self.assertEqual(self.service.get_project(self.pid)["project"]["world_revision"], 3)

    def test_insufficient_requires_explicit_acknowledgement_and_reason(self) -> None:
        chapter = self.fresh_chapter(1)
        saved = self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "extraction": "partial"},
        )
        self.assertEqual(saved["revision"], 1)
        check = self.check(1)
        self.assertEqual(check["verdict"], "insufficient")
        self.assertFalse(any(issue["severity"] == "error" for issue in check["issues"]))

        for ack, reason in ((False, ""), (False, "理由"), (True, "")):
            with self.assertRaises(ApiError) as caught:
                self.service.commit_chapter(
                    self.pid,
                    chapter["id"],
                    self.commit_payload(
                        1,
                        check,
                        f"key-ack-{ack}-{bool(reason)}",
                        acknowledge_insufficient=ack,
                        acknowledgement_reason=reason,
                    ),
                )
            self.assertEqual(caught.exception.code, "ACKNOWLEDGEMENT_REQUIRED")
            self.assertEqual(caught.exception.details["verdict"], "insufficient")

        response = self.service.commit_chapter(
            self.pid,
            chapter["id"],
            self.commit_payload(
                1,
                check,
                "key-ack-ok",
                acknowledge_insufficient=True,
                acknowledgement_reason="标注抽取不完整，作者确认先签收",
            ),
        )
        self.assertEqual(response["readiness"], "ready")
        self.assertTrue(response["acknowledged_insufficient"])
        self.assertEqual(response["world_revision"], 4)
        committed = self.fresh_chapter(1)
        self.assertEqual(committed["status"], "committed")
        self.assertEqual(committed["committed_revision"], 1)

    def test_edit_after_check_makes_check_stale(self) -> None:
        check = self.check(1)
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(
            self.pid, chapter["id"], {"expected_revision": chapter["revision"], "content": "检查后又改了正文"}
        )
        payload = self.commit_payload(1, check, "key-stale")
        with self.assertRaises(ApiError) as caught:
            self.service.commit_chapter(self.pid, chapter["id"], payload)
        self.assertEqual(caught.exception.code, "STALE_CHECK")
        self.assertEqual(caught.exception.status, 409)

    def test_world_change_after_check_makes_check_stale(self) -> None:
        check = self.check(1)
        self.service.update_project(self.pid, {"world": "检查后修改的世界设定"})
        chapter = self.fresh_chapter(1)
        with self.assertRaises(ApiError) as caught:
            self.service.commit_chapter(self.pid, chapter["id"], self.commit_payload(1, check, "key-world-stale"))
        self.assertEqual(caught.exception.code, "STALE_CHECK")
        self.assertEqual(caught.exception.details["world_revision"], 4)

    def test_commit_idempotency_key(self) -> None:
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": "幂等测试用的新正文。"},
        )
        check = self.check(1)
        payload = self.commit_payload(1, check, "key-idem")
        first = self.service.commit_chapter(self.pid, chapter["id"], payload)
        self.assertEqual(first["world_revision"], 4)
        replay = self.service.commit_chapter(self.pid, chapter["id"], payload)
        self.assertEqual(replay, first)
        self.assertEqual(self.service.get_project(self.pid)["project"]["world_revision"], 4)
        with self.service.db.read() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM commits WHERE project_id=? AND idempotency_key=?",
                (self.pid, "key-idem"),
            ).fetchone()[0]
        self.assertEqual(count, 1)

        conflict = dict(payload)
        conflict["acknowledgement_reason"] = "换了一个理由"
        with self.assertRaises(ApiError) as caught:
            self.service.commit_chapter(self.pid, chapter["id"], conflict)
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_CONFLICT")
        self.assertEqual(caught.exception.status, 409)

    def test_commit_same_committed_content_is_noop(self) -> None:
        chapter = self.fresh_chapter(1)
        check = self.check(1)
        response = self.service.commit_chapter(self.pid, chapter["id"], self.commit_payload(1, check, "key-noop"))
        self.assertTrue(response["noop"])
        self.assertEqual(response["affected_chapters"], [])
        self.assertEqual(response["world_revision"], 3)
        self.assertEqual(self.service.get_project(self.pid)["project"]["world_revision"], 3)

    def test_committing_earlier_chapter_marks_later_committed_for_review(self) -> None:
        chapter = self.fresh_chapter(1)
        before = {item["number"]: item for item in self.chapters()}
        saved = self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": "第一章改签后的正文。"},
        )
        self.assertEqual(saved["revision"], 1)
        check = self.check(1)
        response = self.service.commit_chapter(
            self.pid, chapter["id"], self.commit_payload(1, check, "key-later")
        )
        self.assertEqual(response["affected_chapters"], [2, 3])
        self.assertEqual(response["world_revision"], 4)

        after = {item["number"]: item for item in self.chapters()}
        for number in (2, 3):
            self.assertTrue(after[number]["needs_review"])
            # 只打标记，不擅自修改后续正文，也不改变其草稿/签收版本。
            self.assertEqual(after[number]["content"], before[number]["content"])
            self.assertEqual(after[number]["revision"], before[number]["revision"])
            self.assertEqual(after[number]["committed_revision"], 0)
        # 目标章自身的复查标记被清除。
        self.assertFalse(after[1]["needs_review"])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from novel_studio import errors, memory
from tests.helpers import DemoTestCase


class CommitAtomicityTests(DemoTestCase):
    """故障注入测试：确认签收不会留下半提交的正文或记忆。"""

    def _memory_files(self):
        folder = self.data_dir / "memory" / self.pid
        return sorted(folder.glob("*.db"))

    def _project_row(self):
        with self.service.db.read() as conn:
            return conn.execute(
                "SELECT world_revision, memory_path, memory_world_revision FROM projects WHERE id=?",
                (self.pid,),
            ).fetchone()

    def _snapshot(self):
        chapter = self.chapter(1)
        project = self.service.get_project(self.pid)["project"]
        row = self._project_row()
        return {
            "chapter": chapter,
            "project": project,
            "memory_path": row["memory_path"],
            "memory_world_revision": row["memory_world_revision"],
            "files": self._memory_files(),
        }

    def _prepare_edit(self, number: int = 1, extra: str = "\n补充一行。"):
        chapter = self.chapter(number)
        saved = self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": chapter["content"] + extra},
        )
        check = self.service.check_chapter(
            self.pid, chapter["id"], {"expected_revision": saved["revision"]}
        )
        return saved, check

    def _commit(self, saved, check, key="atomic-key", **extra):
        payload = {
            "expected_revision": saved["revision"],
            "check_id": check["id"],
            "idempotency_key": key,
            "acknowledge_insufficient": False,
            "acknowledgement_reason": "",
        }
        payload.update(extra)
        return self.service.commit_chapter(self.pid, saved["id"], payload)

    def test_host_transaction_failure_removes_new_snapshot_and_keeps_old_state(self) -> None:
        before = self._snapshot()
        saved, check = self._prepare_edit()

        with mock.patch("novel_studio.repo.insert_commit", side_effect=RuntimeError("injected")):
            with self.assertRaises(RuntimeError):
                self._commit(saved, check, key="tx-fail")

        after = self._snapshot()
        self.assertEqual(after["chapter"]["content"], saved["content"])
        self.assertEqual(after["chapter"]["status"], "draft")
        self.assertEqual(after["chapter"]["revision"], saved["revision"])
        self.assertEqual(after["chapter"]["committed_revision"], before["chapter"]["committed_revision"])
        self.assertEqual(after["project"]["world_revision"], before["project"]["world_revision"])
        self.assertEqual(after["memory_path"], before["memory_path"])
        self.assertEqual(after["memory_world_revision"], before["memory_world_revision"])
        self.assertEqual(after["files"], before["files"], "事务失败必须删除刚发布的快照文件")

        # 旧快照仍然是可读的正式记忆，没有半提交内容。
        view = self.service.memory_view(self.pid, chapter=1, holder="god")
        self.assertEqual(view["world_revision"], before["project"]["world_revision"])
        self.assertNotIn("补充一行", "".join(str(fact) for fact in view["facts"]))

        # 重启（重新打开数据库与快照）不得暴露半提交。
        self.service.close()
        self.service = type(self.service)(self.data_dir)
        reopened = self.service.get_chapter(self.pid, self.chapter(1)["id"])["chapter"]
        self.assertEqual(reopened["committed_revision"], before["chapter"]["committed_revision"])
        self.assertEqual(self.service.memory_view(self.pid, chapter=1, holder="god")["world_revision"], before["project"]["world_revision"])

    def test_publish_failure_keeps_old_snapshot_and_project_pointer(self) -> None:
        before = self._snapshot()
        saved, check = self._prepare_edit(extra="\n发布失败测试。")

        with mock.patch("novel_studio.memory.publish", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self._commit(saved, check, key="publish-fail")

        after = self._snapshot()
        self.assertEqual(after["files"], before["files"])
        self.assertEqual(after["memory_path"], before["memory_path"])
        self.assertEqual(after["project"]["world_revision"], before["project"]["world_revision"])
        self.assertEqual(after["chapter"]["status"], "draft")

    def test_replay_failure_reports_clearly_and_preserves_snapshot(self) -> None:
        before = self._snapshot()
        saved, check = self._prepare_edit(extra="\n重放失败测试。")

        with mock.patch(
            "novel_studio.memory.staging",
            side_effect=errors.memory_replay_failed("staging 重放失败（注入）"),
        ):
            with self.assertRaises(errors.ApiError) as ctx:
                self._commit(saved, check, key="replay-fail")

        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(ctx.exception.code, "MEMORY_REPLAY_FAILED")
        after = self._snapshot()
        self.assertEqual(after["files"], before["files"])
        self.assertEqual(after["memory_path"], before["memory_path"])
        self.assertEqual(after["project"]["world_revision"], before["project"]["world_revision"])

    def test_successful_commit_keeps_previous_snapshot_for_rollback(self) -> None:
        before = self._snapshot()
        saved, check = self._prepare_edit(extra="\n成功签收测试。")
        response = self._commit(saved, check, key="success-key")

        after = self._snapshot()
        self.assertEqual(response["world_revision"], before["project"]["world_revision"] + 1)
        self.assertEqual(len(after["files"]), len(before["files"]) + 1)
        before_rel = str(before["memory_path"]).replace("\\", "/")
        after_rel = {str(path.relative_to(self.data_dir)).replace("\\", "/") for path in after["files"]}
        self.assertIn(before_rel, after_rel)
        self.assertNotEqual(str(after["memory_path"]).replace("\\", "/"), before_rel)
        view = self.service.memory_view(self.pid, chapter=1, holder="god")
        self.assertEqual(view["world_revision"], after["project"]["world_revision"])

    def test_concurrent_commits_never_leave_half_state(self) -> None:
        before_files = len(self._memory_files())
        before_wr = self._project_row()["world_revision"]

        saved1, check1 = self._prepare_edit(1, "\n并发测试一。")
        saved3, check3 = self._prepare_edit(3, "\n并发测试三。")

        def commit(chapter, saved, check, key):
            try:
                return ("ok", self._commit(saved, check, key=key))
            except errors.ApiError as exc:
                return ("err", exc.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(commit, 1, saved1, check1, "concurrent-1"),
                pool.submit(commit, 3, saved3, check3, "concurrent-3"),
            ]
            outcomes = [future.result() for future in futures]

        oks = [value for kind, value in outcomes if kind == "ok"]
        errs = [value for kind, value in outcomes if kind == "err"]
        # 版本基线只允许一个事务成功；另一个必须明确报过期，而不是半提交。
        self.assertEqual(len(oks), 1, outcomes)
        self.assertEqual(len(errs), 1, outcomes)
        self.assertIn(errs[0], {"STALE_CHECK", "STALE_REVISION"})

        row = self._project_row()
        self.assertEqual(row["world_revision"], before_wr + 1)
        self.assertEqual(len(self._memory_files()), before_files + 1)
        # 最终记忆与宿主正文一致，且能重开读取。
        view = self.service.memory_view(self.pid, chapter=3, holder="god")
        self.assertEqual(view["world_revision"], before_wr + 1)
        committed = [
            chapter for chapter in self.service.get_project(self.pid)["chapters"] if chapter["status"] == "committed"
        ]
        # 两个章被编辑成草稿，其中只有一个事务成功；另一个仍是草稿（不是半提交）。
        self.assertEqual(len(committed), 2)


if __name__ == "__main__":
    unittest.main()

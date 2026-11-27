"""v0.2 风格/声线样本：导入、异步生成、取消/恢复、选择与互斥。"""

from __future__ import annotations

import importlib
import time
import unittest
from unittest import mock

from novel_studio.errors import ApiError
from novel_studio.v2 import samples as samples_mod
from novel_studio.v2 import store
from tests.helpers import DemoTestCase

NODES = ["skeleton", "action", "scene", "rhetoric", "voice", "final", "actor", "judge"]


class SampleTestCase(DemoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider(
            {"name": "演示上游", "base_url": "", "mode": "demo", "protocol": "openai-chat"}
        )["provider"]
        self.service.v2.put_routes(
            {"routes": {node: {"provider_id": provider["id"], "model": "demo-local"} for node in NODES}}
        )

    def wait_sample_run(self, run_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.service.v2.get_sample_run(self.pid, self.cid, run_id)["run"]
            if run["status"] != "running":
                return run
            time.sleep(0.02)
        raise AssertionError("样本生成超时")

    def workflow(self) -> dict:
        return self.service.v2.get_workflow(self.pid, self.cid)

    def target_chapter(self) -> dict:
        return self.service.get_chapter(self.pid, self.cid)["chapter"]


class SampleFeatureTests(SampleTestCase):
    def test_full_running_log_capacity_rejects_before_any_generation(self):
        with self.service.db.tx() as conn:
            for _ in range(2000):
                store.insert_log(conn, project_id=self.pid, status="running")
        for mode in ("demo", "remote"):
            with self.subTest(mode=mode):
                provider = self.service.v2.create_provider({"name": "满额受控上游", "mode": mode,
                    "protocol": "openai-chat", "base_url": "http://127.0.0.1:1/v1"})["provider"]
                self.service.v2.put_routes({"routes": {
                    node: {"provider_id": provider["id"], "model": "controlled"} for node in NODES}})
                with mock.patch.object(samples_mod, "_demo_sample") as demo, \
                        mock.patch.object(samples_mod.upstream, "chat_completion") as remote:
                    run = self.service.v2.start_sample_generation(
                        self.pid, self.cid, {"kind": "style", "count": 1})["run"]
                    done = self.wait_sample_run(run["id"])
                self.assertEqual(done["status"], "failed")
                self.assertEqual(done["calls"], 0)
                self.assertIn("2000", done["error"])
                demo.assert_not_called()
                remote.assert_not_called()
                with self.service.db.read() as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM v2_logs").fetchone()[0], 2000)
                self.assertEqual(self.service.v2.logs(run_id=run["id"])["logs"], [])
                self.assertEqual(self.service.v2.list_samples(self.pid, self.cid)["samples"], [])

    def test_cancel_during_prompt_preparation_does_not_reserve_or_call(self):
        prepare = samples_mod._sample_prompt

        def cancel(*args, **kwargs):
            result = prepare(*args, **kwargs)
            with self.service.db.tx() as conn:
                conn.execute("UPDATE v2_sample_runs SET cancel_requested=1 WHERE status='running'")
            return result

        with mock.patch.object(samples_mod, "_sample_prompt", side_effect=cancel), \
                mock.patch.object(samples_mod, "_demo_sample") as generate:
            run = self.service.v2.start_sample_generation(
                self.pid, self.cid, {"kind": "style", "count": 1})["run"]
            done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["calls"], 0)
        generate.assert_not_called()
        self.assertEqual(self.service.v2.logs(run_id=run["id"])["logs"], [])

    def test_remote_call_has_reserved_log_and_updates_same_id(self):
        provider = self.service.v2.create_provider({"name": "受控上游", "mode": "remote",
            "protocol": "openai-chat", "base_url": "http://127.0.0.1:1/v1"})["provider"]
        self.service.v2.put_routes({"routes": {
            node: {"provider_id": provider["id"], "model": "controlled-model"} for node in NODES}})
        reserved = []

        def upstream(**kwargs):
            logs = self.service.v2.logs(project_id=self.pid, chapter_id=self.cid)["logs"]
            self.assertEqual(len(logs), 1)
            log = logs[0]
            self.assertEqual(log["status"], "running")
            self.assertEqual(log["system_prompt"], kwargs["system_prompt"])
            self.assertEqual(log["prompt"], kwargs["prompt"])
            self.assertEqual(log["model"], "controlled-model")
            reserved.append(log["id"])
            return {"content": "受控文风正文", "model": "response-model",
                    "usage": {"prompt_tokens": 17, "completion_tokens": 9}}

        with mock.patch.object(samples_mod.upstream, "chat_completion", side_effect=upstream) as remote:
            run = self.service.v2.start_sample_generation(
                self.pid, self.cid, {"kind": "style", "count": 1})["run"]
            done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual(done["calls"], 1)
        remote.assert_called_once()
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertEqual([log["id"] for log in logs], reserved)
        self.assertEqual(logs[0]["status"], "completed")
        self.assertEqual(logs[0]["output"], "受控文风正文")
        self.assertEqual(logs[0]["model"], "response-model")
        self.assertEqual(logs[0]["usage"]["prompt_tokens"], 17)
        self.assertIsNotNone(logs[0]["elapsed_seconds"])
        self.assertEqual(len(self.service.v2.list_samples(self.pid, self.cid)["samples"]), 1)

    def test_failed_call_finalizes_reserved_log_without_duplicate(self):
        reserved = []

        def fail(*args, **kwargs):
            log = self.service.v2.logs(project_id=self.pid, chapter_id=self.cid)["logs"][0]
            self.assertEqual(log["status"], "running")
            reserved.append(log["id"])
            raise ApiError("AI_REMOTE_ERROR", "受控失败", status=502, details={"content": "保留原文"})

        with mock.patch.object(samples_mod, "_demo_sample", side_effect=fail):
            run = self.service.v2.start_sample_generation(
                self.pid, self.cid, {"kind": "style", "count": 1})["run"]
            done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["calls"], 1)
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertEqual([log["id"] for log in logs], reserved)
        self.assertEqual(logs[0]["status"], "failed")
        self.assertEqual(logs[0]["output"], "保留原文")
        self.assertIn("受控失败", logs[0]["error"])

    def test_context_budget_failure_finishes_without_call_or_sample(self):
        self.service.update_project(self.pid, {"world": "甲" * 120000})
        with mock.patch.object(samples_mod, "_demo_sample") as generate:
            run = self.service.v2.start_sample_generation(self.pid, self.cid, {"kind": "style", "count": 1})["run"]
            done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(done["calls"], 0)
        self.assertIn("超过", done["error"])
        generate.assert_not_called()
        self.assertEqual(self.service.v2.list_samples(self.pid, self.cid)["samples"], [])

    def test_manual_reference_edit_clears_only_replaced_library_selection(self) -> None:
        for kind in ("style", "voice"):
            created = self.service.v2.create_sample(
                self.pid, self.cid,
                {"kind": kind, "content": "Original reference", "character": "Chen"},
            )["sample"]
            self.service.v2.select_sample(
                self.pid, self.cid, created["id"],
                {"selected": True, "expected_revision": self.workflow()["revision"]},
            )
        self.service.v2.put_workflow(
            self.pid, self.cid,
            {"expected_revision": self.workflow()["revision"],
             "settings": {"style_sample": "Manually revised style"}},
        )
        listed = self.service.v2.list_samples(self.pid, self.cid)
        self.assertFalse(any(s["selected"] for s in listed["samples"] if s["kind"] == "style"))
        self.assertTrue(any(s["selected"] for s in listed["samples"] if s["kind"] == "voice"))
        self.assertEqual(listed["selection"]["style_sample"], "Manually revised style")
        self.service.v2.put_workflow(
            self.pid, self.cid,
            {"expected_revision": self.workflow()["revision"],
             "settings": {"voice_samples": "Manually revised voice"}},
        )
        listed = self.service.v2.list_samples(self.pid, self.cid)
        self.assertFalse(any(s["selected"] for s in listed["samples"]))
        self.assertEqual(listed["selection"]["voice_samples"], "Manually revised voice")

    def test_module_import_and_manual_import_does_not_touch_chapter(self) -> None:
        module = importlib.import_module("novel_studio.v2.samples")
        self.assertIs(module, samples_mod)
        before = self.target_chapter()
        created = self.service.v2.create_sample(
            self.pid,
            self.cid,
            {"kind": "style", "content": "作者自带的文风样本：短句、留白。", "title": "自导入"},
        )
        self.assertEqual(created["sample"]["source"], "manual")
        listing = self.service.v2.list_samples(self.pid, self.cid)
        self.assertEqual(len(listing["samples"]), 1)
        after = self.target_chapter()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["content"], before["content"])
        self.assertEqual(self.workflow()["artifacts"], [])

    def test_generate_default_three_demo_candidates_with_distinct_styles(self) -> None:
        run = self.service.v2.start_sample_generation(
            self.pid, self.cid, {"kind": "style"}
        )["run"]
        self.assertEqual(run["status"], "running")
        done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 3)
        samples = self.service.v2.list_samples(self.pid, self.cid)["samples"]
        self.assertEqual(len(samples), 3)
        contents = [item["content"] for item in samples]
        self.assertEqual(len(set(contents)), 3)
        for index, item in enumerate(samples):
            self.assertEqual(item["source"], "generated")
            self.assertEqual(item["mode"], "demo")
            self.assertIn(f"候选 {index + 1}/3", item["content"])
            self.assertIn("风格：", item["content"])
            self.assertIn("【演示生成 · 非真实 AI 输出】", item["content"])
            self.assertIn("【演示结束", item["content"])
        # 同批候选使用同一场景，但风格要求必须不同。
        directives = [samples_mod.STYLE_DIRECTIVES[i] for i in range(3)]
        for index, item in enumerate(samples):
            self.assertIn(directives[index], item["content"])
        logs = self.service.v2.logs(project_id=self.pid, chapter_id=self.cid)["logs"]
        self.assertEqual(len(logs), 3)
        self.assertTrue(all(log["status"] == "completed" for log in logs))
        self.assertTrue(all(log["prompt"] for log in logs))

    def test_voice_generation_uses_voice_route_and_character_label(self) -> None:
        run = self.service.v2.start_sample_generation(
            self.pid,
            self.cid,
            {"kind": "voice", "character": "沈砚", "count": 2, "instruction": "更克制"},
        )["run"]
        done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "completed")
        samples = self.service.v2.list_samples(self.pid, self.cid)["samples"]
        self.assertEqual(len(samples), 2)
        for item in samples:
            self.assertEqual(item["character"], "沈砚")
            self.assertIn("角色：沈砚", item["content"])
            self.assertIn("指令：更克制", item["content"])

    def test_select_style_requires_revision_and_marks_artifacts_stale(self) -> None:
        self.service.v2.add_artifact(
            self.pid,
            self.cid,
            {"node_id": "skeleton", "content": "人工骨架", "expected_revision": 0},
        )
        created = self.service.v2.create_sample(
            self.pid, self.cid, {"kind": "style", "content": "短句。留白。"}
        )["sample"]
        revision = self.workflow()["revision"]
        with self.assertRaises(ApiError) as caught:
            self.service.v2.select_sample(
                self.pid, self.cid, created["id"], {"selected": True}
            )
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ApiError) as caught:
            self.service.v2.select_sample(
                self.pid,
                self.cid,
                created["id"],
                {"selected": True, "expected_revision": revision - 1},
            )
        self.assertEqual(caught.exception.status, 409)
        selected = self.service.v2.select_sample(
            self.pid,
            self.cid,
            created["id"],
            {"selected": True, "expected_revision": revision},
        )
        self.assertEqual(selected["selection"]["style_sample"], "短句。留白。")
        self.assertEqual(selected["workflow_revision"], revision + 1)
        self.assertTrue(self.workflow()["artifacts"][0]["stale"])

    def test_voice_selection_is_grouped_by_character(self) -> None:
        shen1 = self.service.v2.create_sample(
            self.pid,
            self.cid,
            {"kind": "voice", "content": "沈砚样本一", "character": "沈砚"},
        )["sample"]
        shen2 = self.service.v2.create_sample(
            self.pid,
            self.cid,
            {"kind": "voice", "content": "沈砚样本二", "character": "沈砚"},
        )["sample"]
        liu = self.service.v2.create_sample(
            self.pid,
            self.cid,
            {"kind": "voice", "content": "柳娘样本", "character": "柳娘"},
        )["sample"]
        revision = self.workflow()["revision"]
        first = self.service.v2.select_sample(
            self.pid,
            self.cid,
            shen1["id"],
            {"expected_revision": revision, "selected": True},
        )
        revision = first["workflow_revision"]
        second = self.service.v2.select_sample(
            self.pid,
            self.cid,
            shen2["id"],
            {"expected_revision": revision, "selected": True},
        )
        revision = second["workflow_revision"]
        third = self.service.v2.select_sample(
            self.pid,
            self.cid,
            liu["id"],
            {"expected_revision": revision, "selected": True},
        )
        self.assertEqual(third["workflow_revision"], revision + 1)
        selected = third["selection"]["voice_samples"]
        self.assertIn("沈砚：", selected)
        self.assertIn("沈砚样本二", selected)
        self.assertNotIn("沈砚样本一", selected)
        self.assertIn("柳娘：", selected)
        self.assertIn("柳娘样本", selected)
        rows = self.service.v2.list_samples(self.pid, self.cid)["samples"]
        flags = {row["id"]: row["selected"] for row in rows}
        self.assertFalse(flags[shen1["id"]])
        self.assertTrue(flags[shen2["id"]])
        self.assertTrue(flags[liu["id"]])

    def test_cancel_keeps_partial_raw_output_in_log(self) -> None:
        real_demo = samples_mod._demo_sample

        def slow_demo(*args, **kwargs):
            time.sleep(0.6)
            return real_demo(*args, **kwargs)

        with mock.patch.object(samples_mod, "_demo_sample", side_effect=slow_demo):
            run = self.service.v2.start_sample_generation(
                self.pid, self.cid, {"kind": "style", "count": 2}
            )["run"]
            time.sleep(0.15)
            cancelled = self.service.v2.cancel_sample_run(self.pid, self.cid, run["id"])["run"]
            self.assertIn(cancelled["status"], {"running", "cancelled"})
            done = self.wait_sample_run(run["id"])
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(self.service.v2.list_samples(self.pid, self.cid)["samples"], [])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["status"], "cancelled")
        self.assertIn("演示生成", logs[0]["output"])
        self.assertIn("保留在日志", logs[0]["error"])

    def test_active_sample_run_blocks_six_draft_and_vice_versa(self) -> None:
        real_demo = samples_mod._demo_sample

        def slow_demo(*args, **kwargs):
            time.sleep(0.6)
            return real_demo(*args, **kwargs)

        with mock.patch.object(samples_mod, "_demo_sample", side_effect=slow_demo):
            sample_run = self.service.v2.start_sample_generation(
                self.pid, self.cid, {"kind": "style", "count": 1}
            )["run"]
            time.sleep(0.05)
            with self.assertRaises(ApiError) as caught:
                self.service.v2.start_run(
                    self.pid, self.cid, {"node_id": "skeleton", "sequence": True}
                )
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(caught.exception.code, "SAMPLE_RUN_ACTIVE")
            self.wait_sample_run(sample_run["id"])

        # 六稿运行中，样本生成必须 409；这里直接登记一个 running 运行模拟后台任务。
        with self.service.db.tx() as conn:
            from novel_studio.util import utc_now

            conn.execute(
                "INSERT INTO v2_runs(id, project_id, chapter_id, node_id, sequence, "
                "instruction, status, current_node, error, cancel_requested, calls, "
                "baseline, created_at, updated_at) "
                "VALUES('run_manual', ?, ?, 'skeleton', 0, '', 'running', 'skeleton', '', 0, "
                "'[]', '', ?, ?)",
                (self.pid, self.cid, utc_now(), utc_now()),
            )
        try:
            with self.assertRaises(ApiError) as caught:
                self.service.v2.start_sample_generation(
                    self.pid, self.cid, {"kind": "style"}
                )
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(caught.exception.code, "WRITING_RUN_ACTIVE")
        finally:
            with self.service.db.tx() as conn:
                conn.execute("DELETE FROM v2_runs WHERE id = 'run_manual'")

    def test_recovery_marks_interrupted_sample_run_failed(self) -> None:
        from novel_studio.util import utc_now
        from novel_studio.v2.service import V2Service

        with self.service.db.tx() as conn:
            conn.execute(
                "INSERT INTO v2_sample_runs(id, project_id, chapter_id, kind, count, "
                "instruction, character, status, error, calls, cancel_requested, "
                "created_at, updated_at) VALUES('srun_stale', ?, ?, 'style', 3, '', '', "
                "'running', '', 0, 0, ?, ?)",
                (self.pid, self.cid, utc_now(), utc_now()),
            )
        recovered = V2Service(self.service)
        row = recovered.get_sample_run(self.pid, self.cid, "srun_stale")["run"]
        self.assertEqual(row["status"], "failed")
        self.assertIn("interrupted", row["error"])
        recovered.close()

    def test_recovery_finalizes_existing_running_log_without_duplicate(self):
        from novel_studio.util import utc_now

        with self.service.db.tx() as conn:
            conn.execute(
                "INSERT INTO v2_sample_runs(id,project_id,chapter_id,kind,count,instruction,character,"
                "status,error,calls,cancel_requested,created_at,updated_at) "
                "VALUES('srun_reserved',?,?,'style',1,'','','running','',1,0,?,?)",
                (self.pid, self.cid, utc_now(), utc_now()))
            log_id = store.insert_log(conn, project_id=self.pid, chapter_id=self.cid,
                run_id="srun_reserved", node_id="rhetoric", status="running", prompt="原请求")
        self.assertEqual(self.service.v2.samples.recover_interrupted(), 1)
        logs = self.service.v2.logs(run_id="srun_reserved")["logs"]
        self.assertEqual([log["id"] for log in logs], [log_id])
        self.assertEqual(logs[0]["status"], "failed")
        self.assertEqual(logs[0]["prompt"], "原请求")
        self.assertIn("interrupted", logs[0]["error"])


if __name__ == "__main__":
    unittest.main()

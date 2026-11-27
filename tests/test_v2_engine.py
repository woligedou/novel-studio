"""v0.2 后台运行引擎：暂停/继续、取消、锁冲突、输入基线、失败日志与恢复。"""

from __future__ import annotations

import time
import json
import unittest
from unittest import mock

from tests.helpers import DemoTestCase
from novel_studio import ai
from novel_studio.errors import ApiError, ai_remote_error
from novel_studio.v2 import prompts
from novel_studio.v2.engine import Engine

NODES = ["skeleton", "action", "scene", "rhetoric", "voice", "final", "actor", "judge"]


class EngineTestCase(DemoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cid = self.chapter(1)["id"]
        provider = self.service.v2.create_provider(
            {"name": "演示上游", "base_url": "", "mode": "demo", "protocol": "openai-chat"}
        )["provider"]
        self.routes = {node: {"provider_id": provider["id"], "model": "demo-local"} for node in NODES}
        self.service.v2.put_routes({"routes": self.routes})

    def start(self, node_id: str = "skeleton", sequence: bool = True, **body) -> dict:
        return self.service.v2.start_run(
            self.pid,
            self.cid,
            {"node_id": node_id, "sequence": sequence, **body},
        )["run"]

    def wait_run(self, run_id: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.service.v2.get_run(self.pid, self.cid, run_id)["run"]
            if run["status"] != "running":
                return run
            time.sleep(0.02)
        raise AssertionError("运行超时未结束")

    def wait_until_running(self, run_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.service.v2.get_run(self.pid, self.cid, run_id)["run"]
            if run["status"] == "running":
                return run
            time.sleep(0.01)
        raise AssertionError("运行未进入 running")

    def workflow(self) -> dict:
        return self.service.v2.get_workflow(self.pid, self.cid)

    # ------------------------------------------------------------------
    def test_sequence_pauses_after_skeleton_then_completes(self) -> None:
        run = self.start("skeleton", True)
        finished = self.wait_run(run["id"])
        self.assertEqual(finished["status"], "paused")
        self.assertEqual(finished["calls"], 1)
        self.assertEqual(finished["current_node"], "action")
        workflow = self.workflow()
        self.assertEqual([a["node_id"] for a in workflow["artifacts"]], ["skeleton"])
        self.assertTrue(workflow["artifacts"][0]["content"].startswith(ai.DEMO_HEADER))

        second = self.start("action", True)
        done = self.wait_run(second["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["calls"], 7)
        workflow = self.workflow()
        node_ids = [a["node_id"] for a in workflow["artifacts"]]
        self.assertEqual(node_ids, ["skeleton", "action", "scene", "rhetoric", "voice", "actor", "judge", "final"])
        final = workflow["artifacts"][-1]
        self.assertIn(ai.DEMO_HEADER, final["content"])
        self.assertIn(ai.DEMO_FOOTER, final["content"])
        self.assertEqual(final["mode"], "demo")
        judge = [a for a in workflow["artifacts"] if a["node_id"] == "judge"][-1]
        self.assertTrue(judge["review"]["valid"])
        logs = self.service.v2.logs(chapter_id=self.cid)["logs"]
        self.assertEqual(len(logs), 8)
        self.assertTrue(all(log["status"] == "completed" for log in logs))
        self.assertTrue(all(log["provider_name"] == "演示上游" for log in logs))
        self.assertTrue(all(log["usage"] is None for log in logs))
        self.assertTrue(all(log["prompt"] for log in logs))
        self.assertGreaterEqual(len(logs[0]["input_artifact_ids"]), 1)

    def test_inputs_follow_ancestor_chain_and_include_decisions(self) -> None:
        first = self.start("skeleton", True)
        self.wait_run(first["id"])
        second = self.start("action", True)
        done = self.wait_run(second["id"])
        self.assertEqual(done["status"], "completed")
        workflow = self.workflow()
        artifacts = {item["node_id"]: item for item in workflow["artifacts"]}
        self.assertEqual(
            [item["node_id"] for item in workflow["artifacts"]],
            ["skeleton", "action", "scene", "rhetoric", "voice", "actor", "judge", "final"],
        )
        logs = self.service.v2.logs(
            project_id=self.pid, chapter_id=self.cid, status="completed"
        )["logs"]
        by_node = {log["node_id"]: log for log in logs}
        judge_prompt = by_node["judge"]["prompt"]
        self.assertIn(artifacts["voice"]["content"], judge_prompt)
        self.assertIn(artifacts["actor"]["content"], judge_prompt)
        self.assertIn(artifacts["skeleton"]["content"], judge_prompt)
        final_prompt = by_node["final"]["prompt"]
        for node_id in ["skeleton", "action", "scene", "rhetoric", "voice", "actor", "judge"]:
            self.assertIn(artifacts[node_id]["content"], final_prompt)
        # 作者决定必须进入 final 的实际输入；重新运行 final 捕获新日志。
        judge = artifacts["judge"]
        decided = self.service.v2.add_decision(
            self.pid,
            self.cid,
            {
                "artifact_id": judge["id"],
                "choice": "作者接受当前处理",
                "reason": "作者确认：保留现有证据链。",
            },
        )
        self.assertEqual(len(decided["decisions"]), 1)
        rerun = self.start("final", False)
        rerun_done = self.wait_run(rerun["id"])
        self.assertEqual(rerun_done["status"], "completed")
        logs = self.service.v2.logs(
            project_id=self.pid, chapter_id=self.cid, node_id="final", status="completed"
        )["logs"]
        newest = logs[0]["prompt"]
        self.assertIn("保留现有证据链", newest)
        self.assertIn("作者接受当前处理", newest)

    def test_single_skeleton_handoff_matches_action_actual_inputs_without_regeneration(self):
        content = "骨架开头。" + "事件因果与选择。" * 2600 + "骨架末尾约束。"
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", return_value=content):
            skeleton_run = self.wait_run(self.start("skeleton", False)["id"])
        self.assertEqual(skeleton_run["status"], "completed")
        original = self.workflow()
        skeleton = original["artifacts"][-1]
        handoff = original["input_handoffs"]["action"]
        self.assertTrue(handoff["ready"])
        self.assertEqual(len(original["artifacts"]), 1)
        action_run = self.wait_run(self.start("action", False)["id"])
        self.assertEqual(action_run["status"], "completed")
        self.assertEqual(action_run["calls"], 1)
        artifacts = self.workflow()["artifacts"]
        self.assertEqual(artifacts[0], skeleton)
        self.assertEqual(artifacts[1]["parent_ids"], handoff["artifact_ids"])
        log = self.service.v2.logs(run_id=action_run["id"])["logs"][0]
        self.assertEqual(log["input_artifact_ids"], handoff["artifact_ids"])
        self.assertIn(content, log["prompt"])
        self.assertIn("骨架末尾约束", log["prompt"])

    def test_sequence_continues_from_skeleton_when_pause_is_disabled(self):
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": self.workflow()["revision"], "settings": {"pause_after_skeleton": False}})
        run = self.wait_run(self.start("skeleton", True)["id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["calls"], 8)
        workflow = self.workflow()
        skeleton = workflow["artifacts"][0]
        action = workflow["artifacts"][1]
        self.assertEqual(action["parent_ids"], [skeleton["id"]])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        action_log = next(log for log in logs if log["node_id"] == "action")
        self.assertIn(skeleton["content"], action_log["prompt"])

    def test_action_chain_is_saved_and_handed_to_scene_verbatim_in_sequence(self):
        skeleton = self.service.v2.add_artifact(self.pid, self.cid, {"node_id": "skeleton",
            "content": "E1：陈照修瓦。E2：七娘允他住一夜，不交钥匙。", "expected_revision": self.workflow()["revision"]})["artifact"]
        self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": self.workflow()["revision"], "settings": {"max_calls": 2}})
        provider = self.service.v2.create_provider({"name": "动作链交接夹具", "base_url": "http://127.0.0.1:9/v1", "api_key": "local-chain-fixture",
            "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {node: {"provider_id": provider["id"], "model": "fixture-" + node} for node in ("action", "scene")}})
        chain = ("场次：S1｜檐下｜对应骨架：E1\n开场状态：陈照在梯上，七娘在门内。\n"
                 "本场任务：修好漏处。\n必须继承：修瓦完成（来源：骨架 E1）。\n"
                 "A1｜对应骨架：E1\n承接：檐角漏雨。\n触发与目标：陈照想换一夜借宿。\n动作：陈照推瓦归槽并试水。\n"
                 "反应：水沿槽流出，不再溅上灶台。\n调整：陈照停手下梯，向七娘提出借宿。\n结果与衔接：修瓦完成，引出借宿交涉。\n知情变化：七娘确认漏处已修好。\n\n"
                 "关键调度：陈照从梯上回到檐下，七娘仍在门内，钥匙未转手。\n表现建议：下梯后可略停，不必逐步描写。\n"
                 "场次：S2｜门口｜对应骨架：E2\n开场状态：两人隔着门槛，承接陈照下梯。\n"
                 "本场任务：约定借宿边界。\n必须继承：只住一夜，不交钥匙（来源：骨架 E2）。\n"
                 "A2｜对应骨架：E2\n承接：陈照提出借宿。\n触发与目标：七娘需保留戒心。\n动作：七娘指定柴房与一夜期限。\n"
                 "反应：陈照接受条件。\n调整：七娘收起钥匙。\n结果与衔接：允许借宿一夜，钥匙仍归七娘，停章。\n知情变化：陈照知道借宿边界。\n"
                 "信息边界：读者可知借宿条件与收钥匙动作，不可把七娘未说出的顾虑写成陈照已知。")
        prose = "水沿槽流下，灶台干了。陈照从梯上下来，问能否借宿。七娘朝柴房指了指，将钥匙拢回袖中。"
        def reply(**kwargs):
            if kwargs["model"] == "fixture-action":
                self.assertIn("只输出动作链", kwargs["system_prompt"])
                self.assertIn("开场状态", kwargs["system_prompt"])
                return {"content": chain}
            self.assertEqual(kwargs["model"], "fixture-scene")
            self.assertIn(chain, kwargs["prompt"])
            self.assertIn("动作链依据：action · r1 · artifact", kwargs["prompt"])
            self.assertIn("只输出完整小说正文", kwargs["system_prompt"])
            self.assertIn("表现建议可在不改变因果与信息边界时调整或省略", kwargs["system_prompt"])
            return {"content": json.dumps({"content": prose, "dialogue_notes": []}, ensure_ascii=False)}
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=reply) as called:
            done = self.wait_run(self.start("action", True)["id"])
        self.assertEqual(done["status"], "paused", done["error"])
        self.assertEqual(done["current_node"], "rhetoric")
        self.assertEqual(done["calls"], 2)
        self.assertEqual(called.call_count, 2)
        artifacts = self.workflow()["artifacts"]
        self.assertEqual(artifacts[0], skeleton)
        self.assertEqual(artifacts[1]["content"], chain)
        self.assertEqual(artifacts[2]["content"], prose)
        self.assertIn(artifacts[1]["id"], artifacts[2]["parent_ids"])
        self.assertEqual(self.workflow()["input_handoffs"]["scene"]["artifact_ids"], artifacts[2]["parent_ids"])

    def test_scene_accepts_legacy_chain_and_prose_without_rewriting_action(self):
        self.service.v2.add_artifact(self.pid, self.cid, {"node_id": "skeleton",
            "content": "E1：修瓦换借宿，不交钥匙。", "expected_revision": self.workflow()["revision"]})
        provider = self.service.v2.create_provider({"name": "旧稿兼容夹具", "base_url": "http://127.0.0.1:9/v1",
            "api_key": "local-legacy-fixture", "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"scene": {"provider_id": provider["id"], "model": "fixture-scene"}}})
        for legacy in ("A1｜对应骨架：E1\n动作：陈照修瓦。\n结果：借宿成立，不交钥匙。",
                       "陈照将瓦片推回槽中。七娘看了看灶台，答应借宿一夜，却没有递出钥匙。"):
            with self.subTest(legacy=legacy[:10]):
                action = self.service.v2.add_artifact(self.pid, self.cid, {"node_id": "action", "content": legacy,
                    "expected_revision": self.workflow()["revision"]})["artifact"]
                before = self.workflow()["artifacts"]
                def reply(**kwargs):
                    self.assertEqual(kwargs["model"], "fixture-scene")
                    self.assertIn(legacy, kwargs["prompt"])
                    self.assertIn("旧版动作链或旧版演进正文", kwargs["system_prompt"])
                    return {"content": json.dumps({"content": "漏处修好了，七娘允他留宿一夜，钥匙仍攥在自己手里。", "dialogue_notes": []}, ensure_ascii=False)}
                with mock.patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=reply) as called:
                    done = self.wait_run(self.start("scene", False)["id"])
                self.assertEqual(done["status"], "completed", done["error"])
                self.assertEqual(done["calls"], 1)
                self.assertEqual(called.call_count, 1)
                after = self.workflow()["artifacts"]
                self.assertEqual(after[:-1], before)
                self.assertEqual(after[-1]["node_id"], "scene")
                self.assertIn(action["id"], after[-1]["parent_ids"])

    def test_run_conflict_is_rejected_while_running(self) -> None:
        real = prompts.demo_output

        def slow(node_id, **kwargs):
            time.sleep(0.4)
            return real(node_id, **kwargs)

        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=slow):
            first = self.start("skeleton", False)
            self.wait_until_running(first["id"])
            with self.assertRaises(ApiError) as caught:
                self.start("action", False)
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(caught.exception.code, "RUN_ALREADY_ACTIVE")
            self.service.v2.cancel_run(self.pid, self.cid, first["id"])
            self.wait_run(first["id"])

    def test_run_instruction_is_not_lost_after_saved_instruction(self):
        workflow = self.workflow()
        self.service.v2.put_workflow(self.pid, self.cid, {
            "expected_revision": workflow["revision"], "settings": {"instruction": "甲" * 4990 + "SAVED_END"},
        })
        run = self.start("skeleton", False, instruction="本次只写门口，不进入第二天。")
        self.assertEqual(self.wait_run(run["id"])["status"], "completed")
        prompt = self.service.v2.logs(run_id=run["id"])["logs"][0]["prompt"]
        self.assertIn("SAVED_END", prompt)
        self.assertIn("本次只写门口，不进入第二天。", prompt)

    def test_blocked_response_stops_chain_and_preserves_prior_versions(self):
        first = self.start("skeleton", True)
        self.wait_run(first["id"])
        original = self.workflow()["artifacts"]
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", return_value=prompts.BLOCKED_PREFIX + "作者锁定条件冲突。"):
            run = self.start("action", True)
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "paused")
        self.assertIn("DRAFT_BLOCKED", done["error"])
        self.assertEqual(self.workflow()["artifacts"], original)
        log = self.service.v2.logs(run_id=run["id"])["logs"][0]
        self.assertIn("作者锁定条件冲突", log["output"])
        self.assertEqual(log["status"], "paused")
        self.assertEqual(done["call_details"][-1]["status"], "paused")

    def test_empty_output_is_failure_not_an_author_decision(self):
        with mock.patch("novel_studio.v2.engine.prompts.demo_output", return_value=" \n "):
            done = self.wait_run(self.start("skeleton", True)["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("EMPTY_DRAFT", done["error"])
        self.assertEqual(self.workflow()["artifacts"], [])

    def test_final_advisories_and_candidate_branches_do_not_require_new_decisions(self):
        self.wait_run(self.start("skeleton", True)["id"])
        self.wait_run(self.start("action", True)["id"])
        review = {"summary": "可按当前候选路线继续，两个待确认建议。", "issues": [
            {"severity": level, "location": "门口", "evidence": "只借一夜", "problem": "局部表达或未确认机制",
             "options": [{"id": "keep", "label": "保留", "change": "沿用现有写法", "impact": "不改变事件"}]}
            for level in ("minor", "info")]}
        self.service.v2.add_artifact(self.pid, self.cid, {"node_id": "judge", "content": json.dumps(review, ensure_ascii=False),
            "expected_revision": self.workflow()["revision"]})
        originals = self.workflow()["artifacts"]
        provider = self.service.v2.create_provider({"name": "定稿交接回归", "base_url": "http://127.0.0.1:9/v1",
            "api_key": "final-recovery-secret", "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"final": {"provider_id": provider["id"], "model": "fixture"}}})
        raw_block = prompts.BLOCKED_PREFIX + "建议未选，需先决定内视规则。final-recovery-secret"
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": raw_block}):
            first = self.service.v2.start_run(self.pid, self.cid, {"automatic": True})["run"]
            blocked = self.wait_run(first["id"])
        self.assertEqual(blocked["node_id"], "final")
        self.assertEqual(blocked["status"], "paused")
        self.assertEqual(blocked["calls"], 1)
        log = self.service.v2.logs(run_id=first["id"])["logs"][0]
        self.assertIn("重大问题 0 项，未裁决 0 项", log["prompt"])
        self.assertIn("轻微问题 1 项，参考疑点 1 项", log["prompt"])
        self.assertIn("可基于当前声线稿交付候选", log["prompt"])
        self.assertNotIn("final-recovery-secret", log["output"])
        self.assertIn("[REDACTED]", log["output"])
        self.assertEqual(self.workflow()["artifacts"], originals)
        settings = self.workflow()["settings"]
        reply = {"content": "她收回钥匙，只允一夜。", "checks": [
            {"item": item, "status": "checked", "note": "与当前候选核对", "evidence": "她收回钥匙"}
            for item in prompts.FINAL_CHECKS], "decision_coverage": []}
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": json.dumps(reply, ensure_ascii=False)}) as called:
            run = self.start("final", False, instruction="沿用当前候选路线，不定义内视规则。")
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "completed", done["error"])
        self.assertEqual(done["calls"], 1)
        self.assertIn("沿用当前候选路线，不定义内视规则。", called.call_args.kwargs["prompt"])
        self.assertEqual(self.workflow()["settings"], settings)
        self.assertEqual(self.workflow()["artifacts"][:-1], originals)
        self.assertEqual(self.workflow()["artifacts"][-1]["content"], reply["content"])
        self.assertEqual(self.workflow()["decisions"], [])

    def test_oversized_context_makes_no_model_call(self):
        self.service.update_project(self.pid, {"world": "甲" * prompts.MAX_PROMPT_CHARACTERS})
        with mock.patch("novel_studio.v2.engine.prompts.demo_output") as generated:
            run = self.start("skeleton", False)
            done = self.wait_run(run["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("CONTEXT_TOO_LARGE", done["error"])
        generated.assert_not_called()

    def test_remote_final_stores_only_prose_and_keeps_raw_completion_in_log(self):
        self.wait_run(self.start("skeleton", True)["id"])
        self.wait_run(self.start("action", True)["id"])
        provider = self.service.v2.create_provider({"name": "受控定稿", "base_url": "http://127.0.0.1:9/v1",
            "api_key": "local-test-key", "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"final": {"provider_id": provider["id"], "model": "fixture"}}})
        payload = {"content": "她收回钥匙，只允一夜。", "checks": [
            {"item": item, "status": "checked", "note": "与当前场景核对", "evidence": "她收回钥匙"}
            for item in prompts.FINAL_CHECKS], "decision_coverage": []}
        raw = json.dumps(payload, ensure_ascii=False)
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": raw, "usage": {"total_tokens": 5}}):
            run = self.start("final", False)
            self.assertEqual(self.wait_run(run["id"])["status"], "completed")
        final = self.workflow()["artifacts"][-1]
        self.assertEqual(final["content"], payload["content"])
        self.assertEqual(final["review"]["kind"], "completion")
        self.assertEqual(self.service.v2.logs(run_id=run["id"])["logs"][0]["output"], raw)
        previous_count = len(self.workflow()["artifacts"])
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", return_value={"content": "只有正文，没有交付记录"}):
            run = self.start("final", False)
            self.assertEqual(self.wait_run(run["id"])["status"], "failed")
        self.assertEqual(len(self.workflow()["artifacts"]), previous_count)
        self.assertEqual(self.workflow()["artifacts"][-1]["id"], final["id"])

    def test_truncated_upstream_fragment_remains_in_failure_log(self):
        provider = self.service.v2.create_provider({"name": "受控截断", "base_url": "http://127.0.0.1:9/v1",
            "api_key": "local-test-key", "mode": "remote", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"skeleton": {"provider_id": provider["id"], "model": "fixture"}}})
        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=ai_remote_error("输出截断", details={"content": "未写完的片段"})):
            run = self.start("skeleton", False)
            self.assertEqual(self.wait_run(run["id"])["status"], "failed")
        self.assertEqual(self.service.v2.logs(run_id=run["id"])["logs"][0]["output"], "未写完的片段")
        self.assertEqual(self.workflow()["artifacts"], [])

    def test_cancel_does_not_write_artifact(self) -> None:
        real = prompts.demo_output

        def slow(node_id, **kwargs):
            time.sleep(0.5)
            return real(node_id, **kwargs)

        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=slow):
            run = self.start("skeleton", False)
            self.wait_until_running(run["id"])
            cancelled = self.service.v2.cancel_run(self.pid, self.cid, run["id"])["run"]
            self.assertEqual(cancelled["status"], "running")
            finished = self.wait_run(run["id"])
        self.assertEqual(finished["status"], "cancelled")
        self.assertEqual(self.workflow()["artifacts"], [])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        self.assertTrue(any(log["status"] == "cancelled" for log in logs))

    def test_input_change_during_run_rejects_output(self) -> None:
        def change_plan(node_id, **kwargs):
            chapter = self.fresh_chapter(1)
            self.service.save_chapter(
                self.pid,
                self.cid,
                {"expected_revision": chapter["revision"], "plan": "运行期间作者改了章计划"},
            )
            return "基于旧输入生成的内容"

        with mock.patch("novel_studio.v2.engine.prompts.demo_output", side_effect=change_plan):
            run = self.start("skeleton", False)
            finished = self.wait_run(run["id"])
        self.assertEqual(finished["status"], "failed")
        self.assertIn("INPUT_CHANGED", finished["error"])
        self.assertEqual(self.workflow()["artifacts"], [])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        failed = [log for log in logs if log["status"] == "failed"][-1]
        self.assertEqual(failed["output"], "基于旧输入生成的内容")
        self.assertTrue(failed["prompt"])
        self.assertEqual(failed["input_artifact_ids"], [])
        self.assertIsInstance(failed["elapsed_seconds"], float)

    def test_remote_failure_logs_provider_model_prompt_and_redacts_key(self) -> None:
        provider = self.service.v2.create_provider(
            {
                "name": "远端",
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "sk-live-secret-value",
                "mode": "remote",
                "protocol": "openai-chat",
                "timeout": 2,
            }
        )["provider"]
        routes = dict(self.routes)
        routes["skeleton"] = {"provider_id": provider["id"], "model": "remote-model"}
        self.service.v2.put_routes({"routes": routes})

        def boom(**kwargs):
            raise ai_remote_error("上游连接失败 key=sk-live-secret-value")

        with mock.patch("novel_studio.v2.engine.upstream.chat_completion", side_effect=boom):
            run = self.start("skeleton", False)
            finished = self.wait_run(run["id"])
        self.assertEqual(finished["status"], "failed")
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        failed = [log for log in logs if log["status"] == "failed"][-1]
        self.assertEqual(failed["provider_name"], "远端")
        self.assertEqual(failed["model"], "remote-model")
        self.assertTrue(failed["system_prompt"])
        self.assertTrue(failed["prompt"])
        self.assertNotIn("sk-live-secret-value", failed["error"])
        self.assertIn("[REDACTED]", failed["error"])
        self.assertEqual(self.workflow()["artifacts"], [])

    def test_invalid_review_keeps_raw_output_and_marks_failed(self) -> None:
        # 先用人工稿件补齐到 voice，再运行 actor。
        current = self.workflow()
        for node, content in (
            ("skeleton", "骨架"),
            ("action", "动作"),
            ("scene", "场景"),
            ("rhetoric", "修辞"),
            ("voice", "声线"),
        ):
            self.service.v2.add_artifact(
                self.pid,
                self.cid,
                {"node_id": node, "content": content, "expected_revision": current["revision"]},
            )
            current = self.workflow()
        with mock.patch(
            "novel_studio.v2.engine.prompts.demo_output",
            side_effect=lambda node_id, **kwargs: "这不是 JSON",
        ):
            run = self.start("actor", False)
            finished = self.wait_run(run["id"])
        self.assertEqual(finished["status"], "failed")
        actor = [a for a in self.workflow()["artifacts"] if a["node_id"] == "actor"][-1]
        self.assertEqual(actor["content"], "这不是 JSON")
        self.assertFalse(actor["review"]["valid"])
        logs = self.service.v2.logs(run_id=run["id"])["logs"]
        failed = [log for log in logs if log["status"] == "failed"][-1]
        self.assertEqual(failed["output"], "这不是 JSON")
        self.assertEqual(failed["artifact_id"], actor["id"])

    def test_recover_interrupted_marks_failed_with_log(self) -> None:
        with self.service.db.tx() as conn:
            now = "2026-01-01T00:00:00+00:00"
            conn.execute(
                "INSERT INTO v2_runs(id, project_id, chapter_id, node_id, sequence, instruction, "
                "status, current_node, error, cancel_requested, calls, baseline, created_at, updated_at) "
                "VALUES('run_dead', ?, ?, 'skeleton', 0, '', 'running', 'skeleton', '', 0, '[]', '', ?, ?)",
                (self.pid, self.cid, now, now),
            )
        Engine(self.service.db, self.service.v2.providers)
        run = self.service.v2.get_run(self.pid, self.cid, "run_dead")["run"]
        self.assertEqual(run["status"], "failed")
        logs = self.service.v2.logs(run_id="run_dead")["logs"]
        self.assertTrue(any(log["status"] == "failed" for log in logs))


if __name__ == "__main__":
    unittest.main()

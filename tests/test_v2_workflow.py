"""v0.2 画布工作流：默认图/设置、乐观锁、人工版本与作者决定、过期链。"""

from __future__ import annotations

import copy
import json
import unittest

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError


VALID_ACTOR = '{"summary":"演员检查：阿七对货郎的认知可疑。","issues":[]}'
VALID_JUDGE = (
    '{"summary":"裁判检查：章内证据充分，没有阻断问题。","issues":[]}'
)


class WorkflowTests(DemoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cid = self.chapter(1)["id"]

    def workflow(self) -> dict:
        return self.service.v2.get_workflow(self.pid, self.cid)

    def add(self, node_id: str, content: str = "人工稿件", **body) -> dict:
        current = self.workflow()
        payload = {
            "node_id": node_id,
            "content": content,
            "expected_revision": current["revision"],
            **body,
        }
        return self.service.v2.add_artifact(self.pid, self.cid, payload)

    def _full_chain(self, *, judge_content: str = VALID_JUDGE) -> dict:
        self.add("skeleton", "人工骨架")
        self.add("action", "人工动作")
        self.add("scene", "人工场景")
        self.add("rhetoric", "人工修辞")
        self.add("voice", "人工声线")
        self.add("actor", VALID_ACTOR)
        return self.add("judge", judge_content)

    # ------------------------------------------------------------------
    def test_default_workflow_shape_and_text_settings(self) -> None:
        workflow = self.workflow()
        self.assertEqual(workflow["revision"], 0)
        self.assertEqual(len(workflow["graph"]["nodes"]), 8)
        self.assertEqual(len(workflow["graph"]["edges"]), 8)
        self.assertEqual(workflow["graph"]["viewport"]["zoom"], 0.65)
        positions = {node["id"]: node["position"] for node in workflow["graph"]["nodes"]}
        self.assertEqual(positions["skeleton"], {"x": 40.0, "y": 40.0})
        self.assertEqual(positions["rhetoric"], {"x": 40.0, "y": 340.0})
        self.assertEqual(positions["final"], {"x": 640.0, "y": 340.0})
        self.assertEqual(positions["judge"], {"x": 640.0, "y": 640.0})
        self.assertEqual(workflow["settings"]["voice_samples"], "")
        self.assertEqual(workflow["settings"]["locked_facts"], "")
        self.assertEqual(workflow["artifacts"], [])
        self.assertEqual(workflow["runs"], [])
        self.assertEqual(workflow["decisions"], [])

    def test_put_workflow_normalizes_text_and_bumps_revision(self) -> None:
        workflow = self.workflow()
        settings = {
            "voice_samples": [{"character": "沈砚", "sample": "冷硬的短句。"}],
            "locked_facts": ["柳青没有死", "书信在灶台下"],
            "pause_after_skeleton": False,
            "max_calls": 4,
        }
        saved = self.service.v2.put_workflow(
            self.pid,
            self.cid,
            {"expected_revision": workflow["revision"], "settings": settings},
        )
        self.assertEqual(saved["revision"], 1)
        self.assertIsInstance(saved["settings"]["voice_samples"], str)
        self.assertIn("沈砚：冷硬的短句。", saved["settings"]["voice_samples"])
        self.assertIsInstance(saved["settings"]["locked_facts"], str)
        self.assertIn("书信在灶台下", saved["settings"]["locked_facts"])
        self.assertEqual(saved["settings"]["max_calls"], 4)
        with self.assertRaises(ApiError) as caught:
            self.service.v2.put_workflow(
                self.pid,
                self.cid,
                {"expected_revision": 0, "settings": {"max_calls": 3}},
            )
        self.assertEqual(caught.exception.status, 409)

    def test_handoff_is_visible_before_downstream_has_an_output(self) -> None:
        before = self.workflow()["input_handoffs"]
        self.assertTrue(before["skeleton"]["ready"])
        self.assertEqual(before["action"]["missing_nodes"], ["skeleton"])
        self.assertFalse(before["action"]["ready"])
        workflow = self.add("skeleton", "骨架完整输出，自动供演进稿读取。")
        skeleton = workflow["artifact"]
        handoff = workflow["input_handoffs"]["action"]
        self.assertTrue(handoff["ready"])
        self.assertEqual(handoff["artifact_ids"], [skeleton["id"]])
        self.assertEqual(handoff["source_nodes"], ["skeleton"])
        self.assertFalse(any(item["node_id"] == "action" for item in workflow["artifacts"]))
        self.assertEqual(workflow["input_handoffs"]["scene"]["missing_nodes"], ["action"])

    def test_latest_handoff_never_uses_output_history_as_current_input(self) -> None:
        original = self.add("skeleton", "原骨架")["artifact"]
        action = self.add("action", "基于原骨架的演进稿")["artifact"]
        updated = self.add("skeleton", "作者修订后的新骨架")
        newest = updated["artifact"]
        self.assertEqual(updated["input_handoffs"]["action"]["artifact_ids"], [newest["id"]])
        self.assertTrue(updated["input_handoffs"]["action"]["ready"])
        historical_action = next(item for item in updated["artifacts"] if item["id"] == action["id"])
        self.assertEqual(historical_action["parent_ids"], [original["id"]])
        self.assertTrue(historical_action["stale"])
        scene = updated["input_handoffs"]["scene"]
        self.assertFalse(scene["ready"])
        self.assertEqual(scene["stale_nodes"], ["action"])
        self.assertEqual(scene["artifact_ids"], [newest["id"], action["id"]])

    def test_handoff_tracks_topology_and_chapter_scope(self) -> None:
        workflow = self._full_chain()
        self.assertEqual(workflow["input_handoffs"]["final"]["source_nodes"],
                         ["skeleton", "action", "scene", "rhetoric", "voice", "actor", "judge"])
        graph = copy.deepcopy(workflow["graph"])
        graph["edges"] = [edge for edge in graph["edges"] if edge["source"] not in {"actor", "judge"} and edge["target"] != "actor"]
        changed = self.service.v2.put_workflow(self.pid, self.cid, {"expected_revision": workflow["revision"], "graph": graph})
        self.assertEqual(changed["input_handoffs"]["final"]["source_nodes"], ["skeleton", "action", "scene", "rhetoric", "voice"])
        self.assertFalse(changed["input_handoffs"]["final"]["ready"])
        other = self.service.v2.get_workflow(self.pid, self.chapter(2)["id"])
        self.assertEqual(other["input_handoffs"]["action"]["artifact_ids"], [])
        self.assertEqual(other["input_handoffs"]["action"]["missing_nodes"], ["skeleton"])

    def test_put_workflow_rejects_invalid_graph(self) -> None:
        workflow = self.workflow()
        no_required = copy.deepcopy(workflow["graph"])
        no_required["edges"] = [
            edge for edge in no_required["edges"] if not (edge["source"] == "voice" and edge["target"] == "final")
        ]
        with self.assertRaises(ApiError) as caught:
            self.service.v2.put_workflow(
                self.pid,
                self.cid,
                {"expected_revision": workflow["revision"], "graph": no_required},
            )
        self.assertEqual(caught.exception.status, 422)
        bad_handle = copy.deepcopy(workflow["graph"])
        for edge in bad_handle["edges"]:
            if edge["source"] == "judge" and edge["target"] == "final":
                edge["sourceHandle"] = "draft"
        with self.assertRaises(ApiError):
            self.service.v2.put_workflow(
                self.pid,
                self.cid,
                {"expected_revision": workflow["revision"], "graph": bad_handle},
            )
        # 失败的保存不改 revision
        self.assertEqual(self.workflow()["revision"], 0)

    def test_manual_artifact_requires_upstream_and_bumps_revision(self) -> None:
        with self.assertRaises(ApiError) as caught:
            self.add("action", "越过骨架")
        self.assertEqual(caught.exception.code, "PRECONDITION_MISSING")
        skeleton = self.add("skeleton", "人工骨架")
        self.assertEqual(skeleton["revision"], 1)
        self.assertEqual(skeleton["artifacts"][-1]["mode"], "manual")
        action = self.add("action", "人工动作")
        self.assertEqual(action["revision"], 2)
        self.assertEqual(len(action["artifacts"]), 2)

    def test_manual_actor_and_judge_validate_json(self) -> None:
        self.add("skeleton", "人工骨架")
        self.add("action", "人工动作")
        self.add("scene", "人工场景")
        self.add("rhetoric", "人工修辞")
        self.add("voice", "人工声线")
        with self.assertRaises(ApiError) as caught:
            self.add("actor", "这不是 JSON")
        self.assertEqual(caught.exception.status, 422)
        actor = self.add("actor", VALID_ACTOR)
        self.assertTrue(actor["artifact"]["review"]["valid"])
        judge = self.add("judge", VALID_JUDGE)
        self.assertTrue(judge["artifact"]["review"]["valid"])
        self.assertEqual(judge["revision"], 7)

    def test_manual_final_cannot_bypass_judge(self) -> None:
        self.add("skeleton", "人工骨架")
        self.add("action", "人工动作")
        self.add("scene", "人工场景")
        self.add("rhetoric", "人工修辞")
        self.add("voice", "人工声线")
        with self.assertRaises(ApiError) as caught:
            self.add("final", "人工终稿")
        self.assertIn(caught.exception.code, {"PRECONDITION_MISSING", "FINAL_REQUIRES_JUDGE"})

    def test_decision_rules_and_revision_bump(self) -> None:
        chain = self._full_chain()
        judge_id = chain["artifact"]["id"]
        skeleton_id = chain["artifacts"][0]["id"]
        revision = chain["revision"]
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {"artifact_id": skeleton_id, "choice": "x", "reason": "不是裁判"},
            )
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {"artifact_id": "art_missing", "choice": "x", "reason": "不存在"},
            )
        self.assertEqual(caught.exception.status, 404)
        decided = self.service.v2.add_decision(
            self.pid,
            self.cid,
            {"artifact_id": judge_id, "choice": "accept", "reason": "作者确认接受"},
        )
        self.assertEqual(decided["revision"], revision + 1)
        self.assertEqual(len(decided["decisions"]), 1)
        self.assertEqual(decided["decisions"][0]["choice"], "accept")

    def test_chinese_major_severity_cannot_bypass_final_or_disappear_in_ui(self):
        report = {"summary": "需要作者决定", "issues": [{"location": "门口", "evidence": "人工声线",
            "problem": "认知需要修订", "severity": "严重", "options": [{"id": "repair", "label": "修订",
            "change": "改为询问", "impact": "保留结局"}]}]}
        saved = self._full_chain(judge_content=json.dumps(report, ensure_ascii=False))
        self.assertEqual(saved["artifact"]["review"]["issues"][0]["severity"], "major")
        with self.assertRaises(ApiError) as error:
            self.add("final", "不应直接写入")
        self.assertEqual(error.exception.details["code"], "REVIEW_DECISION_REQUIRED")
        # Old JSON stored before the upgrade is normalized on read, without a migration.
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v2_artifacts SET review=? WHERE id=?", (json.dumps({"valid": True, **report}, ensure_ascii=False), saved["artifact"]["id"]))
        current = self.workflow()
        self.assertEqual(current["artifacts"][-1]["review"]["issues"][0]["severity"], "major")
        with self.assertRaises(ApiError):
            self.add("final", "仍不应写入")

    def test_blocking_issues_need_one_choice_each(self) -> None:
        judge = {
            "summary": "裁判发现两个重大问题。",
            "issues": [
                {
                    "location": "第2段",
                    "evidence": "阿七说货郎昨夜来过。",
                    "problem": "阿七没有获取路径，不能知道货郎行踪。",
                    "severity": "blocking",
                    "options": [
                        {
                            "id": "opt_add_acq",
                            "label": "补写获取路径",
                            "change": "让阿七看见货郎进院。",
                            "impact": "保留后续对白。",
                        }
                    ],
                },
                {
                    "location": "第5段",
                    "evidence": "沈砚提及灶台下的信。",
                    "problem": "沈砚尚未获得该信息。",
                    "severity": "blocking",
                    "options": [
                        {
                            "id": "opt_alt",
                            "label": "改为暗示",
                            "change": "不直接说出位置。",
                            "impact": "降低指认速度。",
                        }
                    ],
                },
            ],
        }
        chain = self._full_chain(judge_content=__import__("json").dumps(judge, ensure_ascii=False))
        judge_id = chain["artifact"]["id"]
        revision = chain["revision"]
        partial = self.service.v2.add_decision(
            self.pid,
            self.cid,
            {
                "artifact_id": judge_id,
                "reason": "先处理第一个问题。",
                "issue_choices": [
                    {"issue_index": 0, "choice": "opt_add_acq", "reason": "补获取路径。"}
                ],
            },
        )
        self.assertEqual(len(partial["decisions"]), 1)
        revision = partial["revision"]
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_artifact(
                self.pid,
                self.cid,
                {"node_id": "final", "content": "人工终稿", "expected_revision": revision},
            )
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.details["code"], "REVIEW_DECISION_REQUIRED")
        self.assertEqual(len(caught.exception.details["issues"]), 1)
        self.assertEqual(caught.exception.details["issues"][0]["issue_index"], 1)
        # 重复索引与越界索引都必须显式拒绝。
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {
                    "artifact_id": judge_id,
                    "issue_choices": [
                        {"issue_index": 0, "choice": "opt_add_acq"},
                        {"issue_index": 0, "choice": "opt_alt"},
                    ],
                },
            )
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {
                    "artifact_id": judge_id,
                    "issue_choices": [{"issue_index": 9, "choice": "opt_alt"}],
                },
            )
        self.assertEqual(caught.exception.status, 422)
        covered = self.service.v2.add_decision(
            self.pid,
            self.cid,
            {
                "artifact_id": judge_id,
                "reason": "第二个问题也处理。",
                "issue_choices": [
                    {"issue_index": 1, "choice": "opt_alt", "reason": "改为暗示。"}
                ],
            },
        )
        self.assertEqual(len(covered["decisions"]), 2)
        final = self.service.v2.add_artifact(
            self.pid,
            self.cid,
            {
                "node_id": "final",
                "content": "人工终稿",
                "expected_revision": covered["revision"],
            },
        )
        self.assertEqual(final["artifact"]["node_id"], "final")

    def test_decision_rejects_stale_judge(self) -> None:
        chain = self._full_chain()
        judge_id = chain["artifact"]["id"]
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(
            self.pid,
            self.cid,
            {"expected_revision": chapter["revision"], "plan": "作者改了章计划"},
        )
        self.assertTrue(self.workflow()["artifacts"][-1]["stale"])
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {"artifact_id": judge_id, "choice": "x", "reason": "过期裁判"},
            )
        self.assertEqual(caught.exception.status, 409)

    def test_decision_rejects_invalid_judge_review(self) -> None:
        # 直接通过 store 制造一个“无效 review”的裁判稿，模拟旧数据/异常导入。
        from novel_studio.v2 import store

        self.add("skeleton", "人工骨架")
        self.add("action", "人工动作")
        self.add("scene", "人工场景")
        self.add("rhetoric", "人工修辞")
        self.add("voice", "人工声线")
        self.add("actor", VALID_ACTOR)
        with self.service.db.tx() as conn:
            artifact = store.insert_artifact(
                conn,
                project_id=self.pid,
                chapter_id=self.cid,
                node_id="judge",
                content="坏 JSON",
                revision=store.next_artifact_revision(conn, self.cid, "judge"),
                parent_ids=[],
                stale=False,
                mode="manual",
                model="manual",
                run_id=None,
                review={"valid": False, "error": "坏结构", "issues": []},
            )
        with self.assertRaises(ApiError) as caught:
            self.service.v2.add_decision(
                self.pid,
                self.cid,
                {"artifact_id": artifact["id"], "choice": "x", "reason": "无效裁判"},
            )
        self.assertEqual(caught.exception.status, 422)

    def test_chapter_and_world_changes_make_artifacts_stale(self) -> None:
        self.add("skeleton", "人工骨架")
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(
            self.pid,
            self.cid,
            {"expected_revision": chapter["revision"], "plan": "新章计划"},
        )
        workflow = self.workflow()
        self.assertTrue(all(artifact["stale"] for artifact in workflow["artifacts"]))
        # 已过期的前置不能继续人工推进
        with self.assertRaises(ApiError) as caught:
            self.add("action", "旧输入的动作")
        self.assertEqual(caught.exception.code, "STALE_INPUT")

    def test_world_change_marks_artifacts_stale(self) -> None:
        self.add("skeleton", "人工骨架")
        project = self.service.get_project(self.pid)["project"]
        self.service.update_project(self.pid, {"world": "新世界设定"})
        self.assertGreater(self.service.get_project(self.pid)["project"]["world_revision"], project["world_revision"])
        self.assertTrue(self.workflow()["artifacts"][0]["stale"])

    def test_position_only_change_does_not_stale_artifacts(self) -> None:
        workflow = self.add("skeleton", "人工骨架")
        graph = copy.deepcopy(workflow["graph"])
        graph["nodes"][0]["position"] = {"x": 12.5, "y": 33.0}
        saved = self.service.v2.put_workflow(
            self.pid,
            self.cid,
            {"expected_revision": workflow["revision"], "graph": graph},
        )
        self.assertFalse(saved["artifacts"][0]["stale"])

    def test_artifacts_get_returns_history(self) -> None:
        self.add("skeleton", "第一版")
        self.add("skeleton", "第二版")
        workflow = self.workflow()
        skeleton_versions = [a for a in workflow["artifacts"] if a["node_id"] == "skeleton"]
        self.assertEqual([a["revision"] for a in skeleton_versions], [1, 2])


if __name__ == "__main__":
    unittest.main()

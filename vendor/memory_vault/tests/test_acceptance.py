"""14 条 MVP 验收的 unittest 复现（对应规格 v2.0 验收清单 A1–A14）。

每条测试名以 ``test_aNN_`` 开头，便于与 README 的验收映射表对照。
"""

from __future__ import annotations

import json
import unittest

from memory_vault import IdempotencyConflict, Vault
from memory_vault import decay, projector

from .helpers import (
    FixedClock,
    import_simple_chapter,
    issue_codes,
    make_vault,
    no_table_changes,
    snapshot,
    table_counts,
    unit_map,
)


class Acceptance01Mentioned(unittest.TestCase):
    """A1：participate=mentioned 不产生记忆；witness 也必须有 acquisition。"""

    def test_a01_mentioned_participation_creates_no_memory(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, summary="客栈起火", event_id="e_fire", story_time=100)
        vault.add_participation(event_id="e_fire", char_id="shen", role="mentioned")
        vault.add_participation(event_id="e_fire", char_id="liu", role="witness")

        self.assertEqual(vault.view_character("shen", 1)["units"], [])
        self.assertEqual(vault.view_character("liu", 1)["units"], [])
        self.assertEqual(vault.recall_candidates("shen", 1)["candidates"], [])

        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            visible_props=["arson"],
            story_time=100,
        )
        units = vault.view_character("liu", 1)["units"]
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["ref"], "event:e_fire")


class Acceptance02PartialPropositions(unittest.TestCase):
    """A2：一个事件含三命题，只获知"死者"时不得泄露另外两项。"""

    def test_a02_partial_visible_props_do_not_leak(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(
            chapter_no=1,
            event_id="e_fire",
            summary="柳娘为救弟弟放走柳青，又烧了客栈灭迹",
            story_time=100,
            props=["death", "release", "motive"],
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            scope="partial",
            visible_props=["death"],
            story_time=100,
        )

        view = vault.view_character("liu", 1)
        unit = view["units"][0]
        self.assertEqual(unit["visible_props"], ["death"])
        self.assertNotIn("release", unit["visible_props"])
        self.assertNotIn("motive", unit["visible_props"])
        dumped = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("救弟弟", dumped)
        self.assertNotIn("放走柳青", dumped)

        self.assertEqual(vault.recall_candidates("liu", 1, query="动机")["candidates"], [])
        self.assertEqual(vault.recall_candidates("liu", 1, query="放走")["candidates"], [])


class Acceptance03SceneBoundary(unittest.TestCase):
    """A3：at_scene_seq 指定场景之前/之后可见记忆不同（不含该场景）。"""

    def test_a03_at_scene_seq_excludes_given_scene(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        vault.add_acquisition(
            holder_id="aqi",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            visible_props=["arson"],
            story_time=100,
            scene_seq=3,
        )

        self.assertEqual(vault.view_character("aqi", 1, at_scene_seq=2)["units"], [])
        self.assertEqual(vault.view_character("aqi", 1, at_scene_seq=3)["units"], [])
        before = vault.view_character("aqi", 1, at_scene_seq=4)
        self.assertEqual(len(before["units"]), 1)
        self.assertEqual(len(vault.view_character("aqi", 1)["units"]), 1)


class Acceptance04Lies(unittest.TestCase):
    """A4：谎言含无来源秘密细节仍报 C1；已知情的谎言只报 C1c。"""

    def test_a04_lie_with_unknown_detail_reports_c1(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(
            chapter_no=1,
            event_id="e_fire",
            summary="起火",
            story_time=100,
            props=["arson", "release", "motive"],
        )
        vault.add_acquisition(
            holder_id="aqi",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            visible_props=["arson"],
            story_time=100,
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        # aqi 只被覆盖 arson，却说出 motive —— 即使 intent=lie 也先按知情判定报 C1。
        vault.add_assertion(
            chapter_no=1,
            assertion_id="a_leak",
            speaker_id="aqi",
            proposition="柳娘是为了救弟弟才放走他的",
            props=["motive"],
            intent="lie",
            story_time=100,
        )
        # liu 已知 release，谎言本身只报 C1c。
        vault.add_assertion(
            chapter_no=1,
            assertion_id="a_lie",
            speaker_id="liu",
            proposition="我根本不知道谁放走了他",
            props=["release"],
            intent="lie",
            story_time=100,
        )

        check = vault.check(1)
        codes = issue_codes(check)
        self.assertEqual(codes.count("C1"), 1, codes)
        self.assertEqual(codes.count("C1c"), 1, codes)
        c1 = [issue for issue in check["issues"] if issue["code"] == "C1"][0]
        self.assertEqual(c1["severity"], "error")
        self.assertEqual(c1["assertion_id"], "a_leak")
        c1c = [issue for issue in check["issues"] if issue["code"] == "C1c"][0]
        self.assertEqual(c1c["assertion_id"], "a_lie")


class Acceptance05NormalLived(unittest.TestCase):
    """A5：正常亲历并说出与真值一致的细节，不报 C1。"""

    def test_a05_normal_lived_claim_clean(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_world_fact(
            fact_id="f_release",
            subject="放走纵火者的人",
            predicate="是",
            object="柳娘",
            prop_key="release",
            chapter_no=1,
            story_time=100,
        )
        vault.add_event(
            chapter_no=1, event_id="e_fire", summary="起火", story_time=100, props=["release"]
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id="liu",
            proposition="放走纵火者的人是我",
            props=["release"],
            intent="claim",
            story_time=100,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), [])
        self.assertEqual(check["coverage"]["checkers"]["C1"], "evaluated")
        self.assertEqual(check["verdict"], "clean")


class Acceptance06OmniscientNarration(unittest.TestCase):
    """A6：全知叙述（speaker=NULL 且 channel=narration）写秘密不报 C1。"""

    def test_a06_omniscient_narration_not_c1(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_assertion(
            chapter_no=1,
            speaker_id=None,
            channel="narration",
            props=["motive"],
            proposition="柳娘其实是为救弟弟才放走柳青",
            story_time=100,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), [])
        self.assertEqual(check["coverage"]["checkers"]["C1"], "not_applicable")
        self.assertEqual(check["coverage"]["props_unattributed"], 0)
        self.assertEqual(check["verdict"], "clean")


class Acceptance07OrderIndependence(unittest.TestCase):
    """A7：同一组事件不同入库顺序，认知与 S/D 相同；负时间差钳 0 并标 insufficient。"""

    def _build(self, *, recall_first: bool) -> Vault:
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=0)
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        if recall_first:
            vault.recall(
                holder_id="liu",
                ref_kind="event",
                ref_id="e_fire",
                rating="good",
                chapter_no=1,
                story_time=200,
            )
            vault.revise_belief(
                holder_id="liu",
                ref_kind="event",
                ref_id="e_fire",
                belief="放走他的是我",
                chapter_no=1,
                story_time=150,
            )
        else:
            vault.revise_belief(
                holder_id="liu",
                ref_kind="event",
                ref_id="e_fire",
                belief="放走他的是我",
                chapter_no=1,
                story_time=150,
            )
            vault.recall(
                holder_id="liu",
                ref_kind="event",
                ref_id="e_fire",
                rating="good",
                chapter_no=1,
                story_time=200,
            )
        return vault

    def test_a07_insertion_order_does_not_change_replay(self):
        first = self._build(recall_first=False)
        second = self._build(recall_first=True)
        keys = (
            "visible_props",
            "belief",
            "S",
            "D",
            "reps",
            "hard",
            "exempt",
            "suppressed",
            "last_recall_story_time",
            "acquired_at_story_time",
        )
        unit_a = unit_map(first, "liu", 1)["event:e_fire"]
        unit_b = unit_map(second, "liu", 1)["event:e_fire"]
        for key in keys:
            self.assertEqual(unit_a[key], unit_b[key], key)
        self.assertEqual(unit_a["status"], unit_b["status"])

    def test_a07_negative_dt_clamped_and_insufficient(self):
        state = decay.state_at(
            story_time=100,
            last_recall_story_time=200,
            stability=14.0,
            exempt=False,
            suppressed=False,
        )
        self.assertEqual(state["raw_dt"], -100)
        self.assertEqual(state["dt"], 0)
        self.assertEqual(state["R"], 1.0)
        self.assertEqual(state["status"], "decay_insufficient")
        self.assertTrue(state["retrievable"])

        unit = {
            "holder_id": "liu",
            "ref_kind": "event",
            "ref_id": "e_fire",
            "visible_props": [],
            "belief": None,
            "distortion": None,
            "confidence": 0.8,
            "source": "lived",
            "acquired_at_story_time": 100,
            "S": 14.0,
            "D": 5.5,
            "last_recall_story_time": 200,
            "reps": 1,
            "hard": 0,
            "exempt": 0,
            "suppressed": 0,
            "derived_seq": 2,
        }
        view = projector.unit_state(unit, 100)
        self.assertEqual(view["status"], "decay_insufficient")
        self.assertEqual(view["raw_dt"], -100)


class Acceptance08Suppress(unittest.TestCase):
    """A8：suppress=1 时即使 R=1 也不可提取；unsuppress 恢复；recall 不解除。"""

    def test_a08_suppress_blocks_then_unsuppress_restores(self):
        # 关闭冷却，确保第二次 recall 真的执行（而不是被 COOLDOWN 挡掉）。
        vault = make_vault(self, cooldown_seconds=0)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        vault.add_acquisition(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.recall(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=100,
        )
        vault.set_suppress(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            enabled=True,
            chapter_no=1,
            story_time=100,
        )

        unit = unit_map(vault, "shen", 1, at_scene_seq=2)["event:e_fire"]
        self.assertEqual(unit["R"], 1.0)
        self.assertFalse(unit["retrievable"])
        self.assertEqual(unit["status"], "suppressed")
        self.assertEqual(vault.recall_candidates("shen", 1)["candidates"], [])

        # 回忆不会解除 suppress：仍不可提取。
        recalled = vault.recall(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            rating="hard",
            chapter_no=1,
            story_time=120,
            idem_key="recall-while-suppressed",
        )
        self.assertTrue(recalled["ok"])
        self.assertEqual(recalled["state"]["status"], "suppressed")
        self.assertFalse(recalled["state"]["retrievable"])
        unit = unit_map(vault, "shen", 1, at_scene_seq=2)["event:e_fire"]
        self.assertTrue(unit["suppressed"])
        self.assertFalse(unit["retrievable"])

        vault.set_suppress(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            enabled=False,
            chapter_no=1,
            story_time=130,
        )
        unit = unit_map(vault, "shen", 1, at_scene_seq=2)["event:e_fire"]
        self.assertFalse(unit["suppressed"])
        self.assertTrue(unit["retrievable"])
        self.assertEqual(len(vault.recall_candidates("shen", 1)["candidates"]), 1)


class Acceptance09Rebuild(unittest.TestCase):
    """A9：删除 memory_unit 后 rebuild_mind 能逐字段重建。"""

    def test_a09_rebuild_equals_before_delete(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.revise_belief(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            belief="是我放走了他",
            chapter_no=1,
            story_time=150,
        )
        vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=200,
        )
        before = snapshot(vault)["memory_unit"]
        self.assertTrue(before)

        vault.conn.execute("DELETE FROM memory_unit")
        self.assertEqual(table_counts(vault)["memory_unit"], 0)

        result = vault.rebuild_mind()
        self.assertEqual(result["units"], len(before))
        after = snapshot(vault)["memory_unit"]
        self.assertEqual(before, after)


class Acceptance10ClockIndependent(unittest.TestCase):
    """A10：重放不受挂钟影响（时钟 +1 年，结果不变）。"""

    def test_a10_replay_ignores_wall_clock(self):
        clock = FixedClock()
        vault = make_vault(self, clock=clock)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=200,
        )
        before = unit_map(vault, "liu", 1)

        clock.advance(days=365)
        vault.rebuild_mind()
        after = unit_map(vault, "liu", 1)
        self.assertEqual(before, after)


class Acceptance11C3(unittest.TestCase):
    """A11：C3 同日先后不报错、明确同时才 error、时段不明 insufficient。"""

    def _chapter_with_two_events(self, props_b, *, time_b=100):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(
            chapter_no=1,
            event_id="e_village",
            summary="在村里出现",
            story_time=100,
            location="村",
            props=["order:1"],
        )
        vault.add_event(
            chapter_no=1,
            event_id="e_town",
            summary="在镇上出现",
            story_time=time_b,
            location="镇",
            props=props_b,
        )
        vault.add_participation(event_id="e_village", char_id="shen", role="principal")
        vault.add_participation(event_id="e_town", char_id="shen", role="principal")
        return vault

    def test_a11_same_day_with_order_evidence_no_error(self):
        vault = self._chapter_with_two_events(["order:2"])
        check = vault.check(1)
        self.assertEqual(issue_codes(check), [])
        self.assertEqual(check["coverage"]["checkers"]["C3"], "evaluated")
        self.assertEqual(check["verdict"], "clean")

    def test_a11_explicit_simultaneous_is_error(self):
        vault = self._chapter_with_two_events(["simultaneous"])
        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["C3"])
        self.assertEqual(check["issues"][0]["severity"], "error")
        self.assertEqual(check["coverage"]["checkers"]["C3"], "evaluated")

    def test_a11_unknown_time_is_insufficient(self):
        vault = self._chapter_with_two_events(["order:2"], time_b=None)
        check = vault.check(1)
        self.assertEqual(check["coverage"]["checkers"]["C3"], "insufficient")
        self.assertNotEqual(check["verdict"], "clean")

    def test_a11_same_day_no_order_evidence_is_insufficient(self):
        vault = self._chapter_with_two_events([])
        check = vault.check(1)
        self.assertEqual(issue_codes(check), [])
        self.assertEqual(check["coverage"]["checkers"]["C3"], "insufficient")


class Acceptance12Idempotency(unittest.TestCase):
    """A12：同 key 同参只生效一次；同 key 异参 409；失败事务零残留。"""

    def test_a12_same_key_same_params_single_effect(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        params = dict(
            promisor_id="shen",
            content="三日内查明真凶",
            promisee_id="liu",
            deadline_chapter=2,
            evidence_chapter=1,
            promise_id="p_fire",
        )
        first = vault.add_promise(idem_key="promise-key", **params)
        counts_after_first = table_counts(vault)
        second = vault.add_promise(idem_key="promise-key", **params)
        self.assertEqual(first, second)
        self.assertEqual(table_counts(vault), counts_after_first)
        logged = vault.conn.execute(
            "SELECT idem_key FROM command_log WHERE idem_key='promise-key'"
        ).fetchall()
        self.assertEqual(len(logged), 1)
        self.assertEqual(
            len([e for e in vault.ledger_entries() if e["op"] == "add_promise"]), 1
        )

    def test_a12_same_key_different_params_conflicts(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_promise(
            promisor_id="shen",
            content="甲",
            evidence_chapter=1,
            promise_id="p1",
            idem_key="k",
        )
        with self.assertRaises(IdempotencyConflict):
            vault.add_promise(
                promisor_id="shen",
                content="乙",
                evidence_chapter=1,
                promise_id="p2",
                idem_key="k",
            )
        self.assertEqual(len(vault.list_promises()), 1)

    def test_a12_failed_transaction_leaves_no_residue(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        before = table_counts(vault)
        text = "\n".join(
            [
                "# 第 2 章",
                "@meta start=200 end=300 extraction=complete",
                "@event id=e_x summary=某事 time=200",
                "@participate event=e_missing char=shen role=witness",
                "",
            ]
        )
        from memory_vault import ValidationError

        with self.assertRaises(ValidationError):
            vault.import_chapter(2, text, idem_key="broken-import")
        self.assertEqual(table_counts(vault), before)
        self.assertIsNone(
            vault.conn.execute(
                "SELECT 1 FROM command_log WHERE idem_key='broken-import'"
            ).fetchone()
        )
        self.assertIsNone(
            vault.conn.execute("SELECT 1 FROM chapter WHERE chapter_no=2").fetchone()
        )


class Acceptance13Readonly(unittest.TestCase):
    """A13：check/view/diff/export-report/recall_candidates 对所有表零写入。"""

    def test_a13_read_operations_do_not_write(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.add_acquisition(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="read",
            visible_props=["arson"],
            story_time=100,
        )

        with no_table_changes(self, vault):
            vault.check(1)
            vault.view_god(1)
            vault.view_character("liu", 1)
            vault.view_character("liu", 1, at_scene_seq=2)
            vault.diff(1, "liu")
            vault.recall_candidates("liu", 1)
            vault.recall_candidates("liu", 1, query="release", include_unretrievable=True)
            report = vault.export_report()
            self.assertIn("角色记忆体检查报告", report["content"])
            vault.list_chapters()
            vault.list_characters()
            vault.list_promises()
            vault.ledger_entries()
            vault.command_log_entries()


class Acceptance14Coverage(unittest.TestCase):
    """A14：coverage 不完整则 verdict != clean；无承诺且抽取完成时 C6=not_applicable。"""

    def test_a14_incomplete_coverage_not_clean(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_assertion(
            chapter_no=1,
            speaker_id=None,
            channel="speech",
            props=["motive"],
            proposition="听说是为了救弟弟",
            story_time=100,
        )
        check = vault.check(1)
        self.assertGreater(check["coverage"]["props_unattributed"], 0)
        self.assertNotEqual(check["verdict"], "clean")
        self.assertEqual(check["verdict"], "insufficient")

    def test_a14_no_promise_c6_not_applicable(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_event(chapter_no=1, event_id="e_fire", summary="起火", story_time=100)
        check = vault.check(1)
        self.assertEqual(check["coverage"]["checkers"]["C6"], "not_applicable")
        self.assertEqual(check["verdict"], "clean")


if __name__ == "__main__":
    unittest.main()

"""相邻回归：C1b/C6/时间未知/400 天衰减/冷却/章节修订/整本重验/备份/CLI 冒烟。

这些用例对应规格里容易被实现细节破坏的边界，故意与 14 条验收分开命名。
"""

from __future__ import annotations

import json
import os
import sqlite3
import unittest
from pathlib import Path

from memory_vault import (
    IdempotencyConflict,
    StaleContentError,
    Vault,
    VaultError,
)
from memory_vault import decay

from .helpers import (
    FixedClock,
    chapter_text,
    import_simple_chapter,
    issue_codes,
    make_vault,
    table_counts,
    unit_map,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_BOOK = REPO_ROOT / "samples" / "book"


def _add_fire_event(vault: Vault, *, story_time: int = 100, props=None) -> None:
    vault.add_event(
        chapter_no=1,
        event_id="e_fire",
        summary="客栈起火",
        story_time=story_time,
        props=props or ["arson", "release", "motive"],
    )


class RegressionC1b(unittest.TestCase):
    """C1b：角色真诚相信一个与真值冲突、但与其获知内容一致的说法。"""

    def test_c1b_sincere_false_belief(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        _add_fire_event(vault)
        vault.add_world_fact(
            fact_id="f_arson",
            subject="纵火者",
            predicate="是",
            object="柳青",
            prop_key="arson",
            chapter_no=1,
            story_time=100,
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
        vault.revise_belief(
            holder_id="aqi",
            ref_kind="event",
            ref_id="e_fire",
            belief="纵火者是货郎",
            chapter_no=1,
            story_time=150,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id="aqi",
            proposition="纵火者是货郎",
            props=["arson"],
            intent="claim",
            story_time=160,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["C1b"])
        self.assertEqual(check["issues"][0]["severity"], "info")
        self.assertEqual(check["coverage"]["checkers"]["C1"], "evaluated")
        # 仅 info 且覆盖完整 → clean；信息仍保留在 issues 中展示。
        self.assertEqual(check["verdict"], "clean")


class RegressionC1Severity(unittest.TestCase):
    """C1：抽取未声明完整时降为 warn；作者显式 explain 时走 author_override。"""

    def _prepare(self, vault: Vault) -> None:
        vault.add_world_fact(
            fact_id="f_letter",
            subject="那封书信",
            predicate="藏在",
            object="灶台下",
            prop_key="letter",
            chapter_no=1,
            story_time=0,
        )
        vault.add_acquisition(
            holder_id="shen",
            ref_kind="world_fact",
            ref_id="f_letter",
            chapter_no=1,
            source="read",
            visible_props=["letter"],
            story_time=100,
        )

    def test_partial_extraction_downgrades_c1_to_warn(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, extraction="partial")
        self._prepare(vault)
        vault.add_assertion(
            chapter_no=1,
            speaker_id="aqi",
            proposition="书信藏在灶台下",
            props=["letter"],
            intent="claim",
            story_time=160,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["C1"])
        self.assertEqual(check["issues"][0]["severity"], "warn")
        self.assertEqual(check["verdict"], "insufficient")  # 抽取未声明完整

    def test_author_explained_uses_override_not_c1(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, extraction="complete")
        self._prepare(vault)
        vault.add_assertion(
            chapter_no=1,
            speaker_id="aqi",
            proposition="书信藏在灶台下",
            props=["letter"],
            intent="claim",
            story_time=160,
            author_explained=True,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["author_override"])
        self.assertEqual(check["issues"][0]["severity"], "info")
        self.assertEqual(check["verdict"], "clean")



class RegressionVerdictInfoOnly(unittest.TestCase):
    """verdict：仅 info 且覆盖完整 → clean；info 但归属不全 → insufficient。"""

    def test_info_only_with_complete_coverage_is_clean(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=100, end=200)
        vault.add_world_fact(
            fact_id="f_release",
            subject="放走纵火者的人",
            predicate="是",
            object="柳娘",
            prop_key="release",
            chapter_no=1,
            story_time=0,
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="world_fact",
            ref_id="f_release",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id="liu",
            proposition="我没有放走任何人",
            props=["release"],
            intent="lie",
            story_time=160,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["C1c"])
        self.assertEqual(check["issues"][0]["severity"], "info")
        self.assertEqual(check["verdict"], "clean")

    def test_info_but_unattributed_is_insufficient(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=100, end=200)
        vault.add_world_fact(
            fact_id="f_arson",
            subject="纵火者",
            predicate="是",
            object="柳青",
            prop_key="arson",
            chapter_no=1,
            story_time=0,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id=None,
            channel="speech",
            proposition="纵火者是柳青",
            props=["arson"],
            intent="claim",
            story_time=160,
        )

        check = vault.check(1)
        self.assertEqual(issue_codes(check), ["C1e"])
        self.assertEqual(check["issues"][0]["severity"], "info")
        self.assertGreater(check["coverage"]["props_unattributed"], 0)
        self.assertEqual(check["verdict"], "insufficient")


class RegressionC6(unittest.TestCase):
    """C6：open 承诺逾期 warn；已结束承诺不报；纯故事时间截止也能判断。"""

    def test_c6_expired_by_chapter(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_promise(
            promisor_id="shen",
            content="三日内查明真凶",
            promisee_id="liu",
            deadline_chapter=1,
            evidence_chapter=1,
            promise_id="p_fire",
        )
        import_simple_chapter(vault, 2, start=300, end=400)
        check = vault.check(2)
        self.assertEqual(issue_codes(check), ["C6"])
        self.assertEqual(check["issues"][0]["severity"], "warn")
        self.assertEqual(check["coverage"]["checkers"]["C6"], "evaluated")

    def test_c6_closed_promise_not_reported(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        vault.add_promise(
            promisor_id="shen",
            content="三日内查明真凶",
            evidence_chapter=1,
            deadline_chapter=1,
            status="kept",
            promise_id="p_done",
        )
        import_simple_chapter(vault, 2, start=300, end=400)
        check = vault.check(2)
        self.assertEqual(issue_codes(check), [])
        self.assertEqual(check["coverage"]["checkers"]["C6"], "not_applicable")

    def test_c6_expired_by_story_time(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=100, end=200)
        vault.add_promise(
            promisor_id="shen",
            content="两天内给答复",
            evidence_chapter=1,
            deadline_story_time=150,
            promise_id="p_time",
        )
        import_simple_chapter(vault, 2, start=300, end=400)
        check = vault.check(2)
        self.assertIn("C6", issue_codes(check))


class RegressionUnknownTime(unittest.TestCase):
    """时间未知：decay_unknown，不冻结；整章 story_time 缺失 → insufficient。"""

    def test_unknown_story_time(self):
        vault = make_vault(self)
        text = "\n".join(
            [
                "# 第 1 章",
                "@meta extraction=complete",
                "@char id=shen name=沈砚",
                "@char id=liu name=柳娘",
                "@event id=e_x summary=无名事件",
                "@acq id=q_x holder=liu ref=event:e_x source=told visible=release",
                "",
            ]
        )
        vault.import_chapter(1, text)

        view = vault.view_character("liu", 1)
        self.assertEqual(len(view["units"]), 1)
        unit = view["units"][0]
        self.assertIsNone(unit["R"])
        self.assertEqual(unit["status"], "decay_unknown")
        self.assertTrue(unit["retrievable"])
        self.assertEqual(view["summary"]["unknown_time"], 1)

        check = vault.check(1)
        self.assertFalse(check["coverage"]["story_time_known"])
        self.assertEqual(check["verdict"], "insufficient")
        self.assertEqual(check["coverage"]["checkers"]["C3"], "insufficient")


class RegressionDecay400Days(unittest.TestCase):
    """S=7 与 S=100 在 400 天后的 R/冻结行为，以及 exempt 的优先级。"""

    def test_s7_and_s100_after_400_days(self):
        state7 = decay.state_at(
            story_time=400,
            last_recall_story_time=0,
            stability=7.0,
            exempt=False,
            suppressed=False,
        )
        self.assertAlmostEqual(state7["R"], (1 + (19 / 81) * 400 / 7) ** -0.5, places=6)
        self.assertLess(state7["R"], 0.5)
        self.assertEqual(state7["status"], "frozen")
        self.assertFalse(state7["retrievable"])

        state100 = decay.state_at(
            story_time=400,
            last_recall_story_time=0,
            stability=100.0,
            exempt=False,
            suppressed=False,
        )
        self.assertAlmostEqual(state100["R"], (1 + (19 / 81) * 400 / 100) ** -0.5, places=6)
        self.assertGreater(state100["R"], 0.5)
        self.assertEqual(state100["status"], "ok")
        self.assertTrue(state100["retrievable"])

        exempt = decay.state_at(
            story_time=400,
            last_recall_story_time=0,
            stability=7.0,
            exempt=True,
            suppressed=False,
        )
        self.assertLess(exempt["R"], 0.5)
        self.assertEqual(exempt["status"], "exempt")
        self.assertTrue(exempt["retrievable"])

    def test_initial_stability_mapping(self):
        self.assertEqual(decay.initial_stability("event", "lived"), 14.0)
        self.assertEqual(decay.initial_stability("event", "witnessed"), 14.0)
        self.assertEqual(decay.initial_stability("world_fact", "read"), 7.0)
        self.assertEqual(decay.initial_stability("note", "read"), 3.0)
        self.assertEqual(decay.initial_stability("promise", "told"), 14.0)
        self.assertEqual(decay.initial_stability("event", "read", exempt=True), 10.5)


class RegressionCooldown(unittest.TestCase):
    """冷却：同 key 返回同结果；不同 key 冷却拒绝且不落事件；过期需新 key。"""

    def test_cooldown_idempotency(self):
        clock = FixedClock()
        vault = make_vault(self, clock=clock)
        import_simple_chapter(vault, 1)
        _add_fire_event(vault)
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=100,
        )

        first = vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=100,
            idem_key="recall-1",
        )
        self.assertTrue(first["ok"])
        again = vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=100,
            idem_key="recall-1",
        )
        self.assertEqual(first, again)
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM belief_event WHERE kind='recall'"
            ).fetchone()[0],
            1,
        )

        blocked = vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=120,
            idem_key="recall-2",
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "COOLDOWN")
        self.assertIn("expires_at", blocked)
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM belief_event WHERE kind='recall'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM command_log WHERE idem_key='recall-2'"
            ).fetchone()[0],
            1,
        )

        with self.assertRaises(IdempotencyConflict):
            vault.recall(
                holder_id="liu",
                ref_kind="event",
                ref_id="e_fire",
                rating="hard",
                chapter_no=1,
                story_time=130,
                idem_key="recall-1",
            )

        clock.advance(seconds=3600)
        allowed = vault.recall(
            holder_id="liu",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=140,
            idem_key="recall-3",
        )
        self.assertTrue(allowed["ok"])
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM belief_event WHERE kind='recall'"
            ).fetchone()[0],
            2,
        )


class RegressionChapterRevision(unittest.TestCase):
    """章节修订必须清掉该章旧抽取；被删掉的"告知"不能留在当前记忆里。"""

    def _base(self) -> Vault:
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        _add_fire_event(vault)
        return vault

    def _chapter_two(self, *, with_notice: bool) -> str:
        lines = [
            "# 第 2 章",
            "@meta start=200 end=300 extraction=complete",
            "@event id=e_rumor summary=街谈巷议 time=200 place=茶馆",
        ]
        if with_notice:
            lines.extend(
                [
                    "@acq id=q_aqi holder=aqi ref=event:e_fire source=witnessed visible=release time=210",
                    '@say id=a_aqi speaker=aqi props=release text="我看见柳娘放走了他。" time=220',
                ]
            )
        lines.append("")
        return "\n".join(lines)

    def test_revision_removes_removed_notice(self):
        vault = self._base()
        vault.import_chapter(2, self._chapter_two(with_notice=True))
        self.assertEqual(len(unit_map(vault, "aqi", 2)), 1)
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM acquisition WHERE chapter_no=2"
            ).fetchone()[0],
            1,
        )

        # 修订：删掉"告知"与那句对白，正文时间不变。
        result = vault.import_chapter(2, self._chapter_two(with_notice=False))
        self.assertEqual(result["version"], 2)
        self.assertTrue(result["backup"], "修订应保留旧正文备份")
        self.assertTrue(Path(result["backup"]).exists())
        self.assertEqual(result["removed"]["acquisition"], 1)
        self.assertEqual(result["removed"]["assertion"], 1)
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM acquisition WHERE chapter_no=2"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM assertion WHERE chapter_no=2"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(unit_map(vault, "aqi", 2), {})
        self.assertIn(
            "import_chapter",
            {entry["op"] for entry in vault.ledger_entries()},
        )

        # 被删掉的告知不能再被当成"已知"：同样的话现在报 C1（抽取完整 → error）。
        vault.add_assertion(
            chapter_no=2,
            speaker_id="aqi",
            proposition="我看见柳娘放走了他",
            props=["release"],
            intent="claim",
            story_time=220,
        )
        check = vault.check(2)
        self.assertEqual(issue_codes(check), ["C1"])
        self.assertEqual(check["issues"][0]["severity"], "error")

    def test_expected_hash_guard(self):
        vault = self._base()
        row = vault.list_chapters()[0]
        self.assertEqual(row["version"], 1)
        with self.assertRaises(StaleContentError):
            vault.revise_chapter(
                1,
                chapter_text(1, characters="", start=100, end=250),
                expected_content_hash="0" * 64,
            )
        result = vault.revise_chapter(
            1,
            chapter_text(1, characters="", start=100, end=250),
            expected_content_hash=row["content_hash"],
        )
        self.assertEqual(result["version"], 2)
        self.assertEqual(vault.list_chapters()[0]["story_time_end"], 250)

    def test_entity_validation_rolls_back(self):
        vault = self._base()
        before = table_counts(vault)
        with self.assertRaises(VaultError):
            vault.add_participation(event_id="e_missing", char_id="shen", role="witness")
        self.assertEqual(table_counts(vault), before)


class RegressionWholeBook(unittest.TestCase):
    """样例书整本：检查结果、重验、视图、报告、diff、备份。"""

    @classmethod
    def setUpClass(cls):
        if not SAMPLE_BOOK.is_dir():
            raise unittest.SkipTest("样例书目录不存在")

    def _vault(self) -> Vault:
        vault = make_vault(self)
        vault.import_book(str(SAMPLE_BOOK))
        return vault

    def test_sample_book_verdicts(self):
        vault = self._vault()
        self.assertEqual([row["chapter_no"] for row in vault.list_chapters()], [1, 2, 3])
        check1 = vault.check(1)
        check2 = vault.check(2)
        check3 = vault.check(3)
        self.assertEqual(check1["verdict"], "clean")  # 仅 C1c info，覆盖完整
        self.assertIn("C1c", issue_codes(check1))
        self.assertEqual(check2["verdict"], "insufficient")
        for code in ("C1", "C1b", "C1d", "C1e"):
            self.assertIn(code, issue_codes(check2), code)
        self.assertEqual(check3["verdict"], "issues_found")
        self.assertIn("C1f", issue_codes(check3))
        self.assertIn("C6", issue_codes(check3))

    def test_sample_suppress_and_frozen_visible(self):
        vault = self._vault()
        view = vault.view_character("shen", 3)
        units = {unit["ref"]: unit for unit in view["units"]}
        self.assertTrue(units["event:e_fire"]["suppressed"])
        self.assertFalse(units["event:e_fire"]["retrievable"])
        letter = units["world_fact:f_letter"]
        self.assertEqual(letter["status"], "frozen")

        report = vault.export_report()
        self.assertTrue(report["suppression_visible"])
        self.assertTrue(report["frozen_visible"])
        self.assertIn("C1b", report["issue_codes"])
        self.assertIn("知情越界", report["content"])
        self.assertIn("suppress", report["content"])

    def test_revalidate_whole_book(self):
        vault = self._vault()
        result = vault.revalidate()
        self.assertEqual(len(result["chapters"]), 3)
        self.assertEqual(result["chapters"][1], "clean")
        self.assertEqual(
            vault.conn.execute(
                "SELECT COUNT(*) FROM ledger WHERE op='revalidate'"
            ).fetchone()[0],
            1,
        )

    def test_diff_and_recall_candidates(self):
        vault = self._vault()
        diff = vault.diff(2, "aqi")
        self.assertTrue(diff["ok"])
        refs = {item["ref"] for item in diff["changed"]}
        self.assertIn("event:e_fire", refs)
        candidates = vault.recall_candidates("shen", 1, query="arson")
        self.assertTrue(candidates["candidates"])
        for unit in candidates["candidates"]:
            self.assertIn("arson", unit["visible_props"])

    def test_backup_database_is_consistent(self):
        vault = self._vault()
        dest = Path(vault.test_dir) / "backup.db"
        vault.backup_database(dest)
        connection = sqlite3.connect(str(dest))
        try:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM chapter").fetchone()[0], 3
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM belief_event").fetchone()[0],
                vault.conn.execute("SELECT COUNT(*) FROM belief_event").fetchone()[0],
            )
        finally:
            connection.close()


class RegressionC6Visibility(unittest.TestCase):
    """C6 只应看到"本章及以前已经出现"的承诺，不能拿未来章节的承诺提前报警。"""

    def test_promise_appearing_later_is_not_checked_early(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=100, end=200)
        import_simple_chapter(vault, 2, start=200, end=300)
        vault.add_promise(
            promisor_id="shen",
            promisee_id="liu",
            content="明天还钱",
            promise_id="p_late",
            deadline_story_time=150,
            status="open",
            evidence_chapter=2,
        )
        early = vault.check(1)
        self.assertEqual(early["coverage"]["checkers"]["C6"], "not_applicable")
        self.assertNotIn("C6", issue_codes(early))

        later = vault.check(2)
        self.assertEqual(later["coverage"]["checkers"]["C6"], "evaluated")
        self.assertIn("C6", issue_codes(later))


class RegressionC1fSelfReference(unittest.TestCase):
    """C1f：第一人称复述与本人相关的真值，也应被识别为"准确复述"。"""

    def test_first_person_confession_triggers_c1f(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=0, end=500)
        vault.add_world_fact(
            fact_id="f_release",
            subject="放走纵火者的人",
            predicate="是",
            object="柳娘",
            prop_key="release",
            chapter_no=1,
            story_time=0,
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="world_fact",
            ref_id="f_release",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=0,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id="liu",
            proposition="我认罪，人是我放走的",
            props=["release"],
            intent="claim",
            story_time=400,
        )
        check = vault.check(1)
        self.assertIn("C1f", issue_codes(check))
        self.assertEqual(check["coverage"]["checkers"]["C1"], "evaluated")

    def test_negated_first_person_statement_does_not_trigger(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1, start=0, end=500)
        vault.add_world_fact(
            fact_id="f_release",
            subject="放走纵火者的人",
            predicate="是",
            object="柳娘",
            prop_key="release",
            chapter_no=1,
            story_time=0,
        )
        vault.add_acquisition(
            holder_id="liu",
            ref_kind="world_fact",
            ref_id="f_release",
            chapter_no=1,
            source="lived",
            visible_props=["release"],
            story_time=0,
        )
        vault.add_assertion(
            chapter_no=1,
            speaker_id="liu",
            proposition="我没有放走任何人",
            props=["release"],
            intent="claim",
            story_time=400,
        )
        check = vault.check(1)
        self.assertNotIn("C1f", issue_codes(check))


class RegressionCli(unittest.TestCase):
    """CLI 冒烟：help/import-book/check/recall/export-report 实际可运行。"""

    def _run(self, args):
        """在当前进程里调 CLI（宿主沙箱禁止子进程管道，故不走 subprocess）。"""
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        from memory_vault import cli

        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(args)
            except SystemExit as exc:  # --help / 参数错误
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    def test_cli_smoke(self):
        if not SAMPLE_BOOK.is_dir():
            self.skipTest("样例书目录不存在")
        tmp = Path(self._create_tmp())
        db = tmp / "cli.db"

        code, stdout, stderr = self._run(["--help"])
        self.assertEqual(code, 0, stderr)
        for command in (
            "import-book",
            "project",
            "check",
            "recall",
            "rebuild",
            "diff",
            "export-report",
        ):
            self.assertIn(command, stdout)

        code, stdout, stderr = self._run(
            ["--db", str(db), "import-book", str(SAMPLE_BOOK), "--json"]
        )
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(len(payload), 3)

        code, stdout, stderr = self._run(
            ["--db", str(db), "check", "--chapter", "2", "--json"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["verdict"], "insufficient")

        code, stdout, stderr = self._run(
            [
                "--db",
                str(db),
                "recall",
                "--holder",
                "shen",
                "--ref",
                "event:e_fire",
                "--chapter",
                "1",
                "--json",
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])

        code, stdout, stderr = self._run(
            ["--db", str(db), "rebuild", "--json"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])

        diff_code, diff_stdout, diff_stderr = self._run(
            ["--db", str(db), "diff", "--chapter", "2", "--holder", "aqi", "--json"]
        )
        self.assertEqual(diff_code, 0, diff_stderr)
        diff_payload = json.loads(diff_stdout)
        self.assertTrue(diff_payload["ok"])
        self.assertEqual(diff_payload["holder_id"], "aqi")

        revised = tmp / "002-第二章-货郎.md"
        revised.write_text(
            (SAMPLE_BOOK / "002-第二章-货郎.md").read_text(encoding="utf-8")
            + "\n@note 修订冒烟\n",
            encoding="utf-8",
        )
        project_code, project_stdout, project_stderr = self._run(
            [
                "--db",
                str(db),
                "project",
                "--chapter",
                "2",
                "--file",
                str(revised),
                "--json",
            ]
        )
        self.assertEqual(project_code, 0, project_stderr)
        self.assertEqual(json.loads(project_stdout)["version"], 2)

        report_path = tmp / "report.md"
        code, stdout, stderr = self._run(
            ["--db", str(db), "export-report", str(report_path)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(report_path.exists())
        self.assertIn("角色记忆体检查报告", report_path.read_text(encoding="utf-8"))

    def _create_tmp(self) -> str:
        import uuid

        path = os.path.join(os.getcwd(), f".mv-test-{uuid.uuid4().hex[:12]}")
        os.makedirs(path)
        self.addCleanup(lambda: __import__("shutil").rmtree(path, ignore_errors=True))
        return path


class RegressionRecallBounded(unittest.TestCase):
    """recall 返回的是"此刻"的记忆，不能把后续章节的 revise/suppress 带进来。"""

    def test_recall_state_does_not_leak_later_chapters(self):
        vault = make_vault(self, cooldown_seconds=0)
        import_simple_chapter(vault, 1, start=100, end=200)
        _add_fire_event(vault, story_time=100)
        vault.add_acquisition(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            visible_props=["arson", "release"],
            story_time=100,
        )
        # 第 2 章才形成"纵火者是货郎"的信念，第 3 章才 suppress。
        import_simple_chapter(vault, 2, start=200, end=300)
        vault.revise_belief(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            belief="纵火者是货郎",
            chapter_no=2,
            story_time=250,
        )
        import_simple_chapter(vault, 3, start=300, end=400)
        vault.set_suppress(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            enabled=True,
            chapter_no=3,
            story_time=350,
        )

        first = vault.recall(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=1,
            story_time=150,
            idem_key="recall-ch1",
        )
        self.assertTrue(first["ok"])
        self.assertIsNone(first["state"]["belief"])
        self.assertEqual(first["state"]["status"], "ok")
        self.assertTrue(first["state"]["retrievable"])
        # 返回的是"包含本次 recall 之后"的状态，因此 reps=1。
        self.assertEqual(first["state"]["reps"], 1)

        third = vault.recall(
            holder_id="shen",
            ref_kind="event",
            ref_id="e_fire",
            rating="good",
            chapter_no=3,
            story_time=360,
            idem_key="recall-ch3",
        )
        self.assertTrue(third["ok"])
        self.assertEqual(third["state"]["belief"], "纵火者是货郎")
        self.assertEqual(third["state"]["status"], "suppressed")
        self.assertFalse(third["state"]["retrievable"])


class RegressionRevisionAtomicity(unittest.TestCase):
    """修订删掉被后续章节引用的 acquire 时，必须整体回滚，不能留下半修订库。"""

    def test_revision_removing_dependency_rolls_back(self):
        vault = make_vault(self)
        import_simple_chapter(vault, 1)
        _add_fire_event(vault, story_time=100)
        vault.add_acquisition(
            holder_id="aqi",
            ref_kind="event",
            ref_id="e_fire",
            chapter_no=1,
            source="witnessed",
            visible_props=["arson"],
            story_time=100,
        )
        import_simple_chapter(vault, 2, start=200, end=300)
        vault.revise_belief(
            holder_id="aqi",
            ref_kind="event",
            ref_id="e_fire",
            belief="纵火者是货郎",
            chapter_no=2,
            story_time=250,
        )
        before = table_counts(vault)
        logs_before = vault.conn.execute(
            "SELECT COUNT(*) FROM command_log"
        ).fetchone()[0]

        plain_ch1 = chapter_text(1, body="修改后阿七没有获知任何东西。", start=100, end=200)
        with self.assertRaises(VaultError) as caught:
            vault.import_chapter(1, plain_ch1, actor="tester", reason="test-atomicity")
        self.assertEqual(caught.exception.code, "REPLAY_INVALID")

        self.assertEqual(table_counts(vault), before)
        self.assertEqual(
            vault.conn.execute("SELECT COUNT(*) FROM command_log").fetchone()[0],
            logs_before,
        )
        self.assertEqual(
            vault.conn.execute("SELECT COUNT(*) FROM acquisition WHERE chapter_no=1").fetchone()[0],
            1,
        )
        self.assertEqual(
            vault.conn.execute("SELECT version FROM chapter WHERE chapter_no=1").fetchone()[0],
            1,
        )

        # 同一 idem_key 重试不会返回"缓存成功"，而是再次原子失败。
        with self.assertRaises(VaultError) as again:
            vault.import_chapter(1, plain_ch1, actor="tester", reason="test-atomicity")
        self.assertEqual(again.exception.code, "REPLAY_INVALID")

        # 先修订掉第 2 章对 e_fire 的依赖，再修订第 1 章即可成功。
        vault.import_chapter(
            2,
            chapter_text(2, body="阿七不再提起那件事。", start=200, end=300),
            actor="tester",
            reason="test-atomicity-recover",
        )
        result = vault.import_chapter(
            1, plain_ch1, actor="tester", reason="test-atomicity-retry"
        )
        self.assertEqual(result["version"], 2)


if __name__ == "__main__":
    unittest.main()

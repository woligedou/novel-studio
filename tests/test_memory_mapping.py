"""真实三章样例的记忆适配回归测试。

这些断言直接依据 vendor Vault 的 schema/视图返回：
- world_fact 是 subject/predicate/object/prop_key 三元组，没有 content/props；
- assertion 用 speaker_id，acquisition 用 ref_kind/ref_id/source，promise 用 promisor_id。
"""

from __future__ import annotations

import unittest

from tests.helpers import DemoTestCase


class RealSampleFactMappingTests(DemoTestCase):
    def god(self, chapter: int) -> dict:
        return self.service.memory_view(self.pid, chapter=chapter, holder="god")

    def test_f_arson_and_f_letter_are_readable_and_keep_prop_keys(self) -> None:
        memory = self.god(1)
        by_id = {fact["id"]: fact for fact in memory["facts"]}

        arson = by_id["f_arson"]
        self.assertEqual(arson["content"], "纵火者是柳青")
        self.assertEqual(arson["props"], ["arson"])
        self.assertEqual(arson["prop_key"], "arson")
        self.assertEqual(arson["subject"], "纵火者")
        self.assertEqual(arson["predicate"], "是")
        self.assertEqual(arson["object"], "柳青")

        letter = by_id["f_letter"]
        self.assertEqual(letter["content"], "那封书信藏在灶台下")
        self.assertEqual(letter["props"], ["letter"])
        self.assertEqual(letter["prop_key"], "letter")
        self.assertEqual(letter["subject"], "那封书信")
        self.assertEqual(letter["predicate"], "藏在")
        self.assertEqual(letter["object"], "灶台下")

        # 每一条真实世界事实都必须可读且保留命题键，不能再出现空 content/props。
        self.assertTrue(memory["facts"])
        for fact in memory["facts"]:
            self.assertTrue(fact["content"], fact)
            self.assertTrue(fact["props"], fact)
            self.assertEqual(
                fact["content"],
                f"{fact['subject']}{fact['predicate']}{fact['object']}",
                fact,
            )

    def test_god_units_use_speaker_and_acquisition_path_fields(self) -> None:
        memory = self.god(1)
        units = memory["units"]

        assertions = [unit for unit in units if unit["kind"] == "assertion"]
        self.assertTrue(assertions)
        self.assertTrue(any(unit["holder"] == "shen" for unit in assertions))
        self.assertTrue(any(unit["holder"] == "liu" for unit in assertions))
        for unit in assertions:
            if unit["channel"] == "narration":
                # schema 明确 speaker_id 可为 NULL（无归属/叙述者）。
                self.assertIsNone(unit["holder"])
            else:
                self.assertTrue(unit["holder"], unit)
            self.assertTrue(unit["summary"], unit)
            self.assertIn("intent", unit)

        acquisitions = [unit for unit in units if unit["kind"] == "acquisition"]
        self.assertTrue(acquisitions)
        for unit in acquisitions:
            self.assertTrue(unit["holder"], unit)
            self.assertRegex(unit["summary"], r"^(event|world_fact):")
            self.assertTrue(unit["source"], unit)
            self.assertIn(unit["scope"], {"full", "partial", "identity_only"})

        promises = [unit for unit in units if unit["kind"] == "promise"]
        self.assertTrue(promises)
        for unit in promises:
            self.assertTrue(unit["holder"], unit)  # promisor_id
            self.assertTrue(unit["summary"], unit)

    def test_facts_remain_time_truncated_across_the_three_sample_chapters(self) -> None:
        first = self.god(1)
        third = self.god(3)
        first_ids = {fact["id"] for fact in first["facts"]}
        third_ids = {fact["id"] for fact in third["facts"]}
        self.assertIn("f_arson", first_ids)
        self.assertIn("f_letter", first_ids)
        self.assertTrue(first_ids <= third_ids)
        self.assertTrue(all(int(fact["chapter"]) <= 1 for fact in first["facts"]))

    def test_character_view_stays_isolated_from_author_facts(self) -> None:
        memory = self.service.memory_view(self.pid, chapter=1, holder="shen")
        self.assertEqual(memory["facts"], [])
        self.assertEqual(memory["events"], [])
        self.assertTrue(memory["units"])
        for unit in memory["units"]:
            self.assertNotIn("subject", unit)
            self.assertNotIn("prop_key", unit)
            self.assertIn("acquired_at_story_time", unit)


if __name__ == "__main__":
    unittest.main()

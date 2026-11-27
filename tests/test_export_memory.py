from __future__ import annotations

import unittest

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError


class ExportTests(DemoTestCase):
    def test_export_contains_only_committed_chapters_in_order(self) -> None:
        chapter = self.fresh_chapter(2)
        self.service.save_chapter(
            self.pid,
            chapter["id"],
            {
                "expected_revision": chapter["revision"],
                "title": "草稿标题",
                "content": "这是一段尚未签收的草稿内容XYZ。",
            },
        )
        text, title = self.service.export_markdown(self.pid)
        self.assertEqual(title, self.project["title"])
        self.assertIn(f"# {title}", text)
        self.assertIn("仅包含已签收正文", text)
        self.assertIn("雾灯镇", text)
        self.assertIn("货郎", text)
        self.assertIn("雾散", text)
        self.assertNotIn("未签收的草稿内容XYZ", text)
        self.assertNotIn("草稿标题", text)
        # 按章节号排序
        positions = [text.index(f"## 第{number}章") for number in (1, 2, 3)]
        self.assertEqual(positions, sorted(positions))

    def test_export_empty_project(self) -> None:
        project = self.service.create_project({"title": "空书"})
        text, title = self.service.export_markdown(project["id"])
        self.assertEqual(title, "空书")
        self.assertIn("尚无已签收章节", text)


class ReportTests(DemoTestCase):
    def test_report_lists_latest_checks_and_marks_info_as_not_error(self) -> None:
        check = self.check(1)
        self.check(2)
        text, title = self.service.report_markdown(self.pid)
        self.assertEqual(title, self.project["title"])
        self.assertIn("检查报告", text)
        self.assertIn("info 只是提示，不是错误", text)
        self.assertIn("## 第1章", text)
        self.assertIn(check["verdict"], text)
        self.assertIn("## 第2章", text)
        self.assertIn("不是 clean", text)

    def test_report_without_checks(self) -> None:
        project = self.service.create_project({"title": "无检查"})
        text, _ = self.service.report_markdown(project["id"])
        self.assertIn("尚无检查记录", text)


class MemoryTests(DemoTestCase):
    def test_configured_character_without_legacy_profile_is_empty_not_missing(self) -> None:
        configured = self.service.get_project(self.pid)['project']['characters']
        self.service.update_project(self.pid, {'characters': configured + [
            {'id': 'new-character', 'name': '新角色', 'description': '尚无规则库认知记录。'}]})
        before = self.service.get_project(self.pid)['project']
        result = self.service.memory_view(self.pid, chapter=1, holder='new-character')
        self.assertTrue(result['empty'])
        self.assertEqual(result['holder'], 'new-character')
        self.assertEqual(result['chapter'], 1)
        self.assertEqual(result['empty_reason'], 'no_character_records')
        self.assertEqual((result['facts'], result['events'], result['units']), ([], [], []))
        self.assertEqual(self.service.get_project(self.pid)['project'], before)
        with self.assertRaises(ApiError) as caught:
            self.service.memory_view(self.pid, chapter=999, holder='new-character')
        self.assertEqual(caught.exception.code, 'CHAPTER_NOT_COMMITTED')

    def test_signed_unannotated_prose_with_configured_character_returns_empty(self) -> None:
        work = self.service.create_project({'title': '普通正文无角色标注', 'characters': [
            {'id': 'configured-only', 'name': '林生', 'description': '谨慎的旅人。'}]})
        chapter = self.service.create_chapter(work['id'], {})
        chapter = self.service.save_chapter(work['id'], chapter['id'], {
            'expected_revision': 0, 'content': '林生站在雨中。'})
        check = self.service.check_chapter(work['id'], chapter['id'], {'expected_revision': chapter['revision']})
        self.service.commit_chapter(work['id'], chapter['id'], {
            'expected_revision': chapter['revision'], 'check_id': check['id'], 'idempotency_key': check['id'],
            'acknowledge_insufficient': True, 'acknowledgement_reason': '隔离回归允许无结构化标注。'})
        result = self.service.memory_view(work['id'], chapter=None, holder='configured-only')
        self.assertEqual(result['chapter'], 1)
        self.assertTrue(result['empty'])
        self.assertEqual(result['empty_reason'], 'no_character_records')
        self.assertEqual(result['units'], [])
        with self.assertRaises(ApiError) as caught:
            self.service.memory_view(work['id'], chapter=1, holder='not-this-project')
        self.assertEqual(caught.exception.code, 'MEMORY_HOLDER_NOT_FOUND')

    def test_god_view_defaults_to_last_committed_chapter(self) -> None:
        memory = self.service.memory_view(self.pid, chapter=None, holder="god")
        self.assertEqual(memory["chapter"], 3)
        self.assertEqual(memory["holder"], "god")
        self.assertEqual(memory["world_revision"], 3)
        self.assertFalse(memory["empty"])
        self.assertTrue(memory["facts"])
        self.assertTrue(memory["events"])
        self.assertTrue(memory["units"])
        self.assertIn("shen", {item["id"] for item in memory["characters"]})
        self.assertIn("extra", memory)

    def test_god_view_at_earlier_chapter_is_time_truncated(self) -> None:
        first = self.service.memory_view(self.pid, chapter=1, holder="god")
        third = self.service.memory_view(self.pid, chapter=3, holder="god")
        self.assertEqual(first["chapter"], 1)
        self.assertTrue(all(int(item.get("chapter", 0)) <= 1 for item in first["facts"]))
        self.assertGreaterEqual(len(third["facts"]), len(first["facts"]))

    def test_character_view_does_not_expose_author_facts_and_events(self) -> None:
        memory = self.service.memory_view(self.pid, chapter=1, holder="shen")
        self.assertEqual(memory["holder"], "shen")
        self.assertEqual(memory["facts"], [])
        self.assertEqual(memory["events"], [])
        self.assertTrue(memory["units"])
        self.assertTrue(memory["coverage"])
        for unit in memory["units"]:
            self.assertIn("ref", unit)
            self.assertIn("belief", unit)
            self.assertIn("visible_props", unit)
            self.assertIn("status", unit)
            self.assertIn("retrievable", unit)
        self.assertIn("summary", memory["extra"])

    def test_unknown_holder_is_not_found(self) -> None:
        with self.assertRaises(ApiError) as caught:
            self.service.memory_view(self.pid, chapter=1, holder="nobody")
        self.assertEqual(caught.exception.code, "MEMORY_HOLDER_NOT_FOUND")
        self.assertEqual(caught.exception.status, 404)

    def test_memory_for_uncommitted_chapter(self) -> None:
        chapter = self.service.create_chapter(self.pid, {"title": "第四章"})
        with self.assertRaises(ApiError) as caught:
            self.service.memory_view(self.pid, chapter=chapter["number"], holder="god")
        self.assertEqual(caught.exception.code, "CHAPTER_NOT_COMMITTED")
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.details["chapter"], chapter["number"])

    def test_chapter_zero_and_empty_library_return_empty_payload(self) -> None:
        zero = self.service.memory_view(self.pid, chapter=0, holder="god")
        self.assertTrue(zero["empty"])
        self.assertEqual(zero["chapter"], 0)
        self.assertEqual(zero["facts"], [])

        empty_project = self.service.create_project({"title": "空库"})
        empty = self.service.memory_view(empty_project["id"], chapter=None, holder="god")
        self.assertTrue(empty["empty"])
        self.assertEqual(empty["chapter"], 0)
        self.assertEqual(empty["characters"], [])

    def test_memory_reflects_committed_revision(self) -> None:
        chapter = self.fresh_chapter(1)
        self.service.save_chapter(
            self.pid,
            chapter["id"],
            {"expected_revision": chapter["revision"], "content": "改签后的第一章正文。"},
        )
        check = self.check(1)
        self.service.commit_chapter(
            self.pid, chapter["id"], self.commit_payload(1, check, "key-memory")
        )
        after = self.service.get_project(self.pid)["project"]
        self.assertEqual(after["world_revision"], 4)
        memory = self.service.memory_view(self.pid, chapter=1, holder="god")
        self.assertEqual(memory["world_revision"], 4)
        # 早章改签后，后续已签收章仍可查看，但会被标记复查。
        chapters = {item["number"]: item for item in self.chapters()}
        self.assertTrue(chapters[2]["needs_review"])
        self.assertFalse(memory["empty"])


if __name__ == "__main__":
    unittest.main()

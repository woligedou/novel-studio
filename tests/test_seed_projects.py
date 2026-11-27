from __future__ import annotations

import unittest

from tests.helpers import DemoTestCase
from novel_studio import seed


class SeedTests(DemoTestCase):
    seed_demo = False

    def test_empty_library_gets_marked_demo_project(self) -> None:
        self.assertFalse(self.data_dir.joinpath("memory").exists())
        self.assertTrue(seed.seed_if_empty(self.service.db, self.data_dir))
        bootstrap = self.service.bootstrap()
        self.assertEqual(len(bootstrap["projects"]), 1)
        project = bootstrap["projects"][0]
        self.assertEqual(bootstrap["active_project_id"], project["id"])
        self.assertTrue(project["is_demo"])
        self.assertIn("演示", project["title"])
        self.assertEqual(project["world_revision"], 3)
        # 演示人物来自样例会标注；id/name 必须是干净字段，而不是 "id=shen" 这类原始键值对。
        characters = project["characters"]
        self.assertEqual([item["id"] for item in characters], ["shen", "liu", "aqi", "liuqing", "huolang"])
        self.assertEqual([item["name"] for item in characters], ["沈砚", "柳娘", "阿七", "柳青", "货郎"])
        self.assertTrue(all("=" not in item["id"] and "=" not in item["name"] for item in characters))
        self.assertIn("沈捕头", characters[0]["description"])

        data = self.service.get_project(project["id"])
        chapters = data["chapters"]
        self.assertEqual([item["number"] for item in chapters], [1, 2, 3])
        for chapter in chapters:
            self.assertEqual(chapter["status"], "committed")
            self.assertEqual(chapter["committed_revision"], 0)
            self.assertTrue(chapter["content"])
            self.assertTrue(chapter["annotations"])
            self.assertFalse(chapter["needs_review"])
        # 演示正文来自 samples/book，而不是代码里的假文本。
        self.assertIn("雾灯镇", "".join(item["title"] for item in chapters))
        memory_dir = self.data_dir / "memory" / project["id"]
        self.assertTrue(any(memory_dir.glob("world-*.db")))

        memory = self.service.memory_view(project["id"], chapter=None, holder="god")
        self.assertEqual(memory["chapter"], 3)
        self.assertFalse(memory["empty"])
        self.assertTrue(memory["facts"])
        self.assertIn("shen", {item["id"] for item in memory["characters"]})

    def test_seed_is_idempotent(self) -> None:
        self.assertTrue(seed.seed_if_empty(self.service.db, self.data_dir))
        self.assertFalse(seed.seed_if_empty(self.service.db, self.data_dir))
        bootstrap = self.service.bootstrap()
        self.assertEqual(len(bootstrap["projects"]), 1)
        chapters = self.service.get_project(bootstrap["active_project_id"])["chapters"]
        self.assertEqual(len(chapters), 3)

    def test_existing_project_blocks_seed(self) -> None:
        project = self.service.create_project({"title": "作者自己的书"})
        self.assertFalse(seed.seed_if_empty(self.service.db, self.data_dir))
        self.assertEqual(self.service.bootstrap()["active_project_id"], project["id"])
        self.assertEqual(len(self.service.list_projects()["projects"]), 1)

    def test_seed_marker_prevents_reseeding_after_delete(self) -> None:
        self.assertTrue(seed.seed_if_empty(self.service.db, self.data_dir))
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM chapters")
            conn.execute("DELETE FROM chapter_versions")
            conn.execute("DELETE FROM projects")
        self.assertFalse(seed.seed_if_empty(self.service.db, self.data_dir))
        self.assertEqual(self.service.list_projects()["projects"], [])


class ProjectAndChapterTests(DemoTestCase):
    def test_create_project_defaults_and_activation(self) -> None:
        project = self.service.create_project(
            {"title": "  长夜  ", "genre": "科幻", "premise": "一座城"}
        )
        self.assertEqual(project["title"], "长夜")
        self.assertEqual(project["genre"], "科幻")
        self.assertEqual(project["world_revision"], 0)
        self.assertFalse(project["is_demo"])
        self.assertEqual(self.service.bootstrap()["active_project_id"], project["id"])
        listing = self.service.list_projects()
        self.assertEqual(len(listing["projects"]), 2)

    def test_create_project_requires_title(self) -> None:
        from novel_studio.errors import ApiError

        with self.assertRaises(ApiError) as caught:
            self.service.create_project({"title": "   "})
        self.assertEqual(caught.exception.status, 422)

    def test_update_project_bumps_world_revision_only_for_world_fields(self) -> None:
        project_id = self.service.create_project({"title": "书"})["id"]
        updated = self.service.update_project(project_id, {"title": "新书名"})
        self.assertEqual(updated["title"], "新书名")
        self.assertEqual(updated["world_revision"], 0)

        updated = self.service.update_project(project_id, {"world": "一个世界"})
        self.assertEqual(updated["world_revision"], 1)
        updated = self.service.update_project(
            project_id, {"characters": [{"id": "a", "name": "甲", "description": ""}]}
        )
        self.assertEqual(updated["world_revision"], 2)
        self.assertEqual(updated["characters"][0]["name"], "甲")

    def test_character_payload_is_normalized(self) -> None:
        project_id = self.service.create_project({"title": "书"})["id"]
        updated = self.service.update_project(
            project_id,
            {
                "characters": [
                    {"id": "a", "name": "甲", "description": "主角"},
                    {"id": "b", "name": "乙", "description": ""},
                ]
            },
        )
        self.assertEqual([item["id"] for item in updated["characters"]], ["a", "b"])

    def test_create_chapter_numbers_increment(self) -> None:
        project_id = self.service.create_project({"title": "书"})["id"]
        first = self.service.create_chapter(project_id, {})
        second = self.service.create_chapter(project_id, {"title": "开端", "plan": "计划"})
        self.assertEqual(first["number"], 1)
        self.assertEqual(first["title"], "第1章")
        self.assertEqual(second["number"], 2)
        self.assertEqual(second["title"], "开端")
        self.assertEqual(second["status"], "draft")
        self.assertEqual(second["revision"], 0)

    def test_chapter_belongs_to_project(self) -> None:
        from novel_studio.errors import ApiError

        other = self.service.create_project({"title": "另一本"})["id"]
        chapter = self.chapter(1)
        with self.assertRaises(ApiError) as caught:
            self.service.get_chapter(other, chapter["id"])
        self.assertEqual(caught.exception.code, "CHAPTER_NOT_FOUND")
        self.assertEqual(caught.exception.status, 404)

    def test_save_chapter_revision_conflict(self) -> None:
        from novel_studio.errors import ApiError

        chapter = self.fresh_chapter(1)
        saved = self.service.save_chapter(
            self.pid, chapter["id"], {"expected_revision": chapter["revision"], "content": "新正文"}
        )
        self.assertEqual(saved["revision"], chapter["revision"] + 1)
        self.assertEqual(saved["content"], "新正文")
        self.assertEqual(saved["status"], "draft")
        # 已签收版本仍然可追溯；当前草稿与正式正文区分开。
        self.assertEqual(saved["committed_revision"], 0)

        with self.assertRaises(ApiError) as caught:
            self.service.save_chapter(
                self.pid, chapter["id"], {"expected_revision": chapter["revision"], "content": "x"}
            )
        self.assertEqual(caught.exception.code, "STALE_REVISION")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.details["actual_revision"], saved["revision"])

    def test_get_chapter_returns_latest_check_for_current_revision(self) -> None:
        chapter = self.fresh_chapter(1)
        data = self.service.get_chapter(self.pid, chapter["id"])
        self.assertIsNone(data["check"])
        check = self.check(1)
        data = self.service.get_chapter(self.pid, chapter["id"])
        self.assertEqual(data["check"]["id"], check["id"])

    def test_save_complete_extraction_requires_confirmation(self) -> None:
        from novel_studio.errors import ApiError

        chapter = self.service.create_chapter(self.pid, {"title": "新章"})
        with self.assertRaises(ApiError) as caught:
            self.service.save_chapter(
                self.pid,
                chapter["id"],
                {"expected_revision": chapter["revision"], "extraction": "complete"},
            )
        self.assertEqual(caught.exception.code, "EXTRACTION_CONFIRMATION_REQUIRED")
        saved = self.service.save_chapter(
            self.pid,
            chapter["id"],
            {
                "expected_revision": chapter["revision"],
                "extraction": "complete",
                "extraction_confirmed": True,
            },
        )
        self.assertEqual(saved["extraction"], "complete")
        self.assertTrue(saved["extraction_confirmed"])


if __name__ == "__main__":
    unittest.main()

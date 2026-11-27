"""记忆全流程缺口回归：仅使用隔离作品和受控上游。"""
from unittest import mock
import time

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import agent_memory, creation_contract, long_memory, prompts, steward


class MemoryLifecycleTests(DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.pid = self.service.create_project({'title': '记忆生命周期', 'world': '城门入夜关闭。',
            'characters': [{'id': 'lin', 'name': '林生', 'description': '林生不知道密信。'}]})['id']

    def signed(self, text='雨落在门外。'):
        chapter = self.service.create_chapter(self.pid, {})
        chapter = self.service.save_chapter(self.pid, chapter['id'], {'expected_revision': 0, 'content': text})
        self.sign(chapter)
        return self.service.get_chapter(self.pid, chapter['id'])['chapter']

    def sign(self, chapter):
        check = self.service.check_chapter(self.pid, chapter['id'], {'expected_revision': chapter['revision']})
        return self.service.commit_chapter(self.pid, chapter['id'], {
            'expected_revision': chapter['revision'], 'check_id': check['id'],
            'idempotency_key': check['id'], 'acknowledge_insufficient': True,
            'acknowledgement_reason': '隔离回归，确认规则覆盖限制。'})

    def test_rechecking_unchanged_later_chapter_clears_review_without_new_version(self):
        first, second = self.signed(), self.signed()
        changed = self.service.save_chapter(self.pid, first['id'], {
            'expected_revision': first['revision'], 'content': '雨已经停了。'})
        self.sign(changed)
        self.assertTrue(self.service.get_chapter(self.pid, second['id'])['chapter']['needs_review'])
        result = self.sign(second)
        self.assertFalse(result['chapter']['needs_review'])
        self.assertEqual(result['chapter']['revision'], second['revision'])
        with self.service.db.read() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM chapter_versions WHERE chapter_id=?',
                                         (second['id'],)).fetchone()[0], 1)

    def test_pending_review_memory_is_invalid_and_cannot_generate_fresh_candidate(self):
        chapter = self.signed()
        with self.service.db.tx() as conn:
            _, _, number, digest = steward.source(conn, self.pid, 'chapter', chapter['id'])
            conn.execute('INSERT INTO v2_memory_baselines(id,project_id,chapter_id,chapter_number,kind,source_hash,entries,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                ('review-memory', self.pid, chapter['id'], number, 'chapter', digest,
                 canonical_json([{'kind': 'fact', 'holder': 'author', 'state': 'known', 'text': '旧解读',
                                  'source': 'content', 'evidence': '雨落在门外。'}]), 'old-job', '2026-11-17'))
            conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?', (chapter['id'],))
        with self.service.db.read() as conn:
            self.assertFalse(steward.active_memories(conn, self.pid)[0]['valid'])
            self.assertNotIn('旧解读', steward.memory_context(conn, self.pid, 2))
            with self.assertRaises(ApiError):
                steward.source(conn, self.pid, 'chapter', chapter['id'])

    def test_output_triggered_rule_can_be_discovered_after_failed_audit(self):
        rule = self.service.v2.save_memory_rule(self.pid, {'title': '密信规则', 'content': '密信不可复制。',
            'triggers': ['密信']})['entries'][0]
        session = agent_memory.MemorySession(self.service.db, self.pid, 'trigger', 'scene', task_text='路过城门')
        self.assertEqual(session.execute('memory.rules', {})['items'], [])
        self.assertIn('rule:' + rule['id'], session.missing('他拿出密信。'))
        catalog = session.execute('memory.rules', {})
        self.assertIn(rule['id'], catalog['required_ids'])
        session.execute('memory.read', {'ids': [rule['id']]})
        self.assertNotIn('rule:' + rule['id'], session.missing('他拿出密信。'))

    def test_rewritten_first_chapter_hides_pending_prose_from_every_history_consumer(self):
        first = self.signed('城门已经关闭。')
        second = self.signed('过期线索独有标记。')
        cached = agent_memory.MemorySession(self.service.db, self.pid, 'cached-prose', 'voice', chapter_number=3)
        self.assertEqual(cached.execute('memory.search', {'scope':'history','query':'过期线索独有标记'})['total'],1)
        long_memory.rebuild(self.service.db, self.pid)
        old_document = long_memory.search(self.service.db, self.pid, query='过期线索独有标记')['items'][0]['id']
        changed = self.service.save_chapter(self.pid, first['id'], {
            'expected_revision': first['revision'], 'content': '城门已经打开。'})
        self.sign(changed)
        with self.assertRaises(ApiError) as error:
            cached.execute('memory.search', {'scope':'history','query':'过期线索独有标记'})
        self.assertEqual(error.exception.code,'MEMORY_CHANGED')
        self.assertTrue(self.service.get_chapter(self.pid, second['id'])['chapter']['needs_review'])
        session = agent_memory.MemorySession(self.service.db, self.pid, 'pending-prose', 'voice', chapter_number=3)
        self.assertEqual(session.execute('memory.search', {'scope': 'history', 'query': '过期线索独有标记'})['total'], 0)
        denied = session.execute('memory.read', {'ids': [f"chapter:{second['id']}:{second['revision']}"]})
        self.assertEqual(denied['error']['code'], 'MEMORY_TOOL_ARGUMENT_ERROR')
        self.assertNotIn('items', denied)
        self.assertEqual(session.execute('memory.search', {'scope': 'history', 'query': '城门已经打开'})['total'], 1)
        with self.service.db.read() as conn:
            records = session.records(conn)
            self.assertEqual([r['source'] for r in records if r['kind'] == 'chapter'], [first['id']])
            context = prompts._committed_context(conn, {'id': self.pid}, {'number': 3})
            self.assertIn('城门已经打开', context)
            self.assertNotIn('过期线索独有标记', context)
        with self.assertRaises(ApiError):
            long_memory.read(self.service.db, self.pid, old_document)
        for rebuild in (False, True):
            if rebuild:
                long_memory.rebuild(self.service.db, self.pid)
            self.assertEqual(long_memory.search(self.service.db, self.pid, query='过期线索独有标记')['total'], 0)
        self.sign(second)
        restored = agent_memory.MemorySession(self.service.db, self.pid, 'reviewed-prose', 'voice', chapter_number=3)
        self.assertEqual(restored.execute('memory.search', {'scope': 'history', 'query': '过期线索独有标记'})['total'], 1)
        long_memory.rebuild(self.service.db, self.pid)
        self.assertEqual(long_memory.search(self.service.db, self.pid, query='过期线索独有标记')['total'], 1)

    def test_missing_baseline_at_review_break_cannot_validate_a_later_memory(self):
        first, second, third = self.signed(), self.signed('断点正文。'), self.signed('后续独有正文。')
        with self.service.db.tx() as conn:
            _, _, number, digest = steward.source(conn, self.pid, 'chapter', third['id'])
            conn.execute('INSERT INTO v2_memory_baselines(id,project_id,chapter_id,chapter_number,kind,source_hash,entries,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                ('after-gap', self.pid, third['id'], number, 'chapter', digest,
                 canonical_json([{'kind': 'fact', 'holder': 'author', 'state': 'known', 'text': '后续确认事实',
                                  'source': 'content', 'evidence': '后续独有正文。'}]), 'old-job', '2026-11-17'))
            conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?', (second['id'],))
        with self.service.db.read() as conn:
            self.assertFalse(steward.active_memories(conn, self.pid)[0]['valid'])
            with self.assertRaises(ApiError) as error:
                steward.source(conn, self.pid, 'chapter', third['id'])
            self.assertEqual(error.exception.code, 'STALE_MEMORY_SOURCE')
            self.assertNotIn('后续独有正文', prompts._committed_context(conn, {'id': self.pid}, {'number': 4}))
        session = agent_memory.MemorySession(self.service.db, self.pid, 'gap', 'voice', chapter_number=4)
        self.assertEqual(session.execute('memory.search', {'scope': 'history', 'query': '后续'})['total'], 0)
        long_memory.rebuild(self.service.db, self.pid)
        self.assertEqual(long_memory.search(self.service.db, self.pid, query='后续')['total'], 0)

    def test_uncommitted_edit_keeps_signed_source_and_exclusive_chapter_boundary(self):
        first = self.signed('签收证据独有标记。')
        self.service.save_chapter(self.pid, first['id'], {
            'expected_revision': first['revision'], 'content': '尚未签收的新草稿。'})
        with self.service.db.read() as conn:
            _, values, _, _ = steward.source(conn, self.pid, 'chapter', first['id'])
            self.assertEqual(values['content'], '签收证据独有标记。')
            self.assertIn('签收证据独有标记', prompts._committed_context(conn, {'id': self.pid}, {'number': 2}))
            self.assertNotIn('签收证据独有标记', prompts._committed_context(conn, {'id': self.pid}, {'number': 1}))

    def test_adoption_signing_rewrite_rebuild_and_restart_lifecycle(self):
        provider = self.service.v2.create_provider({'name': '闭环受控上游', 'mode': 'remote',
            'protocol': 'openai-chat', 'base_url': 'http://127.0.0.1:1', 'api_key': 'isolated-key'})['provider']
        self.service.v2.put_routes({'routes': {'steward': {'provider_id': provider['id'], 'model': 'controlled'}}})

        def extract(entry, chapter=None):
            from tests.helpers import classified_entry
            entry = classified_entry(entry, 'chapter' if chapter else 'initial')
            with mock.patch('novel_studio.v2.upstream.chat_completion',
                            return_value={'content': canonical_json({'entries': [entry]})}):
                jid = self.service.v2.steward.start({'kind': 'chapter' if chapter else 'initial',
                    'project_id': self.pid, 'chapter_id': chapter['id'] if chapter else None})['job']['id']
                for _ in range(300):
                    job = next(j for j in self.service.v2.steward.state(self.pid)['jobs'] if j['id'] == jid)
                    if job['status'] != 'running':
                        break
                    time.sleep(.01)
            self.assertEqual(job['status'], 'completed', job)
            return job

        def adopt(job):
            return self.service.v2.steward.adopt(job['id'], {'confirm': True, 'entries': job['result']['entries']})

        def cognition(number):
            session = agent_memory.MemorySession(self.service.db, self.pid, 'lifecycle', 'voice', chapter_number=number)
            with self.service.db.read() as conn:
                return canonical_json([r for r in session.records(conn) if r['kind'] == 'knowledge'])

        initial = extract({'kind': 'knowledge', 'holder': 'lin', 'state': 'unknown',
            'text': '林生不知密信内容。', 'source': 'characters', 'evidence': '林生不知道密信。'})
        self.assertNotIn('林生不知密信内容。', cognition(1))
        adopt(initial)
        self.assertIn('林生不知密信内容。', cognition(1))
        first = self.signed('林生读信，得知城门在子时开启。')
        learned = extract({'kind': 'knowledge', 'holder': 'lin', 'state': 'known',
            'text': '林生知道子时开门。', 'source': 'content', 'evidence': '得知城门在子时开启'}, first)
        self.assertNotIn('林生知道子时开门。', cognition(2))
        adopt(learned)
        self.assertNotIn('林生知道子时开门。', cognition(1))
        self.assertIn('林生知道子时开门。', cognition(2))
        second = self.signed('林生把信藏进袖中。')
        later = extract({'kind': 'knowledge', 'holder': 'lin', 'state': 'known',
            'text': '林生将信藏在袖中。', 'source': 'content', 'evidence': '林生把信藏进袖中'}, second)
        adopt(later)
        changed = self.service.save_chapter(self.pid, first['id'], {
            'expected_revision': first['revision'], 'content': '林生读信，得知城门在午时开启。'})
        self.sign(changed)
        self.assertNotIn('林生知道子时开门。', cognition(3))
        self.assertNotIn('林生将信藏在袖中。', cognition(3))
        with self.assertRaises(ApiError):
            self.service.v2.steward.start({'kind': 'chapter', 'project_id': self.pid, 'chapter_id': second['id']})
        revised = extract({'kind': 'knowledge', 'holder': 'lin', 'state': 'known',
            'text': '林生知道午时开门。', 'source': 'content', 'evidence': '得知城门在午时开启'}, changed)
        adopt(revised)
        self.sign(second)
        rebuilt = extract(later['result']['entries'][0], second)
        adopt(rebuilt)
        from novel_studio.service import Service
        self.service.close()
        self.service = Service(self.data_dir)
        text = cognition(3)
        self.assertIn('林生知道午时开门。', text)
        self.assertIn('林生将信藏在袖中。', text)
        self.assertNotIn('林生知道子时开门。', text)
        with self.service.db.read() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v2_memory_baselines WHERE project_id=?',
                                          (self.pid,)).fetchone()[0], 5)

    def test_direction_tool_exposes_only_authors_selected_option(self):
        provider = self.service.v2.create_provider({'name': '受控', 'mode': 'remote', 'protocol': 'openai-chat',
            'base_url': 'http://127.0.0.1:1', 'api_key': 'isolated-key'})['provider']
        self.service.v2.put_routes({'routes': {'chief': {'provider_id': provider['id'], 'model': 'controlled'}}})
        options = creation_contract.demo('direction')
        options['options'].append({**options['options'][0], 'key': 'D2', 'title': '未选秘密路线', 'ending': '未选结局'})
        with mock.patch('novel_studio.v2.upstream.chat_completion', return_value={'content': canonical_json(options)}):
            jid = self.service.v2.creation.start(self.pid, {'kind': 'direction'})['job']['id']
            import time
            for _ in range(200):
                job = self.service.v2.creation.state(self.pid)['jobs'][0]
                if job['status'] != 'running':
                    break
                time.sleep(.01)
        self.assertEqual(job['status'], 'completed', job)
        rid = job['result']['revision_id']
        self.service.v2.creation.decision(self.pid, rid, {'decision': 'approve', 'option_key': 'D1'})
        session = agent_memory.MemorySession(self.service.db, self.pid, 'selected', 'chief', input_ids=[rid])
        value = session.execute('memory.read', {'ids': [rid]})['items'][0]['content']
        self.assertNotIn('未选秘密路线', value)
        self.assertNotIn('未选结局', value)
        self.assertIn('D1', value)


class LegacyMemoryBridgeTests(DemoTestCase):
    def test_pending_review_stops_legacy_cognition_at_valid_prefix(self):
        with self.service.db.tx() as conn:
            conn.execute('UPDATE chapters SET needs_review=1 WHERE project_id=? AND number=2', (self.pid,))
        session = agent_memory.MemorySession(self.service.db, self.pid, 'pending', 'voice', chapter_number=4)
        with self.service.db.read() as conn:
            records = [r for r in session.records(conn) if r['id'].startswith('vault:')]
        self.assertTrue(records)
        self.assertTrue(all(r['chapter_number'] == 1 for r in records))
        self.assertNotIn('e_trial', canonical_json(records))
        self.assertNotIn('纵火者是货郎', canonical_json(records))

    def test_character_tools_include_signed_vault_cognition_without_future_events(self):
        session = agent_memory.MemorySession(self.service.db, self.pid, 'legacy', 'voice', chapter_number=2)
        items = []
        offset = 0
        while True:
            page = session.execute('memory.character_state', {'holder': 'shen', 'offset': offset})
            items.extend(page['items'])
            offset = page['next_offset']
            if offset is None:
                break
        legacy = [item for item in items if item['id'].startswith('vault:')]
        self.assertTrue(legacy, '旧签收规则记忆没有进入代理工具')
        text = canonical_json(legacy)
        self.assertIn('f_arson', text)
        self.assertIn('f_letter', text)
        self.assertIn('frozen', text)
        self.assertNotIn('纵火者是货郎', text)
        self.assertNotIn('e_trial', text)
        self.assertTrue(all(item['holder'] == 'shen' for item in legacy))

    def test_legacy_read_is_readonly_and_reader_never_gets_vault_records(self):
        session = agent_memory.MemorySession(self.service.db, self.pid, 'readonly', 'voice', chapter_number=2)
        from novel_studio import memory
        from pathlib import Path
        import hashlib
        with self.service.db.read() as conn:
            path = memory.resolve(self.data_dir, conn.execute('SELECT memory_path FROM projects WHERE id=?', (self.pid,)).fetchone()[0])
        before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        session.execute('memory.character_state', {})
        self.assertEqual(before, hashlib.sha256(Path(path).read_bytes()).hexdigest())
        reader = agent_memory.MemorySession(self.service.db, self.pid, 'reader', 'reader', public_records=[])
        with reader.db.read() as conn:
            self.assertEqual(reader.records(conn), [])

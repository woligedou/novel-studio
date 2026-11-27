"""长篇索引的来源、确认、隔离和重建；仅使用隔离数据库。"""
import time
from unittest import mock

from tests.helpers import DemoTestCase, HttpTestCase, classified_entry
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import long_memory, steward


class MemoryFixtures:
    def make_project(self):
        self.pid = self.service.create_project({'title': '长篇记忆隔离测试', 'world': '东门夜间关闭。',
            'characters': [{'id': 'lin', 'name': '林生', 'description': '不知道暗道。'},
                           {'id': 'bai', 'name': '白舟', 'description': '守门人。'}]})['id']

    def sign(self, chapter):
        check = self.service.check_chapter(self.pid, chapter['id'], {'expected_revision': chapter['revision']})
        self.service.commit_chapter(self.pid, chapter['id'], {'expected_revision': chapter['revision'],
            'check_id': check['id'], 'idempotency_key': check['id'], 'acknowledge_insufficient': True,
            'acknowledgement_reason': '隔离测试，接受规则覆盖限制。'})

    def signed(self, text='林生看见铜钥匙。'):
        c = self.service.create_chapter(self.pid, {})
        c = self.service.save_chapter(self.pid, c['id'], {'expected_revision': 0, 'content': text})
        self.sign(c)
        return self.service.get_chapter(self.pid, c['id'])['chapter']

    def baseline(self, c, entries):
        # 边界用例的已确认快照夹具；真正的候选确认链另有端到端用例。
        from novel_studio.util import new_id, utc_now
        with self.service.db.tx() as conn:
            _, _, number, digest = steward.source(conn, self.pid, 'chapter', c['id'])
            conn.execute('INSERT INTO v2_memory_baselines '
                '(id,project_id,chapter_id,chapter_number,kind,source_hash,entries,job_id,created_at) '
                'VALUES(?,?,?,?,?,?,?,?,?)', (new_id('mem'), self.pid, c['id'], number, 'chapter', digest,
                canonical_json(entries), 'confirmed-fixture', utc_now()))

    def entry(self, holder='lin', text='林生知道铜钥匙在桌上。', evidence='铜钥匙'):
        return {'kind': 'knowledge' if holder != 'author' else 'fact', 'holder': holder,
                'state': 'known', 'text': text, 'source': 'content', 'evidence': evidence}


class LongMemoryTests(MemoryFixtures, DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.make_project()

    def test_author_search_reuses_catalog_and_next_request_rechecks_sources(self):
        c=self.signed()
        long_memory.rebuild(self.service.db,self.pid)
        with mock.patch.object(long_memory,'_catalog',wraps=long_memory._catalog) as catalog:
            result=long_memory.search(self.service.db,self.pid,query='铜钥匙')
            self.assertTrue(result['items'])
            self.assertEqual(catalog.call_count,1)
            with self.service.db.tx() as conn:
                conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?',(c['id'],))
            self.assertEqual(long_memory.search(self.service.db,self.pid,query='铜钥匙')['items'],[])
            self.assertEqual(catalog.call_count,2)
            self.assertIsNone(long_memory.search(self.service.db,self.pid,holder='lin')['coverage'])

    def test_chunks_preserve_every_character_and_overlap(self):
        text = ('天地玄黄\n' * 900) + '尾声'
        parts = list(long_memory.chunks(text))
        self.assertEqual(parts[0][0], 0)
        self.assertEqual(parts[-1][1], len(text))
        previous = 0
        for start, end, content in parts:
            self.assertLessEqual(start, previous)
            self.assertEqual(content, text[start:end])
            previous = end

    def test_index_signed_only_evidence_offsets_noop_and_restart(self):
        with mock.patch.object(long_memory,'sync_after_commit'):
            self.signed('林生说：“铜钥匙不在这里。”\n' + '风吹树影。' * 400 + '最后是蓝色盒子。')
        draft = self.service.create_chapter(self.pid, {})
        self.service.save_chapter(self.pid, draft['id'], {'expected_revision': 0, 'content': '草稿秘密'})
        self.assertEqual(long_memory.state(self.service.db, self.pid)['unindexed_sources'], 1)
        self.assertEqual(long_memory.search(self.service.db, self.pid)['total'], 0)
        built = long_memory.rebuild(self.service.db, self.pid)
        self.assertEqual(built['processed_sources'], 1)
        self.assertEqual(len(built['chapters_without_confirmed_memory']), 1)
        hit = long_memory.search(self.service.db, self.pid, query='铜钥匙')['items'][0]
        self.assertEqual(hit['kind'], 'prose')
        doc = long_memory.read(self.service.db, self.pid, hit['id'])['document']
        with self.service.db.read() as conn:
            text = conn.execute('SELECT content FROM chapter_versions WHERE chapter_id=?',
                                (doc['reference']['chapter_id'],)).fetchone()[0]
        self.assertEqual(text[doc['reference']['start']:doc['reference']['end']], doc['text'])
        self.assertEqual(long_memory.search(self.service.db, self.pid, query='草稿秘密')['total'], 0)
        self.assertGreater(long_memory.search(self.service.db, self.pid, query='蓝色盒子')['total'], 0)
        self.assertEqual(long_memory.rebuild(self.service.db, self.pid)['processed_sources'], 0)
        from novel_studio.service import Service
        self.service.close()
        self.service = Service(self.data_dir)
        self.assertEqual(long_memory.read(self.service.db, self.pid, hit['id'])['document'], doc)

    def test_holder_time_scope_direct_read_and_cross_project(self):
        c = self.signed('铜钥匙在桌上。暗道在井底。')
        self.baseline(c, [self.entry(), self.entry('bai', '白舟知道暗道在井底。', '暗道在井底'),
                          self.entry('author', '暗道在井底。', '暗道在井底')])
        long_memory.rebuild(self.service.db, self.pid)
        all_docs = long_memory.search(self.service.db, self.pid)['items']
        mine = long_memory.search(self.service.db, self.pid, holder='lin')
        self.assertEqual(len(mine['items']), 1)
        self.assertIsNone(mine['coverage'])
        self.assertEqual(mine['items'][0]['holder'], 'lin')
        self.assertEqual(long_memory.search(self.service.db, self.pid, holder='lin', scope='prose')['total'], 0)
        self.assertEqual(long_memory.search(self.service.db, self.pid, holder='lin', chapter=0)['total'], 0)
        for doc in all_docs:
            if doc['holder'] != 'lin':
                with self.assertRaises(ApiError):
                    long_memory.read(self.service.db, self.pid, doc['id'], holder='lin')
            with self.assertRaises(ApiError):
                long_memory.read(self.service.db, self.pid, doc['id'], chapter=0)
        other = self.service.create_project({'title': '别的作品'})['id']
        with self.assertRaises(ApiError):
            long_memory.read(self.service.db, other, all_docs[0]['id'])

    def test_rewrite_invalidates_before_reindex_and_pending_prefix(self):
        first, second = self.signed('铜钥匙在桌上。'), self.signed('白舟走进暗道。')
        self.baseline(second, [self.entry('bai', '白舟进入暗道。', '白舟走进暗道')])
        long_memory.rebuild(self.service.db, self.pid)
        old = long_memory.search(self.service.db, self.pid)['items']
        changed = self.service.save_chapter(self.pid, first['id'], {'expected_revision': first['revision'],
                                           'content': '银钥匙在桌上。'})
        self.assertGreater(long_memory.search(self.service.db, self.pid, query='铜钥匙')['total'], 0)
        with mock.patch.object(long_memory,'sync_after_commit'):
            self.sign(changed)
        self.assertEqual(long_memory.search(self.service.db, self.pid)['total'], 0)
        for doc in old:
            with self.assertRaises(ApiError):
                long_memory.read(self.service.db, self.pid, doc['id'])
        updated = long_memory.rebuild(self.service.db, self.pid)
        self.assertEqual(updated['pending_review_chapters'], 1)
        self.assertEqual(long_memory.search(self.service.db, self.pid, query='暗道')['total'], 0)
        self.assertGreater(long_memory.search(self.service.db, self.pid, query='银钥匙')['total'], 0)
        # 待复核断点本身没有语义快照，之后的确认快照仍必须排除。
        self.sign(second)
        with self.service.db.tx() as conn:
            conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?', (first['id'],))
        self.assertEqual(long_memory.search(self.service.db, self.pid)['total'], 0)

    def test_rebuild_rolls_back_partial_index(self):
        with mock.patch.object(long_memory,'sync_after_commit'):
            self.signed()
        real = long_memory._documents
        def broken(*args):
            yield next(real(*args))
            raise RuntimeError('中途失败')
        with mock.patch.object(long_memory, '_documents', side_effect=broken):
            with self.assertRaises(RuntimeError):
                long_memory.rebuild(self.service.db, self.pid)
        with self.service.db.read() as conn:
            for table in ('v4_memory_sources', 'v4_memory_documents', 'v4_memory_fts'):
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)
        self.assertEqual(long_memory.rebuild(self.service.db, self.pid)['processed_sources'], 1)

    def test_initial_provenance_and_repeated_evidence_stay_explicit(self):
        with self.service.db.tx() as conn:
            _, _, number, digest = steward.source(conn, self.pid, 'initial')
            conn.execute('INSERT INTO v2_memory_baselines '
                '(id,project_id,chapter_id,chapter_number,kind,source_hash,entries,job_id,created_at) '
                'VALUES(?,?,?,?,?,?,?,?,?)', ('initial-fixture', self.pid, None, number, 'initial', digest,
                canonical_json([dict(self.entry('lin', '林生明确不知道暗道。', '不知道暗道。'), source='characters')]),
                'initial-job', '2026-11-17'))
        c = self.signed('铜钥匙。铜钥匙。')
        self.baseline(c, [self.entry('author')])
        long_memory.rebuild(self.service.db, self.pid)
        initial = long_memory.search(self.service.db, self.pid, holder='lin', chapter=0)['items'][0]
        self.assertEqual(initial['chapter_number'], 0)
        repeated = long_memory.search(self.service.db, self.pid, scope='confirmed')['items'][0]
        doc = long_memory.read(self.service.db, self.pid, repeated['id'])['document']
        self.assertFalse(doc['reference']['unique_evidence'])
        self.assertIsNone(doc['reference']['start'])

    def test_schema13_migration_preserves_all_existing_cells(self):
        self.signed()
        from novel_studio.v2.schema import ensure_schema
        with self.service.db.read() as conn:
            conn.execute('DROP TABLE v4_memory_sources')
            conn.execute('DROP TABLE v4_memory_documents')
            conn.execute('DROP TABLE v4_memory_fts')
            conn.execute("UPDATE meta SET value='13' WHERE key='v2_schema_version'")
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='meta'")]
            before = {name: [tuple(r) for r in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')] for name in tables}
            meta = dict(conn.execute('SELECT key,value FROM meta'))
        ensure_schema(self.service.db)
        ensure_schema(self.service.db)
        with self.service.db.read() as conn:
            after = {name: [tuple(r) for r in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')] for name in tables}
            after_meta = dict(conn.execute('SELECT key,value FROM meta'))
        self.assertEqual(before, after)
        self.assertEqual(after_meta, meta | {'v2_schema_version': '18'})

    def test_resigning_same_text_rebinds_confirmation_to_current_revision(self):
        c = self.signed()
        self.baseline(c, [self.entry()])
        long_memory.rebuild(self.service.db, self.pid)
        old = long_memory.search(self.service.db, self.pid, holder='lin')['items'][0]
        changed = self.service.save_chapter(self.pid, c['id'], {'expected_revision': c['revision'],
                                           'title': '新版标题', 'content': c['content']})
        # 草稿标题不能污染签收证据或引发索引失效。
        self.assertEqual(long_memory.state(self.service.db, self.pid)['stale_sources'], 0)
        with mock.patch.object(long_memory,'sync_after_commit'):
            self.sign(changed)
        self.assertEqual(long_memory.search(self.service.db, self.pid, holder='lin')['total'], 0)
        with self.assertRaises(ApiError):
            long_memory.read(self.service.db, self.pid, old['id'])
        long_memory.rebuild(self.service.db, self.pid)
        new = long_memory.search(self.service.db, self.pid, holder='lin')['items'][0]
        self.assertNotEqual(old['id'], new['id'])
        doc = long_memory.read(self.service.db, self.pid, new['id'])['document']
        self.assertEqual(doc['reference']['revision'], changed['revision'])

    def test_pagination_validation_and_deleted_project(self):
        self.signed('铜钥匙。' * 1000)
        long_memory.rebuild(self.service.db, self.pid)
        first = long_memory.search(self.service.db, self.pid, limit=1)
        second = long_memory.search(self.service.db, self.pid, limit=1, offset=first['next_offset'])
        self.assertNotEqual(first['items'][0]['id'], second['items'][0]['id'])
        for kwargs in ({'chapter': True}, {'offset': -1}, {'limit': 31}, {'holder': 'unknown'},
                       {'query': 123}, {'query': 'x' * 201}, {'scope': 'secrets'}):
            with self.assertRaises(ApiError):
                long_memory.search(self.service.db, self.pid, **kwargs)
        self.assertEqual(long_memory.search(self.service.db, self.pid, query='" OR * ()')['total'], 0)
        with self.service.db.tx() as conn:
            conn.execute('UPDATE projects SET deleted_at=? WHERE id=?', ('2026-11-17', self.pid))
        with self.assertRaises(ApiError):
            long_memory.state(self.service.db, self.pid)

    def test_real_candidate_confirmation_then_evidence_index(self):
        c = self.signed('林生看见铜钥匙。')
        provider = self.service.v2.create_provider({'name': '受控上游', 'mode': 'remote',
            'protocol': 'openai-chat', 'base_url': 'http://127.0.0.1:1', 'api_key': 'isolated'})['provider']
        self.service.v2.put_routes({'routes': {'steward': {'provider_id': provider['id'], 'model': 'controlled'}}})
        with mock.patch('novel_studio.v2.upstream.chat_completion',
                        return_value={'content': canonical_json({'entries': [classified_entry(self.entry(),'chapter')]})}):
            jid = self.service.v2.steward.start({'kind': 'chapter', 'project_id': self.pid,
                                               'chapter_id': c['id']})['job']['id']
            for _ in range(300):
                job = next(j for j in self.service.v2.steward.state(self.pid)['jobs'] if j['id'] == jid)
                if job['status'] != 'running':
                    break
                time.sleep(.01)
        self.assertEqual(job['status'], 'completed', job)
        long_memory.rebuild(self.service.db, self.pid)
        self.assertEqual(long_memory.search(self.service.db, self.pid, holder='lin')['total'], 0)
        self.service.v2.steward.adopt(jid, {'confirm': True, 'entries': job['result']['entries']})
        self.assertEqual(long_memory.search(self.service.db, self.pid, holder='lin')['total'], 1)
        long_memory.rebuild(self.service.db, self.pid)
        hit = long_memory.search(self.service.db, self.pid, holder='lin')['items'][0]
        doc = long_memory.read(self.service.db, self.pid, hit['id'], holder='lin')['document']
        self.assertEqual(doc['reference']['entry_index'], 0)
        self.assertEqual(doc['reference']['start'], 4)
        self.assertTrue(doc['reference']['unique_evidence'])


class LongMemoryHttpTests(MemoryFixtures, HttpTestCase):
    seed_demo = False

    def test_http_routes_validation_and_origin(self):
        self.make_project()
        self.signed()
        base = f'/api/v2/projects/{self.pid}/long-memory'
        for method, suffix, payload in [('GET', '', None), ('POST', '/index', {}),
                                        ('GET', '/search?query=%E9%93%9C%E9%92%A5%E5%8C%99', None)]:
            status, _, result = self.json_request(method, base + suffix, payload)
            self.assertEqual(status, 200, result)
        did = result['items'][0]['id']
        self.assertEqual(self.json_request('GET', base + '/documents/' + did)[0], 200)
        self.assertEqual(self.json_request('GET', base + '/search?private=yes')[0], 422)
        self.assertEqual(self.json_request('POST', base + '/index', {'model': 'other'})[0], 422)
        self.assertEqual(self.json_request('POST', base + '/index', {},
                         headers={'Origin': 'http://evil.example'})[0], 403)

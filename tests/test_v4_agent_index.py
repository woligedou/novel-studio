"""Agent索引接入：真实SQLite/来源、零模型调用。"""
from unittest import mock

from tests.helpers import DemoTestCase, classified_entry
from tests.test_v4_long_memory import MemoryFixtures
from novel_studio import repo
from novel_studio.errors import ApiError
from novel_studio.util import sha256_text, utc_now, canonical_json
from novel_studio.v2 import agent_memory, long_memory, steward


class AgentIndexTests(MemoryFixtures, DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.make_project()

    def session(self, number=80, public_records=None):
        return agent_memory.MemorySession(self.service.db,self.pid,'index-task','voice',
            chapter_number=number,public_records=public_records)

    def hundred_chapters(self):
        sentence = '玄鸦将琥珀封印藏在霜桥下，赤狐掌握开启暗号。'
        with self.service.db.tx() as conn:
            for number in range(1,101):
                text = '雨落河岸。'*300 + (sentence if number == 3 else f'普通旅程{number}。') + '风吹石阶。'*100
                now = utc_now()
                c = dict(id=f'index-chapter-{number}',project_id=self.pid,number=number,title=f'章{number}',
                    plan='',content=text,annotations='',revision=1,draft_hash=sha256_text(text),status='committed',
                    committed_revision=1,committed_hash=sha256_text(text),extraction='partial',extraction_confirmed=False,
                    needs_review=False,committed_at=now,updated_at=now)
                repo.insert_chapter(conn,c)
                repo.insert_version(conn,dict(c,id=f'index-version-{number}',chapter_id=c['id'],content_hash=c['draft_hash'],
                    world_revision=0,created_at=now))
        return sentence

    def test_remote_multiterm_evidence_and_exact_pagination(self):
        sentence = self.hundred_chapters()
        long_memory.rebuild(self.service.db,self.pid)
        session = self.session()
        query = '玄鸦 琥珀封印 霜桥'
        with self.service.db.read() as conn:
            old = [r for r in session.records(conn) if query.casefold() in (r['title']+r['content']).casefold()]
        self.assertEqual(old, [])
        result = session.execute('memory.search',{'scope':'history','query':query})
        hit = result['items'][0]
        self.assertEqual(hit['chapter_number'],3)
        self.assertIn(sentence,hit['evidence'])
        self.assertLessEqual(len(hit['summary']),240)
        self.assertLessEqual(len(hit['evidence']),160)
        self.assertTrue(hit['id'].startswith('lmem_'))
        expanded = session.execute('memory.read',{'ids':[hit['id']]})['items'][0]
        self.assertIn(sentence,expanded['content'])
        self.assertIn('reference',expanded)
        whole = session.execute('memory.read',{'ids':[hit['chapter_record_id']]})['items'][0]
        self.assertIn(sentence,whole['content'])
        seen = []
        offset = 0
        while True:
            page = session.execute('memory.search',{'scope':'history','query':'雨落','offset':offset})
            self.assertLessEqual(len(page['items']),5)
            seen.extend(r['id'] for r in page['items'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(len(seen),page['total'])
        self.assertEqual(len(set(seen)),len(seen))

    def test_visibility_catalog_matches_records_and_break_filters_read(self):
        first, second = self.signed('铜钥匙在桌上。'), self.signed('紫晶秘匣在塔顶。')
        self.baseline(first,[self.entry()])
        long_memory.rebuild(self.service.db,self.pid)
        session = self.session(2)
        with self.service.db.read() as conn:
            rows = session.records(conn)
            expected = {r['id'] for r in rows if r['kind']=='chapter'} | {
                'baseline:'+r['source'] for r in rows if r['id'].startswith('baseline:')}
            self.assertEqual(set(long_memory.agent_sources(conn,self.pid,2)),expected)
        self.assertEqual(session.execute('memory.search',{'scope':'history','query':'紫晶秘匣'})['total'],0)
        future = long_memory.search(self.service.db,self.pid,query='紫晶秘匣')['items'][0]['id']
        first_doc = long_memory.search(self.service.db,self.pid,query='铜钥匙',scope='prose')['items'][0]['id']
        for did in (future,f"chapter:{second['id']}:{second['revision']}"):
            denied=session.execute('memory.read',{'ids':[did]})
            self.assertIn('error',denied)
            self.assertNotIn('items',denied)
        with self.service.db.tx() as conn:
            conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?',(first['id'],))
        for number in (2,3):
            fresh = self.session(number)
            self.assertEqual(fresh.execute('memory.search',{'scope':'history','query':'紫晶秘匣'})['total'],0)
            for did in (first_doc,future,f"chapter:{first['id']}:{first['revision']}",f"chapter:{second['id']}:{second['revision']}"):
                denied=fresh.execute('memory.read',{'ids':[did]})
                self.assertIn('error',denied)
                self.assertNotIn('items',denied)

    def test_stale_index_fallback_read_and_source_change_blocks_commit(self):
        first = self.signed('玄鸦手持琥珀。')
        old = self.session(2)
        hit = old.execute('memory.search',{'scope':'history','query':'琥珀'})['items'][0]
        old.execute('memory.read',{'ids':[hit['id']]})
        changed = self.service.save_chapter(self.pid,first['id'],{
            'expected_revision':first['revision'],'content':'青鹭携带紫晶。'})
        with mock.patch.object(long_memory,'_sync',side_effect=RuntimeError('controlled')):
            with self.assertLogs('novel_studio.v2.long_memory',level='WARNING'):
                self.sign(changed)
        with self.assertRaises(ApiError) as error:
            with self.service.db.read() as conn: old.validate(conn)
        self.assertEqual(error.exception.code,'MEMORY_CHANGED')
        fresh = self.session(2)
        denied=fresh.execute('memory.read',{'ids':[hit['id']]})
        self.assertIn('error',denied)
        self.assertNotIn('items',denied)
        self.assertEqual(fresh.execute('memory.search',{'scope':'history','query':'琥珀'})['total'],0)
        fallback = fresh.execute('memory.search',{'scope':'history','query':'紫晶'})
        self.assertEqual(fallback['index']['fallback_sources'],1)
        self.assertEqual(fallback['index']['mode'],'fallback')
        did = fallback['items'][0]['id']
        self.assertIn('紫晶',fresh.execute('memory.read',{'ids':[did]})['items'][0]['content'])
        long_memory.rebuild(self.service.db,self.pid)
        indexed = fresh.execute('memory.search',{'scope':'history','query':'紫晶'})
        self.assertEqual(indexed['index']['fallback_sources'],0)
        self.assertEqual(indexed['items'][0]['id'],did)

    def test_mixed_sources_retired_memories_and_dependency_fingerprint(self):
        first = self.signed('铜钥匙在桌上。')
        self.baseline(first,[self.entry()])
        long_memory.rebuild(self.service.db,self.pid)
        second = self.service.create_chapter(self.pid,{})
        second = self.service.save_chapter(self.pid,second['id'],{'expected_revision':0,'content':'第二章紫晶秘匣。'})
        with mock.patch.object(long_memory,'sync_after_commit'):
            self.sign(second)
        session = self.session(3)
        mixed = session.execute('memory.search',{'scope':'history','query':'紫晶'})
        self.assertEqual(mixed['index'],{'indexed_sources':2,'fallback_sources':1,'mode':'mixed'})
        confirmed = session.execute('memory.search',{'scope':'history','query':'林生知道铜钥匙'})
        hit = next(r for r in confirmed['items'] if r['kind']=='knowledge')
        session.execute('memory.read',{'ids':[hit['id']]})
        with self.service.db.tx() as conn:
            conn.execute('UPDATE v2_memory_baselines SET entries=? WHERE project_id=?',(
                canonical_json([self.entry(text='林生误以为铜钥匙在桌上。')]),self.pid))
        # 同一快照ID、valid不变时，全局basis不足；真实读取指纹仍必须拒绝。
        with self.assertRaises(ApiError) as error:
            with self.service.db.read() as conn: session.check_current(conn)
        self.assertEqual(error.exception.code,'MEMORY_CHANGED')
        with self.service.db.tx() as conn:
            conn.execute('UPDATE v2_memory_baselines SET active=0 WHERE project_id=?',(self.pid,))
        fresh = self.session(3)
        self.assertFalse(any(r['source_key'].startswith('baseline:') for r in fresh.execute(
            'memory.search',{'scope':'history','query':'林生知道'})['items']))
        denied=fresh.execute('memory.read',{'ids':[hit['id']]})
        self.assertIn('error',denied)
        self.assertNotIn('items',denied)

    def test_coverage_and_reader_contract_remain_strict(self):
        # 空项目没有设定/人物时才是真正empty，不把零命中当作完成。
        empty_pid = self.service.create_project({'title':'空'})['id']
        empty = agent_memory.MemorySession(self.service.db,empty_pid,'empty','skeleton',chapter_number=1)
        self.assertEqual(empty.execute('memory.search',{'scope':'history','query':'无'})['coverage'],'empty')
        self.assertIn('history',empty.covered)
        c = self.signed('玄鸦手持琥珀。')
        session = self.session(2)
        result = session.execute('memory.search',{'scope':'history','query':'绝不命中xyz'})
        self.assertEqual(result['coverage'],'insufficient')
        self.assertIn('无命中不等于',result['next'])
        self.assertNotIn('history',session.covered)
        with self.assertRaises(ApiError) as error:
            with self.service.db.read() as conn: session.validate(conn)
        self.assertEqual(error.exception.code,'MEMORY_REVIEW_INCOMPLETE')
        self.assertTrue(session.execute('memory.search',{'scope':'all','query':'琥珀'})['items'])
        reader = self.session(2,public_records=[{'id':'public','kind':'chapter','title':'公开',
            'content':'玄鸦和琥珀','revision':1,'source':c['id']}])
        self.assertEqual(reader.execute('memory.search',{'scope':'history','query':'玄鸦 琥珀'})['total'],0)
        self.assertNotIn('index',reader.execute('memory.search',{'scope':'history','query':'琥珀'}))
        denied=reader.execute('memory.read',{'ids':[session.execute('memory.search',{'scope':'all','query':'琥珀'})['items'][0]['id']]})
        self.assertIn('error',denied)
        self.assertNotIn('items',denied)

    def test_commit_sync_failure_warns_without_rolling_back(self):
        c = self.service.create_chapter(self.pid,{})
        c = self.service.save_chapter(self.pid,c['id'],{'expected_revision':0,'content':'玄鸦走过霜桥。'})
        check = self.service.check_chapter(self.pid,c['id'],{'expected_revision':c['revision']})
        with mock.patch.object(long_memory,'_sync',side_effect=RuntimeError('controlled')):
            with self.assertLogs('novel_studio.v2.long_memory',level='WARNING'):
                result = self.service.commit_chapter(self.pid,c['id'],{'expected_revision':c['revision'],
                    'check_id':check['id'],'idempotency_key':check['id'],'acknowledge_insufficient':True,
                    'acknowledgement_reason':'受控测试'})
        self.assertEqual(result['chapter']['status'],'committed')
        self.assertEqual(result['warnings'][0]['code'],'LONG_MEMORY_SYNC_FAILED')
        self.assertTrue(self.session(2).execute('memory.search',{'scope':'history','query':'霜桥'})['items'])

    def test_adopt_sync_failure_keeps_confirmed_memory_and_warns(self):
        from novel_studio.util import new_id
        c = self.signed('林生看见铜钥匙。')
        with self.service.db.tx() as conn:
            _, _, _, _, baseline = steward._baseline(conn,self.pid,'chapter',c['id'])
            jid = new_id('job')
            conn.execute("INSERT INTO v2_steward_jobs(id,project_id,chapter_id,kind,status,baseline,created_at,updated_at) "
                         "VALUES(?,?,?,'chapter','completed',?,?,?)",(jid,self.pid,c['id'],baseline,utc_now(),utc_now()))
            entry=classified_entry(self.entry(),'chapter')
            conn.execute("UPDATE v2_steward_jobs SET result=? WHERE id=?", (canonical_json({'entries':[entry]}),jid))
        with mock.patch.object(long_memory,'_sync',side_effect=RuntimeError('controlled')):
            with self.assertLogs('novel_studio.v2.long_memory',level='WARNING'):
                result = self.service.v2.steward.adopt(jid,{'confirm':True,'entries':[entry]})
        self.assertEqual(result['warnings'][0]['code'],'LONG_MEMORY_SYNC_FAILED')
        with self.service.db.read() as conn:
            self.assertTrue(steward.active_memories(conn,self.pid,before=2)[0]['valid'])
        hits = self.session(2).execute('memory.search',{'scope':'history','query':'林生知道铜钥匙'})
        self.assertTrue(any(r['kind']=='knowledge' for r in hits['items']))
        self.assertEqual(hits['index']['fallback_sources'],1)

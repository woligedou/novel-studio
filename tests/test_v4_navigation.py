"""S5：仅隔离库和脚本响应，按真实提炼、确认与签收版本验证。"""
import json
import sqlite3
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import agent_runtime, navigation as nav, schema, store, workflows
from novel_studio.v2.agent_memory import MemorySession, save_dependency, source_valid
from tests import test_v4_extract_v2 as fx


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.f=f=fx.ExtractV2Tests(); self.addCleanup(f.doCleanups); f.setUp()
        self.assertEqual(f.run_extract(f.seven())[0]['status'],'completed')
        for kind in ('entity','state_change','cognition','thread','world_rule'):
            f.decide([r for r in f.items() if r['kind']==kind])
        self.pid,self.db=f.pid,f.db

    def build(self, **body): return nav.advance(self.db,self.pid,body)

    def read(self, node=None, before=None, **kw):
        with self.db.read() as c: return nav.query(c,self.pid,before,{**({'node':node} if node else {}),**kw})

    def test_expand_four_levels_exact_source_and_direct_confirmed_references(self):
        self.f.chapter('风落。\n***\n第二场 钟响。\n'+'晚钟'*1200,2)
        root=self.build()['root']; self.assertIsNotNone(root)
        book=self.read(root); self.assertTrue(book['navigation_only']); self.assertEqual(book['node']['range'],[1,2])
        refs=self.read(root,mode='references')['items']; self.assertTrue(any('铜匙' in r['label'] for r in refs))
        self.assertTrue(any(r['label'].startswith('人物认知（known）') for r in refs))
        self.assertEqual(book['node']['child_cues'][0]['id'],book['items'][0]['id'])
        self.assertEqual(book['node']['excluded_unconfirmed'],2)
        section=self.read(book['items'][0]['id']); self.assertEqual(section['node']['title'],'未分节章节')
        chapter=self.read(section['items'][1]['id']); scene=chapter['items'][-1]['id']; first=self.read(scene,mode='prose')
        second=self.read(scene,mode='prose',offset=first['next_offset']); expected='第二场 钟响。\n'+'晚钟'*1200
        self.assertEqual(first['items'][0]['text']+second['items'][0]['text'],expected)
        self.assertEqual(first['node']['source']['revision'],1); self.assertEqual(first['items'][0]['start'],len('风落。\n***\n'))

    def test_chunk_restart_atomic_publish_reuse_and_source_drift(self):
        s=self.build(limit=1); self.assertEqual((s['cursor'],s['root']),(1,None)); self.assertEqual(self.read()['items'],[])
        with self.assertRaises(ApiError): self.build(job=s['job'],cursor=0)
        from novel_studio.db import Database
        reopened=Database(self.db.path)
        try: self.assertEqual(nav.state(reopened,self.pid)['cursor'],1)
        finally: reopened.close()
        self.f.chapter('新章。',2)
        with self.assertRaises(ApiError) as fail: self.build(job=s['job'],cursor=1)
        self.assertEqual(fail.exception.code,'NAV_SOURCE_CHANGED')
        new=self.build(limit=1); self.assertNotEqual(new['job'],s['job'])
        done=self.build(job=new['job'],cursor=1,limit=64); self.assertEqual(done['valid'],done['total'])
        with self.db.read() as c: count=c.execute('SELECT COUNT(*) FROM v4_navigation_blocks').fetchone()[0]
        self.assertEqual(count,done['total']); self.assertEqual(self.build()['root'],done['root'])
        with self.db.tx() as c: c.execute('DELETE FROM v4_navigation_blocks WHERE id=?',(done['root'],))
        with self.assertRaises(ApiError): self.read(done['root'])
        self.assertNotIn(done['root'],[r['id'] for r in self.read()['items']])
        self.build(); self.assertEqual(self.read(done['root'])['node']['level'],'book')

    def test_repair_corrupt_processed_child_before_rendering_parent(self):
        start=self.build(limit=2)
        with self.db.tx() as c: c.execute("UPDATE v4_navigation_blocks SET body='broken' WHERE json_extract(body,'$.level')='scene'")
        done=self.build(job=start['job'],cursor=2,limit=64)
        self.assertEqual(done['valid'],done['total'])
        sec=self.read(done['root'])['items'][0]['id']; chap=self.read(sec)['items'][0]['id']; scene=self.read(chap)['items'][0]['id']
        self.assertIn('铜匙',self.read(scene,mode='prose')['items'][0]['text'])

    def test_revoke_resign_unrelated_branch_and_stale_id(self):
        f=self.f; f.chapter('独立新章。',2); root=self.build()['root']; section=self.read(root)['items'][0]['id']
        first,second=self.read(section)['items']; f.cid='chapter-1'
        f.decide([r for r in f.items() if r['kind']=='state_change'],'retire')
        for old in (root,section,first['id']):
            with self.assertRaises(ApiError): self.read(old)
        self.assertEqual(self.read(second['id'])['node']['title'],second['title']); new=self.build()['root']
        self.assertFalse(any('铜匙' in r['label'] for r in self.read(new,mode='references')['items']))
        f.chapter('甲收到银匙。',1,2,'chapter-1'); self.assertIsNone(nav.state(self.db,self.pid)['root'])
        self.assertEqual(self.read(second['id'])['node']['id'],second['id']); self.assertNotEqual(self.build()['root'],new)

    def test_permission_time_prefix_and_real_navigation_receipt(self):
        f=self.f; f.chapter('未披露的未来密信。',5); root=self.build()['root']; sec=self.read(root)['items'][0]['id']; early,late=self.read(sec)['items']
        def session(**kw): return MemorySession(self.db,self.pid,'s5','skeleton',chapter_number=3,**kw)
        s=session(); result=s.execute('memory.navigation',{}); self.assertEqual([x['id'] for x in result['items']],[early['id']])
        self.assertIn('history',s.missing()); self.assertIn('error',s.execute('memory.navigation',{'node':late['id']}))
        for limited in (session(view_holder='person'),session(public_records=[]),MemorySession(self.db,self.pid,'s5','bot')):
            self.assertNotIn('memory.navigation',limited.catalog()['tools'])
            self.assertIn('error',limited.execute('memory.navigation',{'node':early['id']}))
            for protocol in ('anthropic','gemini','openai-chat'):
                _,tools=agent_runtime.request_context(protocol,'',limited)
                self.assertNotIn('memory_navigation',[(t.get('function') or t)['name'] for t in tools])
        with self.db.tx() as c: c.execute('UPDATE chapters SET needs_review=1 WHERE number=1')
        self.assertEqual(self.read(before=6)['items'],[])
        with self.db.read() as c, self.assertRaises(ApiError): s.check_current(c)

    def test_recursive_graph_and_real_consumer_staleness(self):
        f=self.f; root=self.build()['root']; cid=f.service.create_chapter(self.pid,{'title':'后章'})['id']
        f.service.v2.get_workflow(self.pid,cid)
        s=MemorySession(self.db,self.pid,'task','skeleton',chapter_number=2)
        self.assertIn('node',s.execute('memory.navigation',{'node':root}))
        with self.db.tx() as c:
            def artifact(node,parents):
                return store.insert_artifact(c,project_id=self.pid,chapter_id=cid,node_id=node,content='甲。',revision=1,
                    parent_ids=parents,stale=False,mode='remote',model='fixture',run_id=None,review=None)['id']
            a=artifact('skeleton',[]); b=artifact('action',[a]); clean=artifact('voice',[]); save_dependency(c,[s],a)
            ids={r['kind']:r['id'] for r in c.execute('SELECT id,kind FROM v4_memory_records')}
            for dependent,parent in [('world_rule','state_change'),('thread','world_rule'),('world_rule','thread')]:
                c.execute("INSERT INTO v4_memory_dependencies VALUES(?,'formal','memory',?,'memory',?,'test')",(self.pid,ids[dependent],ids[parent]))
            c.execute("UPDATE v4_memory_records SET confirmation_status='retired' WHERE id=?",(ids['state_change'],))
            self.assertEqual([r[0] for r in c.execute("SELECT invalidation_status FROM v4_memory_records WHERE kind IN ('thread','world_rule')")],['stale','stale'])
            self.assertFalse(source_valid(c,a)); workflows.refresh_workflow_fingerprint(c,self.pid,cid)
            stale=dict(c.execute('SELECT id,stale FROM v2_artifacts WHERE chapter_id=?',(cid,)))
        self.assertEqual((stale[a],stale[b],stale[clean]),(1,1,0))

    def test_api_rejects_overrides_and_rolls_back_partial_schema(self):
        base=f'/api/v2/projects/{self.pid}/long-memory/navigation'; api=self.f.api
        self.assertEqual(api.dispatch('GET',base,'',{}).status,200)
        self.assertEqual(api.dispatch('POST',base+'/build','',{'limit':1}).status,200)
        with self.assertRaises(ApiError): api.dispatch('GET',base+'/nodes','holder=god',{})
        with self.db.tx() as c:
            c.execute('DROP TABLE v4_navigation_blocks'); c.execute('DROP TABLE v4_navigation_builds')
            c.execute("UPDATE meta SET value='16' WHERE key='v2_schema_version'")
        def fail(c): c.execute('CREATE TABLE v4_navigation_blocks(id TEXT)'); raise sqlite3.OperationalError('fixture')
        with patch.object(nav,'migrate',side_effect=fail), self.assertRaises(sqlite3.OperationalError): schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'16')
        with self.db.read() as c: self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='v4_navigation_blocks'").fetchone())
        schema.ensure_schema(self.db); schema.ensure_schema(self.db); self.assertEqual(self.db.meta_get('v2_schema_version'),'18')


class NavigationHandoffTests(unittest.TestCase):
    def test_approved_materialized_section_uses_only_signed_chapters(self):
        from tests.test_v3_creation import CreationTests
        f=CreationTests(); self.addCleanup(f.doCleanups); f.setUp()
        _,_,_,plan=f.plan(); handed=f.officer.materialize(f.pid,plan['id'],{})['chapter_ids']
        f.commit_prose(handed[0],'旅人走向渡口。')
        db=f.service.db; root=nav.advance(db,f.pid,{})['root']
        with db.read() as c:
            sections=nav.query(c,f.pid,None,{'node':root})['items']; self.assertEqual(len(sections),1)
            self.assertEqual(sections[0]['title'],'已交接节 · 1–1 章')
            chapters=nav.query(c,f.pid,None,{'node':sections[0]['id']})['items']; self.assertEqual(len(chapters),1)
            self.assertEqual(chapters[0]['range'],[1,1])

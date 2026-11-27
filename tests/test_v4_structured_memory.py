"""S3 使用 S2 的真实提炼/确认事务和本地脚本上游，所有数据库均为隔离库。"""
import json
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import agent_runtime, structured_memory as sm
from novel_studio.v2.agent_memory import MemorySession, records_current
from tests import test_v4_extract_v2 as fixture


class StructuredMemoryTest(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.ExtractV2Tests()
        self.addCleanup(f.doCleanups); f.setUp()
        data = f.seven(); data['state_change'][0]['story_order']=10
        data['state_change'].append(fixture.item('rel','甲来到渡口。',{'entity_id':'a','attribute':'与乙关系','new_value':'同伴'}))
        self.assertEqual(f.run_extract(data)[0]['status'],'completed')
        f.decide([r for r in f.items() if r['kind']=='entity'])
        for kind in ('cognition','state_change','thread','world_rule'):
            f.decide([r for r in f.items() if r['kind']==kind])
        self.ids={r['data']['payload']['formal_name']:r['data']['entity_id'] for r in f.items() if r['kind']=='entity'}

    def session(self,chapter=2,scene=0,holder=None,**kw):
        return MemorySession(self.f.db,self.f.pid,'s3-test','scene',chapter_number=chapter,scene_number=scene,view_holder=holder,**kw)

    def query(self,session=None,**kw):
        return (session or self.session()).execute('memory.entity',{'name_or_id':'甲',**kw})

    def test_sources_status_and_evidence(self):
        s=self.session(); result=self.query(s)
        self.assertEqual(result['entity_id'],self.ids['甲']); self.assertEqual(result['state']['持有物'][0]['value'],'铜匙')
        statuses={r['kind']:r['confirmation_status'] for r in result['items']}
        self.assertEqual(statuses['event'],'unconfirmed'); self.assertEqual(statuses['utterance'],'unconfirmed')
        self.assertEqual(statuses['cognition'],'confirmed')
        hit=s.execute('memory.search',{'scope':'structured','query':'潮门'})['items'][0]
        doc=json.loads(s.execute('memory.read',{'ids':[hit['id']]})['items'][0]['content'])
        self.assertIn('潮门',doc['evidence']); self.assertEqual(doc['source']['revision'],1)
        self.assertEqual(self.query(self.session(1,1))['items'],[])
        self.assertEqual(self.query(self.session(1,2))['entity_id'],self.ids['甲'])
        self.assertIn('error',self.query(s,at=[3,1])); self.assertIn('error',self.query(s,at=[1,True]))

    def test_relationship_and_thread_history(self):
        s=self.session(); pair=s.execute('memory.relationship',{'a':'乙','b':'甲'})
        self.assertEqual(pair['total'],1); self.assertIn('同伴',pair['items'][0]['summary'])
        self.assertEqual(s.execute('memory.relationship',{'a':'甲','b':'渡口'})['total'],0)
        self.assertEqual(s.execute('memory.threads',{'status':'open'})['total'],1)
        self.assertEqual(s.execute('memory.threads',{'status':'resolved'})['items'],[])

    def test_limited_character_and_public_reader_cannot_switch_identity(self):
        author=self.session(); eid=self.ids['甲']; s=self.session(holder=eid)
        self.assertNotIn('memory.threads',s.catalog()['tools'])
        for name,args in [('memory.rules',{}),('memory.threads',{}),('memory.write',{}),('memory.read',{'ids':['setting:world']}),
                          ('memory.character_state',{'holder':self.ids['乙']}),('memory.entity',{'name_or_id':eid,'holder':self.ids['乙']})]:
            self.assertIn('error',s.execute(name,args))
        self.assertIn('characters',s.missing()); result=s.execute('memory.character_state',{})
        self.assertEqual(result['total'],1); self.assertEqual(s.missing(),[])
        doc=json.loads(s.execute('memory.read',{'ids':[result['items'][0]['id']]})['items'][0]['content'])
        self.assertEqual(doc['payload']['attitude'],'known'); self.assertNotIn('evidence',doc)
        self.assertNotIn('source_utterance_id',doc['payload'])
        private=author.execute('memory.search',{'scope':'structured','query':'今夜潮门'})['items'][0]
        self.assertIn('error',s.execute('memory.read',{'ids':[private['id']]}))
        self.assertEqual(s.execute('memory.search',{'scope':'all','query':'潮门'})['items'],[])
        self.assertEqual(self.session(holder=self.ids['乙']).execute('memory.character_state',{})['items'],[])
        reader=self.session(public_records=[])
        self.assertIn('error',self.query(reader)); self.assertIn('error',reader.execute('memory.read',{'ids':[private['id']]}))

    def test_flashback_visibility_state_and_stale_receipts(self):
        f=self.f; f.chapter('甲解开包袱，原来三年前钥匙曾藏在渡口。',5)
        data=fixture.empty(); data['state_change']=[fixture.item('flash','钥匙曾藏在渡口',{'entity_id':self.ids['甲'],'attribute':'持有物','new_value':'旧钥匙'})]
        data['state_change'][0]['story_order']=2
        self.assertEqual(f.run_extract(data)[0]['status'],'completed'); f.decide(f.items())
        self.assertEqual(self.query(self.session(3),story_at=3)['state'],{})
        self.assertEqual(self.query(self.session(6),story_at=3)['state']['持有物'][0]['value'],'旧钥匙')
        s=self.session(6); current=self.query(s); self.assertEqual(current['state']['持有物'][0]['value'],'旧钥匙')
        f.decide(f.items(),'retire')
        with self.assertRaises(ApiError): self.query(s)
        self.assertEqual(self.query(self.session(6))['state']['持有物'][0]['value'],'铜匙')

    def test_alias_and_dependency_scope(self):
        f=self.f; f.chapter('从今日起甲也叫山客。',5)
        data=fixture.empty(); data['state_change']=[fixture.item('alias','甲也叫山客',{'entity_id':self.ids['甲'],'attribute':'aliases','new_value':[{'alias':'山客','start_chapter':1,'end_chapter':None}]})]
        self.assertEqual(f.run_extract(data)[0]['status'],'completed'); f.decide(f.items())
        self.assertNotIn('山客',self.query(self.session(3))['aliases'])
        self.assertEqual(self.query(self.session(6),name_or_id='山客')['entity_id'],self.ids['甲'])
        # 模拟来源指纹损坏但记录仍标 valid，依赖它的认知也必须不可见。
        with f.db.tx() as c:
            c.execute("UPDATE v4_memory_records SET source_hash='bad' WHERE kind='utterance'")
        self.assertEqual(self.session(6,holder=self.ids['甲']).execute('memory.character_state',{})['items'],[])

    def test_resign_and_pending_prefix(self):
        f=self.f; s=self.session(); self.query(s)
        f.chapter('甲收起银匙。',1,2,'chapter-1')
        self.assertEqual(self.query()['items'],[])
        with f.db.read() as c:
            self.assertFalse(records_current(c,f.pid,s.external_reads.values()))

    def test_fifth_chapter_knowing_is_not_visible_in_third(self):
        f=self.f; f.chapter('乙说钥匙在渡口，甲这才明白。',5)
        data=fixture.empty(); data['utterance']=[fixture.item('new-say','乙说钥匙在渡口',{'speaker':self.ids['乙'],'listeners':[self.ids['甲']],'original_text':'钥匙在渡口','mode':'spoken'})]
        data['cognition']=[fixture.item('new-know','甲这才明白',{'holder':self.ids['甲'],'proposition':'钥匙在渡口','attitude':'belief','channel':'乙告知','source_event_id':None,'source_utterance_id':'new-say'})]
        data['cognition'][0]['story_order']=-10
        self.assertEqual(f.run_extract(data)[0]['status'],'completed'); f.decide([x for x in f.items() if x['kind']=='cognition'])
        def lookup(chap,holder): return self.session(chap,holder=holder).execute('memory.search',{'scope':'history','query':'钥匙在渡口'})
        self.assertEqual(lookup(3,self.ids['甲'])['total'],0); self.assertEqual(lookup(6,self.ids['乙'])['total'],0)
        self.assertIn('belief',lookup(6,self.ids['甲'])['items'][0]['summary'])

    def test_plan_contract_protocols_and_missing_holder(self):
        self.assertIsNone(sm.plan_holder('第三人称，甲的视角。')); self.assertEqual(sm.plan_holder('要求\n记忆视角ID：abc\n场景'), 'abc')
        self.assertEqual(sm.plan_holder('记忆视角ID：a\n记忆视角ID：b'),'')
        unbound=self.session(holder=''); self.assertEqual(unbound.execute('memory.character_state',{})['total'],0)
        self.assertIn('characters',unbound.missing())
        with self.assertRaises(ApiError): self.session(chapter=None,holder=self.ids['乙'])
        for protocol in ('openai-chat','anthropic','gemini'):
            names={(x.get('function') or x)['name'] for x in agent_runtime._tools_payload(protocol)}
            self.assertTrue({'memory_entity','memory_threads','memory_relationship'}<=names)

    def test_three_protocol_tool_execution_and_restricted_catalog(self):
        from tests.test_v3_memory_coverage import payload
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                s=self.session(holder=self.ids['甲'])
                steps=[payload(protocol,calls=[('memory.character_state',{}),('memory.entity',{'name_or_id':self.ids['甲']})]),payload(protocol,'完成')]
                with patch.object(agent_runtime,'_send',side_effect=steps) as send:
                    result=agent_runtime.complete(route={'protocol':protocol,'model':'fixture','timeout':2},system_prompt='',prompt='',memory=s)
                self.assertEqual(result['tool_operations'],2); self.assertEqual(result['content'],'完成')
                self.assertEqual(result['tool_events'][1]['result']['total'],1); self.assertEqual(s.missing(),[])
                names={(t.get('function') or t)['name'] for t in send.call_args.kwargs['tools']}
                self.assertNotIn('memory_threads',names); self.assertNotIn('memory_write',names)

    def test_ambiguous_legacy_view_blocks_author_prompt_before_send(self):
        from tests.test_v3_memory_coverage import payload
        f=self.f; service=f.service; v=service.v2
        cid=service.create_chapter(f.pid,{'title':'后章','plan':'记忆视角ID：'+self.ids['甲']})['id']
        v.put_routes({'routes':{'skeleton':{'provider_id':f.provider['id'],'model':'controlled'}}})
        steps=[payload('openai-chat',calls=[('memory.character_state',{})]), payload('openai-chat','甲在渡口停步。')]
        with patch.object(agent_runtime,'_send',side_effect=steps) as send:
            job=v.start_run(f.pid,cid,{'node_id':'skeleton','sequence':False})['run']; v.engine.wait(job['id'],timeout=5)
        done=v.get_run(f.pid,cid,job['id'])['run']
        self.assertIn('MEMORY_VIEW_CONFLICT', done['error'])
        send.assert_not_called()
        self.assertEqual(done['calls'],0)

    def test_empty_receipt_changes_and_long_knowledge_requires_full_read(self):
        f=self.f; s=self.session(3,holder=self.ids['乙']); self.assertEqual(s.execute('memory.character_state',{})['total'],0)
        f.chapter('乙在灯下听见甲说开门。',2)
        d=fixture.empty(); d['utterance']=[fixture.item('say2','甲说开门',{'speaker':self.ids['甲'],'listeners':[self.ids['乙']],'original_text':'开门','mode':'spoken'})]
        d['cognition']=[fixture.item('know2','乙在灯下听见',{'holder':self.ids['乙'],'proposition':'长命题'*850,'attitude':'suspect','channel':'亲耳听到','source_event_id':None,'source_utterance_id':'say2'})]
        self.assertEqual(f.run_extract(d)[0]['status'],'completed'); f.decide([i for i in f.items() if i['kind']=='cognition'])
        with self.assertRaises(ApiError): s.execute('memory.character_state',{})
        new=self.session(3,holder=self.ids['乙']); page=new.execute('memory.character_state',{}); self.assertIn('characters',new.missing())
        hit=page['items'][0]; self.assertEqual(hit['next_offset'],2000)
        new.execute('memory.read',{'ids':[hit['id']],'offset':2200}); self.assertIn('characters',new.missing())
        new.execute('memory.read',{'ids':[hit['id']],'offset':2000}); self.assertEqual(new.missing(),[])

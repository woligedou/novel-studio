"""隔离 S2 发布真实来源，捕获 S4 三条业务路径的首次上游请求。"""
import json
import time
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import agent_runtime, creation_context, creation_contract, store, task_memory as tm
from novel_studio.v2.agent_memory import MemorySession, source_valid
from tests import test_v4_extract_v2 as fx
from tests.test_v3_memory_coverage import payload


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fx.ExtractV2Tests(); self.addCleanup(f.doCleanups); f.setUp()
        self.assertEqual(f.run_extract(f.seven())[0]['status'], 'completed')
        for kind in ('entity','state_change','cognition','thread','world_rule'):
            f.decide([r for r in f.items() if r['kind'] == kind])
        self.eid = next(r['data']['entity_id'] for r in f.items() if r['kind']=='entity' and r['data']['payload']['formal_name']=='甲')
        self.v = f.service.v2
        self.v.put_routes({'routes': {r: {'provider_id':f.provider['id'],'model':r} for r in ('chief','skeleton','reader','actor','judge')}})

    def pack(self, focus='甲到渡口，听见夜钟', chapter=2, holder=None, settings=None, base='完整底稿'):
        s = MemorySession(self.f.db,self.f.pid,'isolated','scene',chapter_number=chapter,view_holder=holder)
        text, budget = tm.prepare(s,'规则',base,[],focus,settings=settings)
        original, packed = text.split(tm.LABEL)
        self.assertEqual(original,base)
        return s,json.loads(packed),budget

    def test_budget_omissions_evidence_status_and_no_read_credit(self):
        s, packet, _ = self.pack(); by_kind = {r['kind']:r for r in packet['items']}
        self.assertEqual(by_kind['state_change']['payload']['new_value'],'铜匙')
        self.assertEqual(by_kind['event']['confirmation_status'],'unconfirmed')
        self.assertEqual(by_kind['utterance']['confirmation_status'],'unconfirmed')
        self.assertEqual(by_kind['cognition']['payload']['attitude'],'known')
        self.assertEqual(by_kind['thread']['payload']['status'],'open')
        self.assertEqual(by_kind['prose_tail']['id'],'chapter:chapter-1:1')
        self.assertEqual(by_kind['state_change']['source']['revision'],1)
        self.assertEqual(s.audit()['tool_attempts'],0); self.assertTrue(s.missing()); self.assertFalse(s.external_reads)
        with self.assertRaises(ApiError):
            with self.f.db.read() as c: s.validate(c)
        _, small, budget = self.pack(settings={'context_window_tokens':700,'max_output_tokens':150})
        self.assertEqual(sum(small['omitted'].values())+len(small['items']),len(packet['items']))
        self.assertTrue(small['omitted']); self.assertIn('memory.read',small['next'])
        self.assertLessEqual(budget['input_token_estimate']+150,700)
        self.assertTrue(set(small['omitted_ids']) <= {r['id'] for r in packet['items']} - {r['id'] for r in small['items']})
        with self.assertRaisesRegex(ApiError,'窗口'):
            self.pack(settings={'context_window_tokens':240,'max_output_tokens':20})
        self.assertEqual(self.pack()[1],packet)

    def test_flashback_replacement_retire_and_resign(self):
        f=self.f; f.chapter('旧钥匙封在石内。',5)
        d=fx.empty(); d['state_change']=[fx.item('flash','旧钥匙封在石内',{'entity_id':self.eid,'attribute':'持有物','new_value':'旧钥匙'})]
        d['state_change'][0]['story_order']=-10
        self.assertEqual(f.run_extract(d)[0]['status'],'completed'); f.decide(f.items())
        self.assertNotIn('旧钥匙',canonical_json(self.pack(chapter=3)[1]))
        s, packet, _ = self.pack(chapter=6)
        self.assertEqual([r['payload']['new_value'] for r in packet['items'] if r['kind']=='state_change'],['旧钥匙'])
        f.decide(f.items(),'retire')
        with f.db.read() as c, self.assertRaises(ApiError): s.check_current(c)
        self.assertEqual([r['payload']['new_value'] for r in self.pack(chapter=6)[1]['items'] if r['kind']=='state_change'],['铜匙'])
        s, _, _=self.pack(); f.chapter('新的签收正文。',1,2,'chapter-1')
        with f.db.read() as c, self.assertRaises(ApiError): s.check_current(c)
        self.assertNotIn('铜匙',canonical_json(self.pack()[1]))

    def test_limited_packet_and_omissions_cannot_reveal_others(self):
        _, p, _ = self.pack(holder=self.eid)
        self.assertEqual([r['kind'] for r in p['items']],['cognition'])
        self.assertNotIn('excerpt',p['items'][0]); self.assertNotIn('门已开。',canonical_json(p))
        for holder in ('', 'invalid'):
            _, p, _=self.pack(holder=holder)
            self.assertEqual((p['items'],p['omitted']),([],{}))
        reader=MemorySession(self.f.db,self.f.pid,'reader-test','reader',chapter_number=2,public_records=[])
        with self.assertRaises(ApiError): tm.prepare(reader,'','','',self.eid)

    def test_writing_first_request_all_protocols_and_no_auto_read(self):
        f=self.f
        cid=f.service.create_chapter(f.pid,{'title':'衔接','plan':'叙述视点：'+self.eid})['id']
        for protocol in ('openai-chat','anthropic','gemini'):
            with f.db.tx() as c: c.execute('UPDATE v2_providers SET protocol=? WHERE id=?',(protocol,f.provider['id']))
            with patch.object(agent_runtime,'_send',return_value=payload(protocol,'跳过必查')) as send:
                jid=self.v.start_run(f.pid,cid,{'node_id':'skeleton','sequence':False})['run']['id']; self.v.engine.wait(jid,5)
            run=self.v.get_run(f.pid,cid,jid)['run']; self.assertNotEqual(run['status'],'completed'); self.assertIn('记忆审查',run['error'])
            self.assertEqual(send.call_count,1)
            first=send.call_args.kwargs['messages'][0]
            text=first['parts'][0]['text'] if protocol=='gemini' else first['content']
            packet=json.loads(text.split(tm.LABEL)[1]); self.assertIn('items',packet)
            self.assertIn('叙述视点',text)
            self.assertIn('memory_rules',{(t.get('function') or t)['name'] for t in send.call_args.kwargs['tools']})

    def test_no_room_for_manifest_does_not_reserve_writing_call(self):
        f=self.f; cid=f.service.create_chapter(f.pid,{'title':'无空间','plan':'甲'})['id']
        with patch.object(tm,'PACKET_BYTES',20), patch.object(agent_runtime,'_send') as send:
            jid=self.v.start_run(f.pid,cid,{'node_id':'skeleton','sequence':False})['run']['id']; self.v.engine.wait(jid,5)
        run=self.v.get_run(f.pid,cid,jid)['run']; send.assert_not_called()
        self.assertIn('CONTEXT_TOKEN_BUDGET',run['error']); self.assertEqual(run['calls'],0)

    def test_replay_can_exclude_only_authorized_plan_progress(self):
        f=self.f; s, _, _=self.pack(chapter=6)
        new=f.chapter('按蓝图推进的当章。',3)
        with f.db.read() as c:
            self.assertFalse(tm.current(c,f.pid,s.assembly,{}))
            self.assertTrue(tm.current(c,f.pid,s.assembly,{}, {new}))
        f.cid='chapter-1'; f.decide([r for r in f.items() if r['kind']=='state_change'],'retire')
        with f.db.read() as c: self.assertFalse(tm.current(c,f.pid,s.assembly,{}, {new}))

    def test_local_final_recovery_rejects_retired_assembled_but_unqueried_state(self):
        from novel_studio.v2 import graph
        f=self.f; cid=f.service.create_chapter(f.pid,{'title':'定稿','plan':'甲到渡口'})['id']
        for node in graph.plan_nodes(graph.default_graph(),'skeleton',True)[:-1]:
            text='{"summary":"无问题","issues":[]}' if node in {'actor','judge'} else '甲在岸上。'
            self.v.add_artifact(f.pid,cid,{'node_id':node,'content':text,'expected_revision':self.v.get_workflow(f.pid,cid)['revision']})
        self.v.put_routes({'routes':{'final':{'provider_id':f.provider['id'],'model':'final'}}})
        calls=[('memory.search',{'scope':'history','query':'渡口'}),('memory.character_state',{}),('memory.rules',{})]
        with patch.object(agent_runtime,'_send',side_effect=[payload('openai-chat',calls=calls),payload('openai-chat','不是定稿JSON')]):
            jid=self.v.start_run(f.pid,cid,{'node_id':'final','sequence':False})['run']['id']; self.v.engine.wait(jid,5)
        self.assertIn('INCOMPLETE_FINAL',self.v.get_run(f.pid,cid,jid)['run']['error'])
        f.decide([r for r in f.items() if r['kind']=='state_change'],'retire')
        with patch.object(agent_runtime,'_send') as send, self.assertRaises(ApiError) as err:
            self.v.recover_final(f.pid,cid,jid,{'expected_revision':self.v.get_workflow(f.pid,cid)['revision']})
        send.assert_not_called(); self.assertEqual(err.exception.code,'INPUT_CHANGED')

    def creation_job(self, body, reply):
        f=self.f; first={}; counts=[]
        def send(**kw):
            role=kw['route']['model']; counts.append(role)
            if len(kw['messages'])==1:
                first[role]=json.loads(kw['messages'][0]['content'])
                calls=[('memory.search',{'scope':'history','query':'甲'})] if role=='reader' else [
                    ('memory.search',{'scope':'structured','query':'甲'}),('memory.character_state',{}),('memory.rules',{})]
                return payload('openai-chat',calls=calls)
            return payload('openai-chat',canonical_json(reply))
        with patch.object(agent_runtime,'_send',side_effect=send):
            jid=self.v.creation.start(f.pid,body)['job']['id']
            for _ in range(500):
                with f.db.read() as c: row=self.v.creation._job(c,f.pid,jid)
                if row['status']!='running': break
                time.sleep(.01)
        self.assertEqual(row['status'],'completed',row['error']); self.assertEqual(len(counts),2*len(first))
        return first,json.loads(row['result'])['revision_id']

    def test_planning_review_wire_inputs_and_public_reader(self):
        f=self.f
        first,rid=self.creation_job({'kind':'direction','instruction':'甲在渡口检查钥匙'},creation_contract.demo('direction'))
        self.assertIn('铜匙',canonical_json(first['chief']['task_memory']))
        cid=f.service.create_chapter(f.pid,{'title':'复查','plan':'甲到渡口'})['id']
        with f.db.tx() as c:
            store.insert_artifact(c,project_id=f.pid,chapter_id=cid,node_id='final',content='甲向前一步。',revision=1,
                                  parent_ids=[],stale=False,mode='remote',model='fixture',run_id=None,review=None)
        first,_=self.creation_job({'kind':'review','chapter_id':cid},{'summary':'完成复查','issues':[]})
        for role in ('actor','judge'): self.assertIn('铜匙',canonical_json(first[role]['task_memory']))
        self.assertEqual(set(first['reader']),{'target_prose','disclosed_prose'})
        with f.db.read() as c: self.assertTrue(source_valid(c,rid))
        f.decide([r for r in f.items() if r['kind']=='state_change'],'retire')
        with f.db.read() as c: self.assertFalse(source_valid(c,rid))

    def test_disclosed_prefix_stops_at_pending_without_count_leak(self):
        f=self.f; f.chapter('待复核',2); f.chapter('不可见尾部',3)
        with f.db.tx() as c:
            c.execute('UPDATE chapters SET needs_review=1 WHERE number=2')
            doc=creation_context.disclosed(c,f.pid,4)
        self.assertEqual([r['number'] for r in doc['recent_chapters']],[1]); self.assertEqual(doc['omitted_earlier_chapters'],0)

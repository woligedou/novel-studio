"""T3a：只用隔离 Service 和脚本上游；既检查付费边界，也检查实际发布表。"""
import json
import sqlite3
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.v2 import change_card, extract_schedule as schedule, extract_v2 as ex, scene_memory as sm, perception, presence_rules, propositions
from tests import test_v4_extract_v2 as fx
from tests import test_v5_scene_memory as scene_fx
from tests.test_v5_phase3 import KEY
from tests.helpers import DemoTestCase


def response(value=None): return {'content':json.dumps(value or fx.empty(),ensure_ascii=False),'finish_reason':'stop'}


class SignTests(DemoTestCase):
    def setup_text(self,text):
        ch=self.fresh_chapter(); self.cid=ch['id']; self.service.save_chapter(self.pid,self.cid,dict(content=text,expected_revision=ch['revision']))
        self.payload=self.commit_payload(1,self.check(1),'sign',acknowledge_insufficient=True,acknowledgement_reason='合成测试')
    def sign(self): return self.service.commit_chapter(self.pid,self.cid,self.payload)
    def grant(self): return schedule.manage(self.service.db,self.pid,'create',dict(first_chapter=1,last_chapter=1,total_limit=2,expires_at='2099-01-01T00:00:00Z'))['grant']
    def test_no_grant_commit_success(self):
        self.setup_text('新的合成签收正文。')
        with patch.object(ex.upstream,'chat_completion') as up:
            got=self.sign(); self.assertEqual(got['extract_status']['reason'],'NO_GRANT'); self.assertFalse(got['noop']); up.assert_not_called()
            self.assertEqual(self.sign(),got)
    def test_budget_rejected_before_any_call(self):
        self.setup_text('合成段。'*4001); self.grant()
        with patch.object(ex.upstream,'chat_completion') as up:
            got=self.sign()['extract_status']; self.assertEqual((got['required'],got['remaining'],got['reason']),(3,2,'GRANT_QUOTA')); up.assert_not_called()
        with self.service.db.read() as c: self.assertEqual(tuple(c.execute('SELECT reserved,used FROM v4_extract_grants').fetchone()),(0,0))
    def test_dispatch_exception_does_not_rollback(self):
        self.setup_text('签收不能被调度失败回滚。')
        with patch.object(ex.ExtractV2,'start',side_effect=RuntimeError('合成故障')):
            got=self.sign(); self.assertEqual(got['extract_status']['reason'],'EXTRACT_DISPATCH_FAILED'); self.assertEqual(self.fresh_chapter()['committed_revision'],self.payload['expected_revision'])
    def test_two_actual_attempts_no_recommit_charge(self):
        self.setup_text('合成段。'*2010); self.grant()
        route=dict(mode='remote',provider_name='fixture',model='script',protocol='openai-chat',base_url='http://127.0.0.1:1',api_key='',temperature=0,timeout=1)
        officer=self.service.v2.steward
        with patch.object(officer.providers,'resolve',return_value=route),patch.object(ex.upstream,'chat_completion',return_value=response()) as up:
            got=self.sign(); jid=got['extract_status']['job_id']; self.assertTrue(jid,got)
            for _ in range(300):
                if officer.get_job(self.pid,jid)['job']['status']!='running': break
                time.sleep(.01)
            self.assertEqual(officer.get_job(self.pid,jid)['job']['status'],'completed'); self.assertEqual(self.sign(),got)
            self.payload=self.commit_payload(1,self.check(1),'noop',acknowledge_insufficient=True,acknowledgement_reason='复签'); self.assertTrue(self.sign()['noop']); self.assertEqual(up.call_count,2)


class Extraction(unittest.TestCase):
    def setUp(self):
        self.f=fx.ExtractV2Tests(); self.f.setUp(); self.addCleanup(self.f.doCleanups); self.f.seed_entities('甲乙在渡口。')
    def grant(self,limit=2):
        return schedule.manage(self.f.db,self.f.pid,'create',dict(first_chapter=1,last_chapter=100,total_limit=limit,chapter_limit=limit,expires_at='2099-01-01T00:00:00Z'))['grant']
    def card(self,expanded=False):
        with self.f.db.read() as c: return change_card.card(c,self.f.pid,self.f.cid,expanded=expanded)
    def decide(self,card,g,act,**kw):
        return change_card.decide(self.f.extract,self.f.pid,self.f.cid,dict(source_revision=card['source_revision'],expected_revision=card['revision'],group_id=g['id'],action=act,**kw))
    def test_concurrent_one_job(self):
        f=self.f; self.grant(); gate=threading.Event()
        def call(**kw): gate.wait(5); return response()
        def start(): return f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=1),after_commit=True)
        with patch.object(ex.upstream,'chat_completion',side_effect=call) as up, ThreadPoolExecutor(2) as pool:
            try: a,b=[x.result(10) for x in (pool.submit(start),pool.submit(start))]; self.assertEqual(a['job_id'],b['job_id'])
            finally: gate.set()
            f.wait(a['job_id']); self.assertEqual(up.call_count,1)
    def test_second_timeout_reopen_resume_only(self):
        f=self.f; self.grant(); f.chapter('长段。'*3000,number=2); out=fx.empty(); out['world_rule']=[fx.item('r','长段。',dict(rule='示例',origin='prose'))]
        job,up=f.run_extract(responses=[response(out),TimeoutError('合成超时')]); self.assertEqual((job['status'],up.call_count),('failed',2))
        with f.db.read() as c: self.assertEqual(c.execute('SELECT count(*) FROM v4_extract_candidates WHERE chapter_id=?',(f.cid,)).fetchone()[0],0)
        path=f.service.data_dir; f.service.close()
        with patch.object(ex.upstream,'chat_completion',return_value=response()) as up:
            s=Service(path); self.addCleanup(s.close); officer=s.v2.steward; up.assert_not_called(); args=dict(expected_revision=job['result']['revision'],max_calls=3)
            with self.assertRaises(ApiError) as err: officer.extract_v2.resume(f.pid,job['id'],args)
            self.assertEqual(err.exception.code,'GRANT_QUOTA'); up.assert_not_called()
            schedule.manage(s.db,f.pid,'create',dict(first_chapter=2,last_chapter=2,total_limit=1,chapter_limit=3,expires_at='2099-01-01T00:00:00Z'))
            officer.extract_v2.resume(f.pid,job['id'],args)
            for _ in range(300):
                job=officer.get_job(f.pid,job['id'])['job']
                if job['status']!='running': break
                time.sleep(.01)
            self.assertEqual((job['status'],up.call_count,job['result']['used_calls']),('completed',1,3))
    def group_case(self,n):
        f=self.f; self.grant(); text=''.join(f'普通证据{i}。' for i in range(25))+''.join(f'承诺证据{i}。' for i in range(n)); f.chapter(text,number=2)
        out=fx.empty(); out['state_change']=[fx.item(str(i),f'普通证据{i}。',dict(entity_id='甲',attribute='属性'+str(i),new_value='一',important=True)) for i in range(25)]
        if n: out['thread']=[fx.item('t'+str(i),f'承诺证据{i}。',dict(thread_id='t'+str(i),thread_kind='promise',first_pos=[2,1],action='plant',status='open')) for i in range(n)]
        job,up=f.run_extract(out); self.assertEqual(job['status'],'completed',job['error']); self.assertEqual(up.call_count,1)
        records=f.extract.records(f.pid,f.cid)['records']; self.assertEqual([(r['kind'],r['confirmation_status']) for r in records],[('state_change','unconfirmed')]*25)
        card=self.card(); self.assertEqual((card['group_count'],len(card['groups']),card['raw_count'],card['overflow']),(n,min(8,n),n,max(0,n-8)))
        self.assertEqual(len(self.card(True)['groups']),n); return card
    def test_zero(self): self.assertEqual(self.group_case(0)['message'],'本章没有待决定的关键变化')
    def test_six(self): self.group_case(6)
    def test_partial_edit_of_group(self):
        f=self.f; self.grant(); f.chapter('第一次承诺。又一次承诺。另一件承诺。',number=2); out=fx.empty()
        out['thread']=[fx.item(str(i),q,dict(thread_id=key,thread_kind='promise',first_pos=[2,1],action='plant',status='open')) for i,(q,key) in enumerate([('第一次承诺。','a'),('又一次承诺。','a'),('另一件承诺。','b')])]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed',job['error']); card=self.card(); group,other=card['groups']; self.assertEqual(len(group['items']),2)
        result=self.decide(card,group,'modify_confirm',changes={group['items'][0]['candidate']:{'story_time':'午时'}})
        self.assertEqual([g['status'] for g in result['groups']],['modify_confirm','pending']); self.assertEqual(len(f.extract.records(f.pid,f.cid)['records']),2)
    def test_removed_record_undo(self):
        f=self.f; card=self.group_case(1); self.decide(card,card['groups'][0],'confirm')
        rid=next(r['id'] for r in f.extract.records(f.pid,f.cid)['records'] if r['kind']=='thread')
        f.chapter('改签后的独立正文。',number=2,revision=2,cid=f.cid); job,_=f.run_extract(revision=2); self.assertEqual(job['status'],'completed',job['error'])
        card=self.card(True); g=next(g for g in card['groups'] if g['kind']=='conflict' and g['items'][0]['before']['id']==rid)
        def state():
            with f.db.read() as c: return tuple(c.execute('SELECT confirmation_status,invalidation_status FROM v4_memory_records WHERE id=?',(rid,)).fetchone())
        old=state(); card=self.decide(card,g,'confirm'); self.assertEqual(state()[0],'retired'); self.decide(card,g,'undo'); self.assertEqual(state(),old)
    def test_eleven_and_decisions(self):
        card=self.group_case(11); g=card['groups'][0]; result=self.decide(card,g,'confirm'); self.assertEqual(result['groups'][0]['status'],'confirm')
        with self.assertRaises(ApiError): self.decide(card,g,'reject')
        undone=self.decide(result,g,'undo'); self.assertEqual(undone['groups'][0]['status'],'pending'); result=self.decide(undone,g,'reject'); undone=self.decide(result,g,'undo')
        i=g['items'][0]; updated=self.decide(undone,g,'modify_confirm',changes={i['candidate']:{'story_time':'午时'}}); self.assertEqual(updated['groups'][0]['status'],'modify_confirm')
        self.assertTrue(all(x['status']=='pending' for x in self.card(True)['groups'][1:]))
    def test_host_before_call_and_scene_binding(self):
        f=self.f; self.grant(); f.chapter('第一场\n丙走进门厅。\n---\n独立依据。',number=2)
        with f.db.tx() as c: c.execute('UPDATE projects SET characters=? WHERE id=?',(json.dumps([dict(id='c',name='丙')]),f.pid))
        out=fx.empty(); out['entity']=[fx.item('c','丙走进门厅。',dict(formal_name='丙',entity_type='person',aliases=[]))]; out['state_change']=[fx.item('v','独立依据。',dict(entity_id='丙',attribute='颜色',new_value='青'),99)]
        def call(**kw):
            with f.db.read() as c:
                cards=sm.read_scene_cards(c,f.pid,f.cid); self.assertEqual(len(cards),2); self.assertTrue(perception.read_spans(c,f.pid,cards[0]['scene_id'])); self.assertTrue(sm.read_presence(c,f.pid,cards[0]['scene_id']))
            return response(out)
        with patch.object(ex.upstream,'chat_completion',side_effect=call):
            jid=f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=1))['job']['id']; job=f.wait(jid)
        self.assertEqual(job['status'],'completed',job['error']); self.assertEqual(f.items(False),[])
        with f.db.read() as c:
            d=next(i['data'] for i in f.items() if i['kind']=='state_change'); self.assertEqual((d['scene'],d['scene_id']),(2,sm.read_scene_cards(c,f.pid,f.cid)[1]['scene_id']))

    def lie_case(self,with_intent):
        f=self.f; self.grant(); f.chapter('门锁扣紧。甲故意欺骗乙。甲说：“门开了。”',number=2); out=fx.empty()
        def event(k,q,**extra): return fx.item(k,q,dict(description=q,participants=['甲'],location='渡口',cause_event_id=None,result_event_id=None,assertion='established')|extra)
        out['event']=[event('no','门锁扣紧。',proposition_key=KEY,polarity=-1)]
        if with_intent: out['event'].append(event('intent','甲故意欺骗乙。',deception_target_id='say'))
        out['utterance']=[fx.item('say','“门开了。”',dict(mode='spoken',speaker='甲',listeners=[],original_text='门开了。',proposition_key=KEY,truth_evidence_ids=['no'],deception_evidence_ids=['intent'],is_lie=True))]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed',job['error']); card=self.card(); self.assertEqual([g['kind'] for g in card['groups']],['lie'] if with_intent else [])
        if with_intent:
            self.assertFalse(any(r['kind']=='utterance' for r in f.extract.records(f.pid,f.cid)['records'])); self.decide(card,card['groups'][0],'confirm')
        u=next(r for r in f.extract.records(f.pid,f.cid)['records'] if r['kind']=='utterance'); self.assertEqual((u['payload']['truth'],u['payload']['is_lie']),('false',with_intent))
    def test_lie(self): self.lie_case(True)
    def test_false_not_lie(self): self.lie_case(False)

    def test_presence_rulings_survive_rebuild(self):
        f=self.f; self.grant(); f.chapter('同名走进大厅。甲坐下。\n次日，甲起身。',number=2)
        with f.db.tx() as c:
            c.execute('UPDATE projects SET characters=? WHERE id=?',(json.dumps([dict(id=str(i),name='同名') for i in range(2)]),f.pid))
        job,_=f.run_extract(); self.assertEqual(job['status'],'completed',job['error']); card=self.card(); self.assertEqual(card['raw_count'],2)
        who,cut=card['groups']; sid=who['scene_id']
        with f.db.read() as c: eid=c.execute('SELECT entity_id FROM v4_profile_links WHERE project_id=?',(f.pid,)).fetchone()[0]
        card=self.decide(card,who,'present',entity_id=eid)
        with f.db.tx() as c:
            perception.rebuild(c,f.pid,f.cid); self.assertTrue(any(r['entity_id']==eid and r['certainty']=='confirmed' for r in sm.read_presence(c,f.pid,sid)))
        card=self.decide(card,who,'undo'); card=self.decide(card,who,'absent',entity_id=eid); card=self.decide(card,cut,'cut')
        with f.db.tx() as c:
            perception.rebuild(c,f.pid,f.cid); self.assertTrue(presence_rules.read_transitions(c,f.pid,sid)[0]['confirmed']); self.assertEqual(c.execute('SELECT kind FROM v4_presence_decisions WHERE entity_id=?',(eid,)).fetchone()[0],'absent')
        card=self.decide(card,cut,'undo'); self.decide(card,who,'undo')

    def test_tracked_first_and_reversal_order(self):
        f=self.f; self.grant(); f.chapter('甲的衣衫为白。乙进门。甲当众说：“门开了。”甲的衣衫为青。乙离开。\n次日，风止。',number=2); out=fx.empty()
        with f.db.tx() as c:
            prop=propositions.register(c,f.pid,KEY); propositions.track(c,f.pid,prop,True,1)
        out['state_change']=[fx.item('v'+v,'甲的衣衫为'+v+'。',dict(entity_id='甲',attribute='衣色',new_value=v)) for v in ('白','青')]
        out['utterance']=[fx.item('say','“门开了。”',dict(mode='spoken',speaker='甲',listeners=['乙'],original_text='门开了。',proposition_id=prop))]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed',job['error']); g=self.card()['groups']; self.assertEqual([x['kind'] for x in g],['presence','secret','reversal'])
        self.assertEqual(g[2]['items'][0]['before']['quote'],'甲的衣衫为白。'); self.assertEqual(len(g[1]['people']),1)
    def test_grouping_and_revoked_or_expired(self):
        f=self.f; grant=self.grant(); f.chapter('同名起身。同名落座。',number=2)
        with f.db.tx() as c: c.execute('UPDATE projects SET characters=? WHERE id=?',(json.dumps([dict(id=str(i),name='同名') for i in range(2)]),f.pid))
        j,_=f.run_extract(); card=self.card(); self.assertEqual((card['group_count'],card['raw_count']),(1,2)); schedule.manage(f.db,f.pid,'revoke',{},grant['id']); f.chapter('新章。',number=3)
        with patch.object(ex.upstream,'chat_completion') as up:
            start=lambda:f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=1),after_commit=True)
            self.assertEqual(start()['reason'],'GRANT_REVOKED'); f.chapter('下一章。',number=4)
            schedule.manage(f.db,f.pid,'create',dict(first_chapter=4,last_chapter=4,total_limit=2,expires_at='2000-01-01T00:00:00Z')); self.assertEqual(start()['reason'],'GRANT_EXPIRED'); up.assert_not_called()

    def test_http_api_and_revoke_between_parts(self):
        f=self.f; base=f'/api/v2/projects/{f.pid}'; grants=base+'/extract-grants'
        req=lambda m,path,body={},query='': json.loads(f.api.dispatch(m,path,query,body).body)
        self.assertEqual(req('GET',grants),{'grants':[]}); g=req('POST',grants,dict(first_chapter=1,last_chapter=9,total_limit=2,expires_at='2099-01-01T00:00:00Z'))['grant']
        self.assertEqual((g['chapter_limit'],g['reserved'],g['used']),(2,0,0)); f.chapter('两段。'*2900,number=2)
        def revoke(**kw): req('POST',grants+'/'+g['id']+'/revoke'); return response()
        with patch.object(ex.upstream,'chat_completion',side_effect=revoke) as up:
            job=f.wait(f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=1),after_commit=True)['job_id'])
            self.assertEqual((job['status'],up.call_count,job['result']['used_calls']),('failed',1,1))
        g=req('GET',grants)['grants'][0]; self.assertEqual((g['reserved'],g['used']),(0,1))
        path=base+'/chapters/'+f.cid+'/memory-v2/change-card'; card=req('GET',path,query='expanded=1'); self.assertEqual(card['extract_status']['status'],'failed')
        with self.assertRaises(ApiError) as err: req('POST',path+'/decisions',dict(expected_revision='stale',source_revision=1))
        self.assertEqual(err.exception.code,'CARD_STALE')

    def test_busy_and_same_text_new_revision(self):
        f=self.f; self.grant(); gate=threading.Event(); entered=threading.Event(); f.chapter('同文不再发送。',number=2)
        def hold(**kw): entered.set(); gate.wait(5); return response()
        def start(): return f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=1),after_commit=True)
        with patch.object(ex.upstream,'chat_completion',side_effect=hold) as up:
            try:
                jid=start()['job_id']; self.assertTrue(entered.wait(3)); f.chapter('另一章。',number=3); busy=start(); self.assertEqual((busy['reason'],busy['required']),('STEWARD_BUSY',1))
            finally: gate.set()
            f.wait(jid); f.chapter('同文不再发送。',number=2,revision=2)
            same=f.extract.start(dict(project_id=f.pid,chapter_id=f.cid,expected_revision=2),after_commit=True)
            self.assertEqual((same['reason'],same['job_id'],up.call_count),('SAME_TEXT_NO_RESEND',jid,1))

    def test_later_lie_does_not_backfill(self):
        f=self.f; self.grant(3); f.chapter('甲说：“门开了。”',number=2); out=fx.empty(); out['utterance']=[fx.item('u','“门开了。”',dict(speaker='甲',mode='spoken',listeners=[],original_text='门开了。',proposition_key=KEY))]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed'); u=f.extract.records(f.pid,f.cid)['records'][0]; text='门锁扣紧。甲故意欺骗乙。'; f.chapter(text,number=3); out=fx.empty()
        out['event']=[fx.item(k,q,dict(description=q,participants=['甲'],location='渡口',cause_event_id=None,result_event_id=None,assertion='established')|extra) for k,q,extra in
                      [('no','门锁扣紧。',dict(proposition_key=KEY,polarity=-1)),('i','甲故意欺骗乙。',dict(deception_target_id=u['id']))]]
        job,_=f.run_extract(out); card=self.card(); g,=card['groups']; self.assertEqual(g['kind'],'lie'); card=self.decide(card,g,'confirm')
        with f.db.read() as c:
            self.assertTrue(propositions.read_truth(c,f.pid,u['id'],[3,len(text)])['is_lie']); self.assertEqual(propositions.read_truth(c,f.pid,u['id'],[2,u['char_end']])['truth'],'unknown')
        self.decide(card,g,'undo')
        with f.db.read() as c: self.assertEqual(propositions.read_truth(c,f.pid,u['id'],[3,len(text)])['truth'],'unknown')

    def test_opposite_proposals_neither_auto_publish(self):
        f=self.f; self.grant(); f.chapter('门有了新的颜色。',number=2); out=fx.empty(); out['state_change']=[fx.item(v,'门有了新的颜色。',dict(entity_id='甲',attribute='颜色',new_value=v)) for v in ('红','蓝')]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed'); card=self.card(); self.assertEqual([x['kind'] for x in card['groups']],['conflict','conflict']); self.assertFalse(f.extract.records(f.pid,f.cid)['records'])
        a,b=card['groups']; card=self.decide(card,a,'confirm')
        with self.assertRaisesRegex(ApiError,'相反'): self.decide(card,b,'confirm')
        self.decide(card,a,'undo'); self.assertEqual(f.extract.records(f.pid,f.cid)['records'],[])


class Migration(unittest.TestCase):
    def test_t2b2_fault_near_end(self):
        from novel_studio.v2 import schema
        f=scene_fx.SceneMemoryTests(); f.setUp(); self.addCleanup(f.doCleanups); f.create17()
        with patch.object(schedule,'DDL',()),patch.object(change_card,'DDL',()): schema.ensure_schema(f.db)
        old=f.snapshot()
        with f.db.read() as c: catalog=list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name')))
        with patch.object(change_card,'DDL',(*change_card.DDL,'INVALID DDL')),self.assertRaises(sqlite3.OperationalError): schema.ensure_schema(f.db)
        self.assertEqual(f.snapshot(),old)
        with f.db.read() as c: self.assertEqual(catalog,list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name'))))
        schema.ensure_schema(f.db); fresh=f.snapshot(); self.assertEqual(old,{k:fresh[k] for k in old}); schema.ensure_schema(f.db); self.assertEqual(f.snapshot(),fresh)

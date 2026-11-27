"""T2b-2：真实签收/发布路径、两个独立 SQLite 写连接；全部输入为合成夹具。"""
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from novel_studio.db import Database
from novel_studio.util import canonical_json
from novel_studio.v2 import (extract_grants as grants, extract_v2, memory_v2, perception, presence_rules as presence,
                             propositions as props, protection, scene_memory as sm, schema, structured_memory)
from tests import test_v5_scene_memory as sf, test_v4_extract_v2 as ef

SAMPLE='张三走进大厅。李四把钥匙扔进了河里。王五冷笑一声，说：“凶手是赵六。”李四心想这事不对。\n张三看着他，没有说话。“你撒谎。”张三说。王五转身离开。\n次日，李四回到河边。'
KEY=dict(matter='门案',subject='门',predicate='开启',object='',time='午时')


class Storage(unittest.TestCase):
    def setUp(self):
        self.f=sf.SceneMemoryTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups); self.db=self.f.db

    def sample(self,c,text,names):
        self.f.chapter(c,text)
        c.execute('UPDATE projects SET characters=?',(canonical_json([dict(id=str(i),name=n) for i,n in enumerate(names)]),))
        ids=[r['entity_id'] for r in sm.register_profiles(c,'p')]
        return ids,perception.rebuild(c,'p','c')[0]['scene_id']

    def test_sample(self):
        self.f.setup18()
        with self.db.tx() as c:
            ids,sid=self.sample(c,SAMPLE,['张三','李四','王五']); rows=sm.read_presence(c,'p',sid)
            self.assertEqual({r['entity_id'] for r in rows},set(ids))
            self.assertEqual({r['entity_id'] for r in rows if r['certainty']=='inferred'},{ids[0],ids[2]})
            self.assertEqual(presence.read_transitions(c,'p',sid),[dict(start=SAMPLE.index('次日'),end=SAMPLE.index('次日')+2,cue='次日')])
            self.assertTrue(any(SAMPLE[r['from_char']:r['to_char']]=='“你撒谎。”' and r['entity_id']==ids[0] for r in rows))

    def test_leaving_manual_veto_and_resign(self):
        self.f.setup18(); text='甲走进南门。甲落座。甲离开大厅。甲走入北门。甲坐下。'
        with self.db.tx() as c:
            (eid,),sid=self.sample(c,text,['甲'])
            def groups(): return [(r['from_char'],r['to_char']) for r in sm.read_presence(c,'p',sid) if r['certainty']=='inferred']
            self.assertEqual(groups(),[(0,text.index('大厅')+2),(text.index('甲走入'),len(text)-1)])
            start=text.index('甲落座'); manual=sm.write_presence(c,'p',sid,from_char=start,to_char=start+3,entity_id=eid,mode='onsite',channels=['visible'],evidence='甲落座')
            presence.decide(c,'p',sid,eid,start,start+3,'left'); self.assertEqual(groups(),[(text.index('甲走入'),len(text)-1)])
            rows=sm.read_presence(c,'p',sid); perception.rebuild(c,'p','c'); self.assertEqual(rows,sm.read_presence(c,'p',sid))
            self.assertIn(manual,{r['id'] for r in rows})
            c.execute('UPDATE chapters SET needs_review=1'); self.assertEqual(sm.read_presence(c,'p',sid),[])

    def test_transition_and_channel_barriers(self):
        self.f.setup18(); text='甲进门。\n翌日，甲坐下。甲接起电话。甲起身。乙进门。乙落座。守卫们进门。守卫们落座。'
        with self.db.tx() as c:
            _,sid=self.sample(c,text,['甲','乙','乙']); self.assertFalse(any(r['certainty']=='inferred' for r in sm.read_presence(c,'p',sid)))
            self.assertEqual(presence.read_transitions(c,'p',sid)[0]['cue'],'翌日')
            self.f.chapter(c,'第一场\n甲走进大厅。\n翌日，甲走出大厅。','cx',2)
            card,=perception.rebuild(c,'p','cx'); self.assertEqual(presence.read_transitions(c,'p',card['scene_id']),[])
            self.assertTrue(any(r['certainty']=='inferred' for r in sm.read_presence(c,'p',card['scene_id'])))

    def test_repeated_exit_cannot_bridge(self):
        self.f.setup18(); text='甲进门。甲离开。甲落座。甲离开。甲站起。'
        with self.db.tx() as c:
            _,sid=self.sample(c,text,['甲']); self.assertFalse(any(r['certainty']=='inferred' for r in sm.read_presence(c,'p',sid)))

    def upgrade(self,origin):
        self.f.create17()
        if origin!='17':
            with self.db.tx() as c:
                for stmt in sm.DDL+(perception.DDL if origin=='18b' else ()): c.execute(stmt)
                c.execute("UPDATE meta SET value='18' WHERE key='v2_schema_version'")
        before=self.f.snapshot()
        with self.db.read() as c: catalog=list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name')))
        with patch.object(grants,'DDL',(*grants.DDL,'INVALID DDL')),self.assertRaises(sqlite3.OperationalError): schema.ensure_schema(self.db)
        self.assertEqual(before,self.f.snapshot())
        with self.db.read() as c: self.assertEqual(catalog,list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name'))))
        schema.ensure_schema(self.db); after=self.f.snapshot(); schema.ensure_schema(self.db); self.assertEqual(after,self.f.snapshot())
        before['meta']=sorted(dict(before['meta'],v2_schema_version='18').items(),key=repr)
        self.assertEqual(before,{k:after[k] for k in before}); self.assertEqual(len(after['v4_memory_legacy_map']),55)

    def test_17(self): self.upgrade('17')
    def test_18a(self): self.upgrade('18a')
    def test_18b(self): self.upgrade('18b')

    def test_proposition_identity(self):
        self.f.setup18()
        with self.db.tx() as c:
            first=props.register(c,'p',KEY); self.assertEqual(props.register(c,'p',dict(reversed(list(KEY.items())))),first)
            self.assertNotEqual(props.register(c,'p',KEY,polarity=-1),first)
            self.assertNotEqual(props.register(c,'p',dict(KEY,time='翌日')),first)
            a=props.register(c,'p',local_id='a'); self.assertEqual(a,props.register(c,'p',local_id='a')); self.assertNotEqual(a,props.register(c,'p',local_id='b'))
            self.assertEqual(props.track(c,'p',first,True,1)['revision'],2)
            with self.assertRaises(ValueError): props.track(c,'p',first,False,1)

    def test_quota_lifecycle(self):
        self.f.setup18()
        with self.db.tx() as c:
            self.f.chapter(c,'签收。'); reserve=lambda gid,version='v',**kw: grants.reserve(c,'p',gid,'c',1,version,**kw)
            self.assertEqual(reserve(None)['status'],'denied'); self.assertEqual(reserve(grants.create(c,'p',1,1,2,'2000-01-01T00:00:00Z'))['status'],'denied')
            g=grants.create(c,'p',1,1,2,'2099-01-01T00:00:00Z'); self.assertEqual(reserve(g,required=3),dict(status='denied',reason='quota',required=3,remaining=2))
            one=reserve(g,required=2); self.assertEqual(one,reserve(g,required=2)); self.assertTrue(grants.consume(c,one['key'])); self.assertFalse(grants.consume(c,one['key']))
            self.assertEqual(reserve(g,'v2',required=2)['remaining'],1); two=reserve(g,'v2')
            self.assertEqual(tuple(c.execute('SELECT used,reserved FROM v4_extract_grants WHERE id=?',(g,)).fetchone()),(1,1))
            self.assertTrue(grants.revoke(c,'p',g,1)); self.assertFalse(grants.consume(c,two['key'])); self.assertEqual(reserve(g)['status'],'denied')
            self.assertEqual(tuple(c.execute('SELECT used,reserved FROM v4_extract_grants WHERE id=?',(g,)).fetchone()),(1,0))

    def test_two_connections(self):
        self.f.setup18()
        with self.db.tx() as c:
            self.f.chapter(c,'签收。'); g=grants.create(c,'p',1,1,1,'2099-01-01T00:00:00Z')
        other=Database(self.db.path); self.addCleanup(other.close); barrier=Barrier(2)
        def run(i):
            barrier.wait(timeout=5)
            with (self.db,other)[i].tx() as c: return grants.reserve(c,'p',g,'c',1,'v'+str(i))['status']
        with ThreadPoolExecutor(2) as pool: self.assertCountEqual(pool.map(run,[0,1]),['reserved','denied'])


class Published(unittest.TestCase):
    def setUp(self):
        self.f=ef.ExtractV2Tests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)

    @staticmethod
    def event(k,q,**extra):
        return ef.item(k,q,dict(description='模型对事件的概述',participants=['甲'],location='渡口',cause_event_id=None,result_event_id=None)|extra)

    def test_ordinary_narration_and_negative(self):
        qs=['李四把钥匙扔进了河里。','雨下了一整夜，城门直到天亮才开。','走进大厅','就开门','天亮了。']
        f=self.f; f.seed_entities('甲乙在渡口。'+''.join(qs[:2])+'张三没有走进大厅。如果天晴，就开门。天亮了。'); out=ef.empty()
        out['event']=[self.event(str(i),q,**({'assertion':'established'} if i<4 else {})) for i,q in enumerate(qs)]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed',job)
        records={r['evidence']:r for r in f.extract.records(f.pid,f.cid)['records'] if r['kind']=='event'}
        self.assertEqual([(records[q]['confirmation_status'],records[q]['payload']['assertion']) for q in qs],
                         [('unconfirmed',x) for x in ['established','established','undetermined','undetermined','undetermined']])
        for text,quote,want in [('李四把画像挂上墙。','画像挂上墙','established'),('张三并非走进大厅。','走进大厅','undetermined'),
                                ('即使门开，甲也留下。','甲也留下','undetermined')]:
            a=text.index(quote); self.assertEqual(protection.guard('event',{'assertion':'established'},text,a,a+len(quote),[])['assertion'],want)
        with self.assertRaises(ValueError): protection.guard('event',{'assertion':'非法'},'正文',0,2,[])

    def test_independent_truth_and_reveal(self):
        f=self.f; text='甲乙在渡口。门扇敞开。甲说：“门开了。”乙说：“我也认为门开。”门锁扣紧。'; f.seed_entities(text); out=ef.empty()
        out['event']=[self.event('yes','门扇敞开。',proposition_key=KEY,polarity=1,assertion='established'),
                      self.event('no','门锁扣紧。',proposition_key=KEY,polarity=-1,assertion='established'),
                      self.event('claimed','我也认为门开',proposition_key=KEY,assertion='established')]
        def speech(k,q,ref): return ef.item(k,q,dict(speaker='甲',listeners=[],original_text=q,mode='spoken',proposition='门开',proposition_key=KEY,truth='true',truth_evidence_ids=[ref],is_lie=True))
        out['utterance']=[speech('say','“门开了。”','yes'),speech('repeat','“我也认为门开。”','say')]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed',job)
        records={r['evidence']:r for r in f.extract.records(f.pid,f.cid)['records']}; u=records['“门开了。”']; other=records['“我也认为门开。”']; at=[1,len(text)]
        with f.db.tx() as c:
            self.assertEqual((u['payload']['truth'],other['payload']['truth']),('true','unknown'))
            for bad in (u,other,records['我也认为门开']): self.assertEqual(props.append_truth(c,f.pid,u['id'],at,[bad['id']])['truth'],'unknown')
            later=props.append_truth(c,f.pid,u['id'],at,[records['门锁扣紧。']['id']]); self.assertEqual((later['truth'],later['is_lie']),('false',False))
            self.assertEqual(props.read_truth(c,f.pid,u['id'],[1,u['char_end']])['truth'],'true'); self.assertEqual(props.read_truth(c,f.pid,u['id'],at),later)
            self.assertEqual(set(structured_memory.View(c,f.pid,(2,0)).rows[u['id']]['payload']),{'speaker','listeners','mode','original_text'})
            c.execute("UPDATE v4_memory_records SET invalidation_status='stale' WHERE id=?",(records['门锁扣紧。']['id'],))
            self.assertEqual(props.read_truth(c,f.pid,u['id'],at)['truth'],'unknown')
            c.execute("UPDATE v4_memory_records SET payload=json_remove(payload,'$.truth') WHERE id=?",(other['id'],)); self.assertEqual(props.read_truth(c,f.pid,other['id'],at)['truth'],'unknown')
            with self.assertRaisesRegex(ValueError,'心声'): memory_v2._payload(c,f.pid,'formal','utterance',dict(u['payload'],mode='thought',listeners=[u['payload']['speaker']]))

    def test_deception_requires_evidence_for_this_utterance(self):
        f=self.f; f.seed_entities('甲乙在渡口。甲说：“门开了。”'); out=ef.empty()
        out['utterance']=[ef.item('say','“门开了。”',dict(speaker='甲',listeners=[],original_text='门开了。',mode='spoken',proposition_key=KEY))]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed'); u=next(r for r in f.extract.records(f.pid,f.cid)['records'] if r['kind']=='utterance')
        text='门锁扣紧。甲故意欺骗乙。'; f.chapter(text,number=2); out=ef.empty(); out['event']=[
            self.event('no','门锁扣紧。',proposition_key=KEY,polarity=-1,assertion='established'),
            self.event('intent','甲故意欺骗乙。',deception_target_id=u['id'],assertion='established')]
        job,_=f.run_extract(out); self.assertEqual(job['status'],'completed'); events={r['evidence']:r['id'] for r in f.extract.records(f.pid,f.cid)['records']}
        with f.db.tx() as c:
            no=events['门锁扣紧。']; intent=events['甲故意欺骗乙。']; at=[2,len(text)]
            self.assertFalse(props.append_truth(c,f.pid,u['id'],at,[no],deception_ids=[no])['is_lie'])
            self.assertTrue(props.append_truth(c,f.pid,u['id'],at,[no],deception_ids=[intent])['is_lie'])
            self.assertFalse(props.read_truth(c,f.pid,u['id'],[2,5])['is_lie']); self.assertTrue(props.read_truth(c,f.pid,u['id'],at)['is_lie'])
            self.assertEqual(props.read_truth(c,f.pid,u['id'],[1,u['char_end']])['truth'],'unknown')

    def test_previous_prompt_resume_is_local(self):
        from novel_studio.errors import ApiError
        f=self.f; f.chapter('合成签收。')
        with patch.object(extract_v2,'EXTRACT_V2_PROMPT_VERSION',protection.ASSERTION_EXTRACT_VERSION):
            job,_=f.run_extract(responses=[ValueError('合成暂停')])
        with patch('novel_studio.v2.upstream.chat_completion') as upstream,self.assertRaises(ApiError) as err:
            f.extract.resume(f.pid,job['id'],{'expected_revision':job['result']['revision']})
        self.assertEqual(err.exception.code,'EXTRACT_VERSION_CHANGED'); upstream.assert_not_called()

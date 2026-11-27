"""T2b-1：合成签收快照、真实仓储/确认路径、脚本上游。"""
import json
import sqlite3
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import attribution, extract_v2, memory_v2, perception, protection, scene_memory, schema, structured_memory
from tests import test_v4_extract_v2 as ex_fixture, test_v5_scene_memory as scene_fixture


class ProtectionTests(unittest.TestCase):
    def test_nested_straight_and_multiline(self):
        text='甲说：“外层「内层」\n\n“续行。”\n乙说："直引。"'
        rows=protection.regions(text)
        def at(word):
            return next(r for r in rows if r['start']<=text.index(word)<r['end'])
        self.assertEqual(at('内层')['kind'],'quotation')
        for word in ('外层','续行','直引'): self.assertEqual(at(word)['kind'],'speech')
        self.assertTrue(all(a['end']<=b['start'] for a,b in zip(rows,rows[1:])))

    def test_leads_letters_and_unbalanced(self):
        for lead in ('心想','暗道','暗想','心道'):
            text='林'+lead+'：不可去。门响了。'
            row,tail=protection.regions(text)
            self.assertEqual((text[row['start']:row['end']],row['kind'],row['subject']),('不可去。','thought','林'))
            self.assertEqual(tail['kind'],'doubt')
        for cue in ('信中写道','转述'):
            text='甲'+cue+'：第一句。\n第二句。\n\n叙事。'
            row,=protection.regions(text)
            self.assertEqual(text[row['start']:row['end']],'第一句。\n第二句。')
            self.assertTrue(row['uncertain'])
        for text in ('甲说：“没闭合。','甲说：坏的闭符”。','甲暗想：无句尾'):
            self.assertTrue(any(r['uncertain'] for r in protection.regions(text)))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.f=scene_fixture.SceneMemoryTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.db=self.f.db

    def test_17_atomic_extension(self): self._upgrade(17)

    def test_populated_t2a_18_atomic_extension(self): self._upgrade(18)

    def _upgrade(self,version):
        self.f.create17()
        if version==18:
            with self.db.tx() as c:
                for sql in scene_memory.DDL: c.execute(sql)
                c.execute("UPDATE meta SET value='18' WHERE key='v2_schema_version'")
                c.execute("INSERT INTO v4_memory_entities VALUES('e','p','formal','person','旧名','t')")
                c.execute("INSERT INTO v4_plan_views VALUES('c',4,0,'p','formal','e','[]')")
        before=self.f.snapshot()
        with self.db.read() as c: catalog=list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name')))
        with patch.object(perception,'DDL',(*perception.DDL,'INVALID DDL')),self.assertRaises(sqlite3.OperationalError):
            schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),str(version))
        self.assertEqual(self.f.snapshot(),before)
        with self.db.read() as c: self.assertEqual(list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name'))),catalog)
        schema.ensure_schema(self.db); after=self.f.snapshot(); schema.ensure_schema(self.db)
        self.assertEqual(after,self.f.snapshot())
        before['meta']=sorted(dict(before['meta'],v2_schema_version='18').items(),key=repr)
        self.assertEqual({k:after[k] for k in before},before)
        self.assertEqual(len(after['v4_memory_legacy_map']),55)
        if version==18:
            with self.db.tx() as c:
                c.execute('UPDATE chapters SET revision=5')
                self.assertEqual(scene_memory.resolve_plan_view(c,'p','c',5,1)['holder_id'],'e')

    def test_plan_survives_three_saves_but_not_change_or_change_back(self):
        self.f.setup18()
        with self.db.tx() as c:
            self.f.chapter(c,'签收。'); eid=scene_memory.register_profiles(c,'p')[0]['entity_id']
            self.assertEqual(scene_memory.write_plan_view(c,'p','c',4,0,eid,[])['status'],'ok')
        for rev in (5,6,7):
            with self.db.tx() as c:
                c.execute('UPDATE chapters SET content=?,revision=revision+1',(str(rev),))
                for handle in (4,rev): self.assertEqual(scene_memory.resolve_plan_view(c,'p','c',handle,2)['holder_id'],eid)
        with self.db.tx() as c:
            for rev,plan in [(8,'新版'),(9,'')]:
                c.execute('UPDATE chapters SET plan=?,revision=?',(plan,rev))
                self.assertEqual(scene_memory.resolve_plan_view(c,'p','c',rev,1),{'status':'conflict','reason':'lost_binding'})
            self.assertEqual(scene_memory.write_plan_view(c,'p','c',9,0,eid,[])['status'],'ok')
            self.assertEqual(scene_memory.resolve_plan_view(c,'p','c',9,2)['holder_id'],eid)

    def test_alias_start_and_renamed_profile(self):
        self.f.setup18()
        with self.db.tx() as c:
            self.f.chapter(c,'签收。'); links=scene_memory.register_profiles(c,'p')
            self.assertEqual({r['id'] for r in memory_v2.resolve_entity(c,'p','同名',0)},{r['entity_id'] for r in links})
            c.execute("UPDATE projects SET characters=json_set(characters,'$[0].name','新名')")
            updated=scene_memory.register_profiles(c,'p'); self.assertEqual(updated[0]['entity_id'],links[0]['entity_id'])
            self.assertEqual(memory_v2.resolve_entity(c,'p','新名',1),[])
            self.assertEqual(memory_v2.resolve_entity(c,'p','新名',2)[0]['id'],links[0]['entity_id'])
            scene_memory.register_profiles(c,'p'); self.assertEqual(c.execute('SELECT count(*) FROM v4_memory_aliases').fetchone()[0],3)
            self.assertEqual(c.execute('SELECT count(*) FROM v4_memory_records').fetchone()[0],0)

    def test_attribution_hash_context_and_fallback(self):
        self.f.setup18(); text='邻段。\n“独句。”\n下段。'
        with self.db.tx() as c:
            self.f.chapter(c,text)
            chars=[{'id':'a','name':'甲'}]; c.execute('UPDATE projects SET characters=?',(canonical_json(chars),))
            reviewed=attribution.update(None,text,[dict(anchor='“独句。”',speaker='甲',status='attributed',channel='thought')],chars)
            attribution.bind(c,'p','c',1,text,artifact={'id':'fixture','review':{'attribution':reviewed}})
            def get(): return perception.source_regions(c,'p','c',1,text)[0]
            self.assertEqual((get()['kind'],get()['speaker_id']),('thought','a'))
            c.execute("UPDATE v3_dialogue_bindings SET payload=json_set(payload,'$.attribution.records[0].context_hash','bad')")
            self.assertEqual((get()['kind'],get()['basis'],get()['uncertain']),('speech','stack',True))
            c.execute("UPDATE v3_dialogue_bindings SET content_hash='bad'")
            self.assertEqual(get()['basis'],'stack')

    def test_spans_presence_positive_negative_and_staleness(self):
        self.f.setup18()
        text='甲走进大厅。乙当众说：“丙走进房间。”甲离开大厅。\n乙回忆起丁进门。戊未进门。\n同名进门。守卫们走入院子。\n---\n乙心想：门没锁。灯灭。'
        with self.db.tx() as c:
            self.f.chapter(c,text)
            names=['甲','乙','丙','丁','戊','同名','同名']; c.execute('UPDATE projects SET characters=?',
                (canonical_json([dict(name=v,id=str(i)) for i,v in enumerate(names)]),))
            ids=[r['entity_id'] for r in scene_memory.register_profiles(c,'p')]
            cards=perception.rebuild(c,'p','c'); sid=cards[0]['scene_id']
            rows=scene_memory.read_presence(c,'p',sid)
            self.assertEqual({r['entity_id'] for r in rows if r['certainty']=='confirmed'},set(ids[:2]))
            self.assertEqual({r['candidate_ref'] for r in rows if r['certainty']=='candidate'},{'同名','守卫们'})
            self.assertTrue(any(r['entity_id']==ids[0] and text[r['from_char']:r['to_char']].endswith('离开大厅') for r in rows))
            for card in cards:
                spans=perception.read_spans(c,'p',card['scene_id']); self.assertEqual(spans[0]['start'],card['start'])
                self.assertEqual(spans[-1]['end'],card['end']); self.assertTrue(all(x['end']==y['start'] for x,y in zip(spans,spans[1:])))
            spans=perception.read_spans(c,'p',sid)
            self.assertTrue(any(r['class']=='speech' and r['audience']==['scene:audible'] for r in spans))
            other=perception.read_spans(c,'p',cards[1]['scene_id'])
            self.assertTrue(any(r['class']=='thought' and r['audience']==[ids[1]] for r in other))
            self.assertEqual(other[-1]['class'],'pending')
            for start,end in [(1,3),(cards[0]['end'],len(text)+1)]:
                with self.assertRaises(sqlite3.IntegrityError):
                    c.execute("INSERT INTO v4_perception_spans VALUES('bad','p','formal',?,?,?,'pending','[]','test','fp',1)",(sid,start,end))
            perception.rebuild(c,'p','c'); self.assertEqual(perception.read_spans(c,'p',sid),spans)
            self.assertEqual(scene_memory.read_presence(c,'p',sid),rows)
            c.execute('UPDATE chapters SET committed_revision=2'); self.assertEqual(perception.read_spans(c,'p',sid),[])

    def test_remote_letter_and_overheard_do_not_open_onsite(self):
        self.f.setup18()
        with self.db.tx() as c:
            self.f.chapter(c,'甲在电话里说：“出发。”乙隔门听到响声。甲读了信。')
            c.execute("UPDATE projects SET characters=json_set(characters,'$[0].name','甲','$[1].name','乙')")
            a,b=[r['entity_id'] for r in scene_memory.register_profiles(c,'p')]
            card,=perception.rebuild(c,'p','c'); rows=scene_memory.read_presence(c,'p',card['scene_id'])
            self.assertEqual([(r['entity_id'],r['mode'],r['channels']) for r in rows],
                             [(a,'remote',['remote']),(b,'overheard',['audible']),(a,'received',['letter'])])


class AssertionTests(unittest.TestCase):
    def setUp(self):
        self.f=ex_fixture.ExtractV2Tests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)

    def test_a10_model_merge_confirm_and_fact_filter(self):
        f=self.f; text='甲推门。甲说：“钥匙在井底。”乙暗想：印章已碎。渡口无人。'
        f.seed_entities(text); result=ex_fixture.empty()
        event=lambda key,q: ex_fixture.item(key,q,dict(description=q,participants=['甲'],location='渡口',cause_event_id=None,result_event_id=None,assertion='established'))
        result['event']=[event(k,q) for k,q in [('fact','甲推门。'),('speech','钥匙在井底'),('mind','印章已碎'),('mix','甲说：“钥匙在井底。”')]]
        result['utterance']=[ex_fixture.item('said','“钥匙在井底。”',dict(speaker='甲',listeners=[],original_text='钥匙在井底。',mode='spoken'))]
        q='钥匙在井底'; result['world_rule']=[ex_fixture.item('r',q,dict(rule=q,origin='prose'))]
        result['state_change']=[ex_fixture.item('s',q,dict(entity_id='甲',attribute='位置',new_value='井底'))]
        result['thread']=[ex_fixture.item('t',q,dict(thread_id='th',thread_kind='promise',first_pos=[1,1],action='plant',status='open'))]
        job,up=f.run_extract(result); self.assertEqual(job['status'],'completed',job); self.assertEqual(up.call_count,1)
        items={i['data']['key']:i for i in f.items()}
        self.assertEqual({k:items[k]['data']['payload']['assertion'] for k in ('fact','speech','mind','mix')},
                         {'fact':'established','speech':'claimed','mind':'claimed','mix':'undetermined'})
        f.decide([items['said'],items['speech']]); current=next(i for i in f.items() if i['data']['key']=='speech')
        with self.assertRaisesRegex(ApiError,'确立'):
            f.extract.decide(f.pid,f.cid,{'operations':[f.op(current,'modify_confirm',{'payload':current['data']['payload']|{'assertion':'established'}})]})
        for k in ('r','s','t'):
            self.assertIn('受保护',items[k]['data']['publication_block'])
            with self.assertRaisesRegex(ApiError,'受保护'): f.decide([items[k]])
        records=f.extract.records(f.pid,f.cid)['records']; self.assertEqual([r['evidence'] for r in records if protection.is_established_event(r)],['甲推门。'])
        actual={r['evidence']:r['payload']['assertion'] for r in records if r['kind']=='event'}
        self.assertEqual([actual[q] for q in ('钥匙在井底','印章已碎','甲说：“钥匙在井底。”')],['claimed','claimed','undetermined'])
        old=next(r for r in records if r['evidence']=='甲推门。' and r['kind']=='event'); old['payload'].pop('assertion')
        self.assertFalse(protection.is_established_event(old)); self.assertEqual(protection.assertion(old['payload']),'undetermined')
        with f.db.read() as c:
            view=structured_memory.View(c,f.pid,(2,0)); self.assertIn(old['id'],view.rows)
            self.assertEqual(view.document(view.rows[old['id']])['payload'],old['payload'])
            self.assertEqual(view.query('memory.search',{'query':'established'})['items'],[])

    def test_actual_save_and_old_version_resume(self):
        f=self.f; f.seed_entities();
        with f.db.tx() as c:
            eid=memory_v2.resolve_entity(c,f.pid,'甲',1)[0]['id']
            self.assertEqual(scene_memory.write_plan_view(c,f.pid,f.cid,1,0,eid,[])['status'],'ok')
        for rev in (1,2,3):
            f.service.save_chapter(f.pid,f.cid,dict(expected_revision=rev,content='正文'+str(rev)))
            with f.db.read() as c: self.assertEqual(scene_memory.resolve_plan_view(c,f.pid,f.cid,rev+1,1)['holder_id'],eid)
        f.service.save_chapter(f.pid,f.cid,dict(expected_revision=4,plan='新计划'))
        with f.db.read() as c: self.assertEqual(scene_memory.resolve_plan_view(c,f.pid,f.cid,5,1)['reason'],'lost_binding')
        f.chapter('独立的测试章。',number=2)
        with patch.object(extract_v2,'EXTRACT_V2_PROMPT_VERSION','extract-v2-2026-11-17.1'):
            job,_=f.run_extract(responses=[RuntimeError('合成中断')])
        with patch('novel_studio.v2.upstream.chat_completion') as upstream,self.assertRaises(ApiError) as err:
            f.extract.resume(f.pid,job['id'],{'expected_revision':job['result']['revision']})
        self.assertEqual(err.exception.code,'EXTRACT_VERSION_CHANGED'); upstream.assert_not_called()

    def test_merge_rechecks_forged_saved_part(self):
        f=self.f; f.seed_entities('甲说：“井底有钥匙。”乙在渡口。')
        with f.db.tx() as c:
            src=extract_v2.chapter_source(c,f.pid,f.cid); q='井底有钥匙'; pos=src['text'].index(q)
            p=dict(description=q,participants=['甲'],location='渡口',cause_event_id=None,result_event_id=None,assertion='established')
            extract_v2.merge(c,f.pid,src,[dict(ex_fixture.item('fake',q,p),kind='event',start=pos,end=pos+len(q))])
            saved=memory_v2.read_records(c,f.pid,kind='event'); self.assertEqual(saved[0]['payload']['assertion'],'claimed')

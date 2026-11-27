"""S2 隔离库+脚本上游；绝不连接真实模型或正式 data。"""
from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.util import canonical_json, sha256_text
from novel_studio.v2 import extract_v2 as ex, memory_v2 as mem, schema
from novel_studio.v2.api import V2Api

OUTPUT = Path('E:/codex/s2-extract-v2-20261117')


def empty():
    return dict.fromkeys(ex.CATEGORIES, '无')


def item(key, quote, payload, scene=1):
    return dict(key=key, evidence=quote, scene=scene, story_time=None, story_order=None, payload=payload)


class ExtractV2Tests(unittest.TestCase):
    def setUp(self):
        OUTPUT.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='extract-', dir=OUTPUT)
        self.addCleanup(self.tmp.cleanup)
        self.service = Service(Path(self.tmp.name))
        self.addCleanup(self.service.close)
        self.db = self.service.db
        self.officer = self.service.v2.steward
        self.extract = self.officer.extract_v2
        self.api = V2Api(self.service.v2)
        self.pid = self.service.create_project({'title':'受控提炼'})['id']
        self.provider = self.service.v2.create_provider({'name':'脚本上游','mode':'remote',
            'base_url':'http://127.0.0.1:1/v1','api_key':'isolated-test-secret','protocol':'openai-chat'})['provider']
        self.service.v2.put_routes({'routes':{'steward':{'provider_id':self.provider['id'],'model':'scripted'}}})
        self.cid = None

    def chapter(self, text, number=1, revision=1, cid=None):
        cid = cid or f'chapter-{number}'
        with self.db.tx() as c:
            if not c.execute('SELECT 1 FROM chapters WHERE id=?',(cid,)).fetchone():
                c.execute("INSERT INTO chapters(id,project_id,number,content,revision,draft_hash,committed_revision,updated_at) VALUES(?,?,?,?,?,?,?,'t')",
                          (cid,self.pid,number,text,revision,sha256_text(text),revision))
            else:
                c.execute('UPDATE chapters SET content=?,revision=?,committed_revision=?,needs_review=0 WHERE id=?', (text,revision,revision,cid))
            c.execute("INSERT INTO chapter_versions(id,project_id,chapter_id,number,revision,title,plan,content,annotations,content_hash,extraction,world_revision,commit_id,created_at) "
                      "VALUES(?,?,?,?,?,'','',?,'',?,'complete',0,'commit','t')",(f'{cid}-v{revision}',self.pid,cid,number,revision,text,sha256_text(text)))
        self.cid = cid
        return cid

    def wait(self, jid):
        for _ in range(600):
            job = self.officer.get_job(self.pid,jid)['job']
            if job['status'] != 'running':
                return job
            time.sleep(.01)
        self.fail('受控提炼未结束')

    def run_extract(self, result=None, *, responses=None, revision=1, max_calls=128):
        responses = responses or [{'content':json.dumps(result if result is not None else empty(),ensure_ascii=False), 'finish_reason':'stop','usage':{'total_tokens':7}}]
        with mock.patch('novel_studio.v2.upstream.chat_completion',side_effect=responses) as upstream:
            job = self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,
                                      'expected_revision':revision,'max_calls':max_calls})['job']
            job = self.wait(job['id'])
        return job, upstream

    def items(self, all_items=True):
        return self.extract.checklist(self.pid,self.cid,all_items=all_items)['items']

    def op(self, candidate, action='confirm', changes=None):
        op = {'id':candidate['id'],'action':action,'expected_revision':candidate['revision']}
        if changes is not None:
            op['changes'] = changes
        return op

    def decide(self, candidates, action='confirm'):
        return self.extract.decide(self.pid,self.cid,{'operations':[self.op(c,action) for c in candidates]})

    def seed_entities(self, text='甲在门前。乙站在岸边。渡口灯亮。'):
        self.chapter(text)
        with self.db.tx() as c:
            src = ex.chapter_source(c,self.pid,self.cid)
            for name,typ,quote in [('甲','person','甲'),('乙','person','乙'),('渡口','place','渡口')]:
                raw = item(name,quote,{'entity_type':typ,'formal_name':name,'aliases':[]})
                raw.update(start=text.index(quote),end=text.index(quote)+len(quote))
                eid = mem.register_entity(c,self.pid,typ,name,narrative_pos=(1,1),source=ex.source_for(src,raw),
                                          extraction_version='fixture',confirmation_status='confirmed')
                c.execute("UPDATE v4_memory_records SET invalidation_status='valid' WHERE json_extract(payload,'$.entity_id')=?",(eid,))

    def seven(self):
        text='甲来到渡口。乙回答：“门已开。”甲终于知道门开了。甲收起铜匙。岸上传来夜钟，今夜潮门不落。'
        self.chapter(text)
        result=empty()
        result['entity']=[item('a','甲来到渡口。',{'entity_type':'person','formal_name':'甲','aliases':[]}),
                          item('b','乙回答：',{'entity_type':'person','formal_name':'乙','aliases':[]}),
                          item('p','渡口',{'entity_type':'place','formal_name':'渡口','aliases':[]})]
        result['event']=[item('ev','甲来到渡口。',{'description':'甲到达','participants':['a'],'location':'p','cause_event_id':None,'result_event_id':None})]
        result['utterance']=[item('say','乙回答：“门已开。”',{'speaker':'b','listeners':['a'],'original_text':'门已开。','mode':'spoken'})]
        result['cognition']=[item('know','甲终于知道门开了。',{'holder':'a','proposition':'门开了','attitude':'known','channel':'乙告知','source_event_id':None,'source_utterance_id':'say'})]
        result['state_change']=[item('state','甲收起铜匙。',{'entity_id':'a','attribute':'持有物','new_value':'铜匙'})]
        result['thread']=[item('th','岸上传来夜钟',{'thread_id':'th','thread_kind':'suspense','first_pos':[1,1],'action':'plant','status':'open'})]
        result['world_rule']=[item('rule','今夜潮门不落。',{'rule':'今夜潮门不落','origin':'prose'})]
        return result

    def test_short_empty_explicit_none_one_call_and_logs(self):
        self.chapter('雨落到河面。')
        job,up=self.run_extract()
        self.assertEqual(job['status'],'completed',job)
        self.assertTrue(job['result']['complete'])
        self.assertEqual(up.call_count,1)
        self.assertEqual(self.items(),[])
        self.assertEqual(job['result']['parts'][0]['raw'],json.dumps(empty(),ensure_ascii=False))
        logs=self.service.v2.logs(run_id=job['id'])['logs']
        self.assertEqual(logs[0]['usage'],{'total_tokens':7})
        self.assertIn(ex.EXTRACT_V2_PROMPT_VERSION,up.call_args.kwargs['prompt'])

    def test_two_local_e1_and_cross_block_speech_replay(self):
        base=self.seven()
        with self.db.read() as conn:
            src=ex.chapter_source(conn,self.pid,self.cid)
            mid=src['text'].index('甲终于'); first,second=empty(),empty()
            first.update(entity=base['entity'],event=[dict(base['event'][0],key='E1')],utterance=base['utterance'])
            def part(a,b,raw,index):
                return dict(start=a,end=b,status='completed',raw=canonical_json(raw),prior_hash=sha256_text(canonical_json(index)))
            a=part(0,mid,first,[])
            _,index=ex.chapter_items(conn,self.pid,src,[a],multipart=True)
            refs={r['kind']:r['ref'] for r in index}
            second['event']=[item('E1','甲收起铜匙。',dict(base['event'][0]['payload'],participants=['甲'],location='渡口',cause_event_id=refs['event']))]
            second['cognition']=[dict(base['cognition'][0],payload=dict(base['cognition'][0]['payload'],holder='甲',source_event_id='E1',source_utterance_id=refs['utterance']))]
            b=part(mid,len(src['text']),second,index)
            rows,_=ex.chapter_items(conn,self.pid,src,[a,b],multipart=True)
            events=[e for e in rows if e['kind']=='event']; k=next(e for e in rows if e['kind']=='cognition')
            self.assertNotEqual(events[0]['key'],events[1]['key']); self.assertEqual(events[1]['payload']['cause_event_id'],events[0]['key'])
            self.assertEqual(k['payload']['source_event_id'],events[1]['key']); self.assertEqual(k['payload']['source_utterance_id'],refs['utterance'])
            self.assertEqual(k['evidence'],base['cognition'][0]['evidence'])
            new,_=ex.chapter_items(conn,self.pid,dict(src,revision=2),[a,b],multipart=True,input_revision=1)
            self.assertIn(':2:',next(e for e in new if e['kind']=='cognition')['payload']['source_utterance_id'])
            with self.assertRaisesRegex(ValueError,'索引'): ex.chapter_items(conn,self.pid,src,[a,dict(b,prior_hash='broken')],multipart=True)
            second['cognition'][0]['payload']['holder']='a'
            with self.assertRaisesRegex(ValueError,'跨块局部键'):
                ex.chapter_items(conn,self.pid,src,[a,part(mid,len(src['text']),second,index)],multipart=True)

    def test_seven_categories_confirmation_barrier_and_automatic_release(self):
        result=self.seven()
        job,up=self.run_extract(result)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual({i['kind'] for i in self.items()},set(ex.CATEGORIES))
        self.assertEqual(self.extract.records(self.pid,self.cid)['records'],[])
        checklist=self.items(False)
        self.assertEqual({i['kind'] for i in checklist},ex.KEY_KINDS)
        self.decide([i for i in checklist if i['kind']=='entity'])
        records=self.extract.records(self.pid,self.cid)['records']
        self.assertEqual({r['kind'] for r in records},{'entity','event','utterance'})
        self.assertEqual({r['confirmation_status'] for r in records if r['kind']!='entity'},{'unconfirmed'})
        for kind in ('state_change','cognition','thread','world_rule'):
            self.decide([i for i in self.items() if i['kind']==kind])
        records=self.extract.records(self.pid,self.cid)['records']
        self.assertEqual({r['kind'] for r in records},set(ex.CATEGORIES))
        self.assertEqual(up.call_count,1,'作者确认不调用模型')
        for r in records:
            self.assertEqual(r['evidence'],self.service.get_chapter(self.pid,self.cid)['chapter']['content'][r['char_start']:r['char_end']])
            self.assertIsNone(r['story_order'])
        before = {r['id'] for r in records}
        repeated = copy.deepcopy(result)
        changes = {'a':'a2','b':'b2','p':'p2','ev':'event2','say':'utterance2','know':'c2','state':'s2','th':'thread2','rule':'rule2'}
        for category in ex.CATEGORIES:
            for entry in repeated[category]:
                entry['key'] = changes[entry['key']]
                for field in ('entity_id','holder','speaker','location','cause_event_id','result_event_id','source_event_id','source_utterance_id','thread_id'):
                    if field in entry['payload']:
                        entry['payload'][field] = changes.get(entry['payload'][field],entry['payload'][field])
                for field in ('participants','listeners'):
                    if field in entry['payload']:
                        entry['payload'][field] = [changes.get(x,x) for x in entry['payload'][field]]
        job,_ = self.run_extract(repeated)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual({r['id'] for r in self.extract.records(self.pid,self.cid)['records']},before)

    def test_missing_category_json_truncation_length_empty_array_and_item_limit(self):
        self.chapter('雨落到河面。')
        cases=[empty() | {'event':[]}, {'entity':'无'}, '{"entity":', empty()|{'world_rule':[{}]*101}]
        responses=[{'content':json.dumps(x) if isinstance(x,dict) else x} for x in cases]
        responses.append({'content':json.dumps(empty()),'finish_reason':'length'})
        for response in responses:
            with self.subTest(response=response):
                job,up=self.run_extract(responses=[response])
                self.assertEqual(job['status'],'failed',job)
                self.assertFalse(job['result']['complete'])
                self.assertNotEqual(job['result']['parts'][0]['status'],'completed')
                self.assertEqual(up.call_count,1)

    def test_actual_upstream_length_error_keeps_raw_usage(self):
        self.chapter('雨落到河面。')
        exc=ApiError('AI_REMOTE_ERROR','截断',details={'content':'{"event":','finish_reason':'length','usage':{'total_tokens':9}})
        job,up=self.run_extract(responses=[exc])
        self.assertEqual(job['status'],'failed')
        self.assertEqual(job['result']['parts'][0]['raw'],'{"event":')
        self.assertEqual(self.service.v2.logs(run_id=job['id'])['logs'][0]['usage'],{'total_tokens':9})

    def test_long_split_offsets_and_no_sentence_break(self):
        text=('很长的一句。'*1100)+'\n\n***\n\n'+('另一处叙述。'*1100)+'末尾唯一证据。'
        self.chapter(text)
        parts=ex.split_chapter(text)
        responses=[]
        for part in parts:
            r=empty()
            if part['end']==len(text):
                r['world_rule']=[item('rule','末尾唯一证据。',{'rule':'示例规则','origin':'prose'},2)]
            responses.append({'content':json.dumps(r,ensure_ascii=False)})
        job,up=self.run_extract(responses=responses)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual(up.call_count,len(parts))
        self.assertEqual(''.join(text[p['start']:p['end']] for p in parts),text)
        for p in parts:
            self.assertLessEqual(p['end']-p['start'],8000)
            if p['end']<len(text):
                self.assertRegex(text[:p['end']].rstrip().rstrip('*').rstrip(),r'[。！？]$')
        c=self.items()[0]
        self.assertEqual(c['data']['start'],text.index('末尾唯一证据。'))
        self.assertEqual(c['data']['end'],len(text))
        self.assertEqual(c['data']['scene'],2)

    def test_long_sentence_rejected_without_call(self):
        self.chapter('甲'*8001+'。')
        with mock.patch('novel_studio.v2.upstream.chat_completion') as up:
            with self.assertRaises(ApiError) as err:
                self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})
        self.assertEqual(err.exception.code,'EXTRACT_UNSPLITTABLE')
        up.assert_not_called()

    def test_resume_only_failed_parts_and_source_fingerprint_rejected(self):
        self.chapter('甲。'*5000)
        job,up=self.run_extract(responses=[{'content':json.dumps(empty())},RuntimeError('受控失败')])
        self.assertEqual(job['status'],'failed')
        self.assertEqual([p['status'] for p in job['result']['parts']],['completed','failed'])
        with mock.patch('novel_studio.v2.upstream.chat_completion',return_value={'content':json.dumps(empty())}) as up:
            self.extract.resume(self.pid,job['id'],{'expected_revision':job['result']['revision'],'max_calls':3})
            done=self.wait(job['id'])
        self.assertEqual(done['status'],'completed',done)
        self.assertEqual(up.call_count,1)
        self.assertEqual(done['result']['used_calls'],3)
        failed,_=self.run_extract(responses=[RuntimeError('再次受控失败')])
        self.chapter('替换后的正文。',revision=2,cid=self.cid)
        with self.assertRaises(ApiError) as err:
            self.extract.resume(self.pid,failed['id'],{'expected_revision':failed['result']['revision']})
        self.assertEqual(err.exception.code,'EXTRACT_SOURCE_CHANGED')

    def test_legacy_checkpoint_replays_completed_prefix_locally(self):
        self.chapter('甲。'*5000)
        job,_ = self.run_extract(responses=[{'content':json.dumps(empty())}, RuntimeError('中断')])
        legacy = job['result']
        saved_raw = legacy['parts'][0]['raw']
        legacy['extraction_version'] = ex.protection.TRUTH_EXTRACT_VERSION
        legacy.pop('reference_contract')
        legacy.pop('coordinate')
        for part in legacy['parts']:
            part.pop('prior_hash',None)
        with self.db.tx() as conn:
            conn.execute('UPDATE v2_steward_jobs SET result=? WHERE id=?',(canonical_json(legacy),job['id']))
        with mock.patch.object(ex.upstream,'chat_completion',return_value={'content':json.dumps(empty())}) as up:
            self.extract.resume(self.pid,job['id'],{'expected_revision':legacy['revision'],'max_calls':3})
            done = self.wait(job['id'])
        self.assertEqual(done['status'],'completed',done)
        self.assertEqual(up.call_count,1)
        self.assertEqual(done['result']['parts'][0]['raw'],saved_raw)
        self.assertEqual(done['result']['reference_contract'],'part-local-v1')

    def test_cancel_during_request_preserves_raw_no_publication(self):
        self.chapter('雨落到河面。')
        entered,release=threading.Event(),threading.Event()
        def response(**kw):
            entered.set()
            release.wait(5)
            return {'content':json.dumps(empty()),'usage':{'total_tokens':3}}
        with mock.patch('novel_studio.v2.upstream.chat_completion',side_effect=response) as up:
            jid=self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})['job']['id']
            self.assertTrue(entered.wait(3))
            job=self.officer.get_job(self.pid,jid)['job']
            self.officer.cancel(jid,{'project_id':self.pid,'expected_revision':job['result']['revision']})
            release.set()
            done=self.wait(jid)
        self.assertEqual(done['status'],'cancelled')
        self.assertFalse(done['result']['complete'])
        self.assertIn('raw',done['result']['parts'][0])
        self.assertEqual(up.call_count,1)

    def test_quote_discard_reasons_and_unicode_offsets(self):
        text='😀渡口。重复。重复。唯一规则。'
        self.chapter(text)
        r=empty()
        r['world_rule']=[item('x','不存在',{'rule':'无','origin':'prose'}),item('y','重复。',{'rule':'重','origin':'prose'}),
                         item('z','唯一规则。',{'rule':'唯一','origin':'prose'})]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual({d['reason'] for d in job['result']['discarded']},{'quote_not_found','quote_ambiguous'})
        self.assertEqual(len(self.items()),1)
        self.assertEqual(self.items()[0]['data']['start'],text.index('唯一规则。'))

    def test_alias_closed_range_and_repeated_extraction_idempotent(self):
        self.seed_entities()
        with self.db.tx() as c:
            eid=mem.resolve_entity(c,self.pid,'甲',1)[0]['id']
            mem.add_alias(c,self.pid,eid,'青衣',1,1)
            mem.add_alias(c,self.pid,eid,'新名',2,None)
        r=empty()
        r['state_change']=[item('s','甲在门前。',{'entity_id':'青衣','attribute':'位置','new_value':'门前'})]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        self.decide(self.items())
        again,_=self.run_extract(r)
        self.assertEqual(again['status'],'completed',again)
        self.assertEqual(len(self.items()),1)
        with self.db.read() as c:
            states=mem.read_records(c,self.pid,kind='state_change')
            self.assertEqual(len(states),1)
            self.assertEqual(states[0]['payload']['entity_id'],eid)
            self.assertEqual(mem.resolve_entity(c,self.pid,'青衣',2),[])
            self.assertEqual(mem.resolve_entity(c,self.pid,'新名',1),[])

    def test_existing_entity_alias_suggestion_becomes_state_candidate(self):
        self.seed_entities()
        r=empty()
        r['entity']=[item('a','甲在门前。',{'entity_type':'person','formal_name':'甲','aliases':[
            {'alias':'新名','start_chapter':2,'end_chapter':None}]})]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        checklist=self.items(False)
        self.assertEqual([i['kind'] for i in checklist],['state_change'])
        with self.db.read() as c:self.assertEqual(mem.resolve_entity(c,self.pid,'新名',2),[])
        self.decide(checklist)
        with self.db.read() as c:self.assertEqual(len(mem.resolve_entity(c,self.pid,'新名',2)),1)

    def test_conflict_both_evidence_and_revision_diff_stale(self):
        self.seed_entities()
        r=empty()
        r['state_change']=[item('s','甲在门前。',{'entity_id':'甲','attribute':'位置','new_value':'门前'})]
        job,_=self.run_extract(r)
        self.decide(self.items())
        r['state_change'][0]['payload']['new_value']='岸边'
        job,_=self.run_extract(r)
        conflicts=[i for i in self.items() if i['status']=='pending']
        self.assertEqual(len(conflicts),1)
        self.assertEqual(conflicts[0]['data']['relations'][0]['relation'],'conflict')
        self.assertEqual(conflicts[0]['data']['relations'][0]['record']['payload']['new_value'],'门前')
        self.assertEqual(conflicts[0]['data']['evidence'],'甲在门前。')
        self.chapter('甲在岸边。乙站在岸边。渡口灯亮。',revision=2,cid=self.cid)
        self.assertTrue(all(i['invalidation_status']=='stale' for i in self.items()))
        r['state_change'][0]['evidence']='甲在岸边。'
        job,_=self.run_extract(r,revision=2)
        self.assertEqual(job['status'],'completed',job)
        current=next(i for i in self.items() if i['invalidation_status']=='valid' and not i['data'].get('removed_record'))
        # 旧实体也依赖改签章，因此新提炼先产生实体确认，再解开状态引用。
        self.assertEqual(current['status'],'pending')
        self.assertEqual(current['data']['relations'][0]['relation'],'revision_diff')

    def test_three_key_classes_modify_reject_retire_and_concurrency(self):
        result=self.seven()
        job,_=self.run_extract(result)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        for kind in ('state_change','cognition','thread'):
            c=next(i for i in self.items() if i['kind']==kind)
            self.extract.decide(self.pid,self.cid,{'operations':[self.op(c,'modify_confirm',{'story_time':'第一夜','story_order':1})]})
            confirmed=next(i for i in self.items() if i['id']==c['id'])
            self.assertEqual(confirmed['status'],'confirmed')
            with self.assertRaises(ApiError) as stale:
                self.decide([c])
            self.assertEqual(stale.exception.code,'EXTRACT_REVISION')
            self.decide([confirmed],'retire')
            retired=next(i for i in self.items() if i['id']==c['id'])
            with self.assertRaises(ApiError):
                self.decide([retired])
        rule=next(i for i in self.items() if i['kind']=='world_rule')
        self.decide([rule],'reject')
        self.assertEqual(next(i for i in self.items() if i['id']==rule['id'])['status'],'rejected')
        with self.db.read() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM v4_extract_decisions').fetchone()[0],10)

    def test_key_classes_reject_history_kept(self):
        r=self.seven()
        job,_=self.run_extract(r)
        targets=[i for i in self.items() if i['kind'] in {'state_change','cognition','thread'}]
        self.decide(targets,'reject')
        rejected=[i for i in self.items() if i['kind'] in {'state_change','cognition','thread'}]
        self.assertEqual({i['status'] for i in rejected},{'rejected'})
        self.assertEqual(len(rejected),3)
        self.assertEqual(self.extract.records(self.pid,self.cid)['records'],[])

    def test_alias_change_requires_state_confirmation_and_retire_restores(self):
        self.seed_entities()
        with self.db.read() as c:
            eid=mem.resolve_entity(c,self.pid,'甲',1)[0]['id']
            alias_id=c.execute('SELECT id FROM v4_memory_aliases WHERE entity_id=? AND alias=?',(eid,'甲')).fetchone()[0]
        r=empty()
        r['state_change']=[item('rename','甲在门前。',{'entity_id':'甲','attribute':'aliases','new_value':[
            {'alias_id':alias_id,'alias':'甲','start_chapter':1,'end_chapter':1},
            {'alias':'新名','start_chapter':2,'end_chapter':None}]})]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        with self.db.read() as c:self.assertEqual(mem.resolve_entity(c,self.pid,'新名',2),[])
        self.decide(self.items())
        with self.db.read() as c:
            self.assertEqual(mem.resolve_entity(c,self.pid,'甲',2),[])
            self.assertEqual(mem.resolve_entity(c,self.pid,'新名',2)[0]['id'],eid)
        self.decide(self.items(),'retire')
        with self.db.read() as c:
            self.assertEqual(mem.resolve_entity(c,self.pid,'甲',2)[0]['id'],eid)
            self.assertEqual(mem.resolve_entity(c,self.pid,'新名',2),[])

    def test_new_name_missing_entity_category_becomes_candidate(self):
        self.chapter('甲在门前等候。')
        r=empty()
        r['state_change']=[item('wait','甲在门前等候。',{'entity_id':'甲','attribute':'位置','new_value':'门前'})]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        entity=next(i for i in self.items() if i['kind']=='entity')
        self.assertEqual(entity['status'],'pending')
        self.assertEqual(entity['data']['payload']['formal_name'],'甲')
        self.assertEqual(self.extract.records(self.pid,self.cid)['records'],[])

    def test_cognition_conflict_both_attitudes_kept(self):
        r=self.seven()
        self.run_extract(r)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        self.decide([i for i in self.items() if i['kind']=='cognition'])
        r['cognition'][0]['payload']['attitude']='belief'
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)
        candidate=next(i for i in self.items() if i['kind']=='cognition' and i['status']=='pending')
        self.assertEqual(candidate['data']['relations'][0]['record']['payload']['attitude'],'known')
        self.assertEqual(candidate['data']['payload']['attitude'],'belief')

    def test_thought_listener_validation_and_explicit_empty_categories(self):
        r=self.seven()
        r['utterance'][0]['payload']['mode']='thought'
        failed,up=self.run_extract(r)
        self.assertEqual(failed['status'],'failed')
        self.assertEqual(up.call_count,1)
        r['utterance'][0]['payload']['listeners']=[]
        job,_=self.run_extract(r)
        self.assertEqual(job['status'],'completed',job)

    def test_recommit_deleted_confirmed_items_produces_diff_not_fake_quote(self):
        r=self.seven()
        job,_=self.run_extract(r)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        event=next(i for i in self.items() if i['kind']=='event')
        self.decide([event])
        old_record=next(i for i in self.items() if i['id']==event['id'])['record_id']
        self.chapter('这一章已全部重写。',revision=2,cid=self.cid)
        job,_=self.run_extract(revision=2)
        self.assertEqual(job['status'],'completed',job)
        removed=next(i for i in self.items(False) if i['data'].get('removed_record')==old_record)
        self.assertEqual(removed['status'],'pending')
        self.assertEqual(removed['data']['relations'][0]['relation'],'removed_or_unmatched')
        self.assertEqual(self.extract.records(self.pid,self.cid)['records'],[])
        self.decide([removed])
        with self.db.read() as c:
            self.assertEqual(c.execute('SELECT confirmation_status FROM v4_memory_records WHERE id=?',(old_record,)).fetchone()[0],'retired')

    def test_recommit_reconfirm_entity_preserves_stable_id(self):
        r=self.seven()
        self.run_extract(r)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        old={i['data']['payload']['formal_name']:i['data']['entity_id'] for i in self.items() if i['kind']=='entity'}
        text=self.service.get_chapter(self.pid,self.cid)['chapter']['content']+'风停了。'
        self.chapter(text,revision=2,cid=self.cid)
        job,_=self.run_extract(r,revision=2)
        self.assertEqual(job['status'],'completed',job)
        entities=[i for i in self.items() if i['kind']=='entity' and i['invalidation_status']=='valid' and not i['data'].get('removed_record')]
        self.assertEqual(len(entities),3)
        self.decide(entities)
        for i in self.items():
            if i['kind']=='entity' and i['invalidation_status']=='valid' and not i['data'].get('removed_record'):
                self.assertEqual(i['data']['entity_id'],old[i['data']['payload']['formal_name']])

    def test_direct_dependency_stale_on_entity_retirement(self):
        r=self.seven()
        self.run_extract(r)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        self.decide([i for i in self.items() if i['kind']=='cognition'])
        entity=next(i for i in self.items() if i['kind']=='entity' and i['data']['payload']['formal_name']=='甲')
        self.decide([entity],'retire')
        with self.db.read() as c:
            records=mem.read_records(c,self.pid)
            self.assertEqual({r['invalidation_status'] for r in records if r['kind'] in {'event','cognition','utterance'}},{'stale'})

    def test_three_protocols_real_decoder_with_shared_controlled_payload(self):
        from tests.test_v3_memory_coverage import payload
        self.chapter('雨落到河面。')
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                self.service.v2.update_provider(self.provider['id'],{'protocol':protocol})
                with mock.patch('novel_studio.v2.upstream._request_json',return_value=(payload(protocol,json.dumps(empty())),.01)) as request:
                    job=self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})['job']
                    job=self.wait(job['id'])
                self.assertEqual(job['status'],'completed',job)
                self.assertEqual(request.call_count,1)
                wire=json.loads(request.call_args.args[0].data)
                self.assertNotIn('tools',wire)

    def test_batch_invalid_last_operation_rolls_back_prior_confirmation(self):
        self.seven()
        r=empty()
        r['world_rule']=[item('r','今夜潮门不落。',{'rule':'不落','origin':'prose'})]
        self.run_extract(r)
        candidate=self.items()[0]
        ops=[self.op(candidate),{'id':'missing','expected_revision':0,'action':'confirm'}]
        with self.assertRaises(ApiError):
            self.extract.decide(self.pid,self.cid,{'operations':ops})
        self.assertEqual(self.items()[0]['status'],'pending')
        self.assertEqual(self.extract.records(self.pid,self.cid)['records'],[])

    def test_legacy_confirm_after_schema15_incrementally_maps_new_history(self):
        self.service.update_project(self.pid,{'world':'渡口夜间禁止通航。'})
        entry={'kind':'fact','holder':'author','state':'known','text':'夜间禁止通航','source':'world','evidence':'渡口夜间禁止通航。'}
        from tests.helpers import classified_entry
        entry=classified_entry(entry,'initial')
        with mock.patch('novel_studio.v2.upstream.chat_completion',return_value={'content':json.dumps({'entries':[entry]},ensure_ascii=False)}):
            # 复用旧业务夹具的真实记忆读取，S2 不降低旧岗位审查。
            from tests.helpers import legacy_mock_runtime
            from novel_studio.v2 import agent_runtime
            real=agent_runtime.complete
            with mock.patch.object(agent_runtime,'complete',side_effect=lambda **kw:legacy_mock_runtime(real,**kw)):
                jid=self.officer.start({'kind':'initial','project_id':self.pid})['job']['id']
                job=self.wait(jid)
        self.assertEqual(job['status'],'completed',job)
        self.officer.adopt(jid,{'confirm':True,'entries':[entry]})
        with self.db.read() as c:
            records=mem.read_records(c,self.pid)
            self.assertEqual(len(records),1)
            self.assertEqual(records[0]['confirmation_status'],'confirmed')
            self.assertEqual(records[0]['payload']['legacy_entry'],entry)

    def test_live_source_changes_during_response_refuses_publication(self):
        self.chapter('雨落到河面。')
        def changed(**kw):
            self.chapter('现在是晴天。',revision=2,cid=self.cid)
            return {'content':json.dumps(empty())}
        with mock.patch('novel_studio.v2.upstream.chat_completion',side_effect=changed) as up:
            jid=self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})['job']['id']
            job=self.wait(jid)
        self.assertEqual(job['status'],'failed')
        self.assertEqual(job['result']['error_code'],'EXTRACT_SOURCE_CHANGED')
        self.assertEqual(up.call_count,1)

    def test_host_limits_duplicate_json_keys_and_budget_resume(self):
        self.chapter('雨落到河面。')
        src={'text':'雨落到河面。','number':1}
        part={'start':0,'end':len(src['text'])}
        repeated='{"entity":"无","entity":"无","event":"无","state_change":"无","cognition":"无","utterance":"无","thread":"无","world_rule":"无"}'
        with self.assertRaises(ValueError):ex.validate_output(repeated,'stop',src,part)
        with self.assertRaises(ValueError):
            ex.validate_output(json.dumps({k:[{}]*100 for k in ex.CATEGORIES}),'stop',src,part)
        with self.db.tx() as c:
            with self.assertRaises(ValueError):ex.merge(c,self.pid,ex.chapter_source(c,self.pid,self.cid),[{'kind':'world_rule','payload':{}}]*2001)
        job,_=self.run_extract(responses=[RuntimeError('受控失败')],max_calls=1)
        with mock.patch('novel_studio.v2.upstream.chat_completion') as up:
            with self.assertRaises(ApiError) as err:
                self.extract.resume(self.pid,job['id'],{'expected_revision':job['result']['revision']})
        self.assertEqual(err.exception.code,'EXTRACT_BUDGET')
        up.assert_not_called()

    def test_automatic_confirm_modify_reject_and_invalid_evidence_rolls_back_batch(self):
        self.seven()
        # seven 已创建正文，使用同一份响应避免重建签收版本。
        r=empty()
        r['world_rule']=[item('rule','今夜潮门不落。',{'rule':'不落','origin':'prose'})]
        job,_=self.run_extract(r)
        candidate=self.items()[0]
        with self.assertRaises(ApiError):
            self.extract.decide(self.pid,self.cid,{'operations':[self.op(candidate,'modify_confirm',{'evidence':'不存在'})]})
        self.assertEqual(self.items()[0]['revision'],candidate['revision'])
        self.decide([candidate],'reject')

    def test_unconfirmed_author_actions_and_dependencies_retired(self):
        r=self.seven()
        job,_=self.run_extract(r)
        self.decide([i for i in self.items() if i['kind']=='entity'])
        event=next(i for i in self.items() if i['kind']=='event')
        self.assertEqual(event['status'],'unconfirmed')
        self.decide([event])
        confirmed=next(i for i in self.items() if i['kind']=='event')
        self.extract.decide(self.pid,self.cid,{'operations':[self.op(confirmed,'modify_confirm',{'story_order':2})]})
        utt=next(i for i in self.items() if i['kind']=='utterance')
        self.decide([utt],'reject')
        self.assertNotIn('utterance',{r['kind'] for r in self.extract.records(self.pid,self.cid)['records']})

    def test_needs_review_prefix_and_budget_refuse_before_upstream(self):
        self.chapter('甲走进门。')
        with mock.patch('novel_studio.v2.upstream.chat_completion') as up:
            with self.assertRaises(ApiError) as err:
                self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1,'max_calls':0})
            self.assertEqual(err.exception.code,'EXTRACT_BUDGET')
            with self.db.tx() as c:
                c.execute('UPDATE chapters SET needs_review=1 WHERE id=?',(self.cid,))
            with self.assertRaises(ApiError) as err:
                self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})
            self.assertEqual(err.exception.code,'STALE_MEMORY_SOURCE')
            self.chapter('乙走出门。',number=2)
            with self.assertRaises(ApiError):
                self.officer.start({'kind':'extract_v2','project_id':self.pid,'chapter_id':self.cid,'expected_revision':1})
            up.assert_not_called()

    def test_http_routes_and_no_legacy_adopt_bypass(self):
        self.chapter('甲走进门。')
        base=f'/api/v2/projects/{self.pid}/chapters/{self.cid}/memory-v2'
        with mock.patch('novel_studio.v2.upstream.chat_completion',return_value={'content':json.dumps(empty())}):
            response=self.api.dispatch('POST',base+'/extract','',{'expected_revision':1})
            self.assertEqual(response.status,200)
            jid=json.loads(response.body)['job']['id']
            self.assertEqual(self.wait(jid)['status'],'completed')
        for suffix in ('checklist','items','records'):
            self.assertEqual(self.api.dispatch('GET',base+'/'+suffix,'',{}).status,200)
        with self.assertRaises(ApiError):
            self.officer.adopt(jid,{'confirm':True,'entries':[]})

    def test_schema16_transaction_idempotence_and_backup_restore(self):
        with self.db.tx() as c:
            c.execute('DROP TRIGGER v4_extract_revision_stale')
            c.execute('DROP TABLE v4_extract_decisions')
            c.execute('DROP TABLE v4_extract_candidates')
            c.execute("UPDATE meta SET value='15' WHERE key='v2_schema_version'")
        backup_path=Path(self.tmp.name)/'schema15.db'
        with self.db.read() as c,closing(sqlite3.connect(backup_path)) as b:
            c.backup(b)
        real=ex.migrate_schema16
        def failure(c):
            real(c)
            raise RuntimeError('事务中断')
        with mock.patch.object(ex,'migrate_schema16',side_effect=failure):
            with self.assertRaises(RuntimeError):
                schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'15')
        with self.db.read() as c:
            self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='v4_extract_candidates'").fetchone())
        schema.ensure_schema(self.db)
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'18')
        with self.db.read() as c,closing(sqlite3.connect(backup_path)) as b:
            b.backup(c)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'15')
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'18')

    def test_restart_interruption_keeps_completed_segments(self):
        self.chapter('甲。'*5000)
        job,_=self.run_extract(responses=[{'content':json.dumps(empty())},RuntimeError('失败')])
        with self.db.tx() as c:
            c.execute("UPDATE v2_steward_jobs SET status='running' WHERE id=?",(job['id'],))
        from novel_studio.v2.steward import Steward
        officer=Steward(self.db,self.service.v2.providers)
        try:
            recovered=officer.get_job(self.pid,job['id'])['job']
            self.assertEqual(recovered['status'],'failed')
            self.assertEqual(recovered['result']['parts'][0]['status'],'completed')
            self.assertFalse(recovered['result']['complete'])
        finally:
            officer.close()

    def test_s0_first_three_chapters_pipeline_matches_gold(self):
        from tools.memory_corpus.generate import build_corpus, active
        root=Path(__file__).resolve().parents[1]
        script=json.loads((root/'tools/memory_corpus/quality.script.json').read_text(encoding='utf-8'))
        corpus=build_corpus(script)
        (OUTPUT/'s0-first-three.json').write_text(json.dumps(corpus['chapters'][:3],ensure_ascii=False,indent=2),encoding='utf-8')
        entity_map={}
        for chapter in corpus['chapters'][:3]:
            number=chapter['chapter']
            self.chapter(chapter['text'],number=number)
            response=empty()
            # 实体从正文唯一完整句取证；名称可重复，但引文本身须唯一。
            for entity in script['entities']:
                if entity['id'] in entity_map:
                    continue
                name=entity['name']
                if name not in chapter['text']:
                    continue
                pos=chapter['text'].index(name)
                start=chapter['text'].rfind('\n',0,pos)+1
                end=chapter['text'].find('\n',pos)
                if end<0:end=len(chapter['text'])
                quote=chapter['text'][start:end]
                if chapter['text'].count(quote)!=1:
                    continue
                if response['entity']=='无':response['entity']=[]
                scene=next(s['scene'] for s in chapter['scenes'] if s['start']<=pos<s['end'])
                response['entity'].append(item(entity['id'],quote,{'entity_type':entity['type'],'formal_name':name,'aliases':[]},scene))
            gold=[]
            for key,kind in [('events','event'),('utterances','utterance'),('states','state_change'),('knowledge','cognition'),('threads','thread'),('rules','world_rule')]:
                for r in script[key]:
                    if r['narrative_pos'][0]!=number or not active(r,'original'):continue
                    p={}
                    ref=lambda eid: entity_map.get(eid,eid)
                    if kind=='event':
                        p=dict(description=r['value'],participants=[ref(e) for e in r['participants']],location=ref(r['location']),cause_event_id=next(iter(r['causes']),None),result_event_id=next(iter(r['effects']),None))
                    elif kind=='utterance':p=dict(speaker=ref(r['speaker']),listeners=[ref(e) for e in r['listeners']],original_text=r['quote'],mode=r.get('mode','spoken'))
                    elif kind=='state_change':p=dict(entity_id=ref(r['entity']),attribute=r['attribute'],new_value=r['value'])
                    elif kind=='cognition':
                        source=r['source']
                        is_utt=any(u['id']==source for u in script['utterances'])
                        p=dict(holder=ref(r['holder']),proposition=r['proposition'],attitude=r['attitude'],channel=r['channel'],source_event_id=None if is_utt else source,source_utterance_id=source if is_utt else None)
                    elif kind=='thread':
                        first=next(t for t in script['threads'] if t['thread']==r['thread'])
                        p=dict(thread_id=r['thread'],thread_kind=r['kind'],first_pos=first['narrative_pos'],action={'open':'plant','advanced':'advance','resolved':'resolve','abandoned':'abandon'}[r['status']],status=r['status'])
                    else:p=dict(rule=r['value'],origin='prose')
                    if response[kind]=='无':response[kind]=[]
                    it=item(r['id'],r['quote'],p,r['narrative_pos'][1])
                    it.update(story_time=r['story_time'],story_order=r['story_order'])
                    response[kind].append(it)
                    gold.append((r,kind))
            job,_=self.run_extract(response)
            self.assertEqual(job['status'],'completed',job)
            for entity in [x for x in self.items() if x['kind']=='entity' and x['status']=='pending']:
                self.decide([entity])
                fresh=next(x for x in self.items() if x['id']==entity['id'])
                entity_map[fresh['data']['key']]=fresh['data']['entity_id']
            for kind in ('state_change','world_rule','thread','cognition'):
                for candidate in [x for x in self.items() if x['kind']==kind and x['status']=='pending']:
                    self.decide([candidate])
            actual=self.extract.records(self.pid,self.cid)['records']
            for r,kind in gold:
                matches=[x for x in actual if x['kind']==kind and x['evidence']==r['quote']]
                self.assertEqual(len(matches),1,(r['id'],self.items()))
                record=matches[0]
                evidence=corpus['evidence'][r['id']]
                self.assertEqual((record['char_start'],record['char_end']),(evidence['start'],evidence['end']))
                self.assertEqual(record['narrative_pos'],r['narrative_pos'])
                self.assertEqual(record['story_order'],r['story_order'])
                self.assertEqual(record['story_time'],r['story_time'])
            self.assertEqual(len(actual),len(gold)+len([x for x in self.items() if x['kind']=='entity']))


if __name__=='__main__':
    unittest.main()

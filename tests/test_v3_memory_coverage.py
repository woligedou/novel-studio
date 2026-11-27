"""跨岗位记忆闭环：执行真实工具/持久化，不请求用户配置的上游。"""
import json
import time
from unittest import mock

from tests.helpers import DemoTestCase, prepare_memory, classified_entry
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import agent_memory, agent_runtime, creation_contract, graph, store


def payload(protocol, text='', calls=None):
    usage={'prompt_tokens':3,'completion_tokens':2,'total_tokens':5}
    if protocol=='openai-chat':
        msg={'role':'assistant','content':text}
        if calls:
            msg['tool_calls']=[{'id':str(i),'type':'function','function':{'name':name.replace('.','_'),'arguments':json.dumps(args)}} for i,(name,args) in enumerate(calls)]
        return {'model':'controlled','choices':[{'message':msg,'finish_reason':'tool_calls' if calls else 'stop'}],'usage':usage}
    if protocol=='anthropic':
        blocks=[{'type':'tool_use','id':str(i),'name':name.replace('.','_'),'input':args} for i,(name,args) in enumerate(calls)] if calls else [{'type':'text','text':text}]
        return {'model':'controlled','content':blocks,'stop_reason':'tool_use' if calls else 'end_turn','usage':{'input_tokens':3,'output_tokens':2}}
    parts=[{'functionCall':{'name':name.replace('.','_'),'args':args}} for name,args in calls] if calls else [{'text':text}]
    return {'modelVersion':'controlled','candidates':[{'content':{'role':'model','parts':parts},'finishReason':'STOP'}],
            'usageMetadata':{'promptTokenCount':3,'candidatesTokenCount':2,'totalTokenCount':5}}


class CrossAgentMemoryTests(DemoTestCase):
    seed_demo=False

    def setUp(self):
        super().setUp()
        self.pid=self.service.create_project({'title':'记忆闭环隔离','world':'灵脉枯竭后不能自行恢复。',
            'characters':[{'id':'lin','name':'林生','description':'不知道井底秘密。'}]})['id']
        self.cid=self.service.create_chapter(self.pid,{'title':'夜雨'})['id']
        self.v=self.service.v2
        self.provider=self.v.create_provider({'name':'受控上游','mode':'remote','protocol':'openai-chat',
            'base_url':'http://127.0.0.1:1','api_key':'coverage-private-test-key'})['provider']
        self.v.put_routes({'routes':{r:{'provider_id':self.provider['id'],'model':r} for r in graph.ROLE_IDS}})
        self.rule=self.v.save_memory_rule(self.pid,{'title':'灵脉禁则','content':'灵脉枯竭后不能自行恢复。'})['entries'][0]
        self.requests=[]

    def wait_job(self,kind,jid):
        for _ in range(500):
            if kind=='bot':
                rows=self.v.bot.state(self.pid)['tasks']
            elif kind=='creation':
                rows=self.v.creation.state(self.pid)['jobs']
            else:
                rows=self.v.steward.state(self.pid)['jobs']
            row=next(r for r in rows if r['id']==jid)
            if row['status']!='running':
                return row
            time.sleep(.01)
        self.fail('受控任务未结束')

    def controlled(self,final,*,skip=False,write=True,cancel=None):
        def send(**kw):
            self.requests.append(kw)
            if skip:
                return payload(kw['protocol'],canonical_json(final(kw) if callable(final) else final))
            if len(kw['messages'])==1:
                calls=[('memory.rules',{}),('memory.read',{'ids':[self.rule['id']]}),
                       ('memory.search',{'scope':'history','query':'world'}),('memory.character_state',{})]
                if write:
                    calls.append(('memory.write',{'title':'岗位工作笔记','content':'灵脉禁则需要下游保持。','request_id':'notes'}))
                if cancel:
                    cancel()
                return payload(kw['protocol'],calls=calls)
            return payload(kw['protocol'],canonical_json(final(kw) if callable(final) else final))
        return mock.patch.object(agent_runtime,'_send',side_effect=send)

    def test_planner_future_query_closes_on_three_protocols(self):
        from tests.helpers import design_fixture
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                mem=agent_memory.MemorySession(self.service.db,self.pid,'planner-'+protocol,'character_planner',chapter_number=1)
                mem.prepare_progress()
                prepare_memory(mem)
                requests=[]
                def send(**kw):
                    requests.append(kw['tools'])
                    return payload(protocol,calls=[('memory.relationship',{'at':[90,0],'a':'lin','b':'旅人'})]) if len(requests)==1 else payload(protocol,canonical_json(design_fixture()))
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    result=agent_runtime.complete(route={'protocol':protocol,'model':'controlled','timeout':5},system_prompt='策划',prompt='候选',memory=mem)
                reply=result['tool_events'][0]['result']['error']['message']
                self.assertIn('[90, 0]',reply); self.assertIn('[1, 0]',reply); self.assertIn('省略 at',reply)
                self.assertTrue(requests[0]); self.assertEqual(requests[1],[])
                self.assertEqual(creation_contract.initial_design(json.loads(result['content']),[])['status'],'候选设计')

    def test_bot_three_protocols_execute_audited_tools_and_count_each_request(self):
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                with self.service.db.tx() as c:
                    c.execute('UPDATE v2_providers SET protocol=? WHERE id=?',(protocol,self.provider['id']))
                with self.controlled({'action':'reply','arguments':{},'reply':'已核对规则。','questions':[]}):
                    tid=self.v.bot.start(self.pid,{'instruction':'核对规则','mode':'discuss','max_calls':4})['task']['id']
                    task=self.wait_job('bot',tid)
                self.assertEqual(task['status'],'completed',task)
                self.assertEqual(task['used_calls'],2)
                with self.service.db.read() as c:
                    events=list(c.execute('SELECT * FROM v3_agent_memory_events WHERE task_id=?',(tid,)))
                    logs=list(c.execute('SELECT * FROM v2_logs WHERE run_id=?',(tid,)))
                    notes=c.execute('SELECT * FROM v3_agent_memory WHERE task_id=?',(tid,)).fetchall()
                    self.assertEqual(len(events),5)
                    self.assertEqual(len(logs),2)
                    from novel_studio.v2.context_budget import usage_summary
                    totals=[usage_summary([{'usage':store.loads(r['usage'],{})}]) for r in logs]
                    self.assertTrue(all(t['complete'] and t['reported_input_tokens']==3 and t['reported_output_tokens']==2 for t in totals),totals)
                    self.assertEqual(notes[0]['status'],'published')
                    self.assertTrue(agent_memory._valid(c,notes[0]))

    def test_bot_skipping_query_fails_without_dispatch_and_retains_usage(self):
        with self.controlled({'action':'direction','arguments':{},'reply':'开始规划','questions':[]},skip=True):
            tid=self.v.bot.start(self.pid,{'instruction':'规划','max_calls':8})['task']['id']
            task=self.wait_job('bot',tid)
        self.assertEqual(task['status'],'awaiting_author')
        self.assertTrue(task['memory_guidance']['audit']['missing'])
        with self.service.db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v3_creation_jobs').fetchone()[0],0)
            log=c.execute('SELECT * FROM v2_logs WHERE run_id=?',(tid,)).fetchone()
            self.assertEqual(store.loads(log['usage'],{})['total_tokens'],5)
            self.assertEqual(store.loads(log['observation'],{})['memory_audit']['status'],'incomplete')

    def test_bot_corrects_character_holder_with_real_tool_receipts_in_three_protocols(self):
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                with self.service.db.tx() as c:
                    c.execute('UPDATE v2_providers SET protocol=? WHERE id=?',(protocol,self.provider['id']))
                requests = []
                def send(**kw):
                    requests.append(kw)
                    if len(requests)==1:
                        return payload(protocol,calls=[('memory.character_state',{'holder':'林生'})])
                    if len(requests)==2:
                        reply=kw['messages'][-1]
                        if protocol=='openai-chat':
                            error=json.loads(reply['content'])
                            self.assertEqual(reply['tool_call_id'],'0')
                        elif protocol=='anthropic':
                            block=reply['content'][0]
                            self.assertTrue(block['is_error'])
                            self.assertEqual(block['tool_use_id'],'0')
                            error=json.loads(block['content'])
                        else:
                            block=reply['parts'][0]['functionResponse']
                            self.assertEqual(block['name'],'memory_character_state')
                            error=block['response']
                        self.assertEqual(error['error']['code'],'MEMORY_HOLDER_NOT_FOUND')
                        return payload(protocol,calls=[('memory.character_state',{}),('memory.rules',{}),
                            ('memory.read',{'ids':[self.rule['id']]}),
                            ('memory.search',{'scope':'history','query':'world'})])
                    return payload(protocol,canonical_json({'action':'reply','arguments':{},
                        'reply':'已核对真实人物资料。','questions':[]}))
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    tid=self.v.bot.start(self.pid,{'instruction':'查人物资料','mode':'discuss','max_calls':3})['task']['id']
                    task=self.wait_job('bot',tid)
                self.assertEqual(task['status'],'completed',task['error'])
                self.assertEqual(task['used_calls'],3)
                self.assertEqual(len(requests),3)
                self.assertEqual(task['child_id'],'')
                with self.service.db.read() as c:
                    events=list(c.execute('SELECT * FROM v3_agent_memory_events WHERE task_id=? ORDER BY rowid',(tid,)))
                    logs=list(c.execute('SELECT * FROM v2_logs WHERE run_id=? ORDER BY rowid',(tid,)))
                self.assertEqual(len(events),5)
                self.assertEqual(store.loads(events[0]['arguments'],{}),{'holder':'林生'})
                self.assertEqual({r['node_id'] for r in logs},{'steward'})
                self.assertEqual(len(logs),3)
                audit=store.loads(logs[-1]['observation'],{})['memory_audit']
                self.assertEqual(audit['status'],'ready')
                self.assertEqual(audit['tool_events'],4)
                self.assertEqual(audit['tool_errors'],1)
                self.assertEqual(audit['tool_attempts'],5)
                for log in logs:
                    usage=store.loads(log['usage'],{})
                    self.assertEqual(usage.get('prompt_tokens',usage.get('input_tokens',usage.get('promptTokenCount'))),3)

    def test_bot_holder_correction_respects_parent_budget_and_incomplete_audit(self):
        for max_calls, finish_early in ((1,False),(3,True)):
            with self.subTest(max_calls=max_calls):
                requests=[]
                def send(**kw):
                    requests.append(kw)
                    if len(requests)==1 or not finish_early:
                        return payload('openai-chat',calls=[('memory.character_state',{'holder':'林生'})])
                    return payload('openai-chat',canonical_json({'action':'reply','arguments':{},
                        'reply':'没有完成读取。','questions':[]}))
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    tid=self.v.bot.start(self.pid,{'instruction':'查人物资料','mode':'discuss','max_calls':max_calls})['task']['id']
                    task=self.wait_job('bot',tid)
                self.assertEqual(task['status'],'awaiting_author')
                self.assertTrue(task['memory_guidance']['audit']['missing'])
                self.assertEqual(task['used_calls'],2 if finish_early else 1)
                self.assertEqual(len(requests),task['used_calls'])
                self.assertEqual(task['child_id'],'')
                with self.service.db.read() as c:
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM v3_agent_memory WHERE task_id=? AND status='published'",
                                               (tid,)).fetchone()[0],0)
                if finish_early:
                    self.assertIn('history',task['memory_guidance']['audit']['missing'])
                    self.assertNotIn('characters',task['memory_guidance']['audit']['missing'])

    def test_bot_tool_followup_cannot_exceed_parent_budget(self):
        with self.controlled({'action':'reply','arguments':{},'reply':'完成','questions':[]}):
            tid=self.v.bot.start(self.pid,{'instruction':'核对','max_calls':1})['task']['id']
            task=self.wait_job('bot',tid)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(task['used_calls'],1)
        self.assertEqual(task['status'],'budget_exhausted')
        self.assertIn('预算',task['error'])
        with self.service.db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM v3_agent_memory WHERE task_id=? AND status='published'",(tid,)).fetchone()[0],0)

    def test_creation_notes_require_approval_then_are_readable_downstream_and_expire(self):
        with self.controlled(creation_contract.demo('direction')):
            jid=self.v.creation.start(self.pid,{'kind':'direction'})['job']['id']
            job=self.wait_job('creation',jid)
        self.assertEqual(job['status'],'completed',job)
        rid=job['result']['revision_id']
        before=agent_memory.MemorySession(self.service.db,self.pid,'downstream','book_planner')
        with self.service.db.read() as c:
            self.assertFalse(any(r['kind']=='work' for r in before.records(c)))
        self.v.creation.decision(self.pid,rid,{'decision':'approve','option_key':'D1'})
        after=agent_memory.MemorySession(self.service.db,self.pid,'downstream-2','book_planner')
        found=after.execute('memory.search',{'scope':'history','query':'岗位工作笔记'})
        note=next(r for r in found['items'] if r['kind']=='work')
        self.assertIn('灵脉禁则',after.execute('memory.read',{'ids':[note['id']]})['items'][0]['content'])
        self.v.save_memory_rule(self.pid,{'id':self.rule['id'],'expected_revision':1,'title':'灵脉禁则','content':'枯竭必须以寿命换取恢复。'})
        fresh=agent_memory.MemorySession(self.service.db,self.pid,'new-rule','chief')
        with self.service.db.read() as c:
            self.assertNotIn(note['id'],[r['id'] for r in fresh.records(c)])
        self.assertFalse(next(r for r in self.v.creation.state(self.pid)['revisions'] if r['id']==rid)['valid'])

    def test_all_planning_roles_share_runtime_and_audits(self):
        def final(kw):
            role=kw['route']['model']
            return creation_contract.demo('direction' if role=='chief' else 'book')
        with self.controlled(creation_contract.demo('direction')):
            jid=self.v.creation.start(self.pid,{'kind':'direction'})['job']['id']
            first=self.wait_job('creation',jid)
        self.v.creation.decision(self.pid,first['result']['revision_id'],{'decision':'approve','option_key':'D1'})
        with self.controlled(final):
            jid=self.v.creation.start(self.pid,{'kind':'book','parent_id':first['result']['revision_id']})['job']['id']
            job=self.wait_job('creation',jid)
        self.assertEqual(job['status'],'completed',job)
        with self.service.db.read() as c:
            roles={r[0] for r in c.execute('SELECT DISTINCT role FROM v3_agent_memory_events WHERE task_id=?',(jid,))}
            self.assertEqual(roles,{'character_planner','world_planner','book_planner'})
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v2_logs WHERE run_id=?',(jid,)).fetchone()[0],6)
        book=job['result']['revision_id']
        self.v.creation.decision(self.pid,book,{'decision':'approve'})
        for kind,parent,target,start,expected in (
            ('arc',book,'G1',None,{'arc_planner','section_planner'}),
            ('chapters',None,'S1',self.cid,{'chapter_planner'}),
        ):
            with self.controlled(creation_contract.demo(kind)):
                jid=self.v.creation.start(self.pid,{'kind':kind,'parent_id':parent or arc,'target_key':target,
                    **({'start_chapter_id':start} if start else {})})['job']['id']
                job=self.wait_job('creation',jid)
            self.assertEqual(job['status'],'completed',job)
            with self.service.db.read() as c:
                self.assertEqual({r[0] for r in c.execute('SELECT DISTINCT role FROM v3_agent_memory_events WHERE task_id=?',(jid,))},expected)
            if kind=='arc':
                arc=job['result']['revision_id']
                self.v.creation.decision(self.pid,arc,{'decision':'approve'})

    def test_steward_initial_memory_stays_candidate_until_author_adopts(self):
        entry={'kind':'fact','holder':'author','state':'known','text':'灵脉不能自复。','source':'world','evidence':'灵脉枯竭后不能自行恢复。'}
        entry=classified_entry(entry,'initial')
        with self.controlled({'summary':'初始记忆候选','entries':[entry]}):
            jid=self.v.steward.start({'project_id':self.pid,'kind':'initial'})['job']['id']
            job=self.wait_job('steward',jid)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual(self.v.steward.state(self.pid)['memories'],[])
        self.assertEqual(job['result']['memory_audits'][0]['status'],'ready')
        self.v.steward.adopt(jid,{'confirm':True,'entries':[entry]})
        self.assertTrue(self.v.steward.state(self.pid)['memories'][0]['valid'])

    def test_reader_cannot_read_secret_rules_settings_notes_or_write(self):
        public=[{'id':'public:chapter','title':'公开正文','content':'旅人站在雨中。','kind':'chapter','revision':1,'source':'public'}]
        s=agent_memory.MemorySession(self.service.db,self.pid,'reader-job','reader',public_records=public)
        self.assertEqual(s.required,{'history'})
        self.assertEqual(s.execute('memory.rules',{})['items'],[])
        self.assertEqual(s.execute('memory.search',{'scope':'all','query':'井底'})['items'],[])
        for args in ({'ids':[self.rule['id']]},{'ids':['setting:world']}):
            rejected=s.execute('memory.read',args)
            self.assertIn('error',rejected)
            self.assertNotIn('items',rejected)
        rejected=s.execute('memory.write',{'title':'越权','content':'作者秘密','request_id':'bad'})
        self.assertEqual(rejected['error']['code'],'MEMORY_TOOL_FORBIDDEN')
        s.execute('memory.search',{'scope':'history','query':'公开正文'})
        self.assertEqual(s.missing(),[])
        with self.service.db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v3_agent_memory WHERE task_id=?',('reader-job',)).fetchone()[0],0)

    def test_cross_project_and_role_mutation_rejected(self):
        s=agent_memory.MemorySession(self.service.db,self.pid,'task','chief')
        note=s.execute('memory.write',{'title':'笔记','content':'未确认资料','request_id':'a'})
        other=agent_memory.MemorySession(self.service.db,self.pid,'task','world_planner')
        self.assertIn('error',other.execute('memory.revise',{'id':note['id'],'expected_revision':1,'title':'改写','content':'越权','request_id':'b'}))
        foreign=self.service.create_project({'title':'另一部作品'})['id']
        outsider=agent_memory.MemorySession(self.service.db,foreign,'foreign','bot')
        rejected=outsider.execute('memory.read',{'ids':[self.rule['id']]})
        self.assertIn('error',rejected)
        self.assertNotIn('items',rejected)

    def test_output_triggered_rule_is_checked_after_response(self):
        self.v.save_memory_rule(self.pid,{'id':self.rule['id'],'expected_revision':1,'title':'禁术','content':'禁术只能用一次。','triggers':['禁术']})
        s=agent_memory.MemorySession(self.service.db,self.pid,'out-trigger','chief',task_text='讨论故事')
        prepare_memory(s)
        with self.service.db.read() as c, self.assertRaises(ApiError):
            s.validate(c,'主角将使用禁术。')

    def test_cancel_before_tools_executes_nothing(self):
        def cancel():
            with self.service.db.tx() as c:
                c.execute("UPDATE v3_bot_tasks SET cancel_requested=1 WHERE status='running'")
        with self.controlled({},cancel=cancel):
            tid=self.v.bot.start(self.pid,{'instruction':'核对','mode':'discuss','max_calls':4})['task']['id']
            task=self.wait_job('bot',tid)
        self.assertEqual(task['status'],'cancelled',task)
        with self.service.db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v3_agent_memory_events WHERE task_id=?',(tid,)).fetchone()[0],0)

    def test_source_changed_during_response_cannot_publish(self):
        def mutate(kw):
            with self.service.db.tx() as c:
                c.execute('UPDATE projects SET world=? WHERE id=?',('灵脉的新规则。',self.pid))
            return creation_contract.demo('direction')
        with self.controlled(mutate):
            jid=self.v.creation.start(self.pid,{'kind':'direction'})['job']['id']
            job=self.wait_job('creation',jid)
        self.assertEqual(job['status'],'failed',job)
        with self.service.db.read() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v3_creation_revisions WHERE job_id=?',(jid,)).fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM v3_agent_memory WHERE task_id=? AND status='published'",(jid,)).fetchone()[0],0)

    def test_invalid_contract_notes_cannot_enter_downstream(self):
        with self.controlled({'invalid':'交付结构不合法'}):
            jid=self.v.creation.start(self.pid,{'kind':'direction'})['job']['id']
            job=self.wait_job('creation',jid)
        self.assertEqual(job['status'],'failed',job)
        downstream=agent_memory.MemorySession(self.service.db,self.pid,'later','chief')
        with self.service.db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM v3_agent_memory WHERE task_id=? AND status='staged'",(jid,)).fetchone()[0],1)
            self.assertFalse(any(r['kind']=='work' for r in downstream.records(c)))

    def test_bot_child_and_report_share_parent_budget(self):
        def final(kw):
            if kw['route']['model']=='chief':
                return creation_contract.demo('direction')
            data=json.loads(kw['messages'][0]['content'])
            if 'author_goal' in data:
                return {'action':'direction','arguments':{},'reply':'交给主编规划','questions':[]}
            return {'reply':'主编已生成待确认候选','questions':[]}
        with self.controlled(final):
            tid=self.v.bot.start(self.pid,{'instruction':'规划方向','mode':'execute','max_calls':6})['task']['id']
            task=self.wait_job('bot',tid)
        self.assertEqual(task['status'],'awaiting_author',task)
        self.assertEqual(task['used_calls'],6)
        self.assertEqual(len(self.requests),6)
        with self.service.db.read() as c:
            child=c.execute('SELECT * FROM v3_creation_jobs').fetchone()
            self.assertEqual(child['status'],'completed')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v2_logs WHERE run_id=?',(child['id'],)).fetchone()[0],2)
            parent_logs=list(c.execute('SELECT * FROM v2_logs WHERE run_id=? ORDER BY rowid',(tid,)))
            self.assertEqual([r['node_id'] for r in parent_logs], ['steward'] * 4)
            audits=[store.loads(r['observation'], {}).get('memory_audit') for r in parent_logs]
            self.assertTrue(all(audit['role']=='bot' and audit['status']=='ready' for audit in audits if audit))
            self.assertEqual(sum(audit is not None for audit in audits), 2)

    def test_steward_delegate_and_synthesis_have_independent_receipts(self):
        initial={'summary':'初始候选','entries':[], 'agent_calls':[{'agent':'actor','task':'检查人物信息边界'}]}
        def final(kw):
            if kw['route']['model']=='actor':
                return {'opinion':'角色不应知道井底秘密。'}
            prompt=kw['messages'][0]['content']
            return {'summary':'综合候选','entries':[]} if '【汇总任务】' in prompt else initial
        with self.controlled(final):
            jid=self.v.steward.start({'project_id':self.pid,'kind':'initial'})['job']['id']
            job=self.wait_job('steward',jid)
        self.assertEqual(job['status'],'completed',job)
        self.assertEqual(len(job['result']['memory_audits']),3)
        with self.service.db.read() as c:
            logs=list(c.execute('SELECT * FROM v2_logs WHERE run_id=? ORDER BY rowid',(jid,)))
            self.assertEqual(len(logs),6)
            self.assertEqual([r['node_id'] for r in logs],['steward','steward','actor','actor','steward','steward'])
            self.assertTrue(all(store.loads(r['usage'],{})['total_tokens']==5 for r in logs))

    def test_demo_delegate_keeps_separate_log_and_does_not_fake_tools(self):
        demo=self.v.create_provider({'name':'演示演员','mode':'demo','protocol':'openai-chat'})['provider']
        self.v.put_routes({'routes':{'actor':{'provider_id':demo['id'],'model':'demo-actor'}}})
        def final(kw):
            return {'summary':'候选','entries':[], **({} if '【汇总任务】' in kw['messages'][0]['content'] else
                {'agent_calls':[{'agent':'actor','task':'检查人物'}]})}
        with self.controlled(final):
            jid=self.v.steward.start({'project_id':self.pid,'kind':'initial'})['job']['id']
            job=self.wait_job('steward',jid)
        self.assertEqual(job['status'],'completed',job)
        with self.service.db.read() as c:
            logs=list(c.execute('SELECT * FROM v2_logs WHERE run_id=? ORDER BY rowid',(jid,)))
            self.assertEqual(len(logs),5)
            actor=next(r for r in logs if r['node_id']=='actor')
            self.assertIn('演示',actor['output'])
            self.assertIsNone(actor['usage'])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM v3_agent_memory_events WHERE task_id=? AND role='actor'",(jid,)).fetchone()[0],0)

    def test_real_review_reader_tools_only_see_disclosed_prose(self):
        self.v.get_workflow(self.pid,self.cid)
        with self.service.db.tx() as c:
            store.insert_artifact(c,project_id=self.pid,chapter_id=self.cid,node_id='final',content='旅人站在雨中。',
                revision=1,parent_ids=[],stale=False,mode='manual',model='',run_id=None,review=None)
        ordinary=self.controlled(creation_contract.demo('review'),write=False)
        with ordinary as send:
            delegate=send.side_effect
            def review(**kw):
                if kw['route']['model']!='reader':
                    return delegate(**kw)
                wire=canonical_json({k:kw[k] for k in ('system_prompt','messages','tools')})
                self.assertNotIn('井底秘密',wire)
                self.assertNotIn('灵脉禁则',wire)
                self.assertNotIn('memory_write',wire)
                self.assertNotIn('memory_revise',wire)
                if len(kw['messages'])==1:
                    return payload(kw['protocol'],calls=[('memory.search',{'scope':'history','query':'旅人'})])
                return payload(kw['protocol'],canonical_json(creation_contract.demo('review')))
            send.side_effect=review
            jid=self.v.creation.start(self.pid,{'kind':'review','chapter_id':self.cid})['job']['id']
            job=self.wait_job('creation',jid)
        self.assertEqual(job['status'],'completed',job)
        with self.service.db.read() as c:
            reader=list(c.execute("SELECT * FROM v3_agent_memory_events WHERE task_id=? AND role='reader'",(jid,)))
            self.assertEqual(len(reader),1)
            self.assertIn('旅人站在雨中',reader[0]['result'])

    def test_bot_steward_child_cannot_exceed_parent_budget(self):
        def final(kw):
            if kw['route']['model']=='steward' and '【Bot 总调度' in kw['system_prompt']:
                return {'action':'initial_memory','arguments':{},'reply':'整理初始记忆','questions':[]}
            return {'summary':'初始候选','entries':[]}
        with self.controlled(final):
            tid=self.v.bot.start(self.pid,{'instruction':'整理记忆','mode':'execute','max_calls':7})['task']['id']
            task=self.wait_job('bot',tid)
        self.assertEqual(task['status'],'awaiting_author',task)
        self.assertEqual(task['used_calls'],6)
        self.assertEqual(len(self.requests),6)
        with self.service.db.read() as c:
            self.assertEqual(c.execute('SELECT status FROM v2_steward_jobs').fetchone()[0],'completed')

    def test_memory_titles_content_events_and_history_mask_credentials(self):
        key='coverage-private-test-key'
        from novel_studio.v2 import observation
        s=agent_memory.MemorySession(self.service.db,self.pid,'redact','bot',redact=lambda v:observation.visible_text(v,[key]))
        note=s.execute('memory.write',{'title':key,'content':key,'request_id':'masked'})
        with self.service.db.read() as c:
            for table in ('v3_agent_memory','v3_agent_memory_events','v3_agent_memory_history'):
                rows=[dict(r) for r in c.execute('SELECT * FROM '+table)]
                self.assertNotIn(key,canonical_json(rows),table)

    def test_read_dependency_expires_if_approved_source_is_revoked(self):
        with self.controlled(creation_contract.demo('direction')):
            jid=self.v.creation.start(self.pid,{'kind':'direction'})['job']['id']
            job=self.wait_job('creation',jid)
        rid=job['result']['revision_id']
        self.v.creation.decision(self.pid,rid,{'decision':'approve','option_key':'D1'})
        downstream=agent_memory.MemorySession(self.service.db,self.pid,'dependency','chief')
        result=downstream.execute('memory.search',{'scope':'history','query':'岗位工作笔记'})
        self.assertEqual(len(result['items']),1)
        with self.service.db.tx() as c:
            c.execute("UPDATE v3_creation_revisions SET status='rejected' WHERE id=?",(rid,))
        with self.service.db.read() as c, self.assertRaises(ApiError):
            downstream.check_current(c)

    def test_published_notes_expire_transitively_with_read_source(self):
        reply={'action':'reply','arguments':{},'reply':'完成核对','questions':[]}
        with self.controlled(reply):
            first=self.v.bot.start(self.pid,{'instruction':'首次核对','mode':'discuss','max_calls':4})['task']['id']
            self.assertEqual(self.wait_job('bot',first)['status'],'completed')
        original=self.controlled(reply)
        with original as send:
            delegate=send.side_effect
            def reference(**kw):
                value=delegate(**kw)
                if len(kw['messages'])==1:
                    for call in value['choices'][0]['message']['tool_calls']:
                        if call['function']['name']=='memory_search':
                            call['function']['arguments']=json.dumps({'scope':'history','query':'岗位工作笔记'})
                return value
            send.side_effect=reference
            second=self.v.bot.start(self.pid,{'instruction':'接续核对','mode':'discuss','max_calls':4})['task']['id']
            self.assertEqual(self.wait_job('bot',second)['status'],'completed')
        with self.service.db.tx() as c:
            first_note=c.execute('SELECT * FROM v3_agent_memory WHERE task_id=?',(first,)).fetchone()
            second_note=c.execute('SELECT * FROM v3_agent_memory WHERE task_id=?',(second,)).fetchone()
            self.assertTrue(agent_memory._valid(c,second_note))
            c.execute("UPDATE v2_logs SET status='failed' WHERE id=?",(first_note['source_id'],))
            self.assertFalse(agent_memory._valid(c,second_note))

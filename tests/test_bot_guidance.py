"""作者指引、单任务授权及真实记忆工具回合；不访问真实上游。"""
import json
import os
import time
from unittest import mock

from tests.helpers import DemoTestCase
from tests.test_v3_memory_coverage import payload
from tests.test_v4_long_memory import MemoryFixtures
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import agent_memory, agent_runtime, bot_context, creation_contract, graph, store


class BotGuidanceTests(MemoryFixtures, DemoTestCase):
    seed_demo=False

    def setUp(self):
        super().setUp()
        self.pid=self.service.create_project({'title':'新书隔离','premise':'热岛效应底层主角设定故事'})['id']
        self.bot=self.service.v2.bot
        p=self.service.v2.create_provider({'name':'受控','mode':'remote','protocol':'openai-chat',
            'base_url':'http://127.0.0.1:1','api_key':'guidance-fixture'})['provider']
        self.service.v2.put_routes({'routes':{r:{'provider_id':p['id'],'model':r} for r in graph.ROLE_IDS}})

    def wait(self,tid):
        for _ in range(800):
            task=next(t for t in self.bot.state(self.pid)['tasks'] if t['id']==tid)
            if task['status']!='running': return task
            time.sleep(.01)
        self.fail('隔离任务超时')

    def start(self,**body):
        return self.bot.start(self.pid,{'instruction':'继续创作','mode':'discuss','max_calls':5,**body})['task']['id']

    @staticmethod
    def final():
        return payload('openai-chat',canonical_json({'action':'reply','arguments':{},'reply':'这次继续。','questions':[]}))

    def incomplete(self):
        with mock.patch.object(agent_runtime,'_send',return_value=self.final()):
            task=self.wait(self.start())
        self.assertEqual(task['status'],'awaiting_author',task)
        self.assertEqual(task['error'],'')
        self.assertTrue(task['memory_guidance'])
        return task

    def test_new_book_multiterm_history_empty_and_bot_completes(self):
        calls=[]
        def send(**kw):
            calls.append(kw)
            if len(calls)==1:
                return payload('openai-chat',calls=[('memory.rules',{}),('memory.character_state',{}),
                    ('memory.search',{'scope':'history','query':'热岛效应 底层 主角 设定'})])
            result=json.loads(kw['messages'][-1]['content'])
            self.assertEqual(result['coverage'],'empty')
            self.assertEqual(result['index'],{'indexed_sources':0,'fallback_sources':0,'mode':'indexed'})
            self.assertEqual(result['items'][0]['id'],'setting:premise')
            return self.final()
        with mock.patch.object(agent_runtime,'_send',side_effect=send):
            task=self.wait(self.start())
        self.assertEqual(task['status'],'completed',task)
        with self.service.db.read() as c:
            audit=store.loads(c.execute('SELECT observation FROM v2_logs WHERE run_id=? ORDER BY rowid DESC',(task['id'],)).fetchone()[0],{})['memory_audit']
        self.assertIn('history',audit['empty_scopes'])
        self.assertEqual(audit['status'],'ready')

    def test_settings_tool_and_malformed_text_are_separate_deliveries(self):
        self.service.db.meta_set('v04_structured_delivery', json.dumps({self.pid:['bot_settings','bot_direction']}))
        reads = payload('openai-chat', calls=[('memory.rules', {}), ('memory.character_state', {}),
            ('memory.search', {'scope': 'history', 'query': '热岛效应'})])
        instruction = '只补全人物设定。'
        submit = payload('openai-chat', calls=[('request_project_settings', {'instruction': instruction})])
        with mock.patch.object(agent_runtime,'_send',side_effect=[reads, submit]):
            task = self.wait(self.start(mode='discuss'))
        step = task['steps'][-1]
        self.assertEqual((step['action'], step['delivery'], step['arguments']),
                         ('settings', 'settings_tool', {'instruction': instruction}))
        malformed = '{"reply":"已读","action":"settings","arguments":{"instruction":"补全","questions":[]}'
        with mock.patch.object(agent_runtime,'_send',side_effect=[reads,payload('openai-chat',malformed)]) as send:
            failed = self.wait(self.start(mode='execute'))
        self.assertEqual((failed['status'],send.call_count),('failed',2))
        self.assertEqual(self.service.v2.logs(run_id=failed['id'])['logs'][0]['output'],malformed)
        self.assertFalse(self.service.v2.steward.state(self.pid)['jobs'])
        candidate = {'summary':'设定候选', 'settings':{'title':'新书隔离','genre':'现实','premise':'热岛效应',
            'world':'热岛效应','outline':'完成调查','characters':[{'name':'甲','description':'调查员'}]}}
        with mock.patch.object(agent_runtime, '_send', side_effect=[reads, submit, reads,
                payload('openai-chat', canonical_json(candidate)), reads, self.final()]):
            executed = self.wait(self.start(mode='execute', max_calls=10))
        children = self.service.v2.steward.state(self.pid)['jobs']
        self.assertEqual([(j['kind'],j['status']) for j in children], [('planning','completed')], executed)
        self.assertEqual(executed['steps'][-1]['child_id'], children[0]['id'])

    def test_direction_tool_needs_completed_memory_receipts(self):
        final = payload('openai-chat', calls=[('request_story_direction', {'instruction': '为旅人设计方向。'})])
        with mock.patch.dict(os.environ, NOVEL_DIRECTION_TOOL_PROJECTS=self.pid), mock.patch.object(agent_runtime, '_send', return_value=final) as send:
            task = self.wait(self.start(mode='execute'))
        self.assertEqual(send.call_count, 1)
        self.assertEqual(task['status'], 'awaiting_author')
        self.assertTrue(task['memory_guidance'])
        self.assertEqual(self.service.v2.creation.state(self.pid)['jobs'], [])

    def test_direction_plain_text_and_discussion_never_dispatch(self):
        reads = payload('openai-chat', calls=[('memory.rules', {}), ('memory.character_state', {}),
            ('memory.search', {'scope': 'history', 'query': '热岛效应'})])
        for mode, final, delivery in [('execute', payload('openai-chat', '旅人愿意为一夜借宿付出多少？'), 'text'),
                ('discuss', payload('openai-chat', calls=[('request_story_direction', {'instruction': '雨夜借宿'})]), 'direction_tool')]:
            with self.subTest(mode=mode), mock.patch.dict(os.environ, NOVEL_DIRECTION_TOOL_PROJECTS=self.pid), mock.patch.object(agent_runtime, '_send', side_effect=[reads, final]) as send:
                task = self.wait(self.start(mode=mode))
                self.assertEqual(send.call_count, 2)
                self.assertEqual(task['status'], 'completed', task['error'])
                self.assertEqual(task['steps'][-1]['delivery'], delivery)
                if delivery == 'text':
                    self.assertIn('一夜借宿', task['reply'])
                self.assertEqual(self.service.v2.creation.state(self.pid)['jobs'], [])

    def test_direction_broken_or_mixed_call_preserves_input_without_dispatch(self):
        for kind in ('bad_json', 'extra_field', 'mixed', 'duplicate', 'missing_stop', 'length', 'missing_id'):
            args = {'instruction': '合成方向'}
            calls = [('request_story_direction', args)]
            if kind == 'extra_field':
                args['project_id'] = 'forged'
            if kind == 'mixed':
                calls.append(('memory.rules', {}))
            if kind == 'duplicate':
                calls *= 2
            final = payload('openai-chat', calls=calls)
            if kind == 'bad_json':
                final['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = '{"instruction":"broken'
            if kind == 'missing_stop':
                final['choices'][0]['finish_reason'] = ''
            if kind == 'length':
                final['choices'][0]['finish_reason'] = 'length'
            if kind == 'missing_id':
                final['choices'][0]['message']['tool_calls'][0]['id'] = ''
            with self.subTest(kind=kind), mock.patch.dict(os.environ, NOVEL_DIRECTION_TOOL_PROJECTS=self.pid), mock.patch.object(agent_runtime, '_send', return_value=final) as send:
                task = self.wait(self.start(mode='execute'))
                self.assertEqual((send.call_count, task['status']), (1, 'failed'))
                self.assertIn('instruction', self.service.v2.logs(run_id=task['id'])['logs'][0]['output'])
                self.assertEqual(self.service.v2.creation.state(self.pid)['jobs'], [])

    def test_direction_sse_disconnect_and_author_cancel_preserve_fragment(self):
        from tests.test_v3_agent_runtime import Response
        fragment = '{"instruction":"雨夜借宿'
        chunk = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'c1', 'function': {
            'name': 'request_story_direction', 'arguments': fragment}}]}}]}
        for cancel in (False, True):
            suite = self

            class Wire(Response):
                def readline(self, size):
                    line = super().readline(size)
                    if cancel and not line:
                        tid = suite.bot.state(suite.pid)['active_task_id']
                        suite.bot.cancel(suite.pid, tid)
                    return line

            with self.subTest(cancel=cancel), mock.patch.dict(os.environ, NOVEL_DIRECTION_TOOL_PROJECTS=self.pid), mock.patch.object(agent_runtime.upstream, '_opener') as opener:
                opener.return_value.open.return_value = Wire([chunk])
                task = self.wait(self.start(mode='execute'))
                self.assertEqual(task['status'], 'cancelled' if cancel else 'failed')
                self.assertEqual(opener.return_value.open.call_count, 1)
                self.assertEqual(self.service.v2.logs(run_id=task['id'])['logs'][0]['output'], fragment)
                self.assertEqual(self.service.v2.creation.state(self.pid)['jobs'], [])

    def test_real_scale_32_versions_read_in_budget(self):
        lengths=[385,366,358,345,126,206,168,178,237,205,212,225,159,170,172,151,
                 201,144,181,231,193,184,124,141,200,183,137,115,108,286,164,194]
        self.service.update_project(self.pid,{'characters':[{'id':f'p{i}','name':f'人物{i}',
            'description':'资料'*130} for i in range(4)]})
        chapters=[self.signed(f'铜钥匙在桌上。第{i}次相见。') for i in range(3)]
        for i,c in enumerate(chapters):
            self.baseline(c,[self.entry(holder=f'p{j%4}',text='已知事实'+('字'*lengths[4+j]))
                             for j in range(i*9,28 if i==2 else (i+1)*9)])
            with self.service.db.tx() as conn:
                conn.execute('UPDATE v2_memory_baselines SET job_id=? WHERE chapter_id=?',(f'fixture-{i}',c['id']))
        sample=agent_memory.MemorySession(self.service.db,self.pid,'scale-probe','bot')
        with self.service.db.read() as c:
            required=[r for r in sample.records(c) if r['kind'] in {'character','knowledge'}]
        self.assertEqual(len(required),32)
        # 实际副本总文本6449字；夹具因JSON开销略更长，仍在同一12000字预算内。
        self.assertLess(sum(min(2000,len(r['content'])) for r in required),12000)
        self.assertEqual(sample.catalog()['character_manifest']['pages'],1)
        calls=[]
        def send(**kw):
            calls.append(kw)
            if len(calls)==1:
                return payload('openai-chat',calls=[('memory.rules',{}),('memory.search',{'scope':'history','query':'铜钥匙'}),('memory.character_state',{})])
            result=json.loads(kw['messages'][-1]['content'])
            self.assertEqual(len(result['items']),4)
            self.assertEqual(result['coverage'],'summary')
            self.assertIsNone(result['next_offset'])
            return self.final()
        with mock.patch.object(agent_runtime,'_send',side_effect=send):
            task=self.wait(self.start(max_calls=2))
        self.assertEqual(task['status'],'completed',task)
        self.assertEqual(task['used_calls'],2)
        self.assertLess(3,agent_runtime.MAX_TOOL_OPERATIONS)

    def test_bad_arguments_are_audited_and_correctable_three_protocols(self):
        for protocol in ('openai-chat','anthropic','gemini'):
            with self.subTest(protocol=protocol):
                calls=[]
                def send(**kw):
                    calls.append(kw)
                    if len(calls)==1:
                        return payload(protocol,calls=[('memory.search',{'scope':'history','query':'热岛','project_id':'forged'}),
                            ('memory.search',{'scope':[],'query':'x'}),('memory.read',{'ids':None})])
                    if len(calls)==2:
                        return payload(protocol,calls=[('memory.rules',{}),('memory.character_state',{}),
                            ('memory.search',{'scope':'history','query':'热岛 底层'})])
                    return payload(protocol,'完成')
                s=agent_memory.MemorySession(self.service.db,self.pid,'correct-'+protocol,'bot')
                route=dict(protocol=protocol,model='controlled',timeout=2)
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    agent_runtime.complete(route=route,system_prompt='',prompt='',memory=s)
                with self.service.db.read() as c: s.validate(c)
                self.assertEqual(s.audit()['tool_errors'],3)
                self.assertEqual(s.audit()['tool_events'],3)

    def test_all_recommendation_states_and_unread_explanation(self):
        audit={'missing':['characters'],'unread_characters':[{'id':str(i)} for i in range(3)]}
        def guide():
            with self.service.db.read() as c: return bot_context.memory_guidance(c,self.pid,audit)
        self.assertEqual(guide()['start']['kind'],'settings')
        self.assertIn('3个人物/记忆',guide()['explanation'])
        self.service.update_project(self.pid,{'premise':'主角寻找失落亲人并承担选择后果。'*3,'world':'城市各区受到通行限制，边界明确。'*3})
        self.assertEqual(guide()['start']['kind'],'characters')
        self.service.update_project(self.pid,{'characters':[{'id':'a','name':'甲','description':'寻找亲人'}]})
        self.assertEqual(guide()['start']['kind'],'direction')
        original=bot_context.observe
        def approved(*args,**kwargs):
            value=original(*args,**kwargs)
            value['plans']=[{'kind':k,'status':'approved','valid':True} for k in ('direction','book')]
            return value
        with mock.patch.object(bot_context,'observe',side_effect=approved):
            self.assertEqual(guide()['start']['kind'],'first_chapter')
            c=self.signed('主角走过街道。')
            with self.service.db.tx() as conn: conn.execute('UPDATE chapters SET needs_review=1 WHERE id=?',(c['id'],))
            self.assertEqual(guide()['start']['kind'],'review')
            self.assertEqual(guide()['start']['chapter_id'],c['id'])
            with self.service.db.tx() as conn: conn.execute('UPDATE chapters SET needs_review=0 WHERE id=?',(c['id'],))
            self.assertEqual(guide()['start']['kind'],'next_chapter')
            self.assertIn('第2章',guide()['start']['label'])

    def test_completed_anthropic_stream_bad_json_is_correctable(self):
        from tests.test_v3_agent_runtime import Response, ToolRuntimeTests
        responses=[[
            {'type':'content_block_start','index':0,'content_block':{'type':'tool_use','id':'bad','name':'memory_rules','input':{}}},
            {'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':'{"bad":'}},
            {'type':'message_delta','delta':{'stop_reason':'tool_use'}},{'type':'message_stop'}],
            ToolRuntimeTests().events('anthropic',True), ToolRuntimeTests().events('anthropic',False)]
        requests=[]
        class Opener:
            def open(inner,request,timeout):
                requests.append(json.loads(request.data))
                return Response(responses.pop(0))
        s=agent_memory.MemorySession(self.service.db,self.pid,'stream-json','bot')
        with mock.patch.object(agent_runtime.upstream,'_opener',return_value=Opener()):
            result=agent_runtime.complete(route=ToolRuntimeTests().route('anthropic'),system_prompt='',prompt='',
                memory=s,on_progress=lambda _:None)
        self.assertEqual(result['content'],'正文')
        receipt=requests[1]['messages'][-1]['content'][0]
        self.assertEqual(requests[1]['messages'][-2]['content'][0]['input'],{})
        self.assertTrue(receipt['is_error'])
        self.assertIn('error',json.loads(receipt['content']))
        self.assertEqual(s.audit()['tool_errors'],1)
        self.assertEqual(s.audit()['tool_events'],1)
        self.assertEqual(s.audit()['covered_scopes'],['rules'])

    def test_tool_round_limit_waits_for_author_without_extra_calls(self):
        with mock.patch.object(agent_runtime,'_send',return_value=payload('openai-chat',calls=[
            ('memory.character_state',{'holder':'wrong-name'})])) as send:
            task=self.wait(self.start(max_calls=8))
        self.assertEqual(task['status'],'awaiting_author',task)
        self.assertEqual(task['error'],'')
        self.assertEqual(task['used_calls'],agent_runtime.MAX_TOOL_ROUNDS+1)
        self.assertEqual(send.call_count,agent_runtime.MAX_TOOL_ROUNDS+1)
        self.assertEqual(task['memory_guidance']['audit']['tool_errors'],agent_runtime.MAX_TOOL_ROUNDS)
        self.assertNotIn('characters',task['memory_guidance']['audit']['missing'])

    def test_network_failure_keeps_failure_instead_of_memory_guidance(self):
        with mock.patch.object(agent_runtime,'_send',side_effect=ApiError('AI_REMOTE_ERROR','受控网络中断',status=502)):
            task=self.wait(self.start())
        self.assertEqual(task['status'],'failed',task)
        self.assertIsNone(task['memory_guidance'])
        self.assertEqual(task['used_calls'],1)
        self.assertIn('受控网络中断',task['error'])

    def test_recommended_navigation_is_persisted_and_free(self):
        task=self.incomplete()
        with mock.patch.object(agent_runtime,'_send',side_effect=AssertionError('推荐导航不能调用模型')):
            next_task=self.bot.respond(self.pid,task['id'],{'request_id':'recommend','answers':{'memory_guidance':{'option_id':'recommended'}}})['task']
        self.assertEqual(next_task['status'],'completed')
        self.assertEqual(next_task['memory_navigation']['view'],'plan')
        self.assertEqual(next_task['used_calls'],0)
        refreshed=next(t for t in self.bot.state(self.pid)['tasks'] if t['id']==next_task['id'])
        self.assertEqual(refreshed['memory_navigation'],next_task['memory_navigation'])

    def test_author_override_scoped_to_this_tree_sources_still_checked(self):
        task=self.incomplete()
        response={'request_id':'override','answers':{'memory_guidance':{'option_id':'override'}}}
        with mock.patch.object(agent_runtime,'_send',return_value=self.final()):
            result=self.wait(self.bot.respond(self.pid,task['id'],response)['task']['id'])
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(result['memory_authorization']['missing'],['history','rules'])
        with self.service.db.read() as c:
            audits=[store.loads(r[0],{}).get('memory_audit') for r in c.execute('SELECT observation FROM v2_logs WHERE run_id=?',(result['id'],))]
        self.assertTrue(all(a['status']=='author_override' for a in audits))
        s=agent_memory.MemorySession(self.service.db,self.pid,result['id'],'bot')
        self.assertEqual(s.audit()['status'],'author_override')
        reader=agent_memory.MemorySession(self.service.db,self.pid,result['id'],'reader',public_records=[])
        with self.service.db.read() as c,self.assertRaises(ApiError): reader.validate(c)
        self.assertEqual(self.bot.respond(self.pid,task['id'],response)['task']['id'],result['id'])
        with mock.patch.object(agent_runtime,'_send',return_value=self.final()):
            contextual=self.wait(self.start(context_task_id=result['id']))
        self.assertEqual(contextual['status'],'awaiting_author')
        self.assertIsNone(contextual['memory_authorization'])
        again=self.incomplete()
        self.assertIsNone(again['memory_authorization'])
        self.service.update_project(self.pid,{'world':'来源变化仍然使授权会话失效。'})
        with self.service.db.read() as c,self.assertRaises(ApiError) as err: s.validate(c)
        self.assertEqual(err.exception.code,'MEMORY_CHANGED')

    def test_custom_answer_does_not_grant_override(self):
        task=self.incomplete()
        with mock.patch.object(agent_runtime,'_send',return_value=self.final()):
            result=self.wait(self.bot.respond(self.pid,task['id'],{'request_id':'custom',
                'answers':{'memory_guidance':{'custom':'先讨论世界边界'}}})['task']['id'])
        self.assertEqual(result['status'],'awaiting_author')
        self.assertIsNone(result['memory_authorization'])

    def test_direct_six_stage_and_automatic_runs_keep_strict_memory_gate(self):
        cid=self.service.create_chapter(self.pid,{'title':'直接路径不越过'})['id']
        for automatic in (False,True):
            with self.subTest(automatic=automatic):
                with mock.patch.object(agent_runtime,'_send',return_value=payload('openai-chat','未经记忆核对的骨架正文。')):
                    run=self.service.v2.start_run(self.pid,cid,{'node_id':'skeleton','sequence':False,'automatic':automatic})['run']
                    self.service.v2.engine.wait(run['id'],timeout=5)
                done=self.service.v2.get_run(self.pid,cid,run['id'])['run']
                self.assertEqual(done['status'],'failed',done)
                self.assertIn('MEMORY_REVIEW_INCOMPLETE',done['error'])
                self.assertEqual(self.service.v2.get_workflow(self.pid,cid)['artifacts'],[])

    def test_bot_dispatched_children_wait_and_authorized_outputs_are_marked(self):
        # 同一真实派工链覆盖Creation、Steward和六阶；无工具回复强制审查不完整。
        for action in ('direction','settings','writing'):
            with self.subTest(action=action):
                cid=self.service.create_chapter(self.pid,{'title':action})['id'] if action=='writing' else ''
                args={'chapter_id':cid} if cid else {}
                def send(**kw):
                    if kw['system_prompt'].startswith('【Bot 总调度'):
                        value={'action':action,'arguments':args,'reply':'派发受控任务','questions':[]}
                    elif kw['system_prompt'].startswith('【Bot 交付汇总'):
                        value={'reply':'候选已交付','questions':[]}
                    elif action=='direction': value=creation_contract.demo('direction')
                    elif action=='settings':
                        value={'summary':'候选设定','settings':{'title':'新书隔离','genre':'悬疑','premise':'主角寻找亲人',
                               'world':'城市边界','outline':'旅程','characters':[{'name':'甲','description':'主角'}]}}
                    elif kw['route']['model']=='scene':
                        value={'content':'主角寻找亲人并承担代价。','dialogue_notes':[]}
                    elif kw['route']['model'] in {'actor','judge'}:
                        value={'summary':'受控审阅','issues':[]}
                    elif kw['route']['model']=='final':
                        value={'content':'主角寻找亲人并承担代价。','checks':[{'item':k,'status':'checked',
                            'note':'受控核对','evidence':'主角寻找亲人'} for k in ('continuity','events','constraints','knowledge','style')],
                            'decision_coverage':[]}
                    else: return payload('openai-chat','骨架：主角寻找亲人并承担代价。')
                    return payload('openai-chat',canonical_json(value))
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    task=self.wait(self.start(mode='execute',max_calls=12))
                self.assertEqual(task['status'],'awaiting_author',task)
                # Bot首轮也必须实查；让父首轮读完，仅子岗位故意缺回执。
                from tests.helpers import prepare_memory
                real=agent_runtime.complete
                def parent_prepared(**kw):
                    if kw['memory'].role=='bot': prepare_memory(kw['memory'])
                    return real(**kw)
                with mock.patch.object(agent_runtime,'complete',side_effect=parent_prepared), mock.patch.object(agent_runtime,'_send',side_effect=send):
                    task=self.wait(self.start(mode='execute',max_calls=12))
                self.assertEqual(task['status'],'awaiting_author',task)
                self.assertTrue(task['child_id'])
                self.assertTrue(task['memory_guidance'])
                table={'direction':'v3_creation_jobs','settings':'v2_steward_jobs','writing':'v2_runs'}[action]
                with self.service.db.read() as c:
                    self.assertEqual(c.execute(f'SELECT status FROM {table} WHERE id=?',(task['child_id'],)).fetchone()[0],'awaiting_author')
                with mock.patch.object(agent_runtime,'_send',side_effect=send):
                    resumed=self.wait(self.bot.respond(self.pid,task['id'],{'request_id':'authorize-'+action,
                        'answers':{'memory_guidance':{'option_id':'override'}}})['task']['id'])
                self.assertEqual(resumed['status'],'awaiting_author',resumed)
                self.assertIsNone(resumed['memory_guidance'],resumed)
                self.assertTrue(resumed['memory_authorization'])
                with self.service.db.read() as c:
                    audits=[store.loads(r[0],{}).get('memory_audit') for r in c.execute('SELECT observation FROM v2_logs WHERE run_id=?',(resumed['child_id'],))]
                    self.assertTrue(any(a and a['status']=='author_override' for a in audits),audits)
                    if action=='writing':
                        artifact=c.execute('SELECT review FROM v2_artifacts WHERE run_id=?',(resumed['child_id'],)).fetchone()
                        self.assertEqual(store.loads(artifact[0],{})['memory_audit']['status'],'author_override')

    def test_character_manifest_large_pages_and_truncated_reads_remain_required(self):
        self.service.update_project(self.pid,{'characters':[{'id':f'p{i}','name':f'人物{i}',
            'description':'长'*1980} for i in range(13)]})
        s=agent_memory.MemorySession(self.service.db,self.pid,'large','bot')
        manifest=s.catalog()['character_manifest']
        self.assertEqual(manifest['pages'],3)
        self.assertEqual(len(manifest['required']),13)
        offset=0
        while True:
            page=s.execute('memory.character_state',{'offset':offset})
            self.assertLessEqual(sum(len(r['content']) for r in page['items']),12000)
            for r in page['items']:
                self.assertTrue(r['truncated'])
            offset=page['next_offset']
            if offset is None: break
        self.assertIn('characters',s.missing())
        for r in manifest['required']:
            s.execute('memory.read',{'ids':[r['id']],'offset':2000,'limit':8000})
        self.assertNotIn('characters',s.missing())

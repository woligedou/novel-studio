"""测试全部使用临时目录，出站请求由本地受控交付替代。"""
from unittest.mock import patch
from .helpers import DemoTestCase
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import plot_flow as flow, plot_store as store, plot_context as ctx, prompts


def fixture(s):
    k=s['stage']
    if k=='routes':
        return dict(routes=[dict(motive=x,response='拒绝',failure='无权',turn=y,cost='交出凭证') for x,y in [('赴约','对账'),('救急','查封')]])
    if k=='chain':
        return dict(scenes=[dict(chapter=i,time=i,title=f'渡口{i}',goal='交割',viewpoint='船工',opening='抵达',ending='离开',
            steps=[dict(who='船工',why='赴约',action='验封',response='拒绝',result='交出凭证',link='因此')]) for i in (1,2)])
    if k.startswith('check_'):
        kind=k[6:]
        texts=flow.review_text(s,kind)
        return dict(checks=[dict(item=x,position=1,quote=texts[0][:20],status='支持',note='可定位') for x in flow.CRITERIA[kind]],effects=[])
    prose='船工走上码头，交出凭证。岸边的灯熄灭了。第'+str(s['cursor']+1)+'夜。'
    if k=='scene':
        return dict(content=prose,dialogue_notes=[],knowledge_changes=[])
    if k=='final':
        return dict(content=prose,checks=[dict(item=x,status='checked',note='已核对',evidence=prose) for x in prompts.FINAL_CHECKS],decision_coverage=[],dialogue_updates=[])
    return prose


class LegacyPlotLockTests(DemoTestCase):
    """以自带演示书的真实 r0 签收本检验旧作接入边界。"""

    def setUp(self):
        super().setUp()
        self.plot = self.service.v2.plot

    def lock(self):
        plan = dict(answers=['旧作续写'] * 7, start='已签结尾',
                    targets=[dict(goal='渡河', constraints='不改写前文')])
        s = self.plot.command(self.pid, dict(action='plan', version=0, plan=plan))
        return self.plot.command(self.pid, dict(action='lock', version=s['version'], confirm=True,
                                                plan_hash=s['proposal_hash'], base=s['preview']['hash']))

    def assert_blocked(self, number):
        with self.assertRaises(ApiError) as caught:
            self.lock()
        self.assertEqual(caught.exception.code, 'PLOT_CONFLICT')
        state = self.plot.state(self.pid)
        self.assertFalse(state['enabled'])
        self.assertEqual(state['preview']['unmatched'], [number])

    def test_signed_zero_revision_is_a_valid_prefix(self):
        before = self.chapters()
        state = self.lock()
        self.assertEqual(state['phase'], 'ready')
        self.assertEqual([(row['number'], row['revision']) for row in state['base']['prefix']],
                         [(1, 0), (2, 0), (3, 0)])
        self.assertEqual(self.chapters(), before)

    def test_unsigned_empty_zero_revision_still_blocks(self):
        self.service.create_chapter(self.pid, {})
        self.assert_blocked(4)

    def test_edit_after_zero_revision_still_blocks(self):
        self.service.save_chapter(self.pid, self.chapter(2)['id'],
                                  dict(expected_revision=0, content='尚未签收的新稿'))
        self.assert_blocked(2)

    def test_review_break_keeps_zero_revision_tail_pending(self):
        with self.service.db.tx() as conn:
            conn.execute('UPDATE chapters SET needs_review=1 WHERE project_id=? AND number=2', (self.pid,))
        self.assert_blocked(2)
        self.assertEqual(self.plot.state(self.pid)['preview']['pending'], [2, 3])


class PlotTests(DemoTestCase):
    seed_demo=False

    def setUp(self):
        super().setUp()
        self.pid=self.service.create_project({'title':'试书','outline':'整书绝密'})['id']
        self.plot=self.service.v2.plot
        self.requests=[]
        self.respond=fixture
        for patcher in (patch.object(self.service.v2.providers,'resolve',return_value=dict(mode='online',provider_id='test',provider_name='test',model='test')),
                        patch.object(ctx,'send',side_effect=self.mock_send)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def mock_send(self,route,system,prompt,cancelled):
        self.requests.append(system+prompt)
        with self.service.db.read() as c:
            state=store.read(c,self.pid)
        res=self.respond(state)
        return dict(content=res if isinstance(res,str) else canonical_json(res))

    def state(self):
        return self.plot.state(self.pid)

    def op(self,action,**kwargs):
        self.plot.command(self.pid,dict(action=action,version=self.state()['version'],**kwargs))
        if self.pid in self.plot.workers:
            self.plot.workers[self.pid][0].join(10)
        return self.state()

    def lock(self,**kw):
        p=dict(answers=['私密规划']*7,start='船工在城外',targets=[dict(goal='交割',constraints='不打开木箱')])
        p.update(kw)
        s=self.op('plan',plan=p)
        return self.op('lock',confirm=True,plan_hash=s['proposal_hash'],base=s['preview']['hash'])

    def ready(self):
        self.lock()
        s=self.op('start',limit=30)
        self.assertEqual(s['phase'],'awaiting_signature',(s['stage'],s['error'],s['attempts'][:1]))
        self.assertEqual(self.chapters(),[])
        self.assertFalse(any('私密规划' in x or '整书绝密' in x for x in self.requests))
        return s

    def test_guard(self):
        self.lock()
        with self.assertRaises(ApiError): self.service.create_chapter(self.pid,{})
        with self.assertRaises(ApiError): self.service.commit_chapter(self.pid,'unbound',{})
        self.op('disable',confirm=True)
        self.service.create_chapter(self.pid,{})
        with self.assertRaises(ApiError): self.lock()

    def test_budget_selection(self):
        self.lock()
        s=self.op('start',limit=1,mode='route')
        self.assertEqual(s['phase'],'budget',s['error'])
        self.assertEqual(len(self.requests),1)
        s=self.op('resume',limit=3)
        self.assertEqual(s['phase'],'choose_route',s['error'])
        s=self.op('route',id=s['routes'][1]['id'])
        self.assertEqual(s['phase'],'budget',s['error'])
        self.assertEqual(s['used'],3)
        self.assertNotIn('对账',self.requests[-1])

    def test_restart(self):
        self.lock()
        self.respond=lambda s: (_ for _ in ()).throw(TimeoutError())
        s=self.op('start',limit=1)
        self.assertEqual(s['phase'],'unknown',s.get('error'))
        with self.assertRaises(ApiError): self.op('resume')
        with self.service.db.tx() as c:
            cur=store.read(c,self.pid)
            cur['phase']='running'
            c.execute("UPDATE plot_attempts SET status='sending'")
            store.save(c,cur,'simulate_crash')
        type(self.plot)(self.service.v2)
        self.assertEqual(self.state()['phase'],'unknown')
        self.assertEqual(len(self.requests),1)

    def test_full(self):
        self.ready()

    def test_route_checker_matrix_keeps_second_route_fault(self):
        self.lock()
        def respond(s):
            if s['stage']!='check_routes':
                return fixture(s)
            checks=[dict(item=k,position=i,quote=r['data']['motive'],status='支持',note='有依据')
                    for i,r in enumerate(s['routes'],1) for k in flow.CRITERIA['routes']]
            checks[6].update(status='相反',note='事后的动作不能触发事前的决定')
            return dict(checks=checks)
        self.respond=respond
        s=self.op('start',limit=2)
        self.assertEqual((s['phase'],s['stage']),('budget','routes'))
        self.assertEqual(len(s['reviews'][0]['checks']),8)
        self.assertEqual(s['rework'][0]['position'],2)
        self.assertIsNone(s['route_id'])
        self.op('resume',limit=3)
        self.assertIn('事后的动作不能触发事前的决定',self.requests[-1])

    def test_route_matrix_rejects_missing_duplicate_or_wrong_evidence(self):
        self.lock()
        s=self.op('start',limit=1)
        checks=[dict(item=k,position=i,quote=r['data']['motive'],status='支持',note='有依据')
                for k in flow.CRITERIA['routes'] for i,r in enumerate(s['routes'],1)]
        for bad in (checks[:-1],checks[:-1]+checks[:1],checks[:-1]+[dict(checks[-1],quote='伪造证据')]):
            with self.assertRaises(ApiError):
                flow.judge(s,'routes',dict(checks=bad))
            self.assertFalse(s['reviews'])
            self.assertIsNone(s['route_id'])

    def test_recheck_reuses_only_current_receipt_without_sending(self):
        self.lock()
        def respond(s):
            obj=fixture(s)
            for i,q in enumerate(obj.get('checks',[]),1):
                q.update(position=i,quote='赴约' if i%2 else '救急')
                if i==3:
                    q['status']='相反'
            return obj
        self.respond=respond
        with patch.object(flow,'judge',side_effect=ValueError('旧校验规则未通过')):
            s=self.op('start',limit=10)
        self.assertEqual(s['phase'],'check_failed')
        with self.assertRaises(ApiError):
            self.op('recheck',attempt='失效回执')
        with self.service.db.tx() as c:
            receipt=c.execute('SELECT receipt FROM plot_attempts WHERE id=?',(s['attempt'],)).fetchone()[0]
            c.execute("UPDATE plot_attempts SET receipt='失效' WHERE id=?",(s['attempt'],))
        with self.assertRaises(ApiError):
            self.op('recheck',attempt=s['attempt'])
        with self.service.db.tx() as c:
            c.execute('UPDATE plot_attempts SET receipt=? WHERE id=?',(receipt,s['attempt']))
        s=self.op('recheck',attempt=s['attempt'])
        self.assertEqual((s['phase'],s['stage'],s['used'],len(self.requests)),('paused','routes',2,2))
        self.assertEqual(s['attempts'][0]['status'],'failed')
        check=s['reviews'][0]['checks'][2]
        self.assertEqual((check['reported_position'],check['position'],check['status']),(3,1,'相反'))
        self.assertIsNone(s['route_id'])
        bad=respond(dict(s,stage='check_routes'))
        bad['checks'][2]['quote']='交出凭证'
        with self.assertRaises(ApiError):
            flow.judge(s,'routes',bad)

    def signing(self,s):
        m=s['manifest']
        return dict(version=s['version'],action='sign',batch=m['id'],manifest=m['hash'],key='req',confirm=True,ack=True,reason='逐章人工复核',numbers=[x['number'] for x in m['items']],checks=[x['check_id'] for x in m['items']])

    def test_confirm_speaker_only_rechecks_unsigned_manifest(self):
        people=[dict(id='A',name='船工',description='试写人物')]
        self.pid=self.service.create_project(dict(title='渡口',characters=people))['id']
        self.lock(cast=people+[dict(id='B',name='未登记')])
        def quoted(s):
            if s['stage'] in ('scene','final'):
                obj=fixture(s)
                obj['content']+='船工喊：“走！”又喊：“走！”'
                return obj
            return fixture(s)
        self.respond=quoted
        s=self.op('start',limit=30)
        self.assertEqual(s['phase'],'awaiting_signature',s['error'])
        original=s['drafts']
        n=len(self.requests)
        s=self.op('prepare',count=1)
        old=self.signing(s)
        cmd=dict(manifest=s['manifest']['hash'],draft=original[0]['id'],quote_id='Q2',speaker_id='A',confirm=True)
        for change in [dict(manifest='old'),dict(draft=original[1]['id']),dict(confirm=False),dict(speaker_id='B'),dict(quote_id='Q0')]:
            with self.assertRaises(ApiError):self.op('confirm_speaker',**(cmd|change))
        fixed=self.op('confirm_speaker',**cmd)
        records=fixed['drafts'][0]['attribution']['records']
        self.assertEqual([r['review_state'] for r in records],['pending','reviewed'])
        self.assertEqual(records[1]['speaker_id'],'A')
        self.assertEqual(fixed['drafts'][1],original[1])
        self.assertEqual(fixed['drafts'][0]['content'],original[0]['content'])
        self.assertEqual(fixed['scenes'],s['scenes'])
        self.assertEqual(len(fixed['manifest']['items']),1)
        self.assertNotEqual(fixed['manifest']['hash'],cmd['manifest'])
        with self.assertRaises(ApiError):self.plot.command(self.pid,old)
        self.assertEqual(len(self.requests),n)
        self.assertEqual(self.chapters(),[])

    def test_batch(self):
        s=self.ready()
        b=self.signing(s)
        with self.assertRaises(ApiError): self.plot.command(self.pid,dict(b,confirm=False))
        out=self.plot.command(self.pid,b)
        self.assertEqual(out['phase'],'signed')
        self.assertEqual(out['base']['world'],1)
        self.assertEqual(len(self.chapters()),2)
        self.assertEqual(out['receipt'],self.plot.command(self.pid,dict(b,key='again'))['receipt'])
        with self.assertRaises(ApiError): self.plot.command(self.pid,dict(b,numbers=[1]))

    def test_rollback_second(self):
        from novel_studio.v2 import plot_batch
        original=plot_batch.write_one
        def fail(c,s,v,*args):
            if v['number']==2: raise RuntimeError('模拟第二章失败')
            original(c,s,v,*args)
        b=self.signing(self.ready())
        with patch.object(plot_batch,'write_one',side_effect=fail), self.assertRaises(RuntimeError): self.plot.command(self.pid,b)
        self.assertEqual(self.chapters(),[])
        self.assertEqual(self.state()['preview']['world'],0)
        self.assertEqual(self.plot.command(self.pid,b)['phase'],'signed')

    def test_prefix_revision(self):
        full=self.ready()
        first=self.op('prepare',count=1)
        with self.assertRaises(ApiError): self.plot.command(self.pid,self.signing(full))
        one=self.plot.command(self.pid,self.signing(first))
        self.assertEqual(len(self.chapters()),1)
        self.assertEqual(one['phase'],'paused')
        with self.assertRaises(ApiError): self.op('edit',scene=0,node='skeleton',content='不得改签已发布的稿件')
        remaining=self.op('resume')
        self.assertEqual(remaining['phase'],'awaiting_signature',remaining.get('error'))
        signed=self.plot.command(self.pid,dict(self.signing(remaining),key='next'))
        self.assertEqual(len(signed['bridge']),2)
        opened=self.op('revise',batch=one['receipt']['batch'],confirm=True)
        self.assertEqual(len(opened['drafts']),1)
        raw=fixture(dict(stage='final',cursor=0))
        raw['content']+='更正了账目。'
        self.op('edit',scene=0,node='final',content=canonical_json(raw))
        self.assertNotIn('更正',self.fresh_chapter()['content'])
        changed=self.op('resume')
        self.assertEqual(changed['phase'],'awaiting_signature',changed.get('error'))
        result=self.plot.command(self.pid,dict(self.signing(changed),key='revision'))
        self.assertIn('更正',self.fresh_chapter()['content'])
        self.assertTrue(self.fresh_chapter(2)['needs_review'])
        self.assertEqual(result['phase'],'review_tail')
        self.assertFalse(result['batches'][0]['active'])
        self.op('revise',batch=signed['receipt']['batch'],confirm=True)
        review=self.op('resume')
        repaired=self.plot.command(self.pid,dict(self.signing(review),key='after'))
        self.assertEqual(repaired['phase'],'signed')
        self.assertFalse(self.fresh_chapter(2)['needs_review'])

    def test_check_fault_not_rewrite(self):
        self.lock()
        def respond(s):
            value=fixture(s)
            if s['stage']=='check_routes': value['checks'][0]['quote']='伪造原文'
            return value
        self.respond=respond
        s=self.op('start',limit=5)
        self.assertEqual(s['phase'],'check_failed')
        self.assertEqual(s['repairs'],{})
        self.respond=fixture
        out=self.op('retry',attempt=s['attempt'],confirm=True)
        self.assertEqual(out['stage'],'skeleton')
        self.assertEqual([x['stage'] for x in out['attempts']].count('routes'),1)

    def test_post_recovery(self):
        s=self.ready()
        with patch('novel_studio.v2.long_memory.sync_after_commit',side_effect=RuntimeError()):
            result=self.plot.command(self.pid,self.signing(s))
        self.assertEqual(result['post']['index'],'failed')
        self.assertEqual(result['phase'],'signed')
        self.assertEqual(self.op('post')['post']['index'],'done')
        self.assertEqual(self.state()['base']['world'],1)

    def test_cancel_late_response_and_mutual_exclusion(self):
        from threading import Event
        waiting,release=Event(),Event()
        def late(s):
            waiting.set()
            release.wait(4)
            return fixture(s)
        self.respond=late
        s=self.lock()
        self.plot.command(self.pid,dict(action='start',version=s['version'],limit=2))
        try:
            self.assertTrue(waiting.wait(3))
            s=self.state()
            with self.assertRaises(ApiError):self.plot.command(self.pid,dict(action='start',version=s['version'],limit=12))
            s=self.plot.command(self.pid,dict(action='pause',version=s['version']))
            self.assertEqual(s['phase'],'unknown')
        finally:
            release.set()
            self.plot.workers[self.pid][0].join(4)
        self.assertEqual(self.state()['routes'],[])
        self.assertEqual(len(self.requests),1)

    def test_two_candidates_and_permission_revocation(self):
        self.lock()
        def respond(s):
            data=fixture(s)
            if s['stage']=='chain':
                data['scenes'][0]['steps'][0]['result']='甲独有标记' if not s['options'] else '乙专属标记'
            return data
        self.respond=respond
        s=self.op('start',limit=40,mode='candidate')
        self.assertEqual(s['phase'],'choose_candidate')
        self.assertNotIn('甲独有标记',self.requests[-1])
        chosen=self.op('adopt',id=s['options'][1]['id'])
        self.assertEqual(chosen['phase'],'awaiting_signature')
        self.assertNotIn('甲独有标记',''.join(self.requests[6:]))
        self.assertIn('乙专属标记',self.requests[6])
        b=self.signing(chosen)
        self.lock(targets=[dict(goal='更改目标',constraints='撤回原许可')])
        with self.assertRaises(ApiError):self.plot.command(self.pid,b)
        self.assertEqual(self.chapters(),[])

    def test_time_and_unapproved_disclosure(self):
        clues=[dict(truth='水底藏金',reader='N1',people={'A':'永不获知'})]
        people=[dict(id='A',name='船工')]
        with self.assertRaises(ApiError):
            self.lock(cast=people,clues=clues,targets=[dict(goal='过河',constraints='不打开木箱',disclosures=[dict(scene=1,time=1,audience='A',text='水底藏金')])])
        self.lock(cast=people,clues=clues,targets=[dict(goal='过河',constraints='不打开木箱',disclosures=[dict(scene=1,time=3,audience='reader',text='水底藏金')])])
        def back(s):
            obj=fixture(s)
            if s['stage']=='chain':obj['scenes'][0]['time']=3
            return obj
        self.respond=back
        s=self.op('start',limit=30)
        self.assertEqual(s['phase'],'awaiting_signature',s.get('error'))
        self.assertNotIn('水底藏金',''.join(self.requests[:4]))
        self.assertIn('水底藏金',self.requests[4])
        self.assertNotIn('水底藏金',''.join(self.requests[10:16]))
        self.assertNotIn('第1夜',self.requests[10])

    def test_second_chapter_inherits_only_current_unsigned_prose_and_learning(self):
        self.lock(cast=[dict(id='A',name='船工')])
        event=dict(holder='A',channel='亲见',attitude='known',proposition='来客有通关凭证')
        def first(s):
            obj=fixture(s)
            if s.get('cursor')==0 and s['stage']=='action':
                return dict(content='看过凭证再开门',knowledge_plan=[event])
            if s.get('cursor')==0 and s['stage']=='scene':
                obj['knowledge_changes']=[dict(event,acquisition='船工走上码头',dependent_action='交出凭证')]
            return obj
        self.respond=first
        s=self.op('start',limit=30)
        self.assertEqual(s['phase'],'awaiting_signature',s['error'])
        for request in self.requests[10:16]:
            self.assertIn('第1夜',request)
            self.assertIn('来客有通关凭证',request)
        self.assertEqual(self.chapters(),[])
        # 改写首章后，旧的未签后章及其送签依据不得继续生效。
        raw=s['scenes'][0]['artifacts']['final']['raw'].replace('第1夜','复核后的首夜')
        s=self.op('edit',scene=0,node='final',content=raw)
        self.assertEqual((s['phase'],s['manifest'],len(s['drafts'])),('paused',None,1))
        self.assertFalse(s['scenes'][1]['artifacts'])
        n=len(self.requests)
        s=self.op('resume')
        self.assertEqual(s['phase'],'awaiting_signature',s['error'])
        self.assertIn('复核后的首夜',self.requests[n])
        self.assertNotIn('第1夜',self.requests[n])

    def test_parallel_sign_same_manifest(self):
        from concurrent.futures import ThreadPoolExecutor
        b=self.signing(self.ready())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda key:self.plot.command(self.pid,dict(b,key=key)),['a','b']))
        self.assertEqual(results[0]['receipt'],results[1]['receipt'])
        self.assertEqual(len(self.state()['batches']),1)
        self.assertEqual(self.state()['base']['world'],1)

    def test_progress_and_source_change(self):
        from novel_studio.v2.production_progress import state
        self.lock()
        self.assertEqual(state(self.service.db,self.pid)['next_step']['target']['kind'],'plot')
        with self.service.db.tx() as c:
            c.execute('UPDATE projects SET outline=? WHERE id=?',('变化',self.pid))
        self.assertTrue(self.state()['stale'])
        with self.assertRaises(ApiError): self.op('start',limit=2)
        self.assertEqual(len(self.requests),0)

    def test_chief_draft_needs_explicit_lock(self):
        self.respond=lambda s:dict(answers=['待作者核对']*7,start='港口',targets=[dict(arc='序',goal='出航',constraints='不揭示身世',disclosures=[dict(scene=1,time=1,text='捏造',audience='reader')])])
        s=self.op('suggest',plan=dict(answers=['远航']+['']*6),confirm=True)
        self.assertFalse(s['enabled'])
        self.assertEqual(s['phase'],'off',s.get('error'))
        self.assertEqual(s['proposal']['targets'][0]['disclosures'],[])
        self.assertNotIn('整书绝密',self.requests[0])
        self.assertEqual(len(self.requests),1)
        with self.assertRaises(ApiError):self.op('start',limit=2)
        self.op('lock',confirm=True,base=s['preview']['hash'],plan_hash=s['proposal_hash'])
        self.assertEqual(self.state()['phase'],'ready')

    def test_chief_interruption_keeps_local_material_for_manual_planning(self):
        draft=dict(answers=['远航']*7,start='港口',cast=[dict(id='P',name='水手')],
                   targets=[dict(goal='驶入南湾',constraints='不登岛')],
                   clues=[dict(truth='灯塔下有旧钟',reader='书外:后记',people={'P':'永不获知'})])
        self.respond=lambda s: (_ for _ in ()).throw(TimeoutError())
        s=self.op('suggest',plan=draft,confirm=True)
        self.assertEqual(s['phase'],'unknown')
        self.assertEqual(s['proposal'],draft)
        self.assertNotIn('proposal_hash',s)
        self.assertNotIn('灯塔下有旧钟',self.requests[0])
        self.assertNotIn('驶入南湾',self.requests[0])
        with self.assertRaises(ApiError):self.op('resume')
        s=self.op('plan',plan=s['proposal'])
        self.assertEqual(s['phase'],'off')
        self.assertEqual(s['attempts'][0]['status'],'unknown')
        s=self.op('lock',confirm=True,base=s['preview']['hash'],plan_hash=s['proposal_hash'])
        self.assertEqual(s['plan']['clues'],draft['clues'])
        self.assertEqual(len(self.requests),1)

    def test_reader_fact_cannot_become_character_claim(self):
        self.lock(cast=[dict(id='A',name='船工')],clues=[dict(truth='河底藏金',reader='N1',people={'A':'永不获知'})],
           targets=[dict(goal='过河',constraints='船工不知情',disclosures=[dict(scene=1,time=1,audience='reader',text='河底藏金')])])
        def wrong(s):
            if s['stage']=='action':
                return dict(content='船工转身',knowledge_plan=[dict(holder='A',channel='听说',attitude='known',proposition='河底藏金')])
            return fixture(s)
        self.respond=wrong
        out=self.op('start',limit=12)
        self.assertEqual(out['phase'],'failed')
        self.assertIn('知情许可',out['error'])
        self.assertNotIn('action',out['scenes'][0]['artifacts'])

    def test_cast_link_warning_does_not_publish_project_material(self):
        people=[dict(id='A',name='船工',description='不可披露的履历'),dict(id='B',name='未出场的角色',description='未获准')]
        self.pid=self.service.create_project({'title':'新试书','characters':people})['id']
        p=dict(answers=['待定']*7,start='渡口',targets=[dict(goal='出航',constraints='不靠岸')],
               cast=[dict(id='A',name='船工'),dict(id='Z',name='外乡人')])
        s=self.op('plan',plan=p)
        self.assertEqual(s['impact']['unlinked_cast'],['外乡人'])
        s=self.op('lock',confirm=True,base=s['preview']['hash'],plan_hash=s['proposal_hash'])
        self.assertEqual(s['unlinked_cast'],['外乡人'])
        self.op('start',limit=1)
        self.assertNotIn('未出场的角色',self.requests[-1])
        self.assertNotIn('不可披露的履历',self.requests[-1])

    def test_action_metadata_cannot_bypass_scene_knowledge(self):
        self.lock(cast=[dict(id='A',name='船工')])
        self.respond=lambda s: '动作链\nknowledge_plan：\n{"holder":"A"}' if s['stage']=='action' else fixture(s)
        s=self.op('start',limit=8)
        self.assertEqual((s['phase'],s['stage']),('failed','action'))
        self.assertNotIn('action',s['scenes'][0]['artifacts'])
        raw=canonical_json(dict(content='船工听见暗号',knowledge_plan=[dict(holder='A',channel='听见',attitude='heard',proposition='即刻出航')]))
        self.respond=lambda s: '```json\n'+raw+'\n```' if s['stage']=='action' else fixture(s)
        s=self.op('retry',attempt=s['attempt'],confirm=True)
        self.assertEqual((s['phase'],s['stage']),('failed','scene'))
        self.assertIn('场景遗漏',s['error'])

    def test_judge_consultation_and_decision(self):
        self.lock()
        def answer(s):
            if s['stage']=='action' and not flow.current(s)['answers']:
                parent=flow.current(s)['artifacts']['skeleton']
                return dict(kind='upstream_question',target='skeleton',artifact_id=parent['id'],question='凭证给了谁？',reason='动作有歧义',evidence='交出凭证')
            if s['stage']=='answer':return dict(status='answered',answer='交出即可',evidence='交出凭证')
            if s['stage']=='actor':return dict(summary='无问题',issues=[])
            if s['stage']=='judge':return dict(summary='待定',issues=[dict(location='码头',evidence='交出凭证',problem='要不要交',severity='major',options=[dict(id=x,label=x,change=x,impact=x) for x in ['交','留']])])
            result=fixture(s)
            if s['stage']=='final':
                result['decision_coverage']=[dict(decision_id=d['id'],evidence='交出凭证') for d in flow.current(s)['decisions']]
            return result
        self.respond=answer
        out=self.op('start',limit=32,assist=True)
        for index in range(2):
            self.assertEqual(out['phase'],'decision',(out['stage'],out.get('error')))
            self.assertEqual(out['cursor'],index)
            self.assertNotIn('final',out['scenes'][index]['artifacts'])
            out=self.op('decision',answer='交出凭证')
        self.assertEqual(out['phase'],'awaiting_signature',out.get('error'))
        self.assertEqual([x['stage'] for x in out['attempts']].count('answer'),2)

    def test_trade_id_and_same_chapter_scenes(self):
        effect=dict(trade='T',person='A',effect='E',change='交出凭证',weight='重')
        people=[dict(id='A',name='船工')]
        with self.assertRaises(ApiError):self.lock(cast=people,targets=[dict(goal='交割',constraints='出示凭证',effects=[effect,effect])])
        self.lock(cast=people,targets=[dict(goal='交割',constraints='出示凭证',effects=[effect,dict(effect,effect='E2')])])
        def reply(s):
            obj=fixture(s)
            if s['stage']=='chain':obj['scenes'][1].update(chapter=1,title='渡口1')
            if s['stage']=='check_prose':
                for check in obj['checks']:check['quote']='船工走上码头，交出凭证。岸边的灯熄灭了。第1夜。'
                obj['effects']=[dict(index=1,position=1,quote='交出凭证。岸边的灯熄灭了。第1夜。')]
            return obj
        self.respond=reply
        out=self.op('start',limit=32)
        self.assertEqual(out['phase'],'awaiting_signature',out.get('error'))
        self.assertEqual(len(out['drafts']),1)
        self.assertEqual(len(out['scenes']),2)
        done=self.plot.command(self.pid,self.signing(out))
        self.assertEqual({x['status'] for x in done['ledger']},{'已证实','待定'})
        self.assertEqual(len(self.op('post')['ledger']),2)

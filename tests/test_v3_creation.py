"""隔离创作工作区：层级门槛、原子交接、过期、取消和读者信息边界。"""
import json
import threading
import time
from unittest import mock

from tests.helpers import DemoTestCase, HttpTestCase, design_fixture
from novel_studio.errors import ApiError
from novel_studio.util import canonical_json
from novel_studio.v2 import creation_contract as contract, prompts, store


class CreationTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.officer = self.service.v2.creation
        self.pid = self.service.create_project({'title': '创作测试', 'world': '幕后秘密：钥匙藏在井底。'})['id']
        self.provider = self.service.v2.create_provider({'name': '受控模型', 'mode': 'remote', 'base_url': 'http://127.0.0.1:1/v1', 'api_key': 'creation-private-test-key', 'protocol': 'openai-chat'})['provider']
        self.roles = {*contract.ROLES, 'actor', 'judge'}
        self.service.v2.put_routes({'routes': {role: {'provider_id': self.provider['id'], 'model': 'model-' + role} for role in self.roles}})

    def wait(self, jid):
        for _ in range(300):
            job = next(j for j in self.officer.state(self.pid)['jobs'] if j['id'] == jid)
            if job['status'] != 'running':
                return job
            time.sleep(.01)
        self.fail('创作任务未结束')

    def generate(self, kind, result=None, **kwargs):
        def respond(**kw):
            value = design_fixture() if '本次为初始人物设计' in kw['system_prompt'] else result or contract.demo(kind)
            return {'content': canonical_json(value), 'model':'controlled-model'}
        with mock.patch('novel_studio.v2.upstream.chat_completion', side_effect=respond) as call:
            job = self.wait(self.officer.start(self.pid, {'kind': kind, **kwargs})['job']['id'])
        self.assertEqual(job['status'], 'completed', job)
        row = next(r for r in self.officer.state(self.pid)['revisions'] if r['id'] == job['result']['revision_id'])
        return row, call

    def approve(self, row, **kwargs):
        return self.officer.decision(self.pid, row['id'], {'decision': 'approve', 'reason': '作者确认测试', 'option_key': 'D1', **kwargs})['revision']

    def plan(self):
        direction, _ = self.generate('direction', instruction='修屋和守约的短篇。')
        self.approve(direction)
        book, _ = self.generate('book', parent_id=direction['id'])
        self.approve(book)
        arc, _ = self.generate('arc', parent_id=book['id'], target_key='G1')
        self.approve(arc)
        chapters, _ = self.generate('chapters', parent_id=arc['id'], target_key='S1')
        self.approve(chapters)
        return direction, book, arc, chapters

    def test_structured_direction_partial_select_b_and_replay(self):
        self.service.db.meta_set('v04_structured_delivery', canonical_json({self.pid:['direction','book']}))
        report = contract.demo('direction')
        sample = report['options'][0]
        report['options'] = [{**sample,'key':'ignored','title':name} for name in ['方案甲','渡船旧约','方案丙','未写结局']]
        report['options'][3].pop('ending')
        report['recommendation'] = '2'
        direction, call = self.generate('direction', report)
        self.assertEqual(call.call_count, 1)
        data = direction['content']
        self.assertEqual([x['key'] for x in data['options']], ['D1','D2','D3'])
        self.assertEqual(data['incomplete_options'][0]['missing'], ['ending'])
        with self.assertRaises(ApiError): self.approve(direction,option_key='D4')
        selected = self.approve(direction,option_key='D2')
        self.assertEqual(selected, self.approve(direction,option_key='D2'))
        with self.assertRaises(ApiError) as conflict: self.approve(direction,option_key='D1')
        self.assertEqual(conflict.exception.status,409)
        book, calls = self.generate('book',parent_id=direction['id'])
        for call in calls.call_args_list[1:]:
            design=json.loads(call.kwargs['prompt'])['specialist_opinions'][0]['design']
            self.assertEqual(design['characters'],design_fixture()['characters'])
            self.assertEqual(design['status'],'候选设计')
        self.assertEqual(book['dependencies']['selected_direction'], {'revision_id':direction['id'],'option_key':'D2'})
        for invocation in calls.call_args_list:
            self.assertIn('渡船旧约',invocation.kwargs['prompt'])
            self.assertNotIn('方案丙',invocation.kwargs['prompt'])
        self.service.db.meta_set('v04_structured_delivery','{}')
        self.assertEqual(self.officer.state(self.pid)['revisions'][0]['id'],book['id'])

    def test_hierarchy_and_exact_handoff_without_memory_write(self):
        direction, book, arc, chapters = self.plan()
        first = self.officer.materialize(self.pid, chapters['id'], {})
        self.assertEqual(first, self.officer.materialize(self.pid, chapters['id'], {}))
        cid = first['chapter_ids'][0]
        chapter = self.service.get_chapter(self.pid, cid)['chapter']
        self.assertEqual(chapter['content'], '')
        self.assertIn('信息与情绪推进', chapter['plan'])
        with self.service.db.read() as conn:
            _, prompt = prompts.build_prompt(conn, self.service.get_project(self.pid)['project'], chapter, 'skeleton', [], {}, [])
            self.assertIn('全书/纲/节定位', prompt)
            self.assertIn('次日旅人守约离开', prompt)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v2_memory_baselines WHERE project_id=?', (self.pid,)).fetchone()[0], 0)
        with self.assertRaises(ApiError):
            self.officer.start(self.pid, {'kind': 'chapters', 'parent_id': arc['id'], 'target_key': 'S2'})

    def test_reading_focus_reaches_actual_planner_request_and_existing_handoff_field(self):
        _, _, arc, _ = self.plan()
        data = contract.demo('chapters')
        focus = '展开旅人接受借宿条件时的迟疑；收拾工具的重复过程略写，钥匙不交出。'
        data['chapters'][0]['progression'] = focus
        chapters, call = self.generate('chapters', result=data, parent_id=arc['id'], target_key='S1')
        request = call.call_args.kwargs
        self.assertIn(contract.PROMPT_VERSION, request['system_prompt'])
        self.assertIn('在既有 progression 中说明本章阅读重心', request['system_prompt'])
        self.assertIn('关键因果、必要认知来源、作者指定呈现与伏笔时点仍须保留', request['system_prompt'])
        self.assertIn('不新增字段或规定句长', request['system_prompt'])
        self.assertEqual(chapters['content']['chapters'][0]['progression'], focus)
        self.approve(chapters)
        cid = self.officer.materialize(self.pid, chapters['id'], {})['chapter_ids'][0]
        chapter = self.service.get_chapter(self.pid, cid)['chapter']
        self.assertIn(focus, chapter['plan'])
        self.assertEqual(chapter['content'], '')
        with self.service.db.read() as conn:
            system, prompt = prompts.build_prompt(
                conn, self.service.get_project(self.pid)['project'], chapter, 'skeleton', [], {}, [])
        self.assertIn(focus, prompt)
        self.assertIn('阅读重心依托已有的人物目的与处境变化', system)

    def test_reject_wrong_project_and_unapproved_parent(self):
        direction, _ = self.generate('direction')
        with self.assertRaises(ApiError):
            self.officer.start(self.pid, {'kind': 'book', 'parent_id': direction['id']})
        other = self.service.create_project({'title': '另一作品'})['id']
        with self.assertRaises(ApiError):
            self.officer.decision(other, direction['id'], {'decision': 'approve', 'option_key': 'D1'})
        row = self.officer.decision(self.pid, direction['id'], {'decision': 'reject', 'reason': '不符合方向'})['revision']
        self.assertEqual(row['status'], 'rejected')
        with self.assertRaises(ApiError):
            self.approve(row)

    def test_all_arcs_required_before_chapters(self):
        direction, _ = self.generate('direction')
        self.approve(direction)
        data = contract.demo('book')
        data['arcs'].append(data['arcs'][0] | {'key': 'G2', 'title': '后续阶段'})
        book, _ = self.generate('book', result=data, parent_id=direction['id'])
        self.approve(book)
        arc, _ = self.generate('arc', parent_id=book['id'], target_key='G1')
        self.approve(arc)
        with self.assertRaisesRegex(ApiError, '后续阶段'):
            self.officer.start(self.pid, {'kind': 'chapters', 'parent_id': arc['id'], 'target_key': 'S1'})

    def test_replacing_parent_invalidates_descendants_and_blocks_six_stage(self):
        direction, book, arc, chapters = self.plan()
        cid = self.officer.materialize(self.pid, chapters['id'], {})['chapter_ids'][0]
        original = self.service.get_chapter(self.pid, cid)['chapter']
        update, _ = self.generate('book', parent_id=direction['id'], source_revision_id=book['id'])
        with self.assertRaises(ApiError):
            self.approve(update, reason='')
        self.approve(update)
        state = self.officer.state(self.pid)
        self.assertFalse(next(r for r in state['revisions'] if r['id'] == chapters['id'])['valid'])
        with self.assertRaises(ApiError) as err:
            self.service.v2.start_run(self.pid, cid, {'node_id': 'skeleton'})
        self.assertEqual(err.exception.code, 'CREATION_STALE')
        self.assertEqual(self.service.get_chapter(self.pid, cid)['chapter']['content'], original['content'])

    def test_sibling_candidates_cannot_overwrite_newly_approved_revision(self):
        one, _ = self.generate('direction')
        two, _ = self.generate('direction')
        self.approve(two)
        with self.assertRaises(ApiError):
            self.approve(one)

    def test_direction_discussion_includes_author_history_and_choice(self):
        one, _ = self.generate('direction', instruction='不要失忆桥段。')
        self.approve(one)
        _, call = self.generate('direction', instruction='保留前面的方向，但收紧结局。')
        prompt = call.call_args.kwargs['prompt']
        self.assertIn('不要失忆桥段', prompt)
        self.assertIn('"option_key":"D1"', prompt)

    def test_missing_route_fails_before_paid_call(self):
        direction, _ = self.generate('direction')
        self.approve(direction)
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM v2_routes WHERE node_id='world_planner'")
        with mock.patch('novel_studio.v2.upstream.chat_completion') as call, self.assertRaises(ApiError):
            self.officer.start(self.pid, {'kind': 'book', 'parent_id': direction['id']})
        call.assert_not_called()

    def test_late_result_after_project_edit_fails_closed(self):
        entered, release = threading.Event(), threading.Event()
        def fake(**kwargs):
            entered.set()
            release.wait(5)
            return {'content': canonical_json(contract.demo('direction'))}
        with mock.patch('novel_studio.v2.upstream.chat_completion', side_effect=fake):
            jid = self.officer.start(self.pid, {'kind': 'direction'})['job']['id']
            self.assertTrue(entered.wait(2))
            self.service.update_project(self.pid, {'world': '已改变的规则。'})
            release.set()
            job = self.wait(jid)
        self.assertEqual(job['status'], 'failed')
        self.assertFalse(self.officer.state(self.pid)['revisions'])

    def test_cancel_retains_masked_partial_output_and_blocks_deletion(self):
        entered, release = threading.Event(), threading.Event()
        def fake(**kwargs):
            kwargs['on_progress']({'content': '片段 creation-private-', 'reasoning': ''})
            entered.set()
            release.wait(5)
            return {'content': canonical_json(contract.demo('direction'))}
        with mock.patch('novel_studio.v2.upstream.chat_completion', side_effect=fake):
            jid = self.officer.start(self.pid, {'kind': 'direction'})['job']['id']
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ApiError):
                self.service.v2.delete_provider(self.provider['id'], {'confirm': True})
            self.officer.cancel(self.pid, jid)
            release.set()
            self.assertEqual(self.wait(jid)['status'], 'cancelled')
        self.assertFalse(self.officer.state(self.pid)['revisions'])
        logs = self.service.v2.logs(run_id=jid)['logs']
        self.assertNotIn('creation-private-', json.dumps(logs))

    def test_invalid_output_preserved_with_failed_log(self):
        with mock.patch('novel_studio.v2.upstream.chat_completion', return_value={'content': '{"summary":"缺少字段"}'}):
            job = self.wait(self.officer.start(self.pid, {'kind': 'direction'})['job']['id'])
        self.assertEqual(job['status'], 'failed')
        log = self.service.v2.logs(run_id=job['id'])['logs'][0]
        self.assertEqual(log['status'], 'failed')
        self.assertIn('缺少字段', log['output'])

    def test_rebind_keeps_prose_and_requires_chapter_order(self):
        _, _, arc, old = self.plan()
        cid = self.officer.materialize(self.pid, old['id'], {})['chapter_ids'][0]
        c = self.service.get_chapter(self.pid, cid)['chapter']
        self.service.save_chapter(self.pid, cid, {'expected_revision': c['revision'], 'content': '作者已有正文。'})
        revised, _ = self.generate('chapters', parent_id=arc['id'], target_key='S1', source_revision_id=old['id'])
        self.approve(revised)
        with self.assertRaises(ApiError):
            self.officer.materialize(self.pid, revised['id'], {})
        self.officer.materialize(self.pid, revised['id'], {'chapter_ids': [cid]})
        self.assertEqual(self.service.get_chapter(self.pid, cid)['chapter']['content'], '作者已有正文。')
        self.assertEqual(len(self.service.get_project(self.pid)['chapters']), 1)

    def test_atomic_materialize_rolls_back_on_bad_target(self):
        _, _, _, row = self.plan()
        with self.assertRaises(ApiError):
            self.officer.materialize(self.pid, row['id'], {'chapter_ids': ['missing']})
        self.assertEqual(self.service.get_project(self.pid)['chapters'], [])

    def test_reader_is_blind_and_review_binds_latest_artifact(self):
        c = self.service.create_chapter(self.pid, {'title': '审阅对象'})
        self.service.v2.get_workflow(self.pid, c['id'])
        def final(text):
            # 这里单独验证复查合同；六阶本身的生成链由已有引擎测试覆盖。
            with self.service.db.tx() as conn:
                store.insert_artifact(conn, project_id=self.pid, chapter_id=c['id'], node_id='final', content=text,
                    revision=store.next_artifact_revision(conn, c['id'], 'final'), parent_ids=[], stale=False, mode='manual', model='', run_id=None, review=None)
        final('门关上了，他没有回头。')
        review, call = self.generate('review', chapter_id=c['id'])
        calls = call.call_args_list
        self.assertEqual(len(calls), 3)
        reader = next(c.kwargs for c in calls if c.kwargs['model'] == 'model-reader')
        self.assertNotIn('钥匙藏在井底', reader['prompt'])
        self.assertNotIn('author_context', reader['prompt'])
        self.assertIn('门关上了', reader['prompt'])
        self.assertTrue(review['valid'])
        final('他回头看了看门。')
        self.assertFalse(next(r for r in self.officer.state(self.pid)['revisions'] if r['id'] == review['id'])['valid'])

    def test_evidence_and_future_thread_state(self):
        data = contract.demo('book')
        data['threads'][0]['state'] = 'paid_off'
        self.assertEqual(contract.validate(data, 'book')['threads'][0]['state'], 'planned')
        with self.assertRaises(ApiError):
            contract.validate({'summary': '发现问题', 'issues': [{'severity': 'major', 'evidence': '伪造原文', 'problem': '问题', 'suggestion': '建议', 'level': 'book'}]}, 'review', '实际原文')

    def test_specialists_use_own_routes_with_bounded_calls(self):
        d, _ = self.generate('direction')
        self.approve(d)
        _, call = self.generate('book', parent_id=d['id'])
        self.assertEqual([c.kwargs['model'] for c in call.call_args_list], ['model-character_planner', 'model-world_planner', 'model-book_planner'])

    def test_late_failure_reuses_only_valid_specialist_outputs(self):
        d,_=self.generate('direction');self.approve(d)
        def stop(**kw):
            if kw['model']=='model-book_planner': raise ValueError('controlled stop')
            return {'content':canonical_json(design_fixture()) if kw['model']=='model-character_planner' else '约束：不得改变规则。'}
        with mock.patch('novel_studio.v2.upstream.chat_completion',side_effect=stop):
            failed=self.wait(self.officer.start(self.pid,{'kind':'book','parent_id':d['id']})['job']['id'])
        self.assertEqual(failed['status'],'failed');self.assertEqual(len(failed['result']['checkpoints']),2)
        with mock.patch('novel_studio.v2.upstream.chat_completion',return_value={'content':canonical_json(contract.demo('book'))}) as calls:
            job=self.wait(self.officer.start(self.pid,{'resume_job_id':failed['id']})['job']['id'])
        self.assertEqual(job['status'],'completed',job)
        book=next(r for r in self.officer.state(self.pid)['revisions'] if r['id']==job['result']['revision_id'])
        self.assertEqual(book['dependencies']['prior_used'],3)
        self.assertEqual([c.kwargs['model'] for c in calls.call_args_list],['model-book_planner'])
        self.assertEqual(len(book['content']['specialist_opinions']),2)

    def test_next_section_uses_actual_committed_prose_without_staling_prior_plan(self):
        _, _, arc, plan = self.plan()
        cid = self.officer.materialize(self.pid, plan['id'], {})['chapter_ids'][0]
        self.service.save_chapter(self.pid, cid, {'expected_revision': 0, 'content': '旅人补好了屋顶，主人准许借宿一夜。'})
        check = self.service.check_chapter(self.pid, cid, {'expected_revision': 1})
        self.service.commit_chapter(self.pid, cid, {'expected_revision': 1, 'check_id': check['id'], 'idempotency_key': 'section-one-commit',
                                                  'acknowledge_insufficient': True, 'acknowledgement_reason': '隔离测试作者确认正文事实。'})
        self.assertTrue(next(r for r in self.officer.state(self.pid)['revisions'] if r['id'] == plan['id'])['valid'])
        second, call = self.generate('chapters', parent_id=arc['id'], target_key='S2')
        self.assertIn('旅人补好了屋顶', call.call_args.kwargs['prompt'])
        self.approve(second)
        result = self.officer.materialize(self.pid, second['id'], {})
        self.assertEqual(self.service.get_chapter(self.pid, result['chapter_ids'][0])['chapter']['number'], 2)

    def commit_prose(self, cid, content):
        chapter = self.service.get_chapter(self.pid, cid)['chapter']
        chapter = self.service.save_chapter(self.pid, cid, {'expected_revision': chapter['revision'], 'content': content})
        check = self.service.check_chapter(self.pid, cid, {'expected_revision': chapter['revision']})
        self.service.commit_chapter(self.pid, cid, {'expected_revision': chapter['revision'], 'check_id': check['id'],
            'idempotency_key': f"progress-{cid}-{chapter['revision']}", 'acknowledge_insufficient': True,
            'acknowledgement_reason': '隔离回归：明确确认本次正文事实。'})

    def test_existing_empty_opening_can_be_completed_without_invalidating_blueprint(self):
        opening = self.service.create_chapter(self.pid, {'title': '预建开篇'})
        direction, _ = self.generate('direction')
        self.approve(direction)
        book, _ = self.generate('book', parent_id=direction['id'])
        self.approve(book)
        arc, _ = self.generate('arc', parent_id=book['id'], target_key='G1')
        self.approve(arc)
        plan, _ = self.generate('chapters', parent_id=arc['id'], target_key='S1', start_chapter_id=opening['id'])
        self.approve(plan)
        self.officer.materialize(self.pid, plan['id'], {'chapter_ids': [opening['id']]})
        self.commit_prose(opening['id'], '旅人补好了屋顶，主人准许借宿一夜。')
        from novel_studio.v2.steward import source
        with self.service.db.tx() as conn:
            _, _, number, digest = source(conn, self.pid, 'chapter', opening['id'])
            conn.execute('INSERT INTO v2_memory_baselines(id,project_id,chapter_id,chapter_number,kind,source_hash,entries,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                ('mem-progress-test', self.pid, opening['id'], number, 'chapter', digest, '[]', 'test-progress-job', '2026-11-15T00:00:00+00:00'))
        current = {r['id']: r for r in self.officer.state(self.pid)['revisions']}
        for row in (direction, book, arc, plan):
            self.assertTrue(current[row['id']]['valid'], current[row['id']]['invalid_reason'])
        second, call = self.generate('chapters', parent_id=arc['id'], target_key='S2')
        self.assertIn('旅人补好了屋顶', call.call_args.kwargs['prompt'])
        self.assertTrue(second['valid'])

    def test_unadopted_specialist_work_notes_are_not_confirmed_writing_constraints(self):
        from novel_studio.v2 import creation_context
        _, book, _, plan = self.plan()
        cid = self.officer.materialize(self.pid, plan['id'], {})['chapter_ids'][0]
        marker = 'UNADOPTED_SPECIALIST_ALTERNATIVE'
        with self.service.db.tx() as conn:
            data = dict(book['content'])
            data['specialist_opinions'] = [{'role': 'world_planner', 'output': marker}]
            audit_marker = 'PRIVATE_PLANNER_AUDIT_NOTE'
            data['memory_audits'] = [{'note': audit_marker}]
            conn.execute('UPDATE v3_creation_revisions SET content=? WHERE id=?', (store.dumps(data), book['id']))
            approved = creation_context.planning_context(conn, self.pid, {'plans': [book['id']]})['approved_plans'][0]
            self.assertNotIn('specialist_opinions', approved['content'])
            self.assertNotIn('memory_audits', approved['content'])
            self.assertEqual(approved['content']['ending'], data['ending'])
            context = creation_context.chapter_context(conn, self.pid, cid)
            self.assertNotIn(marker, context)
            self.assertNotIn(audit_marker, context)
            self.assertIn(data['ending'], context)
            self.assertIn(marker, creation_context.revision(conn, self.pid, book['id'])['content'])

    def test_unrelated_new_commit_still_invalidates_existing_planning_input(self):
        opening = self.service.create_chapter(self.pid, {'title': '无规划关联的旧章'})
        direction, _ = self.generate('direction')
        self.approve(direction)
        book, _ = self.generate('book', parent_id=direction['id'])
        self.approve(book)
        arc, _ = self.generate('arc', parent_id=book['id'], target_key='G1')
        self.approve(arc)
        self.commit_prose(opening['id'], '作者另写了一段不在此次蓝图中的往事。')
        current = {r['id']: r for r in self.officer.state(self.pid)['revisions']}
        for row in (direction, book, arc):
            self.assertFalse(current[row['id']]['valid'])

    def test_readable_coordinate_never_identifies_a_replacement_chapter(self):
        from novel_studio.v2.creation_context import chapter_coordinate
        _,_,_,plan=self.plan(); cid=self.officer.materialize(self.pid,plan['id'],{})['chapter_ids'][0]
        other=self.service.create_chapter(self.pid,{'title':'无归属的替换章'})['id']
        with self.service.db.tx() as c:
            old=chapter_coordinate(c,self.pid,cid)
            self.assertTrue(old['path'].endswith('-G1-S1-C1'));self.assertEqual(old['plan_revision'],plan['id'])
            c.execute('UPDATE chapters SET number=91 WHERE id=?',(cid,))
            c.execute('UPDATE chapters SET number=? WHERE id=?',(old['chapter_number'],other))
            self.assertIsNone(chapter_coordinate(c,self.pid,other)['path'])
            self.assertEqual(chapter_coordinate(c,self.pid,old['chapter_id'])['chapter_number'],91)

    def test_rewriting_preexisting_signed_input_still_invalidates_blueprint(self):
        opening = self.service.create_chapter(self.pid, {'title': '已签收前文'})
        self.commit_prose(opening['id'], '旅人在雨中来到村口。')
        direction, book, arc, _ = self.plan()
        self.commit_prose(opening['id'], '旅人已经离开了村口。')
        current = {r['id']: r for r in self.officer.state(self.pid)['revisions']}
        for row in (direction, book, arc):
            self.assertFalse(current[row['id']]['valid'])

    def test_restart_records_interruption_without_new_call(self):
        from novel_studio.v2.creation import Creation
        row, _ = self.generate('direction')
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_creation_jobs SET status='running' WHERE id=?", (row['job_id'],))
            conn.execute("UPDATE v2_logs SET status='running' WHERE run_id=?", (row['job_id'],))
        with mock.patch('novel_studio.v2.upstream.chat_completion') as call:
            recovered = Creation(self.service.db, self.service.v2.providers)
            recovered.close()
        self.assertEqual(self.officer.state(self.pid)['jobs'][0]['status'], 'failed')
        self.assertEqual(self.service.v2.logs(run_id=row['job_id'])['logs'][0]['status'], 'failed')
        call.assert_not_called()


class CreationHttpTests(HttpTestCase):
    def test_scoped_state_and_wrong_method(self):
        status, _, data = self.json_request('GET', f'/api/v2/projects/{self.pid}/creation')
        self.assertEqual(status, 200)
        self.assertEqual(data['revisions'], [])
        self.assertEqual(len(data['roles']), 8)
        self.assertEqual(self.json_request('POST', f'/api/v2/projects/{self.pid}/creation', {})[0], 405)
        self.assertEqual(self.json_request('GET', '/api/v2/projects/missing/creation')[0], 404)

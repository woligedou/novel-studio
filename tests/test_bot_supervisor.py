"""隔离验证 Bot 总调度、实际派工、作者权限和取消恢复边界。"""

import json
import threading
import time
from unittest import mock

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.util import canonical_json, sha256_text
from novel_studio.v2 import bot_handoff, creation_contract, graph, prompts, store, workflows


class BotSupervisorTests(DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.pid = self.service.create_project({
            'title': '总调度隔离测试',
            'premise': '旅人修好屋顶，换取一夜借宿。',
            'world': '雨夜不能翻越山口。',
        })['id']
        self.bot = self.service.v2.bot
        self.provider = self.service.v2.create_provider({
            'name': '受控远端',
            'mode': 'remote',
            'protocol': 'openai-chat',
            'base_url': 'http://127.0.0.1:1/v1',
            'api_key': 'bot-supervisor-private-key',
        })['provider']
        self.service.v2.put_routes({
            'routes': {
                role: {'provider_id': self.provider['id'], 'model': 'actual-' + role}
                for role in graph.ROLE_IDS
            },
        })
        patcher = mock.patch('novel_studio.v2.upstream.chat_completion')
        self.upstream = patcher.start()
        self.addCleanup(patcher.stop)
        # 整个测试生命周期禁止访问上游，漏配响应也不能意外调用真实模型。
        self.upstream.side_effect = AssertionError('本测试未配置此模型调用')
        self.releases = []
        runtime_patcher = mock.patch('novel_studio.v2.agent_runtime.complete', side_effect=self.local_memory_complete)
        runtime_patcher.start()
        self.addCleanup(runtime_patcher.stop)

    def local_memory_complete(self, *, route, system_prompt, prompt, memory, timeout=None,
                              on_request=None, on_response=None, on_failure=None, **kwargs):
        # Bot workflow tests exercise dispatch and handoff, not the wire protocol; keep all
        # memory reads local here while preserving real generation calls through the mock.
        catalog = memory.execute('memory.rules', {})
        rule_ids = catalog.get('required_ids', [])
        for offset in range(0, len(rule_ids), 4):
            memory.execute('memory.read', {'ids': rule_ids[offset:offset + 4], 'limit': 8000})
        if on_request:
            on_request(0)
        try:
            result = self.upstream(
                model=route['model'], system_prompt=system_prompt,
                prompt=prompt + (' isolated-memory-catalog=' + canonical_json(memory.catalog()) if memory.role in graph.NODE_IDS else ''),
            )
        except Exception as exc:
            if on_failure:
                on_failure(0, exc)
            raise
        scopes = sorted(memory.required - {'rules', 'characters'})
        if 'rules' in memory.required:
            memory.execute('memory.rules', {})
        for scope in scopes:
            with memory.db.read() as conn:
                rows = [r for r in memory.records(conn) if r['kind'] in {'chapter', 'knowledge', 'work', 'setting'}]
            memory.execute('memory.search', {'scope': scope, 'query': rows[0]['title'] if rows else '无历史记录'})
        if 'characters' in memory.required:
            memory.execute('memory.character_state', {})
        if memory.missing():
            raise AssertionError(f'本地记忆执行器未覆盖必查项: {memory.missing()}')
        if on_response:
            on_response(0, result)
        return {**result, 'model': route['model'], 'transport': 'test-local-memory', 'tool_events': [],
                'tool_operations': 0, 'reasoning': ''}

    def tearDown(self):
        for release in self.releases:
            release.set()
        super().tearDown()

    @staticmethod
    def decision(action='reply', **arguments):
        return {
            'reply': '我会根据当前作品状态处理下一步。',
            'action': action,
            'arguments': arguments,
            'reason': '此操作符合当前已确认的创作阶段。',
            'expected_result': '可核对的结果与实际任务记录。',
            'questions': [],
        }

    @staticmethod
    def response(value):
        return {'content': canonical_json(value), 'usage': {'total_tokens': 7}}

    def start(self, **body):
        return self.bot.start(self.pid, {
            'instruction': '请帮我确定接下来如何推进。',
            'mode': 'execute',
            'max_calls': 12,
            **body,
        })['task']['id']

    def task(self, task_id):
        return next(task for task in self.bot.state(self.pid)['tasks'] if task['id'] == task_id)

    def wait(self, task_id):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            task = self.task(task_id)
            if task['status'] != 'running':
                return task
            time.sleep(.01)
        self.fail('Bot 任务没有在隔离测试内结束')

    def rows(self, table):
        # 表名只来自本文件中的固定测试常量，不接收业务输入。
        with self.service.db.read() as conn:
            return [dict(row) for row in conn.execute(
                f'SELECT * FROM {table} WHERE project_id=? ORDER BY rowid', (self.pid,),
            )]

    def assert_no_children(self):
        for table in ('v3_creation_jobs', 'v2_steward_jobs', 'v2_runs'):
            self.assertEqual(self.rows(table), [], table)

    def block(self, result):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)

        def respond(**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('测试没有释放受控模型')
            return self.response(result)

        return entered, release, respond

    def approved_chapter_plan(self):
        from tests.helpers import design_fixture
        parent_id = ''
        for kind, target_key in (('direction', ''), ('book', ''), ('arc', 'G1'), ('chapters', 'S1')):
            self.upstream.side_effect = lambda **kw:self.response(design_fixture() if '本次为初始人物设计' in kw['system_prompt'] else creation_contract.demo(kind))
            self.upstream.return_value = self.response(creation_contract.demo(kind))
            job_id = self.service.v2.creation.start(
                self.pid, {'kind': kind, 'parent_id': parent_id, 'target_key': target_key},
            )['job']['id']
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                state = self.service.v2.creation.state(self.pid)
                job = next(job for job in state['jobs'] if job['id'] == job_id)
                if job['status'] != 'running':
                    break
                time.sleep(.01)
            self.assertEqual(job['status'], 'completed', job)
            parent_id = job['result']['revision_id']
            self.service.v2.creation.decision(self.pid, parent_id, {
                'decision': 'approve', 'option_key': 'D1', 'reason': '隔离测试作者明确确认。',
            })
        self.upstream.reset_mock()
        return parent_id

    def test_discussion_uses_bot_route_without_dispatching_proposal(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('direction'))
        before = self.service.get_project(self.pid)
        task = self.wait(self.start(mode='discuss', instruction='只讨论可以如何开篇。'))
        self.assertEqual(task['status'], 'completed', task)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.upstream.call_args.kwargs['model'], 'actual-steward')
        self.assertIn('只讨论可以如何开篇', self.upstream.call_args.kwargs['prompt'])
        self.assert_no_children()
        self.assertEqual(self.service.get_project(self.pid), before)
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_direction_creates_real_child_and_releases_author_approval_gate(self):
        author_goal = '原始要求：' + '保留人物动机。' * 600 + '最后约束：不能失忆。'
        self.upstream.side_effect = [
            self.response(self.decision('direction', instruction='避免失忆桥段。')),
            self.response(creation_contract.demo('direction')),
            self.response({'reply': '故事方向候选已经完成，请选择一个方向后再展开全书。', 'questions': []}),
        ]
        task = self.wait(self.start(instruction=author_goal))
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(
            [call.kwargs['model'] for call in self.upstream.call_args_list],
            ['actual-steward', 'actual-chief', 'actual-steward'],
        )
        jobs = self.rows('v3_creation_jobs')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['status'], 'completed')
        self.assertEqual(task['steps'][0]['child_type'], 'creation')
        self.assertEqual(task['steps'][0]['child_id'], jobs[0]['id'])
        self.assertEqual(task['used_calls'], 3)
        self.assertIn('避免失忆桥段', jobs[0]['instruction'])
        self.assertIn(author_goal, jobs[0]['instruction'])
        self.assertIn(author_goal, self.upstream.call_args_list[1].kwargs['prompt'])
        revisions = self.service.v2.creation.state(self.pid)['revisions']
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]['status'], 'proposed')
        self.assertEqual(revisions[0]['job_id'], jobs[0]['id'])
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])
        approved = self.service.v2.creation.decision(
            self.pid, revisions[0]['id'], {'decision': 'approve', 'option_key': 'D1'},
        )
        self.assertEqual(approved['revision']['status'], 'approved')
        self.assertEqual(self.service.v2.steward.state(self.pid)['memories'], [])

    def test_running_parent_blocks_direct_leaf_start_and_duplicate_parent(self):
        chapter = self.service.create_chapter(self.pid, {'title': '待写章'})
        entered, release, respond = self.block(self.decision())
        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            self.assertEqual(self.bot.state(self.pid)['active_task_id'], task_id)
            operations = [
                lambda: self.start(),
                lambda: self.service.v2.creation.start(self.pid, {'kind': 'direction'}),
                lambda: self.service.v2.steward.start({'kind': 'initial', 'project_id': self.pid}),
                lambda: self.service.v2.start_run(self.pid, chapter['id'], {'automatic': True}),
            ]
            for operation in operations:
                with self.assertRaises(ApiError):
                    operation()
            self.assert_no_children()
        finally:
            release.set()
        self.assertEqual(self.wait(task_id)['status'], 'completed')
        self.assertEqual(self.upstream.call_count, 1)

    def test_approval_action_from_model_is_rejected_without_mutation(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('approve', revision_id='invented'))
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        self.assert_no_children()
        self.assertEqual(self.rows('v3_creation_revisions'), [])
        self.assertEqual(self.rows('v2_memory_baselines'), [])
        self.assertEqual(self.upstream.call_count, 1)

    def test_insufficient_budget_pauses_before_child_dispatch(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('direction'))
        task = self.wait(self.start(max_calls=1))
        self.assertEqual(task['status'], 'budget_exhausted', task)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)
        self.assert_no_children()
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_child_not_dispatched_without_tool_delivery_reserve(self):
        self.upstream.side_effect = [
            self.response(self.decision('direction')),
            self.response(creation_contract.demo('direction')),
        ]
        task = self.wait(self.start(max_calls=2))
        self.assertEqual(task['status'], 'budget_exhausted', task)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)
        self.assert_no_children()

    def test_memory_child_keeps_candidate_separate_from_confirmed_memory(self):
        entry = {
            'kind': 'fact', 'holder': 'author', 'state': 'known',
            'text': '雨夜不能翻越山口。', 'source': 'world', 'evidence': '雨夜不能翻越山口。',
        }
        self.upstream.side_effect = [
            self.response(self.decision('initial_memory')),
            self.response({'summary': '已整理有原文依据的初态。', 'entries': [entry]}),
            self.response({'reply': '初始记忆候选已经整理，请核对原文证据后采用。', 'questions': []}),
        ]
        task = self.wait(self.start(max_calls=6))
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertEqual(task['used_calls'], 3)
        self.assertEqual(task['steps'][0]['reserved_calls'], 2)
        jobs = self.rows('v2_steward_jobs')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['status'], 'completed')
        self.assertIn(jobs[0]['id'], canonical_json(task))
        self.assertIn('请帮我确定接下来如何推进。', jobs[0]['instruction'])
        self.assertEqual(self.service.v2.steward.state(self.pid)['memories'], [])
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_writing_dispatch_uses_automatic_and_keeps_workflow_budget(self):
        chapter = self.service.create_chapter(self.pid, {'title': '从空章开始'})
        author_goal = '请写这一章；保留作者已确认的结局，不要使用失忆桥段。'
        self.upstream.side_effect = [
            self.response(self.decision('writing', chapter_id=chapter['id'])),
            ApiError('TEST_UPSTREAM', '受控上游失败，不重试。', status=502),
        ]
        with mock.patch.object(
            self.service.v2.engine, 'start', wraps=self.service.v2.engine.start,
        ) as start:
            task = self.wait(self.start(chapter_id=chapter['id'], instruction=author_goal))
        self.assertEqual(task['status'], 'failed', task)
        self.assertEqual(self.upstream.call_count, 2)
        self.assertEqual(task['used_calls'], 2)
        self.assertEqual(start.call_count, 1)
        self.assertIs(start.call_args.args[2]['automatic'], True)
        self.assertEqual(start.call_args.args[2]['instruction'], author_goal)
        jobs = self.rows('v2_runs')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['status'], 'failed')
        self.assertEqual(jobs[0]['sequence'], 1)
        self.assertEqual(task['steps'][0]['child_type'], 'writing')
        self.assertEqual(task['steps'][0]['child_id'], jobs[0]['id'])
        workflow = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertEqual(workflow['settings']['max_calls'], 8)
        self.assertTrue(workflow['settings']['pause_after_skeleton'])
        self.assertEqual(workflow['artifacts'], [])

    def test_failed_summary_keeps_valid_child_candidate_and_failure_log(self):
        self.upstream.side_effect = [
            self.response(self.decision('direction')),
            self.response(creation_contract.demo('direction')),
            ApiError('TEST_REPORT_FAILURE', '受控汇总网络失败。', status=502),
        ]
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(task['used_calls'], 3)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertIn('汇总未完成', task['reply'])
        jobs = self.rows('v3_creation_jobs')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['status'], 'completed')
        revisions = self.service.v2.creation.state(self.pid)['revisions']
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]['status'], 'proposed')
        self.assertTrue(revisions[0]['valid'])
        logs = self.service.v2.logs(run_id=task['id'])['logs']
        self.assertEqual(len(logs), 2)
        self.assertEqual(sorted(log['status'] for log in logs), ['completed', 'failed'])
        self.assertIn('受控汇总网络失败', canonical_json(logs))
        self.assertTrue(all(
            log['status'] == 'completed'
            for log in self.service.v2.logs(run_id=jobs[0]['id'])['logs']
        ))

    def test_writing_reserves_existing_call_limit_without_starting_over_budget(self):
        chapter = self.service.create_chapter(self.pid, {'title': '预算不足的章节'})
        before = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('writing', chapter_id=chapter['id']))
        task = self.wait(self.start(max_calls=8))
        self.assertEqual(task['status'], 'budget_exhausted', task)
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.upstream.call_count, 1)
        self.assert_no_children()
        after = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertEqual(after['settings'], before['settings'])
        self.assertEqual(after['revision'], before['revision'])

    def test_materialize_is_idempotent_and_stops_after_three_dispatch_steps(self):
        revision_id = self.approved_chapter_plan()
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(
            self.decision('materialize', revision_id=revision_id),
        )
        task = self.wait(self.start(instruction='请将已确认章纲交给六阶，建立新章节。'))
        self.assertEqual(task['status'], 'step_limit', task)
        self.assertGreater(task['max_calls'], task['used_calls'])
        self.assertEqual(task['used_calls'], 3)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertEqual(len(task['steps']), 3)
        self.assertTrue(all(step['status'] == 'completed' for step in task['steps']))
        chapters = self.service.get_project(self.pid)['chapters']
        self.assertEqual(len(chapters), 1)
        self.assertTrue(all(step['result']['chapter_ids'] == [chapters[0]['id']] for step in task['steps']))
        chapter = self.service.get_chapter(self.pid, chapters[0]['id'])['chapter']
        self.assertEqual(chapter['content'], '')
        self.assertIsNone(chapter['committed_revision'])
        self.assertEqual(self.rows('v2_runs'), [])
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_author_edit_during_planning_prevents_stale_dispatch(self):
        entered, release, respond = self.block(self.decision('direction'))
        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            self.service.update_project(self.pid, {'world': '作者改为晴夜可以翻越山口。'})
        finally:
            release.set()
        task = self.wait(task_id)
        self.assertIn(task['status'], {'paused', 'failed'}, task)
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_author_judge_decision_invalidates_snapshot_without_downstream_artifact(self):
        chapter = self.service.create_chapter(self.pid, {'title': '待裁决章节'})
        self.service.v2.get_workflow(self.pid, chapter['id'])
        # 只设置受审稿位夹具；不生成定稿，确保变化来自作者决定本身。
        with self.service.db.tx() as conn:
            judge = store.insert_artifact(
                conn, project_id=self.pid, chapter_id=chapter['id'], node_id='judge',
                content=canonical_json({'summary': '暂无重大问题。', 'issues': []}),
                revision=1, parent_ids=[], stale=False,
                mode='manual', model='', run_id=None,
                review={'valid': True, 'summary': '暂无重大问题。', 'issues': []},
            )
        artifacts_before = self.rows('v2_artifacts')
        entered, release, respond = self.block(self.decision('direction'))
        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            self.service.v2.add_decision(self.pid, chapter['id'], {
                'artifact_id': judge['id'],
                'choice': '保留当前人物动机。',
                'reason': '作者在讨论期间补充了明确决定。',
            })
            self.assertEqual(self.rows('v2_artifacts'), artifacts_before)
        finally:
            release.set()
        task = self.wait(task_id)
        self.assertEqual(task['status'], 'failed', task)
        self.assertIn('资料在 Bot 思考期间发生变化', task['error'])
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(len(self.rows('v2_decisions')), 1)
        self.assert_no_children()

    def test_cancel_during_planning_never_dispatches_child(self):
        entered, release, respond = self.block(self.decision('direction'))
        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            self.bot.cancel(self.pid, task_id)
        finally:
            release.set()
        task = self.wait(task_id)
        self.assertEqual(task['status'], 'cancelled', task)
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])

    def test_cancel_parent_reaches_real_creation_child_and_prevents_candidate(self):
        entered, release, child_response = self.block(creation_contract.demo('direction'))

        def respond(**kwargs):
            if kwargs['model'] == 'actual-steward':
                return self.response(self.decision('direction'))
            self.assertEqual(kwargs['model'], 'actual-chief')
            return child_response(**kwargs)

        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            jobs = self.rows('v3_creation_jobs')
            self.assertEqual(len(jobs), 1)
            self.assertIn(jobs[0]['id'], canonical_json(self.task(task_id)))
            self.bot.cancel(self.pid, task_id)
        finally:
            release.set()
        task = self.wait(task_id)
        self.assertEqual(task['status'], 'cancelled', task)
        self.assertEqual(self.rows('v3_creation_jobs')[0]['status'], 'cancelled')
        self.assertEqual(self.rows('v3_creation_revisions'), [])
        self.assertEqual(self.upstream.call_count, 2)

    def test_cancel_after_dispatch_claim_prevents_late_child_creation(self):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        original_start = self.service.v2.creation.start

        def delayed_start(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('测试没有释放待派工的子服务')
            return original_start(*args, **kwargs)

        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('direction'))
        with mock.patch.object(self.service.v2.creation, 'start', side_effect=delayed_start):
            task_id = self.start()
            self.assertTrue(entered.wait(2))
            try:
                self.assertEqual(self.task(task_id)['phase'], 'dispatching')
                self.assert_no_children()
                self.bot.cancel(self.pid, task_id)
            finally:
                release.set()
            task = self.wait(task_id)
        self.assertEqual(task['status'], 'cancelled', task)
        self.assertEqual(task['used_calls'], 1)
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)

    def test_cancel_before_steward_request_counts_only_actual_parent_call(self):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        original_execute = self.service.v2.steward._execute

        def delayed_execute(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('测试没有释放已登记的记忆子任务')
            return original_execute(*args, **kwargs)

        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('initial_memory'))
        with mock.patch.object(self.service.v2.steward, '_execute', side_effect=delayed_execute):
            task_id = self.start()
            self.assertTrue(entered.wait(2))
            try:
                jobs = self.rows('v2_steward_jobs')
                self.assertEqual(len(jobs), 1)
                self.assertIn(jobs[0]['id'], canonical_json(self.task(task_id)))
                self.bot.cancel(self.pid, task_id)
            finally:
                release.set()
            task = self.wait(task_id)
        self.assertEqual(task['status'], 'cancelled', task)
        self.assertEqual(self.rows('v2_steward_jobs')[0]['status'], 'cancelled')
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.rows('v2_memory_baselines'), [])

    def test_binding_failure_rolls_back_child_insert_without_paid_child_call(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('direction'))
        with mock.patch(
            'novel_studio.v2.activity.bind_child',
            side_effect=ApiError('TEST_BIND_FAILURE', '受控父子关联写入失败。', status=409),
        ):
            task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        self.assert_no_children()
        self.assertEqual(self.rows('v3_creation_revisions'), [])
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)

    def test_bad_json_is_retained_in_masked_failed_log(self):
        self.upstream.side_effect = None
        self.upstream.return_value = {
            'content': '{"reply":"未闭合 bot-supervisor-private-key"',
        }
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        logs = self.service.v2.logs(project_id=self.pid, run_id=task['id'])['logs']
        self.assertTrue(logs)
        self.assertTrue(any(log['status'] == 'failed' for log in logs))
        self.assertIn('未闭合', canonical_json(logs))
        self.assertNotIn('bot-supervisor-private-key', canonical_json(logs))
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)

    def test_task_scope_and_cancel_reject_other_project(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        other_pid = self.service.create_project({'title': '另一作品'})['id']
        self.assertEqual(self.bot.state(other_pid)['tasks'], [])
        with self.assertRaises(ApiError):
            self.bot.cancel(other_pid, task['id'])
        self.assertEqual(self.task(task['id'])['status'], 'completed')
        with self.assertRaises(ApiError):
            self.bot.state('missing-project')

    def test_selected_chapter_blocks_other_chapter_actions_before_dispatch(self):
        selected = self.service.create_chapter(self.pid, {'title': '作者选定章节'})
        other = self.service.create_chapter(self.pid, {'title': '没有授权的另一章'})
        for action in ('writing', 'review', 'chapter_memory'):
            with self.subTest(action=action):
                self.upstream.reset_mock()
                self.upstream.side_effect = None
                self.upstream.return_value = self.response(
                    self.decision(action, chapter_id=other['id']),
                )
                task = self.wait(self.start(chapter_id=selected['id']))
                self.assertEqual(task['status'], 'failed', task)
                self.assertIn('不能把任务派给另一章', task['error'])
                self.assertEqual(task['used_calls'], 1)
                self.assertEqual(self.upstream.call_count, 1)
                self.assert_no_children()

    def test_selected_chapter_cannot_expand_to_book_or_materialize_actions(self):
        selected = self.service.create_chapter(self.pid, {'title': '仅授权此章'})
        for action, arguments in (
            ('direction', {}),
            ('settings', {}),
            ('initial_memory', {}),
            ('book', {'parent_id': 'unselected-parent'}),
            ('arc', {'parent_id': 'unselected-parent', 'target_key': 'G1'}),
            ('chapters', {'parent_id': 'unselected-parent', 'target_key': 'S1'}),
            ('materialize', {'revision_id': 'unselected-plan'}),
        ):
            with self.subTest(action=action):
                self.upstream.reset_mock()
                self.upstream.side_effect = None
                self.upstream.return_value = self.response(self.decision(action, **arguments))
                task = self.wait(self.start(chapter_id=selected['id']))
                self.assertEqual(task['status'], 'failed', task)
                self.assertIn('不能自行扩大到全书规划', task['error'])
                self.assertEqual(task['used_calls'], 1)
                self.assertEqual(self.upstream.call_count, 1)
                self.assert_no_children()
        self.assertEqual(len(self.service.get_project(self.pid)['chapters']), 1)

    def test_selected_chapter_diagnosis_requires_its_linked_plan(self):
        plan_id = self.approved_chapter_plan()
        chapter_id = self.service.v2.creation.materialize(
            self.pid, plan_id, {},
        )['chapter_ids'][0]
        direction_id = next(
            revision['id']
            for revision in self.service.v2.creation.state(self.pid)['revisions']
            if revision['kind'] == 'direction'
        )
        job_count = len(self.rows('v3_creation_jobs'))
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(
            self.decision('diagnosis', source_revision_id=direction_id),
        )
        rejected = self.wait(self.start(chapter_id=chapter_id))
        self.assertEqual(rejected['status'], 'failed', rejected)
        self.assertIn('只能针对所选章节关联的章纲', rejected['error'])
        self.assertEqual(len(self.rows('v3_creation_jobs')), job_count)
        self.assertEqual(self.upstream.call_count, 1)
        self.upstream.reset_mock()
        self.upstream.side_effect = [
            self.response(self.decision('diagnosis', source_revision_id=plan_id)),
            self.response(creation_contract.demo('diagnosis')),
            self.response({'reply': '本章关联章纲的诊断已完成，供作者审阅。', 'questions': []}),
        ]
        accepted = self.wait(self.start(chapter_id=chapter_id))
        self.assertEqual(accepted['status'], 'awaiting_author', accepted)
        self.assertEqual(accepted['steps'][0]['arguments']['source_revision_id'], plan_id)
        self.assertEqual(accepted['used_calls'], 3)
        self.assertEqual(len(self.rows('v3_creation_jobs')), job_count + 1)
        self.assertEqual(self.rows('v3_creation_jobs')[-1]['kind'], 'diagnosis')

    def test_shutdown_stops_parent_waiter_and_restart_keeps_completed_child(self):
        entered, release, child_response = self.block(creation_contract.demo('direction'))

        def respond(**kwargs):
            if kwargs['model'] == 'actual-steward':
                return self.response(self.decision('direction'))
            return child_response(**kwargs)

        self.upstream.side_effect = respond
        task_id = self.start()
        self.assertTrue(entered.wait(2))
        try:
            with self.bot.lock:
                parent_threads = list(self.bot.threads)
            self.assertTrue(parent_threads)
            self.bot.close()
            self.assertTrue(all(not thread.is_alive() for thread in parent_threads))
            preserved = self.task(task_id)
            self.assertEqual(preserved['status'], 'running')
            self.assertEqual(self.rows('v3_creation_jobs')[0]['status'], 'running')
        finally:
            release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.rows('v3_creation_jobs')[0]['status'] != 'running':
                break
            time.sleep(.01)
        self.assertEqual(self.rows('v3_creation_jobs')[0]['status'], 'completed')
        self.assertEqual(self.task(task_id), preserved)
        self.assertEqual(self.upstream.call_count, 2)
        self.service.close()
        self.service = Service(self.data_dir, ai_timeout=self.ai_timeout)
        self.bot = self.service.v2.bot
        self.assertEqual(self.task(task_id)['status'], 'awaiting_author')
        self.assertEqual(self.rows('v3_creation_jobs')[0]['status'], 'completed')
        self.assertEqual(self.rows('v3_creation_revisions')[0]['status'], 'proposed')
        self.assertEqual(self.upstream.call_count, 2)

    def test_restart_marks_orphaned_task_interrupted_without_calling_model(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET status='running' WHERE id=?", (task['id'],))
            conn.execute("UPDATE v2_logs SET status='running' WHERE run_id=?", (task['id'],))
        previous_calls = self.upstream.call_count
        self.service.close()
        self.service = Service(self.data_dir, ai_timeout=self.ai_timeout)
        self.bot = self.service.v2.bot
        recovered = self.task(task['id'])
        self.assertEqual(recovered['status'], 'failed', recovered)
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])
        self.assertEqual(self.upstream.call_count, previous_calls)
        self.assert_no_children()
        self.assertTrue(all(
            log['status'] != 'running'
            for log in self.service.v2.logs(run_id=task['id'])['logs']
        ))

    def test_recovery_keeps_parent_lease_while_bound_child_is_still_running(self):
        self.approved_chapter_plan()
        child = self.rows('v3_creation_jobs')[0]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        steps = task['steps']
        steps[-1].update(child_type='creation', child_id=child['id'], status='running')
        previous_calls = self.upstream.call_count
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_creation_jobs SET status='running' WHERE id=?", (child['id'],))
            conn.execute("UPDATE v3_bot_tasks SET status='running',phase='waiting_child',child_type='creation',child_id=?,steps=? WHERE id=?",
                         (child['id'], store.dumps(steps), task['id']))
            self.bot._recover_parent(conn, conn.execute('SELECT * FROM v3_bot_tasks WHERE id=?', (task['id'],)).fetchone())
        recovered = self.task(task['id'])
        self.assertEqual(recovered['status'], 'running')
        self.assertEqual(recovered['phase'], 'recovering_child')
        self.assertEqual(recovered['steps'][-1]['status'], 'running')
        self.assertEqual(self.bot.state(self.pid)['active_task_id'], task['id'])
        self.assertEqual(self.upstream.call_count, previous_calls)

    def test_recovery_preserves_cancel_even_when_child_completed(self):
        self.approved_chapter_plan()
        child = self.rows('v3_creation_jobs')[0]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        steps = task['steps']
        steps[-1].update(child_type='creation', child_id=child['id'], status='running')
        previous_calls = self.upstream.call_count
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET status='running',cancel_requested=1,child_type='creation',child_id=?,steps=? WHERE id=?",
                         (child['id'], store.dumps(steps), task['id']))
            self.bot._recover_parent(conn, conn.execute('SELECT * FROM v3_bot_tasks WHERE id=?', (task['id'],)).fetchone())
        recovered = self.task(task['id'])
        self.assertEqual(recovered['status'], 'cancelled')
        self.assertEqual(recovered['steps'][-1]['status'], 'completed')
        self.assertEqual(self.rows('v3_creation_jobs')[0]['status'], 'completed')
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])
        self.assertEqual(self.upstream.call_count, previous_calls)

    def test_recovery_contains_corrupt_child_receipt_without_failing_startup(self):
        self.approved_chapter_plan()
        child = self.rows('v3_creation_jobs')[0]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        steps = task['steps']
        steps[-1].update(child_type='creation', child_id=child['id'], status='running')
        previous_calls = self.upstream.call_count
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET status='running',phase='waiting_child',child_type='creation',child_id=?,steps=? WHERE id=?",
                         (child['id'], store.dumps(steps), task['id']))
            conn.execute('UPDATE v3_creation_jobs SET result=? WHERE id=?', ('{"revision_id":"missing-revision"}', child['id']))
            self.bot._recover_parent(conn, conn.execute('SELECT * FROM v3_bot_tasks WHERE id=?', (task['id'],)).fetchone())
        recovered = self.task(task['id'])
        self.assertEqual(recovered['status'], 'awaiting_author')
        self.assertEqual(recovered['steps'][-1]['status'], 'completed')
        self.assertEqual(recovered['steps'][-1]['result']['recovery_error'], 'ApiError')
        self.assertIn('回执恢复失败', recovered['steps'][-1]['error'])
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])
        self.assertEqual(self.upstream.call_count, previous_calls)

    def test_recovery_fails_unbound_dispatch_step_without_recreating_child(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision())
        task = self.wait(self.start())
        steps = task['steps']
        steps[-1].update(status='dispatching', child_type='creation', child_id='')
        previous_calls = self.upstream.call_count
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET status='running',phase='dispatching',child_type='',child_id='',steps=? WHERE id=?",
                         (store.dumps(steps), task['id']))
            self.bot._recover_parent(conn, conn.execute('SELECT * FROM v3_bot_tasks WHERE id=?', (task['id'],)).fetchone())
        recovered = self.task(task['id'])
        self.assertEqual(recovered['status'], 'failed')
        self.assertEqual(recovered['steps'][-1]['status'], 'failed')
        self.assertIn('没有自动重建或重试', recovered['steps'][-1]['error'])
        self.assertIsNone(self.bot.state(self.pid)['active_task_id'])
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, previous_calls)

    def test_invalid_budget_or_mode_fails_before_model_call(self):
        for body in (
            {'max_calls': 0}, {'max_calls': 31}, {'max_calls': True},
            {'max_calls': '12'}, {'mode': 'approve'},
        ):
            with self.subTest(body=body), self.assertRaises(ApiError):
                self.start(**body)
        self.upstream.assert_not_called()
        self.assertEqual(self.bot.state(self.pid)['tasks'], [])

    def demo_writers(self):
        provider = self.service.v2.create_provider({
            'name': '六阶受控演示', 'mode': 'demo', 'protocol': 'openai-chat',
        })['provider']
        self.service.v2.put_routes({'routes': {
            role: {'provider_id': provider['id'], 'model': 'demo-local'}
            for role in graph.NODE_IDS
        }})

    def test_writing_returns_exact_prose_and_bound_reviews_to_bot(self):
        chapter = self.service.create_chapter(self.pid, {'title': '完整交付'})
        self.demo_writers()
        self.upstream.side_effect = [
            self.response(self.decision('writing', chapter_id=chapter['id'])),
            self.response({'reply': '已阅读本次候选，请作者审阅后签收。', 'questions': []}),
        ]
        task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        result = task['steps'][0]['result']
        self.assertEqual(result['handoff']['status'], 'ready')
        self.assertEqual(result['child_status'], 'completed')
        final = self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts'][-1]
        self.assertEqual(final['run_id'], result['run_id'])
        self.assertEqual(result['artifact_id'], final['id'])
        self.assertEqual(result['content'], final['content'])
        self.assertEqual(result['completion_checks'], final['review'])
        references = {a['node_id']: a for a in result['source_artifacts']}
        self.assertEqual(references['final']['content_hash'], sha256_text(final['content']))
        self.assertEqual({a['source']['node_id'] for a in result['review_reports']}, {'actor', 'judge'})
        self.assertTrue(all(a['source']['id'] in final['parent_ids'] for a in result['review_reports']))
        report = json.loads(self.upstream.call_args_list[-1].kwargs['prompt'])
        self.assertEqual(report['delivery'], result)
        self.assertEqual(task['used_calls'], 10)  # 决策 + 八岗 + 实际交付汇总。
        saved = self.service.get_chapter(self.pid, chapter['id'])['chapter']
        self.assertEqual(saved['content'], '')
        self.assertIsNone(saved['committed_revision'])

    def test_writing_preflight_checks_all_remaining_routes_before_any_child_call(self):
        chapter = self.service.create_chapter(self.pid, {'title': '下游路由缺失'})
        with self.service.db.tx() as conn:
            conn.execute("DELETE FROM v2_routes WHERE node_id='voice'")
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('writing', chapter_id=chapter['id']))
        task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'failed', task)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(task['used_calls'], 1)
        self.assertIn('声线稿', task['error'])
        self.assertEqual(task['steps'][0]['action'], 'writing')
        self.assertEqual(task['steps'][0]['status'], 'failed')
        self.assertIn('声线稿', task['steps'][0]['error'])
        self.assert_no_children()

    def test_writing_preflight_allows_resume_without_unused_upstream_routes(self):
        chapter = self.service.create_chapter(self.pid, {'title': '只需定稿'})
        self.demo_writers()
        for role in graph.NODE_IDS[:-1]:
            wf = self.service.v2.get_workflow(self.pid, chapter['id'])
            content = canonical_json({'summary': '无重大问题。', 'issues': []}) if role in {'actor', 'judge'} else f'{role}：旅人补好屋顶，主人允许借宿一夜。'
            self.service.v2.add_artifact(self.pid, chapter['id'], {
                'node_id': role, 'content': content, 'expected_revision': wf['revision'],
            })
        before = self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts']
        with self.service.db.tx() as conn:
            for role in graph.NODE_IDS:
                if role != 'final':
                    conn.execute('DELETE FROM v2_routes WHERE node_id=?', (role,))
        self.upstream.side_effect = [
            self.response(self.decision('writing', chapter_id=chapter['id'])),
            self.response({'reply': '本次仅接续定稿，已有前稿保留。', 'questions': []}),
        ]
        task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        result = task['steps'][0]['result']
        self.assertEqual(result['handoff']['status'], 'ready')
        self.assertEqual([a['node_id'] for a in result['source_artifacts']], ['final'])
        self.assertEqual({a['source']['id'] for a in result['review_reports']},
                         {a['id'] for a in before if a['node_id'] in {'actor', 'judge'}})
        self.assertEqual(self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts'][:len(before)], before)
        self.assertEqual(task['used_calls'], 3)

    def test_writing_pause_returns_partial_draft_and_does_not_report_completion(self):
        chapter = self.service.create_chapter(self.pid, {'title': '预算暂停'})
        self.demo_writers()
        wf = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.service.v2.put_workflow(self.pid, chapter['id'], {
            'expected_revision': wf['revision'], 'settings': {'max_calls': 2},
        })
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('writing', chapter_id=chapter['id']))
        task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        result = task['steps'][0]['result']
        self.assertEqual(task['steps'][0]['status'], 'paused')
        self.assertEqual(result['handoff']['status'], 'partial')
        self.assertEqual(result['artifact_id'], '')
        self.assertEqual(result['content'], '')
        self.assertEqual(result['stopped_at'], 'scene')
        self.assertEqual(result['partial_draft']['source']['node_id'], 'action')
        self.assertTrue(result['partial_draft']['content'])
        self.assertEqual(self.upstream.call_count, 1)  # 不对中间稿额外调用“定稿完成”汇总。
        self.assertEqual(task['used_calls'], 3)

    def test_second_round_stops_at_scene_after_success_on_same_chapter(self):
        chapter = self.service.create_chapter(self.pid, {'title': '两轮交付'})
        cid = chapter['id']
        self.demo_writers()
        decision = self.response(self.decision('writing', chapter_id=cid))
        self.upstream.side_effect = [decision, self.response({'reply': '请审阅。', 'questions': []})]
        first = self.wait(self.start(chapter_id=cid))['steps'][0]['result']
        self.assertEqual(first['handoff']['status'], 'ready')
        self.service.save_chapter(self.pid, cid, {'expected_revision': 0, 'plan': '再写一版，改为清晨。'})
        original = prompts.demo_output
        def stop_at_scene(node, **values):
            if node == 'scene':
                raise RuntimeError('场景岗位中断')
            return original(node, **values)
        self.upstream.side_effect = [decision]
        with mock.patch.object(prompts, 'demo_output', side_effect=stop_at_scene):
            second = self.wait(self.start(chapter_id=cid))['steps'][0]['result']
        self.assertEqual(second['child_status'], 'failed')
        self.assertTrue(second['partial_draft']['content'])
        self.assertNotEqual(first['run_id'], second['run_id'])
        self.assertFalse(second['artifact_id'])
        self.assertTrue(any(a['id'] == first['artifact_id'] for a in self.service.v2.get_workflow(self.pid, cid)['artifacts']))

    def test_failed_run_never_returns_another_runs_final(self):
        chapter = self.service.create_chapter(self.pid, {'title': '历史定稿隔离'})
        self.service.v2.get_workflow(self.pid, chapter['id'])
        with self.service.db.tx() as conn:
            previous = store.insert_artifact(
                conn, project_id=self.pid, chapter_id=chapter['id'], node_id='final',
                content='另一运行的历史定稿。', revision=1, parent_ids=[], stale=False,
                mode='manual', model='', run_id='previous-run', review=None,
            )
            child = {'id': 'new-failed-run', 'chapter_id': chapter['id'], 'status': 'failed',
                     'baseline': workflows.input_fingerprint(conn, self.pid, chapter['id']),
                     'calls': '[]', 'current_node': 'skeleton', 'error': '本次尚未输出任何稿件。'}
            result = bot_handoff.writing_result(conn, self.pid, child)
        self.assertEqual(result['handoff']['status'], 'missing')
        self.assertEqual(result['artifact_id'], '')
        self.assertEqual(result['content'], '')
        self.assertNotIn(previous['id'], canonical_json(result))
        self.assertNotIn(previous['content'], canonical_json(result))

    def test_author_edit_between_child_finish_and_handoff_blocks_summary(self):
        chapter = self.service.create_chapter(self.pid, {'title': '迟到交付'})
        self.demo_writers()
        wait_child = self.bot._wait_child
        def changed_before_handoff(pid, tid):
            child = wait_child(pid, tid)
            self.service.save_chapter(self.pid, chapter['id'], {
                'expected_revision': 0, 'plan': '作者改变本章结局。',
            })
            return child
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('writing', chapter_id=chapter['id']))
        with mock.patch.object(self.bot, '_wait_child', side_effect=changed_before_handoff):
            task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        result = task['steps'][0]['result']
        self.assertEqual(result['handoff']['status'], 'stale')
        self.assertTrue(result['content'])  # 历史交付保留，不冒充当前有效成果。
        self.assertIn('来源已变化', task['reply'])
        self.assertEqual(self.upstream.call_count, 1)

    def test_author_edit_during_delivery_summary_drops_stale_conclusion(self):
        chapter = self.service.create_chapter(self.pid, {'title': '汇总来源变化'})
        self.demo_writers()
        def respond(**kwargs):
            if kwargs['system_prompt'].startswith('【Bot 总调度'):
                return self.response(self.decision('writing', chapter_id=chapter['id']))
            self.service.save_chapter(self.pid, chapter['id'], {
                'expected_revision': 0, 'plan': '作者在汇总期间修正本章任务。',
            })
            return self.response({'reply': '不应发布的旧版本结论。', 'questions': []})
        self.upstream.side_effect = respond
        task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(task['steps'][0]['result']['handoff']['status'], 'stale')
        self.assertIn('汇总期间', task['error'])
        self.assertNotIn('不应发布的旧版本结论', task['reply'])
        self.assertEqual(task['used_calls'], 10)
        logs = self.service.v2.logs(run_id=task['id'])['logs']
        self.assertIn('不应发布的旧版本结论', canonical_json(logs))

    def test_edit_after_summary_before_final_save_still_invalidates_receipt(self):
        chapter = self.service.create_chapter(self.pid, {'title': '落库前最后校验'})
        self.demo_writers()
        self.upstream.side_effect = [
            self.response(self.decision('writing', chapter_id=chapter['id'])),
            self.response({'reply': '不得误发的旧汇总结论。', 'questions': []}),
        ]
        summarize = self.bot._summarize
        def edit_after_summary(*args, **kwargs):
            reply = summarize(*args, **kwargs)
            self.service.save_chapter(self.pid, chapter['id'], {
                'expected_revision': 0, 'plan': '最后落库前的作者变更。',
            })
            return reply
        with mock.patch.object(self.bot, '_summarize', side_effect=edit_after_summary):
            task = self.wait(self.start(chapter_id=chapter['id']))
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(task['steps'][0]['result']['handoff']['status'], 'stale')
        self.assertNotIn('不得误发的旧汇总结论', task['reply'])
        self.assertIn('旧汇总未作为当前交付发布', task['reply'])

    def test_bot_writing_upward_question_continuation_and_delivery_share_one_budget(self):
        chapter = self.service.create_chapter(self.pid, {'title': '完整协作链'})
        self.demo_writers()
        self.service.v2.put_routes({'routes': {
            role: {'provider_id': self.provider['id'], 'model': 'actual-' + role}
            for role in ('skeleton', 'scene')
        }})
        wf = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.service.v2.put_workflow(self.pid, chapter['id'], {
            'expected_revision': wf['revision'], 'settings': {'max_calls': 10},
        })
        scene_calls = 0
        def respond(**kwargs):
            nonlocal scene_calls
            if kwargs['model'] == 'actual-steward':
                if kwargs['system_prompt'].startswith('【Bot 总调度'):
                    return self.response(self.decision('writing', chapter_id=chapter['id']))
                delivery = json.loads(kwargs['prompt'])['delivery']
                self.assertEqual(delivery['handoff']['status'], 'ready')
                self.assertIn('主屋不开放', canonical_json(delivery['completion_checks']))
                return self.response({'reply': '场景已取得上位答复，六阶候选交付，请作者审阅。', 'questions': []})
            if kwargs['model'] == 'actual-skeleton':
                if kwargs['system_prompt'].startswith('【上位答疑】'):
                    return self.response({'status': 'answered', 'answer': '仍只住柴房，主屋不开放。',
                                          'evidence': '只允借宿一夜，不交钥匙。'})
                return {'content': '骨架：旅人修屋换借宿；主人只允借宿一夜，不交钥匙。'}
            self.assertEqual(kwargs['model'], 'actual-scene')
            scene_calls += 1
            if scene_calls == 1:
                with self.service.db.read() as conn:
                    source = store.latest_artifact(conn, chapter['id'], 'skeleton')
                return {'content': prompts.QUESTION_PREFIX + canonical_json({
                    'kind': 'upstream_question', 'target': 'skeleton', 'artifact_id': source['id'],
                    'question': '借宿能否进入主屋？', 'reason': '需要确定场景移动边界。',
                    'evidence': '只允借宿一夜，不交钥匙。',
                })}
            self.assertIn('主屋不开放', kwargs['prompt'])
            return self.response({'content': '旅人在柴房歇下，主人仍保管钥匙。', 'dialogue_notes': []})
        self.upstream.side_effect = respond
        task = self.wait(self.start(chapter_id=chapter['id'], max_calls=12))
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(task['used_calls'], 12)
        self.assertEqual([call.kwargs['model'] for call in self.upstream.call_args_list],
                         ['actual-steward', 'actual-skeleton', 'actual-scene', 'actual-skeleton', 'actual-scene', 'actual-steward'])
        result = task['steps'][0]['result']
        self.assertEqual(result['calls'], 10)
        sources = self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts']
        self.assertEqual(len([a for a in sources if a['node_id'] == 'skeleton']), 1)
        self.assertEqual(len(sources), 8)
        self.assertNotIn(prompts.QUESTION_PREFIX, result['content'])
        self.assertIsNone(self.service.get_chapter(self.pid, chapter['id'])['chapter']['committed_revision'])

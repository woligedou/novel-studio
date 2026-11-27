"""Bot 内的结构化选择、作者回答接续和精确来源采用。"""
import json
import threading
from unittest import mock

from tests.helpers import DemoTestCase
from tests import test_bot_supervisor as bot_tests
from novel_studio.errors import ApiError
from novel_studio.v2 import bot_contract, bot_handoff, creation_context, creation_contract, prompts, store, workflows
from novel_studio.util import sha256_text


class BotInteractionTests(DemoTestCase):
    seed_demo = False
    decision = staticmethod(bot_tests.BotSupervisorTests.decision)
    response = staticmethod(bot_tests.BotSupervisorTests.response)
    start = bot_tests.BotSupervisorTests.start
    task = bot_tests.BotSupervisorTests.task
    wait = bot_tests.BotSupervisorTests.wait
    rows = bot_tests.BotSupervisorTests.rows
    assert_no_children = bot_tests.BotSupervisorTests.assert_no_children
    demo_writers = bot_tests.BotSupervisorTests.demo_writers

    def pending_judge(self, recommendation=None, *, question=False, max_calls=12, answer_status='answered'):
        chapter = self.service.create_chapter(self.pid, {'title': '重大剧情问题'})
        self.demo_writers()
        self.service.v2.put_routes({'routes': {'judge': {'provider_id': self.provider['id'], 'model': 'actual-judge'}}})
        skeleton, scene_calls = None, 0
        if question:
            wf = self.service.v2.get_workflow(self.pid, chapter['id'])
            wf = self.service.v2.put_workflow(self.pid,chapter['id'],{'expected_revision':wf['revision'],'settings':{'max_calls':24}})
            skeleton = self.service.v2.add_artifact(self.pid, chapter['id'], {
                'node_id': 'skeleton', 'content': '只允借宿一夜，不交钥匙。', 'expected_revision': wf['revision'],
            })['artifact']
            self.service.v2.put_routes({'routes': {
                role: {'provider_id': self.provider['id'], 'model': 'actual-' + role} for role in ('skeleton', 'scene')
            }})
        def respond(**kwargs):
            nonlocal scene_calls
            if kwargs['model'] == 'actual-scene':
                scene_calls += 1
                if scene_calls == 1:
                    return {'content': prompts.QUESTION_PREFIX + store.dumps({
                        'kind': 'upstream_question', 'target': 'skeleton', 'artifact_id': skeleton['id'],
                        'question': '是否能进入主屋？', 'reason': '确认行动边界。', 'evidence': skeleton['content'],
                    })}
                return self.response({'content': '他只在柴房住了一夜。', 'dialogue_notes': []})
            if kwargs['model'] == 'actual-skeleton':
                return self.response({'status': answer_status, 'answer': '主屋是否开放需要作者明确；当前只允许住柴房。' if answer_status != 'answered' else '主屋不开放，只住柴房。', 'evidence': skeleton['content']})
            if kwargs['model'] == 'actual-judge':
                with self.service.db.read() as conn:
                    evidence = store.latest_artifact(conn, chapter['id'], 'voice')['content'][:60]
                return self.response({'summary': '需要作者决定。', 'issues': [{
                    'location': '借宿条件', 'evidence': evidence, 'problem': '如何保留人物戒心？', 'severity': 'major',
                    'options': [{'id': 'keep', 'label': '保留边界', 'change': '不改变借宿结果。', 'impact': '保持情节。'},
                                {'id': 'explain', 'label': '增加解释', 'change': '增加一轮对话。', 'impact': '场景变长。'}],
                }]})
            if kwargs['system_prompt'].startswith('【Bot 剧情建议'):
                if callable(recommendation):
                    return recommendation(chapter, kwargs)
                return self.response(recommendation or {'reply': '建议保留边界。', 'recommendations': [
                    {'issue_index': 0, 'option_id': 'keep', 'reason': '保持已确认情节，避免无关扩写。'},
                ]})
            if kwargs['system_prompt'].startswith('【Bot 协作澄清'):
                return self.response({'reply': '上位岗位需要你明确借宿范围。', 'questions': [{
                    'id': 'Q1', 'question': '是否继续沿用柴房借宿的边界？',
                    'options': [{'id': 'keep', 'label': '继续只住柴房，保留钥匙边界', 'description': '不改变骨架事件。'},
                                {'id': 'replan', 'label': '先重拟上层安排', 'description': '暂停本章成文，讨论新方案。'}],
                    'recommended_option_id': 'keep', 'recommendation_reason': '优先沿用作者已有方向，避免扩大改动。',
                }]})
            return self.response(self.decision('writing', chapter_id=chapter['id']))
        self.upstream.side_effect = respond
        return chapter, self.wait(self.start(chapter_id=chapter['id'], max_calls=max_calls))

    def setUp(self):
        super().setUp()
        self.pid = self.service.create_project({'title': 'Bot 决策隔离测试', 'world': '雨夜不能翻越山口。'})['id']
        self.bot = self.service.v2.bot
        self.provider = self.service.v2.create_provider({
            'name': '受控模型', 'mode': 'remote', 'protocol': 'openai-chat',
            'base_url': 'http://127.0.0.1:1/v1', 'api_key': 'bot-interaction-private-key',
        })['provider']
        from novel_studio.v2.graph import ROLE_IDS
        self.service.v2.put_routes({'routes': {
            role: {'provider_id': self.provider['id'], 'model': 'actual-' + role} for role in ROLE_IDS
        }})
        patcher = mock.patch('novel_studio.v2.upstream.chat_completion')
        self.upstream = patcher.start()
        self.addCleanup(patcher.stop)
        self.upstream.side_effect = AssertionError('未配置的受控模型调用')

    @staticmethod
    def question():
        return {'id': 'Q1', 'question': '故事更偏向哪种体验？', 'options': [
            {'id': 'slow', 'label': '缓慢建立信任', 'description': '重视人物选择和日常代价。'},
            {'id': 'mystery', 'label': '围绕秘密推进', 'description': '悬疑更强，但需要更精确的线索安排。'},
        ], 'recommended_option_id': 'slow', 'recommendation_reason': '更符合作者强调的人情与代价。'}

    def ask(self):
        decision = self.decision('ask')
        decision['questions'] = [self.question()]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(decision)
        return self.wait(self.start(instruction='原始目标：写一个雨夜借宿、重人情代价的故事。'))

    def test_structured_question_preserves_recommendation_and_custom_choice(self):
        task = self.ask()
        self.assertEqual(task['status'], 'awaiting_author')
        q = task['questions'][0]
        self.assertEqual(q['recommended_option_id'], 'slow')
        self.assertTrue(q['allow_custom'])
        self.assertEqual(len(q['options']), 2)
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)

    def test_missing_and_empty_options_accept_custom_answers_only(self):
        for fields in ({}, {'options': []}):
            result = bot_contract.decision(self.decision('ask') | {'questions': [{'id': 'Q1', 'question': '希望如何收尾？'} | fields]})
            questions = result['decision_questions']
            self.assertEqual(questions[0]['options'], [])
            self.assertEqual(bot_contract.answers_for(questions, {'Q1': {'custom': '开放结尾'}})['Q1']['text'], '开放结尾')
            with self.assertRaises(ApiError):
                bot_contract.answers_for(questions, {'Q1': {'option_id': 'fake'}})

    def test_chapter_question_survives_edits_to_another_chapter(self):
        first, other = [self.service.create_chapter(self.pid, {'title': title}) for title in ('开始', '后续')]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('ask') | {'questions': [self.question()]})
        task = self.wait(self.start(chapter_id=first['id']))
        self.service.save_chapter(self.pid, other['id'], {'expected_revision': 0, 'title': other['title'], 'content': '另章修改。'})
        self.assertTrue(self.task(task['id'])['questions_current'])
        self.service.save_chapter(self.pid, first['id'], {'expected_revision': 0, 'title': first['title'], 'content': '本章修改。'})
        self.assertFalse(self.task(task['id'])['questions_current'])

    def test_idle_poll_skips_full_read_until_next_write(self):
        state = self.bot.state(self.pid)
        with mock.patch('novel_studio.v2.creation_context.project_hash', side_effect=AssertionError):
            self.assertTrue(self.bot.state(self.pid, state['version'])['unchanged'])
        self.service.create_chapter(self.pid, {'title': '变化'})
        self.assertNotEqual(self.bot.state(self.pid, state['version'])['version'], state['version'])

    def test_final_adoption_rejects_a_different_run(self):
        chapter, final = self.source_final()
        with self.assertRaises(ApiError):
            self.service.save_chapter(self.pid, chapter['id'], {'expected_revision': 0, 'content': final['content'],
                'source_artifact_id': final['id'], 'source_run_id': 'another-run'})
        self.assertEqual(self.service.get_chapter(self.pid, chapter['id'])['chapter']['revision'], 0)

    def test_legacy_text_question_still_accepts_custom_reply(self):
        value = self.decision('ask')
        value['questions'] = ['希望结尾留下什么感受？']
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(value)
        task = self.wait(self.start())
        self.assertEqual(task['questions'][0]['options'], [])
        self.assertTrue(task['questions'][0]['allow_custom'])

    @staticmethod
    def malformed_plan():
        # 复现正式上游的形状：arguments 后多关了一次最外层对象，后面仍有外层字段。
        return ('{"reply":"将生成节纲候选。","action":"direction","arguments":{"instruction":"保留雨夜借宿的方向。"}},'
                '"reason":"沿用作者选择。","expected_result":"待确认候选。","questions":[]}')

    def test_invalid_json_reports_location_retains_usage_and_never_dispatches(self):
        raw = self.malformed_plan()
        self.upstream.side_effect = None
        self.upstream.return_value = {'content': raw, 'usage': {'total_tokens': 23}, 'model': 'actual-returned', 'transport': 'stream'}
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        self.assertTrue(task['can_retry_plan'])
        self.assertIn('JSON 格式错误', task['error'])
        self.assertIn('多余内容或括号', task['error'])
        self.assertNotIn('JSONDecodeError', task['error'])
        log = self.rows('v2_logs')[0]
        self.assertEqual(log['output'], raw)
        self.assertEqual(json.loads(log['usage']), {'total_tokens': 23})
        self.assertEqual(log['model'], 'actual-returned')
        meta = json.loads(log['observation'])
        self.assertTrue(meta['response_complete'])
        self.assertEqual(meta['response_error']['reason'], 'Extra data')
        self.assertEqual(meta['transport'], 'stream')
        self.assertGreater(meta['response_error']['column'], 1)
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.upstream.call_count, 1)
        self.assert_no_children()

    def test_dispatch_with_incidental_question_still_fails_closed(self):
        value = self.decision('direction')
        value['questions'] = [self.question()]
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(value)
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        self.assertTrue(task['can_retry_plan'])
        self.assertIn('不能同时派工', task['error'])
        self.assertEqual(json.loads(self.rows('v2_logs')[0]['output']), value)
        self.assertEqual(json.loads(self.rows('v2_logs')[0]['observation'])['response_error']['kind'], 'contract')
        self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 1)

    def test_manual_reanalysis_keeps_original_goal_and_answer_without_rewriting_failure(self):
        source = self.ask()
        self.upstream.side_effect = None
        self.upstream.return_value = {'content': self.malformed_plan()}
        failed = self.wait(self.bot.respond(self.pid, source['id'], {
            'request_id': 'answer-before-format-error', 'answers': {'Q1': {'option_id': 'mystery'}},
        })['task']['id'])
        self.assertTrue(failed['can_retry_plan'])
        before = next(log for log in self.rows('v2_logs') if log['run_id'] == failed['id'])
        self.upstream.reset_mock()
        self.upstream.side_effect = [
            self.response(self.decision('direction')),
            self.response(creation_contract.demo('direction')),
            self.response({'reply': '新的方向候选已形成。', 'questions': []}),
        ]
        # 前端重试复用原 start/context_task_id 入口；这是作者新启动的一轮，而非后台自动补发。
        retried = self.wait(self.start(instruction=failed['instruction'], context_task_id=failed['id']))
        self.assertEqual(retried['status'], 'awaiting_author', retried)
        chief = self.upstream.call_args_list[1].kwargs['prompt']
        self.assertIn('原始目标：写一个雨夜借宿', chief)
        self.assertIn('围绕秘密推进', chief)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertTrue(self.task(failed['id'])['can_retry_plan'])
        self.assertEqual(before, next(log for log in self.rows('v2_logs') if log['run_id'] == failed['id']))
        self.assertEqual(self.rows('v3_creation_revisions')[0]['status'], 'proposed')

    def test_truncated_or_unparseable_control_json_is_not_repaired(self):
        self.upstream.side_effect = None
        for raw in ('{"reply":"缺少结尾', '{"reply":"答复","action":"reply",}', '这里是结果：{"action":"direction"}'):
            with self.subTest(raw=raw):
                self.upstream.return_value = {'content': raw}
                task = self.wait(self.start())
                self.assertEqual(task['status'], 'failed', task)
                self.assertEqual(self.rows('v2_logs')[-1]['output'], raw)
                self.assert_no_children()
        self.assertEqual(self.upstream.call_count, 3)

    def test_legacy_format_failure_is_retryable_but_cancelled_task_is_not(self):
        self.upstream.side_effect = None
        self.upstream.return_value = {'content': self.malformed_plan()}
        task = self.wait(self.start())
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET error='Bot 返回未通过校验：JSONDecodeError' WHERE id=?", (task['id'],))
        self.assertTrue(self.task(task['id'])['can_retry_plan'])
        with self.service.db.tx() as conn:
            conn.execute('UPDATE v3_bot_tasks SET cancel_requested=1 WHERE id=?', (task['id'],))
        self.assertFalse(self.task(task['id'])['can_retry_plan'])

    def test_bot_prompt_separates_blocking_questions_from_dispatch(self):
        self.assertIn('派工动作时，questions 必须为 []', bot_contract.SYSTEM)
        self.assertIn('不阻塞本次任务的提醒可以放在 reply', bot_contract.SYSTEM)
        for prompt in (bot_contract.SYSTEM, bot_contract.REPORT_SYSTEM, bot_contract.RECOMMEND_SYSTEM, bot_contract.CLARIFY_SYSTEM):
            self.assertIn('只输出一个完整', prompt)
            self.assertIn('不能提前闭合最外层对象', prompt)

    def test_parent_cannot_be_misused_as_a_revision_source(self):
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('direction'))
        # 用真实候选作为上级，复现 Bot 将父级同时填入 source_revision_id 的错误。
        self.upstream.return_value = self.response(creation_contract.demo('direction'))
        job = self.service.v2.creation.start(self.pid, {'kind': 'direction'})['job']['id']
        import time
        for _ in range(300):
            state = self.service.v2.creation.state(self.pid)
            finished = next(j for j in state['jobs'] if j['id'] == job)
            if finished['status'] != 'running':
                break
            time.sleep(.01)
        rid = finished['result']['revision_id']
        self.service.v2.creation.decision(self.pid, rid, {'decision': 'approve', 'option_key': 'D1'})
        self.upstream.reset_mock()
        self.upstream.return_value = self.response(self.decision('book', parent_id=rid, source_revision_id=rid))
        task = self.wait(self.start())
        self.assertEqual(task['status'], 'failed', task)
        self.assertIn('source_revision_id', task['error'])
        self.assertEqual(len(self.rows('v3_creation_jobs')), 1)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertIn('首次生成必须省略 source_revision_id', bot_contract.SYSTEM)

    def test_custom_answer_is_persistent_and_handed_to_specialist_with_original_goal(self):
        source = self.ask()
        self.upstream.reset_mock()
        self.upstream.side_effect = [
            self.response(self.decision('direction')),
            self.response(creation_contract.demo('direction')),
            self.response({'reply': '已按作者自定义方向形成新候选。', 'questions': []}),
        ]
        result = self.bot.respond(self.pid, source['id'], {
            'request_id': 'custom-one', 'answers': {'Q1': {'custom': '前半温暖，后半揭示主人也在说谎。'}},
        })
        task = self.wait(result['task']['id'])
        self.assertEqual(task['status'], 'awaiting_author', task)
        original = self.task(source['id'])
        self.assertEqual(original['status'], 'completed')
        self.assertEqual(original['author_response']['next_task_id'], task['id'])
        self.assertIn('前半温暖', original['author_response']['answers']['Q1']['text'])
        prompt = self.upstream.call_args_list[1].kwargs['prompt']
        self.assertIn('原始目标', prompt)
        self.assertIn('主人也在说谎', prompt)
        self.assertIn('author_clarifications', prompt)
        self.assertEqual(self.rows('v3_creation_revisions')[0]['status'], 'proposed')

    def test_same_answer_request_is_idempotent_even_after_completion(self):
        source = self.ask()
        self.upstream.reset_mock()
        self.upstream.return_value = self.response(self.decision('reply'))
        payload = {'request_id': 'one-answer', 'answers': {'Q1': {'option_id': 'slow'}}}
        first = self.bot.respond(self.pid, source['id'], payload)['task']
        self.wait(first['id'])
        second = self.bot.respond(self.pid, source['id'], payload)['task']
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(self.upstream.call_count, 1)
        self.assertEqual(len(self.bot.state(self.pid)['tasks']), 2)
        with self.assertRaises(ApiError):
            self.bot.respond(self.pid, source['id'], {'request_id': 'different-answer', 'answers': {'Q1': {'option_id': 'mystery'}}})

    def test_invalid_answers_do_not_start_a_new_task(self):
        source = self.ask()
        self.upstream.reset_mock()
        for answers in ({}, {'Q1': {'option_id': 'invented'}}, {'Q1': {'option_id': 'slow', 'custom': '同时又自定义'}},
                        {'Q1': {'custom': ''}}, {'Q1': {'custom': '回答', 'approve': True}}, {'Q2': {'custom': '别的问题'}}):
            with self.subTest(answers=answers), self.assertRaises(ApiError):
                self.bot.respond(self.pid, source['id'], {'request_id': 'invalid', 'answers': answers})
        self.upstream.assert_not_called()
        self.assertEqual(len(self.bot.state(self.pid)['tasks']), 1)

    def test_stale_or_other_project_question_cannot_be_answered(self):
        source = self.ask()
        self.upstream.reset_mock()
        other = self.service.create_project({'title': '另一部作品'})['id']
        payload = {'request_id': 'answer', 'answers': {'Q1': {'option_id': 'slow'}}}
        with self.assertRaises(ApiError):
            self.bot.respond(other, source['id'], payload)
        self.service.update_project(self.pid, {'world': '作者已改变世界规则。'})
        with self.assertRaises(ApiError) as err:
            self.bot.respond(self.pid, source['id'], payload)
        self.assertEqual(err.exception.code, 'BOT_QUESTION_STALE')
        self.upstream.assert_not_called()

    def test_recommendation_must_reference_a_real_option_and_unique_ids(self):
        for overrides in ({'recommended_option_id': 'fake'}, {'recommendation_reason': ''},
                          {'options': [self.question()['options'][0]] * 2}):
            value = self.decision('ask')
            value['questions'] = [self.question() | overrides]
            with self.subTest(overrides=overrides), self.assertRaises(ApiError):
                bot_contract.decision(value)

    def source_final(self, text='旅人修好屋檐，主人允许借宿一夜。'):
        chapter = self.service.create_chapter(self.pid, {'title': 'Bot 内验收'})
        self.service.v2.get_workflow(self.pid, chapter['id'])
        with self.service.db.tx() as conn:
            final = store.insert_artifact(conn, project_id=self.pid, chapter_id=chapter['id'], node_id='final',
                content=text, revision=1, parent_ids=[], stale=False, mode='manual', model='', run_id=None, review=None)
        return chapter, final

    def test_final_adoption_checks_exact_source_inside_save_transaction(self):
        chapter, final = self.source_final()
        saved = self.service.save_chapter(self.pid, chapter['id'], {
            'expected_revision': 0, 'content': final['content'], 'source_artifact_id': final['id'],
        })
        self.assertEqual(saved['content'], final['content'])
        self.assertEqual(saved['revision'], 1)
        self.assertIsNone(saved['committed_revision'])
        workflow = self.service.v2.get_workflow(self.pid, chapter['id'])
        latest = next(a for a in workflow['artifacts'] if a['id'] == final['id'])
        self.assertFalse(latest['stale'])
        self.assertEqual(latest['review']['author_adoption']['chapter_revision'], 1)

    def test_exact_adoption_keeps_delivery_current_but_later_author_edit_does_not(self):
        chapter, final = self.source_final()
        with self.service.db.read() as conn:
            baseline = workflows.input_fingerprint(conn, self.pid, chapter['id'])
        receipt = {'chapter_id': chapter['id'], 'artifact_id': final['id'], 'input_fingerprint': baseline,
                   'source_artifacts': [{'node_id': 'final', 'id': final['id'], 'content_hash': sha256_text(final['content'])}]}
        self.service.save_chapter(self.pid, chapter['id'], {
            'expected_revision': 0, 'content': final['content'], 'source_artifact_id': final['id'],
        })
        with self.service.db.read() as conn:
            self.assertTrue(bot_handoff.writing_current(conn, self.pid, receipt)[0])
        self.service.save_chapter(self.pid, chapter['id'], {'expected_revision': 1, 'content': final['content'] + '作者补了一句。'})
        with self.service.db.read() as conn:
            self.assertFalse(bot_handoff.writing_current(conn, self.pid, receipt)[0])
        self.assertTrue(next(a for a in self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts'] if a['id'] == final['id'])['stale'])

    def test_adoption_with_changed_plan_still_invalidates_original_draft(self):
        chapter, final = self.source_final()
        self.service.save_chapter(self.pid, chapter['id'], {
            'expected_revision': 0, 'content': final['content'], 'plan': '作者改变本章任务。', 'source_artifact_id': final['id'],
        })
        current = next(a for a in self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts'] if a['id'] == final['id'])
        self.assertTrue(current['stale'])
        self.assertNotIn('author_adoption', current['review'] or {})

    def test_signing_current_or_future_chapter_does_not_change_earlier_creative_input(self):
        chapter, final = self.source_final()
        self.service.save_chapter(self.pid, chapter['id'], {
            'expected_revision': 0, 'content': final['content'], 'source_artifact_id': final['id'],
        })
        def commit(cid, revision, key):
            check = self.service.check_chapter(self.pid, cid, {'expected_revision': revision})
            self.service.commit_chapter(self.pid, cid, {'expected_revision': revision, 'check_id': check['id'],
                'idempotency_key': key, 'acknowledge_insufficient': True, 'acknowledgement_reason': '隔离测试明确接受partial覆盖。'})
        commit(chapter['id'], 1, 'first-semantic-sign')
        second = self.service.create_chapter(self.pid, {'title': '未来章'})
        self.service.save_chapter(self.pid, second['id'], {'expected_revision': 0, 'content': '旅人次日离开旧屋。'})
        commit(second['id'], 1, 'second-semantic-sign')
        current = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertFalse(next(a for a in current['artifacts'] if a['id'] == final['id'])['stale'])
        self.service.update_project(self.pid, {'world': '作者确实改变世界设定。'})
        current = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertTrue(next(a for a in current['artifacts'] if a['id'] == final['id'])['stale'])

    def test_legacy_fingerprint_migration_does_not_resurrect_stale_artifacts(self):
        chapter, final = self.source_final()
        with self.service.db.tx() as conn:
            legacy = workflows.input_fingerprint(conn, self.pid, chapter['id'], legacy_revision=True)
            conn.execute('UPDATE v2_workflows SET input_fingerprint=? WHERE chapter_id=?', (legacy, chapter['id']))
        current = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertFalse(next(a for a in current['artifacts'] if a['id'] == final['id'])['stale'])
        with self.service.db.tx() as conn:
            conn.execute('UPDATE v2_artifacts SET stale=1 WHERE id=?', (final['id'],))
            conn.execute('UPDATE v2_workflows SET input_fingerprint=? WHERE chapter_id=?', (legacy, chapter['id']))
        current = self.service.v2.get_workflow(self.pid, chapter['id'])
        self.assertTrue(next(a for a in current['artifacts'] if a['id'] == final['id'])['stale'])

    def test_old_or_modified_final_cannot_overwrite_current_chapter(self):
        chapter, final = self.source_final()
        with self.assertRaises(ApiError):
            self.service.save_chapter(self.pid, chapter['id'], {
                'expected_revision': 0, 'content': '不是所选定稿的原文。', 'source_artifact_id': final['id'],
            })
        with self.service.db.tx() as conn:
            store.insert_artifact(conn, project_id=self.pid, chapter_id=chapter['id'], node_id='final',
                content='已经生成的新定稿。', revision=2, parent_ids=[], stale=False, mode='manual', model='', run_id=None, review=None)
        with self.assertRaises(ApiError) as err:
            self.service.save_chapter(self.pid, chapter['id'], {
                'expected_revision': 0, 'content': final['content'], 'source_artifact_id': final['id'],
            })
        self.assertEqual(err.exception.code, 'STALE_FINAL_SOURCE')
        self.assertEqual(self.service.get_chapter(self.pid, chapter['id'])['chapter']['content'], '')

    def test_settings_save_refuses_changed_author_data(self):
        with self.service.db.read() as conn:
            before = creation_context.project_hash(conn, self.pid)
        self.service.update_project(self.pid, {'world': '作者手动更新后的世界规则。'})
        with self.assertRaises(ApiError) as err:
            self.service.update_project(self.pid, {'world': '迟到的候选设定。', 'expected_project_hash': before})
        self.assertEqual(err.exception.code, 'PROJECT_INPUT_CHANGED')
        self.assertEqual(self.service.get_project(self.pid)['project']['world'], '作者手动更新后的世界规则。')

    def test_opening_default_workflow_during_bot_analysis_is_not_an_author_edit(self):
        chapter = self.service.create_chapter(self.pid, {'title': '首次打开工作面板'})
        def read_panel(**kwargs):
            self.service.v2.get_workflow(self.pid, chapter['id'])
            return self.response(self.decision('reply'))
        self.upstream.side_effect = read_panel
        result = self.wait(self.start())
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(self.upstream.call_count, 1)

    def test_refreshing_derived_stale_markers_does_not_invalidate_a_bot_question(self):
        chapter, final = self.source_final()
        self.service.save_chapter(self.pid, chapter['id'], {'expected_revision': 0, 'content': final['content']})
        source = self.ask()
        self.service.v2.get_workflow(self.pid, chapter['id'])
        self.upstream.side_effect = None
        self.upstream.return_value = self.response(self.decision('reply'))
        following = self.bot.respond(self.pid, source['id'], {
            'request_id': 'after-normal-refresh', 'answers': {'Q1': {'option_id': 'slow'}},
        })['task']
        self.assertEqual(self.wait(following['id'])['status'], 'completed')

    def test_custom_author_note_survives_an_explicit_next_stage(self):
        source = self.ask()
        self.upstream.return_value = self.response(self.decision('reply'))
        custom = self.wait(self.start(context_task_id=source['id'], author_note='新增要求：不要突然出现救兵。'))
        self.upstream.reset_mock()
        self.upstream.side_effect = [
            self.response(self.decision('direction')),
            self.response(creation_contract.demo('direction')),
            self.response({'reply': '新阶段保留了作者要求。', 'questions': []}),
        ]
        next_task = self.wait(self.start(context_task_id=custom['id'], instruction='现在进入下一项创作任务。'))
        self.assertEqual(next_task['status'], 'awaiting_author', next_task)
        self.assertIn('不要突然出现救兵', self.upstream.call_args_list[1].kwargs['prompt'])

    def test_context_cannot_be_borrowed_from_another_project(self):
        source = self.ask()
        other = self.service.create_project({'title': '另一项目'})['id']
        self.upstream.reset_mock()
        with self.assertRaises(ApiError):
            self.bot.start(other, {'instruction': '继续', 'context_task_id': source['id']})
        self.upstream.assert_not_called()

    def test_major_judge_issue_automatically_gets_a_version_bound_recommendation(self):
        chapter, task = self.pending_judge()
        self.assertEqual(task['status'], 'awaiting_author', task)
        result = task['steps'][0]['result']
        judge = self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts'][-1]
        self.assertEqual(result['decision_recommendations']['judge_artifact_id'], judge['id'])
        self.assertEqual(result['decision_recommendations']['items'][0]['option_id'], 'keep')
        self.assertEqual(task['used_calls'], 9)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertEqual(self.rows('v2_decisions'), [])
        self.assertEqual(result['handoff']['status'], 'partial')

    def test_made_up_judge_recommendation_is_not_displayed_or_executed(self):
        _, task = self.pending_judge({'reply': '无效推荐。', 'recommendations': [
            {'issue_index': 0, 'option_id': 'invented', 'reason': '不能新增实际不存在的方案。'},
        ]})
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertNotIn('decision_recommendations', task['steps'][0]['result'])
        self.assertIn('推荐未完成', task['reply'])
        self.assertEqual(self.rows('v2_decisions'), [])
        self.assertEqual(self.upstream.call_count, 3)

    def test_changed_judge_source_drops_late_recommendation(self):
        def change(chapter, kwargs):
            self.service.save_chapter(self.pid, chapter['id'], {'expected_revision': 0, 'plan': '作者改变本章任务。'})
            return self.response({'reply': '不应发布的旧建议。', 'recommendations': [
                {'issue_index': 0, 'option_id': 'keep', 'reason': '旧输入的判断。'},
            ]})
        _, task = self.pending_judge(change)
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertNotIn('decision_recommendations', task['steps'][0]['result'])
        self.assertEqual(task['steps'][0]['result']['handoff']['status'], 'stale')
        self.assertNotIn('不应发布的旧建议', task['reply'])
        self.assertEqual(self.rows('v2_decisions'), [])

    def test_judge_recommendation_does_not_exceed_shared_budget_after_upward_calls(self):
        _, task = self.pending_judge(question=True, max_calls=9)
        self.assertEqual(task['status'], 'budget_exhausted', task)
        self.assertEqual(task['used_calls'], 1)
        self.assertEqual(self.upstream.call_count, 1)
        self.assertFalse(task['child_id']); self.assertIn('起步预留',task['error'])
        self.assertEqual(self.rows('v2_decisions'), [])

    def test_recommendation_network_error_preserves_choices_without_retry(self):
        def unavailable(chapter, kwargs):
            raise ApiError('CONTROLLED_RECOMMENDATION_ERROR', '受控推荐失败。', status=502)
        _, task = self.pending_judge(unavailable)
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertIn('推荐未完成', task['reply'])
        self.assertEqual(task['used_calls'], 9)
        self.assertEqual(self.upstream.call_count, 3)
        self.assertNotIn('decision_recommendations', task['steps'][0]['result'])
        self.assertEqual(self.rows('v2_decisions'), [])

    def test_upper_agent_author_pause_becomes_recommended_questions_in_bot(self):
        chapter, task = self.pending_judge(question=True, answer_status='needs_author')
        self.assertEqual(task['status'], 'awaiting_author', task)
        self.assertEqual(task['questions'][0]['recommended_option_id'], 'keep')
        self.assertEqual(task['steps'][0]['result']['stop_code'], 'UPSTREAM_NEEDS_AUTHOR')
        self.assertTrue(task['steps'][0]['result']['consultations'])
        self.assertEqual(task['used_calls'], 5)
        following = self.bot.respond(self.pid, task['id'], {
            'request_id': 'keep-upper-boundary', 'answers': {'Q1': {'option_id': 'keep'}},
        })['task']
        self.assertEqual(self.wait(following['id'])['status'], 'awaiting_author')
        scene_calls = [call.kwargs for call in self.upstream.call_args_list if call.kwargs['model'] == 'actual-scene']
        self.assertIn('继续只住柴房，保留钥匙边界', scene_calls[-1]['prompt'])
        self.assertEqual(self.rows('v2_decisions'), [])

    def test_cancelling_judge_recommendation_preserves_drafts_and_syncs_child_status(self):
        entered, release = threading.Event(), threading.Event()
        result, errors = [], []
        def slow(chapter, kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('测试未释放受控推荐调用。')
            return self.response({'reply': '取消后不发布。', 'recommendations': [
                {'issue_index': 0, 'option_id': 'keep', 'reason': '受控建议。'},
            ]})
        def execute():
            try:
                result.append(self.pending_judge(slow))
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=execute)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            task = self.bot.state(self.pid)['tasks'][0]
            self.bot.cancel(self.pid, task['id'])
        finally:
            release.set()
            worker.join(timeout=8)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        chapter, task = result[0]
        self.assertEqual(task['status'], 'cancelled')
        self.assertEqual(task['steps'][0]['status'], 'cancelled')
        self.assertEqual(task['used_calls'], 9)
        self.assertNotIn('decision_recommendations', task['steps'][0]['result'])
        self.assertEqual(len(self.service.v2.get_workflow(self.pid, chapter['id'])['artifacts']), 7)
        self.assertEqual(self.rows('v2_decisions'), [])

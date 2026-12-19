"""Bot 总调度：观察、有限派工、实际交付回传；不拥有作者批准权限。"""
from __future__ import annotations

import json
import threading
import time

from ..errors import ApiError, not_found, validation
from ..util import canonical_json, new_id, require_int, require_text, utc_now
from . import activity, bot_context, bot_contract, bot_handoff, creation_contract, creation_context, observation, prompts, store, upstream
from .creation import idle
from .steward import memory_context, parse_output, project

CHILD_TABLES = {'creation': 'v3_creation_jobs', 'writing': 'v2_runs', 'steward': 'v2_steward_jobs'}


class BotShutdown(Exception):
    """关闭时保留 running 供重启恢复，不再让后台访问已关闭数据库。"""


def task_payload(row):
    value = dict(row)
    steps = store.loads(row['steps'], [])
    value['author_context'] = next((s for s in steps if s.get('action') == 'author_response'), None)
    value['steps'] = [s for s in steps if s.get('action') != 'author_response']
    value['cancel_requested'] = bool(row['cancel_requested'])
    last = value['steps'][-1] if value['steps'] else {}
    value['questions'] = last.get('questions', []) if last.get('action') != 'author_response' else []
    value['author_response'] = last.get('author_response')
    value['memory_guidance'] = last.get('memory_guidance')
    value['memory_authorization'] = next((s['memory_authorization'] for s in steps if s.get('memory_authorization')),None)
    value['memory_navigation'] = last.get('memory_navigation')
    # 只为尚未派工的格式/合同失败提供重新分析入口，不能把已运行的子任务重复启动。
    value['can_retry_plan'] = (
        row['status'] == 'failed' and not row['cancel_requested'] and not row['child_id'] and not value['steps']
        and ((row['error'] or '').startswith(('Bot 调度 JSON 格式错误', 'Bot 调度返回不符合交接要求'))
             or row['error'] == 'Bot 返回未通过校验：JSONDecodeError')
    )
    return value


class BotSupervisor:
    def __init__(self, service):
        self.instance_id = new_id('instance')
        self.service, self.db, self.providers = service, service.db, service.providers
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.threads = set()
        # 叶子服务先恢复自己的任务；总调度只记中断，不自动再次付费调用。
        with self.db.tx() as conn:
            for row in conn.execute("SELECT * FROM v3_bot_tasks WHERE status='running'").fetchall():
                self._recover_parent(conn, row)

    def _recover_parent(self, conn, row):
        """对子任务先恢复后的终态作对账；只回写父任务，不重跑或改写子任务。"""
        row = dict(row)
        self._account(conn, row)
        steps = store.loads(row['steps'], [])
        error = 'Bot 被服务重启中断；已有专业成果和日志保留，没有自动重试。'
        reply = 'Bot 任务因服务重启而中断。请检查保留的任务结果后再明确继续。'
        status = 'failed'
        child = None
        if row['child_id'] and row['child_type'] in CHILD_TABLES:
            child = conn.execute(f"SELECT * FROM {CHILD_TABLES[row['child_type']]} WHERE id=?", (row['child_id'],)).fetchone()
        step = next((item for item in reversed(steps) if item.get('child_id') == row['child_id'] and row['child_id']), None)
        if child is not None:
            child = dict(child)
            if child['status'] == 'running':
                # 子任务仍持有真实执行权时，父任务必须继续占用作品租约；不得伪造终态。
                if step is not None:
                    step.update(status='running', error='专业子任务仍在运行；恢复对账暂不释放作品租约。')
                conn.execute('UPDATE v3_bot_tasks SET steps=?,phase=?,reply=?,error=?,updated_at=? WHERE id=?',
                             (store.dumps(steps), 'recovering_child',
                              '专业子任务仍在运行，Bot 暂不接管或重复派工；请等待子任务进入终态后再处理。',
                              error, utc_now(), row['id']))
                conn.execute("UPDATE v2_logs SET status='failed',error=? WHERE run_id=? AND status='running'",
                             (error, row['id']))
                return
            if step is not None:
                recovery_error = ''
                try:
                    result = self._result(conn, row, child)
                except Exception as exc:
                    # 恢复路径不能因损坏的交付 JSON 或缺失稿件把整个服务启动卡死。
                    result = {'job_id': child['id'], 'status': child['status'],
                              'recovery_error': type(exc).__name__}
                    recovery_error = f'子任务结果回执恢复失败：{type(exc).__name__}。请直接检查子任务记录。'
                step.update(status=child['status'], result=result,
                            error=child.get('error', '') or recovery_error)
            if row['cancel_requested']:
                # 取消不抹去已经提交的专业成果，也不能被迟到完成覆盖为待续接。
                status = 'cancelled'
                error = child.get('error', '')
                reply = 'Bot 取消请求已保留；专业子任务的实际结果和日志仍可检查，没有自动继续。'
            elif child['status'] == 'completed':
                status = 'awaiting_author'
                error = ''
                reply = '专业子任务已完成，结果和审阅材料已回传。Bot 汇总因服务重启未完成；请直接检查实际交付并决定下一步。没有自动再次调用模型。'
            elif child['status'] == 'paused':
                status = 'awaiting_author'
                error = child.get('error', '')
                reply = '专业子任务已暂停，停点、已有稿件和日志已回传。请处理暂停原因后再明确继续。没有自动重试。'
            elif child['status'] == 'cancelled' or row['cancel_requested']:
                status = 'cancelled'
                error = child.get('error', '')
                reply = '专业子任务已取消；已有成果和日志保留，没有自动重试。'
            else:
                error = child.get('error') or error
                reply = '专业子任务未完成，实际状态及已有成果已回传。请查看失败记录后再明确重试。'
        elif row['child_id']:
            error = 'Bot 子任务关联记录不存在；未释放为可继续运行状态，也未自动重建子任务。'
            reply = 'Bot 找不到原子任务记录，已保留关联编号并停止自动执行。请核对日志后再明确处理。'
            if step is not None:
                step.update(status='failed', error=error)
        elif steps and steps[-1].get('status') == 'completed':
            # 例如章纲物化已提交、Bot 尚未进入下一调度轮；结果存在，不伪造下一步完成。
            status = 'awaiting_author'
            error = ''
            reply = '最近一步已完成并留有结果；后续调度因服务重启停止。请检查结果后再明确继续。没有自动再次调用模型。'
        elif steps and steps[-1].get('status') in {'proposed', 'dispatching', 'running'}:
            # 父任务已记录要派工但没有子任务 ID，不能把步骤留在“派工中”或自动补派。
            step = steps[-1]
            step.update(status='failed', error='服务重启时未找到已绑定的专业子任务；没有自动重建或重试。')
            error = step['error']
            reply = 'Bot 在子任务绑定完成前因服务重启中断。没有自动重新派工；请核对任务记录后明确继续。'
        steps = [item for item in steps]
        conn.execute("UPDATE v3_bot_tasks SET steps=?,status=?,phase='finished',reply=?,error=?,updated_at=? WHERE id=?",
                     (store.dumps(steps), status, reply, error, utc_now(), row['id']))
        conn.execute("UPDATE v2_logs SET status='failed',error=? WHERE run_id=? AND status='running'", (error or reply, row['id']))
        if not row['cancel_requested']:
            audit=activity.memory_failure(conn,row['child_id'] or row['id'])
            if audit:
                self._memory_wait(row['project_id'],row['id'],audit)

    def close(self):
        self.stop.set()
        with self.lock:
            threads = list(self.threads)
        for thread in threads:
            thread.join(timeout=2)

    def _task(self, conn, pid, tid):
        row = conn.execute('SELECT * FROM v3_bot_tasks WHERE project_id=? AND id=?', (pid, tid)).fetchone()
        if row is None:
            raise not_found('BOT_TASK_NOT_FOUND', 'Bot 任务不存在或不属于此作品。')
        return row

    def state(self, pid, since=''):
        with self.db.read() as conn:
            project(conn, pid)
            # 空闲窗口只核对单连接写计数与其他连接提交的版本。重启会更换实例标识。
            version = f'{self.instance_id}:{pid}:{conn.total_changes}:{conn.execute("PRAGMA data_version").fetchone()[0]}'
            if since == version:
                return {'unchanged': True, 'version': version}
            tasks = [task_payload(row) for row in conn.execute('SELECT * FROM v3_bot_tasks WHERE project_id=? ORDER BY rowid DESC LIMIT 60', (pid,))]
            project_hash = creation_context.project_hash(conn, pid)
            baselines = {}
            for task in tasks:
                if task['questions'] and not task['author_response'] and task['status'] != 'running':
                    changed = self._question_changes(conn, pid, task['steps'][-1], baselines)
                    task.update(questions_current=not changed, question_changes=changed)
        return {'version': version, 'tasks': tasks, 'active_task_id': next((r['id'] for r in tasks if r['status'] == 'running'), None), 'project_hash': project_hash}

    @staticmethod
    def _question_changes(conn, pid, step, cache):
        cid = step.get('question_chapter', '')
        if cid not in cache:
            cache[cid] = bot_context.chapter_question_sources(conn, pid, cid) if cid else bot_context.fingerprint(conn, pid)
        if cid:
            return [name for name, digest in step['question_sources'].items() if cache[cid].get(name) != digest]
        return [] if step.get('question_baseline') == cache[cid] else ['全书资料或工作流']

    def start(self, pid, body, *, author_response=None):
        # 原始作者要求必须完整进入六阶的 5000 字符指令域，不能派工时静默截断。
        instruction = require_text(body.get('instruction'), 'instruction', max_length=5000, allow_empty=False).strip()
        mode = require_text(body.get('mode', 'discuss'), 'mode', max_length=20)
        if mode not in {'discuss', 'execute'}:
            raise validation('Bot 模式只能为讨论或执行。')
        maximum = require_int(body.get('max_calls', 12), 'max_calls', minimum=1, maximum=30)
        cid = require_text(body.get('chapter_id', ''), 'chapter_id', max_length=100)
        context_task_id = require_text(body.get('context_task_id', ''), 'context_task_id', max_length=100)
        author_note = require_text(body.get('author_note', ''), 'author_note', max_length=5000)
        with self.lock, self.db.tx() as conn:
            project(conn, pid)
            from .plot_store import require_legacy
            require_legacy(conn, pid)
            secrets = self.providers.secret_values()
            source, answers, response_key = None, None, ''
            navigation = None
            initial_steps = []
            if context_task_id and not author_response:
                previous_task = self._task(conn, pid, context_task_id)
                previous_context = activity.author_context(conn, pid, task_id=previous_task['id']) or {
                    'original_instruction': previous_task['instruction'], 'author_answers': [], 'author_messages': [],
                }
                if previous_context:
                    initial_steps = [{'index': 0, 'action': 'author_response', 'status': 'completed', 'arguments': {},
                                      'reason': '沿用作者已明确提交的目标与回答；当前新要求优先，不能据此代批方案。',
                                      'expected_result': '保持跨阶段的作者意图。', 'source_task_id': previous_task['id'],
                                      'original_instruction': previous_context['original_instruction'],
                                      'author_answers': previous_context['author_answers'],
                                      'author_messages': previous_context.get('author_messages', [])}]
            if author_note and not author_response:
                if not initial_steps:
                    initial_steps = [{'index': 0, 'action': 'author_response', 'status': 'completed', 'arguments': {},
                                      'reason': '作者在 Bot 内明确提交的要求。', 'expected_result': '理解并保留作者意图。',
                                      'original_instruction': prompts.redact_text(instruction, secrets), 'author_answers': [], 'author_messages': []}]
                initial_steps[0]['author_messages'].append({'text': prompts.redact_text(author_note, secrets), 'created_at': utc_now()})
            if author_response:
                source = self._task(conn, pid, author_response['task_id'])
                source_steps = store.loads(source['steps'], [])
                last = source_steps[-1] if source_steps else {}
                questions = last.get('questions', [])
                if not questions:
                    raise validation('此轮没有可回答的决策问题。')
                answers = bot_contract.answers_for(questions, author_response.get('answers'))
                answers = store.loads(prompts.redact_text(store.dumps(answers), secrets), {})
                response_key = require_text(author_response.get('request_id'), 'request_id', max_length=100, allow_empty=False)
                existing = last.get('author_response')
                if existing:
                    if existing['request_id'] == response_key and existing['answers'] == answers and existing.get('max_calls', maximum) == maximum:
                        return {'task': task_payload(self._task(conn, pid, existing['next_task_id']))}
                    raise ApiError('BOT_ALREADY_ANSWERED', '此问题已有回答；修改意见请发送新消息。', status=409)
                if source['status'] not in {'awaiting_author', 'completed'}:
                    raise validation('此轮任务还不能提交回答。')
                changed = self._question_changes(conn, pid, last, {})
                if changed:
                    raise ApiError('BOT_QUESTION_STALE', '问题依赖已变化：' + '、'.join(changed), status=409)
                previous = next((s for s in source_steps if s.get('action') == 'author_response'), {})
                initial_steps = [{'index': 0, 'action': 'author_response', 'status': 'completed', 'arguments': {},
                                  'reason': '作者明确提交的澄清回答，不代表批准专业方案。',
                                  'expected_result': '结合回答继续处理原目标。', 'source_task_id': source['id'],
                                  'original_instruction': previous.get('original_instruction', source['instruction']),
                                  'author_messages': previous.get('author_messages', []),
                                  'author_answers': [*previous.get('author_answers', []), {'source_task_id': source['id'], 'questions': questions, 'answers': answers}]}]
                if last.get('memory_guidance'):
                    answer=answers['memory_guidance']
                    if answer['option_id']=='recommended':
                        navigation=last['memory_guidance']['start']
                    elif answer['option_id']=='override':
                        # 只有作者响应入口能创建本次授权；普通context_task_id绝不复制它。
                        initial_steps[0]['memory_authorization']={'created_at':utc_now(),'source_task_id':source['id'],
                            'missing':last['memory_guidance']['audit'].get('missing',[]),
                            'unread_characters':last['memory_guidance']['audit'].get('unread_characters',[])}
            activity.assert_bot_access(conn, pid)
            idle(conn, pid)
            if cid and not store.chapter_row(conn, pid, cid):
                raise validation('所选章节不属于此作品。')
            self.providers.resolve('steward')
            tid, now = new_id('bot'), utc_now()
            conn.execute("INSERT INTO v3_bot_tasks(id,project_id,chapter_id,instruction,mode,status,max_calls,created_at,updated_at) VALUES(?,?,?,?,?,'running',?,?,?)",
                         (tid, pid, cid, prompts.redact_text(instruction, secrets), mode, maximum, now, now))
            if source:
                source_steps[-1]['author_response'] = {'request_id': response_key, 'answers': answers, 'next_task_id': tid, 'max_calls': maximum, 'created_at': now}
                conn.execute("UPDATE v3_bot_tasks SET steps=?,status='completed',updated_at=? WHERE id=?", (store.dumps(source_steps), now, source['id']))
            if initial_steps:
                conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(initial_steps), tid))
            if navigation:
                initial_steps.append({'index':1,'action':'reply','status':'completed','arguments':{},
                    'memory_navigation':navigation,'reason':'作者选择按宿主推荐打开工作入口。','expected_result':'由作者补充或继续。'})
                conn.execute("UPDATE v3_bot_tasks SET steps=?,status='completed',phase='finished',reply=? WHERE id=?",
                    (store.dumps(initial_steps),navigation['label']+'。'+navigation['reason'],tid))
            authorization=next((s.get('memory_authorization') for s in initial_steps if s.get('memory_authorization')),None)
            if authorization:
                store.insert_log(conn,project_id=pid,run_id=tid,node_id='steward',status='completed',
                    output='作者授权越过记忆审查（仅本次任务）',
                    observation={'attempted':False,'call_type':'author_memory_override',
                                 'memory_audit':{'status':'author_override','author_override':authorization,'missing':authorization['missing']}})
            result = task_payload(self._task(conn, pid, tid))
            if navigation:
                return {'task':result}
            thread = threading.Thread(target=self._work, args=(pid, tid), daemon=True)
            self.threads.add(thread)
        thread.start()
        return {'task': result}

    def respond(self, pid, tid, body):
        with self.db.read() as conn:
            source = dict(self._task(conn, pid, tid))
        return self.start(pid, {
            'instruction': '请结合上轮目标和作者已提交的回答继续。回答不是专业候选的批准或签收，请读取实际版本状态。',
            'mode': source['mode'], 'max_calls': body.get('max_calls', source['max_calls']),
            'chapter_id': source['chapter_id'],
        }, author_response={'task_id': tid, 'request_id': body.get('request_id'), 'answers': body.get('answers')})

    def _assert(self, conn, pid, tid):
        row = self._task(conn, pid, tid)
        if row['cancel_requested'] or self.stop.is_set() or row['status'] != 'running':
            raise ApiError('BOT_CANCELLED', 'Bot 任务已取消，未继续派工。', status=409)
        return row

    def _account(self, conn, row):
        return activity.account_calls(conn, row)

    def _invoke(self, pid, tid, data, *, report=False, recommend=None, clarify=False):
        route = self.providers.resolve('steward')
        secrets = [*self.providers.secret_values(), route.get('api_key', '')]
        mask = lambda value, complete=True: observation.visible_text(value, secrets, complete=complete)
        system = bot_contract.CLARIFY_SYSTEM if clarify else bot_contract.RECOMMEND_SYSTEM if recommend is not None else bot_contract.REPORT_SYSTEM if report else bot_contract.SYSTEM
        terminal = []
        tool_actions = {}
        from .structured_delivery import enabled
        if not (clarify or report or recommend is not None) and route['mode'] == 'remote':
            for action, schema, instruction in (
                ('direction', bot_contract.DIRECTION_TOOL, bot_contract.DIRECTION_SYSTEM),
                ('settings', bot_contract.SETTINGS_TOOL, bot_contract.SETTINGS_SYSTEM),
            ):
                if enabled(self.db, pid, 'bot_' + action):
                    terminal.append(schema)
                    tool_actions[action] = schema['name']
                    system += '\n' + instruction
        prompt = canonical_json(data)
        prompts.require_prompt_budget(system, prompt)
        started, last = time.monotonic(), 0.0
        snapshot = {'content': '', 'reasoning': ''}
        meta = {'requester': 'steward', 'call_type': 'bot_clarify' if clarify else 'bot_recommend' if recommend is not None else 'bot_report' if report else 'bot_plan', 'transport': 'demo' if route['mode'] == 'demo' else 'waiting'}
        meta['attempted'] = route['mode'] == 'demo'
        with self.db.tx() as conn:
            row = self._assert(conn, pid, tid)
            if self._account(conn, row) >= row['max_calls']:
                raise ApiError('BOT_BUDGET', '本轮调用预算已用完，未继续调用。', status=409)
            log_id = store.insert_log(conn, project_id=pid, run_id=tid, node_id='steward', status='running', model=mask(route['model']),
                                     provider_name=mask(route['provider_name']), system_prompt=mask(system), prompt=mask(prompt), observation=meta)
            self._account(conn, self._task(conn, pid, tid))

        def cancelled():
            if self.stop.is_set():
                return True
            with self.db.read() as conn:
                return bool(self._task(conn, pid, tid)['cancel_requested'])

        def progress(value):
            nonlocal last
            if self.stop.is_set():
                raise BotShutdown()
            snapshot.update(value)
            now = time.monotonic()
            if now - last < .35:
                return
            last = now
            meta.update(transport=value.get('transport', 'stream'), reasoning_source=value.get('reasoning_source', ''))
            with self.db.tx() as conn:
                self._assert(conn, pid, tid)
                store.update_log(conn, log_id, output=mask(snapshot.get('content'), False), reasoning=mask(snapshot.get('reasoning'), False),
                                 elapsed_seconds=round(now - started, 3), observation=meta)
        try:
            if route['mode'] == 'demo':
                value = {'reply': '【本地演示】Bot 将创作交给专业岗位，所有候选仍需作者确认。', 'questions': []}
                if recommend is not None or clarify:
                    raise ApiError('BOT_DEMO_RECOMMENDATION', '演示模式不提供真实剧情推荐，请直接选择或填写自己的方案。', status=409)
                if not report:
                    value.update(action='direction', arguments={'instruction': data['author_goal']}, reason='演示主编委派。', expected_result='故事方向候选。')
                response = {'content': canonical_json(value), 'transport': 'demo'}
            else:
                from .agent_calls import MemoryCall
                with self.db.read() as conn:
                    task = self._task(conn,pid,tid)
                    chapter = store.chapter_row(conn,pid,task['chapter_id']) if task['chapter_id'] else None
                    plans = [r['id'] for r in conn.execute("SELECT id FROM v3_creation_revisions WHERE project_id=? AND status='approved'",(pid,))]
                call = MemoryCall(self.db,pid=pid,task_id=tid,role='bot',route=route,system=system,prompt=prompt,
                    secrets=secrets,guard=lambda c:self._assert(c,pid,tid),cancelled=cancelled,log_id=log_id,
                    chapter_number=chapter['number'] if chapter else None,input_ids=plans,call_type=meta['call_type'])
                try:
                    response = call.complete(terminal=terminal) if terminal else call.complete()
                finally:
                    log_id = call.log_id
                    snapshot.update(call.snapshot)
                    meta.update(call.meta)
            if self.stop.is_set():
                raise BotShutdown()
            snapshot.update(response)
            # 传输已完整结束也可能交付非法 JSON；失败时同样保留上游实际用量和结束信息。
            meta.update(transport=response.get('transport', 'buffered'), reasoning_source=response.get('reasoning_source', ''),
                        response_complete=True)
            raw = mask(response['content'])
            if terminal and raw.strip() and not raw.lstrip().startswith(('{', '[', '```')):
                parsed = {'reply': raw, 'action': 'reply'}
            else:
                parsed = parse_output(raw)
            cleaned = bot_contract.judge_recommendations(parsed, recommend) if recommend is not None else bot_contract.report(parsed) if report or clarify else bot_contract.decision(parsed)
            if terminal:
                action = cleaned['action']
                if action in tool_actions and response.get('terminal_tool') != tool_actions[action]:
                    # 试用路由的文字只作回复，不能把模型的文字描述当作一次工具提交。
                    cleaned = bot_contract.decision({'action': 'reply', 'reply': cleaned['reply']})
                cleaned['delivery'] = action + '_tool' if response.get('terminal_tool') else 'text'
            if clarify and not cleaned['decision_questions']:
                raise validation('协作澄清需要实际问题和推荐选项。')
            with self.db.tx() as conn:
                self._assert(conn, pid, tid)
                store.update_log(conn, log_id, status='completed', output=raw, reasoning=mask(response.get('reasoning')), model=mask(response.get('model') or route['model']),
                                 usage=response.get('usage'), elapsed_seconds=round(time.monotonic() - started, 3), observation=meta)
                if route['mode'] != 'demo':
                    from .agent_memory import bind_sessions
                    bind_sessions(conn,[call.memory],log_id,raw)
                self._account(conn,self._task(conn,pid,tid))
            return cleaned
        except Exception as exc:
            if self.stop.is_set():
                raise BotShutdown() from exc
            details = exc.details if isinstance(exc, ApiError) and isinstance(exc.details, dict) else {}
            snapshot.update({k: details[k] for k in ('content', 'reasoning') if details.get(k)})
            if isinstance(exc, json.JSONDecodeError):
                # 不猜补括号、截取半个对象或重发付费请求；动作 JSON 的歧义必须阻止派工。
                label = '调度' if meta['call_type'] == 'bot_plan' else '回复'
                reason = '主对象后还有多余内容或括号' if exc.msg == 'Extra data' else '存在缺失、未闭合或不合法的 JSON 结构'
                message = f'Bot {label} JSON 格式错误：第 {exc.lineno} 行、第 {exc.colno} 列，{reason}。原始返回已保留，未自动重试。'
                meta['response_error'] = {'kind': 'json', 'line': exc.lineno, 'column': exc.colno, 'position': exc.pos, 'reason': exc.msg}
            elif isinstance(exc, ApiError) and exc.code == 'VALIDATION_ERROR' and meta.get('response_complete'):
                label = '调度' if meta['call_type'] == 'bot_plan' else '回复'
                message = f'Bot {label}返回不符合交接要求：{exc.message} 原始返回已保留，未自动重试。'
                meta['response_error'] = {'kind': 'contract'}
            else:
                message = exc.message if isinstance(exc, ApiError) else f'Bot 返回未通过校验：{type(exc).__name__}'
            message = mask(message, False)
            with self.db.tx() as conn:
                store.update_log(conn, log_id, status='cancelled' if cancelled() else 'failed', error=message,
                                 output=mask(snapshot.get('content'), False), reasoning=mask(snapshot.get('reasoning'), False),
                                 usage=snapshot.get('usage'), model=mask(snapshot.get('model') or route['model']),
                                 observation=meta, elapsed_seconds=round(time.monotonic() - started, 3))
            # 工具续接用完父预算也应进入预算终态，不能被通用调用错误吞掉。
            if isinstance(exc, ApiError) and (exc.code in {'BOT_BUDGET','BOT_CANCELLED','MEMORY_REVIEW_INCOMPLETE'} or details.get('memory_failure')):
                raise
            raise ApiError('BOT_CALL_FAILED', message, status=502) from exc

    def _cost_and_validate(self, conn, pid, action, args):
        if action in creation_contract.TASK_ROLES:
            for role in creation_contract.TASK_ROLES[action]:
                self.providers.resolve(role)
            for field in ('parent_id', 'source_revision_id'):
                if args.get(field):
                    creation_context.revision(conn, pid, args[field])
            if args.get('source_revision_id') and action != 'diagnosis':
                source = creation_context.revision(conn, pid, args['source_revision_id'])
                scope = f"{action}:{args.get('parent_id', '')}:{args.get('target_key', '')}" if action in {'arc', 'chapters'} else action
                if source['kind'] != action or source['scope_key'] != scope:
                    raise validation('source_revision_id 只能是同类型、同范围的旧候选；上级规划请用 parent_id，首次生成请省略 source_revision_id。')
            if args.get('chapter_id') and not store.chapter_row(conn, pid, args['chapter_id']):
                raise validation('Bot 选中的章节不属于此作品。')
            return sum(1 if self.providers.resolve(role)['mode']=='demo' else 2 for role in creation_contract.TASK_ROLES[action])
        if action == 'materialize':
            row = creation_context.revision(conn, pid, args['revision_id'])
            creation_context.require_valid(conn, row)
            if row['kind'] != 'chapters':
                raise validation('Bot 只能交接已经确认的本节章纲。')
            # 总调度没有对应旧章的授权；此动作只允许新建或返回既有相同链接。
            return 0
        if action == 'writing':
            cid = args['chapter_id']
            if not store.chapter_row(conn, pid, cid):
                raise validation('Bot 选中的章节不属于此作品。')
            return bot_handoff.preflight_writing(conn, pid, cid, self.providers)
        if action == 'chapter_memory' and not store.chapter_row(conn, pid, args['chapter_id']):
            raise validation('Bot 选中的章节不属于此作品。')
        self.providers.resolve('steward')
        return 1 if self.providers.resolve('steward')['mode']=='demo' else 2

    def _dispatch(self, pid, tid, step):
        action, args = step['action'], dict(step['arguments'])
        with self.db.read() as conn:
            author_goal = self._task(conn, pid, tid)['instruction']
        if 'instruction' in bot_contract.ARGUMENTS[action]:
            detail = args.get('instruction', '')
            args['instruction'] = author_goal if not detail or detail == author_goal else f'【作者原始要求】\n{author_goal}\n【Bot 的本步任务】\n{detail}'
        ref = (tid, step['index'])
        if action in creation_contract.TASK_ROLES:
            self.service.creation.start(pid, {'kind': action, **args}, dispatch_ref=ref)
        elif action == 'writing':
            self.service.engine.start(pid, args['chapter_id'], {'automatic': True, 'instruction': author_goal}, dispatch_ref=ref)
        elif action == 'materialize':
            return self.service.creation.materialize(pid, args['revision_id'], {}, dispatch_ref=ref)
        else:
            kind = {'settings': 'planning', 'initial_memory': 'initial', 'chapter_memory': 'chapter'}[action]
            self.service.steward.start({'kind': kind, 'project_id': pid, **args}, dispatch_ref=ref)
        return None

    def _cancel_child(self, row):
        if not row['child_id']:
            return
        pid, child = row['project_id'], row['child_id']
        if row['child_type'] == 'creation':
            self.service.creation.cancel(pid, child)
        elif row['child_type'] == 'steward':
            self.service.steward.cancel(child)
        else:
            step = store.loads(row['steps'], [])[-1]
            self.service.engine.cancel(pid, step['chapter_id'], child)

    def _wait_child(self, pid, tid):
        cancel_sent = False
        while True:
            if self.stop.is_set():
                raise BotShutdown()
            with self.db.read() as conn:
                row = dict(self._task(conn, pid, tid))
                child = dict(conn.execute(f"SELECT * FROM {CHILD_TABLES[row['child_type']]} WHERE id=?", (row['child_id'],)).fetchone())
            if child['status'] != 'running':
                return child
            if self.stop.is_set():
                raise BotShutdown()
            if row['cancel_requested'] and not cancel_sent:
                self._cancel_child(row)
                cancel_sent = True
            with self.db.tx() as conn:
                self._account(conn, row)
            time.sleep(.15)

    def _result(self, conn, row, child):
        if row['child_type'] == 'creation':
            rid = store.loads(child['result'], {}).get('revision_id')
            if not rid:
                return {'job_id': child['id'], 'status': child['status']}
            plan = creation_context.revision(conn, row['project_id'], rid)
            content = store.loads(plan['content'], {})
            return {'revision_id': rid, 'kind': plan['kind'], 'summary': content.get('summary') or content.get('reply'), 'content': content}
        if row['child_type'] == 'steward':
            content = store.loads(child['result'], {})
            return {'job_id': child['id'], 'kind': child['kind'], 'summary': content.get('summary'), 'content': content}
        return bot_handoff.writing_result(conn, row['project_id'], child)

    def _finish(self, pid, tid, status, reply, error='', *, pending_step=None):
        with self.db.tx() as conn:
            row = self._task(conn, pid, tid)
            self._account(conn, row)
            if row['cancel_requested'] or self.stop.is_set():
                status, reply = 'cancelled', 'Bot 已停止继续派工，已有子任务记录和成果保留。'
            steps = store.loads(row['steps'], [])
            for step in steps:
                result = step.get('result') or {}
                if step.get('child_type') == 'writing' and result.get('handoff'):
                    current_run = store.run_row(conn, step['child_id'])
                    if current_run is not None and current_run['status'] != 'running':
                        step['status'] = current_run['status']
                        result['child_status'] = current_run['status']
                    current, why = bot_handoff.writing_current(conn, pid, result)
                    if not current:
                        result['handoff'].update(status='stale', reason=why)
                        if status == 'awaiting_author':
                            # 汇总返回与最终落库之间也可能有作者修改；在同一事务内封住最后窗口。
                            reply = '本次六阶产物的来源已变化，旧汇总未作为当前交付发布；请复核后继续。'
                            error = error or why
            if steps and steps[-1].get('questions') and not steps[-1].get('question_baseline'):
                steps[-1]['question_baseline'] = bot_context.fingerprint(conn, pid)
            if pending_step:
                existing = next((step for step in steps if step['index'] == pending_step['index']), None)
                if existing is None:
                    existing = dict(pending_step)
                    steps.append(existing)
                if existing['status'] in {'proposed', 'dispatching'}:
                    existing.update(status='cancelled' if status == 'cancelled' else 'paused' if status in {'budget_exhausted', 'awaiting_author'} else 'failed', error=error)
            conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(steps), tid))
            conn.execute("UPDATE v3_bot_tasks SET status=?,phase='finished',reply=?,error=?,updated_at=? WHERE id=?",
                         (status, reply, error, utc_now(), tid))

    def _memory_wait(self, pid, tid, audit):
        with self.db.tx() as conn:
            row=self._task(conn,pid,tid)
            if row['cancel_requested'] or self.stop.is_set():
                return False
            guide=bot_context.memory_guidance(conn,pid,audit)
            steps=store.loads(row['steps'],[])
            steps.append({'index':max((s['index'] for s in steps),default=0)+1,'action':'ask','status':'paused',
                'arguments':{},'reason':'宿主资料核对未完成，等待作者决定起点。','expected_result':guide['start']['label'],
                'memory_guidance':guide,'questions':guide['questions'],'question_baseline':bot_context.fingerprint(conn,pid)})
            conn.execute("UPDATE v3_bot_tasks SET steps=?,status='awaiting_author',phase='finished',reply=?,error='',updated_at=? WHERE id=?",
                (store.dumps(steps),guide['explanation']+'\n推荐：'+guide['start']['label']+'。'+guide['start']['reason'],utc_now(),tid))
            self._account(conn,row)
        return True

    def _summarize(self, pid, tid, result, actual):
        if self.stop.is_set():
            raise BotShutdown()
        with self.db.read() as conn:
            row = dict(self._task(conn, pid, tid))
            report_baseline = bot_context.fingerprint(conn, pid)
            if result.get('handoff'):
                current, why = bot_handoff.writing_current(conn, pid, result)
                if result['handoff']['status'] != 'ready' or not current:
                    raise ApiError('BOT_DELIVERY_STALE', why or result['handoff']['reason'], status=409)
        extra, report = '', None
        if row['used_calls'] < row['max_calls']:
            try:
                report = self._invoke(pid, tid, {'author_goal': row['instruction'], 'delivery': result,
                    'actual_status': actual, 'constraint': '仅汇总真实候选，不能批准或再派工。'}, report=True)
                extra = report['reply'] + ('\n需要对齐：\n' + '\n'.join(report['questions']) if report['questions'] else '')
            except ApiError as exc:
                extra = f'Bot 汇总未完成：{exc.message}。专业交付仍保留。'
        with self.db.read() as conn:
            if bot_context.fingerprint(conn, pid) != report_baseline:
                raise ApiError('BOT_DELIVERY_STALE', 'Bot 汇总期间输入或稿件版本已变化，旧汇总没有作为当前交付发布；请复核后继续。', status=409)
        if report and report['decision_questions']:
            with self.db.tx() as conn:
                current = self._task(conn, pid, tid)
                steps = store.loads(current['steps'], [])
                if steps:
                    steps[-1].update(questions=report['decision_questions'], question_baseline=report_baseline)
                    conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(steps), tid))
        return actual + ('\n\n' + extra if extra else '')

    def _work(self, pid, tid):
        pending_step = None
        try:
            for number in range(3):
                with self.db.tx() as conn:
                    row = self._assert(conn, pid, tid)
                    if self._account(conn, row) >= row['max_calls']:
                        raise ApiError('BOT_BUDGET', '本轮调用预算已用完，请查看已完成成果后重新交代下一步。', status=409)
                    snapshot = bot_context.observe(conn, pid, row['chapter_id'])
                    baseline = bot_context.fingerprint(conn, pid)
                    conn.execute("UPDATE v3_bot_tasks SET phase='planning',baseline=?,updated_at=? WHERE id=?", (baseline, utc_now(), tid))
                    data = {'author_goal': row['instruction'], 'mode': row['mode'], 'state': snapshot,
                            'actions': {a: {'name': label, 'arguments': sorted(bot_contract.ARGUMENTS[a])} for a, label in bot_contract.ACTIONS.items()},
                            'remaining_calls': row['max_calls'] - row['used_calls'], 'completed_steps': store.loads(row['steps'], [])}
                decision = self._invoke(pid, tid, data)
                action, args = decision['action'], decision['arguments']
                explanation = decision['reply'] + ('\n需要对齐：\n' + '\n'.join(decision['questions']) if decision['questions'] else '')
                pending_step = {'index': number + 1, 'action': action, 'arguments': args, 'reason': decision['reason'],
                                'expected_result': decision['expected_result'], 'status': 'proposed',
                                'questions': decision['decision_questions'], 'question_baseline': baseline}
                if 'delivery' in decision:
                    pending_step['delivery'] = decision['delivery']
                with self.db.tx() as conn:
                    row = self._assert(conn, pid, tid)
                    if bot_context.fingerprint(conn, pid) != baseline:
                        raise ApiError('BOT_STALE', '资料在 Bot 思考期间发生变化，尚未派工；请基于新版本继续。', status=409)
                    steps = store.loads(row['steps'], [])
                    step = dict(pending_step)
                    if action == 'ask' and row['chapter_id'] and step['questions']:
                        step.update(question_chapter=row['chapter_id'], question_sources=bot_context.chapter_question_sources(conn, pid, row['chapter_id']))
                    if row['mode'] == 'discuss' or action in {'reply', 'ask'}:
                        steps.append(step)
                        conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(steps), tid))
                        terminal = 'awaiting_author' if action == 'ask' else 'completed'
                    else:
                        if row['chapter_id']:
                            if action in {'writing', 'review', 'chapter_memory'}:
                                if args['chapter_id'] != row['chapter_id']:
                                    raise validation('本轮指定了章节，Bot 不能把任务派给另一章。')
                            elif action == 'diagnosis':
                                linked = conn.execute('SELECT 1 FROM v3_creation_links WHERE chapter_id=? AND revision_id=?',
                                                      (row['chapter_id'], args['source_revision_id'])).fetchone()
                                if not linked:
                                    raise validation('本轮诊断只能针对所选章节关联的章纲；扩大范围请先与作者对齐。')
                            else:
                                raise validation('本轮范围是指定章节，不能自行扩大到全书规划或创建其他章节。')
                        cost = self._cost_and_validate(conn, pid, action, args)
                        if row['used_calls'] + cost > row['max_calls']:
                            raise ApiError('BOT_BUDGET', f'下一步“{bot_contract.ACTIONS[action]}”起步预留 {cost} 次调用，剩余额度不足。', status=409)
                        step.update(status='dispatching', reserved_calls=cost)
                        steps.append(step)
                        conn.execute("UPDATE v3_bot_tasks SET steps=?,phase='dispatching',reply=?,child_type='',child_id='',updated_at=? WHERE id=?", (store.dumps(steps), explanation, utc_now(), tid))
                        terminal = ''
                if terminal:
                    suffix = '\n\n本轮仅讨论，未调用专业岗位。' if row['mode'] == 'discuss' else '\n\n等你作出选择，我再继续。' if action == 'ask' else ''
                    self._finish(pid, tid, terminal, explanation + suffix)
                    return
                direct = self._dispatch(pid, tid, step)
                if direct is not None:
                    # materialize 的结果由专业服务在同一事务绑定，下一步重新观察实际新章。
                    continue
                child = self._wait_child(pid, tid)
                with self.db.tx() as conn:
                    row = self._task(conn, pid, tid)
                    result = self._result(conn, row, child)
                    steps = store.loads(row['steps'], [])
                    steps[-1].update(status=child['status'], result=result, error=child.get('error', ''))
                    conn.execute('UPDATE v3_bot_tasks SET steps=?,updated_at=? WHERE id=?', (store.dumps(steps), utc_now(), tid))
                    self._account(conn, row)
                    child_audit=activity.memory_failure(conn,child['id']) if child['status']!='completed' else None
                if child_audit and child['status']!='cancelled':
                    self._memory_wait(pid,tid,child_audit)
                    return
                if child['status'] == 'completed':
                    if result.get('handoff') and result['handoff']['status'] != 'ready':
                        self._finish(pid, tid, 'awaiting_author', result['summary'], result['handoff']['reason'])
                        return
                    actual = f"实际交付：{bot_contract.ACTIONS[action]}已完成，成果仍为候选。请检查并确认相应版本，Bot 未代替你批准或签收。"
                    reply = self._summarize(pid, tid, result, actual)
                    self._finish(pid, tid, 'awaiting_author', reply)
                elif child['status']=='budget_exhausted':
                    self._finish(pid,tid,'budget_exhausted','额度不足，未自动重试。以相同输入重新发起可复用已核验岗位。',child.get('error',''))
                elif child['status'] == 'paused':
                    reply = self._recommend_paused_judge(pid, tid, result) if row['child_type'] == 'writing' else ''
                    if not reply and row['child_type'] == 'writing':
                        reply = self._clarify_paused_collaboration(pid, tid, result)
                    self._finish(pid, tid, 'awaiting_author', reply or '专业任务已暂停，需处理作者裁决、调用预算或协作问题后继续。', child.get('error', ''))
                else:
                    self._finish(pid, tid, 'cancelled' if child['status'] == 'cancelled' else 'failed', '专业任务未完成；已有稿件与日志保留，没有自动重试。', child.get('error', ''))
                return
            self._finish(pid, tid, 'step_limit', '本轮已达到三个调度步骤，已有交接保留；请查看结果后继续。')
        except Exception as exc:
            if self.stop.is_set():
                return
            message = exc.message if isinstance(exc, ApiError) else f'Bot 内部任务失败：{type(exc).__name__}'
            message = observation.visible_text(message, self.providers.secret_values(), complete=False)
            with self.db.read() as conn:
                audit=activity.memory_failure(conn,tid)
            if (isinstance(exc,ApiError) and exc.code=='MEMORY_REVIEW_INCOMPLETE') or audit:
                details=exc.details if isinstance(exc,ApiError) and isinstance(exc.details,dict) else {}
                if self._memory_wait(pid,tid,details.get('memory_audit') or audit or {'missing':['memory_tools']}):
                    return
            status = ('budget_exhausted' if exc.code == 'BOT_BUDGET' else 'awaiting_author' if exc.code == 'BOT_DELIVERY_STALE' else 'failed') if isinstance(exc, ApiError) else 'failed'
            self._finish(pid, tid, status, 'Bot 本轮已停止，未继续派工。', message, pending_step=pending_step)
        finally:
            with self.lock:
                self.threads.discard(threading.current_thread())

    def _recommend_paused_judge(self, pid, tid, result):
        if result.get('stopped_at') != 'final' or result.get('handoff', {}).get('status') != 'partial':
            return ''
        judge = next((r for r in result.get('review_reports', []) if r['source']['node_id'] == 'judge'), None)
        issues = prompts.review_blocking_issues(judge['report']) if judge else []
        if not issues:
            return ''
        with self.db.read() as conn:
            row = dict(self._task(conn, pid, tid))
            if row['used_calls'] >= row['max_calls']:
                return '本章有需要你决定的剧情问题，当前预算已用完。原选项已保留，你可以直接选择或自定义。'
            baseline = bot_context.fingerprint(conn, pid)
            author = activity.author_context(conn, pid, task_id=tid)
            context = self._decision_context(conn, pid, result['chapter_id'])
        try:
            if self.providers.resolve('steward')['mode'] == 'demo':
                return '本地演示不提供真实剧情判断。原选项已保留，你可以直接选择或填写自己的方案。'
            recommendation = self._invoke(pid, tid, {
                'author_goal': row['instruction'], 'author_clarifications': author,
                'confirmed_context': context,
                'partial_draft': result.get('partial_draft'), 'judge_artifact': judge['source'], 'issues': issues,
            }, recommend=issues)
            with self.db.tx() as conn:
                self._assert(conn, pid, tid)
                if bot_context.fingerprint(conn, pid) != baseline:
                    return '剧情建议生成期间资料已变化，请核对最新问题后再决定。'
                current = self._task(conn, pid, tid)
                steps = store.loads(current['steps'], [])
                steps[-1]['result']['decision_recommendations'] = {
                    'judge_artifact_id': judge['source']['id'], 'items': recommendation['recommendations'],
                }
                conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(steps), tid))
            return recommendation['reply']
        except ApiError as exc:
            with self.db.read() as conn:
                audit=activity.memory_failure(conn,tid)
            if audit:
                raise ApiError('MEMORY_REVIEW_INCOMPLETE','本次资料核对需要作者决定。',status=409,details={'memory_audit':audit}) from exc
            return f'本章需要你的剧情决定。Bot 推荐未完成：{exc.message}。原选项保留，你仍可直接选择或自定义。'

    def _clarify_paused_collaboration(self, pid, tid, result):
        if result.get('stop_code') not in {'UPSTREAM_NEEDS_AUTHOR', 'UPSTREAM_REQUIRES_REVISION', 'DRAFT_BLOCKED', 'QUESTION_LIMIT'}:
            return ''
        if result.get('handoff', {}).get('status') == 'stale':
            return '协作问题所依据的资料已变化，请先核对最新版本。'
        with self.db.read() as conn:
            row = dict(self._task(conn, pid, tid))
            if row['used_calls'] >= row['max_calls']:
                return '当前岗位需要你的澄清，但本轮预算已经用完。具体卡点与中间稿已保留，未继续调用。'
            baseline = bot_context.fingerprint(conn, pid)
            author = activity.author_context(conn, pid, task_id=tid)
            context = self._decision_context(conn, pid, result['chapter_id'])
        try:
            if self.providers.resolve('steward')['mode'] == 'demo':
                return '本地演示仅保留实际协作卡点，不编造剧情判断。请补充你的要求后继续。'
            response = self._invoke(pid, tid, {
                'author_goal': row['instruction'], 'author_clarifications': author,
                'confirmed_context': context,
                'stop_reason': result['handoff']['reason'], 'consultations': result['consultations'],
                'partial_draft': result.get('partial_draft'),
            }, clarify=True)
            with self.db.tx() as conn:
                self._assert(conn, pid, tid)
                if bot_context.fingerprint(conn, pid) != baseline:
                    return '澄清问题生成期间资料已变化，请先核对最新版本。'
                current = self._task(conn, pid, tid)
                steps = store.loads(current['steps'], [])
                steps[-1].update(questions=response['decision_questions'], question_baseline=baseline)
                conn.execute('UPDATE v3_bot_tasks SET steps=? WHERE id=?', (store.dumps(steps), tid))
            return response['reply']
        except ApiError as exc:
            with self.db.read() as conn:
                audit=activity.memory_failure(conn,tid)
            if audit:
                raise ApiError('MEMORY_REVIEW_INCOMPLETE','本次资料核对需要作者决定。',status=409,details={'memory_audit':audit}) from exc
            return f'岗位正在等待作者决定。Bot 整理问题未完成：{exc.message}。实际卡点和已有稿件仍保留。'

    def _decision_context(self, conn, pid, cid):
        chapter = store.chapter_row(conn, pid, cid)
        workflow = store.workflow_row(conn, cid)
        settings = store.loads(workflow['settings'], {}) if workflow else {}
        # 推荐不能只看到裁判的两个选项，还需继承锁定剧情、确认规划和实际记忆。
        return {
            'author_settings_and_plans': project(conn, pid),
            'chapter_plan': chapter['plan'],
            'confirmed_hierarchy': creation_context.chapter_context(conn, pid, cid),
            'writing_constraints': {key: settings.get(key, '') for key in ('instruction', 'locked_facts')},
            'confirmed_memory': memory_context(conn, pid, chapter['number']),
        }

    def cancel(self, pid, tid):
        with self.db.tx() as conn:
            project(conn, pid)
            row = self._task(conn, pid, tid)
            if row['status'] == 'running':
                conn.execute("UPDATE v3_bot_tasks SET cancel_requested=1,phase='cancelling',updated_at=? WHERE id=?", (utc_now(), tid))
            row = dict(self._task(conn, pid, tid))
        if row['status'] == 'running':
            self._cancel_child(row)
        return {'task': task_payload(row)}

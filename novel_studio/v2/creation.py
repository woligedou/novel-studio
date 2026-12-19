"""创作专业任务服务：有界专项调用、不可变候选、人工决策和章节交接。"""
from __future__ import annotations

import threading
import time

from .. import repo
from ..errors import ApiError, validation, not_found
from ..util import canonical_json, chapter_payload_hash, new_id, sha256_text, utc_now
from . import activity, creation_contract as contract, creation_context as context, observation, prompts, store, upstream
from .steward import parse_output, project

ACTIVE_TABLES = ('v2_runs', 'v2_sample_runs', 'v2_steward_jobs', 'v3_creation_jobs')


def idle(conn, pid):
    if any(conn.execute(f"SELECT 1 FROM {table} WHERE project_id=? AND status='running'", (pid,)).fetchone() for table in ACTIVE_TABLES):
        raise ApiError('CREATION_BUSY', '此作品有任务运行中，请等待或取消后操作。', status=409)


def job_payload(row):
    return {k: row[k] for k in ('id', 'kind', 'status', 'instruction', 'error', 'created_at', 'updated_at', 'scope_key', 'parent_id', 'target_key')} | {
        'result': store.loads(row['result'], {}), 'cancel_requested': bool(row['cancel_requested']),
        'max_calls':store.loads(row['dependencies'],{}).get('max_calls'),
        'can_resume':row['status'] in {'failed','budget_exhausted'} and bool(store.loads(row['dependencies'],{}).get('retry_input'))}


class Creation:
    def __init__(self, db, providers):
        self.db, self.providers = db, providers
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.threads = set()
        with db.tx() as conn:
            for row in conn.execute("SELECT * FROM v3_creation_jobs WHERE status='running'").fetchall():
                error = '服务重启中断，已保留日志；未自动重新调用模型。'
                conn.execute("UPDATE v3_creation_jobs SET status='failed',error=?,updated_at=? WHERE id=?", (error, utc_now(), row['id']))
                conn.execute("UPDATE v2_logs SET status='failed',error=? WHERE run_id=? AND status='running'", (error, row['id']))

    def close(self):
        self.stop.set()
        with self.lock:
            threads = list(self.threads)
        for thread in threads:
            thread.join(timeout=2)

    def state(self, pid):
        with self.db.read() as conn:
            project(conn, pid)
            revisions = [context.payload(conn, r) for r in conn.execute('SELECT * FROM v3_creation_revisions WHERE project_id=? ORDER BY created_at DESC,rowid DESC', (pid,))]
            jobs = [job_payload(r) for r in conn.execute('SELECT * FROM v3_creation_jobs WHERE project_id=? ORDER BY created_at DESC,rowid DESC LIMIT 80', (pid,))]
            links = [dict(r) for r in conn.execute('SELECT * FROM v3_creation_links WHERE project_id=?', (pid,))]
        return {'revisions': revisions, 'jobs': jobs, 'links': links, 'roles': contract.ROLES}

    def _job(self, conn, pid, jid):
        row = conn.execute('SELECT * FROM v3_creation_jobs WHERE project_id=? AND id=?', (pid, jid)).fetchone()
        if not row:
            raise not_found('CREATION_JOB_NOT_FOUND', '创作任务不存在或不属于此作品。')
        return row

    def _assert(self, conn, job):
        current = self._job(conn, job['project_id'], job['id'])
        if self.stop.is_set() or current['cancel_requested'] or current['status'] != 'running':
            raise ApiError('CREATION_CANCELLED', '任务已取消，未保存候选。', status=409)
        ok, why = context.dependencies_valid(conn, job['project_id'], job['project_hash'], store.loads(job['dependencies'], {}))
        if not ok or context.head(conn, job['project_id'], job['scope_key']) != job['expected_head']:
            raise ApiError('CREATION_STALE', why or '确认版本已改变，请重新生成。', status=409)

    def start(self, pid, body, *, dispatch_ref=None):
        previous=body.get('resume_job_id')
        if previous:
            with self.db.read() as conn:
                old=self._job(conn,pid,previous); opts=store.loads(old['dependencies'],{})
                if not job_payload(old)['can_resume'] or dispatch_ref or set(body)-{'resume_job_id','max_calls'}:
                    raise validation('仅可按原任务输入恢复独立岗位，不自动改写作者目标或预算。')
                body=dict(opts['retry_input'],max_calls=body.get('max_calls',opts['max_calls']))
        kind = contract.text(body.get('kind'), 'kind', 40)
        if kind not in contract.TASK_ROLES:
            raise validation('未知创作任务。')
        instruction = contract.text(body.get('instruction', ''), 'instruction', 8000, empty=True)
        parent_id = contract.text(body.get('parent_id', ''), 'parent_id', 100, empty=True)
        target = contract.text(body.get('target_key', ''), 'target_key', 100, empty=True)
        source_id = contract.text(body.get('source_revision_id', ''), 'source_revision_id', 100, empty=True)
        cid = contract.text(body.get('chapter_id', ''), 'chapter_id', 100, empty=True)
        start_cid = contract.text(body.get('start_chapter_id', ''), 'start_chapter_id', 100, empty=True)
        with self.lock, self.db.tx() as conn:
            project(conn, pid)
            from .activity import assert_bot_access, bind_child
            from .plot_store import require_legacy
            require_legacy(conn,pid)
            assert_bot_access(conn, pid, dispatch_ref)
            idle(conn, pid)
            before = repo.next_chapter_number(conn, pid)
            deps = {'plans': [], 'before': before, 'committed': context.committed(conn, pid, before)}
            scope, selected = kind, None
            if kind in {'book', 'arc', 'chapters'}:
                parent = context.revision(conn, pid, parent_id)
                context.require_valid(conn, parent)
                expected_kind = {'book': 'direction', 'arc': 'book', 'chapters': 'arc'}[kind]
                if parent['kind'] != expected_kind:
                    raise validation('所选上级版本类型不匹配。')
                deps['plans'].append(parent_id)
                if kind == 'book':
                    data = store.loads(parent['content'], {})
                    choice = store.loads(parent['decision_data'], {}).get('option_key')
                    selected = next((x for x in data['options'] if x['key'] == choice), None)
                    if not selected:
                        raise validation('请先明确确认一个故事方向。')
                    deps['selected_direction'] = {'revision_id': parent_id, 'option_key': choice}
                else:
                    field = 'arcs' if kind == 'arc' else 'sections'
                    selected = next((x for x in store.loads(parent['content'], {})[field] if x['key'] == target), None)
                    if selected is None:
                        raise validation('目标条目不在所选上级版本中。')
                    scope = f'{kind}:{parent_id}:{target}'
                if kind == 'chapters':
                    selected, deps['plans'] = context.require_section_turn(conn, pid, parent, target)
                    boundary = conn.execute('SELECT MIN(c.number) FROM chapters c JOIN v3_creation_links l ON l.chapter_id=c.id JOIN v3_creation_revisions r ON r.id=l.revision_id WHERE r.project_id=? AND r.scope_key=?', (pid, scope)).fetchone()[0]
                    if start_cid:
                        start_chapter = store.chapter_row(conn, pid, start_cid)
                        if not start_chapter:
                            raise validation('规划起点章节不属于此作品。')
                        boundary = start_chapter['number']
                    if boundary is not None:
                        deps.update(before=boundary, committed=context.committed(conn, pid, boundary))
            if kind == 'review':
                from .workflows import input_fingerprint, refresh_workflow_fingerprint
                chapter = store.chapter_row(conn, pid, cid)
                if not chapter:
                    raise validation('请选择本作品的章节。')
                refresh_workflow_fingerprint(conn, pid, cid)
                artifact = store.latest_artifact(conn, cid, 'final')
                if not artifact or artifact['stale'] or not artifact['content'].strip():
                    raise validation('此章还没有有效定稿，请先完成六阶。')
                deps.update(before=chapter['number'], committed=context.committed(conn, pid, chapter['number']))
                deps['artifact'] = {'id': artifact['id'], 'chapter_id': cid, 'hash': sha256_text(artifact['content']), 'baseline': input_fingerprint(conn, pid, cid)}
                scope = f"review:{artifact['id']}"
                source_text = artifact['content']
                data = {'target_prose': source_text, 'disclosed_prose': context.disclosed(conn, pid, chapter['number'])}
                reader_data = data.copy()
                data['author_context'] = context.planning_context(conn, pid, deps)
                data['approved_chapter_context'] = context.chapter_context(conn, pid, cid)
            else:
                if kind == 'chapters':
                    pending = conn.execute('SELECT title FROM chapters WHERE project_id=? AND number<? AND (committed_revision IS NULL OR committed_revision!=revision OR needs_review=1) LIMIT 1', (pid, deps['before'])).fetchone()
                    if pending:
                        raise validation(f"前文《{pending['title']}》尚未签收当前正文；请先处理前文，或明确选择从该章重新规划。")
                data = context.planning_context(conn, pid, deps)
                if kind == 'book':
                    mode = body.get('character_task','continuity' if data['author_settings']['characters'] else 'initial_design')
                    if mode not in ('initial_design','continuity'):
                        raise validation('人物任务类型无效。')
                    data['character_task'] = mode
                data['selected_target'] = selected
                if kind == 'direction':
                    history = conn.execute('SELECT r.*,j.instruction FROM v3_creation_revisions r JOIN v3_creation_jobs j ON j.id=r.job_id WHERE r.project_id=? AND r.kind=? ORDER BY r.rowid DESC LIMIT 8', (pid, kind)).fetchall()
                    data['recent_discussion'] = [{'author': r['instruction'], 'candidate': store.loads(r['content'], {}), 'status': r['status'], 'decision': store.loads(r['decision_data'], {}), 'reason': r['reason']} for r in reversed(history)]
                    data['discussion_window'] = '最近八轮；更早记录仍保存在版本历史，不代表完整对话。'
                if source_id:
                    source = context.revision(conn, pid, source_id)
                    data['previous_candidate'] = context.payload(conn, source)
                    if kind != 'diagnosis' and source['scope_key'] != scope:
                        raise validation('修改建议必须基于同一规划范围的版本。')
                if kind == 'diagnosis':
                    if not source_id:
                        raise validation('反馈诊断需要选定实际创作版本。')
                    scope = f'diagnosis:{source_id}'
                source_text = canonical_json(data)
                reader_data = {}
            data['author_instruction'] = instruction
            if dispatch_ref:
                from .activity import author_context
                clarifications = author_context(conn, pid, task_id=dispatch_ref[0])
                if clarifications:
                    data['author_clarifications'] = clarifications
            deps['memory'] = context.memory_ids(conn, pid, deps['before'])
            from ..util import require_int
            deps['max_calls'] = require_int(body.get('max_calls',5*len(contract.TASK_ROLES[kind])), 'max_calls',minimum=1,maximum=100)
            if dispatch_ref:
                deps['bot_root'] = dispatch_ref[0]
            if not dispatch_ref:
                deps['retry_input']={k:body[k] for k in ('kind','character_task','instruction','parent_id','target_key','source_revision_id','chapter_id','start_chapter_id') if k in body}
                deps['retry_input']['instruction']=prompts.redact_text(instruction,self.providers.secret_values())
            if previous:
                root=opts.get('budget_root',previous)
                spent=sum(activity._log_calls(conn,r[0],False) for r in conn.execute(
                    "SELECT id FROM v3_creation_jobs WHERE project_id=? AND (id=? OR json_extract(dependencies,'$.budget_root')=?)",(pid,root,root)))
                if spent>=deps['max_calls']:
                    raise validation(f'根任务已用 {spent} 次。请明确设置高于已用次数的总预算后再恢复。')
                deps.update(budget_root=root,prior_used=spent)
            # 路由在启动前完整检查；未配置后续岗位时不先付费调用前一岗。
            from .structured_delivery import enabled
            if kind in {'direction', 'book', 'arc', 'chapters'} and enabled(self.db, pid, kind):
                deps['structured_delivery'] = kind
            routes = {role: self.providers.resolve(role) for role in contract.TASK_ROLES[kind]}
            prompt = canonical_json(data)
            prompts.require_prompt_budget(contract.system(kind, contract.TASK_ROLES[kind][-1]), prompt)
            jid, now = new_id('creation'), utc_now()
            conn.execute('INSERT INTO v3_creation_jobs(id,project_id,kind,scope_key,parent_id,target_key,expected_head,instruction,context_hash,project_hash,dependencies,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,\'running\',?,?)',
                         (jid, pid, kind, scope, parent_id or None, target, context.head(conn, pid, scope), instruction, sha256_text(prompt), context.project_hash(conn, pid), store.dumps(deps), now, now))
            bind_child(conn, pid, dispatch_ref, 'creation', jid)
            job = dict(self._job(conn, pid, jid))
            thread = threading.Thread(target=self._work, args=(job, data, reader_data, source_text, routes), daemon=True)
            self.threads.add(thread)
        thread.start()
        return {'job': job_payload(job)}

    def _invoke(self, job, role, data, route, advisory=False, memory_sessions=None):
        prompt = canonical_json(data)
        system = contract.system(job['kind'], role, advisory)
        design = role == 'character_planner' and data.get('character_task') == 'initial_design'
        if design:
            system += ('\n本次为初始人物设计。只交付 JSON，characters 数组每项含 name、profile_id（新人物为 null）、'
                       'modules 对象（逐项使用七模块名称）。顶层附 constraints、conflicts、world_handoff、book_handoff 字符串。')
        prompts.require_prompt_budget(system, prompt)
        secrets = self.providers.secret_values()
        mask = lambda s, complete=True: observation.visible_text(s, secrets, complete=complete)
        started, published = time.monotonic(), 0.0
        snapshot = {'content': '', 'reasoning': ''}
        meta = {'requester': 'chief', 'call_type': 'creation', 'transport': 'demo' if route['mode'] == 'demo' else 'waiting'}
        meta['attempted'] = route['mode'] == 'demo'
        with self.db.tx() as conn:
            self._assert(conn, job)
            if route['mode']=='demo':
                deps=store.loads(job['dependencies'],{})
                activity.guard_model_call(conn,job['id'],reserve=job.get('_reserve',0))
                if activity._log_calls(conn,job['id'],False)+deps.get('prior_used',0)+job.get('_reserve',0)>=deps['max_calls']:
                    raise ApiError('CALL_LIMIT','演示岗位使用同一根预算；已为后续岗位保留额度。',status=409)
            log_id = store.insert_log(conn, project_id=job['project_id'], run_id=job['id'], node_id=role,
                status='running', system_prompt=mask(system), prompt=mask(prompt), model=mask(route['model']), provider_name=mask(route['provider_name']), observation=meta)

        def cancelled():
            if self.stop.is_set():
                return True
            with self.db.read() as conn:
                return bool(self._job(conn, job['project_id'], job['id'])['cancel_requested'])

        def progress(value):
            nonlocal published
            snapshot.update(value)
            now = time.monotonic()
            if now - published < 0.35:
                return
            published = now
            meta.update(transport=value.get('transport', 'stream'), reasoning_source=value.get('reasoning_source', ''))
            with self.db.tx() as conn:
                self._assert(conn, job)
                store.update_log(conn, log_id, output=mask(snapshot.get('content'), False), reasoning=mask(snapshot.get('reasoning'), False), observation=meta, elapsed_seconds=round(now - started, 3))
        try:
            if route['mode'] == 'demo':
                result = {'content': '【本地演示专项意见】遵守作者确认边界。' if advisory else canonical_json(contract.demo(job['kind'])), 'model': route['model'], 'transport': 'demo'}
                if design:
                    result['content'] = canonical_json(dict(characters=[dict(name='演示人物',profile_id=None,
                        modules=dict.fromkeys(contract.DESIGN_MODULES,'演示待设计'))],constraints='演示',conflicts='待核对',
                        world_handoff='核对资源代价',book_handoff='核对候选弧线'))
            else:
                from .agent_calls import MemoryCall
                deps = store.loads(job['dependencies'], {})
                terminal = contract.delivery_tool(job['kind']) if deps.get('structured_delivery') and not advisory else None
                if terminal:
                    system += '\n记忆审查完成后，调用 ' + terminal['name'] + ' 提交稿件。以工具字段为准。'
                public = None
                focus = canonical_json([data.get('selected_target'), data.get('author_instruction','')])
                if role == 'reader':
                    public = [{'id':'public:'+key,'title':key,'content':value if isinstance(value,str) else canonical_json(value),
                               'kind':'chapter','revision':1,'source':key} for key,value in data.items() if key in {'target_prose','disclosed_prose'}]
                elif job['kind'] == 'review':
                    with self.db.read() as conn:
                        chapter = store.chapter_row(conn,job['project_id'],deps['artifact']['chapter_id'])
                        focus = chapter['plan'] + '\n' + focus
                call = MemoryCall(self.db, pid=job['project_id'], task_id=job['id'], role=role, route=route,
                    system=system, prompt=prompt, secrets=secrets, guard=lambda c:self._assert(c,job), cancelled=cancelled,
                    log_id=log_id, chapter_number=deps.get('before'), input_ids=deps.get('plans',[]), public_records=public, call_type='creation',
                    assembly_focus=focus if public is None else None, reserve=job.get('_reserve',0),
                    root_limit=deps['max_calls']-deps.get('prior_used',0))
                try:
                    result = call.complete(terminal=terminal) if terminal else call.complete()
                finally:
                    log_id = call.log_id
                    snapshot.update(call.snapshot)
                    meta.update(call.meta)
                if memory_sessions is not None:
                    memory_sessions.append(call.memory)
            snapshot.update(result)
            content = mask(result['content'])
            if not content.strip():
                raise validation('模型返回空内容。')
            with self.db.tx() as conn:
                self._assert(conn, job)
                meta.update(transport=result.get('transport', 'buffered'), reasoning_source=result.get('reasoning_source', ''))
                store.update_log(conn, log_id, status='completed', output=content, reasoning=mask(result.get('reasoning')), model=mask(result.get('model') or route['model']), usage=result.get('usage'), observation=meta, elapsed_seconds=round(time.monotonic() - started, 3))
            return content
        except Exception as exc:
            details = exc.details if isinstance(exc, ApiError) and isinstance(exc.details, dict) else {}
            snapshot.update({k: details[k] for k in ('content', 'reasoning') if details.get(k)})
            error = mask(exc.message if isinstance(exc, ApiError) else f'调用失败：{type(exc).__name__}', False)
            with self.db.tx() as conn:
                store.update_log(conn, log_id, status='cancelled' if cancelled() else 'failed', error=error, output=mask(snapshot.get('content'), False), reasoning=mask(snapshot.get('reasoning'), False), elapsed_seconds=round(time.monotonic() - started, 3))
            raise

    def _work(self, job, data, reader_data, source_text, routes):
        try:
            reports, opinions, memory_sessions = [], [], []
            receipts = []
            from .agent_memory import source_valid, save_dependency
            roles = contract.TASK_ROLES[job['kind']]
            for index, role in enumerate(roles):
                advisory = job['kind'] != 'review' and index < len(roles) - 1
                # 审阅独立出报告；读者岗位只拿公开正文，不能先看到裁判或作者秘密。
                supplied = reader_data if role == 'reader' else dict(data)
                if job['kind'] != 'review' and opinions:
                    supplied['specialist_opinions'] = opinions.copy()
                job['_reserve'] = sum(1 if routes[r]['mode']=='demo' else 2 for r in roles[index+1:])
                # 重试匹配完整岗位输入、授权、合同与已校验读取依赖，不复用部分输出。
                stamp = sha256_text(canonical_json([role,contract.PROMPT_VERSION,supplied,job['expected_head'],
                    routes[role]['mode'],routes[role]['model'],routes[role].get('provider_id'),routes[role].get('protocol'),
                    routes[role].get('base_url'),routes[role].get('temperature'),job['project_hash']]))
                cached = None
                deps = store.loads(job['dependencies'], {})
                root = deps.get('bot_root') or deps.get('budget_root')
                if advisory and root:
                    with self.db.read() as conn:
                        for old in conn.execute("SELECT result FROM v3_creation_jobs WHERE project_id=? AND scope_key=? AND kind=? "
                                "AND (id=? OR json_extract(dependencies,'$.budget_root')=? OR json_extract(dependencies,'$.bot_root')=?) "
                                "AND status IN ('failed','budget_exhausted') ORDER BY rowid DESC",
                                (job['project_id'],job['scope_key'],job['kind'],root,root,root)):
                            match=store.loads(old[0],{}).get('checkpoints',{}).get(stamp)
                            if match and (routes[role]['mode']=='demo' or conn.execute(
                                    'SELECT 1 FROM v3_agent_memory_dependencies WHERE source_id=? AND project_id=?',
                                    (match['source'],job['project_id'])).fetchone()) and source_valid(conn,match['source']):
                                cached=match
                                break
                raw = cached['text'] if cached else self._invoke(job, role, supplied, routes[role], advisory, memory_sessions)
                if advisory:
                    opinion = {'role':role,'output':raw}
                    if role=='character_planner' and supplied.get('character_task')=='initial_design':
                        opinion['design'] = contract.initial_design(parse_output(raw),supplied['author_settings']['characters'])
                    opinions.append(opinion)
                    role_session = next((s for s in reversed(memory_sessions) if s.role==role),None)
                    if cached or routes[role]['mode']=='demo' or (role_session and not role_session.pending and not role_session.missing(raw)):
                        with self.db.tx() as conn:
                            self._assert(conn,job)
                            point = cached or {'source':job['id']+':'+role,'text':raw}
                            if not cached and role_session:
                                save_dependency(conn,[role_session],point['source'])
                            saved=store.loads(self._job(conn,job['project_id'],job['id'])['result'],{})
                            saved.setdefault('checkpoints',{})[stamp]=point
                            conn.execute('UPDATE v3_creation_jobs SET result=? WHERE id=?',(store.dumps(saved),job['id']))
                            receipts.append(point['source'])
                else:
                    value = parse_output(raw)
                    if job['kind'] == 'direction' and store.loads(job['dependencies'], {}).get('structured_delivery'):
                        cleaned = contract.direction_delivery(value)
                    else:
                        cleaned = contract.validate(value, job['kind'], source_text)
                    reports.append({'role': role, 'result': cleaned})
            result = reports[-1]['result']
            if job['kind'] == 'review':
                result = {'summary': '\n'.join(f"{r['role']}：{r['result']['summary']}" for r in reports), 'issues': [dict(i, reviewer=r['role']) for r in reports for i in r['result']['issues']], 'reports': reports}
            if opinions:
                result['specialist_opinions'] = opinions
            if memory_sessions:
                result['memory_audits'] = [s.audit() for s in memory_sessions]
            with self.db.tx() as conn:
                self._assert(conn, job)
                if any(not source_valid(conn,source) for source in receipts):
                    raise ApiError('CREATION_STALE','已复用岗位的依据发生变化。',status=409)
                deps=store.loads(job['dependencies'],{})
                deps['specialist_sources']=receipts
                number = conn.execute('SELECT COALESCE(MAX(revision),0)+1 FROM v3_creation_revisions WHERE project_id=? AND scope_key=?', (job['project_id'], job['scope_key'])).fetchone()[0]
                rid = new_id('plan')
                conn.execute('INSERT INTO v3_creation_revisions(id,project_id,kind,scope_key,parent_id,target_key,revision,content,dependencies,project_hash,base_head,job_id,mode,model,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (rid, job['project_id'], job['kind'], job['scope_key'], job['parent_id'], job['target_key'], number, store.dumps(result), store.dumps(deps), job['project_hash'], job['expected_head'], job['id'],
                     'demo' if any(r['mode'] == 'demo' for r in routes.values()) else 'remote', ', '.join(dict.fromkeys(r['model'] for r in routes.values())), utc_now()))
                from .agent_memory import bind_sessions
                bind_sessions(conn, memory_sessions, rid, store.dumps(result))
                dependency=conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=?',(rid,)).fetchone()
                if dependency:
                    evidence=store.loads(dependency[0],{})
                    for source in receipts:
                        old=conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=?',(source,)).fetchone()
                        if old:
                            for key in ('reads','assemblies','audits'):
                                for item in store.loads(old[0],{}).get(key,[]):
                                    if item not in evidence[key]:
                                        evidence[key].append(item)
                    conn.execute('UPDATE v3_agent_memory_dependencies SET evidence=? WHERE source_id=?',(store.dumps(evidence),rid))
                conn.execute("UPDATE v3_creation_jobs SET status='completed',result=?,updated_at=? WHERE id=?", (store.dumps({'revision_id': rid}), utc_now(), job['id']))
        except Exception as exc:
            error = exc.message if isinstance(exc, ApiError) else ('输出不是有效 JSON，请查看保留的调用日志。' if isinstance(exc, ValueError) else f'任务失败：{type(exc).__name__}')
            error = observation.visible_text(error, [*self.providers.secret_values(), *(r.get('api_key', '') for r in routes.values())], complete=False)
            with self.db.tx() as conn:
                row = self._job(conn, job['project_id'], job['id'])
                status = 'cancelled' if self.stop.is_set() or row['cancel_requested'] else 'failed'
                if status=='failed' and isinstance(exc,ApiError) and exc.code in {'CALL_LIMIT','BOT_BUDGET'}:
                    status='budget_exhausted'
                if status=='failed' and activity.memory_failure(conn,job['id']) and conn.execute(
                    "SELECT 1 FROM v3_bot_tasks WHERE child_id=? AND status='running'",(job['id'],)).fetchone():
                    status='awaiting_author'
                conn.execute('UPDATE v3_creation_jobs SET status=?,error=?,updated_at=? WHERE id=?', (status, error, utc_now(), job['id']))
                last = conn.execute('SELECT id FROM v2_logs WHERE run_id=? ORDER BY rowid DESC LIMIT 1', (job['id'],)).fetchone()
                if last:
                    store.update_log(conn, last['id'], status=status, error=error)
        finally:
            with self.lock:
                self.threads.discard(threading.current_thread())

    def cancel(self, pid, jid):
        with self.db.tx() as conn:
            project(conn, pid)
            self._job(conn, pid, jid)
            conn.execute("UPDATE v3_creation_jobs SET cancel_requested=1,updated_at=? WHERE id=? AND status='running'", (utc_now(), jid))
            return {'job': job_payload(self._job(conn, pid, jid))}

    def decision(self, pid, rid, body):
        decision = contract.text(body.get('decision'), 'decision', 20)
        reason = contract.text(body.get('reason', ''), 'reason', 3000, empty=True)
        if decision not in {'approve', 'reject'}:
            raise validation('请选择确认或拒绝。')
        with self.db.tx() as conn:
            project(conn, pid)
            from .activity import assert_bot_access
            from .plot_store import require_legacy
            require_legacy(conn,pid)
            assert_bot_access(conn, pid)
            idle(conn, pid)
            row = context.revision(conn, pid, rid)
            desired = 'approved' if decision == 'approve' else 'rejected'
            if row['status'] == desired:
                if row['kind'] == 'direction' and desired == 'approved' and store.loads(row['decision_data'], {}).get('option_key') != body.get('option_key'):
                    raise ApiError('CREATION_STALE', '这版已确认了其他方向，请刷新后基于新候选改选。', status=409)
                return {'revision': context.payload(conn, row)}
            if row['status'] != 'proposed':
                raise validation('只能决定待确认候选；修改已确认设计请提交新候选。')
            data = {}
            if decision == 'approve':
                context.require_valid(conn, row, approved=False)
                previous = context.head(conn, pid, row['scope_key'])
                if previous != row['base_head']:
                    raise ApiError('CREATION_STALE', '此候选生成后已有另一版本被确认，请基于当前版本重新讨论。', status=409)
                if previous and not reason:
                    raise validation('替换已确认规划需要填写修改理由与影响。')
                if row['kind'] == 'direction':
                    choice = contract.text(body.get('option_key'), 'option_key', 40)
                    if choice not in {x['key'] for x in store.loads(row['content'], {})['options']}:
                        raise validation('请选择此候选内的一个故事方向。')
                    data['option_key'] = choice
                if previous:
                    conn.execute("UPDATE v3_creation_revisions SET status='superseded' WHERE id=?", (previous,))
            elif not reason:
                raise validation('请填写拒绝理由，供后续讨论使用。')
            conn.execute('UPDATE v3_creation_revisions SET status=?,reason=?,decision_data=? WHERE id=?', (desired, reason, store.dumps(data), rid))
            return {'revision': context.payload(conn, context.revision(conn, pid, rid))}

    def materialize(self, pid, rid, body, *, dispatch_ref=None):
        with self.db.tx() as conn:
            project(conn, pid)
            from .activity import assert_bot_access, bind_result
            from .plot_store import require_legacy
            require_legacy(conn,pid)
            assert_bot_access(conn, pid, dispatch_ref)
            idle(conn, pid)
            row = context.revision(conn, pid, rid)
            context.require_valid(conn, row)
            if row['kind'] != 'chapters':
                raise validation('只有已确认的本节章纲可以交给六阶。')
            arc = context.revision(conn, pid, row['parent_id'])
            context.require_section_turn(conn, pid, arc, row['target_key'])
            entries = store.loads(row['content'], {})['chapters']
            existing = conn.execute('SELECT * FROM v3_creation_links WHERE revision_id=?', (rid,)).fetchall()
            if existing:
                by_key = {r['plan_key']: r['chapter_id'] for r in existing}
                result = {'chapter_ids': [by_key[x['key']] for x in entries]}
                bind_result(conn, pid, dispatch_ref, result)
                return result
            targets = body.get('chapter_ids', [])
            if not isinstance(targets, list) or (targets and (not all(isinstance(t, str) for t in targets) or len(targets) != len(entries) or len(set(targets)) != len(targets))):
                raise validation('更新章纲时必须逐章指定相同数量且不重复的现有章节。')
            previous_links = conn.execute('SELECT 1 FROM v3_creation_links l JOIN v3_creation_revisions r ON r.id=l.revision_id WHERE r.project_id=? AND r.scope_key=?', (pid, row['scope_key'])).fetchone()
            if previous_links and not targets:
                raise validation('此节已有交接章节；请明确选择对应章节更新章纲，避免重复建章。')
            boundary = store.loads(row['dependencies'], {})['before']
            if targets:
                target_rows = [store.chapter_row(conn, pid, t) for t in targets]
                if any(c is None for c in target_rows):
                    raise validation('指定章节不属于此作品。')
                numbers = [c['number'] for c in target_rows]
                if numbers[0] != boundary or numbers != list(range(boundary, boundary + len(entries))):
                    raise validation('交接必须从章纲指定起点开始，按章节顺序连续对应。')
                for target_id in targets:
                    linked = conn.execute('SELECT r.parent_id,r.target_key FROM v3_creation_links l JOIN v3_creation_revisions r ON r.id=l.revision_id WHERE l.chapter_id=?', (target_id,)).fetchone()
                    if linked and linked['parent_id'] == row['parent_id'] and linked['target_key'] != row['target_key']:
                        raise validation('指定章节属于当前纲的另一节，不能跨节覆盖其规划。')
            elif repo.next_chapter_number(conn, pid) != boundary:
                raise ApiError('CREATION_STALE', '章纲生成后章节排列已有变化，请重新规划或明确对应现有章节。', status=409)
            chapter_ids = []
            for i, entry in enumerate(entries):
                plan = '\n'.join(f'{label}：{entry[key]}' for key, label in [('goal', '本章任务'), ('viewpoint', '视角'), ('opening', '承接状态'), ('progression', '信息与情绪推进'), ('ending', '章末落点'), ('constraints', '边界与伏笔')])
                title = entry['title']
                now = utc_now()
                if targets:
                    chapter = store.chapter_row(conn, pid, targets[i])
                    if not chapter:
                        raise validation('指定章节不属于此作品。')
                    cid = chapter['id']
                    # 明确重接只换章纲，不碰正文；既有稿件和签收版本保留并标待复核。
                    digest = chapter_payload_hash(title, plan, chapter['content'], chapter['annotations'])
                    conn.execute("UPDATE chapters SET title=?,plan=?,revision=revision+1,draft_hash=?,status='draft',needs_review=1,updated_at=? WHERE id=?", (title, plan, digest, now, cid))
                    conn.execute('DELETE FROM v3_creation_links WHERE chapter_id=?', (cid,))
                    store.mark_all_stale(conn, cid)
                else:
                    cid = new_id('chap')
                    repo.insert_chapter(conn, {'id': cid, 'project_id': pid, 'number': repo.next_chapter_number(conn, pid), 'title': title, 'plan': plan,
                        'content': '', 'annotations': '', 'revision': 0, 'draft_hash': chapter_payload_hash(title, plan, '', ''), 'status': 'draft', 'extraction': 'partial',
                        'extraction_confirmed': False, 'needs_review': False, 'updated_at': now})
                conn.execute('INSERT INTO v3_creation_links(chapter_id,project_id,revision_id,plan_key,plan_hash) VALUES(?,?,?,?,?)', (cid, pid, rid, entry['key'], sha256_text(plan)))
                chapter_ids.append(cid)
            conn.execute('UPDATE projects SET updated_at=? WHERE id=?', (utc_now(), pid))
            result = {'chapter_ids': chapter_ids}
            bind_result(conn, pid, dispatch_ref, result)
            return result

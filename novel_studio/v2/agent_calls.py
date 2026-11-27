"""非六阶岗位的共享记忆调用：真实请求独立记账，交付之前验证读取回执。"""
from __future__ import annotations

import time

from ..errors import ApiError
from . import activity, agent_runtime, observation, store, upstream
from .agent_memory import MemorySession


class MemoryCall:
    def __init__(self, db, *, pid, task_id, role, route, system, prompt, secrets,
                 guard, cancelled, log_id=None, chapter_number=None, input_ids=(),
                 public_records=None, max_requests=5, call_type='memory_agent', view_holder=None, scene_number=0,
                 assembly_focus=None, progress=True, reserve=0, root_limit=None):
        self.db, self.pid, self.task_id, self.role = db, pid, task_id, role
        self.route, self.system, self.prompt = route, system, prompt
        self.assembly_focus = assembly_focus
        self.progress_enabled, self.reserve, self.root_limit = progress, reserve, root_limit
        if assembly_focus is not None and type(chapter_number) is not int:
            raise ApiError('MEMORY_CHANGED','缺少任务时点，不能装配章前材料。',status=409)
        self.chapter_id = None
        self.log_node = role
        if log_id:
            with db.read() as conn:
                initial=conn.execute('SELECT chapter_id,node_id FROM v2_logs WHERE id=?',(log_id,)).fetchone()
                self.chapter_id=initial['chapter_id'] if initial else None
                # 工具续接沿用入口日志的路由岗位；Bot 的记忆身份仍是 bot，不把续接记成另一岗位。
                self.log_node=initial['node_id'] if initial else role
        self.secrets = [*secrets, route.get('api_key', '')]
        self.guard, self.cancelled, self.log_id = guard, cancelled, log_id
        self.max_requests, self.started, self.last = max_requests, time.monotonic(), 0.0
        self.snapshot = {}
        self.meta = {'call_type':call_type, 'attempted':False}
        self.memory = MemorySession(db, pid, task_id, role, chapter_number=chapter_number,
            input_ids=input_ids, task_text=system+chr(10)+prompt, redact=self.mask, public_records=public_records,
            view_holder=view_holder,scene_number=scene_number) if pid else None

    def mask(self, value, complete=True):
        return observation.visible_text(value or '', self.secrets, complete=complete)

    def _before(self, index):
        if self.cancelled():
            raise ApiError('RUN_CANCELLED', '任务已取消，未发起后续记忆请求。', status=409)
        with self.db.tx() as conn:
            self.guard(conn)
            if index >= self.max_requests:
                raise ApiError('CALL_LIMIT', '此岗位达到记忆请求上限，未自动增加预算。', status=409)
            activity.guard_model_call(conn, self.task_id, reserved_log=self.log_id if index == 0 else None,
                                      reserve=self.reserve)
            if self.root_limit is not None and activity._log_calls(conn,self.task_id,False) + self.reserve >= self.root_limit:
                raise ApiError('CALL_LIMIT','当前任务额度已用完或已预留给后续岗位。',status=409)
            if self.memory:
                self.memory.check_current(conn)
                limits=[self.max_requests-index]
                if self.root_limit is not None:
                    limits.append(self.root_limit-activity._log_calls(conn,self.task_id,False)-self.reserve)
                parent=conn.execute('SELECT * FROM v3_bot_tasks WHERE id=? OR child_id=?',(self.task_id,self.task_id)).fetchone()
                if parent:
                    limits.append(parent['max_calls']-parent['used_calls']-self.reserve)
                self.memory.requests_left=max(1,min(limits))
            self.meta = {**self.meta, 'attempted':True, 'request_index':index,
                         'memory_session':self.memory.sid if self.memory else None}
            self.snapshot = {}
            if index or not self.log_id:
                self.log_id = store.insert_log(conn, project_id=self.pid, chapter_id=self.chapter_id, run_id=self.task_id, node_id=self.log_node,
                    status='running', model=self.mask(self.route['model']), provider_name=self.mask(self.route['provider_name']),
                    system_prompt=self.mask(self.system), prompt=self.mask(self.prompt), observation=self.meta)
            else:
                store.update_log(conn, self.log_id, observation=self.meta)
            row = conn.execute('SELECT * FROM v3_bot_tasks WHERE id=? OR child_id=?', (self.task_id,self.task_id)).fetchone()
            if row:
                activity.account_calls(conn, row)

    def _progress(self, value):
        self.snapshot.update(value)
        now = time.monotonic()
        if now-self.last < .35:
            return
        self.last = now
        self.meta.update({k:value[k] for k in ('transport','reasoning_source') if k in value})
        with self.db.tx() as conn:
            self.guard(conn)
            self._save(conn, 'running', complete=False)

    def _save(self, conn, status, *, complete=True, error=''):
        store.update_log(conn, self.log_id, status=status, output=self.mask(self.snapshot.get('content'),complete),
            reasoning=self.mask(self.snapshot.get('reasoning'),complete), usage=self.snapshot.get('usage'),
            model=self.mask(self.snapshot.get('model') or self.route['model']), observation=self.meta,
            elapsed_seconds=round(time.monotonic()-self.started,3), error=self.mask(error,False))

    def _response(self, index, payload):
        decoded = payload if isinstance(payload.get('content'),str) else upstream.decode_payload(payload, self.route['protocol'])
        decoded.update(payload.get('_observation') or {})
        self.snapshot = decoded
        if 'argument_chunks' in decoded:
            self.meta['argument_chunks'] = decoded['argument_chunks']
        self.meta['finish_reason'] = decoded.get('finish_reason')
        self.meta.update({k:decoded[k] for k in ('transport','reasoning_source') if k in decoded})
        with self.db.tx() as conn:
            self._save(conn, 'completed')

    def complete(self, *, terminal=None):
        try:
            if self.memory is None:
                # 未选择作品的题材推荐不借用任何作品记忆。
                self._before(0)
                result = upstream.chat_completion(protocol=self.route['protocol'], base_url=self.route['base_url'],
                    api_key=self.route['api_key'], model=self.route['model'], system_prompt=self.system, prompt=self.prompt,
                    timeout=self.route['timeout'], temperature=self.route['temperature'], cancelled=self.cancelled)
                self.snapshot = result
            else:
                envelope = None
                if self.progress_enabled:
                    self.memory.prepare_progress()
                if self.assembly_focus is not None and self.memory.public_records is None:
                    from .task_memory import prepare
                    envelope = agent_runtime.request_context(self.route['protocol'], self.system, self.memory)
                    self.prompt, self.meta['context_budget'] = prepare(self.memory, envelope[0], self.prompt,
                        envelope[1] + agent_runtime._tools_payload(self.route['protocol'], agent_runtime.terminal_schemas(terminal)),
                        self.assembly_focus, json_input=True)
                    if self.log_id:
                        with self.db.tx() as conn:
                            conn.execute('UPDATE v2_logs SET prompt=? WHERE id=?',(self.mask(self.prompt),self.log_id))
                result = agent_runtime.complete(route=self.route, system_prompt=self.system, prompt=self.prompt, memory=self.memory,
                    on_request=self._before, on_response=self._response, on_progress=self._progress, cancelled=self.cancelled,
                    envelope=envelope, terminal=terminal)
                if terminal:
                    self.meta['delivery'] = result.get('terminal_tool') or 'text'
                # 最后一轮日志只记最后一轮用量，不能再写入累计账单。
                self.snapshot.update(content=result['content'], usage=result.get('last_usage',result.get('usage')),
                    reasoning=result.get('last_reasoning',result.get('reasoning','')), model=result.get('model'))
            with self.db.tx() as conn:
                self.guard(conn)
                if self.memory:
                    self.memory.validate(conn, result['content'])
                    self.meta['memory_audit'] = self.memory.audit(result['content'])
                self._save(conn, 'completed')
            return {**result, 'usage':self.snapshot.get('usage'), 'reasoning':self.snapshot.get('reasoning','')}
        except Exception as exc:
            details = exc.details if isinstance(exc,ApiError) and isinstance(exc.details,dict) else {}
            if terminal and details.get('tool_input') and not details.get('content'):
                details['content'] = details['tool_input']
            self.meta['memory_failure'] = bool(details.get('memory_failure') or getattr(exc,'code','')=='MEMORY_REVIEW_INCOMPLETE')
            self.snapshot.update({k:details[k] for k in ('content','reasoning','usage') if k in details})
            if self.memory:
                self.meta['memory_audit'] = self.memory.audit(self.snapshot.get('content',''))
                audit = self.meta['memory_audit']
                # 纠错/分页耗尽预算仍交作者决定，但不增加请求，也不误归类网络故障。
                if (getattr(exc,'code','') in {'BOT_BUDGET','CALL_LIMIT'} and audit['status']=='incomplete'
                        and audit['tool_attempts']):
                    self.meta['memory_failure'] = True
            if self.log_id:
                with self.db.tx() as conn:
                    self._save(conn,'cancelled' if self.cancelled() else 'failed', complete=False,
                        error=exc.message if isinstance(exc,ApiError) else type(exc).__name__)
            raise

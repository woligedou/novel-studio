"""共享作品租约：只有程序持有的派工引用能进入本 Bot 的专业子任务。"""
from ..errors import ApiError
from ..util import utc_now
from . import store


def _log_calls(conn, task_id, default=True):
    return sum(bool(store.loads(r['observation'],{}).get('attempted',default)) for r in conn.execute('SELECT observation FROM v2_logs WHERE run_id=?',(task_id,)))


def account_calls(conn, row):
    count = _log_calls(conn,row['id'])
    for step in store.loads(row['steps'], []):
        cid = step.get('child_id')
        if not cid:
            continue
        if step['child_type'] == 'writing':
            child = conn.execute('SELECT calls FROM v2_runs WHERE id=?', (cid,)).fetchone()
            count += len(store.loads(child['calls'], [])) if child else 0
        elif step['child_type'] == 'steward':
            count += _log_calls(conn,cid,False)
        else:
            count += _log_calls(conn,cid)
    conn.execute('UPDATE v3_bot_tasks SET used_calls=? WHERE id=?', (count, row['id']))
    return count


def guard_model_call(conn, task_id, *, reserved_log=None, reserve=0):
    # 工具续接与子岗位都消耗同一个父预算，不能靠切换任务绕开。
    row = conn.execute('SELECT * FROM v3_bot_tasks WHERE id=? OR child_id=?', (task_id, task_id)).fetchone()
    if row is None:
        return
    if row['status'] != 'running' or row['cancel_requested']:
        raise ApiError('BOT_CANCELLED', 'Bot 已结束或取消，未发起后续调用。', status=409)
    count = account_calls(conn, row)
    if reserved_log:
        log = conn.execute('SELECT observation FROM v2_logs WHERE id=?', (reserved_log,)).fetchone()
        default = task_id == row['id'] or row['child_type'] != 'steward'
        if log and store.loads(log['observation'],{}).get('attempted',default):
            count -= 1
    if count + reserve >= row['max_calls']:
        raise ApiError('BOT_BUDGET', 'Bot 本轮调用预算已用完，未发起下一次请求。', status=409)


def assert_bot_access(conn, pid, dispatch_ref=None, *, check_baseline=True):
    row = conn.execute("SELECT * FROM v3_bot_tasks WHERE project_id IS ? AND status='running'", (pid,)).fetchone()
    if row is None:
        if dispatch_ref:
            raise ApiError('BOT_DISPATCH_EXPIRED', 'Bot 派工已经结束，不能创建迟到子任务。', status=409)
        return
    if not dispatch_ref or row['id'] != dispatch_ref[0]:
        raise ApiError('BOT_BUSY', 'Bot 正在统筹此作品，请等待或取消当前 Bot 任务。', status=409)
    steps = store.loads(row['steps'], [])
    if row['cancel_requested'] or row['phase'] != 'dispatching' or not steps or steps[-1]['index'] != dispatch_ref[1] or steps[-1]['status'] != 'dispatching' or row['child_id']:
        raise ApiError('BOT_DISPATCH_EXPIRED', 'Bot 派工已取消或已经执行。', status=409)
    from .bot_context import fingerprint
    if check_baseline and fingerprint(conn, pid) != row['baseline']:
        raise ApiError('BOT_STALE', '作者资料或当前版本已变化，Bot 需要重新观察后派工。', status=409)


def bind_child(conn, pid, dispatch_ref, child_type, child_id, chapter_id=''):
    if not dispatch_ref:
        return
    # 启动入口已在同一事务中核过快照；子服务自己的初始化写入不能误判为作者改动。
    assert_bot_access(conn, pid, dispatch_ref, check_baseline=False)
    row = conn.execute('SELECT * FROM v3_bot_tasks WHERE id=?', (dispatch_ref[0],)).fetchone()
    steps = store.loads(row['steps'], [])
    steps[-1].update(child_type=child_type, child_id=child_id, chapter_id=chapter_id, status='running')
    conn.execute("UPDATE v3_bot_tasks SET steps=?,child_type=?,child_id=?,phase='waiting_child',updated_at=? WHERE id=?",
                 (store.dumps(steps), child_type, child_id, utc_now(), row['id']))


def bind_result(conn, pid, dispatch_ref, result):
    if not dispatch_ref:
        return
    assert_bot_access(conn, pid, dispatch_ref, check_baseline=False)
    row = conn.execute('SELECT steps FROM v3_bot_tasks WHERE id=?', (dispatch_ref[0],)).fetchone()
    steps = store.loads(row['steps'], [])
    steps[-1].update(status='completed', result=result)
    conn.execute("UPDATE v3_bot_tasks SET steps=?,phase='planning',updated_at=? WHERE id=?",
                 (store.dumps(steps), utc_now(), dispatch_ref[0]))


def author_context(conn, pid, *, task_id=None, child_id=None):
    """只装配由作者响应接口记录的澄清；模型派工参数不能伪造这部分来源。"""
    row = conn.execute(
        'SELECT steps FROM v3_bot_tasks WHERE project_id=? AND ' + ('id=?' if task_id else 'child_id=?'),
        (pid, task_id or child_id),
    ).fetchone()
    if row is None:
        return None
    item = next((s for s in store.loads(row['steps'], []) if s.get('action') == 'author_response'), None)
    if not item:
        return None
    return {'original_instruction': item.get('original_instruction', ''),
            'author_answers': item.get('author_answers', []),
            'author_messages': item.get('author_messages', []),
            'boundary': '作者目标与澄清，不是世界事实，也不等于批准规划或签收正文。'}


def memory_override(conn, task_id):
    """授权只属于一次作者响应创建的Bot树，不从上下文任务继承。"""
    row = conn.execute('SELECT steps FROM v3_bot_tasks WHERE id=? OR child_id=?', (task_id,task_id)).fetchone()
    return next((s['memory_authorization'] for s in store.loads(row['steps'],[]) if s.get('action')=='author_response'
                 and s.get('memory_authorization')),None) if row else None


def memory_failure(conn, task_id):
    """从宿主日志取失败审查，不用模型文本猜测是否需要作者决定。"""
    for row in conn.execute('SELECT observation FROM v2_logs WHERE run_id=? ORDER BY rowid DESC',(task_id,)):
        meta=store.loads(row['observation'],{})
        # 网络故障也可能附带尚未完成的审计，只有明确的记忆停点才转作者指引。
        if meta.get('memory_failure'):
            return meta.get('memory_audit') or {'missing':['memory_tools']}
    return None

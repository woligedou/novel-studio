"""作者场景试演。历史节点可分叉，采用动作仅把选定事件交给规划参考。"""
from ..errors import ApiError, not_found, validation
from ..util import canonical_json, new_id, require_int, require_text, sha256_text, utc_now
from . import activity, store, structured_memory, upstream
from .creation_context import committed
from .steward import project
from .prompts import redact_text


DDL = '''CREATE TABLE IF NOT EXISTS v04_sandbox_branches (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE, scene INTEGER NOT NULL,
    cast_json TEXT NOT NULL, title TEXT NOT NULL, parent_id TEXT, fork_at INTEGER NOT NULL,
    events TEXT NOT NULL, revision INTEGER NOT NULL, adopted INTEGER NOT NULL DEFAULT 0,
    baseline TEXT NOT NULL, created_at TEXT NOT NULL)'''


def exists(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v04_sandbox_branches'").fetchone()


def payload(row):
    return {**dict(row), 'cast': store.loads(row['cast_json'], []), 'events': store.loads(row['events'], [])}


def state(conn, pid):
    project(conn, pid)
    rows = conn.execute('SELECT * FROM v04_sandbox_branches WHERE project_id=? ORDER BY rowid DESC', (pid,)) if exists(conn) else []
    return {'branches': [payload(row) for row in rows]}


def get(conn, pid, bid):
    row = conn.execute('SELECT * FROM v04_sandbox_branches WHERE project_id=? AND id=?', (pid, bid)).fetchone() if exists(conn) else None
    if row is None:
        raise not_found('BRANCH_NOT_FOUND', '找不到本作品的推演分支。')
    return payload(row)


def fingerprint(conn, pid, cid, scene, cast):
    chapter = store.chapter_row(conn, pid, cid)
    if not chapter:
        raise validation('请选择本作品的章节。')
    people = {p['id']:p['name'] for p in project(conn, pid)['characters']}
    if any(p not in people for p in cast):
        raise validation('推演人物与作品资料不一致。')
    memories = {}
    for person in cast:
        row = conn.execute("SELECT entity_id FROM v4_profile_links WHERE project_id=? AND profile_id=? AND branch='formal'", (pid, person)).fetchone()
        holder = row[0] if row else person
        # 复用正式岗位的限知与时点；每个角色只拿自己的已公开认知。
        result = structured_memory.run(conn, pid, [chapter['number'], scene], holder, 'memory.character_state', {})
        memories[person] = {'name': people[person], 'memory': result}
    return sha256_text(canonical_json([cid, chapter['number'], scene, memories, committed(conn, pid, chapter['number'])])), memories


def create(conn, pid, body):
    activity.assert_bot_access(conn, pid)
    project(conn, pid)
    title = require_text(body.get('title'), 'title', max_length=120, allow_empty=False).strip()
    parent = body.get('parent_id')
    if parent:
        old = get(conn, pid, parent)
        position = require_int(body.get('fork_at'), 'fork_at', minimum=0, maximum=len(old['events']))
        cid, scene, cast = old['chapter_id'], old['scene'], old['cast']
        events = old['events'][:position]
        if any(e['status'] != 'completed' for e in events):
            raise validation('请从最后一个完整事件或更早的位置建立分支。')
    else:
        position, events = 0, []
        cid = require_text(body.get('chapter_id'), 'chapter_id', max_length=120, allow_empty=False)
        scene = require_int(body.get('scene', 0), 'scene', minimum=0, maximum=100000)
        cast = body.get('cast')
        if not isinstance(cast, list) or not 1 <= len(cast) <= 8 or any(not isinstance(p, str) for p in cast) or len(set(cast)) != len(cast):
            raise validation('请指定一至八位不同的作品人物。')
    baseline, _ = fingerprint(conn, pid, cid, scene, cast)
    if parent and events and baseline != old['baseline']:
        raise validation('来源已改变，请从起点建立分支。')
    bid = new_id('branch')
    conn.execute(DDL)
    conn.execute('INSERT INTO v04_sandbox_branches VALUES(?,?,?,?,?,?,?,?,?,1,0,?,?)',
                 (bid, pid, cid, scene, canonical_json(cast), title, parent, position, canonical_json(events), baseline, utc_now()))
    return get(conn, pid, bid)


def change(service, pid, bid, body):
    action = body.get('action')
    if action not in {'inject', 'simulate', 'adopt'}:
        raise validation('请选择推演动作。')
    key = require_text(body.get('request_id'), 'request_id', max_length=100, allow_empty=False)
    revision = require_int(body.get('expected_revision'), 'expected_revision', minimum=1)
    with service.db.tx() as conn:
        activity.assert_bot_access(conn, pid)
        project(conn, pid)
        branch = get(conn, pid, bid)
        events = branch['events']
        digest = sha256_text(canonical_json(body))
        prior = next((e for e in events if e.get('request_id') == key), None)
        if prior:
            if prior['digest'] != digest:
                raise validation('请求编号已用于其他内容。')
            return branch
        if branch['revision'] != revision or branch['adopted'] or len(events) >= 100:
            raise ApiError('BRANCH_CONFLICT', '分支已更新、已采用或达到事件上限。', status=409)
        stamp, memory = fingerprint(conn, pid, branch['chapter_id'], branch['scene'], branch['cast'])
        if stamp != branch['baseline'] or any(e['status'] != 'completed' for e in events):
            raise validation('来源已变或上轮未完成，请从有效历史位置分叉。')
        actor = body.get('actor', '')
        if action != 'adopt' and actor not in branch['cast']:
            raise validation('人物必须属于当前分支。')
        text = '' if action != 'inject' else require_text(body.get('text'), 'text', max_length=4000, allow_empty=False).strip()
        if action == 'adopt' and not events:
            raise validation('分支还没有可采用的推演。')
        event = {'request_id': key, 'digest': digest, 'action': action, 'actor': actor, 'text': text,
                 'status': 'running' if action == 'simulate' else 'completed', 'created_at': utc_now()}
        if action == 'simulate':
            route = service.providers.resolve('actor')
            prompt = canonical_json({'character': memory[actor], 'shared_scene': branch['title'],
                                     'observed_events': [{'actor': e['actor'], 'text': e['text']} for e in events if e['action'] != 'adopt']})
            system = '你扮演当前场景的一位人物。根据人物可见记忆和场内已发生的公开行动，只提交本人物的一项可观察行动或对白。'
            log = store.insert_log(conn, project_id=pid, chapter_id=branch['chapter_id'], run_id=bid, node_id='actor',
                status='running', provider_name=route['provider_name'], model=route['model'], observation={'call_type':'sandbox_turn', 'attempted':route['mode']!='demo'})
        events.append(event)
        conn.execute('UPDATE v04_sandbox_branches SET events=?, revision=revision+1, adopted=? WHERE id=?',
                     (canonical_json(events), int(action == 'adopt'), bid))
        if action != 'simulate':
            return get(conn, pid, bid)
    try:
        response = {'content': '【本地演示】' + memory[actor]['name'] + '询问对方的来意。'} if route['mode'] == 'demo' else upstream.chat_completion(
            **{k:route[k] for k in ('base_url','api_key','protocol','model','temperature','timeout')},
            system_prompt=system, prompt=prompt, max_output_tokens=900)
        text = redact_text(require_text(response['content'], '行动', max_length=8000, allow_empty=False), service.providers.secret_values())
        event.update(status='completed', text=text)
    except Exception:
        response = {}
        event.update(status='failed', text='本轮推演失败，可从前一个节点另开分支。')
    with service.db.tx() as conn:
        if fingerprint(conn, pid, branch['chapter_id'], branch['scene'], branch['cast'])[0] != stamp:
            event.update(status='failed', text='本轮资料已变，结果未采用。')
        conn.execute('UPDATE v04_sandbox_branches SET events=? WHERE id=? AND revision=?', (canonical_json(events), bid, revision+1))
        store.update_log(conn, log, status=event['status'], output=event['text'], usage=response.get('usage'))
        return get(conn, pid, bid)


def adopted(conn, pid):
    if not exists(conn):
        return []
    result = []
    for row in conn.execute('SELECT * FROM v04_sandbox_branches WHERE project_id=? AND adopted=1 ORDER BY rowid DESC LIMIT 8', (pid,)):
        branch = payload(row)
        try:
            stamp, _ = fingerprint(conn, pid, row['chapter_id'], row['scene'], branch['cast'])
        except ApiError:
            continue
        if stamp == row['baseline']:
            result.append({'branch_id': row['id'], 'scene': row['title'], 'proposed_events': [e['text'] for e in branch['events'] if e['action'] != 'adopt']})
    return result

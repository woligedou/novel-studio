"""作品级乐观锁，区间稿和正式版本分库表保存。"""
import json

from .. import repo
from ..errors import ApiError, validation
from ..util import canonical_json, new_id, request_hash, utc_now
from . import store


def install(c):
    # 既有 schema 18 不改列、不替换历史；单独的增量结构可重复安装。
    for sql in (
        """CREATE TABLE IF NOT EXISTS plot_work(
            pid TEXT PRIMARY KEY REFERENCES projects(id), version INTEGER NOT NULL,
            enabled INTEGER NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS plot_history(
            pid TEXT NOT NULL, version INTEGER NOT NULL, event TEXT NOT NULL,
            data TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(pid,version))""",
        """CREATE TABLE IF NOT EXISTS plot_attempts(
            id TEXT PRIMARY KEY,pid TEXT NOT NULL,run TEXT NOT NULL,stage TEXT NOT NULL,
            status TEXT NOT NULL,receipt TEXT NOT NULL,request_hash TEXT NOT NULL,
            log_id TEXT NOT NULL,created TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS plot_batches(
            id TEXT PRIMARY KEY,pid TEXT NOT NULL,source TEXT NOT NULL,manifest TEXT NOT NULL,
            idem TEXT NOT NULL,receipt TEXT NOT NULL,post TEXT NOT NULL,created TEXT NOT NULL,
            UNIQUE(pid,idem), UNIQUE(pid,manifest))""",
        """CREATE TABLE IF NOT EXISTS plot_archive(
            pid TEXT NOT NULL,batch TEXT PRIMARY KEY,state TEXT NOT NULL,active INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS plot_keys(
            pid TEXT NOT NULL,key TEXT NOT NULL,manifest TEXT NOT NULL,PRIMARY KEY(pid,key))""",
        """CREATE TABLE IF NOT EXISTS plot_ledger(
            pid TEXT NOT NULL,batch TEXT NOT NULL,effect TEXT NOT NULL,record TEXT NOT NULL,
            PRIMARY KEY(pid,batch,effect))""",
        'CREATE INDEX IF NOT EXISTS plot_attempt_by_run ON plot_attempts(pid,run)',
    ):
        c.execute(sql)


def stop(text, code='PLOT_CONFLICT'):
    raise ApiError(code, text, status=409)


def enabled(c, pid):
    if not pid or not c.execute("SELECT 1 FROM sqlite_master WHERE name='plot_work'").fetchone():
        return False
    return bool(c.execute("SELECT 1 FROM plot_work WHERE pid=? AND enabled=1", (pid,)).fetchone())


def require_legacy(c, pid):
    if enabled(c, pid) or (pid and read(c,pid)['phase']=='running'):
        stop('当前作品采用区间剧情流程，请在 Bot 的剧情区间内继续；不能从旧入口生成或单章签收。','PLOT_MODE')


def read(c, pid):
    row = c.execute('SELECT state FROM plot_work WHERE pid=?', (pid,)).fetchone()
    return json.loads(row[0]) if row else dict(pid=pid, version=0, enabled=False, phase='off')


def save(c, s, event, details=None):
    v = s['version']
    pid = s['pid']
    s['version'] += 1
    now = utc_now()
    if v:
        updated = c.execute('UPDATE plot_work SET version=?,enabled=?,state=?,updated=? WHERE pid=? AND version=?',
                            (v+1, int(s['enabled']), canonical_json(s), now, pid, v))
        if not updated.rowcount:
            stop('页面版本已变化，请刷新。')
    else:
        c.execute('INSERT INTO plot_work VALUES(?,?,?,?,?)', (pid,1,int(s['enabled']),canonical_json(s),now))
    payload = dict(run=s.get('id'), phase=s['phase'], source=s.get('source'), candidate=s.get('candidate'),
                   interval=s.get('interval'), detail=details)
    c.execute('INSERT INTO plot_history VALUES(?,?,?,?,?)', (pid,v+1,event,canonical_json(payload),now))


def snapshot(c, pid):
    project = repo.get_project_row(c, pid)
    if not project or project['deleted_at']:
        stop('作品不存在或已移入回收站。')
    signed, pending = repo.committed_sources(c,pid)
    # 旧规划只做迁移盘点，不将正文、完整书纲或旧 Bot 对话转交给模型。
    plans=[dict(r) for r in c.execute("SELECT id,kind,revision FROM v3_creation_revisions WHERE project_id=? AND status='approved' ORDER BY rowid",(pid,))]
    links={r['chapter_id']:dict(r) for r in c.execute('SELECT chapter_id,revision_id,plan_key,plan_hash FROM v3_creation_links WHERE project_id=? ORDER BY chapter_id',(pid,))}
    chapters = repo.list_chapter_rows(c,pid)
    refs = [dict(id=r['chapter_id'], number=r['number'], revision=r['revision'], hash=r['content_hash']) for r in signed]
    # 旧作可以从 r0 签收；只有 NULL 表示从未签收。
    unmatched = [r['number'] for r in chapters if r['committed_revision'] is None or
                 r['committed_revision'] != r['revision'] or r['needs_review']]
    data = dict(prefix=refs, plans=plans,links=links,world=project['world_revision'], unmatched=unmatched, pending=[r['number'] for r in pending],
                settings=request_hash([project[k] for k in ('title','premise','world','outline','genre','characters')]),
                chapters=[(r['id'],r['revision'],r['draft_hash']) for r in chapters])
    return dict(hash=request_hash(data), prefix=refs, unmatched=unmatched, pending=data['pending'],
                world=project['world_revision'], count=len(chapters),plans=plans,
                unmapped=[r['number'] for r in signed if r['chapter_id'] not in links],
                legacy=[dict(number=r['number'],title=r['title'],revision=r['revision'],linked=r['chapter_id'] in links) for r in signed])


def check(c, s):
    current = snapshot(c,s['pid'])
    if current['hash'] != s['base']['hash']:
        stop('作品资料、章稿或已签前文已变，原许可和送签清单停止使用。请检查影响并重新锁定。','PLOT_STALE')
    return current


def ready(c, pid):
    from .creation import idle
    idle(c,pid)
    if c.execute("SELECT 1 FROM v3_bot_tasks WHERE project_id=? AND status='running'",(pid,)).fetchone():
        stop('Bot 正在处理本作品。')


def expected(s, body):
    if type(body.get('version')) is not int or body['version'] != s['version']:
        stop('操作对应的版本已变，请刷新后重试。','PLOT_STALE')


def string(value, label, limit=12000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise validation(f'{label}须为非空文字，最多 {limit} 字。')
    return value.strip()

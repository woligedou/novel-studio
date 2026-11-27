"""作者预授权账本。调用方使用 db.tx()；这里不调度任务、不发送请求。"""
from datetime import datetime, timezone

from ..util import new_id
from .scene_memory import _transaction, _source

DDL = ('''CREATE TABLE IF NOT EXISTS v4_extract_grants (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), first_chapter INTEGER NOT NULL CHECK(first_chapter>0),
    last_chapter INTEGER NOT NULL CHECK(last_chapter>=first_chapter), chapter_limit INTEGER NOT NULL DEFAULT 2 CHECK(chapter_limit>0),
    total_limit INTEGER NOT NULL CHECK(total_limit>0), reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
    used INTEGER NOT NULL DEFAULT 0 CHECK(used>=0 AND used+reserved<=total_limit), expires_at TEXT NOT NULL,
    revoked_revision INTEGER CHECK(revoked_revision>0), UNIQUE(project_id,id))''',
    '''CREATE TABLE IF NOT EXISTS v4_extract_reservations (
    project_id TEXT NOT NULL, chapter_id TEXT NOT NULL REFERENCES chapters(id), source_revision INTEGER NOT NULL,
    extract_version TEXT NOT NULL, grant_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('reserved','used','released')),
    PRIMARY KEY(project_id,chapter_id,source_revision,extract_version),
    FOREIGN KEY(project_id,grant_id) REFERENCES v4_extract_grants(project_id,id))''',
    'CREATE INDEX IF NOT EXISTS idx_v4_grant_usage ON v4_extract_reservations(grant_id,chapter_id,state)')


def _expiry(value):
    t=datetime.fromisoformat(value)
    if t.tzinfo is None: raise ValueError('有效期须包含时区')
    return t.astimezone(timezone.utc)


def _positive(*values):
    if any(type(x) is not int or x<=0 for x in values): raise ValueError('额度、章节和尝试序号须为正整数')


def create(conn,pid,first,last,total_limit,expires_at,*,chapter_limit=2):
    _transaction(conn); _positive(first,last,total_limit,chapter_limit)
    if last<first: raise ValueError('授权章节范围倒置')
    gid=new_id('grant')
    conn.execute('INSERT INTO v4_extract_grants(id,project_id,first_chapter,last_chapter,chapter_limit,total_limit,expires_at) VALUES(?,?,?,?,?,?,?)',
                 (gid,pid,first,last,chapter_limit,total_limit,_expiry(expires_at).isoformat()))
    return gid


def revoke(conn,pid,gid,revision):
    _transaction(conn); _positive(revision)
    # 发送边界前仍 reserved 的全部释放；已经消耗的尝试（含响应未知）不退款。
    changed=conn.execute('UPDATE v4_extract_grants SET revoked_revision=?,reserved=0 WHERE project_id=? AND id=? AND revoked_revision IS NULL',
                         (revision,pid,gid)).rowcount
    if changed:
        conn.execute("UPDATE v4_extract_reservations SET state='released' WHERE grant_id=? AND state='reserved'",(gid,))
        conn.execute("UPDATE v4_extract_attempts SET state='released' WHERE grant_id=? AND state='reserved'",(gid,))
    return bool(changed)


def reserve(conn,pid,gid,cid,source_revision,extract_version,*,required=1):
    _transaction(conn); _positive(required)
    if not isinstance(extract_version,str) or not extract_version.strip(): raise ValueError('提炼版本不能为空')
    key=(pid,cid,source_revision,extract_version)
    def deny(reason,remaining=0): return dict(status='denied',reason=reason,required=required,remaining=remaining)
    g=conn.execute('SELECT * FROM v4_extract_grants WHERE project_id=? AND id=?',(pid,gid)).fetchone()
    if not g or g['revoked_revision'] or _expiry(g['expires_at'])<=datetime.now(timezone.utc): return deny('no_active_grant')
    chapter=conn.execute('SELECT number FROM chapters WHERE project_id=? AND id=?',(pid,cid)).fetchone()
    if not chapter or not g['first_chapter']<=chapter[0]<=g['last_chapter']: return deny('outside_scope')
    src=_source(conn,pid,cid)
    if not src or src[0]!=source_revision: return deny('stale_source')
    row=conn.execute('SELECT grant_id,state FROM v4_extract_reservations WHERE (project_id,chapter_id,source_revision,extract_version)=(?,?,?,?)',key).fetchone()
    if row: return dict(status=row['state'],key=key) if row['grant_id']==gid else deny('already_bound')
    count=conn.execute("SELECT count(*) FROM v4_extract_reservations WHERE project_id=? AND chapter_id=? AND state!='released'",(pid,cid)).fetchone()[0]
    count+=conn.execute("SELECT count(*) FROM v4_extract_attempts WHERE chapter_id=? AND state!='released'",(cid,)).fetchone()[0]
    remaining=min(g['chapter_limit']-count,g['total_limit']-g['used']-g['reserved'])
    if required>remaining: return deny('quota',max(0,remaining))
    conn.execute("INSERT INTO v4_extract_reservations VALUES(?,?,?,?,?,'reserved')",(*key,gid))
    conn.execute('UPDATE v4_extract_grants SET reserved=reserved+1 WHERE id=?',(gid,))
    return dict(status='reserved',key=key)


def consume(conn,key):
    """在发送边界确认一次尝试；调用者只有首次返回 True 才能发送。"""
    _transaction(conn)
    row=conn.execute('SELECT grant_id,state FROM v4_extract_reservations WHERE (project_id,chapter_id,source_revision,extract_version)=(?,?,?,?)',key).fetchone()
    if not row or row['state']!='reserved': return False
    g=conn.execute('SELECT * FROM v4_extract_grants WHERE id=?',(row['grant_id'],)).fetchone()
    src=_source(conn,key[0],key[1]); allowed=not g['revoked_revision'] and _expiry(g['expires_at'])>datetime.now(timezone.utc) and src and src[0]==key[2]
    conn.execute('UPDATE v4_extract_reservations SET state=? WHERE (project_id,chapter_id,source_revision,extract_version)=(?,?,?,?)',
                 ('used' if allowed else 'released',*key))
    conn.execute('UPDATE v4_extract_grants SET reserved=reserved-1,used=used+? WHERE id=?',(int(bool(allowed)),g['id']))
    return bool(allowed)

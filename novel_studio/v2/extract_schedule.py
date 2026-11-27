"""签收后调度账。任务幂等与每次实际尝试分开；本模块不接触上游。"""
from datetime import datetime, timezone

from ..errors import ApiError, validation
from ..util import new_id
from . import activity

DDL=("""CREATE TABLE IF NOT EXISTS v4_extract_dispatch(project_id TEXT NOT NULL REFERENCES projects(id),
 chapter_id TEXT NOT NULL REFERENCES chapters(id),source_revision INTEGER NOT NULL,extract_version TEXT NOT NULL,
 content_hash TEXT NOT NULL,job_id TEXT REFERENCES v2_steward_jobs(id),reason TEXT NOT NULL,required INTEGER NOT NULL,
 remaining INTEGER NOT NULL,PRIMARY KEY(project_id,chapter_id,source_revision,extract_version))""",
 'CREATE INDEX IF NOT EXISTS idx_dispatch_text ON v4_extract_dispatch(chapter_id,extract_version,content_hash)',
 """CREATE TABLE IF NOT EXISTS v4_extract_attempts(id TEXT PRIMARY KEY,grant_id TEXT NOT NULL REFERENCES v4_extract_grants(id),
 job_id TEXT NOT NULL REFERENCES v2_steward_jobs(id),chapter_id TEXT NOT NULL REFERENCES chapters(id),part INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('reserved','used','released')),log_id TEXT REFERENCES v2_logs(id))""",
 "CREATE UNIQUE INDEX IF NOT EXISTS idx_attempt_pending ON v4_extract_attempts(job_id,part) WHERE state='reserved'",
 'CREATE INDEX IF NOT EXISTS idx_attempt_chapter ON v4_extract_attempts(chapter_id,state)')


def quota(c,pid,cid,number,required):
    from . import extract_grants as grants
    rows=c.execute('SELECT * FROM v4_extract_grants WHERE project_id=? AND ? BETWEEN first_chapter AND last_chapter ORDER BY rowid DESC',(pid,number)).fetchall()
    if not rows: return None,0,'NO_GRANT'
    active=[g for g in rows if not g['revoked_revision'] and grants._expiry(g['expires_at'])>datetime.now(timezone.utc)]
    if not active: return None,0,'GRANT_EXPIRED' if any(not g['revoked_revision'] for g in rows) else 'GRANT_REVOKED'
    used=c.execute("SELECT count(*) FROM v4_extract_attempts WHERE chapter_id=? AND state!='released'",(cid,)).fetchone()[0]
    used+=c.execute("SELECT count(*) FROM v4_extract_reservations WHERE chapter_id=? AND state!='released'",(cid,)).fetchone()[0]
    choices=[(min(g['chapter_limit']-used,g['total_limit']-g['reserved']-g['used']),g) for g in active]
    n,g=max(choices,key=lambda x:x[0]); return g['id'],max(0,n),'' if n>=required else 'GRANT_QUOTA'


def reserve(c,gid,jid,cid,parts):
    # 调用方在同一 BEGIN IMMEDIATE 内完成整章预算判断与全部尚未发送段的占额。
    for i in parts:
        c.execute("INSERT INTO v4_extract_attempts VALUES(?,?,?,?,?,'reserved',NULL)",(new_id('attempt'),gid,jid,cid,i))
    c.execute('UPDATE v4_extract_grants SET reserved=reserved+? WHERE id=?',(len(parts),gid))


def spend(c,jid,index,log):
    from . import extract_grants as grants
    r=c.execute("SELECT a.id,a.grant_id,g.expires_at,g.revoked_revision FROM v4_extract_attempts a JOIN v4_extract_grants g ON g.id=a.grant_id WHERE job_id=? AND part=? AND state='reserved'",(jid,index)).fetchone()
    if not r or r['revoked_revision'] or grants._expiry(r['expires_at'])<=datetime.now(timezone.utc):
        raise ApiError('GRANT_INACTIVE','授权已撤回或过期，未发送。',status=409)
    c.execute("UPDATE v4_extract_attempts SET state='used',log_id=? WHERE id=?",(log,r['id']))
    c.execute('UPDATE v4_extract_grants SET reserved=reserved-1,used=used+1 WHERE id=?',(r['grant_id'],))


def release(c,jid):
    for gid,n in c.execute("SELECT grant_id,count(*) FROM v4_extract_attempts WHERE job_id=? AND state='reserved' GROUP BY grant_id",(jid,)).fetchall():
        c.execute('UPDATE v4_extract_grants SET reserved=reserved-? WHERE id=?',(n,gid))
    c.execute("UPDATE v4_extract_attempts SET state='released' WHERE job_id=? AND state='reserved'",(jid,))


def status(c,pid,cid,revision,version):
    r=c.execute('SELECT d.*,j.status job_status,j.error FROM v4_extract_dispatch d LEFT JOIN v2_steward_jobs j ON j.id=d.job_id WHERE (d.project_id,d.chapter_id,d.source_revision,d.extract_version)=(?,?,?,?)',(pid,cid,revision,version)).fetchone()
    if r: return dict(status=r['job_status'] or 'waiting',reason=r['error'] or r['reason'],job_id=r['job_id'],required=r['required'],remaining=r['remaining'])


def remember(c,pid,src,version,jid,reason,required,remaining):
    c.execute('INSERT INTO v4_extract_dispatch VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,chapter_id,source_revision,extract_version) DO UPDATE SET job_id=excluded.job_id,reason=excluded.reason,required=excluded.required,remaining=excluded.remaining',
              (pid,src['chapter_id'],src['revision'],version,src['hash'],jid,reason,required,remaining))
    return status(c,pid,src['chapter_id'],src['revision'],version)


def manage(db,pid,action,body,gid=None):
    from . import extract_grants as grants
    from .steward import project
    with db.tx() as c:
        project(c,pid)
        if action=='list': return {'grants':[dict(r) for r in c.execute('SELECT * FROM v4_extract_grants WHERE project_id=? ORDER BY rowid DESC',(pid,))]}
        activity.assert_bot_access(c,pid)
        # 撤回是停止后续付费的紧急控制，即便任务正在运行也必须可用。
        if action!='revoke' and c.execute("SELECT 1 FROM v2_steward_jobs WHERE project_id=? AND status='running'",(pid,)).fetchone():
            raise ApiError('STEWARD_BUSY','此作品已有进行中的任务。',status=409)
        if action=='create':
            if set(body)-{'first_chapter','last_chapter','total_limit','expires_at','chapter_limit'}: raise validation('授权含未知字段')
            try: gid=grants.create(c,pid,body['first_chapter'],body['last_chapter'],body['total_limit'],body['expires_at'],chapter_limit=body.get('chapter_limit',2))
            except (ValueError,TypeError,KeyError,OverflowError) as e: raise validation('无效授权参数：'+str(e)) from None
        else:
            if body: raise validation('撤回不接受额外字段')
            if not c.execute('SELECT 1 FROM v4_extract_grants WHERE id=? AND project_id=?',(gid,pid)).fetchone(): raise ApiError('GRANT_NOT_FOUND','授权不存在',status=404)
            grants.revoke(c,pid,gid,1)
        return {'grant':dict(c.execute('SELECT * FROM v4_extract_grants WHERE id=?',(gid,)).fetchone())}

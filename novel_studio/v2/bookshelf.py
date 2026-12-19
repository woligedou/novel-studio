"""书架删除为可恢复的软删除；不触碰正文、记忆快照和运行历史。"""
from .. import repo
from ..errors import ApiError, not_found, validation
from ..util import require_bool, utc_now


def list_trash(db):
    with db.read() as conn:
        rows = conn.execute("SELECT * FROM projects WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC").fetchall()
        return {"projects": [repo.project_payload(r) | {"deleted_at": r["deleted_at"]} for r in rows]}


def delete(db, pid, body):
    if not require_bool(body.get("confirm"), "confirm", default=False):
        raise validation("删除作品需要二次确认。")
    with db.tx() as conn:
        row = repo.get_project_row(conn, pid)
        if row is None:
            raise not_found("PROJECT_NOT_FOUND", "作品不存在或已删除。")
        if body.get("title") != row["title"]:
            raise ApiError("PROJECT_CHANGED", "作品名称已变化，请刷新并重新确认。", status=409)
        from . import plot_store
        if plot_store.read(conn,pid)['phase']=='running':
            raise ApiError('RUN_ACTIVE','剧情任务运行中，请先暂停。',status=409)
        for table in ("v2_runs", "v2_sample_runs", "v2_steward_jobs", "v3_creation_jobs", "v3_bot_tasks"):
            if conn.execute(f"SELECT 1 FROM {table} WHERE project_id=? AND status='running'", (pid,)).fetchone():
                raise ApiError("RUN_ACTIVE", "作品有任务正在运行，请取消或等待完成后再删除。", status=409)
        conn.execute("UPDATE projects SET deleted_at=? WHERE id=?", (utc_now(), pid))
        active = conn.execute("SELECT value FROM meta WHERE key='active_project_id'").fetchone()
        if active and active["value"] == pid:
            conn.execute("DELETE FROM meta WHERE key='active_project_id'")
    return {"deleted": True, "recoverable": True, "project_id": pid}


def restore(db, pid):
    with db.tx() as conn:
        row = conn.execute("SELECT id FROM projects WHERE id=? AND deleted_at IS NOT NULL", (pid,)).fetchone()
        if row is None:
            raise not_found("PROJECT_NOT_FOUND", "回收站中没有此作品。")
        conn.execute("UPDATE projects SET deleted_at=NULL WHERE id=?", (pid,))
    return {"restored": True, "project_id": pid}

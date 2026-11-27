"""宿主库的数据访问层。

这里只做 SQL 与行转换，不包含业务判断；业务判断集中在 ``service.py``。
所有返回给 API 的对象都显式挑选字段，避免把内部列（例如未来的密钥列）
意外带出去。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .util import chapter_payload_hash


def _loads(text: str | None, fallback: Any) -> Any:
    if not text:
        return fallback
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return fallback


# ----------------------------------------------------------------------
# projects
# ----------------------------------------------------------------------
def project_payload(row: sqlite3.Row) -> dict:
    characters = _loads(row["characters"], [])
    if not isinstance(characters, list):
        characters = []
    return {
        "id": row["id"],
        "title": row["title"],
        "genre": row["genre"],
        "premise": row["premise"],
        "world": row["world"],
        "outline": row["outline"],
        "characters": characters,
        "world_revision": int(row["world_revision"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        # 额外字段：前端可据此持续展示"演示工程"标记。
        "is_demo": bool(row["demo"]),
    }


def get_project_row(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,)).fetchone()


def list_project_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY created_at, rowid").fetchall())


def insert_project(conn: sqlite3.Connection, project: dict) -> None:
    conn.execute(
        "INSERT INTO projects(id, title, genre, premise, world, outline, characters, "
        "world_revision, memory_path, memory_world_revision, demo, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            project["id"],
            project["title"],
            project["genre"],
            project["premise"],
            project["world"],
            project["outline"],
            json.dumps(project["characters"], ensure_ascii=False),
            project["world_revision"],
            project.get("memory_path"),
            project.get("memory_world_revision"),
            1 if project.get("demo") else 0,
            project["created_at"],
            project["updated_at"],
        ),
    )


def update_project(conn: sqlite3.Connection, project_id: str, fields: dict) -> None:
    allowed = ("title", "genre", "premise", "world", "outline", "characters", "updated_at")
    parts: list[str] = []
    values: list[Any] = []
    for key in allowed:
        if key not in fields:
            continue
        value = fields[key]
        if key == "characters":
            value = json.dumps(value, ensure_ascii=False)
        parts.append(f"{key} = ?")
        values.append(value)
    if not parts:
        return
    values.append(project_id)
    conn.execute(f"UPDATE projects SET {', '.join(parts)} WHERE id = ?", values)


# ----------------------------------------------------------------------
# chapters
# ----------------------------------------------------------------------
def chapter_payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "number": int(row["number"]),
        "title": row["title"],
        "plan": row["plan"],
        "content": row["content"],
        "annotations": row["annotations"],
        "revision": int(row["revision"]),
        "content_hash": row["draft_hash"],
        "status": row["status"],
        "committed_revision": (
            int(row["committed_revision"]) if row["committed_revision"] is not None else None
        ),
        "needs_review": bool(row["needs_review"]),
        "updated_at": row["updated_at"],
        # 额外字段：显式暴露抽取状态，前端可提示"complete 需人工确认"。
        "extraction": row["extraction"],
        "extraction_confirmed": bool(row["extraction_confirmed"]),
        "committed_at": row["committed_at"],
    }


def get_chapter_row(
    conn: sqlite3.Connection, project_id: str, chapter_id: str
) -> sqlite3.Row | None:
    """同一作品内校验 cid 归属；跨作品 id 一律视为不存在。"""
    return conn.execute(
        "SELECT * FROM chapters WHERE id = ? AND project_id = ?", (chapter_id, project_id)
    ).fetchone()


def list_chapter_rows(conn: sqlite3.Connection, project_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM chapters WHERE project_id = ? ORDER BY number", (project_id,)
        ).fetchall()
    )


def next_chapter_number(conn: sqlite3.Connection, project_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(number), 0) AS value FROM chapters WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    return int(row["value"]) + 1


def insert_chapter(conn: sqlite3.Connection, chapter: dict) -> None:
    conn.execute(
        "INSERT INTO chapters(id, project_id, number, title, plan, content, annotations, "
        "revision, draft_hash, status, committed_revision, committed_hash, extraction, "
        "extraction_confirmed, needs_review, committed_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            chapter["id"],
            chapter["project_id"],
            chapter["number"],
            chapter["title"],
            chapter["plan"],
            chapter["content"],
            chapter["annotations"],
            chapter["revision"],
            chapter["draft_hash"],
            chapter["status"],
            chapter.get("committed_revision"),
            chapter.get("committed_hash"),
            chapter["extraction"],
            1 if chapter.get("extraction_confirmed") else 0,
            1 if chapter.get("needs_review") else 0,
            chapter.get("committed_at"),
            chapter["updated_at"],
        ),
    )


def hash_for_chapter(title: str, plan: str, content: str, annotations: str) -> str:
    return chapter_payload_hash(title, plan, content, annotations)


# ----------------------------------------------------------------------
# chapter versions（已签收快照）
# ----------------------------------------------------------------------
def version_payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "chapter_id": row["chapter_id"],
        "number": int(row["number"]),
        "revision": int(row["revision"]),
        "title": row["title"],
        "plan": row["plan"],
        "content": row["content"],
        "annotations": row["annotations"],
        "content_hash": row["content_hash"],
        "extraction": row["extraction"],
        "extraction_confirmed": bool(row["extraction_confirmed"]),
        "world_revision": int(row["world_revision"]),
        "created_at": row["created_at"],
    }


def committed_version_rows(conn: sqlite3.Connection, project_id: str) -> list[sqlite3.Row]:
    """每个章节当前正式版本的快照（与草稿是否被编辑无关）。"""
    return list(
        conn.execute(
            "SELECT v.* FROM chapters c "
            "JOIN chapter_versions v ON v.chapter_id = c.id AND v.revision = c.committed_revision "
            "WHERE c.project_id = ? AND c.committed_revision IS NOT NULL "
            "ORDER BY c.number",
            (project_id,),
        ).fetchall()
    )


def committed_sources(conn: sqlite3.Connection, project_id: str, before: int | None = None, *, metadata_only=False):
    """返回有效签收前缀与待复核尾部；before 为不含当前章的时点上界。"""
    # 索引只核对版本/哈希，不为每次作者检索重新装入整部长篇正文。
    fields = 'v.chapter_id,v.number,v.title,v.content_hash' if metadata_only else 'v.*'
    rows = conn.execute(
        f'SELECT {fields},c.needs_review,c.committed_revision FROM chapters c '
        'JOIN chapter_versions v ON v.chapter_id=c.id AND v.revision=c.committed_revision '
        'WHERE c.project_id=? AND (? IS NULL OR c.number<?) ORDER BY c.number',
        (project_id, before, before)).fetchall()
    valid, pending = [], []
    blocked = False
    for row in rows:
        # 即使断点章没有语义快照，后续正文与认知也不能越过它；未签收草稿不替换签收快照。
        blocked = blocked or bool(row['needs_review'])
        (pending if blocked else valid).append(row)
    return valid, pending


def get_version_row(
    conn: sqlite3.Connection, chapter_id: str, revision: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM chapter_versions WHERE chapter_id = ? AND revision = ?",
        (chapter_id, revision),
    ).fetchone()


def insert_version(conn: sqlite3.Connection, version: dict) -> None:
    conn.execute(
        "INSERT INTO chapter_versions(id, project_id, chapter_id, number, revision, title, plan, "
        "content, annotations, content_hash, extraction, extraction_confirmed, world_revision, "
        "check_id, commit_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            version["id"],
            version["project_id"],
            version["chapter_id"],
            version["number"],
            version["revision"],
            version["title"],
            version["plan"],
            version["content"],
            version["annotations"],
            version["content_hash"],
            version["extraction"],
            1 if version.get("extraction_confirmed") else 0,
            version["world_revision"],
            version.get("check_id"),
            version.get("commit_id"),
            version["created_at"],
        ),
    )


# ----------------------------------------------------------------------
# checks
# ----------------------------------------------------------------------
def check_payload(row: sqlite3.Row) -> dict:
    coverage = _loads(row["coverage"], {})
    issues = _loads(row["issues"], [])
    return {
        "id": row["id"],
        "chapter_id": row["chapter_id"],
        "revision": int(row["revision"]),
        "content_hash": row["content_hash"],
        "world_revision": int(row["world_revision"]),
        "verdict": row["verdict"],
        "coverage": coverage if isinstance(coverage, dict) else {},
        "issues": issues if isinstance(issues, list) else [],
        "created_at": row["created_at"],
        "extraction": row["extraction"],
    }


def get_check_row(conn: sqlite3.Connection, check_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM chapter_checks WHERE id = ?", (check_id,)).fetchone()


def latest_check_for_revision(
    conn: sqlite3.Connection, chapter_id: str, revision: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM chapter_checks WHERE chapter_id = ? AND revision = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (chapter_id, revision),
    ).fetchone()


def latest_check_any_revision(
    conn: sqlite3.Connection, chapter_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM chapter_checks WHERE chapter_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (chapter_id,),
    ).fetchone()


def insert_check(conn: sqlite3.Connection, check: dict) -> None:
    conn.execute(
        "INSERT INTO chapter_checks(id, project_id, chapter_id, revision, content_hash, "
        "world_revision, verdict, coverage, issues, extraction, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            check["id"],
            check["project_id"],
            check["chapter_id"],
            check["revision"],
            check["content_hash"],
            check["world_revision"],
            check["verdict"],
            json.dumps(check["coverage"], ensure_ascii=False),
            json.dumps(check["issues"], ensure_ascii=False),
            check["extraction"],
            check["created_at"],
        ),
    )


# ----------------------------------------------------------------------
# commits
# ----------------------------------------------------------------------
def get_commit_by_key(
    conn: sqlite3.Connection, project_id: str, idempotency_key: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM commits WHERE project_id = ? AND idempotency_key = ?",
        (project_id, idempotency_key),
    ).fetchone()


def insert_commit(conn: sqlite3.Connection, commit: dict) -> None:
    conn.execute(
        "INSERT INTO commits(id, project_id, chapter_id, chapter_number, revision, content_hash, "
        "check_id, world_revision, affected_chapters, idempotency_key, request_hash, "
        "acknowledge_insufficient, acknowledgement_reason, response, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            commit["id"],
            commit["project_id"],
            commit["chapter_id"],
            commit["chapter_number"],
            commit["revision"],
            commit["content_hash"],
            commit.get("check_id"),
            commit["world_revision"],
            json.dumps(commit["affected_chapters"], ensure_ascii=False),
            commit["idempotency_key"],
            commit["request_hash"],
            1 if commit.get("acknowledge_insufficient") else 0,
            commit.get("acknowledgement_reason") or "",
            json.dumps(commit["response"], ensure_ascii=False),
            commit["created_at"],
        ),
    )


# ----------------------------------------------------------------------
# candidates
# ----------------------------------------------------------------------
def candidate_payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "chapter_id": row["chapter_id"],
        "base_revision": int(row["base_revision"]),
        "world_revision": int(row["world_revision"]),
        "task": row["task"],
        "instruction": row["instruction"],
        "content": row["content"],
        "mode": row["mode"],
        "model": row["model"],
        "context_summary": row["context_summary"],
        "status": row["status"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
    }


def get_candidate_row(
    conn: sqlite3.Connection, project_id: str, chapter_id: str, candidate_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM candidates WHERE id = ? AND project_id = ? AND chapter_id = ?",
        (candidate_id, project_id, chapter_id),
    ).fetchone()


def list_candidate_rows(
    conn: sqlite3.Connection, project_id: str, chapter_id: str, status: str | None = None
) -> list[sqlite3.Row]:
    if status:
        return list(
            conn.execute(
                "SELECT * FROM candidates WHERE project_id = ? AND chapter_id = ? AND status = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (project_id, chapter_id, status),
            ).fetchall()
        )
    return list(
        conn.execute(
            "SELECT * FROM candidates WHERE project_id = ? AND chapter_id = ? "
            "ORDER BY created_at DESC, rowid DESC",
            (project_id, chapter_id),
        ).fetchall()
    )


def insert_candidate(conn: sqlite3.Connection, candidate: dict) -> None:
    conn.execute(
        "INSERT INTO candidates(id, project_id, chapter_id, base_revision, world_revision, task, "
        "instruction, content, mode, model, context_summary, status, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            candidate["id"],
            candidate["project_id"],
            candidate["chapter_id"],
            candidate["base_revision"],
            candidate["world_revision"],
            candidate["task"],
            candidate["instruction"],
            candidate["content"],
            candidate["mode"],
            candidate["model"],
            candidate["context_summary"],
            candidate["status"],
            candidate["created_at"],
        ),
    )


# ----------------------------------------------------------------------
# ai settings
# ----------------------------------------------------------------------
def get_settings_row(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM ai_settings WHERE id = 1").fetchone()
    if row is None:  # pragma: no cover - schema 初始化保证存在
        raise RuntimeError("ai_settings 未初始化")
    from .credentials import reveal_key

    return {**dict(row), "api_key": reveal_key(row["api_key"])}


def update_settings_row(conn: sqlite3.Connection, fields: dict) -> None:
    allowed = ("base_url", "model", "api_key", "mode", "updated_at")
    parts: list[str] = []
    values: list[Any] = []
    for key in allowed:
        if key in fields:
            parts.append(f"{key} = ?")
            if key == "api_key":
                from .credentials import protect_key

                values.append(protect_key(fields[key]))
            else:
                values.append(fields[key])
    if not parts:
        return
    values.append(1)
    conn.execute(f"UPDATE ai_settings SET {', '.join(parts)} WHERE id = ?", values)

"""宿主 SQLite 数据库：连接、事务与 schema。

宿主库是"正式正文 + 草稿 + 检查历史 + 签收账本"的唯一权威来源；
记忆库文件只是由已签收章节 + 确认标注生成的派生产物，指针保存在
``projects.memory_path``。两者通过"先发布新记忆文件、再在宿主事务里
切换指针"的协议保证可见性，见 ``service.commit``。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = "3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id                   TEXT PRIMARY KEY,
    title                TEXT NOT NULL,
    genre                TEXT NOT NULL DEFAULT '',
    premise              TEXT NOT NULL DEFAULT '',
    world                TEXT NOT NULL DEFAULT '',
    outline              TEXT NOT NULL DEFAULT '',
    characters           TEXT NOT NULL DEFAULT '[]',
    world_revision       INTEGER NOT NULL DEFAULT 0,
    memory_path          TEXT,
    memory_world_revision INTEGER,
    demo                 INTEGER NOT NULL DEFAULT 0,
    deleted_at           TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapters (
    id                   TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    number               INTEGER NOT NULL,
    title                TEXT NOT NULL DEFAULT '',
    plan                 TEXT NOT NULL DEFAULT '',
    content              TEXT NOT NULL DEFAULT '',
    annotations          TEXT NOT NULL DEFAULT '',
    revision             INTEGER NOT NULL DEFAULT 0,
    draft_hash           TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'draft',
    committed_revision   INTEGER,
    committed_hash       TEXT,
    extraction           TEXT NOT NULL DEFAULT 'partial',
    extraction_confirmed INTEGER NOT NULL DEFAULT 0,
    needs_review         INTEGER NOT NULL DEFAULT 0,
    committed_at         TEXT,
    updated_at           TEXT NOT NULL,
    UNIQUE (project_id, number)
);

CREATE TABLE IF NOT EXISTS chapter_versions (
    id                   TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL,
    chapter_id           TEXT NOT NULL,
    number               INTEGER NOT NULL,
    revision             INTEGER NOT NULL,
    title                TEXT NOT NULL,
    plan                 TEXT NOT NULL,
    content              TEXT NOT NULL,
    annotations          TEXT NOT NULL,
    content_hash         TEXT NOT NULL,
    extraction           TEXT NOT NULL,
    extraction_confirmed INTEGER NOT NULL DEFAULT 0,
    world_revision       INTEGER NOT NULL,
    check_id             TEXT,
    commit_id            TEXT,
    created_at           TEXT NOT NULL,
    UNIQUE (chapter_id, revision)
);

CREATE TABLE IF NOT EXISTS chapter_checks (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL,
    chapter_id    TEXT NOT NULL,
    revision      INTEGER NOT NULL,
    content_hash  TEXT NOT NULL,
    world_revision INTEGER NOT NULL,
    verdict       TEXT NOT NULL,
    coverage      TEXT NOT NULL DEFAULT '{}',
    issues        TEXT NOT NULL DEFAULT '[]',
    extraction    TEXT NOT NULL DEFAULT 'partial',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_checks_chapter ON chapter_checks(chapter_id, revision, created_at);

CREATE TABLE IF NOT EXISTS commits (
    id                       TEXT PRIMARY KEY,
    project_id               TEXT NOT NULL,
    chapter_id               TEXT NOT NULL,
    chapter_number           INTEGER NOT NULL,
    revision                 INTEGER NOT NULL,
    content_hash             TEXT NOT NULL,
    check_id                 TEXT,
    world_revision           INTEGER NOT NULL,
    affected_chapters        TEXT NOT NULL DEFAULT '[]',
    idempotency_key          TEXT NOT NULL,
    request_hash             TEXT NOT NULL,
    acknowledge_insufficient INTEGER NOT NULL DEFAULT 0,
    acknowledgement_reason   TEXT NOT NULL DEFAULT '',
    response                 TEXT NOT NULL,
    created_at               TEXT NOT NULL,
    UNIQUE (project_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS candidates (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL,
    chapter_id      TEXT NOT NULL,
    base_revision   INTEGER NOT NULL,
    world_revision  INTEGER NOT NULL,
    task            TEXT NOT NULL,
    instruction     TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL,
    mode            TEXT NOT NULL,
    model           TEXT NOT NULL DEFAULT '',
    context_summary TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL,
    decided_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_candidates_chapter ON candidates(chapter_id, created_at);

CREATE TABLE IF NOT EXISTS candidate_traces (
    candidate_id       TEXT PRIMARY KEY REFERENCES candidates(id) ON DELETE CASCADE,
    parent_candidate_id TEXT,
    input_content      TEXT NOT NULL,
    original_content   TEXT NOT NULL,
    request_prompt     TEXT NOT NULL,
    system_prompt      TEXT NOT NULL,
    elapsed_seconds    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_settings (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    base_url   TEXT NOT NULL DEFAULT '',
    model      TEXT NOT NULL DEFAULT '',
    api_key    TEXT NOT NULL DEFAULT '',
    mode       TEXT NOT NULL DEFAULT 'unconfigured',
    updated_at TEXT NOT NULL
);
"""


class Database:
    """单连接 + 可重入锁；本地单用户场景，写事务串行化即可。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self.conn = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None, timeout=15
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.execute("PRAGMA busy_timeout=15000")
        self.conn.executescript(SCHEMA)
        if "deleted_at" not in {row["name"] for row in self.conn.execute("PRAGMA table_info(projects)")}:
            self.conn.execute("ALTER TABLE projects ADD COLUMN deleted_at TEXT")
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value "
            "WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)",
            (SCHEMA_VERSION,),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO ai_settings(id, base_url, model, api_key, mode, updated_at) "
            "VALUES(1, '', '', '', 'unconfigured', datetime('now'))"
        )

    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self.conn.close()
                self._closed = True

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise RuntimeError("database is closed")
            yield self.conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise RuntimeError("database is closed")
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    # ------------------------------------------------------------------
    def checkpoint(self) -> None:
        """把 WAL 内容刷回主文件，便于安全复制记忆库文件。"""
        with self._lock:
            self.conn.execute("PRAGMA wal_checkpoint(FULL)")

    def meta_get(self, key: str) -> str | None:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

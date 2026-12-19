"""v0.2 的 additive SQLite schema。

旧表（projects/chapters/chapter_versions/chapter_checks/commits/candidates/
candidate_traces/ai_settings/meta）一行不改。这里只创建新表，并把
``meta.v2_schema_version`` 写为当前 SCHEMA_VERSION，便于以后迁移。
"""

from __future__ import annotations

from ..db import Database

SCHEMA_VERSION = "18"

SCHEMA = """
CREATE TABLE IF NOT EXISTS v2_providers (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    base_url    TEXT NOT NULL DEFAULT '',
    api_key     TEXT NOT NULL DEFAULT '',
    protocol    TEXT NOT NULL DEFAULT 'openai-chat',
    mode        TEXT NOT NULL DEFAULT 'remote',
    timeout     REAL NOT NULL DEFAULT 300,
    temperature REAL NOT NULL DEFAULT 0.8,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS v2_routes (
    node_id     TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS v2_provider_models (
    provider_id TEXT PRIMARY KEY,
    models      TEXT NOT NULL DEFAULT '[]',
    fetched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS v2_workflows (
    chapter_id  TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    revision    INTEGER NOT NULL DEFAULT 0,
    graph       TEXT NOT NULL,
    settings    TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS v2_artifacts (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    chapter_id  TEXT NOT NULL,
    node_id     TEXT NOT NULL,
    content     TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    parent_ids  TEXT NOT NULL DEFAULT '[]',
    stale       INTEGER NOT NULL DEFAULT 0,
    mode        TEXT NOT NULL DEFAULT 'remote',
    model       TEXT NOT NULL DEFAULT '',
    run_id      TEXT,
    review      TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE (chapter_id, node_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_v2_artifacts_chapter
    ON v2_artifacts(chapter_id, node_id, revision);

CREATE TABLE IF NOT EXISTS v2_runs (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL,
    chapter_id       TEXT NOT NULL,
    node_id          TEXT NOT NULL,
    sequence         INTEGER NOT NULL DEFAULT 0,
    instruction      TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL,
    current_node     TEXT,
    error            TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    calls            TEXT NOT NULL DEFAULT '[]',
    baseline         TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_runs_chapter
    ON v2_runs(chapter_id, created_at);

CREATE TABLE IF NOT EXISTS v2_decisions (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    chapter_id  TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    choice      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    issue_index INTEGER,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_decisions_artifact
    ON v2_decisions(artifact_id, created_at);

CREATE TABLE IF NOT EXISTS v2_logs (
    id                 TEXT PRIMARY KEY,
    project_id         TEXT,
    chapter_id         TEXT,
    run_id             TEXT,
    node_id            TEXT,
    provider_name      TEXT NOT NULL DEFAULT '',
    model              TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    elapsed_seconds    REAL,
    system_prompt      TEXT NOT NULL DEFAULT '',
    prompt             TEXT NOT NULL DEFAULT '',
    output             TEXT NOT NULL DEFAULT '',
    error              TEXT NOT NULL DEFAULT '',
    input_artifact_ids TEXT NOT NULL DEFAULT '[]',
    artifact_id        TEXT,
    usage              TEXT
);
CREATE INDEX IF NOT EXISTS idx_v2_logs_created
    ON v2_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_v2_logs_filters
    ON v2_logs(project_id, chapter_id, run_id, node_id, status, created_at DESC);

-- 风格/声线样本：独立于六稿的不可变候选；选择只写 workflow.settings。
CREATE TABLE IF NOT EXISTS v2_samples (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    chapter_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    content     TEXT NOT NULL,
    character   TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'manual',
    mode        TEXT NOT NULL DEFAULT 'manual',
    model       TEXT NOT NULL DEFAULT '',
    run_id      TEXT,
    selected    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_samples_chapter
    ON v2_samples(chapter_id, kind, created_at);

CREATE TABLE IF NOT EXISTS v2_sample_runs (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    chapter_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 1,
    instruction TEXT NOT NULL DEFAULT '',
    character   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,
    error       TEXT NOT NULL DEFAULT '',
    calls       INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_sample_runs_chapter
    ON v2_sample_runs(chapter_id, created_at);

CREATE TABLE IF NOT EXISTS v2_steward_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    chapter_id TEXT,
    kind TEXT NOT NULL,
    instruction TEXT NOT NULL DEFAULT '',
    baseline TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_steward_project ON v2_steward_jobs(project_id, created_at);

-- 作者确认的语义记忆快照；保留旧版本，且不伪装成旧规则库的检查结果。
CREATE TABLE IF NOT EXISTS v2_memory_baselines (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    chapter_id TEXT,
    chapter_number INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    entries TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v2_memory_project ON v2_memory_baselines(project_id, active, chapter_number);

-- v0.3 创作资料独立版本化；候选、批准和已发生正文不混存。
CREATE TABLE IF NOT EXISTS v3_creation_jobs (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
 scope_key TEXT NOT NULL, parent_id TEXT, target_key TEXT NOT NULL DEFAULT '',
 expected_head TEXT NOT NULL DEFAULT '', instruction TEXT NOT NULL DEFAULT '',
 context_hash TEXT NOT NULL, project_hash TEXT NOT NULL, dependencies TEXT NOT NULL,
 status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '{}',
 cancel_requested INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_v3_creation_jobs ON v3_creation_jobs(project_id, created_at);
CREATE TABLE IF NOT EXISTS v3_creation_revisions (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL, scope_key TEXT NOT NULL,
 parent_id TEXT, target_key TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL,
 content TEXT NOT NULL, dependencies TEXT NOT NULL, project_hash TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'proposed', reason TEXT NOT NULL DEFAULT '',
 base_head TEXT NOT NULL DEFAULT '', decision_data TEXT NOT NULL DEFAULT '{}',
 job_id TEXT NOT NULL UNIQUE, mode TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(project_id,scope_key,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_v3_creation_approved ON v3_creation_revisions(project_id,scope_key) WHERE status='approved';
CREATE TABLE IF NOT EXISTS v3_creation_links (
 chapter_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, revision_id TEXT NOT NULL,
 plan_key TEXT NOT NULL, plan_hash TEXT NOT NULL,
 UNIQUE(revision_id,plan_key)
);
CREATE TABLE IF NOT EXISTS v3_character_progress (
 version TEXT PRIMARY KEY, project_id TEXT NOT NULL, before_chapter INTEGER NOT NULL, content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v3_progress_lookup (
 project_id TEXT NOT NULL, before_chapter INTEGER NOT NULL, contract TEXT NOT NULL, version TEXT NOT NULL,
 PRIMARY KEY(project_id,before_chapter,contract)
);
-- Bot 持有作品级派工租约；具体稿件和确认仍由原专业服务保存。
CREATE TABLE IF NOT EXISTS v3_bot_tasks (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, chapter_id TEXT NOT NULL DEFAULT '',
 instruction TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
 phase TEXT NOT NULL DEFAULT 'planning', reply TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
 steps TEXT NOT NULL DEFAULT '[]', baseline TEXT NOT NULL DEFAULT '',
 max_calls INTEGER NOT NULL, used_calls INTEGER NOT NULL DEFAULT 0, max_steps INTEGER NOT NULL DEFAULT 3,
 child_type TEXT NOT NULL DEFAULT '', child_id TEXT NOT NULL DEFAULT '',
 cancel_requested INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_v3_bot_active
 ON v3_bot_tasks(project_id) WHERE status='running';
CREATE INDEX IF NOT EXISTS idx_v3_bot_history ON v3_bot_tasks(project_id,created_at);
"""


def _ensure_column(conn, table: str, column: str, ddl: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def ensure_schema(db: Database) -> None:
    """幂等创建 v2 表、补列并写版本标记。

    历史建表/补列沿用既有幂等引导。``executescript`` 会隐式提交，因此
    schema15/16 增量在其后独立事务内逐条执行 DDL，与映射和版本标记一起回滚。
    """

    with db.read() as conn:
        conn.executescript(SCHEMA)
        from .agent_memory import DDL as AGENT_MEMORY_DDL
        conn.executescript(AGENT_MEMORY_DDL)
        from .attribution import DDL as ATTRIBUTION_DDL
        conn.executescript(ATTRIBUTION_DDL)
        from .long_memory import DDL as LONG_MEMORY_DDL
        conn.executescript(LONG_MEMORY_DDL)
        # v2 schema 1 -> 2 的 additive 列（旧库升级时不丢数据）。
        _ensure_column(conn, "v2_workflows", "input_fingerprint", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "v2_runs", "baseline", "TEXT NOT NULL DEFAULT ''")
        # 追加可观察数据，旧日志无推理内容保持空值，不回填模型未返回的过程。
        _ensure_column(conn, "v2_logs", "reasoning", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "v2_logs", "observation", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "v3_creation_revisions", "base_head", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "v3_creation_revisions", "decision_data", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(
            conn, "v2_sample_runs", "cancel_requested", "INTEGER NOT NULL DEFAULT 0"
        )
        _ensure_column(conn, "v2_decisions", "issue_index", "INTEGER")
        _ensure_column(
            conn, "v2_sample_runs", "character", "TEXT NOT NULL DEFAULT ''"
        )
    # 15/16 的 DDL、旧条目映射与版本标记必须同进同退；禁止 executescript 隐式提交。
    with db.tx() as conn:
        current = conn.execute("SELECT value FROM meta WHERE key='v2_schema_version'").fetchone()
        if current is None or int(current[0]) < 15:
            from .memory_v2 import migrate_schema15
            migrate_schema15(conn)
            conn.execute(
                "INSERT INTO meta(key,value) VALUES('v2_schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("15",),
            )
        current = conn.execute("SELECT value FROM meta WHERE key='v2_schema_version'").fetchone()
        if current is None or int(current[0]) < 16:
            from .extract_v2 import migrate_schema16
            migrate_schema16(conn)
            conn.execute("INSERT INTO meta(key,value) VALUES('v2_schema_version','16') "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        # 派生索引只附着到实际存在的正式记录表，兼容从旧版分步恢复的库。
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v4_memory_records'").fetchone():
            from .structured_memory import install_indexes
            install_indexes(conn)
        current = conn.execute("SELECT value FROM meta WHERE key='v2_schema_version'").fetchone()
        if int(current[0]) < 17:
            from .navigation import migrate
            migrate(conn)
            conn.execute("UPDATE meta SET value='17' WHERE key='v2_schema_version'")
        if int(current[0]) < 18:
            from .scene_memory import migrate_schema18
            migrate_schema18(conn)
            conn.execute("UPDATE meta SET value='18' WHERE key='v2_schema_version'")
        elif int(current[0]) == 18:
            # 已部署前半片的 18 没有后续对象；同一事务按结构幂等补装。
            from .perception import install
            install(conn)
        from . import plot_store
        plot_store.install(conn)

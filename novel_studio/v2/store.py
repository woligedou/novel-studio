"""v0.2 表读写与 payload 组装。

所有函数都接收一个已经打开的 sqlite3.Connection；事务边界由调用方掌握。
运行日志在写入前由上层做密钥脱敏，这里只负责持久化与读取过滤。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..util import new_id, utc_now, sha256_text
from . import graph

LOG_STATUSES = {
    "running",
    "completed",
    "failed",
    "paused",
    "cancelled",
}
RUN_STATUSES = LOG_STATUSES


def loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# ----------------------------------------------------------------------
# providers / routes
# ----------------------------------------------------------------------
def provider_payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "protocol": row["protocol"],
        "mode": row["mode"],
        "has_api_key": bool(row["api_key"]),
        "timeout": float(row["timeout"]),
        "temperature": float(row["temperature"]),
    }


def provider_row(conn: sqlite3.Connection, provider_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM v2_providers WHERE id = ?", (provider_id,)).fetchone()


def route_payload(row: sqlite3.Row) -> dict:
    return {"provider_id": row["provider_id"], "model": row["model"]}


def routes_payload(conn: sqlite3.Connection) -> dict[str, dict]:
    rows = conn.execute("SELECT * FROM v2_routes ORDER BY node_id").fetchall()
    return {row["node_id"]: route_payload(row) for row in rows}


def route_row(conn: sqlite3.Connection, node_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM v2_routes WHERE node_id = ?", (node_id,)).fetchone()


# ----------------------------------------------------------------------
# workflow / job ownership
# ----------------------------------------------------------------------
def chapter_row(conn: sqlite3.Connection, project_id: str, chapter_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM chapters WHERE id = ? AND project_id = ?", (chapter_id, project_id)
    ).fetchone()


def project_row(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,)).fetchone()


def workflow_row(conn: sqlite3.Connection, chapter_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM v2_workflows WHERE chapter_id = ?", (chapter_id,)
    ).fetchone()


def ensure_workflow(
    conn: sqlite3.Connection, project_id: str, chapter_id: str
) -> sqlite3.Row:
    from ..errors import not_found

    project = project_row(conn, project_id)
    if project is None:
        raise not_found("PROJECT_NOT_FOUND", "作品不存在。")
    chapter = chapter_row(conn, project_id, chapter_id)
    if chapter is None:
        raise not_found("CHAPTER_NOT_FOUND", "章节不存在或不属于该作品。")
    row = workflow_row(conn, chapter_id)
    if row is not None:
        return row
    from . import workflows as workflows_mod

    now = utc_now()
    fingerprint = workflows_mod.input_fingerprint(conn, project_id, chapter_id)
    conn.execute(
        "INSERT INTO v2_workflows(chapter_id, project_id, revision, graph, settings, "
        "input_fingerprint, created_at, updated_at) VALUES(?, ?, 0, ?, ?, ?, ?, ?)",
        (
            chapter_id,
            project_id,
            dumps(graph.default_graph()),
            dumps(graph.default_settings()),
            fingerprint,
            now,
            now,
        ),
    )
    return workflow_row(conn, chapter_id)  # type: ignore[return-value]


# ----------------------------------------------------------------------
# artifacts
# ----------------------------------------------------------------------
def artifact_payload(row: sqlite3.Row) -> dict:
    review = loads(row["review"], {}) if row["review"] else None
    if row["node_id"] in {"actor", "judge"} and review and review.get("valid"):
        from . import prompts

        # Normalize legacy severity for both the UI and gate without rewriting history.
        review = {**review, **prompts.parse_review(row["node_id"], row["content"])}
    return {
        "id": row["id"],
        "node_id": row["node_id"],
        "content": row["content"],
        "revision": int(row["revision"]),
        "created_at": row["created_at"],
        "parent_ids": loads(row["parent_ids"], []),
        "stale": bool(row["stale"]),
        "mode": row["mode"],
        "model": row["model"],
        "run_id": row["run_id"],
        "review": review if review else None,
    }


def artifact_row(conn: sqlite3.Connection, artifact_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM v2_artifacts WHERE id = ?", (artifact_id,)).fetchone()


def artifacts_for(conn: sqlite3.Connection, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_artifacts WHERE chapter_id = ? ORDER BY created_at, rowid",
        (chapter_id,),
    ).fetchall()
    return [artifact_payload(row) for row in rows]


def latest_artifact(
    conn: sqlite3.Connection, chapter_id: str, node_id: str
) -> dict | None:
    row = conn.execute(
        "SELECT * FROM v2_artifacts WHERE chapter_id = ? AND node_id = ? "
        "ORDER BY revision DESC LIMIT 1",
        (chapter_id, node_id),
    ).fetchone()
    return artifact_payload(row) if row else None


def latest_artifacts_for(conn: sqlite3.Connection, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT a.* FROM v2_artifacts a WHERE a.chapter_id = ? AND a.revision = ("
        "SELECT MAX(b.revision) FROM v2_artifacts b WHERE b.chapter_id = a.chapter_id AND b.node_id = a.node_id)",
        (chapter_id,),
    ).fetchall()
    return [artifact_payload(row) for row in rows]


def input_handoff(graph_value: dict, node_id: str, artifacts: list[dict]) -> dict:
    """The next run's inputs, independent of an output artifact's historical parents."""
    # 画布和引擎共用此选择规则：下游尚无输出时也必须能拿到上游输入。
    # 最高 revision 若过期或为空，就报告未就绪；不能悄悄退回更早的“有效稿”。
    latest: dict[str, dict] = {}
    for artifact in artifacts:
        previous = latest.get(artifact["node_id"])
        if previous is None or artifact["revision"] > previous["revision"]:
            latest[artifact["node_id"]] = artifact
    sources = graph.ancestor_nodes(graph_value, node_id)
    inputs = [latest[source] for source in sources if source in latest]
    missing = [source for source in sources if source not in latest]
    stale = [item["node_id"] for item in inputs if item["stale"]]
    empty = [item["node_id"] for item in inputs if not item["content"].strip()]
    return {
        "source_nodes": sources,
        "artifact_ids": [item["id"] for item in inputs],
        "missing_nodes": missing,
        "stale_nodes": stale,
        "empty_nodes": empty,
        "ready": not (missing or stale or empty),
    }


def next_artifact_revision(conn: sqlite3.Connection, chapter_id: str, node_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) AS value FROM v2_artifacts "
        "WHERE chapter_id = ? AND node_id = ?",
        (chapter_id, node_id),
    ).fetchone()
    return int(row["value"]) + 1


def insert_artifact(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    chapter_id: str,
    node_id: str,
    content: str,
    revision: int,
    parent_ids: list[str],
    stale: bool,
    mode: str,
    model: str,
    run_id: str | None,
    review: dict | None,
) -> dict:
    artifact_id = new_id("art")
    created_at = utc_now()
    conn.execute(
        "INSERT INTO v2_artifacts(id, project_id, chapter_id, node_id, content, revision, "
        "parent_ids, stale, mode, model, run_id, review, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            artifact_id,
            project_id,
            chapter_id,
            node_id,
            content,
            revision,
            dumps(parent_ids),
            1 if stale else 0,
            mode,
            model,
            run_id,
            dumps(review) if review is not None else None,
            created_at,
        ),
    )
    row = artifact_row(conn, artifact_id)
    return artifact_payload(row)  # type: ignore[arg-type]


def mark_downstream_stale(conn: sqlite3.Connection, chapter_id: str, graph_value: dict, node_id: str) -> None:
    targets = graph.downstream_nodes(graph_value, node_id)
    if not targets:
        return
    placeholders = ",".join("?" for _ in targets)
    conn.execute(
        f"UPDATE v2_artifacts SET stale = 1 WHERE chapter_id = ? AND node_id IN ({placeholders})",
        [chapter_id, *targets],
    )


def mark_all_stale(conn: sqlite3.Connection, chapter_id: str) -> None:
    conn.execute("UPDATE v2_artifacts SET stale = 1 WHERE chapter_id = ?", (chapter_id,))


# ----------------------------------------------------------------------
# runs
# ----------------------------------------------------------------------
def run_payload(row: sqlite3.Row) -> dict:
    from .context_budget import usage_summary
    return {
        "id": row["id"],
        "node_id": row["node_id"],
        "status": row["status"],
        "current_node": row["current_node"],
        "error": row["error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        # 合同要求 Run.calls 是“已调用次数”（数字）；完整明细放在 call_details，
        # 前端/诊断可选用，不改变 calls 的公开类型。
        "calls": len(loads(row["calls"], [])),
        "call_details": loads(row["calls"], []),
        "usage_summary": usage_summary(loads(row["calls"], [])),
        "sequence": bool(row["sequence"]),
        "instruction": row["instruction"],
        "cancel_requested": bool(row["cancel_requested"]),
    }


def run_row(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM v2_runs WHERE id = ?", (run_id,)).fetchone()


def runs_for(conn: sqlite3.Connection, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_runs WHERE chapter_id = ? ORDER BY created_at, rowid",
        (chapter_id,),
    ).fetchall()
    return [run_payload(row) for row in rows]


# ----------------------------------------------------------------------
# decisions
# ----------------------------------------------------------------------
def decision_payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "artifact_id": row["artifact_id"],
        "choice": row["choice"],
        "reason": row["reason"],
        "issue_index": row["issue_index"] if "issue_index" in row.keys() else None,
        "created_at": row["created_at"],
    }


def decisions_for(conn: sqlite3.Connection, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_decisions WHERE chapter_id = ? ORDER BY created_at, rowid",
        (chapter_id,),
    ).fetchall()
    return [decision_payload(row) for row in rows]


def decisions_for_artifact(conn: sqlite3.Connection, artifact_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_decisions WHERE artifact_id = ? ORDER BY created_at, rowid",
        (artifact_id,),
    ).fetchall()
    return [decision_payload(row) for row in rows]


# ----------------------------------------------------------------------
# logs
# ----------------------------------------------------------------------
def log_payload(row: sqlite3.Row) -> dict:
    usage = loads(row["usage"], {}) if row["usage"] else None
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "chapter_id": row["chapter_id"],
        "run_id": row["run_id"],
        "node_id": row["node_id"],
        "provider_name": row["provider_name"],
        "model": row["model"],
        "status": row["status"],
        "created_at": row["created_at"],
        "elapsed_seconds": (
            float(row["elapsed_seconds"]) if row["elapsed_seconds"] is not None else None
        ),
        "system_prompt": row["system_prompt"],
        "prompt": row["prompt"],
        "output": row["output"],
        "error": row["error"],
        "input_artifact_ids": loads(row["input_artifact_ids"], []),
        "artifact_id": row["artifact_id"],
        "usage": usage,
        "reasoning": row["reasoning"],
        "observation": loads(row["observation"], {}),
    }


def insert_log(conn: sqlite3.Connection, **fields: Any) -> str:
    if conn.execute('SELECT COUNT(*) FROM v2_logs').fetchone()[0] >= 2000 and not conn.execute(
            "SELECT 1 FROM v2_logs WHERE status!='running' LIMIT 1").fetchone():
        # 不为腾空间删除活动调用；达到硬上限时拒绝新增日志，预建日志的调用尚未发起。
        from ..errors import ApiError
        raise ApiError('LOG_CAPACITY', '运行中日志已达2000条，请先结束活动任务。', status=409)
    log_id = new_id("log")
    conn.execute(
        "INSERT INTO v2_logs(id, project_id, chapter_id, run_id, node_id, provider_name, "
        "model, status, created_at, elapsed_seconds, system_prompt, prompt, output, error, "
        "input_artifact_ids, artifact_id, usage, reasoning, observation) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            log_id,
            fields.get("project_id"),
            fields.get("chapter_id"),
            fields.get("run_id"),
            fields.get("node_id"),
            fields.get("provider_name", ""),
            fields.get("model", ""),
            fields.get("status", "completed"),
            fields.get("created_at", utc_now()),
            fields.get("elapsed_seconds"),
            fields.get("system_prompt", ""),
            fields.get("prompt", ""),
            fields.get("output", ""),
            fields.get("error", ""),
            dumps(fields.get("input_artifact_ids", [])),
            fields.get("artifact_id"),
            dumps(fields["usage"]) if fields.get("usage") is not None else None,
            fields.get("reasoning", ""),
            dumps(fields.get("observation") or {}),
        ),
    )
    _prune_logs(conn, log_id)
    return log_id


def _prune_logs(conn: sqlite3.Connection, current_id: str) -> None:
    count = conn.execute('SELECT COUNT(*) FROM v2_logs').fetchone()[0]
    if count <= 2000:
        return
    expired = conn.execute("SELECT id,project_id,run_id,status,output FROM v2_logs "
        "WHERE status!='running' AND id!=? ORDER BY created_at,rowid LIMIT ?",
        (current_id, count - 2000)).fetchall()
    for log in expired:
        dependency = conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=? AND project_id=?',
                                  (log['id'], log['project_id'])).fetchone()
        if dependency:
            # 日志可裁剪，已发布笔记的来源凭证随依赖保留；不复制提示词、密钥或整份输出。
            evidence = loads(dependency['evidence'], {})
            evidence['archived_log'] = {k: log[k] for k in ('id', 'project_id', 'run_id', 'status')}
            evidence['archived_log']['output_hash'] = sha256_text(log['output'])
            conn.execute('UPDATE v3_agent_memory_dependencies SET evidence=? WHERE source_id=?',
                         (dumps(evidence), log['id']))
        conn.execute('DELETE FROM v2_logs WHERE id=?', (log['id'],))


def update_log(conn: sqlite3.Connection, log_id: str, **fields: Any) -> None:
    allowed = {"status", "provider_name", "model", "elapsed_seconds", "output", "reasoning", "error", "artifact_id", "usage", "observation"}
    values = {key: dumps(value) if key in {"usage", "observation"} and value is not None else value
              for key, value in fields.items() if key in allowed}
    if values:
        conn.execute("UPDATE v2_logs SET " + ", ".join(f"{key}=?" for key in values) + " WHERE id=?",
                     [*values.values(), log_id])
        if values.get('status') and values['status'] != 'running':
            # 不裁剪本次尚待绑定笔记的交付；运行中记录全部结束后恢复滚动上限。
            _prune_logs(conn, log_id)


def query_logs(
    conn: sqlite3.Connection,
    *,
    project_id: str | None = None,
    chapter_id: str | None = None,
    run_id: str | None = None,
    node_id: str | None = None,
    status: str | None = None,
    limit: int = 500,
    observation_only: bool = False,
) -> list[dict]:
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("project_id", project_id),
        ("chapter_id", chapter_id),
        ("run_id", run_id),
        ("node_id", node_id),
        ("status", status),
    ):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    columns = "*"
    if observation_only:
        # 高频窗口不读写完整提示词；普通日志与恢复接口仍保留原始请求。
        columns = ("id, project_id, chapter_id, run_id, node_id, provider_name, model, status, created_at, "
                   "elapsed_seconds, '' AS system_prompt, '' AS prompt, output, error, input_artifact_ids, "
                   "artifact_id, usage, reasoning, observation")
    rows = conn.execute(
        "SELECT " + columns + " FROM v2_logs" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        params,
    ).fetchall()
    return [log_payload(row) for row in rows]

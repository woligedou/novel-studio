"""业务服务层：作品/章节、检查、签收、导出、记忆视图、AI 设置与生成。

所有写操作都在宿主 SQLite 事务中完成；签收另外遵守"临时库重放 →
发布新记忆快照 → 宿主事务切换指针"的原子可见性协议（见 ``memory.py``）。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from . import ai, memory, repo, writing_layers
from .db import Database
from .errors import (
    ApiError,
    acknowledgement_required,
    ai_not_configured,
    check_blocking,
    idempotency_conflict,
    not_found,
    stale_check,
    stale_revision,
    validation,
)
from .util import (
    MAX_INSTRUCTION,
    MAX_IDEMPOTENCY_KEY,
    MAX_REASON,
    MAX_SHORT_TEXT,
    MAX_TEXT,
    MAX_TITLE,
    chapter_payload_hash,
    new_id,
    normalize_characters,
    request_hash,
    require_bool,
    require_id,
    require_int,
    require_text,
    utc_now,
)

VALID_VERDICTS = {"clean", "issues_found", "insufficient"}
VALID_SEVERITIES = {"error", "warn", "info"}
VALID_AI_MODES = {"unconfigured", "remote", "demo"}
VALID_TASKS = set(writing_layers.TASKS)


# ----------------------------------------------------------------------
# 检查结果归一化：记忆库的 issue 没有 evidence/payload 字段，
# 适配层把人类可读证据与结构化载荷补齐，前端无需了解内核形状。
# ----------------------------------------------------------------------
_EVIDENCE_KEYS = (
    "speaker_id",
    "holder_id",
    "assertion_id",
    "promise_id",
    "ref_kind",
    "ref_id",
    "props",
    "covered_props",
    "channel",
    "R",
    "deadline_chapter",
    "story_time",
)


def _evidence_for(extra: dict) -> str:
    parts: list[str] = []
    for key in _EVIDENCE_KEYS:
        if key not in extra or extra[key] in (None, "", [], {}):
            continue
        value = extra[key]
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        parts.append(f"{key}={value}")
    return "；".join(parts)[:500]


def normalize_issues(issues: Any, chapter_number: int) -> list[dict]:
    result: list[dict] = []
    for raw in issues or []:
        if not isinstance(raw, dict):
            continue
        severity = str(raw.get("severity") or "info").strip().lower()
        if severity not in VALID_SEVERITIES:
            severity = "warn" if severity in {"warning", "error_hint"} else "info"
        extra = {
            key: value
            for key, value in raw.items()
            if key not in {"code", "severity", "chapter_no", "message"}
        }
        payload = dict(extra)
        payload.setdefault("chapter_number", raw.get("chapter_no", chapter_number))
        result.append(
            {
                "code": str(raw.get("code") or "C?"),
                "severity": severity,
                "message": str(raw.get("message") or ""),
                "evidence": _evidence_for(extra),
                "payload": payload,
            }
        )
    return result


def _normalized_verdict(value: Any, issues: list[dict]) -> str:
    verdict = str(value or "").strip().lower()
    if verdict not in VALID_VERDICTS:
        verdict = "insufficient"
    if any(item["severity"] == "error" for item in issues):
        # error 与 insufficient 并存时仍以记忆库 verdict 为准（通常是 insufficient），
        # 签收拦截只看 issues 的 severity，不靠 verdict 猜测。
        return verdict
    return verdict


def _has_blocking(issues: list[dict]) -> bool:
    return any(item.get("severity") == "error" for item in issues)


def _settings_payload(row) -> dict:
    return {
        "base_url": row["base_url"],
        "model": row["model"],
        "has_api_key": bool(row["api_key"]),
        "mode": row["mode"],
    }


def _draft_version(chapter, project) -> dict:
    return {
        "chapter_id": chapter["id"],
        "number": int(chapter["number"]),
        "revision": int(chapter["revision"]),
        "title": chapter["title"],
        "plan": chapter["plan"],
        "content": chapter["content"],
        "annotations": chapter["annotations"],
        "content_hash": chapter["draft_hash"],
        "extraction": chapter["extraction"],
        "extraction_confirmed": bool(chapter["extraction_confirmed"]),
        "world_revision": int(project["world_revision"]),
    }


class Service:
    def __init__(self, data_dir: Path, *, ai_timeout: float = ai.DEFAULT_GENERATION_TIMEOUT) -> None:
        self.data_dir = Path(data_dir)
        self.db = Database(self.data_dir / "novel_studio.db")
        self.ai_timeout = float(ai_timeout)
        self._commit_lock = threading.Lock()
        from .v2.service import V2Service

        self.v2 = V2Service(self)

    def close(self) -> None:
        v2 = getattr(self, "v2", None)
        if v2 is not None:
            v2.close()
        self.db.close()

    # ==================================================================
    # 作品
    # ==================================================================
    def _project(self, conn, project_id: str):
        row = repo.get_project_row(conn, project_id)
        if row is None:
            raise not_found("PROJECT_NOT_FOUND", f"作品不存在：{project_id}")
        return row

    def bootstrap(self) -> dict:
        with self.db.read() as conn:
            rows = repo.list_project_rows(conn)
            settings = _settings_payload(repo.get_settings_row(conn))
        projects = [repo.project_payload(row) for row in rows]
        active = self.db.meta_get("active_project_id")
        if active is None or all(item["id"] != active for item in projects):
            active = projects[0]["id"] if projects else None
        return {"projects": projects, "active_project_id": active, "ai": settings}

    def list_projects(self) -> dict:
        with self.db.read() as conn:
            rows = repo.list_project_rows(conn)
        return {"projects": [repo.project_payload(row) for row in rows]}

    def create_project(self, payload: dict) -> dict:
        title = require_text(payload.get("title"), "title", max_length=MAX_TITLE, allow_empty=False).strip()
        genre = require_text(payload.get("genre"), "genre", max_length=120, allow_none=True)
        premise = require_text(payload.get("premise"), "premise", max_length=MAX_SHORT_TEXT, allow_none=True)
        world = require_text(payload.get("world"), "world", max_length=MAX_TEXT, allow_none=True)
        outline = require_text(payload.get("outline"), "outline", max_length=MAX_TEXT, allow_none=True)
        characters = normalize_characters(payload.get("characters"))
        now = utc_now()
        project_id = new_id("proj")
        with self.db.tx() as conn:
            repo.insert_project(
                conn,
                {
                    "id": project_id,
                    "title": title,
                    "genre": genre,
                    "premise": premise,
                    "world": world,
                    "outline": outline,
                    "characters": characters,
                    "world_revision": 0,
                    "memory_path": None,
                    "memory_world_revision": None,
                    "demo": False,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('active_project_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (project_id,),
            )
        with self.db.read() as conn:
            return repo.project_payload(self._project(conn, project_id))

    def get_project(self, project_id: str) -> dict:
        with self.db.read() as conn:
            project = self._project(conn, project_id)
            chapters = repo.list_chapter_rows(conn, project_id)
            from .v2 import plot_store
            mode = plot_store.enabled(conn, project_id)
        return {
            "project": repo.project_payload(project) | ({"plot_enabled": True} if mode else {}),
            "chapters": [repo.chapter_payload(row) for row in chapters],
        }

    def update_project(self, project_id: str, payload: dict) -> dict:
        if "planning_job_id" in payload:
            from .v2 import store
            from .v2.agent_memory import source_valid
            from .v2.creation_context import project_hash
            with self.db.tx() as conn:
                current = repo.project_payload(self._project(conn, project_id))
                job = conn.execute("SELECT * FROM v2_steward_jobs WHERE project_id=? AND id=? "
                                   "AND kind='planning' AND status='completed'", (project_id, payload["planning_job_id"])).fetchone()
                result = store.loads(job["result"], {}) if job else {}
                if not result.get("base_hash") or "character_changes" not in result:
                    raise validation("设定候选缺少可验证的身份或基线，请查看原候选并重新整理。")
                fields = dict(result["settings"])
                if result.get("applied_at"):
                    applied = result.get("applied_settings", fields)
                    if any(k in payload and payload[k] != applied[k] for k in fields):
                        raise ApiError("PROJECT_INPUT_CHANGED", "原候选已保存。当前草稿含另一版编辑，请核对已保存资料。", status=409)
                    return current
                if job["baseline"] != project_hash(conn, project_id) or not source_valid(conn, job["id"]):
                    raise ApiError("PROJECT_INPUT_CHANGED", "生成后作品或依赖已变化，保留当前资料。", status=409)
                ambiguous = sorted(c["after"]["id"] for c in result["character_changes"] if c.get("similar"))
                confirmations = payload.get("confirm_new_ids", [])
                if not isinstance(confirmations,list) or not all(isinstance(x,str) for x in confirmations) or sorted(confirmations) != ambiguous:
                    raise validation("请明确确认同名或相似角色是独立的新人物。")
                for key, limit in (("title", MAX_TITLE), ("genre", 200), ("premise", MAX_SHORT_TEXT),
                                   ("world", MAX_TEXT), ("outline", MAX_TEXT)):
                    if key in payload and payload[key] != fields[key]:
                        fields[key] = require_text(payload[key], key, max_length=limit, allow_empty=False).strip()
                if "characters" in payload and payload["characters"] != fields["characters"]:
                    edited = normalize_characters(payload["characters"])
                    if {c["id"] for c in edited} != {c["id"] for c in fields["characters"]}:
                        raise validation("回填草稿的人物身份已变化。请先保存此候选的人物，再单独增删人物。")
                    fields["characters"] = edited
                now = utc_now()
                if any(current[k] != fields[k] for k in ("world", "outline", "characters")):
                    conn.execute("UPDATE projects SET world_revision=world_revision+1 WHERE id=?", (project_id,))
                repo.update_project(conn, project_id, fields | {"updated_at": now})
                conn.execute("UPDATE v2_steward_jobs SET result=? WHERE id=?",
                             (store.dumps(result | {"applied_at": now, "applied_settings":fields}), job["id"]))
                return repo.project_payload(self._project(conn, project_id))
        with self.db.read() as conn:
            project = self._project(conn, project_id)
        changes: dict[str, Any] = {}
        if "title" in payload:
            changes["title"] = require_text(
                payload.get("title"), "title", max_length=MAX_TITLE, allow_empty=False
            ).strip()
        if "genre" in payload:
            changes["genre"] = require_text(payload.get("genre"), "genre", max_length=120, allow_none=True)
        if "premise" in payload:
            changes["premise"] = require_text(
                payload.get("premise"), "premise", max_length=MAX_SHORT_TEXT, allow_none=True
            )
        if "world" in payload:
            changes["world"] = require_text(payload.get("world"), "world", max_length=MAX_TEXT, allow_none=True)
        if "outline" in payload:
            changes["outline"] = require_text(payload.get("outline"), "outline", max_length=MAX_TEXT, allow_none=True)
        if "characters" in payload:
            changes["characters"] = normalize_characters(payload.get("characters"))
        if not changes:
            raise validation("没有可更新的作品字段。", details={"fields": []})

        memory_fields = ("world", "outline", "characters")
        bump_world = any(
            field in changes and changes[field] != project[field] for field in memory_fields
        )
        now = utc_now()
        with self.db.tx() as conn:
            current = self._project(conn, project_id)
            if payload.get("expected_project_hash") is not None:
                from .v2.creation_context import project_hash
                expected_hash = require_text(payload["expected_project_hash"], "expected_project_hash", max_length=100, allow_empty=False)
                if project_hash(conn, project_id) != expected_hash:
                    raise ApiError("PROJECT_INPUT_CHANGED", "作品资料已变化，请刷新后再保存，未覆盖新版本。", status=409)
            fields = dict(changes)
            fields["updated_at"] = now
            if bump_world:
                conn.execute(
                    "UPDATE projects SET world_revision = world_revision + 1 WHERE id = ?",
                    (project_id,),
                )
            repo.update_project(conn, project_id, fields)
            row = repo.get_project_row(conn, project_id)
        return repo.project_payload(row)

    def activate_project(self, project_id: str) -> dict:
        with self.db.read() as conn:
            self._project(conn, project_id)
        self.db.meta_set("active_project_id", project_id)
        return {"active_project_id": project_id}

    # ==================================================================
    # 章节
    # ==================================================================
    def _chapter(self, conn, project_id: str, chapter_id: str):
        self._project(conn, project_id)
        row = repo.get_chapter_row(conn, project_id, chapter_id)
        if row is None:
            raise not_found("CHAPTER_NOT_FOUND", f"章节不存在或不属于该作品：{chapter_id}")
        return row

    def create_chapter(self, project_id: str, payload: dict) -> dict:
        now = utc_now()
        with self.db.tx() as conn:
            from .v2.plot_store import require_legacy
            require_legacy(conn, project_id)
            self._project(conn, project_id)
            number = repo.next_chapter_number(conn, project_id)
            title = require_text(payload.get("title"), "title", max_length=MAX_TITLE, allow_none=True).strip()
            if not title:
                title = f"第{number}章"
            plan = require_text(payload.get("plan"), "plan", max_length=MAX_TEXT, allow_none=True)
            chapter_id = new_id("chap")
            digest = chapter_payload_hash(title, plan, "", "")
            repo.insert_chapter(
                conn,
                {
                    "id": chapter_id,
                    "project_id": project_id,
                    "number": number,
                    "title": title,
                    "plan": plan,
                    "content": "",
                    "annotations": "",
                    "revision": 0,
                    "draft_hash": digest,
                    "status": "draft",
                    "extraction": "partial",
                    "extraction_confirmed": False,
                    "needs_review": False,
                    "updated_at": now,
                },
            )
            conn.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id)
            )
            row = repo.get_chapter_row(conn, project_id, chapter_id)
        return repo.chapter_payload(row)

    def get_chapter(self, project_id: str, chapter_id: str) -> dict:
        with self.db.read() as conn:
            self._project(conn, project_id)
            chapter = self._chapter(conn, project_id, chapter_id)
            check = repo.latest_check_for_revision(conn, chapter_id, int(chapter["revision"]))
        return {
            "chapter": repo.chapter_payload(chapter),
            "check": repo.check_payload(check) if check is not None else None,
        }

    def save_chapter(self, project_id: str, chapter_id: str, payload: dict) -> dict:
        expected = require_int(payload.get("expected_revision"), "expected_revision", minimum=0)
        with self.db.read() as conn:
            self._project(conn, project_id)
            chapter = self._chapter(conn, project_id, chapter_id)
        if int(chapter["revision"]) != expected:
            raise stale_revision(expected, int(chapter["revision"]))

        title = chapter["title"] if payload.get("title") is None else require_text(
            payload.get("title"), "title", max_length=MAX_TITLE, allow_none=True
        )
        plan = chapter["plan"] if payload.get("plan") is None else require_text(
            payload.get("plan"), "plan", max_length=MAX_TEXT, allow_none=True
        )
        content = chapter["content"] if payload.get("content") is None else require_text(
            payload.get("content"), "content", max_length=MAX_TEXT, allow_none=True
        )
        annotations = chapter["annotations"] if payload.get("annotations") is None else require_text(
            payload.get("annotations"), "annotations", max_length=MAX_TEXT, allow_none=True
        )
        extraction = chapter["extraction"]
        if payload.get("extraction") is not None:
            extraction = require_text(
                payload.get("extraction"), "extraction", max_length=20, allow_empty=False
            ).strip().lower()
            if extraction not in {"partial", "complete"}:
                raise validation("extraction 只能是 partial 或 complete。", details={"field": "extraction"})
        confirmed = bool(chapter["extraction_confirmed"])
        if payload.get("extraction_confirmed") is not None:
            confirmed = require_bool(payload.get("extraction_confirmed"), "extraction_confirmed")
        if extraction == "complete" and not confirmed:
            raise ApiError(
                "EXTRACTION_CONFIRMATION_REQUIRED",
                "把抽取级别改为 complete 需要显式人工确认（extraction_confirmed=true）。",
                status=422,
                details={"field": "extraction_confirmed"},
            )
        if extraction != "complete":
            confirmed = False

        now = utc_now()
        digest = chapter_payload_hash(title, plan, content, annotations)
        new_revision = expected + 1
        with self.db.tx() as conn:
            from .v2.plot_store import require_legacy
            require_legacy(conn, project_id)
            current = self._chapter(conn, project_id, chapter_id)
            if int(current["revision"]) != expected:
                raise stale_revision(expected, int(current["revision"]))
            adopting_source = False
            if payload.get("source_artifact_id"):
                # Bot 内采用定稿也必须绑定确切来源，不能在检查与写入之间偷偷换成历史稿。
                from .v2 import store, workflows
                source_id = require_text(payload["source_artifact_id"], "source_artifact_id", max_length=100, allow_empty=False)
                source = store.latest_artifact(conn, chapter_id, "final")
                workflow = store.workflow_row(conn, chapter_id)
                if not source or source["id"] != source_id or source["stale"] or not workflow or not workflows.fingerprint_matches(conn, project_id, chapter_id, workflow["input_fingerprint"]):
                    raise ApiError("STALE_FINAL_SOURCE", "定稿来源已变化，请重新审阅最新版本，未覆盖正文。", status=409)
                if 'source_run_id' in payload and source['run_id'] != payload['source_run_id']:
                    raise validation('定稿来自其他运行，请核对本轮交付。')
                if content != source["content"]:
                    raise validation("采用定稿必须使用所选版本的完整原文；修改请在采用后的正文草稿中完成。")
                if conn.execute("SELECT 1 FROM v2_runs WHERE chapter_id=? AND status='running'", (chapter_id,)).fetchone():
                    raise ApiError("FINAL_SOURCE_BUSY", "本章仍在生成，请等待运行结束后采用定稿。", status=409)
                adopting_source = all(value == current[key] for key, value in (("title", title), ("plan", plan), ("annotations", annotations)))
                source_fingerprint = workflows.input_fingerprint(conn, project_id, chapter_id)
                source_legacy_fingerprint = workflows.input_fingerprint(conn, project_id, chapter_id, legacy_revision=True)
            conn.execute(
                "UPDATE chapters SET title=?, plan=?, content=?, annotations=?, revision=?, "
                "draft_hash=?, extraction=?, extraction_confirmed=?, status='draft', "
                "updated_at=? WHERE id = ? AND project_id = ?",
                (
                    title,
                    plan,
                    content,
                    annotations,
                    new_revision,
                    digest,
                    extraction,
                    1 if confirmed else 0,
                    now,
                    chapter_id,
                    project_id,
                ),
            )
            conn.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id)
            )
            if adopting_source:
                # 精确采用是输出落稿，不是另一次创作输入；记录别名，不改写原运行或原始响应。
                # 同时修改标题/章纲/标注时不使用此通道，仍按正常作者改稿失效。
                adopted_fingerprint = workflows.input_fingerprint(conn, project_id, chapter_id)
                review = dict(source.get("review") or {})
                previous = review.get("author_adoption") or {}
                review["author_adoption"] = {
                    "source_input_fingerprint": previous.get("source_input_fingerprint", source_fingerprint),
                    "source_legacy_input_fingerprint": previous.get("source_legacy_input_fingerprint", source_legacy_fingerprint),
                    "adopted_input_fingerprint": adopted_fingerprint,
                    "chapter_revision": new_revision, "created_at": now,
                }
                conn.execute("UPDATE v2_artifacts SET review=? WHERE id=?", (store.dumps(review), source["id"]))
                conn.execute("UPDATE v2_workflows SET input_fingerprint=?,updated_at=? WHERE chapter_id=?",
                             (adopted_fingerprint, now, chapter_id))
            from .v2 import attribution
            # 仅精确采用才绑定定稿侧车；普通改稿沿原正文版本迁移，不凭同文搜索历史稿。
            attribution.bind(conn, project_id, chapter_id, new_revision, content,
                             artifact=source if adopting_source else None, previous_revision=expected)
            # 若草稿内容恰好来自待定候选（且基于当前 revision），标记为已采用，
            # 这样候选不会一直停留在 pending。
            row = conn.execute(
                "SELECT * FROM candidates WHERE project_id = ? AND chapter_id = ? "
                "AND status = 'pending' AND content = ? AND base_revision = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id, chapter_id, content, expected),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE candidates SET status='adopted', decided_at=? WHERE id=?",
                    (now, row["id"]),
                )
            updated = repo.get_chapter_row(conn, project_id, chapter_id)
        return repo.chapter_payload(updated)

    # ==================================================================
    # 检查
    # ==================================================================
    def _replay_versions(self, conn, project_id: str, chapter_id: str, draft: dict | None) -> list[dict]:
        versions: list[dict] = []
        for row in repo.committed_version_rows(conn, project_id):
            if row["chapter_id"] == chapter_id:
                continue
            versions.append(repo.version_payload(row))
        if draft is not None:
            versions.append(draft)
        from .v2 import attribution
        characters = repo.project_payload(self._project(conn, project_id))["characters"]
        for version in versions:
            value = attribution.binding(conn, project_id, version)
            version["dialogue_attributions"] = attribution.memory_records(version["content"], value, characters)
            version["dialogue_issues"] = attribution.issues(version["content"], value, int(version["number"]))
            version["dialogue_coverage"] = (value or {}).get("coverage", {"available": False})
        versions.sort(key=lambda item: int(item["number"]))
        return versions

    def check_chapter(self, project_id: str, chapter_id: str, payload: dict) -> dict:
        expected = require_int(payload.get("expected_revision"), "expected_revision", minimum=0)
        with self.db.read() as conn:
            project = self._project(conn, project_id)
            chapter = self._chapter(conn, project_id, chapter_id)
            if int(chapter["revision"]) != expected:
                raise stale_revision(expected, int(chapter["revision"]))
            draft = _draft_version(chapter, project)
            versions = self._replay_versions(conn, project_id, chapter_id, draft)
        with memory.staging_for_check(self.data_dir, versions) as (vault, _work):
            raw = memory.check_with_dialogue(vault, int(chapter["number"]), versions)
        issues = normalize_issues(raw.get("issues"), int(chapter["number"]))
        verdict = _normalized_verdict(raw.get("verdict"), issues)
        coverage = raw.get("coverage") if isinstance(raw.get("coverage"), dict) else {}
        coverage = dict(coverage)
        coverage["extraction"] = raw.get("extraction") or chapter["extraction"]
        coverage["verdict"] = verdict
        check = {
            "id": new_id("chk"),
            "project_id": project_id,
            "chapter_id": chapter_id,
            "revision": expected,
            "content_hash": chapter["draft_hash"],
            "world_revision": int(project["world_revision"]),
            "verdict": verdict,
            "coverage": coverage,
            "issues": issues,
            "extraction": raw.get("extraction") or chapter["extraction"],
            "created_at": utc_now(),
        }
        with self.db.tx() as conn:
            repo.insert_check(conn, check)
            row = repo.get_check_row(conn, check["id"])
        return repo.check_payload(row)

    # ==================================================================
    # 签收
    # ==================================================================
    def commit_chapter(self, project_id: str, chapter_id: str, payload: dict) -> dict:
        from .v2.plot_store import require_legacy
        with self.db.read() as conn:
            require_legacy(conn, project_id)
        expected = require_int(payload.get("expected_revision"), "expected_revision", minimum=0)
        check_id = require_id(payload.get("check_id"), "check_id")
        idem_key = require_text(
            payload.get("idempotency_key"),
            "idempotency_key",
            max_length=MAX_IDEMPOTENCY_KEY,
            allow_empty=False,
        ).strip()
        acknowledge = require_bool(payload.get("acknowledge_insufficient"), "acknowledge_insufficient")
        reason = require_text(
            payload.get("acknowledgement_reason"),
            "acknowledgement_reason",
            max_length=MAX_REASON,
            allow_none=True,
        ).strip()
        request_body = {
            "chapter_id": chapter_id,
            "expected_revision": expected,
            "check_id": check_id,
            "acknowledge_insufficient": acknowledge,
            "acknowledgement_reason": reason,
        }
        digest_of_request = request_hash(request_body)

        with self._commit_lock:
            with self.db.read() as conn:
                project = self._project(conn, project_id)
                chapter = self._chapter(conn, project_id, chapter_id)
                existing = repo.get_commit_by_key(conn, project_id, idem_key)
                if existing is not None:
                    if existing["request_hash"] != digest_of_request:
                        raise idempotency_conflict()
                    return json.loads(existing["response"])
                if int(chapter["revision"]) != expected:
                    raise stale_revision(expected, int(chapter["revision"]))
                draft_hash = chapter["draft_hash"]
                check = repo.get_check_row(conn, check_id)
            if check is None or check["chapter_id"] != chapter_id or check["project_id"] != project_id:
                raise stale_check("找不到与该章节匹配的检查报告。", details={"check_id": check_id})
            if int(check["revision"]) != expected or check["content_hash"] != draft_hash:
                raise stale_check(
                    "检查之后草稿又发生了变化，请重新检查。",
                    details={
                        "check_revision": int(check["revision"]),
                        "chapter_revision": expected,
                    },
                )
            if int(check["world_revision"]) != int(project["world_revision"]):
                raise stale_check(
                    "作者设定/规划/角色在检查之后发生了变化，请重新检查。",
                    details={
                        "check_world_revision": int(check["world_revision"]),
                        "world_revision": int(project["world_revision"]),
                    },
                )
            issues = repo.check_payload(check)["issues"]
            verdict = check["verdict"]
            if _has_blocking(issues):
                raise check_blocking(issues)
            if verdict != "clean" and not (acknowledge and reason):
                raise acknowledgement_required(verdict, issues)

            # 已签收的同一版本：幂等 no-op，但仍写入签收账本（不同幂等键）。
            no_op = (
                chapter["status"] == "committed"
                and chapter["committed_revision"] is not None
                and int(chapter["committed_revision"]) == expected
                and chapter["committed_hash"] == draft_hash
            )
            if no_op:
                response = {
                    "chapter": repo.chapter_payload(chapter),
                    "world_revision": int(project["world_revision"]),
                    "affected_chapters": [],
                    "affected_chapter_details": [],
                    "readiness": "ready",
                    "verdict": verdict,
                    "acknowledged_insufficient": bool(verdict != "clean" and acknowledge),
                    "noop": True,
                }
                now = utc_now()
                with self.db.tx() as conn:
                    require_legacy(conn, project_id)
                    current = self._chapter(conn, project_id, chapter_id)
                    current_project = self._project(conn, project_id)
                    if (int(current['revision']) != expected or current['draft_hash'] != draft_hash
                            or int(current_project['world_revision']) != int(project['world_revision'])):
                        raise stale_check('复查签收之前正文或世界版本已变化，请重新检查。')
                    # 前文改签后的同文复查仍须清除标记；无需伪造一个正文新版本。
                    conn.execute('UPDATE chapters SET needs_review=0 WHERE id=?', (chapter_id,))
                    response['chapter'] = repo.chapter_payload(repo.get_chapter_row(conn, project_id, chapter_id))
                    repo.insert_commit(
                        conn,
                        {
                            "id": new_id("cmt"),
                            "project_id": project_id,
                            "chapter_id": chapter_id,
                            "chapter_number": int(chapter["number"]),
                            "revision": expected,
                            "content_hash": draft_hash,
                            "check_id": check_id,
                            "world_revision": int(project["world_revision"]),
                            "affected_chapters": [],
                            "idempotency_key": idem_key,
                            "request_hash": digest_of_request,
                            "acknowledge_insufficient": acknowledge,
                            "acknowledgement_reason": reason,
                            "response": response,
                            "created_at": now,
                        },
                    )
                from .v2.long_memory import sync_after_commit
                warning = sync_after_commit(self.db, project_id)
                if warning:
                    response['warnings'] = [warning]
                return self._extract_after_commit(project_id,chapter_id,expected,idem_key,response)

            with self.db.read() as conn:
                draft = _draft_version(chapter, project)
                versions = self._replay_versions(conn, project_id, chapter_id, draft)
            new_world_revision = int(project["world_revision"]) + 1
            now = utc_now()

            # 1) 隔离临时库重放 + 自检（不触碰正式库与正式记忆）。
            with memory.staging(self.data_dir, versions, purpose="commit") as (vault, _work):
                replay = memory.check_with_dialogue(vault, int(chapter["number"]), versions)
                replay_issues = normalize_issues(replay.get("issues"), int(chapter["number"]))
                if _has_blocking(replay_issues):
                    raise check_blocking(replay_issues)
                # 2) 发布新快照文件（旧快照保留，可回滚）。
                published = memory.publish(vault, self.data_dir, project_id, new_world_revision)

            # 3) 宿主事务：二次校验 + 发布指针与正文版本。
            try:
                with self.db.tx() as conn:
                    require_legacy(conn, project_id)
                    current_chapter = self._chapter(conn, project_id, chapter_id)
                    current_project = self._project(conn, project_id)
                    if (
                        int(current_chapter["revision"]) != expected
                        or current_chapter["draft_hash"] != draft_hash
                        or int(current_project["world_revision"]) != int(project["world_revision"])
                    ):
                        raise stale_revision(expected, int(current_chapter["revision"]))
                    later = [
                        int(row["number"])
                        for row in conn.execute(
                            "SELECT number FROM chapters WHERE project_id=? AND number>? "
                            "AND committed_revision IS NOT NULL ORDER BY number",
                            (project_id, int(current_chapter["number"])),
                        ).fetchall()
                    ]
                    repo.insert_version(
                        conn,
                        {
                            "id": new_id("ver"),
                            "project_id": project_id,
                            "chapter_id": chapter_id,
                            "number": int(current_chapter["number"]),
                            "revision": expected,
                            "title": current_chapter["title"],
                            "plan": current_chapter["plan"],
                            "content": current_chapter["content"],
                            "annotations": current_chapter["annotations"],
                            "content_hash": draft_hash,
                            "extraction": current_chapter["extraction"],
                            "extraction_confirmed": bool(current_chapter["extraction_confirmed"]),
                            "world_revision": new_world_revision,
                            "check_id": check_id,
                            "commit_id": None,
                            "created_at": now,
                        },
                    )
                    conn.execute(
                        "UPDATE chapters SET status='committed', committed_revision=?, "
                        "committed_hash=?, committed_at=?, needs_review=0 WHERE id=?",
                        (expected, draft_hash, now, chapter_id),
                    )
                    conn.execute(
                        "UPDATE projects SET world_revision=?, memory_path=?, "
                        "memory_world_revision=?, updated_at=? WHERE id=?",
                        (new_world_revision, published, new_world_revision, now, project_id),
                    )
                    if later:
                        # 后续已签收章节必须复查；不擅自修改正文，只打标记。
                        conn.execute(
                            "UPDATE chapters SET needs_review=1 WHERE project_id=? AND number>? "
                            "AND committed_revision IS NOT NULL",
                            (project_id, int(current_chapter["number"])),
                        )
                    updated = repo.get_chapter_row(conn, project_id, chapter_id)
                    response = {
                        "chapter": repo.chapter_payload(updated),
                        "world_revision": new_world_revision,
                        "affected_chapters": later,
                        "affected_chapter_details": [
                            {"number": number, "needs_review": True} for number in later
                        ],
                        "readiness": "ready",
                        "verdict": verdict,
                        "acknowledged_insufficient": bool(verdict != "clean" and acknowledge),
                        "noop": False,
                    }
                    repo.insert_commit(
                        conn,
                        {
                            "id": new_id("cmt"),
                            "project_id": project_id,
                            "chapter_id": chapter_id,
                            "chapter_number": int(current_chapter["number"]),
                            "revision": expected,
                            "content_hash": draft_hash,
                            "check_id": check_id,
                            "world_revision": new_world_revision,
                            "affected_chapters": later,
                            "idempotency_key": idem_key,
                            "request_hash": digest_of_request,
                            "acknowledge_insufficient": acknowledge,
                            "acknowledgement_reason": reason,
                            "response": response,
                            "created_at": now,
                        },
                    )
            except BaseException:
                # 事务失败：删除刚发布的快照，旧正文/旧指针/旧记忆全部保留。
                memory.resolve(self.data_dir, published).unlink(missing_ok=True)
                raise
            from .v2.long_memory import sync_after_commit
            warning = sync_after_commit(self.db, project_id)
            if warning:
                response['warnings'] = [warning]
            return self._extract_after_commit(project_id,chapter_id,expected,idem_key,response)

    def _extract_after_commit(self,pid,cid,revision,idem_key,response):
        # 签收与记忆快照已提交；后续任务失败绝不能改变签收结果或触发隐式重试。
        try:
            result=self.v2.steward.extract_v2.start(dict(project_id=pid,chapter_id=cid,expected_revision=revision),after_commit=True)
        except Exception as e:
            result=dict(status='waiting',reason=getattr(e,'code','EXTRACT_DISPATCH_FAILED'),job_id=None,required=None,remaining=None)
        response['extract_status']=result
        response.setdefault('warnings',[]).append({'code':'CHAPTER_EXTRACT','details':result,'message':'签收成功；章节提炼状态：'+result['status']})
        try:
            with self.db.tx() as c: c.execute('UPDATE commits SET response=? WHERE project_id=? AND idempotency_key=?',(json.dumps(response,ensure_ascii=False),pid,idem_key))
        except Exception:
            pass  # 签收已成功；即使缓存回执失败也不再派工。
        return response

    # ==================================================================
    # 导出 / 报告
    # ==================================================================
    def export_markdown(self, project_id: str) -> tuple[str, str]:
        with self.db.read() as conn:
            project = repo.project_payload(self._project(conn, project_id))
            rows = repo.committed_version_rows(conn, project_id)
        lines = [f"# {project['title']}", ""]
        lines.append(
            f"> 导出时间：{utc_now()}。仅包含已签收正文，不含未签收草稿与记忆标注。"
        )
        lines.append("")
        if not rows:
            lines += ["尚无已签收章节。", ""]
        for row in rows:
            lines.append(f"## 第{int(row['number'])}章 {row['title']}".rstrip())
            lines.append("")
            body = (row["content"] or "").strip()
            lines.append(body if body else "（本章正文为空）")
            lines.append("")
        return "\n".join(lines), project["title"]

    def report_markdown(self, project_id: str) -> tuple[str, str]:
        with self.db.read() as conn:
            project = repo.project_payload(self._project(conn, project_id))
            chapters = repo.list_chapter_rows(conn, project_id)
            reports = []
            for chapter in chapters:
                check = repo.latest_check_any_revision(conn, chapter["id"])
                if check is not None:
                    reports.append((chapter, repo.check_payload(check)))
        lines = [f"# {project['title']} · 检查报告", ""]
        lines.append(
            f"> 生成时间：{utc_now()}。当前作品 world_revision={project['world_revision']}。"
            "报告来自宿主库最近一次检查；info 只是提示，不是错误。"
        )
        lines.append("")
        if not reports:
            lines += ["尚无检查记录。", ""]
            return "\n".join(lines), project["title"]
        for chapter, check in reports:
            lines.append(
                f"## 第{int(chapter['number'])}章 {chapter['title']} · {check['verdict']}"
            )
            lines.append("")
            lines.append(
                f"- 检查绑定草稿 revision {check['revision']}（当前 {int(chapter['revision'])}）"
                f"，world_revision {check['world_revision']}"
                f"，content_hash `{str(check['content_hash'])[:12]}…`"
            )
            if check["verdict"] != "clean":
                lines.append("- 该检查不是 clean；签收需要人工承认不足并填写理由。")
            issues = check["issues"] or []
            if not issues:
                lines.append("- 未发现问题。")
            for issue in issues:
                severity = issue.get("severity", "info")
                lines.append(
                    f"- [{severity}] {issue.get('code')}: {issue.get('message')}"
                    + (f"（证据：{issue.get('evidence')}）" if issue.get("evidence") else "")
                )
            lines.append("")
        return "\n".join(lines), project["title"]

    # ==================================================================
    # 记忆视图
    # ==================================================================
    def memory_view(
        self, project_id: str, *, chapter: int | None, holder: str
    ) -> dict:
        with self.db.read() as conn:
            row = self._project(conn, project_id)
            world_revision = int(row["world_revision"])
        return memory.view_memory(
            self.data_dir,
            row["memory_path"],
            chapter=chapter,
            holder=holder,
            world_revision=world_revision,
            configured_characters=repo.project_payload(row)['characters'],
        )

    # ==================================================================
    # AI 设置
    # ==================================================================
    def get_ai_settings(self) -> dict:
        with self.db.read() as conn:
            return _settings_payload(repo.get_settings_row(conn))

    def list_ai_models(self, payload: dict) -> dict:
        """使用表单中未保存的连接信息查询，不修改设置、作品或当前模型。"""
        with self.db.read() as conn:
            current = repo.get_settings_row(conn)
        base_url = require_text(
            payload.get("base_url", current["base_url"]), "base_url", max_length=500
        ).strip()
        endpoint = ai.models_endpoint(base_url)
        if "api_key" in payload:
            api_key = require_text(payload["api_key"], "api_key", max_length=500, allow_none=True).strip()
        else:
            api_key = current["api_key"]
            if api_key and endpoint != ai.models_endpoint(current["base_url"]):
                raise validation("上游地址已改变，请重新填写该上游的 API Key，避免把已保存密钥发给其他服务。")
        if not api_key or any(ord(char) < 32 or ord(char) > 126 for char in api_key):
            raise validation("获取模型前请填写有效 API Key；尚未选择模型也可以获取列表。")
        return {"models": ai.remote_models(
            base_url=base_url, api_key=api_key, timeout=min(self.ai_timeout, ai.MODEL_LIST_TIMEOUT)
        )}

    def put_ai_settings(self, payload: dict) -> dict:
        with self.db.read() as conn:
            current = repo.get_settings_row(conn)
        mode = (
            require_text(payload.get("mode"), "mode", max_length=20, allow_empty=False).strip().lower()
            if payload.get("mode") is not None
            else current["mode"]
        )
        if mode not in VALID_AI_MODES:
            raise validation(
                "mode 只能是 unconfigured、remote 或 demo。", details={"field": "mode"}
            )
        base_url = (
            require_text(payload.get("base_url"), "base_url", max_length=500, allow_none=True).strip()
            if payload.get("base_url") is not None
            else current["base_url"]
        )
        model = (
            require_text(payload.get("model"), "model", max_length=200, allow_none=True).strip()
            if payload.get("model") is not None
            else current["model"]
        )
        if "api_key" in payload:
            api_key = require_text(
                payload.get("api_key"), "api_key", max_length=500, allow_none=True
            ).strip()
        else:
            api_key = current["api_key"]
        if base_url:
            parsed = base_url.lower()
            if not (parsed.startswith("http://") or parsed.startswith("https://")):
                raise validation("base_url 只支持 http/https。", details={"field": "base_url"})
        if mode == "remote":
            missing = [
                name
                for name, value in (("base_url", base_url), ("model", model), ("api_key", api_key))
                if not value
            ]
            if missing:
                raise validation(
                    "选择 remote 模式前必须填写 base_url、model 与 api_key。",
                    details={"missing": missing},
                )
        with self.db.tx() as conn:
            repo.update_settings_row(
                conn,
                {
                    "base_url": base_url,
                    "model": model,
                    "api_key": api_key,
                    "mode": mode,
                    "updated_at": utc_now(),
                },
            )
            return _settings_payload(repo.get_settings_row(conn))

    # ==================================================================
    # 生成（只产出候选，绝不自动写入草稿或记忆）
    # ==================================================================
    def _context_for_generate(self, conn, project, chapter) -> tuple[str, str]:
        rows = [
            row
            for row in repo.list_chapter_rows(conn, project["id"])
            if int(row["number"]) < int(chapter["number"]) and row["committed_revision"] is not None
        ]
        committed: list[tuple[int, str, str]] = []
        for row in rows:
            version = repo.get_version_row(conn, row["id"], int(row["committed_revision"]))
            if version is not None:
                committed.append((int(row["number"]), row["title"], version["content"] or ""))
        total_chars = sum(len(text) for _, _, text in committed)
        if committed:
            span = f"第{committed[0][0]}–{committed[-1][0]}章，共 {len(committed)} 章 / {total_chars} 字"
        else:
            span = "暂无已签收前文"
        summary = (
            f"参考{span}的已签收正文；作者设定、人物资料与未来规划只是计划，不是既成事实。"
        )
        characters = project["characters"]
        if isinstance(characters, str):
            try:
                characters = json.loads(characters)
            except ValueError:
                characters = []
        if not isinstance(characters, list):
            characters = []
        parts = [
            "【作者设定】",
            f"书名：{project['title']}",
            f"题材：{project['genre'] or '未填写'}",
            f"一句话方向：{project['premise'] or '未填写'}",
            "世界观与设定（作者计划，不是既成事实）：",
            (project["world"] or "（未填写）")[:2000],
            "人物资料（作者计划，不是既成事实）：",
            json.dumps(
                [
                    {"name": c.get("name"), "description": c.get("description")}
                    for c in characters
                ],
                ensure_ascii=False,
            )[:2000],
            "【已签收前文】",
        ]
        budget = 6000
        for number, title, text in committed:
            if budget <= 0:
                parts.append("（前文过长，已截断；不得声称已阅读未提供的部分。）")
                break
            excerpt = text[:budget]
            budget -= len(excerpt)
            parts.append(f"第{number}章 {title}：\n{excerpt}")
        parts += [
            "【本章信息】",
            f"章节：第{int(chapter['number'])}章 {chapter['title']}",
            "章计划（作者计划，不是既成事实）：",
            (chapter["plan"] or "（未填写）")[:1500],
            "已确认的本章标注（如与正文冲突，以正文为准）：",
            (chapter["annotations"] or "（无）")[:1500],
        ]
        return summary, "\n\n".join(parts)

    def generate(self, project_id: str, chapter_id: str, payload: dict) -> dict:
        from .v2.plot_store import require_legacy
        with self.db.read() as conn:
            require_legacy(conn, project_id)
        expected = require_int(payload.get("expected_revision"), "expected_revision", minimum=0)
        task = require_text(payload.get("task"), "task", max_length=20, allow_empty=False).strip().lower()
        if task not in VALID_TASKS:
            raise validation("task 必须是 draft、revise、expand、deepen 或 polish。", details={"field": "task"})
        instruction = require_text(
            payload.get("instruction"), "instruction", max_length=MAX_INSTRUCTION, allow_none=True
        ).strip()
        parent_id = payload.get("parent_candidate_id")
        if parent_id is not None:
            parent_id = require_id(parent_id, "parent_candidate_id")
        if task in writing_layers.LAYER_TASKS and not parent_id:
            raise validation("请先生成或选择上一层稿件，再运行本层。")
        if parent_id and task not in writing_layers.LAYER_TASKS:
            raise validation("初稿与人工修订不接受上一层候选参数。")
        started = time.monotonic()
        with self.db.read() as conn:
            project = repo.project_payload(self._project(conn, project_id))
            chapter = self._chapter(conn, project_id, chapter_id)
            if int(chapter["revision"]) != expected:
                raise stale_revision(expected, int(chapter["revision"]))
            settings_row = repo.get_settings_row(conn)
            mode = settings_row["mode"]
            if mode not in {"demo", "remote"}:
                raise ai_not_configured(
                    "尚未配置 AI 服务；可以先选择 demo 演示模式，或填写 base_url/model/api_key 后选择 remote。"
                )
            if mode == "remote":
                missing = [
                    name
                    for name, value in (
                        ("base_url", settings_row["base_url"]),
                        ("model", settings_row["model"]),
                        ("api_key", settings_row["api_key"]),
                    )
                    if not value
                ]
                if missing:
                    raise ai_not_configured(
                        "remote 模式配置不完整，未发起任何网络请求。",
                        details={"missing": missing},
                    )
            context_summary, prompt = self._context_for_generate(conn, project, chapter)
            source_world_revision = int(project["world_revision"])
            current_content = chapter["content"] if task == "revise" else ""
            original_content = current_content
            if parent_id:
                parent = self._candidate(conn, project_id, chapter_id, parent_id)
                if (parent["base_revision"] != expected
                        or parent["world_revision"] != source_world_revision
                        or parent["status"] == "discarded"):
                    raise ApiError("STALE_CONTEXT", "上一层稿件已过期或已丢弃，不能继续生成；旧稿仍可查看。", status=409)
                writing_layers.check_parent(task, parent["task"])
                current_content = parent["content"]
                parent_trace = conn.execute("SELECT * FROM candidate_traces WHERE candidate_id=?", (parent_id,)).fetchone()
                original_content = (parent_trace["original_content"] if parent_trace else "") or current_content
            request_prompt = writing_layers.prompt_for(task, instruction, prompt, current_content, original_content)
            if mode == "demo":
                content = writing_layers.demo_layer(task, current_content) if parent_id else ai.demo_generate(
                    task=task,
                    instruction=instruction,
                    chapter_number=int(chapter["number"]),
                    context_summary=context_summary,
                )
                model = settings_row["model"] or "demo-local"
                output_mode = "demo"
            else:
                content = ai.remote_generate(
                    base_url=settings_row["base_url"],
                    model=settings_row["model"],
                    api_key=settings_row["api_key"],
                    prompt=request_prompt,
                    timeout=self.ai_timeout,
                )
                model = settings_row["model"]
                output_mode = "remote"
        now = utc_now()
        candidate_id = new_id("cand")
        with self.db.tx() as conn:
            from .v2.plot_store import require_legacy
            require_legacy(conn, project_id)
            current = self._chapter(conn, project_id, chapter_id)
            if int(current["revision"]) != expected:
                raise stale_revision(expected, int(current["revision"]))
            current_wr = int(repo.get_project_row(conn, project_id)["world_revision"])
            if current_wr != source_world_revision:
                raise ApiError("STALE_CONTEXT", "生成期间作品设定或正式记忆已变化，请重新生成；原有稿件未修改。", status=409)
            repo.insert_candidate(
                conn,
                {
                    "id": candidate_id,
                    "project_id": project_id,
                    "chapter_id": chapter_id,
                    "base_revision": expected,
                    "world_revision": source_world_revision,
                    "task": task,
                    "instruction": instruction,
                    "content": content,
                    "mode": output_mode,
                    "model": model,
                    "context_summary": context_summary,
                    "status": "pending",
                    "created_at": now,
                },
            )
            conn.execute(
                "INSERT INTO candidate_traces(candidate_id, parent_candidate_id, input_content, "
                "original_content, request_prompt, system_prompt, elapsed_seconds) VALUES(?,?,?,?,?,?,?)",
                (candidate_id, parent_id, current_content, original_content, request_prompt,
                 ai._SYSTEM_PROMPT if output_mode == "remote" else "本地确定性演示：未调用模型。",
                 round(time.monotonic() - started, 3)),
            )
        return {
            "candidate_id": candidate_id,
            "chapter_id": chapter_id,
            "revision": expected,
            "world_revision": current_wr,
            "content": content,
            "mode": output_mode,
            "model": model,
            "context_summary": context_summary,
            "task": task,
            "demo": output_mode == "demo",
        }

    # ==================================================================
    # 候选：查看 / 采用 / 丢弃
    # ==================================================================
    def list_candidates(self, project_id: str, chapter_id: str, status: str | None = None) -> dict:
        with self.db.read() as conn:
            project = self._project(conn, project_id)
            chapter = self._chapter(conn, project_id, chapter_id)
            rows = repo.list_candidate_rows(conn, project_id, chapter_id, status)
            items = []
            for row in rows:
                payload = repo.candidate_payload(row)
                payload["stale"] = bool(
                    payload["base_revision"] != int(chapter["revision"])
                    or payload["world_revision"] != int(project["world_revision"])
                )
                payload["demo"] = payload["mode"] == "demo"
                trace = conn.execute("SELECT * FROM candidate_traces WHERE candidate_id=?", (row["id"],)).fetchone()
                payload["trace"] = dict(trace) if trace else None
                payload["stage_label"] = writing_layers.TASKS.get(row["task"], (row["task"], ""))[0]
                items.append(payload)
        return {"candidates": items}

    def _candidate(self, conn, project_id: str, chapter_id: str, candidate_id: str):
        row = repo.get_candidate_row(conn, project_id, chapter_id, candidate_id)
        if row is None:
            raise not_found("CANDIDATE_NOT_FOUND", f"候选不存在：{candidate_id}")
        return row

    def adopt_candidate(
        self, project_id: str, chapter_id: str, candidate_id: str, payload: dict
    ) -> dict:
        expected = require_int(payload.get("expected_revision"), "expected_revision", minimum=0)
        now = utc_now()
        with self.db.tx() as conn:
            self._project(conn, project_id)
            from .v2.plot_store import require_legacy
            require_legacy(conn, project_id)
            chapter = self._chapter(conn, project_id, chapter_id)
            candidate = self._candidate(conn, project_id, chapter_id, candidate_id)
            if int(chapter["revision"]) != expected:
                raise stale_revision(expected, int(chapter["revision"]))
            if candidate["status"] != "pending":
                raise ApiError(
                    "CANDIDATE_NOT_PENDING",
                    f"候选已经 {candidate['status']}，不能再次采用。",
                    status=409,
                )
            if int(candidate["base_revision"]) != expected:
                raise ApiError(
                    "CANDIDATE_EXPIRED",
                    "候选基于旧草稿生成，当前草稿已变化，请重新生成。",
                    status=409,
                    details={
                        "candidate_base_revision": int(candidate["base_revision"]),
                        "chapter_revision": expected,
                    },
                )
            new_revision = expected + 1
            digest = chapter_payload_hash(
                chapter["title"], chapter["plan"], candidate["content"], chapter["annotations"]
            )
            conn.execute(
                "UPDATE chapters SET content=?, revision=?, draft_hash=?, status='draft', "
                "updated_at=? WHERE id=?",
                (candidate["content"], new_revision, digest, now, chapter_id),
            )
            conn.execute(
                "UPDATE projects SET updated_at=? WHERE id=?", (now, project_id)
            )
            conn.execute(
                "UPDATE candidates SET status='adopted', decided_at=? WHERE id=?",
                (now, candidate_id),
            )
            updated = repo.get_chapter_row(conn, project_id, chapter_id)
            decided = repo.get_candidate_row(conn, project_id, chapter_id, candidate_id)
        return {
            "chapter": repo.chapter_payload(updated),
            "candidate": repo.candidate_payload(decided),
        }

    def discard_candidate(
        self, project_id: str, chapter_id: str, candidate_id: str
    ) -> dict:
        now = utc_now()
        with self.db.tx() as conn:
            self._project(conn, project_id)
            self._chapter(conn, project_id, chapter_id)
            candidate = self._candidate(conn, project_id, chapter_id, candidate_id)
            if candidate["status"] == "adopted":
                raise ApiError(
                    "CANDIDATE_ALREADY_ADOPTED", "候选已被采用，不能丢弃。", status=409
                )
            if candidate["status"] != "discarded":
                conn.execute(
                    "UPDATE candidates SET status='discarded', decided_at=? WHERE id=?",
                    (now, candidate_id),
                )
            row = repo.get_candidate_row(conn, project_id, chapter_id, candidate_id)
        return {"candidate": repo.candidate_payload(row)}

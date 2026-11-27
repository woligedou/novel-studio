"""SQLite 存储层：事务、统一幂等、账本、全量重算、写入 API 与只读查询。

规格 v2.0 的不变量在本模块落地：

* **I1 单一快照**：只有当前一本书、当前一章版本；没有多版本表。
* **I2 事件溯源**：状态 = belief_event 按排序键重放；memory_unit 只是派生缓存，
  可整表删除后由 ``rebuild_mind()`` 重建。
* **I3 只读检查**：``check()`` / ``view_*`` / ``diff()`` / ``recall_candidates()``
  对所有表零写入。
* **I4 事务与账本**：业务行 + ledger + command_log 同一事务；失败回滚零残留。
* **I5 统一幂等**：所有写 API 走 ``_run_cmd``：同 idem_key 同参数返回原结果，
  同 idem_key 异参数抛 ``IdempotencyConflict``。
* **I6 全量重算**：写事务结束后统一整本重放，不递归调用写接口。

``command_log`` 对每次写操作（包括冷却拒绝）都留一行；``ledger`` 对业务行逐条
记录 before/after。``memory_unit`` 的派生刷新不写入 ``command_log``（它不是业务
写入），但公开的 ``rebuild_mind`` / ``revalidate`` 会留账。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import checkers, decay, extract, projector
from .errors import (
    IdempotencyConflict,
    NotFoundError,
    ParseError,
    StaleContentError,
    ValidationError,
    VaultError,
)

PROGRAM_VERSION = "0.1.0"
SPEC_VERSION = "2.0"
POLICY_VERSION = "2.0"
DEFAULT_ACTOR = "local"

TABLES = (
    "chapter",
    "world_fact",
    "assertion",
    "event",
    "participation",
    "acquisition",
    "relation_truth",
    "character_profile",
    "promise",
    "ledger",
    "command_log",
    "belief_event",
    "memory_unit",
)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_CHANNELS = {"speech", "thought", "narration", "letter", "inner"}
_INTENTS = {"claim", "lie", "guess", "mistake", "uncertain", "pov"}
_ROLES = {"principal", "secondary", "witness", "mentioned", "absent"}
_SOURCES = {"lived", "witnessed", "told", "inferred", "read"}
_SCOPES = {"full", "partial", "identity_only"}
_STATUSES = {"alive", "dead", "exited", "missing"}
_PROMISE_STATUSES = {"open", "kept", "broken", "cancelled"}
_KINDS = {"acquire", "revise", "distort", "exempt", "suppress", "recall"}
_REF_TABLE = {
    "event": ("event", "event_id"),
    "world_fact": ("world_fact", "fact_id"),
    "assertion": ("assertion", "assertion_id"),
    "promise": ("promise", "promise_id"),
}


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def request_hash(op: str, params: dict) -> str:
    return hashlib.sha256(f"{op}:{_canonical(params)}".encode("utf-8")).hexdigest()


def _loads(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _chapter_no_from_name(name: str, fallback: int) -> int:
    match = re.search(r"(\d+)", Path(name).stem)
    if match:
        return int(match.group(1))
    return fallback


class Vault:
    """一个作品一个数据库文件；本地单用户、单当前快照。"""

    def __init__(
        self,
        path: str | os.PathLike = "memory_vault.db",
        *,
        clock: Callable[[], datetime] | None = None,
        cooldown_seconds: int = 3600,
        auto_revalidate: bool = True,
    ) -> None:
        self.path = str(path)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.cooldown_seconds = int(cooldown_seconds)
        self.auto_revalidate = bool(auto_revalidate)
        self._defer = 0
        self._closed = False

        if self.path == ":memory:":
            self.backup_dir: Path | None = None
        else:
            resolved = Path(self.path).resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self.backup_dir = resolved.parent / "backups"

        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.isolation_level = None  # 显式 BEGIN/COMMIT
        if self.path != ":memory:":
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.conn.commit()

    # ------------------------------------------------------------------
    # 生命周期 / 时间
    # ------------------------------------------------------------------
    def close(self) -> None:
        if not self._closed:
            self.conn.close()
            self._closed = True

    def __enter__(self) -> "Vault":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def now(self) -> datetime:
        value = self.clock()
        if not isinstance(value, datetime):
            raise ValidationError("clock 必须返回 datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value

    def _now_iso(self) -> str:
        return self.now().isoformat()

    # ------------------------------------------------------------------
    # 事务 / 幂等 / 账本 / 刷新
    # ------------------------------------------------------------------
    @contextmanager
    def _tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    @contextmanager
    def batch(self):
        """批量写入窗口：结束后只做一次整本重算。"""
        self._defer += 1
        try:
            yield self
        finally:
            self._defer -= 1
            if self._defer == 0:
                self._maybe_refresh()

    def _ensure_idem(self, idem_key: str | None) -> str:
        text = "" if idem_key is None else str(idem_key).strip()
        return text or uuid.uuid4().hex

    def _maybe_refresh(self) -> None:
        if not self.auto_revalidate or self._defer > 0:
            return
        self._refresh_projections()

    def _refresh_projections(self) -> dict:
        with self._tx():
            info = projector.refresh(self.conn)
        return info

    def _ledger(
        self,
        *,
        tx_id: str,
        cmd_id: str,
        op: str,
        target_table: str,
        target_id: Any,
        before: Any,
        after: Any,
        actor: str,
        reason: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO ledger (tx_id, cmd_id, op, target_table, target_id, before, after, actor, reason, ts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                tx_id,
                cmd_id,
                op,
                target_table,
                str(target_id),
                _json(before) if before is not None else None,
                _json(after) if after is not None else None,
                actor or DEFAULT_ACTOR,
                (reason or "").strip() or f"未提供 reason（{op}）",
                self._now_iso(),
            ),
        )

    def _insert_logged(
        self,
        table: str,
        values: dict,
        *,
        tx_id: str,
        cmd_id: str,
        op: str,
        target_id: Any,
        actor: str,
        reason: str,
    ) -> None:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        self.conn.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values())
        )
        self._ledger(
            tx_id=tx_id,
            cmd_id=cmd_id,
            op=op,
            target_table=table,
            target_id=target_id,
            before=None,
            after=values,
            actor=actor,
            reason=reason,
        )

    def _run_cmd(
        self,
        op: str,
        params: dict,
        idem_key: str | None,
        actor: str,
        reason: str,
        fn: Callable[[str, str], dict],
        *,
        refresh: bool = True,
    ) -> dict:
        idem = self._ensure_idem(idem_key)
        actor = (actor or DEFAULT_ACTOR).strip() or DEFAULT_ACTOR
        reason = (reason or "").strip() or f"未提供 reason（{op}）"
        fingerprint = request_hash(op, params)
        existing = self.conn.execute(
            "SELECT op, request_hash, result_json FROM command_log WHERE idem_key = ?",
            (idem,),
        ).fetchone()
        if existing:
            if existing["op"] != op or existing["request_hash"] != fingerprint:
                raise IdempotencyConflict(
                    "同一个 idem_key 已用于不同的操作或参数；请换一个新 key。",
                    details={
                        "idem_key": idem,
                        "existing_op": existing["op"],
                        "requested_op": op,
                    },
                )
            return _loads(existing["result_json"], {})

        tx_id = uuid.uuid4().hex
        cmd_id = uuid.uuid4().hex
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            result = fn(tx_id, cmd_id)
            if result is None:
                result = {"ok": True}
            # 提交前做一次只读全量重放校验：若本事务删掉了后续章节依赖的 acquire，
            # 在这里回滚，而不是等 COMMIT 后刷新投影时才发现并留下半修订数据。
            try:
                projector.validate(self.conn)
            except ValueError as exc:
                raise ValidationError(
                    "本操作会让已有事件无法按序重放，事务已回滚："
                    f"{exc}；若修订了被后续章节引用的数据，请同时修订后续章节。",
                    code="REPLAY_INVALID",
                    details={"error": str(exc)},
                ) from exc
            result.setdefault("idem_key", idem)
            self.conn.execute(
                "INSERT INTO command_log (cmd_id, op, idem_key, request_hash, result_json, tx_id, ts) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    cmd_id,
                    op,
                    idem,
                    fingerprint,
                    _json(result),
                    tx_id,
                    self._now_iso(),
                ),
            )
            self.conn.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            self.conn.execute("ROLLBACK")
            raise ValidationError(
                f"数据库约束失败，事务已回滚：{exc}", code="CONSTRAINT_ERROR"
            ) from exc
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

        if refresh:
            self._maybe_refresh()
        return result

    # ------------------------------------------------------------------
    # 基础读取
    # ------------------------------------------------------------------
    def _chapter_row(self, chapter_no: int):
        return self.conn.execute(
            "SELECT * FROM chapter WHERE chapter_no = ?", (int(chapter_no),)
        ).fetchone()

    def _require_chapter(self, chapter_no: int):
        row = self._chapter_row(chapter_no)
        if row is None:
            raise NotFoundError(f"章节不存在：{chapter_no}")
        return row

    def _ref_exists(self, ref_kind: str, ref_id: str) -> bool:
        if ref_kind == "note":
            return True
        table, column = _REF_TABLE[ref_kind]
        row = self.conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ?", (ref_id,)
        ).fetchone()
        return row is not None

    @staticmethod
    def _order_key(story_time: int | None, chapter_no: int, scene_seq: int) -> tuple:
        return (story_time is None, story_time or 0, int(chapter_no), int(scene_seq))

    def _min_acquire_key(self, holder_id: str, ref_kind: str, ref_id: str) -> tuple:
        rows = self.conn.execute(
            "SELECT story_time, chapter_no, scene_seq FROM belief_event "
            "WHERE holder_id=? AND ref_kind=? AND ref_id=? AND kind='acquire'",
            (holder_id, ref_kind, ref_id),
        ).fetchall()
        if not rows:
            raise ValidationError(
                f"记忆 {ref_kind}:{ref_id} 尚无 acquire，不能先写其它 belief_event",
                code="MISSING_ACQUIRE",
            )
        return min(
            self._order_key(row["story_time"], row["chapter_no"], row["scene_seq"])
            for row in rows
        )

    def _validate_belief_order(
        self, holder_id: str, ref_kind: str, ref_id: str, story_time: int | None, chapter_no: int, scene_seq: int
    ) -> None:
        min_key = self._min_acquire_key(holder_id, ref_kind, ref_id)
        new_key = self._order_key(story_time, chapter_no, scene_seq)
        if new_key < min_key:
            raise ValidationError(
                f"belief_event 的排序时点早于 acquire：{new_key} < {min_key}",
                code="BELIEF_BEFORE_ACQUIRE",
            )

    def _insert_belief_event(
        self,
        *,
        tx_id: str,
        cmd_id: str,
        op: str,
        holder_id: str,
        kind: str,
        ref_kind: str,
        ref_id: str,
        payload: dict,
        story_time: int | None,
        chapter_no: int,
        scene_seq: int,
        idem_key: str,
        actor: str,
        reason: str,
        log: bool = True,
    ) -> int:
        cursor = self.conn.execute(
            "INSERT INTO belief_event "
            "(holder_id, kind, ref_kind, ref_id, payload, story_time, chapter_no, scene_seq, idem_key, created_by, ts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                holder_id,
                kind,
                ref_kind,
                ref_id,
                _json(payload),
                story_time,
                int(chapter_no),
                int(scene_seq),
                idem_key,
                actor,
                self._now_iso(),
            ),
        )
        seq = int(cursor.lastrowid)
        if log:
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_table="belief_event",
                target_id=seq,
                before=None,
                after={
                    "holder_id": holder_id,
                    "kind": kind,
                    "ref_kind": ref_kind,
                    "ref_id": ref_id,
                    "payload": payload,
                    "story_time": story_time,
                    "chapter_no": chapter_no,
                    "scene_seq": scene_seq,
                },
                actor=actor,
                reason=reason,
            )
        return seq

    # ------------------------------------------------------------------
    # chapter / 导入 / 修订
    # ------------------------------------------------------------------
    def add_chapter(
        self,
        chapter_no: int,
        content: str = "",
        *,
        story_time_start: int | None = None,
        story_time_end: int | None = None,
        note: Any = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_chapter",
        idem_key: str | None = None,
    ) -> dict:
        chapter_no = int(chapter_no)
        digest = content_hash(content)
        params = {
            "chapter_no": chapter_no,
            "content_hash": digest,
            "story_time_start": story_time_start,
            "story_time_end": story_time_end,
            "note": note,
        }
        idem = idem_key or f"chapter:{chapter_no}:{digest}"

        def fn(tx_id: str, cmd_id: str) -> dict:
            old = self._chapter_row(chapter_no)
            backup = None
            if old is not None and old["content_hash"] != digest:
                backup = self._backup_chapter(chapter_no, old["version"], old["content"])
            version = 1 if old is None else int(old["version"]) + 1
            note_text = _json(note) if isinstance(note, dict) else note
            if old is None:
                self._insert_logged(
                    "chapter",
                    {
                        "chapter_no": chapter_no,
                        "version": version,
                        "story_time_start": story_time_start,
                        "story_time_end": story_time_end,
                        "content": content,
                        "content_hash": digest,
                        "note": note_text,
                    },
                    tx_id=tx_id,
                    cmd_id=cmd_id,
                    op="add_chapter",
                    target_id=chapter_no,
                    actor=actor,
                    reason=reason,
                )
            else:
                before = {
                    "version": old["version"],
                    "story_time_start": old["story_time_start"],
                    "story_time_end": old["story_time_end"],
                    "content_hash": old["content_hash"],
                }
                self.conn.execute(
                    "UPDATE chapter SET version=?, story_time_start=?, story_time_end=?, "
                    "content=?, content_hash=?, note=? WHERE chapter_no=?",
                    (
                        version,
                        story_time_start,
                        story_time_end,
                        content,
                        digest,
                        note_text,
                        chapter_no,
                    ),
                )
                self._ledger(
                    tx_id=tx_id,
                    cmd_id=cmd_id,
                    op="add_chapter",
                    target_table="chapter",
                    target_id=chapter_no,
                    before=before,
                    after={
                        "version": version,
                        "story_time_start": story_time_start,
                        "story_time_end": story_time_end,
                        "content_hash": digest,
                    },
                    actor=actor,
                    reason=reason,
                )
            return {
                "ok": True,
                "chapter_no": chapter_no,
                "version": version,
                "content_hash": digest,
                "revision": old is not None,
                "backup": str(backup) if backup else None,
            }

        return self._run_cmd("add_chapter", params, idem, actor, reason, fn)

    def import_chapter(
        self,
        chapter_no: int,
        content: str = "",
        *,
        source_name: str | None = None,
        title: str | None = None,
        note: Any = None,
        expected_content_hash: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str | None = None,
        idem_key: str | None = None,
        attributions: list[dict] | None = None,
    ) -> dict:
        """导入/重导一章：解析在事务外，写入计划在事务内。"""
        chapter_no = int(chapter_no)
        content = content or ""
        digest = content_hash(content)
        if expected_content_hash is not None:
            current = self._chapter_row(chapter_no)
            if current is None:
                raise NotFoundError(f"章节不存在：{chapter_no}")
            if current["content_hash"] != expected_content_hash:
                raise StaleContentError(
                    "章节内容已变化，修订被拒绝；请重新读取后再试。",
                    details={
                        "expected_hash": expected_content_hash,
                        "actual_hash": current["content_hash"],
                    },
                )
        registry = extract.known_names(self.conn)
        plan = extract.parse_chapter(content, chapter_no, registry, title=title, attributions=attributions)
        idem = idem_key or f"chapter:{chapter_no}:{digest}"
        reason_text = reason or f"导入第 {chapter_no} 章"
        params = {
            "chapter_no": chapter_no,
            "content_hash": digest,
            "source_name": source_name,
            "title": title,
            "expected_content_hash": expected_content_hash,
            "note": note,
        }
        if attributions is not None:
            params["attributions"] = attributions

        def fn(tx_id: str, cmd_id: str) -> dict:
            return self._write_plan(
                tx_id,
                cmd_id,
                "import_chapter",
                plan,
                chapter_no=chapter_no,
                content=content,
                digest=digest,
                source_name=source_name,
                note=note,
                actor=actor,
                reason=reason_text,
            )

        return self._run_cmd("import_chapter", params, idem, actor, reason_text, fn)

    def import_book(
        self,
        path: str | os.PathLike,
        *,
        actor: str = "import-book",
        reason: str | None = None,
        idem_prefix: str | None = None,
    ) -> list[dict]:
        """导入一个目录下的章节文件（按文件名数字排序；文件名无数字时按序号）。"""
        target = Path(path)
        if not target.exists():
            raise ValidationError(f"路径不存在：{target}")
        if target.is_dir():
            files = sorted(
                (
                    item
                    for item in target.iterdir()
                    if item.is_file() and item.suffix.lower() in {".md", ".markdown", ".txt"}
                ),
                key=lambda item: (_chapter_no_from_name(item.name, 10**6), item.name),
            )
        else:
            files = [target]
        if not files:
            raise ValidationError(f"目录中没有可导入的章节文件：{target}")

        results: list[dict] = []
        with self.batch():
            for index, file in enumerate(files, start=1):
                chapter_no = _chapter_no_from_name(file.name, index)
                text = file.read_text(encoding="utf-8")
                results.append(
                    self.import_chapter(
                        chapter_no,
                        text,
                        source_name=str(file),
                        actor=actor,
                        reason=reason or f"import-book {target.name} 第 {chapter_no} 章",
                        idem_key=f"{idem_prefix or 'book'}:{chapter_no}:{content_hash(text)}",
                    )
                )
        return results

    def revise_chapter(
        self,
        chapter_no: int,
        content: str,
        *,
        expected_content_hash: str | None = None,
        source_name: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "revise_chapter",
        idem_key: str | None = None,
    ) -> dict:
        return self.import_chapter(
            chapter_no,
            content,
            source_name=source_name,
            expected_content_hash=expected_content_hash,
            actor=actor,
            reason=reason,
            idem_key=idem_key,
        )

    def _backup_chapter(self, chapter_no: int, version: int, content: str) -> Path | None:
        if self.backup_dir is None:
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        target = self.backup_dir / f"ch{chapter_no:03d}.v{version}.md"
        if target.exists():
            return target
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(content or "", encoding="utf-8")
        os.replace(tmp, target)
        return target

    def _note_for_plan(self, plan: dict, note: Any) -> str:
        payload: dict = {
            "extraction": plan.get("extraction", "partial"),
            "title": plan.get("title"),
            "story_time_start": plan.get("story_time_start"),
            "story_time_end": plan.get("story_time_end"),
        }
        if note is not None:
            payload["custom"] = note
        return _json(payload)

    def _write_plan(
        self,
        tx_id: str,
        cmd_id: str,
        op: str,
        plan: dict,
        *,
        chapter_no: int,
        content: str,
        digest: str,
        source_name: str | None,
        note: Any,
        actor: str,
        reason: str,
    ) -> dict:
        old = self._chapter_row(chapter_no)
        backup_path = None
        if old is not None and old["content_hash"] != digest:
            backup_path = self._backup_chapter(chapter_no, old["version"], old["content"])

        # 1. 删除该章旧的抽取结果（修订：不保留已移除的告知/断言/事件）。
        removed: dict[str, int] = {}
        event_ids = [
            row["event_id"]
            for row in self.conn.execute(
                "SELECT event_id FROM event WHERE chapter_no=?", (chapter_no,)
            ).fetchall()
        ]
        if event_ids:
            marks = ",".join("?" for _ in event_ids)
            cursor = self.conn.execute(
                f"DELETE FROM participation WHERE event_id IN ({marks})", event_ids
            )
            removed["participation"] = max(0, cursor.rowcount)
        statements = (
            ("assertion", "assertion_id", "DELETE FROM assertion WHERE chapter_no=?"),
            ("world_fact", "fact_id", "DELETE FROM world_fact WHERE chapter_no=?"),
            ("event", "event_id", "DELETE FROM event WHERE chapter_no=?"),
            ("acquisition", "acq_id", "DELETE FROM acquisition WHERE chapter_no=?"),
            ("relation_truth", "relation_id", "DELETE FROM relation_truth WHERE evidence_chapter=?"),
            ("promise", "promise_id", "DELETE FROM promise WHERE evidence_chapter=?"),
            ("belief_event", "seq", "DELETE FROM belief_event WHERE chapter_no=?"),
        )
        for name, key, sql in statements:
            count = self.conn.execute(
                f"SELECT COUNT(*) AS n FROM {name} WHERE "
                + ("chapter_no=?" if name != "relation_truth" and name != "promise" else "evidence_chapter=?"),
                (chapter_no,),
            ).fetchone()["n"]
            self.conn.execute(sql, (chapter_no,))
            removed[name] = int(count)

        # 2. 章节行：版本 +1（仅备份标记），正文与 note 更新。
        old_version = int(old["version"]) if old is not None else 1
        version = 1 if old is None else old_version + 1
        note_text = self._note_for_plan(plan, note)
        if old is None:
            self._insert_logged(
                "chapter",
                {
                    "chapter_no": chapter_no,
                    "version": version,
                    "story_time_start": plan.get("story_time_start"),
                    "story_time_end": plan.get("story_time_end"),
                    "content": content,
                    "content_hash": digest,
                    "note": note_text,
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=chapter_no,
                actor=actor,
                reason=reason,
            )
        else:
            self.conn.execute(
                "UPDATE chapter SET version=?, story_time_start=?, story_time_end=?, "
                "content=?, content_hash=?, note=? WHERE chapter_no=?",
                (
                    version,
                    plan.get("story_time_start"),
                    plan.get("story_time_end"),
                    content,
                    digest,
                    note_text,
                    chapter_no,
                ),
            )
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_table="chapter",
                target_id=chapter_no,
                before={"version": old_version, "content_hash": old["content_hash"]},
                after={
                    "version": version,
                    "content_hash": digest,
                    "removed": removed,
                    "source": source_name,
                },
                actor=actor,
                reason=reason,
            )

        counts = {
            "characters": 0,
            "facts": 0,
            "events": 0,
            "participations": 0,
            "assertions": 0,
            "acquisitions": 0,
            "relations": 0,
            "statuses": 0,
            "promises": 0,
            "beliefs": 0,
            "recalls": 0,
        }

        # 3. 角色资料（upsert；names 等全局字段以最新章节为准）。
        for character in plan.get("characters", []):
            self._upsert_character(character, tx_id=tx_id, cmd_id=cmd_id, op=op, actor=actor, reason=reason)
            counts["characters"] += 1

        # 4. 世界真值 / 事件 / 参与 / 断言 / 关系 / 承诺。
        for fact in plan.get("facts", []):
            self._insert_logged(
                "world_fact",
                {
                    "fact_id": fact["fact_id"],
                    "subject": fact["subject"],
                    "predicate": fact["predicate"],
                    "object": fact["object"],
                    "prop_key": fact["prop_key"],
                    "story_time": fact["story_time"],
                    "chapter_no": fact["chapter_no"],
                    "superseded_by": fact["superseded_by"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=fact["fact_id"],
                actor=actor,
                reason=reason,
            )
            counts["facts"] += 1

        for event in plan.get("events", []):
            self._insert_logged(
                "event",
                {
                    "event_id": event["event_id"],
                    "chapter_no": event["chapter_no"],
                    "story_time": event["story_time"],
                    "summary": event["summary"],
                    "location": event["location"],
                    "props": _json(event["props"]),
                    "superseded_by": event["superseded_by"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=event["event_id"],
                actor=actor,
                reason=reason,
            )
            counts["events"] += 1

        for participation in plan.get("participations", []):
            if not self._ref_exists("event", participation["event_id"]):
                raise ValidationError(f"participation 引用的事件不存在：{participation['event_id']}")
            self._insert_logged(
                "participation",
                {
                    "event_id": participation["event_id"],
                    "char_id": participation["char_id"],
                    "role": participation["role"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=f"{participation['event_id']}:{participation['char_id']}",
                actor=actor,
                reason=reason,
            )
            counts["participations"] += 1

        for assertion in plan.get("assertions", []):
            self._insert_logged(
                "assertion",
                {
                    "assertion_id": assertion["assertion_id"],
                    "speaker_id": assertion["speaker_id"],
                    "channel": assertion["channel"],
                    "proposition": assertion["proposition"],
                    "props": _json(assertion["props"]),
                    "intent": assertion["intent"],
                    "author_explained": int(assertion["author_explained"]),
                    "author_note": assertion["author_note"],
                    "audience_ids": _json(assertion["audience_ids"])
                    if assertion["audience_ids"]
                    else None,
                    "story_time": assertion["story_time"],
                    "chapter_no": assertion["chapter_no"],
                    "scene_seq": assertion["scene_seq"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=assertion["assertion_id"],
                actor=actor,
                reason=reason,
            )
            counts["assertions"] += 1

        for relation in plan.get("relations", []):
            self._insert_logged(
                "relation_truth",
                {
                    "relation_id": relation["relation_id"],
                    "from_id": relation["from_id"],
                    "to_id": relation["to_id"],
                    "type": relation["type"],
                    "attitude": relation["attitude"],
                    "since_story_time": relation["since_story_time"],
                    "evidence_chapter": relation["evidence_chapter"],
                    "evidence_quote": relation["evidence_quote"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=relation["relation_id"],
                actor=actor,
                reason=reason,
            )
            counts["relations"] += 1

        for promise in plan.get("promises", []):
            self._insert_logged(
                "promise",
                {
                    "promise_id": promise["promise_id"],
                    "promisor_id": promise["promisor_id"],
                    "promisee_id": promise["promisee_id"],
                    "content": promise["content"],
                    "props": _json(promise["props"]),
                    "deadline_chapter": promise["deadline_chapter"],
                    "deadline_story_time": promise["deadline_story_time"],
                    "status": promise["status"],
                    "evidence_chapter": promise["evidence_chapter"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=promise["promise_id"],
                actor=actor,
                reason=reason,
            )
            counts["promises"] += 1

        for status in plan.get("statuses", []):
            profile = self.conn.execute(
                "SELECT * FROM character_profile WHERE char_id=?",
                (status["char_id"],),
            ).fetchone()
            if profile is None:
                raise ValidationError(f"status 指向的角色不存在：{status['char_id']}")
            self.conn.execute(
                "UPDATE character_profile SET status=?, status_chapter=? WHERE char_id=?",
                (status["status"], status["chapter_no"], status["char_id"]),
            )
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_table="character_profile",
                target_id=status["char_id"],
                before={"status": profile["status"], "status_chapter": profile["status_chapter"]},
                after={"status": status["status"], "status_chapter": status["chapter_no"]},
                actor=actor,
                reason=reason,
            )
            counts["statuses"] += 1

        # 5. 获取路径：acquisition 行 + 同事务 acquire 事件。
        for acquisition in plan.get("acquisitions", []):
            if not self._ref_exists(acquisition["ref_kind"], acquisition["ref_id"]):
                raise ValidationError(
                    f"acquisition 引用的对象不存在：{acquisition['ref_kind']}:{acquisition['ref_id']}"
                )
            exempt = bool(acquisition["exempt"])
            init_s = decay.initial_stability(
                acquisition["ref_kind"], acquisition["source"], exempt=exempt
            )
            init_d = decay.initial_difficulty(acquisition["intimacy"])
            self._insert_logged(
                "acquisition",
                {
                    "acq_id": acquisition["acq_id"],
                    "holder_id": acquisition["holder_id"],
                    "ref_kind": acquisition["ref_kind"],
                    "ref_id": acquisition["ref_id"],
                    "source": acquisition["source"],
                    "told_by_id": acquisition["told_by_id"],
                    "scope": acquisition["scope"],
                    "visible_props": _json(acquisition["visible_props"]),
                    "confidence": acquisition["confidence"],
                    "story_time": acquisition["story_time"],
                    "chapter_no": acquisition["chapter_no"],
                    "scene_seq": acquisition["scene_seq"],
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=acquisition["acq_id"],
                actor=actor,
                reason=reason,
            )
            self._insert_belief_event(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                holder_id=acquisition["holder_id"],
                kind="acquire",
                ref_kind=acquisition["ref_kind"],
                ref_id=acquisition["ref_id"],
                payload={
                    "acq_id": acquisition["acq_id"],
                    "source": acquisition["source"],
                    "scope": acquisition["scope"],
                    "visible_props": acquisition["visible_props"],
                    "confidence": acquisition["confidence"],
                    "init_S": init_s,
                    "init_D": init_d,
                    "init_exempt": exempt,
                },
                story_time=acquisition["story_time"],
                chapter_no=chapter_no,
                scene_seq=acquisition["scene_seq"],
                idem_key=f"{cmd_id}:acquire:{acquisition['acq_id']}",
                actor=actor,
                reason=reason,
            )
            counts["acquisitions"] += 1

        # 6. 后续信念事件（revise/distort/exempt/suppress），必须晚于 acquire。
        for index, belief in enumerate(plan.get("beliefs", [])):
            self._validate_belief_order(
                belief["holder_id"],
                belief["ref_kind"],
                belief["ref_id"],
                belief["story_time"],
                belief["chapter_no"],
                belief["scene_seq"],
            )
            self._insert_belief_event(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                holder_id=belief["holder_id"],
                kind=belief["kind"],
                ref_kind=belief["ref_kind"],
                ref_id=belief["ref_id"],
                payload=belief["payload"],
                story_time=belief["story_time"],
                chapter_no=belief["chapter_no"],
                scene_seq=belief["scene_seq"],
                idem_key=f"{cmd_id}:belief:{index}",
                actor=actor,
                reason=reason,
            )
            counts["beliefs"] += 1

        # 7. recall 事件（导入是剧本事实，不重判挂钟冷却；冷却只在 recall API）。
        for index, recall in enumerate(plan.get("recalls", [])):
            self._validate_belief_order(
                recall["holder_id"],
                recall["ref_kind"],
                recall["ref_id"],
                recall["story_time"],
                recall["chapter_no"],
                recall["scene_seq"],
            )
            self._insert_belief_event(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                holder_id=recall["holder_id"],
                kind="recall",
                ref_kind=recall["ref_kind"],
                ref_id=recall["ref_id"],
                payload={"rating": recall["rating"], "policy_version": POLICY_VERSION},
                story_time=recall["story_time"],
                chapter_no=recall["chapter_no"],
                scene_seq=recall["scene_seq"],
                idem_key=f"{cmd_id}:recall:{index}",
                actor=actor,
                reason=reason,
            )
            counts["recalls"] += 1

        return {
            "ok": True,
            "chapter_no": chapter_no,
            "version": version,
            "content_hash": digest,
            "revision": old is not None,
            "backup": str(backup_path) if backup_path else None,
            "source": source_name,
            "extraction": plan.get("extraction", "partial"),
            "title": plan.get("title"),
            "story_time_start": plan.get("story_time_start"),
            "story_time_end": plan.get("story_time_end"),
            "counts": counts,
            "removed": removed,
        }

    def _upsert_character(
        self,
        character: dict,
        *,
        tx_id: str,
        cmd_id: str,
        op: str,
        actor: str,
        reason: str,
    ) -> None:
        char_id = character["char_id"]
        existing = self.conn.execute(
            "SELECT * FROM character_profile WHERE char_id=?", (char_id,)
        ).fetchone()
        names = _json(character["names"])
        if existing is None:
            self._insert_logged(
                "character_profile",
                {
                    "char_id": char_id,
                    "names": names,
                    "age": character["age"],
                    "age_basis_story_time": character["age_basis_story_time"],
                    "identity": character["identity"],
                    "tier": character["tier"],
                    "voice": character["voice"],
                    "status": character["status"] or "alive",
                    "status_chapter": None,
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op=op,
                target_id=char_id,
                actor=actor,
                reason=reason,
            )
            return
        before = {
            "names": existing["names"],
            "identity": existing["identity"],
            "tier": existing["tier"],
            "status": existing["status"],
        }
        self.conn.execute(
            "UPDATE character_profile SET names=?, age=?, age_basis_story_time=?, identity=?, "
            "tier=?, voice=?, status=? WHERE char_id=?",
            (
                names,
                character["age"] if character["age"] is not None else existing["age"],
                character["age_basis_story_time"]
                if character["age_basis_story_time"] is not None
                else existing["age_basis_story_time"],
                character["identity"] if character["identity"] is not None else existing["identity"],
                character["tier"] or existing["tier"],
                character["voice"] if character["voice"] is not None else existing["voice"],
                character["status"] or existing["status"],
                char_id,
            ),
        )
        self._ledger(
            tx_id=tx_id,
            cmd_id=cmd_id,
            op=op,
            target_table="character_profile",
            target_id=char_id,
            before=before,
            after={"names": names, "tier": character["tier"], "status": character["status"]},
            actor=actor,
            reason=reason,
        )

    # ------------------------------------------------------------------
    # 细粒度写入 API（全部带统一幂等与账本）
    # ------------------------------------------------------------------
    def add_world_fact(
        self,
        *,
        subject: str,
        predicate: str,
        object: str,
        prop_key: str,
        chapter_no: int,
        story_time: int | None = None,
        fact_id: str | None = None,
        superseded_by: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_world_fact",
        idem_key: str | None = None,
    ) -> dict:
        fact_id = fact_id or f"wf_{uuid.uuid4().hex[:12]}"
        params = {
            "fact_id": fact_id,
            "subject": subject,
            "predicate": predicate,
            "object": object,
            "prop_key": prop_key,
            "story_time": story_time,
            "chapter_no": int(chapter_no),
            "superseded_by": superseded_by,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            self._insert_logged(
                "world_fact",
                dict(params),
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_world_fact",
                target_id=fact_id,
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "fact_id": fact_id}

        return self._run_cmd("add_world_fact", params, idem_key, actor, reason, fn)

    def add_assertion(
        self,
        *,
        chapter_no: int,
        proposition: str,
        speaker_id: str | None = None,
        channel: str = "speech",
        props: list[str] | None = None,
        intent: str = "claim",
        author_explained: bool = False,
        author_note: str | None = None,
        audience_ids: list[str] | None = None,
        story_time: int | None = None,
        scene_seq: int = 1,
        assertion_id: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_assertion",
        idem_key: str | None = None,
    ) -> dict:
        if channel not in _CHANNELS:
            raise ValidationError(f"未知 channel：{channel}")
        if intent not in _INTENTS:
            raise ValidationError(f"未知 intent：{intent}")
        assertion_id = assertion_id or f"a_{uuid.uuid4().hex[:12]}"
        params = {
            "assertion_id": assertion_id,
            "chapter_no": int(chapter_no),
            "proposition": proposition,
            "speaker_id": speaker_id,
            "channel": channel,
            "props": list(props or []),
            "intent": intent,
            "author_explained": bool(author_explained),
            "author_note": author_note,
            "audience_ids": list(audience_ids) if audience_ids else None,
            "story_time": story_time,
            "scene_seq": int(scene_seq),
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            self._insert_logged(
                "assertion",
                {
                    **params,
                    "props": _json(params["props"]),
                    "author_explained": 1 if author_explained else 0,
                    "audience_ids": _json(audience_ids) if audience_ids else None,
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_assertion",
                target_id=assertion_id,
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "assertion_id": assertion_id}

        return self._run_cmd("add_assertion", params, idem_key, actor, reason, fn)

    def add_event(
        self,
        *,
        chapter_no: int,
        summary: str,
        story_time: int | None = None,
        location: str | None = None,
        props: list[str] | None = None,
        event_id: str | None = None,
        superseded_by: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_event",
        idem_key: str | None = None,
    ) -> dict:
        event_id = event_id or f"e_{uuid.uuid4().hex[:12]}"
        params = {
            "event_id": event_id,
            "chapter_no": int(chapter_no),
            "summary": summary,
            "story_time": story_time,
            "location": location,
            "props": list(props or []),
            "superseded_by": superseded_by,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            self._insert_logged(
                "event",
                {
                    **params,
                    "props": _json(params["props"]),
                },
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_event",
                target_id=event_id,
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "event_id": event_id}

        return self._run_cmd("add_event", params, idem_key, actor, reason, fn)

    def add_participation(
        self,
        *,
        event_id: str,
        char_id: str,
        role: str = "witness",
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_participation",
        idem_key: str | None = None,
    ) -> dict:
        if role not in _ROLES:
            raise ValidationError(f"未知 participation role：{role}")
        params = {"event_id": event_id, "char_id": char_id, "role": role}

        def fn(tx_id: str, cmd_id: str) -> dict:
            if not self._ref_exists("event", event_id):
                raise NotFoundError(f"事件不存在：{event_id}")
            self._insert_logged(
                "participation",
                dict(params),
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_participation",
                target_id=f"{event_id}:{char_id}",
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "event_id": event_id, "char_id": char_id, "role": role}

        return self._run_cmd("add_participation", params, idem_key, actor, reason, fn)

    def _insert_acquisition(
        self,
        *,
        tx_id: str,
        cmd_id: str,
        op: str,
        acq_id: str,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        source: str,
        scope: str,
        visible_props: list[str],
        confidence: float,
        story_time: int | None,
        chapter_no: int,
        scene_seq: int,
        told_by_id: str | None,
        exempt: bool,
        intimacy: float | None,
        actor: str,
        reason: str,
    ) -> tuple[str, int, float, float]:
        init_s = decay.initial_stability(ref_kind, source, exempt=exempt)
        init_d = decay.initial_difficulty(intimacy)
        self._insert_logged(
            "acquisition",
            {
                "acq_id": acq_id,
                "holder_id": holder_id,
                "ref_kind": ref_kind,
                "ref_id": ref_id,
                "source": source,
                "told_by_id": told_by_id,
                "scope": scope,
                "visible_props": _json(visible_props),
                "confidence": float(confidence),
                "story_time": story_time,
                "chapter_no": chapter_no,
                "scene_seq": scene_seq,
            },
            tx_id=tx_id,
            cmd_id=cmd_id,
            op=op,
            target_id=acq_id,
            actor=actor,
            reason=reason,
        )
        seq = self._insert_belief_event(
            tx_id=tx_id,
            cmd_id=cmd_id,
            op=op,
            holder_id=holder_id,
            kind="acquire",
            ref_kind=ref_kind,
            ref_id=ref_id,
            payload={
                "acq_id": acq_id,
                "source": source,
                "scope": scope,
                "visible_props": list(visible_props),
                "confidence": float(confidence),
                "init_S": init_s,
                "init_D": init_d,
                "init_exempt": exempt,
            },
            story_time=story_time,
            chapter_no=chapter_no,
            scene_seq=scene_seq,
            idem_key=f"{cmd_id}:acquire:{acq_id}",
            actor=actor,
            reason=reason,
        )
        return acq_id, seq, init_s, init_d

    def add_acquisition(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        chapter_no: int,
        source: str = "told",
        scope: str = "partial",
        visible_props: list[str] | None = None,
        confidence: float = 0.8,
        story_time: int | None = None,
        scene_seq: int = 1,
        told_by_id: str | None = None,
        exempt: bool = False,
        intimacy: float | None = None,
        acq_id: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_acquisition",
        idem_key: str | None = None,
    ) -> dict:
        if source not in _SOURCES:
            raise ValidationError(f"未知 source：{source}")
        if scope not in _SCOPES:
            raise ValidationError(f"未知 scope：{scope}")
        if ref_kind not in _REF_TABLE and ref_kind != "note":
            raise ValidationError(f"未知 ref_kind：{ref_kind}")
        acq_id = acq_id or f"q_{uuid.uuid4().hex[:12]}"
        params = {
            "acq_id": acq_id,
            "holder_id": holder_id,
            "ref_kind": ref_kind,
            "ref_id": ref_id,
            "chapter_no": int(chapter_no),
            "source": source,
            "scope": scope,
            "visible_props": list(visible_props or []),
            "confidence": float(confidence),
            "story_time": story_time,
            "scene_seq": int(scene_seq),
            "told_by_id": told_by_id,
            "exempt": bool(exempt),
            "intimacy": intimacy,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            if not self._ref_exists(ref_kind, ref_id):
                raise NotFoundError(f"引用对象不存在：{ref_kind}:{ref_id}")
            _acq, seq, init_s, init_d = self._insert_acquisition(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_acquisition",
                acq_id=acq_id,
                holder_id=holder_id,
                ref_kind=ref_kind,
                ref_id=ref_id,
                source=source,
                scope=scope,
                visible_props=list(visible_props or []),
                confidence=float(confidence),
                story_time=story_time,
                chapter_no=int(chapter_no),
                scene_seq=int(scene_seq),
                told_by_id=told_by_id,
                exempt=bool(exempt),
                intimacy=intimacy,
                actor=actor,
                reason=reason,
            )
            return {
                "ok": True,
                "acq_id": acq_id,
                "belief_seq": seq,
                "init_S": init_s,
                "init_D": init_d,
            }

        return self._run_cmd("add_acquisition", params, idem_key, actor, reason, fn)

    def add_relation(
        self,
        *,
        from_id: str,
        to_id: str,
        type: str,
        attitude: int | None = None,
        since_story_time: int | None = None,
        evidence_chapter: int | None = None,
        evidence_quote: str | None = None,
        relation_id: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_relation",
        idem_key: str | None = None,
    ) -> dict:
        relation_id = relation_id or f"r_{uuid.uuid4().hex[:12]}"
        params = {
            "relation_id": relation_id,
            "from_id": from_id,
            "to_id": to_id,
            "type": type,
            "attitude": attitude,
            "since_story_time": since_story_time,
            "evidence_chapter": evidence_chapter,
            "evidence_quote": evidence_quote,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._insert_logged(
                "relation_truth",
                dict(params),
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_relation",
                target_id=relation_id,
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "relation_id": relation_id}

        return self._run_cmd("add_relation", params, idem_key, actor, reason, fn)

    def set_character_status(
        self,
        *,
        char_id: str,
        status: str,
        chapter_no: int,
        actor: str = DEFAULT_ACTOR,
        reason: str = "set_character_status",
        idem_key: str | None = None,
    ) -> dict:
        if status not in _STATUSES:
            raise ValidationError(f"未知 status：{status}")
        params = {"char_id": char_id, "status": status, "chapter_no": int(chapter_no)}

        def fn(tx_id: str, cmd_id: str) -> dict:
            profile = self.conn.execute(
                "SELECT * FROM character_profile WHERE char_id=?", (char_id,)
            ).fetchone()
            if profile is None:
                raise NotFoundError(f"角色不存在：{char_id}")
            self.conn.execute(
                "UPDATE character_profile SET status=?, status_chapter=? WHERE char_id=?",
                (status, int(chapter_no), char_id),
            )
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="set_character_status",
                target_table="character_profile",
                target_id=char_id,
                before={"status": profile["status"], "status_chapter": profile["status_chapter"]},
                after={"status": status, "status_chapter": int(chapter_no)},
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "char_id": char_id, "status": status}

        return self._run_cmd("set_character_status", params, idem_key, actor, reason, fn)

    def add_promise(
        self,
        *,
        promisor_id: str,
        content: str,
        promisee_id: str | None = None,
        props: list[str] | None = None,
        deadline_chapter: int | None = None,
        deadline_story_time: int | None = None,
        status: str = "open",
        evidence_chapter: int | None = None,
        promise_id: str | None = None,
        actor: str = DEFAULT_ACTOR,
        reason: str = "add_promise",
        idem_key: str | None = None,
    ) -> dict:
        if status not in _PROMISE_STATUSES:
            raise ValidationError(f"未知 promise status：{status}")
        promise_id = promise_id or f"p_{uuid.uuid4().hex[:12]}"
        params = {
            "promise_id": promise_id,
            "promisor_id": promisor_id,
            "promisee_id": promisee_id,
            "content": content,
            "props": list(props or []),
            "deadline_chapter": deadline_chapter,
            "deadline_story_time": deadline_story_time,
            "status": status,
            "evidence_chapter": evidence_chapter,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._insert_logged(
                "promise",
                {**params, "props": _json(params["props"])},
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_promise",
                target_id=promise_id,
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "promise_id": promise_id}

        return self._run_cmd("add_promise", params, idem_key, actor, reason, fn)

    def _normalize_payload(self, kind: str, holder_id: str, ref_kind: str, ref_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValidationError("payload 必须是 JSON 对象")
        if kind == "acquire":
            acq_id = payload.get("acq_id")
            if not acq_id:
                raise ValidationError("acquire payload 必须含 acq_id")
            row = self.conn.execute(
                "SELECT * FROM acquisition WHERE acq_id=?", (acq_id,)
            ).fetchone()
            if row is None:
                raise ValidationError(f"acq_id 对账失败，acquisition 不存在：{acq_id}")
            if row["holder_id"] != holder_id or row["ref_kind"] != ref_kind or row["ref_id"] != ref_id:
                raise ValidationError("acquire payload 的 acq_id 与 holder/ref 不一致")
            visible = _loads(row["visible_props"], []) or []
            return {
                "acq_id": acq_id,
                "source": row["source"],
                "scope": row["scope"],
                "visible_props": visible,
                "confidence": float(row["confidence"]),
                "init_S": float(
                    payload.get(
                        "init_S",
                        decay.initial_stability(ref_kind, row["source"], exempt=bool(payload.get("init_exempt"))),
                    )
                ),
                "init_D": float(
                    payload.get(
                        "init_D",
                        decay.initial_difficulty(payload.get("intimacy")),
                    )
                ),
                "init_exempt": bool(payload.get("init_exempt")),
            }
        if kind == "revise":
            if not payload.get("belief"):
                raise ValidationError("revise payload 必须含 belief")
            out = {"belief": payload["belief"]}
            if payload.get("confidence") is not None:
                out["confidence"] = float(payload["confidence"])
            return out
        if kind == "distort":
            if not payload.get("belief") or not payload.get("distortion"):
                raise ValidationError("distort payload 必须含 belief 与 distortion")
            out = {"belief": payload["belief"], "distortion": payload["distortion"]}
            if payload.get("confidence") is not None:
                out["confidence"] = float(payload["confidence"])
            return out
        if kind in ("exempt", "suppress"):
            if "enabled" not in payload:
                raise ValidationError(f"{kind} payload 必须含 enabled")
            return {"enabled": bool(payload["enabled"])}
        if kind == "recall":
            rating = payload.get("rating")
            if rating not in {"good", "hard"}:
                raise ValidationError("recall payload.rating 只能是 good/hard")
            return {"rating": rating, "policy_version": payload.get("policy_version", POLICY_VERSION)}
        raise ValidationError(f"未知 belief_event kind：{kind}")

    def add_belief_event(
        self,
        *,
        holder_id: str,
        kind: str,
        ref_kind: str,
        ref_id: str,
        payload: dict,
        chapter_no: int,
        story_time: int | None = None,
        scene_seq: int = 1,
        actor: str = DEFAULT_ACTOR,
        reason: str | None = None,
        idem_key: str | None = None,
    ) -> dict:
        if kind not in _KINDS:
            raise ValidationError(f"未知 belief_event kind：{kind}")
        reason = reason or f"add_belief_event:{kind}"
        params = {
            "holder_id": holder_id,
            "kind": kind,
            "ref_kind": ref_kind,
            "ref_id": ref_id,
            "payload": payload,
            "chapter_no": int(chapter_no),
            "story_time": story_time,
            "scene_seq": int(scene_seq),
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            normalized = self._normalize_payload(kind, holder_id, ref_kind, ref_id, payload)
            if kind != "acquire":
                self._validate_belief_order(
                    holder_id, ref_kind, ref_id, story_time, int(chapter_no), int(scene_seq)
                )
            seq = self._insert_belief_event(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="add_belief_event",
                holder_id=holder_id,
                kind=kind,
                ref_kind=ref_kind,
                ref_id=ref_id,
                payload=normalized,
                story_time=story_time,
                chapter_no=int(chapter_no),
                scene_seq=int(scene_seq),
                idem_key=f"{cmd_id}:event",
                actor=actor,
                reason=reason,
            )
            return {"ok": True, "kind": kind, "seq": seq, "payload": normalized}

        return self._run_cmd("add_belief_event", params, idem_key, actor, reason, fn)

    def revise_belief(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        belief: str,
        chapter_no: int,
        confidence: float | None = None,
        story_time: int | None = None,
        scene_seq: int = 1,
        actor: str = DEFAULT_ACTOR,
        reason: str = "revise_belief",
        idem_key: str | None = None,
    ) -> dict:
        payload: dict = {"belief": belief}
        if confidence is not None:
            payload["confidence"] = confidence
        return self.add_belief_event(
            holder_id=holder_id,
            kind="revise",
            ref_kind=ref_kind,
            ref_id=ref_id,
            payload=payload,
            chapter_no=chapter_no,
            story_time=story_time,
            scene_seq=scene_seq,
            actor=actor,
            reason=reason,
            idem_key=idem_key,
        )

    def distort_belief(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        belief: str,
        distortion: str,
        chapter_no: int,
        story_time: int | None = None,
        scene_seq: int = 1,
        actor: str = DEFAULT_ACTOR,
        reason: str = "distort_belief",
        idem_key: str | None = None,
    ) -> dict:
        return self.add_belief_event(
            holder_id=holder_id,
            kind="distort",
            ref_kind=ref_kind,
            ref_id=ref_id,
            payload={"belief": belief, "distortion": distortion},
            chapter_no=chapter_no,
            story_time=story_time,
            scene_seq=scene_seq,
            actor=actor,
            reason=reason,
            idem_key=idem_key,
        )

    def set_suppress(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        enabled: bool,
        chapter_no: int,
        story_time: int | None = None,
        scene_seq: int = 1,
        actor: str = DEFAULT_ACTOR,
        reason: str = "set_suppress",
        idem_key: str | None = None,
    ) -> dict:
        return self.add_belief_event(
            holder_id=holder_id,
            kind="suppress",
            ref_kind=ref_kind,
            ref_id=ref_id,
            payload={"enabled": bool(enabled)},
            chapter_no=chapter_no,
            story_time=story_time,
            scene_seq=scene_seq,
            actor=actor,
            reason=reason,
            idem_key=idem_key,
        )

    def set_exempt(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        enabled: bool,
        chapter_no: int,
        story_time: int | None = None,
        scene_seq: int = 1,
        actor: str = DEFAULT_ACTOR,
        reason: str = "set_exempt",
        idem_key: str | None = None,
    ) -> dict:
        return self.add_belief_event(
            holder_id=holder_id,
            kind="exempt",
            ref_kind=ref_kind,
            ref_id=ref_id,
            payload={"enabled": bool(enabled)},
            chapter_no=chapter_no,
            story_time=story_time,
            scene_seq=scene_seq,
            actor=actor,
            reason=reason,
            idem_key=idem_key,
        )

    def recall(
        self,
        *,
        holder_id: str,
        ref_kind: str,
        ref_id: str,
        rating: str,
        chapter_no: int,
        story_time: int | None = None,
        scene_seq: int = 1,
        policy_version: str = POLICY_VERSION,
        actor: str = DEFAULT_ACTOR,
        reason: str = "recall",
        idem_key: str | None = None,
    ) -> dict:
        if rating not in {"good", "hard"}:
            raise ValidationError("rating 只能是 good/hard")
        params = {
            "holder_id": holder_id,
            "ref_kind": ref_kind,
            "ref_id": ref_id,
            "rating": rating,
            "chapter_no": int(chapter_no),
            "story_time": story_time,
            "scene_seq": int(scene_seq),
            "policy_version": policy_version,
        }

        def fn(tx_id: str, cmd_id: str) -> dict:
            self._require_chapter(chapter_no)
            # 冷却：按挂钟；拒绝不落事件，但仍写 command_log（由 _run_cmd 统一完成）。
            last = self.conn.execute(
                "SELECT ts FROM belief_event WHERE holder_id=? AND ref_kind=? AND ref_id=? "
                "AND kind='recall' ORDER BY seq DESC LIMIT 1",
                (holder_id, ref_kind, ref_id),
            ).fetchone()
            if last is not None and self.cooldown_seconds > 0:
                last_at = _parse_ts(last["ts"])
                expires = last_at + timedelta(seconds=self.cooldown_seconds)
                if self.now() < expires:
                    return {
                        "ok": False,
                        "code": "COOLDOWN",
                        "holder_id": holder_id,
                        "ref_kind": ref_kind,
                        "ref_id": ref_id,
                        "rating": rating,
                        "last_recall_at": last["ts"],
                        "expires_at": expires.isoformat(),
                    }
            self._validate_belief_order(
                holder_id, ref_kind, ref_id, story_time, int(chapter_no), int(scene_seq)
            )
            seq = self._insert_belief_event(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="recall",
                holder_id=holder_id,
                kind="recall",
                ref_kind=ref_kind,
                ref_id=ref_id,
                payload={"rating": rating, "policy_version": policy_version},
                story_time=story_time,
                chapter_no=int(chapter_no),
                scene_seq=int(scene_seq),
                idem_key=f"{cmd_id}:recall",
                actor=actor,
                reason=reason,
            )
            units = projector.replay_holder_until(
                self.conn, holder_id, int(chapter_no), int(scene_seq), seq
            )
            unit = units.get((ref_kind, ref_id))
            state = projector.unit_state(unit, story_time) if unit else None
            return {
                "ok": True,
                "seq": seq,
                "holder_id": holder_id,
                "ref_kind": ref_kind,
                "ref_id": ref_id,
                "rating": rating,
                "state": state,
            }

        return self._run_cmd("recall", params, idem_key, actor, reason, fn)

    # ------------------------------------------------------------------
    # 整本重算 / 重新检查
    # ------------------------------------------------------------------
    def rebuild_mind(
        self,
        holder_id: str | None = None,
        from_seq: int = 0,
        *,
        actor: str = DEFAULT_ACTOR,
        reason: str = "rebuild_mind",
        idem_key: str | None = None,
    ) -> dict:
        params = {"holder_id": holder_id, "from_seq": int(from_seq)}

        def fn(tx_id: str, cmd_id: str) -> dict:
            if holder_id is not None:
                units = projector.replay_holder(self.conn, holder_id, int(from_seq))
                count = projector.replace_holder_units(self.conn, holder_id, units)
                holder_ids = [holder_id]
            else:
                info = projector.refresh(self.conn)
                count = info["units"]
                holder_ids = info["holder_ids"]
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="rebuild_mind",
                target_table="memory_unit",
                target_id=holder_id or "*",
                before=None,
                after={"holders": holder_ids, "units": count, "from_seq": int(from_seq)},
                actor=actor,
                reason=reason,
            )
            return {
                "ok": True,
                "holders": holder_ids,
                "units": count,
                "from_seq": int(from_seq),
            }

        return self._run_cmd("rebuild_mind", params, idem_key, actor, reason, fn, refresh=False)

    def revalidate(
        self,
        *,
        actor: str = DEFAULT_ACTOR,
        reason: str = "revalidate",
        idem_key: str | None = None,
    ) -> dict:
        params = {"scope": "all"}

        def fn(tx_id: str, cmd_id: str) -> dict:
            info = projector.refresh(self.conn)
            chapters = [
                int(row["chapter_no"])
                for row in self.conn.execute(
                    "SELECT chapter_no FROM chapter ORDER BY chapter_no"
                ).fetchall()
            ]
            verdicts: dict[int, str] = {}
            for chapter_no in chapters:
                verdicts[chapter_no] = checkers.run_check(self, chapter_no)["verdict"]
            self._ledger(
                tx_id=tx_id,
                cmd_id=cmd_id,
                op="revalidate",
                target_table="memory_unit",
                target_id="*",
                before=None,
                after={"holders": info["holder_ids"], "units": info["units"], "chapters": verdicts},
                actor=actor,
                reason=reason,
            )
            return {
                "ok": True,
                "holders": info["holder_ids"],
                "units": info["units"],
                "chapters": verdicts,
            }

        return self._run_cmd("revalidate", params, idem_key, actor, reason, fn, refresh=False)

    # ------------------------------------------------------------------
    # 只读 API
    # ------------------------------------------------------------------
    def check(self, chapter_no: int) -> dict:
        return checkers.run_check(self, int(chapter_no))

    def view_god(self, chapter_no: int) -> dict:
        from . import views

        return views.view_god(self, int(chapter_no))

    def view_character(
        self, char_id: str, chapter_no: int, at_scene_seq: int | None = None
    ) -> dict:
        from . import views

        return views.view_character(self, char_id, int(chapter_no), at_scene_seq)

    def diff(self, chapter_no: int, char_id: str) -> dict:
        from . import views

        return views.diff(self, int(chapter_no), char_id)

    def recall_candidates(
        self,
        holder_id: str,
        chapter_no: int | None = None,
        *,
        query: str | None = None,
        include_unretrievable: bool = False,
        limit: int = 50,
    ) -> dict:
        chapters = self.list_chapters()
        if not chapters:
            return {"ok": True, "holder_id": holder_id, "chapter_no": None, "candidates": []}
        if chapter_no is None:
            chapter_no = chapters[-1]["chapter_no"]
        return {
            "ok": True,
            "holder_id": holder_id,
            "chapter_no": int(chapter_no),
            **self._recall_candidates(
                holder_id,
                int(chapter_no),
                query=query,
                include_unretrievable=include_unretrievable,
                limit=limit,
            ),
        }

    def _recall_candidates(
        self,
        holder_id: str,
        chapter_no: int,
        *,
        query: str | None,
        include_unretrievable: bool,
        limit: int,
    ) -> dict:
        from . import extract

        chapter = self._require_chapter(chapter_no)
        when = chapter["story_time_end"] if chapter["story_time_end"] is not None else chapter["story_time_start"]
        units = self._replay_until(holder_id, chapter_no)
        needle = extract.norm(query) if query else ""
        candidates = []
        for unit in units.values():
            state = projector.unit_state(unit, when)
            if state["status"] == "suppressed" and not include_unretrievable:
                continue
            if not state["retrievable"] and not include_unretrievable:
                continue
            haystack = extract.norm(
                " ".join(
                    [
                        unit["ref_kind"],
                        unit["ref_id"],
                        unit.get("belief") or "",
                        " ".join(unit["visible_props"]),
                    ]
                )
            )
            if needle and needle not in haystack:
                continue
            candidates.append(state)
        candidates.sort(
            key=lambda item: (
                item["R"] is None,
                -(item["R"] or 0.0),
                item["ref_kind"],
                item["ref_id"],
            )
        )
        return {"query": query, "candidates": candidates[: max(0, int(limit))]}

    def _replay_until(
        self,
        holder_id: str,
        chapter_no: int,
        at_scene_seq: int | None = None,
    ) -> dict[tuple[str, str], dict]:
        """重放截至某章某场景（at_scene_seq 指定时不含该场景）之前的全部事件。"""
        if at_scene_seq is None:
            rows = self.conn.execute(
                f"SELECT * FROM belief_event WHERE holder_id=? AND chapter_no<=? {projector.REPLAY_ORDER_SQL}",
                (holder_id, int(chapter_no)),
            ).fetchall()
        else:
            rows = self.conn.execute(
                f"SELECT * FROM belief_event WHERE holder_id=? AND "
                f"(chapter_no < ? OR (chapter_no = ? AND scene_seq < ?)) "
                f"{projector.REPLAY_ORDER_SQL}",
                (holder_id, int(chapter_no), int(chapter_no), int(at_scene_seq)),
            ).fetchall()
        return projector.replay_rows(rows)

    def list_chapters(self) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT chapter_no, version, story_time_start, story_time_end, content_hash, note "
                "FROM chapter ORDER BY chapter_no"
            ).fetchall()
        ]

    def list_characters(self) -> list[dict]:
        result = []
        for row in self.conn.execute(
            "SELECT * FROM character_profile ORDER BY char_id"
        ).fetchall():
            item = dict(row)
            item["names"] = _loads(item["names"], {})
            result.append(item)
        return result

    def list_promises(self) -> list[dict]:
        result = []
        for row in self.conn.execute("SELECT * FROM promise ORDER BY promise_id").fetchall():
            item = dict(row)
            item["props"] = _loads(item["props"], [])
            result.append(item)
        return result

    def ledger_entries(self, limit: int = 100) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM ledger ORDER BY seq DESC LIMIT ?", (int(limit),)
            ).fetchall()
        ]

    def command_log_entries(self, limit: int = 100) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM command_log ORDER BY ts DESC LIMIT ?", (int(limit),)
            ).fetchall()
        ]

    # ------------------------------------------------------------------
    # 报告 / 备份
    # ------------------------------------------------------------------
    def export_report(self, path: str | os.PathLike | None = None, *, fmt: str = "md") -> dict:
        from . import views

        return views.export_report(self, path, fmt=fmt)

    def backup_database(self, dest: str | os.PathLike) -> dict:
        target = Path(dest).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        if tmp.exists():
            tmp.unlink()
        dest_conn = sqlite3.connect(str(tmp))
        try:
            if self.path == ":memory:":
                self.conn.backup(dest_conn)
            else:
                source = sqlite3.connect(self.path)
                try:
                    source.backup(dest_conn)
                finally:
                    source.close()
        finally:
            dest_conn.close()
        os.replace(tmp, target)
        return {"ok": True, "path": str(target)}

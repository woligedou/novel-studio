"""风格/声线样本候选（独立于六稿、不可变行、可选异步生成）。

设计要点：
- 样本只写 ``v2_samples``，绝不改写 ``v2_artifacts`` 或章节正文。
- 每条样本是独立版本；选择样本只更新本表 ``selected`` 与
  ``v2_workflows.settings``（style_sample / voice_samples），供后续生成参考。
- 生成通过 ``v2_sample_runs`` 记录并在线程中调用真实上游或 demo 样例；
  调用日志写 ``v2_logs``，与六稿运行同一套脱敏/过滤。
"""

from __future__ import annotations

import json
import threading
import time

from .. import ai, repo
from ..errors import ApiError, not_found, validation
from ..util import (
    MAX_INSTRUCTION,
    new_id,
    require_text,
    utc_now,
)
from . import prompts, store, upstream

KINDS = {"style", "voice"}
SOURCE_VALUES = {"manual", "generated"}
SAMPLE_MAX = 200_000
COUNT_MAX = 5
COUNT_DEFAULT = 3
ROUTE_FOR_KIND = {"style": "rhetoric", "voice": "voice"}
STYLE_DIRECTIVES = [
    "克制、短句、留白，少用形容词",
    "感官细节密集，环境压迫感强",
    "口语化对白驱动，节奏快，有打断",
    "冷峻客观，贴近人物视角，不解释情绪",
    "抒情内省，意象明确，句子较长",
]
VOICE_DIRECTIVES = [
    "克制、少解释，用动作代替情绪说明",
    "话中有话，潜台词重于字面",
    "急促、口语化，有打断和自我否认",
    "冷静疏离，称呼和停顿暴露关系",
    "情绪外露又急于掩饰，句子长短交错",
]


def _directive(kind: str, index: int) -> str:
    table = STYLE_DIRECTIVES if kind == "style" else VOICE_DIRECTIVES
    return table[index % len(table)]


# ----------------------------------------------------------------------
# rows / payloads
# ----------------------------------------------------------------------
def _provider_label(provider: dict) -> str:
    return str(provider.get("provider_name") or provider.get("name") or "")


def sample_payload(row) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "content": row["content"],
        "character": row["character"],
        "title": row["title"],
        "source": row["source"],
        "mode": row["mode"],
        "model": row["model"],
        "run_id": row["run_id"],
        "selected": bool(row["selected"]),
        "created_at": row["created_at"],
    }


def run_payload(row) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "count": int(row["count"]),
        "instruction": row["instruction"],
        "character": row["character"] if "character" in row.keys() else "",
        "status": row["status"],
        "error": row["error"] or "",
        "calls": int(row["calls"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _sample_row(conn, sample_id: str):
    return conn.execute("SELECT * FROM v2_samples WHERE id = ?", (sample_id,)).fetchone()


def _run_row(conn, run_id: str):
    return conn.execute("SELECT * FROM v2_sample_runs WHERE id = ?", (run_id,)).fetchone()


def samples_for(conn, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_samples WHERE chapter_id = ? ORDER BY created_at, rowid",
        (chapter_id,),
    ).fetchall()
    return [sample_payload(row) for row in rows]


def runs_for(conn, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM v2_sample_runs WHERE chapter_id = ? ORDER BY created_at DESC",
        (chapter_id,),
    ).fetchall()
    return [run_payload(row) for row in rows]


def _selection(settings: dict) -> dict:
    return {
        "style_sample": str(settings.get("style_sample") or ""),
        "voice_samples": str(settings.get("voice_samples") or ""),
    }


def _chapter_context(conn, project_id: str, chapter_id: str):
    project_row = store.project_row(conn, project_id)
    chapter_row = store.chapter_row(conn, project_id, chapter_id)
    if project_row is None or chapter_row is None:
        raise not_found("CHAPTER_NOT_FOUND", "作品或章节不存在。")
    project = repo.project_payload(project_row)
    chapter = repo.chapter_payload(chapter_row)
    return project, chapter


# ----------------------------------------------------------------------
# prompt / demo output
# ----------------------------------------------------------------------
def _sample_system_prompt(kind: str) -> str:
    if kind == "style":
        return (
            "你是中文小说写作工作台中的文风样本助手。只输出一段可直接参考的"
            "叙事文字样本，不要解释、不要标题、不要签收声明。"
        )
    return (
        "你是中文小说写作工作台中的角色声线样本助手。只输出该角色在给定场景"
        "下的一段言行片段，包含潜台词与打断；不要解释、不要签收声明。"
    )


def _sample_prompt(
    conn,
    project: dict,
    chapter: dict,
    kind: str,
    instruction: str,
    character: str,
    candidate_index: int,
) -> tuple[str, str]:
    from .prompts import _committed_context, author_context, require_prompt_budget
    directive = _directive(kind, candidate_index)
    parts = [
        *author_context(project),
        "【已签收前文｜严格只含本章之前】",
        _committed_context(conn, project, chapter),
        "【本章信息】",
        f"第{int(chapter['number'])}章 {chapter.get('title') or ''}",
        "章计划（作者计划）：",
        chapter.get("plan") or "（未填写）",
        "本章标注（作者计划/标注，不是既成事实）：",
        chapter.get("annotations") or "（无）",
    ]
    from .steward import memory_context

    parts += ["【作者确认的语义记忆】", memory_context(conn, project["id"], int(chapter["number"]))]
    if kind == "style":
        parts.append(
            "【任务】\n生成一个文风候选样本：同一场景下只写一个叙事片段（400-800 字），让作者比较不同文风。"
        )
    else:
        parts.append(
            f"【任务】\n生成角色 {character or '（未指定，按本章出场人物）'} 的声线候选："
            "同一场景下写该角色的一段言行片段，体现身份、信息差、动机与潜台词。"
        )
    parts.append(f"【本候选的风格要求｜必须与同批其他候选不同】\n{directive}")
    if instruction:
        parts.append("【作者额外指令】")
        parts.append(instruction[:MAX_INSTRUCTION])
    system, prompt = _sample_system_prompt(kind), "\n\n".join(parts)
    require_prompt_budget(system, prompt)
    return system, prompt


def _demo_sample(
    kind: str,
    chapter_number: int,
    instruction: str,
    character: str,
    candidate_index: int,
    total: int,
) -> str:
    who = character or "（未指定角色）"
    note = f"指令：{instruction[:120]}" if instruction else "指令：（无）"
    directive = _directive(kind, candidate_index)
    variants = [
        "雾从街口漫进来，先是湿了青石，再湿了檐角。她把手缩回袖中，听见远处有人敲门，三下，停一停，又两下。",
        "门环上凝着水珠，敲到第三下时，屋里的人才问了一声谁。她没答，只把伞往檐下收了收，鞋底在青石上蹭出一声轻响。",
        "“这么晚。”门开了半扇，灯影斜着切过来。她抬眼，看见对方袖口沾着灰，便知道那封信已经不在原处了。",
        "雨声盖住了脚步。她数着自己的呼吸，一、二、三，到第四下时，门终于开了。",
        "檐水一滴一滴落在石阶上。她盯着那道旧划痕，忽然想起十年前也是这样的天气，只是那时敲门的人还不会先停三下。",
    ]
    if kind == "style":
        body = (
            f"【演示生成 · 非真实 AI 输出】\n"
            f"候选 {candidate_index + 1}/{total} · 风格样本（演示，第{chapter_number}章，"
            f"风格：{directive}）：{variants[candidate_index % len(variants)]}\n"
            f"{note}\n"
            "\n【演示结束 · 本内容由本地确定性样例生成，未调用网络】"
        )
    else:
        lines = [
            f"“你别问了。”{who}低头掸了掸袖口，声音很轻，“问了，我也只会说不知道。”",
            f"{who}没有立刻回答。过了片刻才说：“你看见的，未必是真的。”",
            f"“信？”{who}笑了一下，眼睛却没笑，“什么信。你听谁说的？”",
            f"{who}把门让开半尺：“进来吧。外头冷。”等对方跨过门槛，才又补了一句，“别碰灶台。”",
            f"“我只知道该知道的。”{who}说，“其余的，你问错人了。”",
        ]
        body = (
            f"【演示生成 · 非真实 AI 输出】\n"
            f"候选 {candidate_index + 1}/{total} · 声线样本（演示，第{chapter_number}章，"
            f"角色：{who}，风格：{directive}）：{lines[candidate_index % len(lines)]}\n"
            f"{note}\n"
            "\n【演示结束 · 本内容由本地确定性样例生成，未调用网络】"
        )
    return body


# ----------------------------------------------------------------------
# service
# ----------------------------------------------------------------------
class SampleService:
    def __init__(self, db, providers) -> None:
        self.db = db
        self.providers = providers
        self._threads: set[threading.Thread] = set()
        self._lock = threading.Lock()
        self.recover_interrupted()

    # -- lifecycle ---------------------------------------------------
    def recover_interrupted(self) -> int:
        recovered = 0
        with self.db.tx() as conn:
            rows = conn.execute(
                "SELECT * FROM v2_sample_runs WHERE status = 'running'"
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE v2_sample_runs SET status = 'failed', error = ?, updated_at = ? "
                    "WHERE id = ?",
                    ("interrupted: 服务重启时运行未完成", utc_now(), row["id"]),
                )
                logs = conn.execute("SELECT id FROM v2_logs WHERE run_id=? AND status='running'",
                                    (row['id'],)).fetchall()
                for log in logs:
                    store.update_log(conn, log['id'], status='failed', error='interrupted: 服务重启时运行未完成')
                if not logs:
                    # 旧运行没有预留日志；恢复说明仍可记录，但不能绕过滚动上限。
                    try:
                        store.insert_log(conn, project_id=row['project_id'], chapter_id=row['chapter_id'],
                                         run_id=row['id'], node_id=ROUTE_FOR_KIND[row['kind']], status='failed',
                                         error='interrupted: 服务重启时运行未完成')
                    except ApiError as exc:
                        if exc.code != 'LOG_CAPACITY':
                            raise
                recovered += 1
        return recovered

    # -- query -------------------------------------------------------
    def snapshot(self, project_id: str, chapter_id: str) -> dict:
        with self.db.read() as conn:
            _chapter_context(conn, project_id, chapter_id)
            row = store.ensure_workflow(conn, project_id, chapter_id)
            settings = store.loads(row["settings"], {})
            return {
                "samples": samples_for(conn, chapter_id),
                "runs": runs_for(conn, chapter_id),
                "selection": _selection(settings),
            }

    def list(self, project_id: str, chapter_id: str) -> dict:
        return self.snapshot(project_id, chapter_id)

    # -- manual import ----------------------------------------------
    def create_manual(self, project_id: str, chapter_id: str, body: dict) -> dict:
        kind = _require_kind(body.get("kind"))
        content = require_text(
            body.get("content"), "content", max_length=SAMPLE_MAX, allow_empty=False
        )
        character = require_text(
            body.get("character", ""), "character", max_length=200, allow_none=True
        )
        title = require_text(body.get("title", ""), "title", max_length=200, allow_none=True)
        now = utc_now()
        with self.db.tx() as conn:
            _chapter_context(conn, project_id, chapter_id)
            store.ensure_workflow(conn, project_id, chapter_id)
            self._require_no_running(conn, chapter_id)
            sample_id = new_id("sample")
            conn.execute(
                "INSERT INTO v2_samples (id, project_id, chapter_id, kind, content, "
                "character, title, source, mode, model, run_id, selected, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', 'manual', '', NULL, 0, ?)",
                (sample_id, project_id, chapter_id, kind, content, character or "", title or "", now),
            )
            payload = sample_payload(_sample_row(conn, sample_id))
            settings = self._settings(conn, chapter_id)
        return {"sample": payload, "selection": _selection(settings)}

    # -- async generation -------------------------------------------
    def start_generate(self, project_id: str, chapter_id: str, body: dict) -> dict:
        kind = _require_kind(body.get("kind"))
        instruction = require_text(
            body.get("instruction", ""), "instruction", max_length=MAX_INSTRUCTION, allow_none=True
        )
        character = require_text(
            body.get("character", ""), "character", max_length=200, allow_none=True
        )
        count = body.get("count", COUNT_DEFAULT)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= COUNT_MAX:
            raise validation(
                f"count 必须是 1 到 {COUNT_MAX} 的整数。", details={"field": "count"}
            )
        provider = self.providers.resolve(ROUTE_FOR_KIND[kind])
        now = utc_now()
        run_id = new_id("srun")
        with self.db.tx() as conn:
            from .activity import assert_bot_access
            from .plot_store import require_legacy
            require_legacy(conn, project_id)
            assert_bot_access(conn, project_id)
            _chapter_context(conn, project_id, chapter_id)
            store.ensure_workflow(conn, project_id, chapter_id)
            self._require_no_running(conn, chapter_id)
            conn.execute(
                "INSERT INTO v2_sample_runs (id, project_id, chapter_id, kind, count, "
                "instruction, character, status, error, calls, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'running', '', 0, ?, ?)",
                (
                    run_id,
                    project_id,
                    chapter_id,
                    kind,
                    count,
                    instruction or "",
                    character or "",
                    now,
                    now,
                ),
            )
            payload = run_payload(_run_row(conn, run_id))
        thread = threading.Thread(
            target=self._execute,
            args=(
                run_id,
                project_id,
                chapter_id,
                kind,
                count,
                instruction or "",
                character or "",
                provider,
            ),
            name=f"v2-sample-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._threads.add(thread)
        thread.start()
        return {"run": payload}

    def cancel(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        with self.db.tx() as conn:
            _chapter_context(conn, project_id, chapter_id)
            row = _run_row(conn, run_id)
            if row is None or row["chapter_id"] != chapter_id:
                raise not_found("SAMPLE_RUN_NOT_FOUND", "样本生成运行不存在或不属于该章节。")
            if row["status"] == "running":
                conn.execute(
                    "UPDATE v2_sample_runs SET cancel_requested = 1, updated_at = ? WHERE id = ?",
                    (utc_now(), run_id),
                )
            elif row["status"] not in {"cancelled"}:
                raise ApiError(
                    "SAMPLE_RUN_NOT_RUNNING",
                    "样本生成已结束，无法取消。",
                    status=409,
                    details={"status": row["status"]},
                )
            return {"run": run_payload(_run_row(conn, run_id))}

    def close(self) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE v2_sample_runs SET cancel_requested = 1 WHERE status = 'running'"
            )
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(timeout=2.0)

    def _execute(self, run_id, project_id, chapter_id, kind, count, instruction, character, provider) -> None:
        secrets = self.providers.secret_values()
        calls = 0
        try:
            with self.db.read() as conn:
                project, chapter = _chapter_context(conn, project_id, chapter_id)
            for index in range(count):
                row = self._run_status(run_id)
                if row is None or row["status"] != "running":
                    return
                if row["cancel_requested"]:
                    with self.db.tx() as conn:
                        self._cancel_without_output(conn, run_id, calls)
                    return
                started = time.monotonic()
                mode = provider.get("mode") or "remote"
                system_prompt = ""
                prompt = ""
                output = ""
                usage = None
                response_model = provider.get("model") or ""
                log_id = None
                try:
                    with self.db.read() as conn:
                        system_prompt, prompt = _sample_prompt(
                            conn,
                            project,
                            chapter,
                            kind,
                            instruction,
                            character,
                            index,
                        )
                    with self.db.tx() as conn:
                        current = _run_row(conn, run_id)
                        if current is None or current['status'] != 'running':
                            return
                        if current['cancel_requested']:
                            self._cancel_without_output(conn, run_id, calls)
                            return
                        # 预留成功才允许调用；running日志不被滚动裁剪，结束复用原ID。
                        log_id = store.insert_log(conn, project_id=project_id, chapter_id=chapter_id,
                            run_id=run_id, node_id=ROUTE_FOR_KIND[kind], provider_name=_provider_label(provider),
                            model=response_model, status='running', system_prompt=prompts.redact_text(system_prompt, secrets),
                            prompt=prompts.redact_text(prompt, secrets))
                        calls += 1
                        conn.execute('UPDATE v2_sample_runs SET calls=?,updated_at=? WHERE id=?', (calls,utc_now(),run_id))
                    if mode == "demo":
                        content = _demo_sample(
                            kind,
                            int(chapter["number"]),
                            instruction,
                            character,
                            index,
                            count,
                        )
                        usage = None
                    else:
                        result = upstream.chat_completion(
                            protocol=provider["protocol"],
                            base_url=provider["base_url"],
                            api_key=provider.get("api_key") or "",
                            model=provider["model"],
                            system_prompt=system_prompt,
                            prompt=prompt,
                            timeout=float(provider.get("timeout") or 300.0),
                            temperature=float(provider.get("temperature") or 0.8),
                        )
                        content = str(result.get("content") or "")
                        usage = result.get("usage")
                        response_model = str(result.get("model") or response_model)
                    # 先保留实际返回内容，再做有效性判断；失败时日志不能丢原文。
                    content = prompts.redact_text(content, secrets)
                    output = str(content)
                    if not output.strip():
                        raise ApiError("AI_REMOTE_ERROR", "上游返回了空内容。", status=502)
                    elapsed = round(time.monotonic() - started, 3)
                    with self.db.tx() as conn:
                        row = _run_row(conn, run_id)
                        if row is None or row["status"] != "running":
                            return
                        if row["cancel_requested"]:
                            # 在落样本的同一事务检查取消，日志保留原文但不改六稿。
                            conn.execute(
                                "UPDATE v2_sample_runs SET status = 'cancelled', calls = ?, "
                                "error = ?, updated_at = ? WHERE id = ?",
                                (calls, "作者取消：本次输出保留在日志中，未写入样本。", utc_now(), run_id),
                            )
                            store.update_log(
                                conn,
                                log_id,
                                model=response_model,
                                status="cancelled",
                                elapsed_seconds=elapsed,
                                output=prompts.redact_text(content, secrets),
                                error="作者取消：本次输出保留在日志中，未写入样本。",
                                artifact_id=None,
                                usage=usage,
                            )
                            return
                        sample_id = new_id("sample")
                        conn.execute(
                            "INSERT INTO v2_samples (id, project_id, chapter_id, kind, content, "
                            "character, title, source, mode, model, run_id, selected, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, 'generated', ?, ?, ?, 0, ?)",
                            (
                                sample_id,
                                project_id,
                                chapter_id,
                                kind,
                                content,
                                character,
                                f"{'文风' if kind == 'style' else '声线'}候选 {index + 1}",
                                mode,
                                provider["model"],
                                run_id,
                                utc_now(),
                            ),
                        )
                        conn.execute(
                            "UPDATE v2_sample_runs SET calls = ?, updated_at = ? WHERE id = ?",
                            (calls, utc_now(), run_id),
                        )
                        store.update_log(
                            conn,
                            log_id,
                            model=response_model,
                            status="completed",
                            elapsed_seconds=elapsed,
                            output=prompts.redact_text(content, secrets),
                            error="",
                            artifact_id=None,
                            usage=usage,
                        )
                except ApiError as exc:
                    elapsed = round(time.monotonic() - started, 3)
                    details = getattr(exc, "details", None) or {}
                    raw = details.get("content")
                    if not output and isinstance(raw, str):
                        output = raw
                    self._fail(
                        run_id,
                        project_id,
                        chapter_id,
                        kind,
                        provider,
                        exc,
                        secrets,
                        elapsed,
                        calls,
                        system_prompt=system_prompt,
                        prompt=prompt,
                        output=output,
                        usage=usage,
                        model=response_model,
                        log_id=log_id,
                    )
                    return
                except Exception as exc:  # noqa: BLE001 - 后台线程必须收口
                    elapsed = round(time.monotonic() - started, 3)
                    self._fail(
                        run_id,
                        project_id,
                        chapter_id,
                        kind,
                        provider,
                        ApiError("SAMPLE_GENERATION_FAILED", str(exc), status=502),
                        secrets,
                        elapsed,
                        calls,
                        system_prompt=system_prompt,
                        prompt=prompt,
                        output=output,
                        usage=usage,
                        model=response_model,
                        log_id=log_id,
                    )
                    return
            with self.db.tx() as conn:
                conn.execute(
                    "UPDATE v2_sample_runs SET status = 'completed', calls = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'running'",
                    (calls, utc_now(), run_id),
                )
        finally:
            with self._lock:
                self._threads = {t for t in self._threads if t.name != f"v2-sample-{run_id}"}

    def _run_status(self, run_id: str):
        with self.db.read() as conn:
            return _run_row(conn, run_id)

    @staticmethod
    def _cancel_without_output(conn, run_id, calls) -> None:
        # 尚未调用，不为一条取消说明争抢已满的调用日志容量。
        conn.execute(
            "UPDATE v2_sample_runs SET status = 'cancelled', calls = ?, "
            "error = ?, updated_at = ? WHERE id = ?",
            (calls, "作者取消：尚未开始调用。", utc_now(), run_id),
        )

    def _fail(
        self,
        run_id,
        project_id,
        chapter_id,
        kind,
        provider,
        exc,
        secrets,
        elapsed,
        calls,
        *,
        system_prompt: str = "",
        prompt: str = "",
        output: str = "",
        usage=None,
        model: str = "",
        log_id: str | None = None,
    ) -> None:
        message = prompts.redact_text(str(exc), secrets)
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE v2_sample_runs SET status = 'failed', error = ?, calls = ?, updated_at = ? "
                "WHERE id = ?",
                (message, calls, utc_now(), run_id),
            )
            fields = dict(model=model or provider.get('model') or '', status='failed', elapsed_seconds=elapsed,
                          output=prompts.redact_text(output, secrets), error=message, usage=usage)
            if log_id:
                store.update_log(conn, log_id, **fields)
            elif exc.code != 'LOG_CAPACITY':
                # 提示词校验等调用前失败可留诊断；容量拒绝本身只记任务，不递归申请日志。
                try:
                    store.insert_log(conn, project_id=project_id, chapter_id=chapter_id, run_id=run_id,
                        node_id=ROUTE_FOR_KIND[kind], provider_name=_provider_label(provider),
                        system_prompt=prompts.redact_text(system_prompt,secrets), prompt=prompts.redact_text(prompt,secrets), **fields)
                except ApiError as error:
                    if error.code != 'LOG_CAPACITY':
                        raise

    # -- selection ---------------------------------------------------
    def select(self, project_id: str, chapter_id: str, sample_id: str, body: dict) -> dict:
        selected = body.get("selected", True)
        if not isinstance(selected, bool):
            raise validation("selected 必须是布尔值。", details={"field": "selected"})
        expected_revision = body.get("expected_revision")
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
            raise validation(
                "expected_revision 必须是整数。", details={"field": "expected_revision"}
            )
        with self.db.tx() as conn:
            _chapter_context(conn, project_id, chapter_id)
            row = store.ensure_workflow(conn, project_id, chapter_id)
            if int(row["revision"]) != expected_revision:
                from ..errors import stale_revision

                raise stale_revision(expected_revision, int(row["revision"]))
            writing = conn.execute(
                "SELECT id FROM v2_runs WHERE chapter_id = ? AND status = 'running'",
                (chapter_id,),
            ).fetchone()
            if writing is not None:
                raise ApiError(
                    "WRITING_RUN_ACTIVE",
                    "该章节有六稿运行正在进行，暂不能修改样本选择。",
                    status=409,
                    details={"run_id": writing["id"]},
                )
            sample = _sample_row(conn, sample_id)
            if sample is None or sample["chapter_id"] != chapter_id:
                raise not_found("SAMPLE_NOT_FOUND", "样本不存在或不属于该章节。")
            if selected:
                if sample["kind"] == "style":
                    conn.execute(
                        "UPDATE v2_samples SET selected = 0 "
                        "WHERE chapter_id = ? AND kind = 'style'",
                        (chapter_id,),
                    )
                else:
                    # 声线按角色分组互斥：同一角色只保留一个，其他角色已选样本不清空。
                    conn.execute(
                        "UPDATE v2_samples SET selected = 0 "
                        "WHERE chapter_id = ? AND kind = 'voice' AND character = ?",
                        (chapter_id, sample["character"]),
                    )
                conn.execute("UPDATE v2_samples SET selected = 1 WHERE id = ?", (sample_id,))
            else:
                conn.execute("UPDATE v2_samples SET selected = 0 WHERE id = ?", (sample_id,))
            settings = store.loads(row["settings"], {})
            rows = conn.execute(
                "SELECT * FROM v2_samples WHERE chapter_id = ? AND kind = ? AND selected = 1 "
                "ORDER BY created_at, rowid",
                (chapter_id, sample["kind"]),
            ).fetchall()
            if sample["kind"] == "style":
                settings["style_sample"] = rows[0]["content"] if rows else ""
            else:
                settings["voice_samples"] = "\n\n".join(
                    f"{row['character'] or '未指定角色'}：\n{row['content']}" for row in rows
                )
            now = utc_now()
            # 样本变了，旧稿（尤其演员/裁判/终稿）不能继续当作基于当前样本的结论。
            store.mark_all_stale(conn, chapter_id)
            revision = int(row["revision"]) + 1
            conn.execute(
                "UPDATE v2_workflows SET revision = ?, settings = ?, updated_at = ? "
                "WHERE chapter_id = ?",
                (revision, store.dumps(settings), now, chapter_id),
            )
            payload = sample_payload(_sample_row(conn, sample_id))
        return {
            "sample": payload,
            "selection": _selection(settings),
            "workflow_revision": revision,
        }

    def run(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        with self.db.read() as conn:
            _chapter_context(conn, project_id, chapter_id)
            row = _run_row(conn, run_id)
            if row is None or row["chapter_id"] != chapter_id:
                raise not_found("SAMPLE_RUN_NOT_FOUND", "样本生成运行不存在或不属于该章节。")
            return {"run": run_payload(row), "samples": samples_for(conn, chapter_id)}

    # -- helpers -----------------------------------------------------
    @staticmethod
    def _settings(conn, chapter_id: str) -> dict:
        row = conn.execute(
            "SELECT settings FROM v2_workflows WHERE chapter_id = ?", (chapter_id,)
        ).fetchone()
        return store.loads(row["settings"], {}) if row else {}

    @staticmethod
    def _require_no_running(conn, chapter_id: str) -> None:
        row = conn.execute(
            "SELECT id FROM v2_sample_runs WHERE chapter_id = ? AND status = 'running'",
            (chapter_id,),
        ).fetchone()
        if row is not None:
            raise ApiError(
                "SAMPLE_RUN_ACTIVE",
                "该章节已有样本生成在运行。",
                status=409,
                details={"run_id": row["id"]},
            )
        writing = conn.execute(
            "SELECT id FROM v2_runs WHERE chapter_id = ? AND status = 'running'",
            (chapter_id,),
        ).fetchone()
        if writing is not None:
            raise ApiError(
                "WRITING_RUN_ACTIVE",
                "该章节有六稿运行正在进行，样本生成需等待其结束。",
                status=409,
                details={"run_id": writing["id"]},
            )


def _require_kind(value) -> str:
    if not isinstance(value, str) or value not in KINDS:
        raise validation(
            "kind 必须是 style 或 voice。", details={"field": "kind", "allowed": sorted(KINDS)}
        )
    return value


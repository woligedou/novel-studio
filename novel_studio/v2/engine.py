"""后台运行引擎：六阶调用、顺序暂停、取消、失败恢复与持久化日志。

关键边界：
* HTTP 创建 run 后立即返回；LLM 调用不在数据库事务/全局提交锁内；
* 每章同时只允许一个 running run；
* 取消是合作式的：请求后不再写新稿、不再继续下一节点、不自动重试；
* 上游失败/超时保留已生成稿件，只把本次 run 标 failed；
* 每次调用尝试都写脱敏日志；usage 只记录上游真实返回的 token 数；
* 服务重启时遗留 running 一律标 failed/interrupted，并留日志，不永久卡住。
"""

from __future__ import annotations

import threading
import time
import json
from typing import Any

from .. import ai
from ..errors import ApiError, bad_request, not_found, validation
from ..util import MAX_INSTRUCTION, new_id, require_bool, require_text, sha256_text, utc_now
from . import graph as graph_mod
from . import activity, attribution, context_budget, dialogue, observation, prompts, store, upstream


def _now() -> str:
    return utc_now()


class NodeFailure(ApiError):
    """节点失败时携带可持久化的调用上下文，避免失败日志丢信息。"""

    def __init__(self, code: str, message: str, *, context: dict, status: int = 502):
        super().__init__(code, message, status=status)
        self.context = context


class Engine:
    def __init__(self, db, providers) -> None:
        self.db = db
        self.providers = providers
        self._lock = threading.RLock()
        self._threads: dict[str, threading.Thread] = {}
        self._stop = threading.Event()
        self._closed = False
        self.recover_interrupted()

    # ------------------------------------------------------------------
    def recover_interrupted(self) -> int:
        """把服务重启前遗留的 running run 标为 failed（不删除日志/稿件）。"""

        recovered = 0
        with self.db.tx() as conn:
            rows = conn.execute(
                "SELECT * FROM v2_runs WHERE status = 'running' ORDER BY created_at"
            ).fetchall()
            for row in rows:
                message = (
                    "运行被服务重启中断（interrupted）；已有稿件保留，"
                    "未自动重试，请检查后手动重新运行。"
                )
                conn.execute(
                    "UPDATE v2_runs SET status='failed', error=?, updated_at=? WHERE id=?",
                    (message, _now(), row["id"]),
                )
                for call in store.loads(row["calls"], []):
                    if call.get("status") == "running":
                        self._update_call(conn, row["id"], call.get("id"), status="interrupted")
                existing_logs = conn.execute("SELECT id FROM v2_logs WHERE run_id=? AND status='running'", (row["id"],)).fetchall()
                for log in existing_logs:
                    store.update_log(conn, log["id"], status="failed", error=message)
                if not existing_logs:
                    store.insert_log(
                        conn,
                        project_id=row["project_id"],
                        chapter_id=row["chapter_id"],
                        run_id=row["id"],
                        node_id=row["current_node"] or row["node_id"],
                        status="failed",
                        error=message,
                    )
                recovered += 1
        return recovered

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(timeout=2.0)

    def recover_final(self, project_id: str, chapter_id: str, run_id: str, body: dict) -> dict:
        from .recovery import recover_final

        with self._lock:
            return recover_final(self.db, project_id, chapter_id, run_id, body, self.providers.secret_values())

    # ------------------------------------------------------------------
    def start(self, project_id: str, chapter_id: str, body: dict, *, dispatch_ref=None) -> dict:
        automatic = require_bool(body.get("automatic"), "automatic", default=False)
        node_id = "skeleton" if automatic else require_text(
            body.get("node_id"), "node_id", max_length=40, allow_empty=False
        ).strip()
        sequence = require_bool(body.get("sequence"), "sequence", default=False)
        if automatic:
            sequence = True
        instruction = require_text(
            body.get("instruction"),
            "instruction",
            max_length=MAX_INSTRUCTION,
            allow_empty=True,
            allow_none=True,
        ).strip()
        with self._lock:
            with self.db.tx() as conn:
                from .activity import assert_bot_access, bind_child
                assert_bot_access(conn, project_id, dispatch_ref)
                workflow = store.ensure_workflow(conn, project_id, chapter_id)
                from .creation_context import require_chapter_turn
                require_chapter_turn(conn, project_id, chapter_id)
                graph_value = store.loads(workflow["graph"], graph_mod.default_graph())
                settings = store.loads(workflow["settings"], graph_mod.default_settings())
                if not any(node.get("id") == node_id for node in graph_value["nodes"]):
                    raise not_found("NODE_NOT_FOUND", "画布不存在该节点。")
                active = conn.execute(
                    "SELECT * FROM v2_runs WHERE chapter_id = ? AND status = 'running' "
                    "ORDER BY created_at LIMIT 1",
                    (chapter_id,),
                ).fetchone()
                if active is not None:
                    raise ApiError(
                        "RUN_ALREADY_ACTIVE",
                        "该章节已有运行中的任务；请等待完成、取消或重启后再试。",
                        status=409,
                        details={"run_id": active["id"]},
                    )
                sample_active = conn.execute(
                    "SELECT id FROM v2_sample_runs WHERE chapter_id = ? AND status = 'running'",
                    (chapter_id,),
                ).fetchone()
                if sample_active is not None:
                    raise ApiError(
                        "SAMPLE_RUN_ACTIVE",
                        "该章节有样本生成正在进行，六稿运行需等待其结束。",
                        status=409,
                        details={"run_id": sample_active["id"]},
                    )
                baseline = workflows.input_fingerprint(conn, project_id, chapter_id)
                if automatic:
                    workflows.refresh_workflow_fingerprint(conn, project_id, chapter_id)
                    selection = workflows.automatic_start(conn, chapter_id, graph_value, store.latest_artifacts_for(conn, chapter_id))
                    if selection["complete"]:
                        raise ApiError("AUTO_ALREADY_COMPLETE", "当前最新有效定稿已完成，无需重复运行。", status=409)
                    if selection["blocked"]:
                        raise ApiError("AUTO_AUTHOR_DECISION_REQUIRED", selection["reason"], status=409)
                    node_id, plan = selection["node_id"], selection["plan"]
                else:
                    plan = graph_mod.plan_nodes(graph_value, node_id, sequence)
                pause_at: str | None = None
                if sequence and not automatic and settings.get("pause_after_skeleton") and plan:
                    if plan[0] == "skeleton" and len(plan) > 1:
                        pause_at = plan[1]
                        plan = [plan[0]]
                max_calls = int(settings.get("max_calls") or 8)
                run_id = new_id("run")
                now = _now()
                conn.execute(
                    "INSERT INTO v2_runs(id, project_id, chapter_id, node_id, sequence, "
                    "instruction, status, current_node, error, cancel_requested, calls, "
                    "baseline, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, 'running', "
                    "?, '', 0, ?, ?, ?, ?)",
                    (
                        run_id,
                        project_id,
                        chapter_id,
                        node_id,
                        1 if sequence else 0,
                        instruction,
                        plan[0] if plan else node_id,
                        store.dumps([]),
                        baseline,
                        now,
                        now,
                    ),
                )
                bind_child(conn, project_id, dispatch_ref, 'writing', run_id, chapter_id)
                row = store.run_row(conn, run_id)
            thread = threading.Thread(
                target=self._execute,
                args=(run_id, plan, pause_at, max_calls, automatic),
                name=f"v2-run-{run_id}",
                daemon=True,
            )
            self._threads[run_id] = thread
            thread.start()
        return {"run": store.run_payload(row)}

    # ------------------------------------------------------------------
    def cancel(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        with self._lock:
            with self.db.tx() as conn:
                row = store.run_row(conn, run_id)
                if row is None or row["project_id"] != project_id or row["chapter_id"] != chapter_id:
                    raise not_found("RUN_NOT_FOUND", "运行不存在或不属于该章节。")
                if row["status"] == "running":
                    conn.execute(
                        "UPDATE v2_runs SET cancel_requested=1, updated_at=? WHERE id=?",
                        (_now(), run_id),
                    )
                elif row["status"] == "paused":
                    conn.execute(
                        "UPDATE v2_runs SET status='cancelled', cancel_requested=1, "
                        "error='作者取消（暂停中）', updated_at=? WHERE id=?",
                        (_now(), run_id),
                    )
                row = store.run_row(conn, run_id)
                return {"run": store.run_payload(row)}

    def wait(self, run_id: str, timeout: float = 10.0) -> None:
        with self._lock:
            thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(timeout=timeout)

    def is_running(self, run_id: str) -> bool:
        with self._lock:
            thread = self._threads.get(run_id)
        return bool(thread and thread.is_alive())

    # ------------------------------------------------------------------
    def _set_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        if fields.get("error"):
            fields["error"] = prompts.redact_text(fields["error"], self.providers.secret_values())
        fields.setdefault("updated_at", _now())
        columns = ", ".join(f"{key}=?" for key in fields)
        with self.db.tx() as conn:
            conn.execute(
                f"UPDATE v2_runs SET {columns} WHERE id=?",
                [*fields.values(), run_id],
            )

    def _run_status(self, run_id: str):
        with self.db.read() as conn:
            return store.run_row(conn, run_id)

    def _execute(self, run_id: str, plan: list[str], pause_at: str | None, max_calls: int, automatic: bool = False) -> None:
        try:
            for index, node_id in enumerate(plan):
                if self._closed:
                    self._finish(run_id, "cancelled", "服务关闭，运行已取消。")
                    return
                current = self._run_status(run_id)
                if current is None:
                    return
                if current["cancel_requested"] or self._stop.is_set():
                    self._record_failure(run_id, node_id, "RUN_CANCELLED", "作者取消；未发起模型调用。", status="cancelled")
                    self._finish(run_id, "cancelled", "作者取消；已完成稿件保留。")
                    return
                if len(store.loads(current["calls"], [])) >= max_calls:
                    self._set_run(run_id, status="paused", current_node=node_id,
                                  error=f"已达到本次 {max_calls} 次调用预算；请从{prompts.NODE_TITLES[node_id]}继续。")
                    return
                self._set_run(run_id, status="running", current_node=node_id, error="")
                try:
                    remaining=max_calls-len(store.loads(current['calls'],[]))
                    reserve=min(max(0,remaining-2),sum(1 if self.providers.resolve(n)['mode']=='demo' else 2 for n in plan[index+1:]))
                    self._run_node(run_id, dict(current, future_reserve=reserve), node_id, max_calls)
                except ApiError as exc:
                    if exc.code == "RUN_CANCELLED":
                        self._record_failure(run_id, node_id, exc.code, exc.message,
                                             context=getattr(exc, "context", None), status="cancelled")
                        self._set_run(run_id, current_node=node_id)
                        self._finish(run_id, "cancelled", "作者取消；已完成稿件保留。")
                        return
                    context = getattr(exc, "context", None)
                    paused = exc.code in {"BOT_BUDGET", "CALL_LIMIT", "QUESTION_LIMIT", "UPSTREAM_NEEDS_AUTHOR", "UPSTREAM_REQUIRES_REVISION", "DRAFT_BLOCKED"}
                    with self.db.read() as conn:
                        bot_memory_wait = bool((exc.code=='MEMORY_REVIEW_INCOMPLETE' or (context or {}).get('observation',{}).get('memory_failure')) and conn.execute(
                            "SELECT 1 FROM v3_bot_tasks WHERE child_id=? AND status='running'",(run_id,)).fetchone())
                    if automatic and (exc.details or {}).get("code") == "REVIEW_DECISION_REQUIRED":
                        paused = True
                    if not (context or {}).get("logged"):
                        self._record_failure(
                            run_id, node_id, exc.code, exc.message, context=context,
                            status="paused" if paused else "failed",
                        )
                    self._set_run(run_id, current_node=node_id)
                    self._finish(run_id, "awaiting_author" if bot_memory_wait else "paused" if paused else "failed", f"{exc.code}: {exc.message}")
                    return
                except Exception as exc:  # noqa: BLE001 - 后台线程边界必须兜底
                    message = f"内部错误：{type(exc).__name__}"
                    self._record_failure(run_id, node_id, "RUN_INTERNAL_ERROR", message)
                    self._finish(run_id, "failed", message)
                    return
                if self._run_status(run_id)["cancel_requested"]:
                    self._finish(run_id, "cancelled", "作者取消；已完成稿件保留。")
                    return
                if pause_at and index == len(plan) - 1:
                    self._set_run(
                        run_id,
                        status="paused",
                        current_node=pause_at,
                        error="按设置暂停，等待作者确认后继续。",
                    )
                    return
            self._finish(run_id, "completed", "")
        except Exception as exc:  # noqa: BLE001
            try:
                self._finish(run_id, "failed", f"内部错误：{type(exc).__name__}")
            except Exception:
                pass

    def _finish(self, run_id: str, status: str, error: str) -> None:
        self._set_run(run_id, status=status, error=error, updated_at=_now())

    def _begin_call(self, run_id: str, node_id: str, requester: str, call_type: str, max_calls: int, reserve=0) -> str:
        with self.db.tx() as conn:
            row = store.run_row(conn, run_id)
            if row["cancel_requested"] or self._stop.is_set():
                raise ApiError("RUN_CANCELLED", "作者取消；未发起下一次调用。", status=409)
            calls = store.loads(row["calls"], [])
            from .activity import guard_model_call
            guard_model_call(conn, run_id,reserve=reserve)
            if len(calls)+reserve >= max_calls:
                raise ApiError("CALL_LIMIT", f"已达到本次 {max_calls} 次调用预算；问题与答复已保留，请从 {prompts.NODE_TITLES[requester]} 重新运行。", status=409)
            call_id = new_id("call")
            calls.append(
                {
                    "id": call_id, "node_id": node_id, "requester": requester,
                    "call_type": call_type, "status": "running", "at": _now(),
                }
            )
            conn.execute(
                "UPDATE v2_runs SET calls=?, current_node=?, updated_at=? WHERE id=?",
                (store.dumps(calls), node_id, _now(), run_id),
            )
            return call_id

    @staticmethod
    def _update_call(conn, run_id: str, call_id: str | None, **fields) -> None:
        if not call_id:
            return
        row = store.run_row(conn, run_id)
        calls = store.loads(row["calls"], [])
        for call in calls:
            if call.get("id") == call_id:
                call.update(fields)
                break
        conn.execute("UPDATE v2_runs SET calls=?, updated_at=? WHERE id=?", (store.dumps(calls), _now(), run_id))

    def _log_context(self, conn, run_row, context: dict, status: str, **fields) -> str:
        secrets = self.providers.secret_values()
        record = {key: context.get(key) for key in (
            "node_id", "provider_name", "model", "elapsed_seconds", "system_prompt", "prompt", "output",
            "input_artifact_ids", "artifact_id", "usage", "reasoning", "observation",
        )}
        record.update(fields)
        for key in ("system_prompt", "prompt", "output", "error", "reasoning", "provider_name", "model"):
            record[key] = prompts.redact_text(record.get(key) or "", secrets)
        log_id = context.get("log_id")
        if log_id:
            store.update_log(conn, log_id, status=status, **record)
        else:
            log_id = store.insert_log(conn, project_id=run_row["project_id"], chapter_id=run_row["chapter_id"],
                                     run_id=run_row["id"], status=status, **record)
        self._update_call(conn, run_row["id"], context.get("call_id"), status=status, log_id=log_id,
                          artifact_id=record.get("artifact_id"), usage=record.get("usage"),
                          context_usage=(record.get("observation") or {}).get("context_budget"))
        return log_id

    def _record_failure(
        self,
        run_id: str,
        node_id: str,
        code: str,
        message: str,
        *,
        context: dict | None = None,
        status: str = "failed",
    ) -> None:
        """失败日志必须带实际 provider/model/prompt/输入版本/耗时，不能空白。"""

        with self.db.read() as conn:
            row = store.run_row(conn, run_id)
        if row is None:
            return
        details = dict(context or {})
        node_id = details.get("node_id") or node_id
        details["node_id"] = node_id
        provider_name = str(details.get("provider_name") or "")
        model = str(details.get("model") or "")
        if not provider_name or not model:
            try:
                route = self.providers.resolve(node_id)
                provider_name = str(route.get("provider_name") or "")
                model = str(route.get("model") or "")
            except ApiError:
                pass
        details.setdefault("provider_name", provider_name)
        details.setdefault("model", model)
        details.setdefault("error", f"{code}: {message}")
        with self.db.tx() as conn:
            details["input_artifact_ids"] = details.get("input_artifact_ids") or []
            log_id = self._log_context(conn, row, details, status, error=str(details["error"]))
            if code == 'INCOMPLETE_FINAL' and details.get('memory_session'):
                from .agent_memory import save_dependency
                save_dependency(conn,[details['memory_session']],log_id)

    def _assert_current(self, conn, run_row, inputs: list[dict], settings: dict, graph_value: dict) -> None:
        current = store.run_row(conn, run_row["id"])
        if self._stop.is_set() or current["cancel_requested"]:
            raise ApiError("RUN_CANCELLED", "作者取消；已返回内容保留日志，未写入稿件。", status=409)
        if run_row["baseline"] and workflows.input_fingerprint(conn, run_row["project_id"], run_row["chapter_id"]) != run_row["baseline"]:
            raise ApiError("INPUT_CHANGED", "运行期间作者修改了章计划或作品设定；输出未作为有效稿件写入。", status=409)
        workflow = store.workflow_row(conn, run_row["chapter_id"])
        latest_settings = store.loads(workflow["settings"], {})
        creative_keys = graph_mod.SETTINGS_KEYS - {"max_calls", "pause_after_skeleton", "context_window_tokens", "max_output_tokens"}
        if any(latest_settings.get(key) != settings.get(key) for key in creative_keys) or graph_mod.topology_signature(store.loads(workflow["graph"], {})) != graph_mod.topology_signature(graph_value):
            raise ApiError("INPUT_CHANGED", "运行期间创作约束或依赖关系已改变；请基于新输入重试。", status=409)
        for item in inputs:
            latest = store.latest_artifact(conn, run_row["chapter_id"], item["node_id"])
            if not latest or latest["id"] != item["id"] or latest["stale"]:
                raise ApiError("STALE_INPUT", "提问或续写依赖的上游稿件版本已变更；请重新运行。", status=409)

    def _invoke(self, run_row, node_id: str, requester: str, call_type: str, system_prompt: str, prompt: str,
                inputs: list[dict], settings: dict, graph_value: dict, max_calls: int, demo) -> tuple[str, dict, dict]:
        context = {"node_id": node_id, "system_prompt": system_prompt, "prompt": prompt,
                   "input_artifact_ids": [item["id"] for item in inputs], "output": ""}
        memory = None
        started = time.monotonic()
        try:
            prompts.require_prompt_budget(system_prompt, prompt)
            with self.db.read() as conn:
                self._assert_current(conn, run_row, inputs, settings, graph_value)
            route = self.providers.resolve(node_id)
            budget = context_budget.measure(system_prompt, prompt, settings)
            context.update(provider_name=route["provider_name"], model=route["model"])
            if route['mode'] != 'demo':
                from . import agent_runtime, task_memory
                from .structured_delivery import enabled, writing_tool
                from .agent_memory import MemorySession
                from .structured_memory import plan_holder
                with self.db.read() as conn:
                    chapter = store.chapter_row(conn,run_row['project_id'],run_row['chapter_id'])
                if chapter is None:
                    raise ApiError('MEMORY_CHANGED','缺少任务章，未装配章前材料。',status=409)
                # 旧声明可能代表严格隔离。完整作者底稿无法可靠拆分时，在发送前关闭该入口。
                if plan_holder(chapter['plan']) is not None:
                    raise ApiError('MEMORY_VIEW_CONFLICT',
                                   '旧记忆视角声明限制人物资料，六阶需要作者底稿。单人物模拟请使用沙盘；'
                                   '若只指定叙述视点，请将独立声明改为“叙述视点：人物”。', status=409)
                secrets = self.providers.secret_values()
                memory = MemorySession(self.db,run_row['project_id'],run_row['id'],node_id,
                    chapter_number=chapter['number'],input_ids=context['input_artifact_ids'],
                    task_text=prompt+'\n'+system_prompt,redact=lambda value:prompts.redact_text(value,secrets))
                terminal = writing_tool(node_id) if call_type in {'draft','continuation'} and enabled(self.db,run_row['project_id'],'writing') else None
                if terminal:
                    system_prompt += '\n完成记忆审查后使用 ' + terminal['name'] + ' 交付。阻塞或向上提问仍按原合同。'
                memory.prepare_progress()
                envelope = agent_runtime.request_context(route['protocol'],system_prompt,memory)
                # 装不下最小遗漏清单也先拒绝，不占用本轮的调用名额。
                tools = envelope[1] + (agent_runtime._tools_payload(route['protocol'], [terminal]) if terminal else [])
                prompt, budget = task_memory.prepare(memory,envelope[0],prompt,tools,chapter['plan'],settings=settings)
                context['prompt'] = prompt
            reserve=dict(run_row).get('future_reserve',0)+(1 if call_type=='answer' else 0)
            context["call_id"] = self._begin_call(run_row["id"], node_id, requester, call_type, max_calls,reserve)
            context["observation"] = {"call_id": context["call_id"], "requester": requester, "call_type": call_type,
                                      "transport": "demo" if route["mode"] == "demo" else "waiting", "reasoning_source": ""}
            context["observation"]["context_budget"] = budget
            if memory is not None:
                context['observation']['task_memory_version'] = 'S4.1'
            with self.db.tx() as conn:
                context["log_id"] = self._log_context(conn, run_row, context, "running")
            last_publish, last_cancel_check = 0.0, 0.0
            secrets = self.providers.secret_values()

            def cancelled():
                nonlocal last_cancel_check
                if self._closed or self._stop.is_set():
                    return True
                now = time.monotonic()
                if now - last_cancel_check < 0.15:
                    return False
                last_cancel_check = now
                return bool(self._run_status(run_row["id"])["cancel_requested"])

            def progress(snapshot):
                nonlocal last_publish
                context["output"] = snapshot.get("content") or ""
                context["reasoning"] = snapshot.get("reasoning") or ""
                context["usage"] = snapshot.get("usage")
                context["model"] = snapshot.get("model") or route["model"]
                context["observation"].update(transport=snapshot.get("transport", "stream"),
                    reasoning_source=snapshot.get("reasoning_source", ""))
                context["observation"].update({key: snapshot[key] for key in ("wire_bytes", "text_bytes") if key in snapshot})
                now = time.monotonic()
                if now - last_publish < 0.35:
                    return
                last_publish = now
                # 一次调用对应同一日志，节流写入完整累计快照，避免 token 级写库或日志重复。
                with self.db.tx() as conn:
                    store.update_log(conn, context["log_id"],
                        output=observation.visible_text(context["output"], secrets),
                        reasoning=observation.visible_text(context["reasoning"], secrets),
                        model=observation.visible_text(context["model"], secrets, complete=True),
                        elapsed_seconds=round(now - started, 3), usage=context.get("usage"),
                        observation=context["observation"])
            if route["mode"] == "demo":
                content, usage = demo(), None
            else:
                # 每次工具续接都是一次付费模型请求，复用原 run 的单一预算，不另开额度。
                tool_calls = {}
                def account_memory_request(index):
                    if cancelled():
                        raise ApiError('RUN_CANCELLED', '作者取消；未发起下一次记忆工具请求。', status=409)
                    if memory.assembly:
                        with self.db.read() as conn:
                            memory.check_current(conn)
                    with self.db.read() as conn:
                        spent = len(store.loads(store.run_row(conn,run_row['id'])['calls'],[]))
                        # 首次请求在进入协议循环前已登记，续接尚未登记。
                        remaining = max_calls - spent - reserve + int(index == 0)
                        memory.requests_left = max(1,remaining)
                    if index == 0:
                        return
                    call_id = self._begin_call(run_row['id'], node_id, requester, 'memory_tool', max_calls,reserve)
                    tool_calls[index] = call_id
                    # 每次请求拥有独立日志/账单，不能把会话累计 usage 再写进首次调用。
                    context.update(call_id=call_id, log_id=None, output='', reasoning='', usage=None)
                    context['observation'] = {**context['observation'], 'call_id': call_id,
                                              'call_type': 'memory_tool', 'memory_session': memory.sid}
                    with self.db.tx() as conn:
                        context['log_id'] = self._log_context(conn, run_row, context, 'running')
                def log_memory_response(index, payload):
                    decoded = upstream.decode_payload(payload, route['protocol']) if 'content' not in payload or isinstance(payload.get('content'), list) else payload
                    decoded = {**decoded, **(payload.get('_observation') or {})}
                    context.update(output=decoded.get('content', ''), usage=decoded.get('usage'),
                                   reasoning=decoded.get('reasoning', ''), model=decoded.get('model') or route['model'])
                    with self.db.tx() as conn:
                        self._log_context(conn, run_row, context, 'completed')
                def log_memory_failure(index, error):
                    call_id = tool_calls.get(index)
                    if not call_id:
                        return
                    with self.db.tx() as conn:
                        self._update_call(conn, run_row['id'], call_id, status='cancelled' if cancelled() else 'failed', error_code=getattr(error, 'code', type(error).__name__))
                result = agent_runtime.complete(
                    route=route, system_prompt=system_prompt, prompt=prompt, memory=memory,
                    timeout=float(route['timeout']), on_request=account_memory_request,
                    on_response=log_memory_response, on_failure=log_memory_failure,
                    on_progress=progress, cancelled=cancelled,
                    envelope=envelope, terminal=terminal,
                    max_output_tokens=int(settings.get('max_output_tokens', 0)),
                )
                content = result['content']
                context.update(output=content, usage=result.get('last_usage', result.get('usage')),
                               reasoning=result.get('last_reasoning', result.get('reasoning', '')))
                # 网络返回后取消必须读取数据库，不能沿用 150ms 轮询节流的旧值。
                with self.db.read() as conn:
                    self._assert_current(conn, run_row, inputs, settings, graph_value)
                with self.db.read() as conn:
                    authorized=memory.author_override(conn)
                if memory.missing(content) and not authorized:
                    audit = memory.audit(content)
                    context['memory_audit'] = audit
                    raise ApiError('MEMORY_REVIEW_INCOMPLETE', '记忆审查未通过：必查依据缺少真实查询回执。', status=409, details={'content': content, 'usage': result.get('last_usage', result.get('usage')), 'memory_audit': audit})
                context['memory_session'] = memory
                context['memory_audit'] = memory.audit(content)
                context['observation']['memory_audit'] = context['memory_audit']
                context['memory_events'] = result.get('tool_events', [])
                context['tool_operations'] = result.get('tool_operations', 0)
                context['usage'] = result.get('last_usage', result.get('usage'))
                context['reasoning'] = result.get('last_reasoning', result.get('reasoning', ''))
                context['model'] = result.get('model') or route['model']
                context['observation'].update(transport=result.get('transport'), memory_session=memory.sid, memory_tool_operations=result.get('tool_operations', 0))
                # 完整日志只保存最终模型答复；工具参数/结果单独存入脱敏审计事件。
                usage = result.get('last_usage', result.get('usage'))
                context["model"] = result.get("model") or route["model"]
                context["reasoning"] = result.get('last_reasoning', result.get('reasoning')) or ""
                context["observation"].update(transport=result.get("transport", "buffered"),
                                             reasoning_source=result.get("reasoning_source", ""))
                context["observation"].update({key: result[key] for key in ("wire_bytes", "text_bytes") if key in result})
            content = prompts.redact_text(content, self.providers.secret_values())
            context.update(output=content, usage=usage, elapsed_seconds=round(time.monotonic() - started, 3))
            with self.db.read() as conn:
                self._assert_current(conn, run_row, inputs, settings, graph_value)
            return content, context, route
        except ApiError as exc:
            context.setdefault("elapsed_seconds", round(time.monotonic() - started, 3))
            details = exc.details or {}
            if isinstance(details.get("usage"), dict):
                # 整包响应被判截断时也可能已有账单；不能只靠流式进度回调保留消耗。
                context["usage"] = details["usage"]
            context.setdefault("observation", {}).update({key: details[key] for key in ("wire_bytes", "text_bytes") if key in details})
            for key, source in (("output", "content"), ("reasoning", "reasoning")):
                if details.get(source):
                    context[key] = details[source]
                # 失败/取消可能停在密钥的一半；结束日志也不能释放这段不完整尾巴。
                context[key] = observation.visible_text(context.get(key), self.providers.secret_values())
            if details.get('memory_audit'):
                context['memory_audit'] = details['memory_audit']
            context.setdefault('observation',{}).update(memory_failure=bool(details.get('memory_failure') or exc.code=='MEMORY_REVIEW_INCOMPLETE'))
            if details.get('memory_audit'):
                context['observation']['memory_audit']=details['memory_audit']
            elif memory is not None:
                audit=memory.audit(context.get('output',''))
                context['memory_audit']=audit
                context['observation']['memory_audit']=audit
                if (exc.code in {'BOT_BUDGET','CALL_LIMIT'} and audit['status']=='incomplete'
                        and audit['tool_attempts']):
                    context['observation']['memory_failure']=True
            raise NodeFailure(exc.code, exc.message, status=exc.status, context=context) from exc
        except Exception as exc:
            context["elapsed_seconds"] = round(time.monotonic() - started, 3)
            for key in ("output", "reasoning"):
                context[key] = observation.visible_text(context.get(key), self.providers.secret_values())
            raise NodeFailure("RUN_INTERNAL_ERROR", f"内部错误：{type(exc).__name__}", context=context) from exc

    # ------------------------------------------------------------------
    def _run_node(self, run_id: str, run_row, node_id: str, max_calls: int = 8) -> dict:
        project_id = run_row["project_id"]
        chapter_id = run_row["chapter_id"]
        with self.db.read() as conn:
            workflow = store.ensure_workflow(conn, project_id, chapter_id)
            graph_value = store.loads(workflow["graph"], graph_mod.default_graph())
            settings = store.loads(workflow["settings"], graph_mod.default_settings())
            project = store.project_row(conn, project_id)
            chapter = store.chapter_row(conn, project_id, chapter_id)
            inputs: list[dict] = []
            direct_handles = {
                edge["source"]: edge.get("sourceHandle") or "draft"
                for edge in graph_value.get("edges", [])
                if edge.get("target") == node_id
            }
            # 与画布的 input_handoffs 共用选择器；不能从下游旧稿 parent_ids 倒推本次输入。
            available = store.latest_artifacts_for(conn, chapter_id)
            handoff = store.input_handoff(graph_value, node_id, available)
            by_node = {item["node_id"]: item for item in available}
            for source in handoff["source_nodes"]:
                artifact = by_node.get(source)
                if artifact is None:
                    raise ApiError(
                        "PRECONDITION_MISSING",
                        f"节点 {node_id} 缺少上游 {source} 稿件；请先运行上游节点。",
                        status=409,
                        details={"node_id": node_id, "missing": source},
                    )
                if artifact["stale"]:
                    raise ApiError(
                        "STALE_INPUT",
                        f"节点 {node_id} 的上游 {source} 稿件已过期；不能把旧稿当作本次输入。",
                        status=409,
                        details={"node_id": node_id, "stale_source": source},
                    )
                if not artifact["content"].strip():
                    raise ApiError("EMPTY_BASE_DRAFT", f"节点 {node_id} 的上游 {source} 稿件为空；请先补齐上游稿件。", status=409)
                item = dict(artifact)
                item["via"] = direct_handles.get(source, "ancestor")
                inputs.append(item)
            if node_id == "final":
                workflows.require_review_ready(conn, chapter_id, graph_value)
            decisions: list[dict] = []
            if node_id == "final":
                judge_artifact = store.latest_artifact(conn, chapter_id, "judge")
                if judge_artifact is not None and any(item["id"] == judge_artifact["id"] for item in inputs):
                    decisions = store.decisions_for_artifact(conn, judge_artifact["id"])
                    decisions = prompts.effective_decisions(decisions, judge_artifact["id"])
            project_payload = self._project_payload(project)
            chapter_payload = self._chapter_payload(chapter)
            saved_settings = dict(settings)
            settings = dict(settings)
            if run_row["instruction"]:
                settings["instruction"] = "\n".join(filter(None, [settings.get("instruction", ""), run_row["instruction"]]))
            system_prompt, prompt = prompts.build_prompt(
                conn,
                project_payload,
                chapter_payload,
                node_id,
                inputs,
                settings,
                decisions,
            )
            from .activity import author_context
            clarifications = author_context(conn, project_id, child_id=run_id)
            if clarifications:
                from ..util import canonical_json
                prompt += '\n【作者原始目标与明确回答｜不是已发生事实或批准凭据】\n' + canonical_json(clarifications)
        consultations, consultation_assemblies = [], []
        continuation = prompt
        while True:
            content, context, route = self._invoke(
                run_row, node_id, node_id, "continuation" if consultations else "draft",
                system_prompt, continuation, inputs, saved_settings, graph_value, max_calls,
                lambda: prompts.demo_output(node_id, chapter=chapter_payload, inputs=inputs, settings=settings, decisions=decisions),
            )
            try:
                question = prompts.parse_question(content, node_id, inputs)
            except (ValueError, TypeError) as exc:
                raise NodeFailure("INVALID_QUESTION", f"向上提问无效：{exc}", context=context) from exc
            if question is None:
                if context.get('memory_session'):
                    context['memory_session'].consultation_assemblies = consultation_assemblies
                break
            if len(consultations) >= prompts.MAX_QUESTION_ROUNDS:
                raise NodeFailure("QUESTION_LIMIT", "本节点已完成两轮答疑，仍无法交付；问题留在日志，请作者处理后重试。", context=context)
            record = {"id": new_id("consult"), "requester": node_id, **question}
            context["observation"]["call_type"] = "question"
            with self.db.tx() as conn:
                self._update_call(conn, run_id, context["call_id"], call_type="question", consultation=record)
                self._log_context(conn, run_row, context, "completed")
            target = next(item for item in inputs if item["id"] == question["artifact_id"])
            answer_system, answer_prompt = prompts.consultation_prompt(node_id, question, prompt, consultations, target["content"])
            answer_raw, answer_context, answer_route = self._invoke(
                run_row, question["target"], node_id, "answer", answer_system, answer_prompt,
                inputs, saved_settings, graph_value, max_calls,
                lambda: store.dumps({"status": "needs_author", "answer": "答疑目标为演示模式，无法提供真实决策解释；请配置模型或由作者处理。", "evidence": ""}),
            )
            try:
                answer = prompts.parse_answer(answer_raw, target)
            except (ValueError, TypeError) as exc:
                raise NodeFailure("INVALID_ANSWER", f"上位答复无效：{exc}", context=answer_context) from exc
            record.update(answer=answer, model=answer_context["model"], mode=answer_route["mode"])
            # 上问与回答已进入续写底稿，其装配依赖不因最后一次请求预算不同而丢失。
            for call in (context, answer_context):
                session = call.get('memory_session')
                if session and session.assembly and session.assembly not in consultation_assemblies:
                    consultation_assemblies.append(session.assembly)
            consultations.append(record)
            with self.db.tx() as conn:
                self._update_call(conn, run_id, answer_context["call_id"], consultation=record)
                self._log_context(conn, run_row, answer_context, "completed")
            if answer["status"] != "answered":
                raise NodeFailure("UPSTREAM_" + answer["status"].upper(),
                                  f"{prompts.NODE_TITLES[question['target']]}：{answer['answer']}",
                                  context={**answer_context, "logged": True}, status=409)
            continuation = (prompt + "\n\n【本次上位答疑｜按答复在原职责内继续，不能改写上位稿件】\n"
                            + store.dumps(consultations)
                            + f"\n剩余提问轮次：{prompts.MAX_QUESTION_ROUNDS - len(consultations)}。按原交付格式输出完整成果。")
        if not content.strip():
            raise NodeFailure("EMPTY_DRAFT", "模型返回了空稿件；请重试本节点。", context=context)
        if node_id not in {"actor", "judge"} and content.lstrip().startswith(prompts.BLOCKED_PREFIX):
            raise NodeFailure(
                "DRAFT_BLOCKED", "模型提出协作阻塞，已暂停；请查看具体原因，必要时补充本次决定后重试当前节点。",
                context=context,
            )
        # action 的动作链沿用普通文本稿件保存并原样交接，场景化只由 scene 完成。
        # 此处不把链条转换为正文，也不以 A1/字段名强校验旧稿；格式职责由提示词约束。
        source = next((item["content"] for item in inputs if item["node_id"] == "voice"), None)
        from .structured_delivery import enabled
        review = prompts.parse_review(
            node_id, content, source_text=source if route["mode"] != "demo" else None,
            open_questions=enabled(self.db, run_row['project_id'], 'review'),
        ) if node_id in {"actor", "judge"} else None
        if node_id == 'action':
            try:
                content, review = dialogue.action_knowledge(content,{p['id'] for p in project_payload['characters']})
            except (TypeError,ValueError) as exc:
                raise NodeFailure("INCOMPLETE_ACTION",str(exc),context=context) from exc
        if node_id == "scene" and (route["mode"] != "demo" or content.lstrip().startswith("{")):
            try:
                content, review = dialogue.parse_scene(content, prompts.PROMPT_VERSION)
                parent = next(i for i in inputs if i['node_id']=='action')
                dialogue.require_planned_changes((parent.get('review') or {}).get('knowledge_plan',[]),review['knowledge_changes'])
                review["attribution"] = attribution.seed(content, review["dialogue_notes"], project_payload["characters"])
            except (ValueError, TypeError) as exc:
                raise NodeFailure("INCOMPLETE_SCENE", f"场景交付不完整：{exc}。原始输出保留在日志，未覆盖已有稿件。",
                                  context=context) from exc
        if node_id == "voice":
            try:
                content, updates = attribution.parse_voice(content)
                review = {"kind": "dialogue", "valid": True, "dialogue_notes": [],
                          "attribution": attribution.update(attribution.source(inputs, node_id), content, updates, project_payload["characters"])}
            except (ValueError, TypeError) as exc:
                raise NodeFailure("INCOMPLETE_VOICE", f"声线归属交付不完整：{exc}。原响应保留，未覆盖旧稿。", context=context) from exc
        if node_id in {"rhetoric", "voice"}:
            try:
                dialogue.require_clean_prose(content)
            except ValueError as exc:
                raise NodeFailure("ANNOTATION_IN_PROSE", str(exc), context=context) from exc
        if node_id == "rhetoric":
            # 批注由程序传递，不占额外模型调用；原句失配保留语境，不伪造改写后的定位。
            scene = next((item for item in inputs if item["node_id"] == "scene"), None)
            review = dialogue.handoff(scene, content)
            origin = attribution.source(inputs, node_id)
            if origin:
                review = {**(review or {"kind": "dialogue", "valid": True, "dialogue_notes": []}),
                          "attribution": attribution.carry(origin, content)}
        if node_id == "final" and route["mode"] != "demo":
            try:
                content, review = prompts.parse_final(content, decisions)
                review["attribution"] = attribution.update(attribution.source(inputs, node_id), content,
                                                          review.pop("_dialogue_updates", []), project_payload["characters"])
            except (ValueError, TypeError) as exc:
                raise NodeFailure(
                    "INCOMPLETE_FINAL", f"定稿交付不完整：{exc}。原始输出保留在日志中，未覆盖已有稿件。",
                    context=context,
                ) from exc
        if node_id in {"scene","rhetoric","voice","final"}:
            base = {"rhetoric":"scene","voice":"rhetoric","final":"voice"}.get(node_id)
            parent = next((i for i in inputs if i["node_id"]==base),{})
            changes = (review or {}).get("knowledge_changes") or (parent.get("review") or {}).get("knowledge_changes",[])
            if changes:
                try:
                    validated = dialogue.knowledge_changes(changes,content,profiles={p["id"] for p in project_payload["characters"]})
                except ValueError as exc:
                    raise NodeFailure("KNOWLEDGE_REVIEW_REQUIRED", str(exc),context=context) from exc
                review = dict(review or {},knowledge_changes=validated,knowledge_content_hash=sha256_text(content))
        clarifications = prompts.inherited_consultations(inputs) + consultations
        if clarifications:
            review = {**(review or {"kind": "collaboration", "valid": True}), "consultations": clarifications}
        memory_session = context.get('memory_session')
        memory_audit = context.get('memory_audit')
        if memory_session is not None:
            try:
                with self.db.read() as conn:
                    memory_session.check_current(conn)
            except ApiError as exc:
                raise NodeFailure(exc.code, exc.message, context=context, status=exc.status) from exc
            review = {**(review or {}), 'memory_audit': memory_audit}
        if node_id in {"actor", "judge"} and review is not None and not review.get("valid"):
            # 非法裁判/演员 JSON 不丢弃：保留原始输出为稿件版本并标该次运行失败。
            with self.db.tx() as conn:
                self._validate_commit(conn, run_row, inputs, saved_settings, graph_value, context)
                artifact = store.insert_artifact(
                    conn,
                    project_id=project_id,
                    chapter_id=chapter_id,
                    node_id=node_id,
                    content=content,
                    revision=store.next_artifact_revision(conn, chapter_id, node_id),
                    parent_ids=[item["id"] for item in inputs],
                    stale=False,
                    mode=route["mode"],
                    model=context["model"],
                    run_id=run_id,
                    review=review,
                )
                store.mark_downstream_stale(conn, chapter_id, graph_value, node_id)
                conn.execute(
                    "UPDATE v2_workflows SET updated_at=? WHERE chapter_id=?",
                    (_now(), chapter_id),
                )
            context["artifact_id"] = artifact["id"]
            raise NodeFailure(
                "INVALID_REVIEW",
                f"演员/裁判交付校验未通过：{review.get('error', '未知校验原因')}。原始输出已保留，未继续流转。",
                context=context,
            )
        with self.db.tx() as conn:
            self._validate_commit(conn, run_row, inputs, saved_settings, graph_value, context)
            artifact = store.insert_artifact(
                conn,
                project_id=project_id,
                chapter_id=chapter_id,
                node_id=node_id,
                content=content,
                revision=store.next_artifact_revision(conn, chapter_id, node_id),
                parent_ids=[item["id"] for item in inputs],
                stale=False,
                mode=route["mode"],
                model=context["model"],
                run_id=run_id,
                review=review,
            )
            store.mark_downstream_stale(conn, chapter_id, graph_value, node_id)
            if context.get('memory_session') is not None:
                # 只在有效成果落库后发布本岗工作笔记；它仍是来源绑定的工作资料，不是正式事实。
                from .agent_memory import bind_sessions
                bind_sessions(conn, [context['memory_session']], artifact['id'], content)
            conn.execute(
                "UPDATE v2_workflows SET updated_at=? WHERE chapter_id=?",
                (_now(), chapter_id),
            )
            self._log_context(conn, run_row, context, "completed", artifact_id=artifact["id"])
            self._update_call(conn, run_id, context["call_id"], revision=artifact["revision"])
        return artifact

    def _validate_commit(self, conn, run_row, inputs, settings, graph_value, context) -> None:
        try:
            self._assert_current(conn, run_row, inputs, settings, graph_value)
            session = context.get('memory_session')
            if session is not None:
                session.check_current(conn)
                if session.missing(context.get('output', '')) and not session.author_override(conn):
                    raise ApiError('MEMORY_REVIEW_INCOMPLETE', '记忆审查回执缺少必查项，未保存稿件。', status=409, details={'memory_audit': session.audit(context.get('output', ''))})
        except ApiError as exc:
            raise NodeFailure(exc.code, exc.message, status=exc.status, context=context) from exc

    @staticmethod
    def _project_payload(row) -> dict:
        from .. import repo

        return repo.project_payload(row)

    @staticmethod
    def _chapter_payload(row) -> dict:
        from .. import repo

        return repo.chapter_payload(row)


# 延迟导入避免循环（workflows 依赖 store/graph/prompts，不依赖 engine）
from . import workflows  # noqa: E402

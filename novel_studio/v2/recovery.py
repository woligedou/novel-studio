"""Revalidate a retained final response without invoking a model or editing its prose."""
from __future__ import annotations

from .. import repo
from ..errors import ApiError, not_found, stale_revision
from ..util import canonical_json, new_id, require_int, utc_now
from . import attribution, graph, prompts, store, workflows
from .agent_memory import source_valid


def recover_final(db, project_id: str, chapter_id: str, run_id: str, body: dict, secrets: list[str]) -> dict:
    expected = require_int(body.get("expected_revision"), "expected_revision", minimum=0, maximum=10**9)
    with db.tx() as conn:
        from .plot_store import require_legacy
        require_legacy(conn, project_id)
        workflow = store.ensure_workflow(conn, project_id, chapter_id)
        run = store.run_row(conn, run_id)
        if run is None or run["project_id"] != project_id or run["chapter_id"] != chapter_id:
            raise not_found("RUN_NOT_FOUND", "运行不存在或不属于该章节。")
        if expected != workflow["revision"]:
            raise stale_revision(expected, workflow["revision"])
        workflows._require_no_active_run(conn, chapter_id)
        if not run["baseline"] or not workflows.fingerprint_matches(conn, project_id, chapter_id, run["baseline"]):
            raise ApiError("INPUT_CHANGED", "作者资料或章计划已改变；旧响应不能作为当前定稿恢复。", status=409)
        latest_final = store.latest_artifact(conn, chapter_id, "final")
        if latest_final:
            recovery = (latest_final.get("review") or {}).get("recovery") or {}
            if recovery.get("source_run_id") == run_id and not latest_final["stale"] and source_valid(conn,latest_final['id']):
                return {**workflows.workflow_payload(conn, workflow), "artifact": latest_final}
            raise ApiError("RECOVERY_FINAL_EXISTS", "已有定稿版本；不以旧日志覆盖当前稿件。", status=409)
        latest_run = conn.execute("SELECT id FROM v2_runs WHERE chapter_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (chapter_id,)).fetchone()
        calls = store.loads(run["calls"], [])
        if (latest_run["id"] != run_id or run["status"] != "failed" or run["current_node"] != "final"
                or run["cancel_requested"] or not (run["error"] or "").startswith("INCOMPLETE_FINAL:") or not calls):
            raise ApiError("FINAL_NOT_RECOVERABLE", "仅能恢复最新一次因交付校验失败而保留的完整定稿响应。", status=409)
        log = conn.execute("SELECT * FROM v2_logs WHERE id=? AND run_id=? AND chapter_id=? AND project_id=?",
                           (calls[-1].get("log_id"), run_id, chapter_id, project_id)).fetchone()
        if (log is None or log["node_id"] != "final" or log["status"] != "failed"
                or not log["error"].startswith("INCOMPLETE_FINAL:")):
            raise ApiError("FINAL_NOT_RECOVERABLE", "未找到对应的完整定稿响应。", status=409)
        graph_value = store.loads(workflow["graph"], graph.default_graph())
        settings = store.loads(workflow["settings"], graph.default_settings())
        available = store.latest_artifacts_for(conn, chapter_id)
        handoff = store.input_handoff(graph_value, "final", available)
        input_ids = store.loads(log["input_artifact_ids"], [])
        if not handoff["ready"] or set(handoff["artifact_ids"]) != set(input_ids):
            raise ApiError("STALE_INPUT", "上游稿件已改变或失效；旧响应不能作为当前定稿恢复。", status=409)
        by_id = {item["id"]: item for item in available}
        inputs = [by_id[identifier] for identifier in input_ids]
        workflows.require_review_ready(conn, chapter_id, graph_value)
        judge = next((item for item in inputs if item["node_id"] == "judge"), None)
        decisions = prompts.effective_decisions(store.decisions_for_artifact(conn, judge["id"]), judge["id"]) if judge else []
        if run["instruction"]:
            settings["instruction"] = "\n".join(filter(None, [settings.get("instruction", ""), run["instruction"]]))
        _, current_prompt = prompts.build_prompt(conn, repo.project_payload(store.project_row(conn, project_id)),
            repo.chapter_payload(store.chapter_row(conn, project_id, chapter_id)), "final", inputs, settings, decisions)
        consultations = [call["consultation"] for call in calls[:-1]
                         if call.get("call_type") == "answer" and call.get("requester") == "final"
                         and (call.get("consultation") or {}).get("answer", {}).get("status") == "answered"]
        if consultations:
            current_prompt += ("\n\n【本次上位答疑｜按答复在原职责内继续，不能改写上位稿件】\n" + store.dumps(consultations)
                + f"\n剩余提问轮次：{prompts.MAX_QUESTION_ROUNDS - len(consultations)}。按原交付格式输出完整成果。")
        observed = store.loads(log['observation'],{})
        if observed.get('task_memory_version'):
            from . import task_memory
            dep = conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=? AND project_id=?',
                               (log['id'],project_id)).fetchone()
            receipts = store.loads(dep['evidence'],{}).get('assemblies',[]) if dep else []
            if not receipts or not source_valid(conn,log['id']):
                raise ApiError('INPUT_CHANGED','本次定稿使用的记忆材料已变化或缺少凭证，不能恢复。',status=409)
            # 用原始装配预算重放，不按当前窗口裁剪，也不根据正文里的分隔符猜边界。
            current_prompt += task_memory.LABEL + canonical_json(task_memory.replay(conn,project_id,receipts[-1],{}))
        # Prompt versions may change to repair validation; all creative inputs must match.
        current_prompt = prompts.redact_text(current_prompt, secrets)
        if current_prompt.partition("\n\n")[2] != log["prompt"].partition("\n\n")[2]:
            raise ApiError("INPUT_CHANGED", "创作约束、依赖关系或作者决定已改变；请基于当前输入重试。", status=409)
        try:
            content, review = prompts.parse_final(log["output"], decisions)
            review["attribution"] = attribution.update(attribution.source(inputs, "final"), content,
                review.pop("_dialogue_updates", []), repo.project_payload(store.project_row(conn, project_id))["characters"])
            changes=next(((i.get('review') or {}).get('knowledge_changes',[]) for i in inputs if i['node_id']=='voice'),[])
            if changes:
                from .dialogue import knowledge_changes
                from ..util import sha256_text
                review.update(knowledge_changes=knowledge_changes(changes,content,
                    profiles={p['id'] for p in repo.project_payload(store.project_row(conn,project_id))['characters']}),knowledge_content_hash=sha256_text(content))
        except (TypeError, ValueError) as exc:
            raise ApiError("INCOMPLETE_FINAL", f"保留的响应仍未通过校验：{exc}。正文与原始日志继续保留。", status=422) from exc
        clarifications = prompts.inherited_consultations(inputs) + consultations
        if clarifications:
            review["consultations"] = clarifications
        review["recovery"] = {"source_run_id": run_id, "source_log_id": log["id"], "method": "local_revalidation"}
        recovery_run_id, now = new_id("run"), utc_now()
        conn.execute("INSERT INTO v2_runs(id, project_id, chapter_id, node_id, sequence, instruction, status, current_node, error, calls, baseline, created_at, updated_at) "
                     "VALUES(?, ?, ?, 'final', 0, ?, 'completed', 'final', '', '[]', ?, ?, ?)",
                     (recovery_run_id, project_id, chapter_id, run["instruction"], run["baseline"], now, now))
        artifact = store.insert_artifact(conn, project_id=project_id, chapter_id=chapter_id, node_id="final", content=content,
            revision=store.next_artifact_revision(conn, chapter_id, "final"), parent_ids=input_ids, stale=False,
            mode="remote", model=log["model"], run_id=recovery_run_id, review=review)
        if observed.get('task_memory_version'):
            conn.execute('INSERT INTO v3_agent_memory_dependencies SELECT ?,project_id,chapter_number,fingerprint,evidence '
                         'FROM v3_agent_memory_dependencies WHERE source_id=?',(artifact['id'],log['id']))
        store.insert_log(conn, project_id=project_id, chapter_id=chapter_id, run_id=recovery_run_id, node_id="final",
            provider_name=log["provider_name"], model=log["model"], status="completed", elapsed_seconds=0,
            prompt=f"本地重新校验日志 {log['id']}；未调用模型，正文逐字保留。", output=content,
            input_artifact_ids=input_ids, artifact_id=artifact["id"])
        workflows._bump_revision(conn, chapter_id)
        return {**workflows.workflow_payload(conn, store.workflow_row(conn, chapter_id)), "artifact": artifact}

"""章节工作流：画布图/设置保存、稿件历史、人工版本与作者决定。

约定：
* GET/PUT 返回完整 Workflow（含 artifacts/runs/decisions）；
* 只有拓扑或设置真变化才把既有稿件标 stale，单纯拖动节点/缩放不废稿；
* 任何人工写入都产生新版本，绝不覆盖旧稿；
* 作者决定只记录，不直接改稿；决定使相关下游稿件 stale；
* 所有写入做乐观锁（expected_revision）。
"""

from __future__ import annotations

from typing import Any

from ..errors import ApiError, bad_request, not_found, stale_revision, validation
from ..util import (
    MAX_INSTRUCTION,
    MAX_TEXT,
    canonical_json,
    new_id,
    require_int,
    require_text,
    sha256_text,
    utc_now,
)
from . import graph as graph_mod
from . import prompts, store

DECISION_MAX = 2000
MANUAL_MAX = MAX_TEXT


def workflow_payload(conn, row) -> dict:
    graph_value = store.loads(row["graph"], graph_mod.default_graph())
    settings = store.loads(row["settings"], graph_mod.default_settings())
    artifacts = store.artifacts_for(conn, row["chapter_id"])
    return {
        "revision": int(row["revision"]),
        "graph": graph_value,
        "settings": settings,
        "artifacts": artifacts,
        "input_handoffs": {
            node["id"]: store.input_handoff(graph_value, node["id"], artifacts)
            for node in graph_value["nodes"]
        },
        "automatic_start": automatic_start(conn, row["chapter_id"], graph_value, artifacts),
        "runs": store.runs_for(conn, row["chapter_id"]),
        "decisions": store.decisions_for(conn, row["chapter_id"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def automatic_start(conn, chapter_id: str, graph_value: dict, artifacts: list[dict]) -> dict:
    """Resume after the contiguous valid prefix, never after an unrelated timestamp."""
    latest = {}
    for artifact in artifacts:
        previous = latest.get(artifact["node_id"])
        if previous is None or artifact["revision"] > previous["revision"]:
            latest[artifact["node_id"]] = artifact
    path = graph_mod.plan_nodes(graph_value, "skeleton", True)
    anchor = None
    for index, node_id in enumerate(path):
        artifact = latest.get(node_id)
        valid = bool(artifact and not artifact["stale"] and artifact["content"].strip())
        if valid and node_id in {"actor", "judge"}:
            valid = (artifact.get("review") or {}).get("valid") is True
        if valid and (artifact.get("review") or {}).get("valid") is False:
            valid = False
        if not valid:
            blocked = ""
            if node_id == "final":
                try:
                    require_review_ready(conn, chapter_id, graph_value)
                except ApiError as exc:
                    blocked = exc.message
            return {"node_id": node_id, "plan": path[index:], "anchor": anchor,
                    "complete": False, "blocked": bool(blocked), "reason": blocked}
        if node_id in graph_mod.AUTHORITY_NODES:
            anchor = {"node_id": node_id, "artifact_id": artifact["id"], "revision": artifact["revision"]}
    return {"node_id": None, "plan": [], "anchor": anchor, "complete": True, "blocked": False, "reason": "当前最新有效定稿已完成。"}


def _ensure(conn, project_id: str, chapter_id: str):
    return store.ensure_workflow(conn, project_id, chapter_id)


def input_fingerprint(conn, project_id: str, chapter_id: str, *, legacy_revision=False) -> str:
    """运行/稿件依赖的作者输入基线：作品设定、本章稿、前文已签收版本。

    任何一项在运行期间变化，都不能把基于旧输入得到的输出当成有效结果。
    """

    project = store.project_row(conn, project_id)
    chapter = store.chapter_row(conn, project_id, chapter_id)
    if project is None or chapter is None:
        raise not_found("CHAPTER_NOT_FOUND", "作品或章节不存在。")
    earlier = [
        dict(row)
        for row in conn.execute(
            "SELECT v.number, v.revision, v.content_hash FROM chapter_versions v "
            "JOIN chapters c ON c.id = v.chapter_id AND c.committed_revision = v.revision "
            "WHERE v.project_id = ? AND v.number < ? ORDER BY v.number",
            (project_id, int(chapter["number"])),
        ).fetchall()
    ]
    payload = {
        "project": {
            "title": project["title"],
            "genre": project["genre"],
            "premise": project["premise"],
            "world": project["world"],
            "outline": project["outline"],
            "characters": project["characters"],
        },
        "chapter": {
            "id": chapter["id"],
            "number": chapter["number"],
            "title": chapter["title"],
            "plan": chapter["plan"],
            "annotations": chapter["annotations"],
            "revision": chapter["revision"],
        },
        "earlier_committed": earlier,
    }
    if legacy_revision:
        payload["project"]["world_revision"] = project["world_revision"]
    from .steward import active_memories

    payload["memory_baselines"] = [
        {"id": item["id"], "valid": item["valid"]}
        for item in active_memories(conn, project_id, before=int(chapter["number"]))
    ]
    from .creation_context import chapter_link
    from .agent_memory import rule_fingerprint
    rules = rule_fingerprint(conn,project_id,int(chapter['number']))
    if rules:
        payload['memory_rules'] = rules
    link = chapter_link(conn, project_id, chapter_id)
    # 仅纳入新工作区建立的关联，旧章节不会因部署新增字段而集体过期。
    if link is not None:
        payload['creation_plan'] = link
    return sha256_text(canonical_json(payload))


def fingerprint_matches(conn, project_id, chapter_id, value):
    # 旧缓存仅在当前全部语义字段一致时兼容；不清除已有 stale，也不接受旧世界版本的猜测。
    return value == input_fingerprint(conn, project_id, chapter_id) or value == input_fingerprint(
        conn, project_id, chapter_id, legacy_revision=True)


def refresh_workflow_fingerprint(conn, project_id: str, chapter_id: str) -> None:
    """GET/PUT 时检测输入变化；变化则让既有稿件失效（不删除、不改内容）。"""

    row = store.workflow_row(conn, chapter_id)
    if row is None:
        return
    from .agent_memory import source_valid
    # 只沿实际读取凭证和稿件 parent_ids 传播，不因同项目的无关记忆变化废掉整章。
    invalid = {a['id'] for a in conn.execute('SELECT id FROM v2_artifacts WHERE chapter_id=? AND stale=1',(chapter_id,))}
    for a in conn.execute('SELECT a.id,a.parent_ids,d.source_id FROM v2_artifacts a LEFT JOIN v3_agent_memory_dependencies d ON d.source_id=a.id WHERE a.chapter_id=? AND a.stale=0 ORDER BY a.rowid',(chapter_id,)).fetchall():
        if invalid.intersection(store.loads(a['parent_ids'],[])) or (a['source_id'] and not source_valid(conn,a['id'])):
            conn.execute('UPDATE v2_artifacts SET stale=1 WHERE id=?',(a['id'],)); invalid.add(a['id'])
    current = input_fingerprint(conn, project_id, chapter_id)
    if row["input_fingerprint"] == current:
        return
    # 旧记忆库每次签收都会增加 world_revision，实际设定与前文已另有完整依赖。
    # 单纯格式迁移不应失效；真正输入变化照常标记，既有过期记录也不会被自动复活。
    if row["input_fingerprint"] != input_fingerprint(conn, project_id, chapter_id, legacy_revision=True):
        store.mark_all_stale(conn, chapter_id)
    conn.execute(
        "UPDATE v2_workflows SET input_fingerprint=?, updated_at=? WHERE chapter_id=?",
        (current, utc_now(), chapter_id),
    )


def get_workflow(db, project_id: str, chapter_id: str) -> dict:
    with db.tx() as conn:
        _ensure(conn, project_id, chapter_id)
        refresh_workflow_fingerprint(conn, project_id, chapter_id)
        row = _ensure(conn, project_id, chapter_id)
        return workflow_payload(conn, row)


def put_workflow(db, project_id: str, chapter_id: str, body: dict) -> dict:
    expected = require_int(
        body.get("expected_revision"), "expected_revision", minimum=0, maximum=10**9
    )
    with db.tx() as conn:
        _ensure(conn, project_id, chapter_id)
        refresh_workflow_fingerprint(conn, project_id, chapter_id)
        row = _ensure(conn, project_id, chapter_id)
        actual = int(row["revision"])
        if expected != actual:
            raise stale_revision(expected, actual)
        old_graph = store.loads(row["graph"], graph_mod.default_graph())
        old_settings = store.loads(row["settings"], graph_mod.default_settings())
        new_graph = old_graph
        if "graph" in body and body.get("graph") is not None:
            new_graph = graph_mod.validate_graph(body.get("graph"))
        new_settings = old_settings
        if "settings" in body and body.get("settings") is not None:
            new_settings = graph_mod.normalize_settings(body.get("settings"), old_settings)
        topology_changed = (
            graph_mod.topology_signature(old_graph)
            != graph_mod.topology_signature(new_graph)
        )
        # Execution budgets do not alter creative constraints or invalidate drafts.
        settings_changed = any(new_settings.get(key) != old_settings.get(key)
                               for key in graph_mod.SETTINGS_KEYS - {"max_calls", "pause_after_skeleton", "context_window_tokens", "max_output_tokens"})
        now = utc_now()
        current_fingerprint = input_fingerprint(conn, project_id, chapter_id)
        conn.execute(
            "UPDATE v2_workflows SET revision=?, graph=?, settings=?, input_fingerprint=?, "
            "updated_at=? WHERE chapter_id=?",
            (
                actual + 1,
                store.dumps(new_graph),
                store.dumps(new_settings),
                current_fingerprint,
                now,
                chapter_id,
            ),
        )
        if topology_changed or settings_changed:
            store.mark_all_stale(conn, chapter_id)
        # Manual reference edits supersede the library selection. Otherwise the
        # library would claim an old sample is active while prompts use new text.
        for field, kind in (("style_sample", "style"), ("voice_samples", "voice")):
            if new_settings.get(field) != old_settings.get(field):
                conn.execute(
                    "UPDATE v2_samples SET selected = 0 WHERE chapter_id = ? AND kind = ?",
                    (chapter_id, kind),
                )
        row = _ensure(conn, project_id, chapter_id)
        return workflow_payload(conn, row)


def _node_exists(graph_value: dict, node_id: str) -> bool:
    return any(node.get("id") == node_id for node in graph_value.get("nodes", []))


def _require_no_active_run(conn, chapter_id: str) -> None:
    row = conn.execute(
        "SELECT id FROM v2_runs WHERE chapter_id = ? AND status = 'running' LIMIT 1",
        (chapter_id,),
    ).fetchone()
    if row is not None:
        raise ApiError(
            "RUN_ALREADY_ACTIVE",
            "该章节有运行中的任务；运行期间不能人工改稿或记录决定。",
            status=409,
            details={"run_id": row["id"]},
        )


def _bump_revision(conn, chapter_id: str) -> None:
    conn.execute(
        "UPDATE v2_workflows SET revision = revision + 1, updated_at = ? WHERE chapter_id = ?",
        (utc_now(), chapter_id),
    )


def _parent_ids(conn, chapter_id: str, graph_value: dict, node_id: str) -> list[str]:
    """人工版本同样受顺序约束：前置必须存在且未过期。"""

    parents: list[str] = []
    for source in graph_mod.incoming_sources(graph_value, node_id):
        artifact = store.latest_artifact(conn, chapter_id, source)
        if artifact is None:
            raise ApiError(
                "PRECONDITION_MISSING",
                f"节点 {node_id} 缺少上游 {source} 稿件；不能绕过执行顺序。",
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
        parents.append(artifact["id"])
    return parents


def add_manual_artifact(
    db, project_id: str, chapter_id: str, body: dict
) -> dict:
    node_id = require_text(
        body.get("node_id"), "node_id", max_length=40, allow_empty=False
    ).strip()
    content = require_text(
        body.get("content"), "content", max_length=MANUAL_MAX, allow_empty=True
    )
    expected = require_int(
        body.get("expected_revision"), "expected_revision", minimum=0, maximum=10**9
    )
    with db.tx() as conn:
        row = _ensure(conn, project_id, chapter_id)
        actual = int(row["revision"])
        if expected != actual:
            raise stale_revision(expected, actual)
        _require_no_active_run(conn, chapter_id)
        graph_value = store.loads(row["graph"], graph_mod.default_graph())
        if not _node_exists(graph_value, node_id):
            raise not_found("NODE_NOT_FOUND", "画布不存在该节点。")
        # 人工稿也不能绕过顺序：前置缺失/过期直接拒绝。
        parent_ids = _parent_ids(conn, chapter_id, graph_value, node_id)
        review = None
        if node_id in {"scene", "rhetoric", "voice", "final"}:
            from . import dialogue

            try:
                dialogue.require_clean_prose(content)
            except ValueError as exc:
                raise validation(str(exc)) from exc
        if node_id in {"scene", "rhetoric", "voice", "final"}:
            # 编辑历史版时必须绑定所选版本，不能把最新稿的批注移接到历史正文上。
            source_id = body.get("source_artifact_id")
            if source_id is not None:
                source_id = require_text(source_id, "source_artifact_id", max_length=100, allow_empty=False)
                source_row = store.artifact_row(conn, source_id)
                if (not source_row or source_row["project_id"] != project_id or
                        source_row["chapter_id"] != chapter_id or source_row["node_id"] != node_id):
                    raise validation("批注来源必须是本章同一稿位的现有版本")
                source = store.artifact_payload(source_row)
            else:
                source = store.latest_artifact(conn, chapter_id, node_id)
            review = dialogue.manual_review(source, content)
            if node_id == "rhetoric" and review is None:
                review = dialogue.handoff(store.latest_artifact(conn, chapter_id, "scene"), content)
                if review:
                    review["dialogue_status"] = "needs_review"
            from . import attribution
            origin = source
            if not origin and node_id in {"voice", "final"}:
                origin = store.latest_artifact(conn, chapter_id, "rhetoric" if node_id == "voice" else "voice")
            if origin and not origin.get("stale") and (origin.get("review") or {}).get("attribution"):
                review = {**(review or {"kind": "dialogue", "valid": True, "dialogue_notes": []}),
                          "attribution": attribution.carry(origin, content)}
            changes=body.get('knowledge_changes',(review or {}).get('knowledge_changes') or ((origin or {}).get('review') or {}).get('knowledge_changes',[]))
            if changes or 'knowledge_changes' in body:
                from .. import repo
                people=repo.project_payload(store.project_row(conn,project_id))['characters']
                try:
                    checked=dialogue.knowledge_changes(changes,content,profiles={p['id'] for p in people})
                    inherited=((origin or {}).get('review') or {}).get('knowledge_changes',[])
                    if any(c['dependent_action'] in content and not any(n['holder']==c['holder'] and n['dependent_action']==c['dependent_action'] for n in checked) for c in inherited):
                        raise ValueError('依赖行为仍在稿内，不能移除相应知情依据。')
                except ValueError as exc: raise validation(str(exc)) from exc
                review=dict(review or {},knowledge_changes=checked,knowledge_content_hash=sha256_text(content))
            if node_id=='scene':
                action=store.latest_artifact(conn,chapter_id,'action') or {}
                try:
                    dialogue.require_planned_changes((action.get('review') or {}).get('knowledge_plan',[]),
                                                     (review or {}).get('knowledge_changes',[]))
                except ValueError as exc:
                    raise validation(str(exc)) from exc
        if node_id in {"actor", "judge"}:
            review = prompts.parse_review(node_id, content)
            if not review.get("valid"):
                raise validation(
                    f"人工 {node_id} 稿件不是有效的结构化结果，未保存。",
                    details={"code": "INVALID_REVIEW", "error": review.get("error")},
                )
        if node_id == "final":
            require_review_ready(conn, chapter_id, graph_value)
        revision = store.next_artifact_revision(conn, chapter_id, node_id)
        artifact = store.insert_artifact(
            conn,
            project_id=project_id,
            chapter_id=chapter_id,
            node_id=node_id,
            content=content,
            revision=revision,
            parent_ids=parent_ids,
            stale=False,
            mode="manual",
            model="manual",
            run_id=None,
            review=review,
        )
        store.mark_downstream_stale(conn, chapter_id, graph_value, node_id)
        _bump_revision(conn, chapter_id)
        row = _ensure(conn, project_id, chapter_id)
        payload = workflow_payload(conn, row)
        payload["artifact"] = artifact
        return payload


def _parse_issue_choices(body: dict, blocking: list[dict]) -> list[dict]:
    raw = body.get("issue_choices")
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 50:
        raise validation(
            "issue_choices 必须是数组（最多 50 项）。",
            details={"field": "issue_choices"},
        )
    parsed: list[dict] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise validation(
                "issue_choices 的每一项必须是对象。",
                details={"field": f"issue_choices[{index}]"},
            )
        issue_index = item.get("issue_index")
        if isinstance(issue_index, bool) or not isinstance(issue_index, int):
            raise validation(
                "issue_index 必须是整数。",
                details={"field": f"issue_choices[{index}].issue_index"},
            )
        if issue_index < 0 or issue_index >= len(blocking):
            raise validation(
                "issue_index 超出本次裁判重大问题范围。",
                details={
                    "field": f"issue_choices[{index}].issue_index",
                    "issue_count": len(blocking),
                },
            )
        if issue_index in seen:
            raise validation(
                "同一 issue_index 不能重复提交。",
                details={"field": f"issue_choices[{index}].issue_index"},
            )
        seen.add(issue_index)
        choice = require_text(
            item.get("choice"),
            f"issue_choices[{index}].choice",
            max_length=DECISION_MAX,
            allow_empty=False,
        ).strip()
        reason = require_text(
            item.get("reason"),
            f"issue_choices[{index}].reason",
            max_length=DECISION_MAX,
            allow_empty=True,
        )
        parsed.append({"issue_index": issue_index, "choice": choice, "reason": reason})
    return parsed


def add_decision(db, project_id: str, chapter_id: str, body: dict) -> dict:
    artifact_id = require_text(
        body.get("artifact_id"), "artifact_id", max_length=80, allow_empty=False
    ).strip()
    reason = require_text(
        body.get("reason"), "reason", max_length=DECISION_MAX, allow_empty=True
    )
    issue_choices = body.get("issue_choices")
    choice = body.get("choice")
    if issue_choices is None:
        choice = require_text(
            choice, "choice", max_length=DECISION_MAX, allow_empty=False
        ).strip()
    else:
        choice = require_text(
            choice or "", "choice", max_length=DECISION_MAX, allow_empty=True
        ).strip()
    with db.tx() as conn:
        row = _ensure(conn, project_id, chapter_id)
        _require_no_active_run(conn, chapter_id)
        artifact = store.artifact_row(conn, artifact_id)
        if artifact is None or artifact["chapter_id"] != chapter_id:
            raise not_found("ARTIFACT_NOT_FOUND", "稿件不存在或不属于该章节。")
        artifact = store.artifact_payload(artifact)
        if artifact["node_id"] != "judge":
            raise validation(
                "作者决定只能记录在裁判稿件上。",
                details={"code": "DECISION_NOT_JUDGE", "node_id": artifact["node_id"]},
            )
        latest_judge = store.latest_artifact(conn, chapter_id, "judge")
        if latest_judge is None or latest_judge["id"] != artifact_id:
            raise ApiError(
                "DECISION_REQUIRES_LATEST_JUDGE",
                "只能对本章最新一版裁判结果记录决定。",
                status=409,
                details={"artifact_id": artifact_id},
            )
        if artifact["stale"]:
            raise ApiError(
                "DECISION_JUDGE_STALE",
                "裁判结果已过期，请先重新运行裁判再记录决定。",
                status=409,
                details={"artifact_id": artifact_id},
            )
        review = artifact.get("review")
        if not isinstance(review, dict) or not review.get("valid"):
            raise validation(
                "裁判输出不是有效结构，不能据此记录作者决定。",
                details={"code": "INVALID_REVIEW", "artifact_id": artifact_id},
            )
        blocking = prompts.review_blocking_issues(review)
        parsed_choices = _parse_issue_choices(body, blocking)
        if issue_choices is not None and not parsed_choices:
            raise validation(
                "issue_choices 不能为空数组；若没有重大问题，请使用 choice 记录总体决定。",
                details={"field": "issue_choices"},
            )
        now = utc_now()
        if parsed_choices:
            for item in parsed_choices:
                conn.execute(
                    "INSERT INTO v2_decisions(id, project_id, chapter_id, artifact_id, "
                    "choice, reason, issue_index, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new_id("dec"),
                        project_id,
                        chapter_id,
                        artifact_id,
                        item["choice"],
                        item["reason"] or reason,
                        item["issue_index"],
                        now,
                    ),
                )
        else:
            conn.execute(
                "INSERT INTO v2_decisions(id, project_id, chapter_id, artifact_id, choice, "
                "reason, issue_index, created_at) VALUES(?, ?, ?, ?, ?, ?, NULL, ?)",
                (new_id("dec"), project_id, chapter_id, artifact_id, choice, reason, now),
            )
        graph_value = store.loads(row["graph"], graph_mod.default_graph())
        store.mark_downstream_stale(
            conn, chapter_id, graph_value, artifact["node_id"]
        )
        _bump_revision(conn, chapter_id)
        row = _ensure(conn, project_id, chapter_id)
        return workflow_payload(conn, row)


# ----------------------------------------------------------------------
# 裁判/演员结果在工作流中的有效性
# ----------------------------------------------------------------------
def unresolved_blocking(conn, artifact: dict) -> list[dict]:
    """返回未获得对应 issue_index 作者决定覆盖的 blocking 问题。

    judge issue 没有服务端 id，这里用 issue 在 blocking 数组中的下标作为稳定键：
    前端需要为每个重大问题提交 issue_choices（issue_index + choice）。只发一条
    总体决定、或只覆盖部分问题，都不算完成。
    """

    review = artifact.get("review")
    if not isinstance(review, dict) or not review.get("valid"):
        return []
    blocking = prompts.review_blocking_issues(review)
    if not blocking:
        return []
    decisions = store.decisions_for_artifact(conn, artifact["id"])
    covered = {
        int(decision["issue_index"])
        for decision in decisions
        if decision.get("issue_index") is not None
    }
    unresolved: list[dict] = []
    for index, issue in enumerate(blocking):
        if index not in covered:
            item = dict(issue)
            item["issue_index"] = index
            unresolved.append(item)
    return unresolved


def require_review_ready(conn, chapter_id: str, graph_value: dict) -> None:
    """final 之前检查：图里存在 judge 链路时，必须有当前有效裁判结果。"""

    pairs = {(edge["source"], edge["target"]) for edge in graph_value["edges"]}
    if ("actor", "judge") not in pairs:
        return
    artifact = store.latest_artifact(conn, chapter_id, "judge")
    if artifact is None:
        raise bad_request(
            "FINAL_REQUIRES_JUDGE",
            "当前画布包含裁判节点，final 前需要先运行裁判。",
        )
    if artifact["stale"]:
        raise bad_request(
            "FINAL_REQUIRES_FRESH_JUDGE",
            "裁判结果已过期（上游稿件已变化），请先重新运行裁判。",
        )
    review = artifact.get("review")
    if not isinstance(review, dict) or not review.get("valid"):
        raise validation(
            "裁判输出不是有效结构，未形成可执行的裁判结论；不能据此定稿。",
            details={"code": "INVALID_REVIEW", "artifact_id": artifact["id"]},
        )
    blocking = unresolved_blocking(conn, artifact)
    if blocking:
        raise validation(
            "裁判提出的重大问题尚需作者选择或补充方案，才能最终定稿。",
            details={
                "code": "REVIEW_DECISION_REQUIRED",
                "artifact_id": artifact["id"],
                "issues": blocking,
            },
        )

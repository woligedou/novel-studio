"""belief_event 重放与 memory_unit 派生缓存。

规格 §3/§4：
* 排序键 ``(story_time NULLS LAST, chapter_no, scene_seq, seq)``，seq 只作最终并列键。
* 重放只用事件自身 payload 与 story_time；不看挂钟、不重判冷却、不重跑检测器。
* ``memory_unit`` 是纯派生缓存，可以整体删除后由 ``rebuild_mind()`` 逐字段重建。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Iterable

from . import decay

REPLAY_ORDER_SQL = (
    "ORDER BY (story_time IS NULL), story_time, chapter_no, scene_seq, seq"
)

KINDS = ("acquire", "revise", "distort", "exempt", "suppress", "recall")


def replay_rows(rows: Iterable[dict | sqlite3.Row]) -> dict[tuple[str, str], dict]:
    """按调用方给定的顺序重放 belief_event 行，返回 {(ref_kind, ref_id): unit}。"""
    units: dict[tuple[str, str], dict] = {}
    for raw in rows:
        ev = dict(raw)
        key = (ev["ref_kind"], ev["ref_id"])
        payload = json.loads(ev["payload"])
        kind = ev["kind"]
        seq = ev["seq"]

        if kind == "acquire":
            held = units.get(key)
            unit = {
                "holder_id": ev["holder_id"],
                "ref_kind": ev["ref_kind"],
                "ref_id": ev["ref_id"],
                "visible_props": list(payload.get("visible_props") or []),
                "belief": None,
                "distortion": None,
                "confidence": float(payload.get("confidence", 0.0)),
                "source": payload["source"],
                "acquired_at_story_time": ev["story_time"],
                "S": decay.clamp(float(payload["init_S"]), decay.S_MIN, decay.S_MAX),
                "D": decay.clamp(float(payload["init_D"]), decay.D_MIN, decay.D_MAX),
                "last_recall_story_time": ev["story_time"],
                "reps": 0,
                "hard": 0,
                "exempt": 1 if payload.get("init_exempt") else 0,
                "suppressed": 0,
                "derived_seq": seq,
            }
            units[key] = unit
            continue

        unit = units.get(key)
        if unit is None:
            # 正常入口会在写入时校验"先 acquire 后其它 kind"；这里保持防御。
            raise ValueError(
                f"belief_event seq={seq} kind={kind} 早于 acquire，无法重放 {key[0]}:{key[1]}"
            )

        if kind == "revise":
            unit["belief"] = payload["belief"]
            if "confidence" in payload:
                unit["confidence"] = float(payload["confidence"])
        elif kind == "distort":
            unit["distortion"] = payload["distortion"]
            unit["belief"] = payload["belief"]
            if "confidence" in payload:
                unit["confidence"] = float(payload["confidence"])
        elif kind == "exempt":
            unit["exempt"] = 1 if payload["enabled"] else 0
        elif kind == "suppress":
            unit["suppressed"] = 1 if payload["enabled"] else 0
        elif kind == "recall":
            hard = payload["rating"] == "hard"
            t = ev["story_time"]
            last = unit["last_recall_story_time"]
            if t is not None and last is not None:
                dt = max(0, int(t) - int(last))
                s2, d2, _r = decay.review(unit["S"], unit["D"], dt, payload["rating"])
                unit["S"] = s2
                unit["D"] = d2
                unit["last_recall_story_time"] = t
            # 时间未知时无法计算衰减：只记 reps/hard，保持 last_recall 不变。
            unit["reps"] += 1
            unit["hard"] = 1 if hard else 0
        else:
            raise ValueError(f"未知 belief_event kind: {kind!r}")

        unit["derived_seq"] = seq
    return units


def replay_holder(conn, holder_id: str, from_seq: int = 0) -> dict[tuple[str, str], dict]:
    """从 seq >= from_seq 的事件重放某个角色（from_seq>0 时以空状态为基线，0.1 仅供调试）。
    """
    rows = conn.execute(
        f"SELECT * FROM belief_event WHERE holder_id = ? AND seq >= ? {REPLAY_ORDER_SQL}",
        (holder_id, int(from_seq)),
    ).fetchall()
    return replay_rows(rows)


def replay_holder_until(
    conn, holder_id: str, chapter_no: int, scene_seq: int, seq: int
) -> dict[tuple[str, str], dict]:
    """重放某角色到指定事件（含）为止，用于"此刻"的 recall 返回状态。

    注意：不能用 ``replay_holder`` 全量重放后再取时点，否则会把后续章节才发生的
    revise / suppress 带进当前场景的回忆结果（会泄露未来剧情）。
    """
    rows = conn.execute(
        "SELECT * FROM belief_event WHERE holder_id = ? AND "
        "(chapter_no < ? OR (chapter_no = ? AND "
        "(scene_seq < ? OR (scene_seq = ? AND seq <= ?)))) "
        + REPLAY_ORDER_SQL,
        (
            holder_id,
            int(chapter_no),
            int(chapter_no),
            int(scene_seq),
            int(scene_seq),
            int(seq),
        ),
    ).fetchall()
    return replay_rows(rows)


def validate(conn) -> None:
    """只读校验：整本事件必须能从 acquire 起按序重放。

    写事务在 COMMIT 之前调用。若修订/删除导致后续章节的 revise 失去 acquire，
    这里会抛 ValueError，由调用方回滚整个事务，避免"已提交但投影无法重建"的
    半修订状态。
    """
    rows = conn.execute("SELECT * FROM belief_event " + REPLAY_ORDER_SQL).fetchall()
    by_holder: dict[str, list] = {}
    for row in rows:
        by_holder.setdefault(row["holder_id"], []).append(row)
    for holder_rows in by_holder.values():
        replay_rows(holder_rows)


def write_units(conn, units: Iterable[dict]) -> int:
    """整组覆盖某 holder 的 memory_unit（调用方负责先删除旧行或做全量刷新）。"""
    count = 0
    for u in units:
        conn.execute(
            """
            INSERT OR REPLACE INTO memory_unit (
              holder_id, ref_kind, ref_id, visible_props, belief, distortion,
              confidence, source, acquired_at_story_time, S, D,
              last_recall_story_time, reps, hard, exempt, suppressed, derived_seq
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                u["holder_id"],
                u["ref_kind"],
                u["ref_id"],
                json.dumps(u["visible_props"], ensure_ascii=False),
                u["belief"],
                u["distortion"],
                u["confidence"],
                u["source"],
                u["acquired_at_story_time"],
                u["S"],
                u["D"],
                u["last_recall_story_time"],
                u["reps"],
                u["hard"],
                u["exempt"],
                u["suppressed"],
                u["derived_seq"],
            ),
        )
        count += 1
    return count


def replace_holder_units(conn, holder_id: str, units: dict[tuple[str, str], dict]) -> int:
    conn.execute("DELETE FROM memory_unit WHERE holder_id = ?", (holder_id,))
    return write_units(conn, units.values())


def refresh(conn, holders: list[str] | None = None) -> dict:
    """全量重算 memory_unit（规格 §7"整本重算"，没有增量、没有依赖图）。

    返回 {"holders": n, "units": m, "holder_ids": [...]}。
    """
    if holders is None:
        holders = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT holder_id FROM belief_event ORDER BY holder_id"
            ).fetchall()
        ]
    total = 0
    for holder in holders:
        units = replay_holder(conn, holder)
        total += replace_holder_units(conn, holder, units)
    # 没有事件的角色不应残留缓存行
    if holders:
        placeholders = ",".join("?" for _ in holders)
        conn.execute(
            f"DELETE FROM memory_unit WHERE holder_id NOT IN ({placeholders})", holders
        )
    else:
        conn.execute("DELETE FROM memory_unit")
    return {"holders": len(holders), "units": total, "holder_ids": list(holders)}


def unit_state(unit: dict | sqlite3.Row, story_time: int | None) -> dict:
    """把 memory_unit 行 + 查询时点换算成带 R/status 的展示字典。"""
    u = dict(unit)
    visible = u.get("visible_props")
    if isinstance(visible, str):
        try:
            visible = json.loads(visible)
        except json.JSONDecodeError:
            visible = []
    state = decay.state_at(
        story_time=story_time,
        last_recall_story_time=u.get("last_recall_story_time"),
        stability=float(u["S"]),
        exempt=bool(u.get("exempt")),
        suppressed=bool(u.get("suppressed")),
    )
    return {
        "holder_id": u["holder_id"],
        "ref_kind": u["ref_kind"],
        "ref_id": u["ref_id"],
        "visible_props": list(visible or []),
        "belief": u.get("belief"),
        "distortion": u.get("distortion"),
        "confidence": u.get("confidence"),
        "source": u.get("source"),
        "acquired_at_story_time": u.get("acquired_at_story_time"),
        "S": u.get("S"),
        "D": u.get("D"),
        "last_recall_story_time": u.get("last_recall_story_time"),
        "reps": u.get("reps"),
        "hard": u.get("hard"),
        "exempt": bool(u.get("exempt")),
        "suppressed": bool(u.get("suppressed")),
        "derived_seq": u.get("derived_seq"),
        **state,
    }

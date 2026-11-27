"""C3 在场冲突检查器（规格 §6.1 + 0.1 的最小结构化约定）。

事件表没有 scene_seq 字段，因此"先后证据"用 event.props 里的标签表达（README
「C3 约定」有完整说明，均可忽略、不影响 C1 的命题覆盖）：

* ``simultaneous`` / ``same_time``：明确同时证据；
* ``order:<n>``：同一 story_time 内的显式排序序号，两个事件序号不同即证明有先后；
* ``after:<event_id>`` / ``before:<event_id>``：显式先后关系。

判定：
* 同一 story_time + 互斥地点（不同非空地点视为互斥，不建模路程）+ 同一在场角色：
  - 有明确同时证据 → error；
  - 有明确先后证据 → evaluated（同日赶路成立，不报错）；
  - 什么都没有 → insufficient（"仅同日不同地"）；
* story_time 未知 → insufficient；
* 本章没有事件 → not_applicable。
"""

from __future__ import annotations

import json
from itertools import combinations

from .common import make_issue

PRESENT_ROLES = {"principal", "secondary", "witness"}


def _props(event) -> list[str]:
    try:
        return list(json.loads(event["props"]) or [])
    except (TypeError, json.JSONDecodeError):
        return []


def _order_values(tags: list[str]) -> set[int]:
    values: set[int] = set()
    for tag in tags:
        if tag.startswith("order:"):
            try:
                values.add(int(tag.split(":", 1)[1]))
            except ValueError:
                continue
    return values


def _simultaneous(tags: list[str]) -> bool:
    return any(tag in {"simultaneous", "same_time", "同时"} for tag in tags)


def _explicit_order(tags_a: list[str], tags_b: list[str], id_a: str, id_b: str) -> bool:
    for tag in tags_a:
        if tag == f"after:{id_b}" or tag == f"before:{id_b}":
            return True
    for tag in tags_b:
        if tag == f"after:{id_a}" or tag == f"before:{id_a}":
            return True
    return False


def _contradictory_order(tags_a: list[str], tags_b: list[str], id_a: str, id_b: str) -> bool:
    return (
        (f"after:{id_b}" in tags_a and f"after:{id_a}" in tags_b)
        or (f"before:{id_b}" in tags_a and f"before:{id_a}" in tags_b)
    )


def run_c3(vault, chapter_no: int) -> dict:
    events = [dict(row) for row in vault.conn.execute("SELECT * FROM event").fetchall()]
    events_in_chapter = [event for event in events if event["chapter_no"] == chapter_no]
    if not events_in_chapter:
        return {"issues": [], "status": "not_applicable"}

    presence: dict[str, set[str]] = {}
    for row in vault.conn.execute("SELECT event_id, char_id FROM participation").fetchall():
        if row["event_id"] in {event["event_id"] for event in events_in_chapter}:
            presence.setdefault(row["char_id"], set()).add(row["event_id"])
        else:
            # 跨章配对需要：先记录所有事件的角色，最后按章的配对再过滤。
            presence.setdefault(row["char_id"], set()).add(row["event_id"])

    roles = {
        (row["event_id"], row["char_id"]): row["role"]
        for row in vault.conn.execute(
            "SELECT event_id, char_id, role FROM participation"
        ).fetchall()
    }
    by_id = {event["event_id"]: event for event in events}

    issues: list[dict] = []
    insufficient = bool(any(event["story_time"] is None for event in events_in_chapter))
    evaluated = False

    for char_id, event_ids in presence.items():
        ordered_ids = sorted(event_ids)
        for id_a, id_b in combinations(ordered_ids, 2):
            ev_a, ev_b = by_id[id_a], by_id[id_b]
            if chapter_no not in (ev_a["chapter_no"], ev_b["chapter_no"]):
                continue
            if roles.get((id_a, char_id)) not in PRESENT_ROLES:
                continue
            if roles.get((id_b, char_id)) not in PRESENT_ROLES:
                continue
            loc_a, loc_b = ev_a["location"], ev_b["location"]
            if not loc_a or not loc_b or loc_a == loc_b:
                continue

            if ev_a["story_time"] is None or ev_b["story_time"] is None:
                insufficient = True
                continue
            if ev_a["story_time"] != ev_b["story_time"]:
                continue  # 不同天，不构成同日在场冲突

            tags_a, tags_b = _props(ev_a), _props(ev_b)
            if (
                _simultaneous(tags_a)
                or _simultaneous(tags_b)
                or _contradictory_order(tags_a, tags_b, id_a, id_b)
            ):
                evaluated = True
                issues.append(
                    make_issue(
                        "C3",
                        "error",
                        chapter_no,
                        "同一角色在同一时点被证实在两个互斥地点，且存在明确同时/矛盾证据。",
                        char_id=char_id,
                        event_a=id_a,
                        event_b=id_b,
                        location_a=loc_a,
                        location_b=loc_b,
                        story_time=ev_a["story_time"],
                    )
                )
                continue

            orders_a, orders_b = _order_values(tags_a), _order_values(tags_b)
            if (
                (orders_a and orders_b and orders_a != orders_b)
                or _explicit_order(tags_a, tags_b, id_a, id_b)
            ):
                evaluated = True  # 有先后证据：同日先后出现在两地，视为可成立
            else:
                insufficient = True  # 仅同日不同地，缺少先后证据

    if insufficient:
        status = "insufficient"
    elif evaluated or events_in_chapter:
        status = "evaluated"
    else:  # pragma: no cover - 有事件时 evaluated 恒成立
        status = "not_applicable"
    return {"issues": issues, "status": status}

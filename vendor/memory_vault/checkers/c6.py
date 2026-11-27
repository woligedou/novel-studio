"""C6 承诺未兑现检查器（规格 §6.1）。

* deadline（章号或故事时间）已过且 status=open → warn；
* 没有任何 promise，或没有任何带 deadline 的 promise → not_applicable（已确认不存在）；
* 只有故事时间 deadline、而本章故事时间未知 → insufficient，不猜。
"""

from __future__ import annotations

import json

from .common import chapter_time, make_issue


def run_c6(vault, chapter_no: int) -> dict:
    promises = [
        dict(row)
        for row in vault.conn.execute("SELECT * FROM promise").fetchall()
        if row["evidence_chapter"] is None or row["evidence_chapter"] <= chapter_no
    ]
    if not promises:
        return {"issues": [], "status": "not_applicable"}

    when = chapter_time(vault, chapter_no)
    issues: list[dict] = []
    evaluated = False
    insufficient = False
    with_deadline = False

    for promise in promises:
        if promise["status"] != "open":
            continue
        deadline_chapter = promise["deadline_chapter"]
        deadline_time = promise["deadline_story_time"]
        if deadline_chapter is None and deadline_time is None:
            continue
        with_deadline = True
        expired = False
        unknown = False
        if deadline_chapter is not None:
            evaluated = True
            if chapter_no > deadline_chapter:
                expired = True
        if deadline_time is not None:
            if when is None:
                unknown = True
            else:
                evaluated = True
                if when > deadline_time:
                    expired = True
        if expired:
            issues.append(
                make_issue(
                    "C6",
                    "warn",
                    chapter_no,
                    "承诺已过截止时间仍未兑现（status=open）。",
                    promise_id=promise["promise_id"],
                    promisor_id=promise["promisor_id"],
                    promisee_id=promise["promisee_id"],
                    deadline_chapter=deadline_chapter,
                    deadline_story_time=deadline_time,
                    chapter_story_time=when,
                )
            )
        elif unknown:
            insufficient = True

    if not with_deadline:
        return {"issues": [], "status": "not_applicable"}
    status = "insufficient" if insufficient else ("evaluated" if evaluated else "not_applicable")
    return {"issues": issues, "status": status}

"""检查器公共工具：只读、可复用的判定辅助。"""

from __future__ import annotations

import json

from .. import decay, projector  # noqa: F401  (projector 供测试替换/扩展时使用)


def chapter_meta(row) -> dict:
    """chapter.note 约定保存 JSON 元数据；解析失败视为未声明（partial）。"""
    if not row:
        return {}
    raw = row["note"]
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {"raw_note": raw}
    return value if isinstance(value, dict) else {"raw_note": raw}


def extraction_complete(row) -> bool:
    return chapter_meta(row).get("extraction") == "complete"


def chapter_time(vault, chapter_no: int) -> int | None:
    row = vault._chapter_row(chapter_no)
    if row is None:
        return None
    if row["story_time_end"] is not None:
        return row["story_time_end"]
    return row["story_time_start"]


_PUNCT = set("，。；：！？、,.!?;:()（）《》<>「」『』“”‘’\"' \t\r\n")


def norm(text: str | None) -> str:
    if text is None:
        return ""
    return "".join(ch for ch in str(text) if ch not in _PUNCT).lower()


def compatible(a: str | None, b: str | None) -> bool:
    """保守的文本兼容判断：相等或一方包含另一方（规则版抽取的模糊匹配）。"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    return na == nb or na in nb or nb in na


def render_fact(row) -> str:
    return f"{row['subject']}{row['predicate']}{row['object']}"


def truth_texts(vault, prop: str, chapter_no: int) -> list[str]:
    rows = vault.conn.execute(
        "SELECT subject, predicate, object FROM world_fact "
        "WHERE prop_key = ? AND superseded_by IS NULL AND chapter_no <= ?",
        (prop, chapter_no),
    ).fetchall()
    return [render_fact(row) for row in rows]


def truth_facts(vault, prop: str, chapter_no: int) -> list[dict]:
    return [
        dict(row)
        for row in vault.conn.execute(
            "SELECT subject, predicate, object FROM world_fact "
            "WHERE prop_key = ? AND superseded_by IS NULL AND chapter_no <= ?",
            (prop, chapter_no),
        ).fetchall()
    ]


def truth_conflicts(vault, proposition: str, props: list[str], chapter_no: int) -> bool:
    """断言与同 prop 的真值文本不兼容 → 视为与 world_fact 冲突。"""
    for prop in props:
        texts = truth_texts(vault, prop, chapter_no)
        if not texts:
            continue
        if all(not compatible(proposition, text) for text in texts):
            return True
    return False


def belief_matches(vault, holder_id: str, chapter_no: int, scene_seq: int, proposition: str, props: list[str]) -> bool:
    units = vault._replay_until(holder_id, chapter_no, scene_seq + 1)
    for unit in units.values():
        if not set(unit["visible_props"]) & set(props):
            continue
        if unit.get("belief") and compatible(proposition, unit["belief"]):
            return True
    return False


def coverage_props(vault, holder_id: str, chapter_no: int, scene_seq: int) -> set[str]:
    """知识覆盖 = acquisition.visible_props ∨ belief_event(acquire).payload.visible_props。

    只统计"截至该断言场景"已经发生/写入的获取路径（规格 §6.0 第 3 步）。
    """
    covered: set[str] = set()

    def in_scope(no: int, seq: int) -> bool:
        return no < chapter_no or (no == chapter_no and seq <= scene_seq)

    for row in vault.conn.execute(
        "SELECT visible_props, chapter_no, scene_seq FROM acquisition WHERE holder_id = ?",
        (holder_id,),
    ).fetchall():
        if not in_scope(row["chapter_no"], row["scene_seq"]):
            continue
        try:
            covered.update(json.loads(row["visible_props"]) or [])
        except json.JSONDecodeError:
            continue

    for row in vault.conn.execute(
        "SELECT payload, chapter_no, scene_seq FROM belief_event "
        "WHERE holder_id = ? AND kind = 'acquire'",
        (holder_id,),
    ).fetchall():
        if not in_scope(row["chapter_no"], row["scene_seq"]):
            continue
        try:
            payload = json.loads(row["payload"])
        except json.JSONDecodeError:
            continue
        covered.update(payload.get("visible_props") or [])
    return covered


def has_recall_in_scene(vault, holder_id: str, chapter_no: int, scene_seq: int, ref_id: str | None = None) -> bool:
    if ref_id is None:
        row = vault.conn.execute(
            "SELECT 1 FROM belief_event WHERE holder_id=? AND kind='recall' "
            "AND chapter_no=? AND scene_seq=? LIMIT 1",
            (holder_id, chapter_no, scene_seq),
        ).fetchone()
    else:
        row = vault.conn.execute(
            "SELECT 1 FROM belief_event WHERE holder_id=? AND kind='recall' "
            "AND chapter_no=? AND scene_seq=? AND ref_id=? LIMIT 1",
            (holder_id, chapter_no, scene_seq, ref_id),
        ).fetchone()
    return row is not None


def make_issue(code: str, severity: str, chapter_no: int, message: str, **extra) -> dict:
    issue = {
        "code": code,
        "severity": severity,
        "chapter_no": chapter_no,
        "message": message,
    }
    issue.update(extra)
    return issue

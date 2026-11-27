"""只读视图：全知视图、角色可见记忆、章节差异与检查报告。

这些函数只做 SELECT 与纯计算，不写任何表（不变量 I3）。角色视图只展开角色
**可见**的命题（visible_props / belief），不搬运事件 summary 等全知细节——0.1
的角色视图用于调试与验收，不是产品级防剧透 UI。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from . import PROGRAM_VERSION, SPEC_VERSION, decay, projector
from .checkers.common import chapter_meta
from .errors import NotFoundError
from .store import _loads

CODE_DOC = {
    "C1": "知情越界：说话人没有被任何 acquisition 或事件覆盖到这些命题，却准确说出了细节。抽取完整时按 error 报，抽取不全时降为 warn。",
    "C1b": "合法主观信念（真诚误信）：语句与作者真值冲突，但与该角色当前确实持有的主观信念一致，属于「人物以为是真的」，不是作者笔误。",
    "C1c": "故意说谎：角色已知情，但语句意图标为 lie；与知情错误无关。",
    "C1d": "猜测/不确定：角色已知情，但表达是 guess/uncertain。",
    "C1e": "归属未识别：现有归属依据不足，无法检查人物知情；不直接判定正文对白含混。",
    "C1f": "曾知但想不起却准确复述：记忆已自然冻结（R<0.5）、本场景又没有 recall，却仍准确说出细节。",
    "author_override": "作者显式声明来源（author_explained=1）：按 info 放行，但保留记录。",
    "C3": "在场冲突：同一角色在同一时点被证实在两个互斥地点，且有明确同时/矛盾证据。",
    "C6": "承诺过期未兑现：deadline 已过而 status 仍是 open。",
}


def _issue_explain(code: str) -> str:
    return CODE_DOC.get(code, "")


def chapter_dict(vault, chapter_no: int) -> dict:
    row = vault._chapter_row(chapter_no)
    if row is None:
        raise NotFoundError(f"章节不存在：{chapter_no}")
    meta = chapter_meta(row)
    return {
        "chapter_no": row["chapter_no"],
        "version": row["version"],
        "title": meta.get("title"),
        "extraction": meta.get("extraction", "partial"),
        "story_time_start": row["story_time_start"],
        "story_time_end": row["story_time_end"],
        "content_hash": row["content_hash"],
        "content_length": len(row["content"] or ""),
        "note": meta,
    }


def view_god(vault, chapter_no: int) -> dict:
    """全知视图：当前章节相关的全部真值、事件与获取路径（开发者/检查用）。"""
    chapter = chapter_dict(vault, chapter_no)

    facts = []
    for row in vault.conn.execute(
        "SELECT * FROM world_fact WHERE chapter_no <= ? ORDER BY fact_id", (chapter_no,)
    ).fetchall():
        facts.append(dict(row))

    events = []
    for row in vault.conn.execute(
        "SELECT * FROM event WHERE chapter_no <= ? ORDER BY chapter_no, story_time, event_id",
        (chapter_no,),
    ).fetchall():
        item = dict(row)
        item["props"] = _loads(item["props"], [])
        item["participants"] = [
            {"char_id": p["char_id"], "role": p["role"]}
            for p in vault.conn.execute(
                "SELECT char_id, role FROM participation WHERE event_id=? ORDER BY role, char_id",
                (row["event_id"],),
            ).fetchall()
        ]
        events.append(item)

    assertions = []
    for row in vault.conn.execute(
        "SELECT * FROM assertion WHERE chapter_no=? ORDER BY scene_seq, assertion_id",
        (chapter_no,),
    ).fetchall():
        item = dict(row)
        item["props"] = _loads(item["props"], [])
        item["audience_ids"] = _loads(item["audience_ids"], None)
        assertions.append(item)

    acquisitions = []
    for row in vault.conn.execute(
        "SELECT * FROM acquisition WHERE chapter_no=? ORDER BY scene_seq, acq_id",
        (chapter_no,),
    ).fetchall():
        item = dict(row)
        item["visible_props"] = _loads(item["visible_props"], [])
        acquisitions.append(item)

    promises = []
    for row in vault.conn.execute("SELECT * FROM promise ORDER BY promise_id").fetchall():
        item = dict(row)
        item["props"] = _loads(item["props"], [])
        promises.append(item)

    relations = [
        dict(row)
        for row in vault.conn.execute(
            "SELECT * FROM relation_truth ORDER BY relation_id"
        ).fetchall()
    ]

    return {
        "ok": True,
        "chapter": chapter,
        "world_facts": facts,
        "events": events,
        "assertions": assertions,
        "acquisitions": acquisitions,
        "promises": promises,
        "relations": relations,
        "characters": vault.list_characters(),
    }


def _query_story_time(vault, chapter_no: int, at_scene_seq: int | None) -> int | None:
    row = vault._chapter_row(chapter_no)
    if at_scene_seq is None:
        value = row["story_time_end"]
        if value is None:
            value = row["story_time_start"]
        return value

    # 场景边界：优先取该场景内最早的有时间记录（断言/获取事件），
    # 其次取该场景之前最近的有时间记录，最后才退回章首。
    def first_time(sql: str, params: tuple):
        fetched = vault.conn.execute(sql, params).fetchone()
        return fetched[0] if fetched is not None else None

    for table in ("assertion", "acquisition"):
        value = first_time(
            f"SELECT MIN(story_time) FROM {table} "
            "WHERE chapter_no = ? AND scene_seq = ? AND story_time IS NOT NULL",
            (chapter_no, at_scene_seq),
        )
        if value is not None:
            return value
    value = first_time(
        "SELECT MIN(story_time) FROM belief_event "
        "WHERE chapter_no = ? AND scene_seq = ? AND story_time IS NOT NULL",
        (chapter_no, at_scene_seq),
    )
    if value is not None:
        return value

    previous: list[int] = []
    for table in ("assertion", "acquisition"):
        value = first_time(
            f"SELECT MAX(story_time) FROM {table} "
            "WHERE chapter_no = ? AND scene_seq < ? AND story_time IS NOT NULL",
            (chapter_no, at_scene_seq),
        )
        if value is not None:
            previous.append(value)
    if previous:
        return max(previous)
    value = row["story_time_start"]
    if value is None:
        value = row["story_time_end"]
    return value


def view_character(vault, char_id: str, chapter_no: int, at_scene_seq: int | None = None) -> dict:
    """角色视角：只显示该角色截至查询点拥有的记忆单元及其可提取状态。"""
    chapter_dict(vault, chapter_no)  # 校验章节存在
    when = _query_story_time(vault, chapter_no, at_scene_seq)
    units = vault._replay_until(char_id, chapter_no, at_scene_seq)
    states = []
    for unit in units.values():
        state = projector.unit_state(unit, when)
        state["ref"] = f"{state['ref_kind']}:{state['ref_id']}"
        states.append(state)
    states.sort(key=lambda item: (item["ref_kind"], item["ref_id"]))

    summary = {
        "total": len(states),
        "extractable": sum(1 for item in states if item["retrievable"]),
        "frozen": sum(1 for item in states if item["status"] == "frozen"),
        "suppressed": sum(1 for item in states if item["status"] == "suppressed"),
        "exempt": sum(1 for item in states if item["status"] == "exempt"),
        "unknown_time": sum(1 for item in states if item["status"] == "decay_unknown"),
        "negative_dt": sum(1 for item in states if item["status"] == "decay_insufficient"),
    }
    return {
        "ok": True,
        "holder_id": char_id,
        "chapter_no": chapter_no,
        "at_scene_seq": at_scene_seq,
        "query_story_time": when,
        "summary": summary,
        "units": states,
    }


def _unit_snapshot(vault, char_id: str, chapter_no: int) -> dict[str, dict]:
    units = vault._replay_until(char_id, chapter_no)
    return {f"{kind}:{ref_id}": unit for (kind, ref_id), unit in units.items()}


def diff(vault, chapter_no: int, char_id: str) -> dict:
    """本章阅读前后（章首→章末）该角色记忆的差异。"""
    chapter = chapter_dict(vault, chapter_no)
    before_time = None
    previous = vault.conn.execute(
        "SELECT story_time_end, story_time_start FROM chapter WHERE chapter_no < ? "
        "ORDER BY chapter_no DESC LIMIT 1",
        (chapter_no,),
    ).fetchone()
    if previous is not None:
        before_time = previous["story_time_end"]
        if before_time is None:
            before_time = previous["story_time_start"]
    if before_time is None:
        before_time = chapter["story_time_start"]

    before_units = _unit_snapshot(vault, char_id, chapter_no - 1)
    after_units = _unit_snapshot(vault, char_id, chapter_no)
    after_time = chapter["story_time_end"] if chapter["story_time_end"] is not None else chapter["story_time_start"]

    fields = (
        "visible_props",
        "belief",
        "distortion",
        "confidence",
        "source",
        "S",
        "D",
        "last_recall_story_time",
        "reps",
        "hard",
        "exempt",
        "suppressed",
        "status",
        "R",
    )
    added, removed, changed = [], [], []
    for ref in sorted(set(before_units) | set(after_units)):
        old_unit = before_units.get(ref)
        new_unit = after_units.get(ref)
        if old_unit is None:
            state = projector.unit_state(new_unit, after_time)
            added.append({"ref": ref, "after": state})
        elif new_unit is None:
            state = projector.unit_state(old_unit, before_time)
            removed.append({"ref": ref, "before": state})
        else:
            old_state = projector.unit_state(old_unit, before_time)
            new_state = projector.unit_state(new_unit, after_time)
            delta = [field for field in fields if old_state.get(field) != new_state.get(field)]
            if delta:
                changed.append({"ref": ref, "fields": delta, "before": old_state, "after": new_state})
    return {
        "ok": True,
        "chapter_no": chapter_no,
        "holder_id": char_id,
        "before_story_time": before_time,
        "after_story_time": after_time,
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


def _render_markdown(vault, report: dict) -> str:
    lines: list[str] = []
    lines.append("# 角色记忆体检查报告")
    lines.append("")
    lines.append(f"- 程序版本：{report['program_version']}（规格 v{report['spec_version']}）")
    lines.append(f"- 数据库：`{report['database']}`")
    lines.append(f"- 生成时间（注入时钟）：{report['generated_at']}")
    lines.append("- 范围：本地单人单作品、当前快照；报告只读生成，不修改任何表。")
    lines.append("")
    lines.append("## 章节总览")
    lines.append("")
    lines.append("| 章节 | 标题 | 抽取 | verdict | C1 | C3 | C6 | issues |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for chapter in report["chapters"]:
        coverage = chapter["check"]["coverage"]
        checkers = coverage["checkers"]
        lines.append(
            "| {no} | {title} | {extraction} | {verdict} | {c1} | {c3} | {c6} | {count} |".format(
                no=chapter["chapter_no"],
                title=chapter.get("title") or "—",
                extraction=chapter["check"]["extraction"],
                verdict=chapter["check"]["verdict"],
                c1=checkers["C1"],
                c3=checkers["C3"],
                c6=checkers["C6"],
                count=len(chapter["check"]["issues"]),
            )
        )
    lines.append("")

    lines.append("## 逐章检查")
    lines.append("")
    for chapter in report["chapters"]:
        check = chapter["check"]
        coverage = check["coverage"]
        lines.append(
            f"### 第 {chapter['chapter_no']} 章"
            + (f"《{chapter['title']}》" if chapter.get("title") else "")
            + f" — verdict: **{check['verdict']}**"
        )
        lines.append("")
        lines.append(
            "- 覆盖：props_evaluated={pe}，props_unattributed={pu}，story_time_known={st}".format(
                pe=coverage["props_evaluated"],
                pu=coverage["props_unattributed"],
                st=_fmt(coverage["story_time_known"]),
            )
        )
        lines.append(
            "- 检查器：C1={c1}，C3={c3}，C6={c6}（三态：evaluated / not_applicable / insufficient）".format(
                c1=coverage["checkers"]["C1"],
                c3=coverage["checkers"]["C3"],
                c6=coverage["checkers"]["C6"],
            )
        )
        if not check["issues"]:
            lines.append("- 未发现问题。")
        for issue in check["issues"]:
            lines.append(
                "- **[{severity}] {code}**：{message}（`{payload}`）".format(
                    severity=issue["severity"],
                    code=issue["code"],
                    message=issue["message"],
                    payload=json.dumps(
                        {k: v for k, v in issue.items() if k not in {"code", "severity", "chapter_no", "message"}},
                        ensure_ascii=False,
                    ),
                )
            )
        lines.append("")

    lines.append("## 角色记忆快照（当前快照 / 最新章节时点）")
    lines.append("")
    for snapshot in report["characters"]:
        summary = snapshot.get("summary", {})
        lines.append(
            "- **{name}（`{cid}`）**：共 {total} 条；可提取 {extractable}，冻结 {frozen}，"
            "suppress {suppressed}，豁免 {exempt}，时间未知 {unknown}，负时间差 {neg}".format(
                name=snapshot.get("name") or snapshot["holder_id"],
                cid=snapshot["holder_id"],
                total=summary.get("total", 0),
                extractable=summary.get("extractable", 0),
                frozen=summary.get("frozen", 0),
                suppressed=summary.get("suppressed", 0),
                exempt=summary.get("exempt", 0),
                unknown=summary.get("unknown_time", 0),
                neg=summary.get("negative_dt", 0),
            )
        )
        for unit in snapshot.get("units", []):
            if unit["status"] in {"suppressed", "frozen", "decay_unknown", "decay_insufficient"}:
                lines.append(
                    "  - `{ref}`：status={status}，R={r}，S={s}，D={d}，suppressed={sup}".format(
                        ref=unit["ref"],
                        status=unit["status"],
                        r=_fmt(unit["R"]),
                        s=_fmt(unit["S"]),
                        d=_fmt(unit["D"]),
                        sup=_fmt(unit["suppressed"]),
                    )
                )
    lines.append("")

    lines.append("## 承诺")
    lines.append("")
    if not report["promises"]:
        lines.append("- 无承诺记录（C6 因此为 not_applicable 或按其它数据判定）。")
    for promise in report["promises"]:
        lines.append(
            "- `{pid}`：{content}；status={status}，deadline_chapter={dc}，deadline_story_time={dt}".format(
                pid=promise["promise_id"],
                content=promise["content"],
                status=promise["status"],
                dc=_fmt(promise["deadline_chapter"]),
                dt=_fmt(promise["deadline_story_time"]),
            )
        )
    lines.append("")

    lines.append("## 问题解读")
    lines.append("")
    codes = report["issue_codes"]
    if not codes:
        lines.append("- 本次运行没有出现 C1/C1b/C1c/C1d/C1e/C1f/C3/C6 问题。")
    for code in codes:
        if code in CODE_DOC:
            lines.append(f"- **{code}**：{CODE_DOC[code]}")
    if report.get("suppression_visible"):
        lines.append(
            "- 本报告包含 suppress 单元：状态为 suppressed 的记忆即使 R 很高也永远不可提取；"
            "recall 只会刷新 R/S/D，不会解除 suppress，需要显式的 `suppress enabled=0`。"
        )
    if report.get("frozen_visible"):
        lines.append(
            "- 本报告包含自然冻结单元：exempt=0 且 R<0.5 时冻结（遗忘），重放与展示都不会把它们当可用记忆。"
        )
    lines.append("")

    lines.append("## 已知限制（0.1）")
    lines.append("")
    for limitation in report["limitations"]:
        lines.append(f"- {limitation}")
    lines.append("")
    return "\n".join(lines)


def export_report(vault, path: str | os.PathLike | None = None, *, fmt: str = "md") -> dict:
    if fmt not in {"md", "json"}:
        raise ValueError("fmt 只能是 md/json")
    chapters = vault.list_chapters()
    chapter_reports = []
    issue_codes: set[str] = set()
    for row in chapters:
        check = vault.check(int(row["chapter_no"]))
        issue_codes.update(issue["code"] for issue in check["issues"])
        chapter_reports.append({**chapter_dict(vault, int(row["chapter_no"])), "check": check})

    latest_no = int(chapters[-1]["chapter_no"]) if chapters else None
    character_reports = []
    suppression_visible = False
    frozen_visible = False
    for character in vault.list_characters():
        item = {"holder_id": character["char_id"], "name": (character["names"] or {}).get("primary")}
        if latest_no is not None:
            view = vault.view_character(character["char_id"], latest_no)
            item.update({key: view[key] for key in ("summary", "units", "query_story_time")})
            for unit in view["units"]:
                if unit["status"] == "suppressed":
                    suppression_visible = True
                if unit["status"] == "frozen":
                    frozen_visible = True
        else:
            item["summary"] = {
                "total": 0,
                "extractable": 0,
                "frozen": 0,
                "suppressed": 0,
                "exempt": 0,
                "unknown_time": 0,
                "negative_dt": 0,
            }
            item["units"] = []
        character_reports.append(item)

    report = {
        "ok": True,
        "program_version": PROGRAM_VERSION,
        "spec_version": SPEC_VERSION,
        "database": vault.path,
        "generated_at": vault.now().isoformat(),
        "chapters": chapter_reports,
        "characters": character_reports,
        "promises": vault.list_promises(),
        "issue_codes": sorted(issue_codes),
        "format": fmt,
        "suppression_visible": suppression_visible,
        "frozen_visible": frozen_visible,
        "limitations": [
            "规则版抽取：只认 @指令 与有限的中文引号/别名/关键词模板；无 NLP 模型，召回有限。",
            "没有多版本、依赖图、C2/C4/C5、UI、真实宿主插件接入。",
            "extraction=complete 由作者在 @meta 中声明；程序不验证声明是否诚实。",
            "C3 的\"先后/同时\"证据用 event.props 标签表达（README「C3 约定」），不建模真实路程。",
            "memory_unit 是派生缓存；手工改缓存会被下一次重算覆盖。",
            "from_seq>0 的 rebuild_mind 以空基线重放，仅供调试，不等价于增量重建。",
            "章节修订会清除该章旧事件/获取/断言/事实/关系/承诺/信念事件（正文备份保留），"
            "但角色 status 是当前全局值，修订按新章内容重写、不回滚历史 status。",
            "文字相似判断是保守的包含匹配，不是语义理解；复杂改写可能漏判。",
            "性能未宣称毫秒级；见 README 中的可复现测量结果（测试规模下）。",
        ],
    }

    if fmt == "md":
        content = _render_markdown(vault, report)
        report["content"] = content
    else:
        content = json.dumps({k: v for k, v in report.items() if k != "content"}, ensure_ascii=False, indent=2)
        report["content"] = content

    if path is not None:
        target = Path(path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
        report["path"] = str(target)
    else:
        report["path"] = None
    return report

"""检查器入口：C1 系列 + C3 + C6，输出 issues/coverage/verdict。

检查器只读：不写库、不触发 recall、不调用任何写接口（不变量 I3）。
"""

from __future__ import annotations

from ..errors import NotFoundError
from .c1 import run_c1
from .c3 import run_c3
from .c6 import run_c6
from .common import chapter_meta, extraction_complete

__all__ = ["run_check", "run_c1", "run_c3", "run_c6"]


def compute_verdict(issues: list[dict], coverage: dict, extraction_is_complete: bool) -> str:
    """verdict 计算（README 记录本实现的严格取舍）。

    * 抽取不完整 / 有未归属语句 / 任一检查器 insufficient / 故事时间未知 → insufficient；
    * 只有 info 级 issue（合法的主观信念、说谎、猜测、全知豁免等）且覆盖完整 → clean，
      issue 仍会完整展示在 issues 里；
    * 存在 error/warn → issues_found。

    注意：error 与 insufficient 同时出现时，仍按保守策略返回 insufficient，
    error 会保留在 issues 中一并展示。
    """
    if not extraction_is_complete:
        return "insufficient"
    if coverage["props_unattributed"] > 0:
        return "insufficient"
    if "insufficient" in coverage["checkers"].values():
        return "insufficient"
    if not coverage["story_time_known"]:
        return "insufficient"
    if any(issue.get("severity") != "info" for issue in issues):
        return "issues_found"
    return "clean"


def run_check(vault, chapter_no: int) -> dict:
    chapter = vault._chapter_row(chapter_no)
    if chapter is None:
        raise NotFoundError(f"章节不存在：{chapter_no}")
    meta = chapter_meta(chapter)
    is_complete = extraction_complete(chapter)
    assertions = [
        dict(row)
        for row in vault.conn.execute(
            "SELECT * FROM assertion WHERE chapter_no = ? ORDER BY scene_seq, assertion_id",
            (chapter_no,),
        ).fetchall()
    ]
    c1 = run_c1(vault, chapter_no, chapter, assertions, is_complete)
    c3 = run_c3(vault, chapter_no)
    c6 = run_c6(vault, chapter_no)
    issues = c1["issues"] + c3["issues"] + c6["issues"]
    coverage = {
        "props_evaluated": c1["props_evaluated"],
        "props_unattributed": c1["props_unattributed"],
        "story_time_known": (
            chapter["story_time_start"] is not None or chapter["story_time_end"] is not None
        ),
        "checkers": {"C1": c1["status"], "C3": c3["status"], "C6": c6["status"]},
    }
    return {
        "ok": True,
        "chapter_no": chapter_no,
        "chapter_version": chapter["version"],
        "extraction": meta.get("extraction", "partial"),
        "issues": issues,
        "coverage": coverage,
        "verdict": compute_verdict(issues, coverage, is_complete),
    }

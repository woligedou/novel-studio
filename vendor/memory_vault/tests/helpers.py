"""测试公用工具：临时库、注入时钟、全表快照、章节构造。"""

from __future__ import annotations

import contextlib
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterator

from memory_vault import TABLES, Vault


class FixedClock:
    """可注入的挂钟；测试禁止依赖真实系统时间。"""

    def __init__(self, moment: datetime | None = None):
        self.moment = moment or datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, *, days: int = 0, seconds: int = 0) -> datetime:
        self.moment = self.moment + timedelta(days=days, seconds=seconds)
        return self.moment

    def set(self, moment: datetime) -> None:
        self.moment = moment


def make_vault(
    testcase,
    *,
    clock: FixedClock | None = None,
    cooldown_seconds: int = 3600,
    auto_revalidate: bool = True,
) -> Vault:
    """在临时目录建库，并注册清理。

    注意：不能用 tempfile.mkdtemp —— 它在 Windows 上以 0o700 调 mkdir，
    会被宿主沙箱的 ACL 策略变成当前用户不可再访问的目录（sqlite 也打不开）。
    这里用带随机后缀的普通目录（默认继承父目录权限）。
    """
    tmp = os.path.join(os.getcwd(), f".mv-test-{uuid.uuid4().hex[:12]}")
    os.makedirs(tmp)
    testcase.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
    path = os.path.join(tmp, "vault.db")
    vault = Vault(
        path,
        clock=clock or FixedClock(),
        cooldown_seconds=cooldown_seconds,
        auto_revalidate=auto_revalidate,
    )
    testcase.addCleanup(vault.close)
    vault.test_dir = tmp  # type: ignore[attr-defined]
    return vault


def chapter_text(
    chapter_no: int,
    body: str = "",
    *,
    start: int | None = 100,
    end: int | None = 200,
    extraction: str = "complete",
    title: str | None = None,
    characters: str = "",
) -> str:
    lines = [
        f"# 第 {chapter_no} 章",
        f"@meta start={start} end={end} extraction={extraction}"
        + (f" title={title}" if title else ""),
    ]
    if characters:
        lines.extend(characters.strip().splitlines())
    lines.append("")
    lines.append(body.strip())
    lines.append("")
    return "\n".join(lines)


DEFAULT_CHARACTERS = """
@char id=shen name=沈砚 aliases=沈捕头
@char id=liu name=柳娘
@char id=aqi name=阿七
 @char id=huolang name=货郎
""".replace(" @char", "@char")


def import_simple_chapter(vault: Vault, chapter_no: int = 1, **kwargs) -> dict:
    text = chapter_text(chapter_no, characters=DEFAULT_CHARACTERS, **kwargs)
    return vault.import_chapter(chapter_no, text)


def snapshot(vault: Vault) -> dict[str, list[tuple]]:
    """13 张表的完整快照（顺序无关，比较前排序）。"""
    result: dict[str, list[tuple]] = {}
    for table in TABLES:
        rows = vault.conn.execute(f"SELECT * FROM {table}").fetchall()
        result[table] = sorted(tuple(row) for row in rows)
    return result


def table_counts(vault: Vault) -> dict[str, int]:
    return {
        table: int(vault.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in TABLES
    }


@contextlib.contextmanager
def no_table_changes(testcase, vault: Vault) -> Iterator[None]:
    """断言块内所有表零变化（规格 I3：检查/视图只读）。"""
    before = snapshot(vault)
    yield
    after = snapshot(vault)
    if before != after:
        changed = [table for table in TABLES if before[table] != after[table]]
        testcase.fail(f"只读操作改动了表：{changed}")


def unit_map(vault: Vault, holder_id: str, chapter_no: int, at_scene_seq: int | None = None) -> dict:
    view = vault.view_character(holder_id, chapter_no, at_scene_seq)
    return {unit["ref"]: unit for unit in view["units"]}


def issue_codes(check: dict) -> list[str]:
    return [issue["code"] for issue in check["issues"]]


def single_issue(check: dict, code: str) -> dict:
    matches = [issue for issue in check["issues"] if issue["code"] == code]
    if len(matches) != 1:
        raise AssertionError(f"期望恰有一条 {code}，实际 {issue_codes(check)}")
    return matches[0]


__all__ = [
    "FixedClock",
    "make_vault",
    "chapter_text",
    "DEFAULT_CHARACTERS",
    "import_simple_chapter",
    "snapshot",
    "table_counts",
    "no_table_changes",
    "unit_map",
    "issue_codes",
    "single_issue",
]

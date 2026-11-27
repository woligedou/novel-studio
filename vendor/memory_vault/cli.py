"""命令行界面：``python -m memory_vault <command>``。

只依赖标准库 argparse；所有业务错误打印 ``{"ok": false, "error": {...}}`` 并以
退出码 1 结束，参数错误退出码 2。命令输出默认是人类可读中文，``--json``
给出结构化结果，便于脚本与验收复验。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import PROGRAM_VERSION, SPEC_VERSION, Vault, VaultError
from .store import POLICY_VERSION


def _print_json(value: Any) -> None:
    json.dump(value, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
    sys.stdout.write("\n")


def _result(vault: Vault, value: Any, args: argparse.Namespace) -> None:
    if getattr(args, "json", False):
        _print_json(value)
        return
    _human(vault, value, args)


def _human(vault: Vault, value: Any, args: argparse.Namespace) -> None:
    command = args.command
    if command in {"import-book", "project"}:
        items = value if isinstance(value, list) else [value]
        for item in items:
            if item.get("ok") is False:
                _print_json(item)
                continue
            counts = item.get("counts", {})
            removed = item.get("removed") or {}
            removed_total = sum(removed.values()) if isinstance(removed, dict) else 0
            print(
                f"章节 {item.get('chapter_no')} v{item.get('version')} 已写入："
                f"断言 {counts.get('assertions', 0)}，事件 {counts.get('events', 0)}，"
                f"获取 {counts.get('acquisitions', 0)}，信念事件 {counts.get('beliefs', 0)}，"
                f"承诺 {counts.get('promises', 0)}；"
                f"抽取={item.get('extraction')}，移除旧行={removed_total}"
            )
            if item.get("backup"):
                print(f"  旧正文备份：{item['backup']}")
        return

    if command == "check":
        chapters = value if isinstance(value, list) else [value]
        if not chapters:
            print("数据库里还没有章节。")
            return
        for check in chapters:
            coverage = check["coverage"]
            print(
                f"第 {check['chapter_no']} 章：verdict={check['verdict']} "
                f"抽取={check['extraction']} "
                f"C1={coverage['checkers']['C1']} "
                f"C3={coverage['checkers']['C3']} "
                f"C6={coverage['checkers']['C6']} "
                f"props={coverage['props_evaluated']} 未归属={coverage['props_unattributed']}"
            )
            for issue in check["issues"]:
                print(f"  [{issue['severity']}] {issue['code']}: {issue['message']}")
        return

    if command == "recall":
        if not value.get("ok"):
            print(json.dumps(value, ensure_ascii=False))
            return
        state = value.get("state", {})
        print(
            f"回忆成功：{value.get('holder_id')} / {value.get('ref_kind')}:{value.get('ref_id')} "
            f"rating={value.get('rating')} seq={value.get('seq')}"
        )
        print(
            f"  status={state.get('status')} R={state.get('R')} S={state.get('S')} "
            f"D={state.get('D')} 可提取={state.get('retrievable')} dt={state.get('dt')}"
        )
        return

    if command == "rebuild":
        print(f"记忆完整重算完成：holders={value.get('holders')} units={value.get('units')}")
        return

    if command == "diff":
        print(
            f"第 {value['chapter_no']} 章 {value['holder_id']} 的记忆差异"
            f"（{value['before_story_time']} → {value['after_story_time']}）："
            f"新增 {len(value['added'])}，移除 {len(value['removed'])}，变化 {len(value['changed'])}"
        )
        for item in value["added"]:
            print(f"  + {item['ref']}（{item['after']['status']}）")
        for item in value["removed"]:
            print(f"  - {item['ref']}")
        for item in value["changed"]:
            print(f"  ~ {item['ref']}：{', '.join(item['fields'])}")
        return

    if command == "export-report":
        if value.get("path"):
            print(f"报告已写入：{value['path']}（format={value.get('format')}）")
        else:
            print(value.get("content", ""))
        return

    _print_json(value)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--actor", default="cli", help="记录到账本的 actor")
    parser.add_argument("--reason", default=None, help="记录到账本的 reason")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m memory_vault",
        description=(
            "角色记忆体 0.1.0（执行规格 v2.0 MVP）：本地单人单作品的角色记忆抽取、"
            "检查、回忆、重放与报告。"
        ),
        epilog="示例：python -m memory_vault import-book samples/book --db demo.db",
    )
    parser.add_argument("--db", default="memory_vault.db", help="SQLite 数据库路径（默认 memory_vault.db）")
    parser.add_argument(
        "--version",
        action="version",
        version=f"memory_vault {PROGRAM_VERSION} (spec v{SPEC_VERSION})",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    p = sub.add_parser("import-book", help="导入一本书（目录按文件名数字排序，或单个章节文件）")
    p.add_argument("path", help="书稿目录或章节文件")
    p.add_argument("--prefix", default=None, help="幂等键前缀（默认 book）")
    _add_common(p)

    p = sub.add_parser("project", help="导入/修订单章（章节号显式给出）")
    p.add_argument("--chapter", type=int, required=True, help="章节号")
    p.add_argument("--file", required=True, help="章节文本路径")
    p.add_argument("--title", default=None, help="章节标题（覆盖 @meta title）")
    p.add_argument("--expected-hash", default=None, help="旧版正文 sha256；不匹配拒绝修订")
    p.add_argument("--source-name", default=None, help="来源文件名（默认取 file 名）")
    _add_common(p)

    p = sub.add_parser("check", help="检查一章或整本（只读）")
    p.add_argument("--chapter", type=int, default=None, help="章节号；省略则检查所有章")
    p.add_argument("--all", action="store_true", help="即使给了 --chapter 也检查整本")
    _add_common(p)

    p = sub.add_parser("recall", help="让角色回忆一条记忆（写事件，受冷却限制）")
    p.add_argument("--holder", required=True, help="角色 id")
    p.add_argument("--ref", required=True, help="引用，格式 kind:id，如 event:e_fire")
    p.add_argument("--rating", choices=("good", "hard"), default="good")
    p.add_argument("--chapter", type=int, default=None, help="章节号（默认最新章）")
    p.add_argument("--scene", type=int, default=1, help="场景序号（默认 1）")
    p.add_argument("--story-time", type=int, default=None, help="故事时间；省略用该章末尾时间")
    _add_common(p)

    p = sub.add_parser("rebuild", help="整本重放重建 memory_unit（写账本）")
    p.add_argument("--holder", default=None, help="只重建一个角色（调试用）")
    p.add_argument("--from-seq", type=int, default=0, help="从指定事件 seq 之后重放（调试用）")
    _add_common(p)

    p = sub.add_parser("diff", help="某角色在一章前后的记忆差异（只读）")
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--holder", required=True)
    _add_common(p)

    p = sub.add_parser("export-report", help="导出 Markdown/JSON 检查报告（只读）")
    p.add_argument("path", nargs="?", default=None, help="输出路径；省略则打印到 stdout")
    p.add_argument(
        "--format",
        choices=("md", "json"),
        default=None,
        help="报告格式；省略时按输出路径后缀推断（.json → JSON，否则 Markdown）",
    )
    _add_common(p)

    return parser


def _latest_chapter(vault: Vault) -> dict | None:
    rows = vault.list_chapters()
    return rows[-1] if rows else None


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    json_mode = getattr(args, "json", False)
    try:
        vault = Vault(args.db)
        with vault:
            if args.command == "import-book":
                result = vault.import_book(
                    args.path, actor=args.actor, reason=args.reason, idem_prefix=args.prefix
                )
                if json_mode:
                    _print_json(result)
                else:
                    _human(vault, result, args)
                return 0

            if args.command == "project":
                path = Path(args.file)
                content = path.read_text(encoding="utf-8")
                result = vault.import_chapter(
                    args.chapter,
                    content,
                    source_name=args.source_name or path.name,
                    title=args.title,
                    expected_content_hash=args.expected_hash,
                    actor=args.actor,
                    reason=args.reason,
                )
                _result(vault, result, args)
                return 0

            if args.command == "check":
                if args.all or args.chapter is None:
                    chapters = [int(row["chapter_no"]) for row in vault.list_chapters()]
                    result = [vault.check(no) for no in chapters]
                else:
                    result = vault.check(args.chapter)
                _result(vault, result, args)
                return 0

            if args.command == "recall":
                chapter_no = args.chapter
                chapter = None
                if chapter_no is None:
                    chapter = _latest_chapter(vault)
                    if chapter is None:
                        raise VaultError("数据库里还没有章节，无法回忆")
                    chapter_no = int(chapter["chapter_no"])
                else:
                    chapter = next(
                        (row for row in vault.list_chapters() if int(row["chapter_no"]) == chapter_no),
                        None,
                    )
                story_time = args.story_time
                if story_time is None and chapter is not None:
                    story_time = chapter.get("story_time_end")
                    if story_time is None:
                        story_time = chapter.get("story_time_start")
                kind, _, ref_id = args.ref.partition(":")
                if not ref_id:
                    parser.error("--ref 需要 kind:id 格式，例如 event:e_fire")
                result = vault.recall(
                    holder_id=args.holder,
                    ref_kind=kind,
                    ref_id=ref_id,
                    rating=args.rating,
                    chapter_no=chapter_no,
                    story_time=story_time,
                    scene_seq=args.scene,
                    policy_version=POLICY_VERSION,
                    actor=args.actor,
                    reason=args.reason,
                )
                _result(vault, result, args)
                return 0

            if args.command == "rebuild":
                result = vault.rebuild_mind(
                    args.holder, from_seq=args.from_seq, actor=args.actor, reason=args.reason
                )
                _result(vault, result, args)
                return 0

            if args.command == "diff":
                _result(vault, vault.diff(args.chapter, args.holder), args)
                return 0

            if args.command == "export-report":
                fmt = args.format
                if fmt is None:
                    fmt = (
                        "json"
                        if args.path and args.path.lower().endswith(".json")
                        else "md"
                    )
                result = vault.export_report(args.path, fmt=fmt)
                _result(vault, result, args)
                return 0

            parser.error(f"未知命令：{args.command}")
            return 2
    except VaultError as exc:
        _print_json({"ok": False, "error": exc.to_dict()})
        return 1
    except (OSError, ValueError) as exc:
        _print_json({"ok": False, "error": {"code": "CLI_ERROR", "message": str(exc)}})
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

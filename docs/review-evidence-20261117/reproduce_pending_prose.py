"""隔离复现待复核正文仍进入 Agent 历史工具；不调用模型，不读取正式 data。"""
import argparse
import json
from pathlib import Path
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--source-root", type=Path, required=True)
parser.add_argument("--data-dir", type=Path, required=True)
parser.add_argument("--expect-fixed", action="store_true", help="断言已修复；省略时仍按原历史缺陷复现断言。")
args = parser.parse_args()
source = args.source_root.resolve()
data = args.data_dir.resolve()
if data.exists():
    raise SystemExit("必须指定一个尚不存在的隔离数据目录。")
if data == source / "data" or (source / "data") in data.parents:
    raise SystemExit("禁止使用正式 data 目录。")
sys.path.insert(0, str(source))
from novel_studio.service import Service
from novel_studio.v2 import agent_memory, long_memory

svc = Service(data)
try:
    pid = svc.create_project({"title": "审查隔离复现"})["id"]

    def sign(chapter):
        check = svc.check_chapter(pid, chapter["id"], {"expected_revision": chapter["revision"]})
        svc.commit_chapter(pid, chapter["id"], {
            "expected_revision": chapter["revision"], "check_id": check["id"],
            "idempotency_key": check["id"], "acknowledge_insufficient": True,
            "acknowledgement_reason": "受控审查复现，不代表文学或抽取质量通过。",
        })

    def signed(text):
        chapter = svc.create_chapter(pid, {})
        chapter = svc.save_chapter(pid, chapter["id"], {"expected_revision": 0, "content": text})
        sign(chapter)
        return chapter

    first = signed("城门已经关闭。")
    second = signed("过期线索独有标记。")
    long_memory.rebuild(svc.db, pid)
    first = svc.save_chapter(pid, first["id"], {
        "expected_revision": first["revision"], "content": "城门已经打开。",
    })
    sign(first)
    session = agent_memory.MemorySession(svc.db, pid, "review", "voice", chapter_number=3)
    with svc.db.read() as conn:
        records = session.records(conn)
    result = {
        "second_needs_review": svc.get_chapter(pid, second["id"])["chapter"]["needs_review"],
        "agent_records_contain_pending_prose": any(
            r["kind"] == "chapter" and "过期线索独有标记" in r["content"] for r in records),
        "long_memory_pending_hits": long_memory.search(svc.db, pid, query="过期线索独有标记")["total"],
        "tool_search": session.execute("memory.search", {"scope": "history", "query": "过期线索独有标记"}),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    # 默认保留原复现含义；修复验收须显式选择 --expect-fixed，不能混淆两种退出码。
    assert result["second_needs_review"] is True
    assert result["agent_records_contain_pending_prose"] is (not args.expect_fixed)
    assert result["long_memory_pending_hits"] == 0
    assert result["tool_search"]["total"] == (0 if args.expect_fixed else 1)
finally:
    svc.close()

"""空库首次初始化：导入演示工程《雾灯镇》。

规则（docs/DEV_SPEC.md）：

* 只在宿主库确实没有任何作品时执行一次；
* 演示工程在 UI 与 API 中都必须能被识别（``is_demo=true``、标题带"（演示）"）；
* 导入失败不留下半成品：先发布记忆快照，再在一个宿主事务里写作品、
  章节与指针；事务失败会删除刚发布的快照；
* 不覆盖、不重复：已有作品时直接返回 False。

演示章节直接来自 ``samples/book``（与记忆库样例同源），因此演示内容不是
在代码里硬编码的"假正文"，而是仓库内可审查的样例文本。
"""

from __future__ import annotations

import re
from pathlib import Path

from . import REPO_ROOT
from . import memory, repo
from .db import Database
from .errors import ApiError
from .util import utc_now

DEMO_TITLE = "雾灯镇（演示）"
SEED_MARKER = "demo_seed_version"
SEED_VERSION = "1"
DEMO_WORLD_REVISION = 3

_HEADING_RE = re.compile(r"^\s*#\s*(?:第(?P<num>\d+)章)?\s*(?P<title>.*)$")
_FILE_NO_RE = re.compile(r"^(\d+)")
_META_PREFIX = "@meta"


def _parse_sample(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    heading_title = ""
    number = 0
    seen_heading = False
    meta_attrs: dict[str, str] = {}
    annotations: list[str] = []
    body: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if body:
                body.append("")
            continue
        if stripped.startswith("#") and not seen_heading:
            # 只有文件第一个标题是章节标题；后文里的 "# ..." 属于正文
            # （与原记忆库 parse_chapter 的行为一致）。
            match = _HEADING_RE.match(stripped)
            if match:
                number = int(match.group("num") or 0)
                heading_title = (match.group("title") or "").strip()
                seen_heading = True
                continue
        if stripped.lower().startswith(_META_PREFIX):
            for key, value in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|\S+)", stripped):
                meta_attrs[key.lower()] = value.strip('"')
            continue
        if stripped.startswith("@"):
            annotations.append(line.rstrip())
            continue
        body.append(line.rstrip())
    file_match = _FILE_NO_RE.match(path.name)
    if not number and file_match:
        number = int(file_match.group(1))
    if not number:
        raise ValueError(f"无法从样例文件名推断章节号：{path.name}")
    if not heading_title:
        heading_title = f"第{number}章"
    title = (meta_attrs.get("title") or heading_title).strip() or heading_title
    while body and not body[-1].strip():
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    extraction = (meta_attrs.get("extraction") or "partial").lower()
    if extraction != "complete":
        extraction = "partial"
    return {
        "number": number,
        "title": title,
        "annotations": "\n".join(annotations).strip("\n"),
        "content": "\n".join(body).strip("\n"),
        "extraction": extraction,
        # 演示章节是作者给定的完整标注，导入时明确视为已确认。
        "extraction_confirmed": True,
        "start": meta_attrs.get("start"),
        "end": meta_attrs.get("end"),
    }


def _characters_from_samples(samples: list[dict]) -> list[dict]:
    chars: list[dict] = []
    seen: set[str] = set()
    for sample in samples:
        for line in sample["annotations"].splitlines():
            stripped = line.strip()
            if not stripped or stripped.split()[0].lower() != "@char":
                continue
            attrs: dict[str, str] = {}
            positional: list[str] = []
            for token in stripped.split()[1:]:
                key, sep, value = token.partition("=")
                if sep and value:
                    attrs[key.lower()] = value.strip('"')
                else:
                    positional.append(token)
            # 样例使用 `@char id=shen name=沈砚 ...`；也容忍旧的 `@char shen 沈砚`。
            char_id = attrs.get("id") or (positional[0] if positional else "")
            name = attrs.get("name") or (positional[1] if len(positional) > 1 else char_id)
            if not char_id or not name or char_id in seen:
                continue
            seen.add(char_id)
            description = "；".join(
                f"{key}={value}" for key, value in attrs.items() if key not in {"id", "name"}
            )
            chars.append({"id": char_id, "name": name, "description": description})
    return chars


def _demo_plan() -> str:
    return (
        "第一至三章为演示内容：\n"
        "1. 雾灯镇发生纵火案，沈砚查案，柳娘、阿七、货郎相继出现；\n"
        "2. 货郎带来柳青的线索，阿七说出不该知道的细节；\n"
        "3. 雾散、柳娘认罪，线索收束到灶台下的信。\n"
        "可在演示工程上继续写第四章，或新建自己的作品。"
    )


def seed_if_empty(db: Database, data_dir: Path) -> bool:
    """空库时导入演示工程；返回是否真的导入了。"""
    with db.read() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM projects").fetchone()
        if int(row["c"]) > 0:
            return False
        seeded = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (SEED_MARKER,)
        ).fetchone()
        if seeded is not None:
            return False

    sample_dir = REPO_ROOT / "samples" / "book"
    files = sorted(
        (item for item in sample_dir.iterdir() if item.suffix.lower() == ".md"),
        key=lambda item: item.name,
    ) if sample_dir.is_dir() else []
    if not files:
        return False
    samples = sorted((_parse_sample(path) for path in files), key=lambda item: item["number"])
    if not samples:
        return False

    now = utc_now()
    project_id = "proj_demo_wudeng"
    characters = _characters_from_samples(samples)
    versions: list[dict] = []
    chapters: list[dict] = []
    for sample in samples:
        chapter_id = f"chap_demo_{sample['number']:03d}"
        annotations = sample["annotations"]
        if sample.get("start") or sample.get("end"):
            meta = []
            if sample.get("start"):
                meta.append(f"start={sample['start']}")
            if sample.get("end"):
                meta.append(f"end={sample['end']}")
            annotations = ("@meta " + " ".join(meta) + "\n" + annotations).strip("\n")
        digest = repo.hash_for_chapter(
            sample["title"], "", sample["content"], annotations
        )
        chapters.append(
            {
                "id": chapter_id,
                "project_id": project_id,
                "number": sample["number"],
                "title": sample["title"],
                "plan": "",
                "content": sample["content"],
                "annotations": annotations,
                "revision": 0,
                "draft_hash": digest,
                "status": "committed",
                "extraction": sample["extraction"],
                "extraction_confirmed": sample["extraction_confirmed"],
                "needs_review": False,
                "committed_revision": 0,
                "committed_hash": digest,
                "committed_at": now,
                "updated_at": now,
            }
        )
        versions.append(
            {
                "chapter_id": chapter_id,
                "number": sample["number"],
                "revision": 0,
                "title": sample["title"],
                "plan": "",
                "content": sample["content"],
                "annotations": annotations,
                "content_hash": digest,
                "extraction": sample["extraction"],
                "extraction_confirmed": sample["extraction_confirmed"],
            }
        )

    published: str | None = None
    try:
        with memory.staging(data_dir, versions, purpose="seed") as (vault, _work):
            published = memory.publish(vault, data_dir, project_id, DEMO_WORLD_REVISION)
        with db.tx() as conn:
            # 二次确认：并发启动时只允许一个初始化成功。
            count = conn.execute("SELECT COUNT(*) AS c FROM projects").fetchone()["c"]
            if int(count) > 0:
                raise ApiError("SEED_SKIPPED", "已有作品，跳过演示初始化。", status=409)
            repo.insert_project(
                conn,
                {
                    "id": project_id,
                    "title": DEMO_TITLE,
                    "genre": "古风悬疑",
                    "premise": "雾灯镇一场纵火案牵出旧信与旧罪；查案者必须在灯灭之前找到真相。",
                    "world": (
                        "雾灯镇：沿河小镇，入夜多雾，镇口有灯。\n"
                        "本工程由 samples/book 的演示章节初始化，仅用于展示工作流；"
                        "人物资料与未来规划是作者计划，不是既成事实。"
                    ),
                    "outline": _demo_plan(),
                    "characters": characters,
                    "world_revision": DEMO_WORLD_REVISION,
                    "memory_path": published,
                    "memory_world_revision": DEMO_WORLD_REVISION,
                    "demo": True,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            for chapter in chapters:
                repo.insert_chapter(conn, chapter)
            for index, version in enumerate(versions):
                chapter = chapters[index]
                repo.insert_version(
                    conn,
                    {
                        "id": f"ver_demo_{chapter['number']:03d}_0",
                        "project_id": project_id,
                        "chapter_id": chapter["id"],
                        "number": chapter["number"],
                        "revision": 0,
                        "title": chapter["title"],
                        "plan": "",
                        "content": chapter["content"],
                        "annotations": chapter["annotations"],
                        "content_hash": chapter["draft_hash"],
                        "extraction": chapter["extraction"],
                        "extraction_confirmed": chapter["extraction_confirmed"],
                        "world_revision": DEMO_WORLD_REVISION,
                        "check_id": None,
                        "commit_id": None,
                        "created_at": now,
                    },
                )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (SEED_MARKER, SEED_VERSION),
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('active_project_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (project_id,),
            )
        return True
    except BaseException:
        if published:
            memory.resolve(data_dir, published).unlink(missing_ok=True)
        raise

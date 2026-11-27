"""记忆库（memory_vault）适配层：重放、发布、只读视图。

原子可见性协议（见 docs/DEV_SPEC.md）：

1. 宿主 SQLite 是正文与签收账本的唯一权威；
2. 签收时先在一个全新的临时 Vault 中重放"全部已签收版本（目标章使用
   当前草稿）"，得到新的记忆库快照；
3. 快照先以临时文件名发布到 ``data/memory/<project>/world-<wr>-<rand>.db``
   （``os.replace`` 原子落位），旧快照保留；
4. 然后在宿主 SQLite 的一个事务里切换 ``projects.memory_path`` 并提升
   ``world_revision``。事务失败则删除新快照，指针仍指向旧快照。

这样重启后不会看到"正文已签收、记忆却半套"的状态；任何时刻读者要么
看到旧快照，要么看到完整的新快照。两个数据库并非天然分布式原子，我们
只承诺这个单机发布顺序。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

from memory_vault import Vault
from memory_vault.errors import VaultError

from .errors import ApiError, annotation_parse_error, internal, memory_replay_failed
from .util import compose_chapter_text
from .repo import version_payload

MEMORY_DIRNAME = "memory"
TMP_DIRNAME = "tmp"


def memory_root(data_dir: Path) -> Path:
    return Path(data_dir) / MEMORY_DIRNAME


def resolve(data_dir: Path, memory_path: str | None) -> Path | None:
    if not memory_path:
        return None
    path = Path(memory_path)
    if path.is_absolute():
        return path
    return Path(data_dir) / path


def _chapter_text(version: dict) -> str:
    return compose_chapter_text(
        int(version["number"]),
        version["title"],
        version["annotations"],
        version["content"],
        version["extraction"],
        confirmed=bool(version["extraction_confirmed"]),
    )


@contextmanager
def staging(
    data_dir: Path,
    versions: Sequence[dict],
    *,
    purpose: str,
    failure_factory=None,
) -> Iterator[tuple[Vault, Path]]:
    """在临时目录重放一组章节版本，退出时清理。

    ``versions`` 是按章节号排序的 dict（来自 ``repo.version_payload``）。
    重放失败会抛出 422（记忆库无法解析或约束冲突）。
    """
    work_root = Path(data_dir) / TMP_DIRNAME
    work_root.mkdir(parents=True, exist_ok=True)
    work = work_root / f"staging-{purpose}-{uuid.uuid4().hex}"
    work.mkdir(parents=True, exist_ok=False)
    factory = failure_factory or (
        lambda message, details: memory_replay_failed(message, details=details)
    )
    vault: Vault | None = None
    try:
        vault = Vault(work / "vault.db", auto_revalidate=False)
        with vault.batch():
            for version in versions:
                number = int(version["number"])
                text = _chapter_text(version)
                body_start = text.rfind(version["content"].rstrip()) if version["content"].strip() else 0
                try:
                    vault.import_chapter(
                        number,
                        text,
                        source_name=f"宿主章节 {version['chapter_id']}@r{version['revision']}",
                        title=version["title"] or f"第{number}章",
                        actor="novel-studio",
                        reason=f"{purpose}: 重放已签收版本 r{version['revision']}",
                        idem_key=f"{purpose}:{version['chapter_id']}:{version['revision']}:{version['content_hash']}",
                        attributions=[
                            {**record, "start": record["start"] + body_start,
                             "end": record["end"] + body_start}
                            for record in version.get("dialogue_attributions", [])
                        ],
                    )
                except VaultError as exc:
                    raise factory(
                        f"第{number}章无法写入记忆库：{exc}",
                        {"chapter_number": number, "reason": str(exc)},
                    ) from exc
        yield vault, work
    finally:
        if vault is not None:
            vault.close()
        shutil.rmtree(work, ignore_errors=True)


def staging_for_check(
    data_dir: Path, versions: Sequence[dict]
) -> "contextmanager":
    """检查用的临时库；标注解析失败是用户可修复的错误（422）。"""
    return staging(
        data_dir,
        versions,
        purpose="check",
        failure_factory=lambda message, details: annotation_parse_error(
            message, details=details
        ),
    )


def check_with_dialogue(vault, number, versions):
    raw = vault.check(number)
    current = next((v for v in versions if int(v["number"]) == number), {})
    raw["issues"] = [*raw.get("issues", []), *current.get("dialogue_issues", [])]
    raw.setdefault("coverage", {})["dialogue_attribution"] = current.get("dialogue_coverage", {"available": False})
    # 归属模型的疑点不升级为硬错误，也不能用它把规则覆盖不足改成 clean。
    if current.get("dialogue_issues") and raw.get("verdict") == "clean":
        raw["verdict"] = "issues_found"
    return raw


def checkpoint_vault(vault: Vault) -> None:
    try:
        vault.conn.execute("PRAGMA wal_checkpoint(FULL)")
    except sqlite3.DatabaseError:
        pass


def publish(
    vault: Vault, data_dir: Path, project_id: str, world_revision: int
) -> str:
    """把已关闭/已重放的临时 Vault 复制为新的权威记忆快照。

    返回相对 ``data_dir`` 的路径（存入 ``projects.memory_path``）。
    """
    root = memory_root(data_dir) / project_id
    root.mkdir(parents=True, exist_ok=True)
    checkpoint_vault(vault)
    final_name = f"world-{int(world_revision):04d}-{uuid.uuid4().hex[:12]}.db"
    final_path = root / final_name
    tmp_path = root / (final_name + ".tmp")
    source = Path(vault.path)
    try:
        shutil.copyfile(source, tmp_path)
        # 复制后再校验一次可打开，避免把损坏文件发布出去。
        probe = sqlite3.connect(str(tmp_path))
        try:
            probe.execute("SELECT COUNT(*) FROM chapter").fetchone()
        finally:
            probe.close()
        os.replace(tmp_path, final_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return final_path.relative_to(Path(data_dir)).as_posix()


def _snapshot_copy(source: Path, target: Path) -> None:
    """一致地复制一个可能带 WAL 的 SQLite 文件（只读打开源库）。"""
    uri = f"file:{source.as_posix()}?mode=ro"
    src = sqlite3.connect(uri, uri=True)
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _char_list(vault: Vault) -> list[dict]:
    result: list[dict] = []
    for row in vault.list_characters():
        names = row.get("names") if isinstance(row, dict) else None
        name = ""
        if isinstance(names, dict):
            name = names.get("primary") or names.get("name") or ""
            if not name and names:
                name = str(next(iter(names.values())))
        result.append({"id": row.get("char_id") or row.get("id"), "name": name or str(row.get("char_id"))})
    return result


def _fmt_time(value) -> str:
    return "" if value is None else str(value)


def _fact_content(item: dict) -> str:
    """world_fact 在 Vault 中是 subject/predicate/object 三元组，没有 content 字段。"""
    content = item.get("content")
    if isinstance(content, str) and content.strip():
        return content
    parts = [item.get("subject"), item.get("predicate"), item.get("object")]
    return "".join(
        str(part).strip() for part in parts if isinstance(part, str) and part.strip()
    ) or str(item.get("proposition") or "")


def _fact_props(item: dict) -> list:
    """world_fact 用 prop_key 表示命题键；保留真实键，不臆造 props。"""
    props = item.get("props")
    if isinstance(props, list) and props:
        return props
    prop_key = item.get("prop_key")
    return [prop_key] if isinstance(prop_key, str) and prop_key else []


def read_god(raw: dict, characters: list[dict]) -> dict:
    facts = []
    for item in raw.get("world_facts") or []:
        facts.append(
            {
                "id": item.get("fact_id"),
                "chapter": item.get("chapter_no"),
                "content": _fact_content(item),
                "props": _fact_props(item),
                "holder": item.get("holder_id"),
                "source": item.get("source"),
                "subject": item.get("subject"),
                "predicate": item.get("predicate"),
                "object": item.get("object"),
                "prop_key": item.get("prop_key"),
                "story_time": _fmt_time(item.get("story_time")),
            }
        )
    events = []
    for item in raw.get("events") or []:
        events.append(
            {
                "id": item.get("event_id"),
                "chapter": item.get("chapter_no"),
                "story_time": _fmt_time(item.get("story_time")),
                "summary": item.get("summary") or "",
                "props": item.get("props") or [],
                "participants": item.get("participants") or [],
            }
        )
    units = []
    for item in raw.get("assertions") or []:
        units.append(
            {
                "ref": f"assertion:{item.get('assertion_id')}",
                "kind": "assertion",
                # assertion 的说话者是 speaker_id，没有 holder_id。
                "holder": item.get("speaker_id"),
                "chapter": item.get("chapter_no"),
                "summary": item.get("proposition") or item.get("content") or "",
                "props": item.get("props") or [],
                "channel": item.get("channel"),
                "intent": item.get("intent"),
                "author_explained": bool(item.get("author_explained")),
                "author_note": item.get("author_note"),
            }
        )
    for item in raw.get("acquisitions") or []:
        ref_kind = item.get("ref_kind")
        ref_id = item.get("ref_id")
        units.append(
            {
                "ref": f"acquisition:{item.get('acq_id')}",
                "kind": "acquisition",
                "holder": item.get("holder_id"),
                "chapter": item.get("chapter_no"),
                # acquisition 没有 content/summary；用真实引用路径作摘要。
                "summary": f"{ref_kind}:{ref_id}" if ref_kind and ref_id else "",
                "props": item.get("visible_props") or [],
                "ref_kind": ref_kind,
                "ref_id": ref_id,
                "source": item.get("source"),
                "told_by": item.get("told_by_id"),
                "scope": item.get("scope"),
                "confidence": item.get("confidence"),
                "story_time": _fmt_time(item.get("story_time")),
            }
        )
    for item in raw.get("promises") or []:
        units.append(
            {
                "ref": f"promise:{item.get('promise_id')}",
                "kind": "promise",
                # promise 的承诺者是 promisor_id，没有 holder_id。
                "holder": item.get("promisor_id"),
                "chapter": item.get("chapter_no"),
                "summary": item.get("content") or "",
                "props": item.get("props") or [],
                "promisee": item.get("promisee_id"),
                "status": item.get("status"),
                "deadline_chapter": item.get("deadline_chapter"),
                "deadline_story_time": _fmt_time(item.get("deadline_story_time")),
            }
        )
    return {
        "facts": facts,
        "events": events,
        "units": units,
        "extra": {
            "relations": raw.get("relations") or [],
            "promises": raw.get("promises") or [],
            "characters": characters,
        },
    }


def read_character(raw: dict) -> dict:
    units = []
    for item in raw.get("units") or []:
        units.append(
            {
                "ref": item.get("ref") or f"{item.get('ref_kind')}:{item.get('ref_id')}",
                "kind": item.get("ref_kind"),
                "summary": item.get("ref_id"),
                "belief": item.get("belief"),
                "visible_props": item.get("visible_props") or [],
                "status": item.get("status"),
                "retrievable": item.get("retrievable"),
                "confidence": item.get("confidence"),
                "source": item.get("source"),
                "acquired_at_story_time": _fmt_time(item.get("acquired_at_story_time")),
            }
        )
    return {"facts": [], "events": [], "units": units, "extra": {"summary": raw.get("summary") or {}}}


@contextmanager
def open_snapshot(
    data_dir: Path, memory_path: str | None
) -> Iterator[Vault | None]:
    """把权威快照复制到临时文件后只读打开；绝不写正式库。"""
    source = resolve(data_dir, memory_path)
    if source is None or not source.exists():
        yield None
        return
    work_root = Path(data_dir) / TMP_DIRNAME
    work_root.mkdir(parents=True, exist_ok=True)
    work = work_root / f"read-{uuid.uuid4().hex}"
    work.mkdir()
    try:
        target = work / "snapshot.db"
        _snapshot_copy(source, target)
        vault = Vault(target, auto_revalidate=False)
        try:
            yield vault
        finally:
            vault.close()
    except sqlite3.DatabaseError as exc:  # pragma: no cover - 数据损坏时
        raise internal("记忆快照无法读取。") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def available_chapters(vault: Vault) -> list[dict]:
    return [
        {
            "number": int(item["chapter_no"]),
            "version": int(item.get("version") or 0),
            "content_hash": item.get("content_hash"),
            "title": (item.get("note") or {}).get("title") if isinstance(item.get("note"), dict) else None,
        }
        for item in vault.list_chapters()
    ]


def view_memory(
    data_dir: Path,
    memory_path: str | None,
    *,
    chapter: int | None,
    holder: str,
    world_revision: int,
    configured_characters: Sequence[dict] = (),
) -> dict:
    """构造 ``GET /api/projects/:pid/memory`` 的响应主体。"""
    with open_snapshot(data_dir, memory_path) as vault:
        if vault is None:
            return {
                "world_revision": world_revision,
                "chapter": 0,
                "holder": holder,
                "characters": [],
                "facts": [],
                "events": [],
                "units": [],
                "coverage": {},
                "readiness": "ready",
                "empty": True,
            }
        chapters = available_chapters(vault)
        numbers = [item["number"] for item in chapters]
        characters = _char_list(vault)
        if not numbers:
            return {
                "world_revision": world_revision,
                "chapter": 0,
                "holder": holder,
                "characters": characters,
                "facts": [],
                "events": [],
                "units": [],
                "coverage": {},
                "readiness": "ready",
                "empty": True,
            }
        if chapter is None:
            chapter = numbers[-1]
        if chapter == 0:
            return {
                "world_revision": world_revision,
                "chapter": 0,
                "holder": holder,
                "characters": characters,
                "facts": [],
                "events": [],
                "units": [],
                "coverage": {},
                "readiness": "ready",
                "empty": True,
            }
        if chapter not in numbers:
            raise ApiError(
                "CHAPTER_NOT_COMMITTED",
                f"第{chapter}章没有已签收内容，无法查看该时点记忆。",
                status=422,
                details={"chapter": chapter, "available": numbers},
            )
        try:
            if holder == "god":
                raw = vault.view_god(chapter)
                body = read_god(raw, characters)
                coverage = {
                    "facts": len(body["facts"]),
                    "events": len(body["events"]),
                    "units": len(body["units"]),
                }
            else:
                char = next((item for item in characters if item["id"] == holder), None)
                if char is None:
                    # 作品人物和规则抽取库是不同来源；缺抽取记录不等于角色不存在。
                    # 只承认宿主本作品的精确ID，不按姓名猜配，也不回退到全知视角。
                    if any(item['id'] == holder for item in configured_characters):
                        return {
                            'world_revision': world_revision, 'chapter': chapter, 'holder': holder,
                            'characters': characters, 'facts': [], 'events': [], 'units': [],
                            'coverage': {}, 'readiness': 'ready', 'empty': True,
                            'empty_reason': 'no_character_records',
                        }
                    raise ApiError(
                        "MEMORY_HOLDER_NOT_FOUND",
                        f"记忆库中没有角色 {holder}。",
                        status=404,
                        details={"holder": holder, "characters": [item["id"] for item in characters]},
                    )
                raw = vault.view_character(holder, chapter)
                body = read_character(raw)
                summary = body["extra"].get("summary") or {}
                coverage = {
                    "total": summary.get("total", 0),
                    "extractable": summary.get("extractable", 0),
                    "frozen": summary.get("frozen", 0),
                    "suppressed": summary.get("suppressed", 0),
                    "exempt": summary.get("exempt", 0),
                }
        except ApiError:
            raise
        except VaultError as exc:
            raise ApiError(
                "MEMORY_VIEW_FAILED", f"记忆视图生成失败：{exc}", status=422, details={"holder": holder}
            ) from exc
        empty = not body["facts"] and not body["events"] and not body["units"]
        return {
            "world_revision": world_revision,
            "chapter": chapter,
            "holder": holder,
            "characters": characters,
            "facts": body["facts"],
            "events": body["events"],
            "units": body["units"],
            "coverage": coverage,
            "readiness": "ready",
            "empty": empty,
            "extra": body["extra"],
        }

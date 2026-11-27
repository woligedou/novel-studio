"""通用工具：ID、时间、哈希、校验、章节合成、下载文件名。

设计要点：
* 章节 payload hash 由后端统一序列化（title/plan/content/annotations），
  前端不得自行拼接，避免"看起来一样、hash 不同"的签收竞态。
* 合成给记忆库的章节文本时，作者计划（plan）永远不进入记忆层；
  正文与 annotations 分栏存储，但 hash 同时绑定两者。
* ``@meta`` 来自 annotations 时只保留 start/end；extraction 永远由
  服务端根据"是否显式人工确认"决定，前端无法直接伪造 complete。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from .errors import validation

MAX_TITLE = 200
MAX_SHORT_TEXT = 2000
MAX_TEXT = 1_000_000
MAX_INSTRUCTION = 5000
MAX_REASON = 2000
MAX_IDEMPOTENCY_KEY = 200

_META_LINE_RE = re.compile(r"^\s*@meta(?:\s+(?P<attrs>.*))?$", re.IGNORECASE)
_ATTR_RE = re.compile(r"""(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>"[^"]*"|\S+)""")


def utc_now() -> str:
    """ISO-8601 UTC 时间（带 +00:00 偏移，可被 JS Date 直接解析）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chapter_payload_hash(title: str, plan: str, content: str, annotations: str) -> str:
    """签收载荷 hash：绑定标题、章计划、正文与记忆标注。"""
    payload = {
        "v": "chapter-payload-v1",
        "title": title,
        "plan": plan,
        "content": content,
        "annotations": annotations,
    }
    return sha256_text(canonical_json(payload))


def request_hash(payload: dict) -> str:
    return sha256_text(canonical_json(payload))


# ----------------------------------------------------------------------
# 输入校验
# ----------------------------------------------------------------------
def require_text(
    value: Any,
    field: str,
    *,
    max_length: int = MAX_TEXT,
    allow_empty: bool = True,
    allow_none: bool = False,
) -> str:
    if value is None:
        if allow_none:
            return ""
        raise validation(f"{field} 不能为空。", details={"field": field})
    if not isinstance(value, str):
        raise validation(f"{field} 必须是字符串。", details={"field": field})
    if len(value) > max_length:
        raise validation(
            f"{field} 超过长度上限 {max_length}。",
            details={"field": field, "max_length": max_length},
        )
    if not allow_empty and not value.strip():
        raise validation(f"{field} 不能为空。", details={"field": field})
    return value


def require_int(
    value: Any,
    field: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise validation(f"{field} 必须是整数。", details={"field": field})
    if minimum is not None and value < minimum:
        raise validation(
            f"{field} 不能小于 {minimum}。", details={"field": field, "minimum": minimum}
        )
    if maximum is not None and value > maximum:
        raise validation(
            f"{field} 不能大于 {maximum}。", details={"field": field, "maximum": maximum}
        )
    return value


def require_bool(value: Any, field: str, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise validation(f"{field} 必须是布尔值。", details={"field": field})
    return value


def require_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise validation(f"{field} 必须是非空字符串。", details={"field": field})
    return value.strip()


# ----------------------------------------------------------------------
# annotations / @meta 处理
# ----------------------------------------------------------------------
def _attrs(line: str) -> dict[str, str]:
    match = _META_LINE_RE.match(line)
    if not match:
        return {}
    result: dict[str, str] = {}
    for item in _ATTR_RE.finditer(match.group("attrs") or ""):
        raw = item.group("value")
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        result[item.group("key").lower()] = raw
    return result


def _as_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def strip_meta(annotations: str) -> tuple[str, int | None, int | None]:
    """移除 annotations 中的 ``@meta`` 行，返回 (剩余标注, start, end)。

    start/end 属于故事时间标注，由作者提供；extraction 不在此列，服务端
    根据人工确认状态重新生成。
    """
    kept: list[str] = []
    start: int | None = None
    end: int | None = None
    for line in (annotations or "").splitlines():
        if _META_LINE_RE.match(line):
            attrs = _attrs(line)
            start = _as_int(attrs.get("start")) or start
            end = _as_int(attrs.get("end")) or end
            continue
        kept.append(line)
    return "\n".join(kept).strip("\n"), start, end


def effective_extraction(extraction: str | None, confirmed: bool) -> str:
    """只有显式人工确认过的 complete 才会生效。"""
    if (extraction or "").strip().lower() == "complete" and confirmed:
        return "complete"
    return "partial"


def compose_chapter_text(
    number: int,
    title: str,
    annotations: str,
    content: str,
    extraction: str,
    *,
    confirmed: bool = True,
) -> str:
    """把宿主章节合成为 memory_vault 可解析的 Markdown 章节。

    * 标题行只用于阅读，真正标题通过 ``import_chapter(title=...)`` 传入；
    * ``@meta`` 的 extraction 由服务端决定（complete 需要人工确认）；
    * 作者计划（plan）不进入记忆层。
    """
    mode = effective_extraction(extraction, confirmed)
    cleaned, start, end = strip_meta(annotations)
    heading_title = (title or "").strip() or f"第{number}章"
    lines: list[str] = [f"# 第{number}章 {heading_title}", ""]
    meta_parts = [f"extraction={mode}"]
    if start is not None:
        meta_parts.append(f"start={start}")
    if end is not None:
        meta_parts.append(f"end={end}")
    lines.append("@meta " + " ".join(meta_parts))
    if cleaned.strip():
        lines.append("")
        lines.append(cleaned.rstrip())
    if content and content.strip():
        lines.append("")
        lines.append(content.rstrip())
    lines.append("")
    return "\n".join(lines)


def download_filename(title: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (title or "").strip()) or "novel"
    safe = safe.strip(" ._") or "novel"
    return f"{safe[:80]}-签收稿.md"


# ----------------------------------------------------------------------
# 其它
# ----------------------------------------------------------------------
def normalize_characters(value: Any) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise validation("characters 必须是数组。", details={"field": "characters"})
    result: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise validation(
                f"characters[{index}] 必须是对象。", details={"field": "characters"}
            )
        char_id = require_text(item.get("id"), f"characters[{index}].id", max_length=80)
        if not char_id.strip():
            raise validation(
                f"characters[{index}].id 不能为空。", details={"field": "characters"}
            )
        char_id = char_id.strip()
        if char_id in seen:
            raise validation(
                f"characters 中 id 重复：{char_id}", details={"field": "characters"}
            )
        seen.add(char_id)
        name = require_text(item.get("name"), f"characters[{index}].name", max_length=120)
        if not name.strip():
            raise validation(
                f"characters[{index}].name 不能为空。", details={"field": "characters"}
            )
        description = require_text(
            item.get("description"), f"characters[{index}].description", max_length=MAX_SHORT_TEXT
        )
        result.append(
            {"id": char_id, "name": name.strip(), "description": description.strip()}
        )
    return result

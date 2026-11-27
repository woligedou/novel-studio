"""规则抽取：把章节 Markdown 变成结构化写入计划。

两个输入层（README「抽取格式」有完整语法）：

1. ``@指令`` 行：作者显式声明的结构化事实（char/scene/event/fact/say/acq/...）。
   这是可复现的权威层；出现 ``@meta extraction=complete`` 时，检查器会把这一章
   当作"抽取完整"，C1 才会按 error 报。
2. 自然语言正文：只做**规则版**抽取——中文对白 ``“……”`` + 说话人别名匹配 +
   命题关键词模板 + 语气词推断 intent。召回有限；没有 ``@meta`` 的纯正文章节
   默认 ``extraction=partial``，检查结果会落到 insufficient，而不是假装通过。

抽取器不写数据库、不看挂钟；由 store 在事务里执行写入计划。
"""

from __future__ import annotations

import json
import re

from .errors import ParseError

# ---------------------------------------------------------------------------
# 关键词/语气模板（规则版，可读可改；README 说明其局限）
# ---------------------------------------------------------------------------

PROP_KEYWORDS: dict[str, tuple[str, ...]] = {
    "death": ("死了", "被杀", "尸体", "断气", "身亡"),
    "killer": ("凶手", "杀的人", "下的手", "行凶"),
    "motive": ("为了", "动机", "报仇", "救她", "救他", "救弟弟", "救妹妹"),
    "release": ("放走", "放跑", "松绑", "放了他", "放了她"),
    "arson": ("纵火", "放火", "点火", "烧了房子", "烧了客栈"),
    "direction": ("北边", "南边", "出城", "往北", "往南", "出了城"),
    "letter": ("书信", "纸条", "一封信", "信件"),
    "alibi": ("没离开", "一直在", "在客栈里", "在家"),
}

LIE_CUES = ("骗", "谎", "故意", "冷笑", "捏造")
GUESS_CUES = ("猜", "也许", "大概", "似乎", "可能", "恐怕", "说不定")
UNCERTAIN_CUES = ("不知道", "不确定", "说不清", "记不清")

_ATTR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|\S+)")
_QUOTE_RE = re.compile(r"[“\"「](?P<text>[^”\"」\n]{1,2000})[”\"」]")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(?P<title>.+?)\s*$")

CHANNELS = {"speech", "thought", "narration", "letter", "inner", "quotation"}
INTENTS = {"claim", "lie", "guess", "mistake", "uncertain", "pov"}
ROLES = {"principal", "secondary", "witness", "mentioned", "absent"}
SOURCES = {"lived", "witnessed", "told", "inferred", "read"}
SCOPES = {"full", "partial", "identity_only"}
STATUSES = {"alive", "dead", "exited", "missing"}

_PUNCT = set("，。；：！？、,.!?;:()（）《》<>「」『』“”‘’\"' \t\r\n")


def norm(text: str | None) -> str:
    """与 checkers.common.norm 相同的保守归一化（去标点、转小写）。"""
    if text is None:
        return ""
    return "".join(ch for ch in str(text) if ch not in _PUNCT).lower()
PROMISE_STATUSES = {"open", "kept", "broken", "cancelled"}
REF_KINDS = {"event", "world_fact", "assertion", "promise", "note"}


# ---------------------------------------------------------------------------
# 基础解析
# ---------------------------------------------------------------------------


def parse_attrs(text: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(text):
        value = match.group(2)
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        attrs[match.group(1)] = value
    return attrs


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _as_int(value: str | None, field: str, line_no: int) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ParseError(f"第 {line_no} 行：{field} 必须是整数，得到 {value!r}") from exc


def _as_float(value: str | None, default: float, field: str, line_no: int) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ParseError(f"第 {line_no} 行：{field} 必须是数字，得到 {value!r}") from exc


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _require(attrs: dict[str, str], key: str, line_no: int) -> str:
    value = attrs.get(key)
    if value is None or value == "":
        raise ParseError(f"第 {line_no} 行：缺少必填属性 {key}")
    return value


def _parse_ref(value: str, line_no: int) -> tuple[str, str]:
    if ":" not in value:
        raise ParseError(f"第 {line_no} 行：ref 需写成 kind:id，例如 event:e1，得到 {value!r}")
    kind, ref_id = value.split(":", 1)
    kind = kind.strip()
    ref_id = ref_id.strip()
    if kind not in REF_KINDS:
        raise ParseError(f"第 {line_no} 行：未知 ref kind {kind!r}，允许 {sorted(REF_KINDS)}")
    if not ref_id:
        raise ParseError(f"第 {line_no} 行：ref id 不能为空")
    return kind, ref_id


def names_from_profile(row) -> dict[str, str]:
    """把一行 character_profile 展开成 称谓→char_id。"""
    mapping: dict[str, str] = {}
    char_id = row["char_id"]
    mapping[char_id] = char_id
    try:
        names = json.loads(row["names"])
    except (TypeError, json.JSONDecodeError):
        names = {}
    primary = names.get("primary")
    if primary:
        mapping[str(primary)] = char_id
    for key in ("aliases", "address"):
        for alias in names.get(key) or []:
            mapping[str(alias)] = char_id
    return mapping


def known_names(conn) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for row in conn.execute("SELECT char_id, names FROM character_profile").fetchall():
        mapping.update(names_from_profile(row))
    return mapping


# ---------------------------------------------------------------------------
# 自然语言规则抽取
# ---------------------------------------------------------------------------


def detect_props(text: str) -> list[str]:
    found: list[str] = []
    for prop, words in PROP_KEYWORDS.items():
        if any(word in text for word in words):
            found.append(prop)
    return found


def detect_intent(text: str, prefix: str = "") -> str:
    haystack = f"{prefix}{text}"
    if any(cue in haystack for cue in LIE_CUES):
        return "lie"
    if any(cue in haystack for cue in UNCERTAIN_CUES):
        return "uncertain"
    if any(cue in haystack for cue in GUESS_CUES):
        return "guess"
    return "claim"


def _resolve_speaker(prefix: str, suffix: str, registry: dict[str, str]) -> str | None:
    """在引号前后找最靠近的已知称谓，返回 char_id。"""
    best: tuple[int, int, str] | None = None  # (distance, -len, char_id)
    window_start = max(0, len(prefix) - 30)
    for name, char_id in registry.items():
        idx = prefix.rfind(name, window_start)
        if idx >= 0:
            distance = len(prefix) - (idx + len(name))
            candidate = (distance, -len(name), char_id)
            if best is None or candidate < best:
                best = candidate
    if best is not None and best[0] <= 15:
        return best[2]
    after = suffix[:16]
    for name, char_id in registry.items():
        idx = after.find(name)
        if 0 <= idx <= 12:
            return char_id
    return None


def extract_prose_assertions(
    line: str, *, chapter_no: int, scene_seq: int, story_time: int | None,
    registry: dict[str, str], counter: list[int],
    offset: int = 0, attributions: list[dict] | None = None,
) -> list[dict]:
    """从一行自然语言正文抽取对白/心声断言（规则版）。"""
    out: list[dict] = []
    for match in _QUOTE_RE.finditer(line):
        text = match.group("text").strip()
        if not text:
            continue
        prefix = line[: match.start()]
        suffix = line[match.end() :]
        speaker_id = _resolve_speaker(prefix, suffix, registry)
        channel = "thought" if re.search(r"(心想|暗道|心里想|思忖|暗想)", prefix) else "speech"
        # 宿主校验当前版本与精确偏移；待复核条目显式清空说话人，防止退回最近姓名猜测。
        attributed = [a for a in attributions or []
                      if a.get("start") == offset + match.start() and a.get("end") == offset + match.end()]
        if len(attributed) == 1:
            speaker_id = attributed[0].get("speaker_id")
            channel = attributed[0].get("channel", channel)
        counter[0] += 1
        out.append(
            {
                "assertion_id": f"a_ch{chapter_no:03d}_prose_{counter[0]:03d}",
                "speaker_id": speaker_id,
                "channel": channel,
                "proposition": text,
                "props": detect_props(text),
                "intent": detect_intent(text, prefix),
                "author_explained": 0,
                "author_note": None,
                "audience_ids": None,
                "story_time": story_time,
                "chapter_no": chapter_no,
                "scene_seq": scene_seq,
                "source": "prose",
            }
        )
    return out


# ---------------------------------------------------------------------------
# 章节解析
# ---------------------------------------------------------------------------


def parse_chapter(
    text: str,
    chapter_no: int,
    registry: dict[str, str] | None = None,
    *,
    title: str | None = None,
    attributions: list[dict] | None = None,
) -> dict:
    registry = dict(registry or {})
    lines = text.splitlines()

    # 第一遍：收集 @char，供正文别名匹配（同一文件内先声明后使用也成立）。
    for raw in lines:
        stripped = raw.strip()
        if not stripped.startswith("@char"):
            continue
        attrs = parse_attrs(stripped)
        char_id = attrs.get("id")
        name = attrs.get("name")
        if char_id:
            registry[char_id] = char_id
        if char_id and name:
            registry[name] = char_id
        for alias in _csv(attrs.get("aliases")) + _csv(attrs.get("address")):
            if char_id:
                registry[alias] = char_id

    plan: dict = {
        "chapter_no": chapter_no,
        "title": title,
        "meta_title": None,
        "story_time_start": None,
        "story_time_end": None,
        "extraction": "partial",
        "characters": [],
        "facts": [],
        "events": [],
        "participations": [],
        "assertions": [],
        "acquisitions": [],
        "relations": [],
        "statuses": [],
        "promises": [],
        "beliefs": [],
        "recalls": [],
    }

    scene = {"seq": 1, "time": None, "place": None}
    scene_auto = 0
    counters = {"fact": 0, "event": 0, "assertion": 0, "acq": 0, "promise": 0, "relation": 0}
    prose_counter = [0]
    seen_ids: set[tuple[str, str]] = set()

    def unique_id(kind: str, value: str, line_no: int) -> str:
        key = (kind, value)
        if key in seen_ids:
            raise ParseError(f"第 {line_no} 行：{kind} id 重复：{value!r}")
        seen_ids.add(key)
        return value

    line_offsets, position = [], 0
    for raw_with_end in text.splitlines(keepends=True):
        line_offsets.append(position)
        position += len(raw_with_end)
    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            heading = _HEADING_RE.match(stripped)
            if heading and not plan["title"]:
                plan["title"] = heading.group("title").strip()
            continue

        if not stripped.startswith("@"):
            for item in extract_prose_assertions(
                stripped,
                chapter_no=chapter_no,
                scene_seq=scene["seq"],
                story_time=scene["time"],
                registry=registry,
                counter=prose_counter,
                offset=line_offsets[line_no - 1] + raw.index(stripped),
                attributions=attributions,
            ):
                unique_id("assertion", item["assertion_id"], line_no)
                plan["assertions"].append(item)
            continue

        head, _, rest = stripped.partition(" ")
        directive = head[1:].strip()
        attrs = parse_attrs(stripped)
        overridden_scene_seq = _as_int(attrs.get("seq"), "seq", line_no) or scene["seq"]
        overridden_time = _as_int(attrs.get("time"), "time", line_no)
        if overridden_time is None:
            overridden_time = scene["time"]
        place = attrs.get("place") or attrs.get("loc") or scene["place"]

        if directive == "meta":
            if attrs.get("title"):
                plan["meta_title"] = attrs["title"]
            if attrs.get("start") is not None:
                plan["story_time_start"] = _as_int(attrs.get("start"), "start", line_no)
            if attrs.get("end") is not None:
                plan["story_time_end"] = _as_int(attrs.get("end"), "end", line_no)
            extraction = (attrs.get("extraction") or "partial").strip().lower()
            if extraction not in {"complete", "partial"}:
                raise ParseError(f"第 {line_no} 行：extraction 只能是 complete/partial")
            plan["extraction"] = extraction
            if attrs.get("title"):
                plan["title"] = attrs["title"]
            continue

        if directive == "scene":
            scene_auto += 1
            scene = {
                "seq": _as_int(attrs.get("seq"), "seq", line_no) or scene_auto,
                "time": _as_int(attrs.get("time"), "time", line_no),
                "place": attrs.get("place") or attrs.get("loc"),
            }
            continue

        if directive == "char":
            char_id = unique_id("char", _require(attrs, "id", line_no), line_no)
            names = {
                "primary": attrs.get("name") or char_id,
                "aliases": _csv(attrs.get("aliases")),
                "address": _csv(attrs.get("address")),
                "forbidden": _csv(attrs.get("forbidden")),
            }
            plan["characters"].append(
                {
                    "char_id": char_id,
                    "names": names,
                    "age": _as_int(attrs.get("age"), "age", line_no),
                    "age_basis_story_time": _as_int(attrs.get("age_basis"), "age_basis", line_no),
                    "identity": attrs.get("identity"),
                    "tier": attrs.get("tier") or "minor",
                    "voice": attrs.get("voice"),
                    "status": attrs.get("status"),
                }
            )
            continue

        if directive == "fact":
            counters["fact"] += 1
            fact_id = unique_id(
                "fact", attrs.get("id") or f"f_ch{chapter_no:03d}_{counters['fact']:03d}", line_no
            )
            plan["facts"].append(
                {
                    "fact_id": fact_id,
                    "subject": _require(attrs, "subject", line_no),
                    "predicate": _require(attrs, "predicate", line_no),
                    "object": _require(attrs, "object", line_no),
                    "prop_key": _require(attrs, "prop", line_no),
                    "story_time": overridden_time,
                    "chapter_no": chapter_no,
                    "superseded_by": attrs.get("superseded_by"),
                }
            )
            continue

        if directive == "event":
            counters["event"] += 1
            event_id = unique_id(
                "event", attrs.get("id") or f"e_ch{chapter_no:03d}_{counters['event']:03d}", line_no
            )
            plan["events"].append(
                {
                    "event_id": event_id,
                    "chapter_no": chapter_no,
                    "story_time": overridden_time,
                    "summary": _require(attrs, "summary", line_no),
                    "location": place,
                    "props": _csv(attrs.get("props")),
                    "superseded_by": attrs.get("superseded_by"),
                }
            )
            continue

        if directive == "participate":
            participant_event = _require(attrs, "event", line_no).strip()
            char_id = _require(attrs, "char", line_no).strip()
            role = (attrs.get("role") or "witness").strip()
            if role not in ROLES:
                raise ParseError(f"第 {line_no} 行：未知 participation role {role!r}")
            plan["participations"].append(
                {"event_id": participant_event, "char_id": char_id, "role": role}
            )
            continue

        if directive == "say":
            counters["assertion"] += 1
            assertion_id = unique_id(
                "assertion",
                attrs.get("id") or f"a_ch{chapter_no:03d}_{counters['assertion']:03d}",
                line_no,
            )
            speaker_raw = attrs.get("speaker")
            speaker_id = None
            if speaker_raw and speaker_raw != "-":
                speaker_id = registry.get(speaker_raw, speaker_raw)
            channel = (attrs.get("channel") or "speech").strip()
            if channel not in CHANNELS:
                raise ParseError(f"第 {line_no} 行：未知 channel {channel!r}")
            intent = (attrs.get("intent") or "claim").strip()
            if intent not in INTENTS:
                raise ParseError(f"第 {line_no} 行：未知 intent {intent!r}")
            plan["assertions"].append(
                {
                    "assertion_id": assertion_id,
                    "speaker_id": speaker_id,
                    "channel": channel,
                    "proposition": _require(attrs, "text", line_no),
                    "props": _csv(attrs.get("props")),
                    "intent": intent,
                    "author_explained": 1 if _as_bool(attrs.get("explain")) else 0,
                    "author_note": attrs.get("note"),
                    "audience_ids": _csv(attrs.get("audience")) or None,
                    "story_time": overridden_time,
                    "chapter_no": chapter_no,
                    "scene_seq": overridden_scene_seq,
                    "source": "annotation",
                }
            )
            continue

        if directive == "acq":
            counters["acq"] += 1
            acq_id = unique_id(
                "acq", attrs.get("id") or f"q_ch{chapter_no:03d}_{counters['acq']:03d}", line_no
            )
            ref_kind, ref_id = _parse_ref(_require(attrs, "ref", line_no), line_no)
            source = _require(attrs, "source", line_no).strip()
            if source not in SOURCES:
                raise ParseError(f"第 {line_no} 行：未知 source {source!r}")
            scope = (attrs.get("scope") or "partial").strip()
            if scope not in SCOPES:
                raise ParseError(f"第 {line_no} 行：未知 scope {scope!r}")
            told_by = attrs.get("told_by")
            if told_by:
                told_by = registry.get(told_by, told_by)
            plan["acquisitions"].append(
                {
                    "acq_id": acq_id,
                    "holder_id": _require(attrs, "holder", line_no).strip(),
                    "ref_kind": ref_kind,
                    "ref_id": ref_id,
                    "source": source,
                    "told_by_id": told_by,
                    "scope": scope,
                    "visible_props": _csv(attrs.get("visible")),
                    "confidence": _as_float(attrs.get("confidence"), 0.8, "confidence", line_no),
                    "story_time": overridden_time,
                    "chapter_no": chapter_no,
                    "scene_seq": overridden_scene_seq,
                    "exempt": _as_bool(attrs.get("exempt")),
                    "intimacy": _as_float(attrs.get("intimacy"), None, "intimacy", line_no)
                    if attrs.get("intimacy")
                    else None,
                }
            )
            continue

        if directive == "rel":
            counters["relation"] += 1
            relation_id = unique_id(
                "relation", attrs.get("id") or f"r_ch{chapter_no:03d}_{counters['relation']:03d}", line_no
            )
            plan["relations"].append(
                {
                    "relation_id": relation_id,
                    "from_id": _require(attrs, "from", line_no).strip(),
                    "to_id": _require(attrs, "to", line_no).strip(),
                    "type": _require(attrs, "type", line_no),
                    "attitude": _as_int(attrs.get("attitude"), "attitude", line_no),
                    "since_story_time": _as_int(attrs.get("since"), "since", line_no),
                    "evidence_chapter": chapter_no,
                    "evidence_quote": attrs.get("quote"),
                }
            )
            continue

        if directive == "status":
            status = _require(attrs, "status", line_no).strip()
            if status not in STATUSES:
                raise ParseError(f"第 {line_no} 行：未知 status {status!r}")
            plan["statuses"].append(
                {
                    "char_id": _require(attrs, "char", line_no).strip(),
                    "status": status,
                    "chapter_no": _as_int(attrs.get("chapter"), "chapter", line_no) or chapter_no,
                }
            )
            continue

        if directive == "promise":
            counters["promise"] += 1
            promise_id = unique_id(
                "promise", attrs.get("id") or f"p_ch{chapter_no:03d}_{counters['promise']:03d}", line_no
            )
            status = (attrs.get("status") or "open").strip()
            if status not in PROMISE_STATUSES:
                raise ParseError(f"第 {line_no} 行：未知 promise status {status!r}")
            plan["promises"].append(
                {
                    "promise_id": promise_id,
                    "promisor_id": _require(attrs, "promisor", line_no).strip(),
                    "promisee_id": (attrs.get("promisee") or "").strip() or None,
                    "content": _require(attrs, "text", line_no),
                    "props": _csv(attrs.get("props")),
                    "deadline_chapter": _as_int(attrs.get("deadline_chapter"), "deadline_chapter", line_no),
                    "deadline_story_time": _as_int(attrs.get("deadline_time"), "deadline_time", line_no),
                    "status": status,
                    "evidence_chapter": chapter_no,
                }
            )
            continue

        if directive == "belief":
            kind = (attrs.get("kind") or "revise").strip()
            ref_kind, ref_id = _parse_ref(_require(attrs, "ref", line_no), line_no)
            holder_id = _require(attrs, "holder", line_no).strip()
            if kind == "revise":
                payload = {"belief": _require(attrs, "belief", line_no)}
                if attrs.get("confidence"):
                    payload["confidence"] = _as_float(attrs.get("confidence"), 1.0, "confidence", line_no)
            elif kind == "distort":
                payload = {
                    "distortion": _require(attrs, "distortion", line_no),
                    "belief": _require(attrs, "belief", line_no),
                }
            elif kind in ("exempt", "suppress"):
                payload = {"enabled": _as_bool(attrs.get("enabled"), True)}
            else:
                raise ParseError(f"第 {line_no} 行：@belief 不支持 kind={kind!r}")
            plan["beliefs"].append(
                {
                    "holder_id": holder_id,
                    "kind": kind,
                    "ref_kind": ref_kind,
                    "ref_id": ref_id,
                    "payload": payload,
                    "story_time": overridden_time,
                    "chapter_no": chapter_no,
                    "scene_seq": overridden_scene_seq,
                }
            )
            continue

        if directive == "recall":
            ref_kind, ref_id = _parse_ref(_require(attrs, "ref", line_no), line_no)
            rating = (attrs.get("rating") or "good").strip()
            if rating not in {"good", "hard"}:
                raise ParseError(f"第 {line_no} 行：recall rating 只能是 good/hard")
            plan["recalls"].append(
                {
                    "holder_id": _require(attrs, "holder", line_no).strip(),
                    "ref_kind": ref_kind,
                    "ref_id": ref_id,
                    "rating": rating,
                    "story_time": overridden_time,
                    "chapter_no": chapter_no,
                    "scene_seq": overridden_scene_seq,
                }
            )
            continue

        if directive == "note":
            continue

        raise ParseError(f"第 {line_no} 行：未知指令 @{directive}")

    # 时间范围：meta 未写时从场景/事件/事实推断
    scene_times = [
        _as_int(parse_attrs(line).get("time"), "time", 0)
        for line in lines
        if line.strip().startswith("@scene") and parse_attrs(line).get("time") is not None
    ]
    all_times = [t for t in scene_times if t is not None]
    all_times += [item["story_time"] for item in plan["events"] if item["story_time"] is not None]
    all_times += [item["story_time"] for item in plan["facts"] if item["story_time"] is not None]
    if all_times:
        inferred_start, inferred_end = min(all_times), max(all_times)
    else:
        inferred_start = inferred_end = None
    plan["story_time_start"] = (
        plan["story_time_start"] if plan["story_time_start"] is not None else inferred_start
    )
    plan["story_time_end"] = (
        plan["story_time_end"] if plan["story_time_end"] is not None else inferred_end
    )
    if plan["meta_title"]:
        plan["title"] = plan["meta_title"]
    return plan

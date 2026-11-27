"""对白归属的版本侧车；模型判断语义，宿主维护定位、身份和历史绑定。"""
from __future__ import annotations

from copy import deepcopy
import json
import re

from ..util import canonical_json, sha256_text, utc_now

DDL = """
CREATE TABLE IF NOT EXISTS v3_dialogue_bindings (
 project_id TEXT NOT NULL, chapter_id TEXT NOT NULL, revision INTEGER NOT NULL,
 content_hash TEXT NOT NULL, source_artifact_id TEXT NOT NULL DEFAULT '',
 payload TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(chapter_id,revision));
"""
QUOTE = re.compile(r'[“「"](?P<text>[^”」"\n]{1,2000})[”」"]')
CHANNELS = {"speech", "thought", "letter", "quotation"}
STATUSES = {"attributed", "anonymous", "unresolved", "ambiguous"}


def _identity(speaker, characters):
    matches = {c["id"] for c in characters
               if speaker == c["id"] or speaker == c.get("name")
               or speaker in c.get("aliases", [])}
    return next(iter(matches)) if len(matches) == 1 else None


def scan(content):
    # 相邻非空段落也参与指纹：原句未改而接话人物改变时，不能冒称旧判断仍有效。
    paragraphs = [(m.start(), m.end(), m.group()) for m in re.finditer(r"[^\r\n]+", content) if m.group().strip()]
    result, paragraph = [], 0
    for i, match in enumerate(QUOTE.finditer(content)):
        while paragraph + 1 < len(paragraphs) and paragraphs[paragraph][1] <= match.start():
            paragraph += 1
        context = [p[2] for p in paragraphs[max(0, paragraph - 1):paragraph + 2]]
        result.append({"id": f"Q{i + 1}", "anchor": match.group(), "utterance": match["text"],
                       "start": match.start(), "end": match.end(),
                       "context_hash": sha256_text(canonical_json(context)),
                       "speaker": "", "speaker_id": None, "channel": "speech",
                       "status": "unresolved", "review_state": "pending"})
    return result


def seed(content, notes, characters):
    records = scan(content)
    for record in records:
        candidates = []
        for note in notes:
            anchor = note.get("anchor", "")
            start = content.find(anchor) if anchor else -1
            if start >= 0 and content.find(anchor, start + 1) < 0 and start <= record["start"] and record["end"] <= start + len(anchor):
                candidates.append(note)
        speakers = {n["speaker"] for n in candidates}
        if len(speakers) == 1:
            speaker = speakers.pop()
            record.update(speaker=speaker, speaker_id=_identity(speaker, characters),
                          status="attributed", review_state="proposed")
    return package(content, records)


def package(content, records):
    return {"version": 1, "content_hash": sha256_text(content), "records": records,
            "coverage": {"total": len(records),
                         "reviewed": sum(r["review_state"] == "reviewed" for r in records),
                         "pending": sum(r["review_state"] != "reviewed" for r in records)}}


def carry(base, content):
    old = (base or {}).get("review") or {}
    previous = old.get("attribution") or {}
    if (base or {}).get("stale") or previous.get("content_hash") != sha256_text((base or {}).get("content", "")):
        previous = {}
    if previous and content == (base or {}).get("content"):
        return deepcopy(previous)
    records = scan(content)
    used, next_id = set(), max([int(r["id"][1:]) for r in previous.get("records", [])
                               if re.fullmatch(r"Q\d+", r.get("id", ""))] or [0]) + 1
    for record in records:
        same = [r for r in previous.get("records", []) if r["utterance"] == record["utterance"]]
        exact = [r for r in same if r["context_hash"] == record["context_hash"] and r["id"] not in used]
        candidate = exact[0] if len(exact) == 1 else same[0] if len(same) == 1 and same[0]["id"] not in used else None
        if candidate:
            record.update({k: deepcopy(candidate[k]) for k in
                           ("id", "speaker", "speaker_id", "channel", "status", "review_state")})
            if not exact:
                record["review_state"] = "pending"
            used.add(record["id"])
        else:
            record["id"] = f"Q{next_id}"
            next_id += 1
    return package(content, records)


def update(base, content, updates, characters):
    result = carry(base, content)
    if not isinstance(updates, list) or len(updates) > 400:
        raise ValueError("dialogue_updates 须为最多 400 项的增量数组")
    previous = ((base or {}).get("review") or {}).get("attribution") or {}
    known_ids = {r["id"] for r in previous.get("records", [])} | {
        r["id"] for r in carry(base, (base or {}).get("content", content))["records"]}
    touched, assigned_ids = set(), set()
    for item in updates:
        if not isinstance(item, dict):
            raise ValueError("归属增量必须是对象")
        anchor = item.get("anchor")
        if not isinstance(anchor, str) or not anchor or content.count(anchor) != 1:
            raise ValueError("归属增量 anchor 必须在当前正文唯一逐字定位")
        start = content.index(anchor)
        matches = [r for r in result["records"] if start <= r["start"] and r["end"] <= start + len(anchor)]
        if len(matches) != 1 or matches[0]["start"] in touched:
            raise ValueError("每条归属增量只关联一处未重复处理的引号原句")
        record = matches[0]
        if item.get("id") is not None and item["id"] not in known_ids:
            raise ValueError("归属增量引用未知旧编号；新增对白省略 id")
        status, channel = item.get("status"), item.get("channel", "speech")
        speaker = item.get("speaker", "")
        if status not in STATUSES or channel not in CHANNELS or not isinstance(speaker, str):
            raise ValueError("归属状态、表达渠道或说话人格式不正确")
        if status == "attributed" and not speaker.strip():
            raise ValueError("已归属对白必须给出说话人")
        if item.get("id"):
            if item["id"] in assigned_ids:
                raise ValueError("同一旧编号不能指向多处新对白")
            if any(r is not record and r["id"] == item["id"] for r in result["records"]):
                raise ValueError("旧编号仍绑定另一处原句，不能移接到新对白")
            assigned_ids.add(item["id"])
            record["id"] = item["id"]
        touched.add(record["start"])
        # 只接受语义字段，模型自报的 offset、hash、reviewed 和角色 ID 都不直接采信。
        record.update(anchor=anchor, speaker=speaker.strip(),
                      speaker_id=_identity(speaker.strip(), characters) if status == "attributed" else None,
                      channel=channel, status=status, review_state="reviewed")
    return package(content, result["records"])


def source(inputs, node):
    preferred = {"rhetoric": ("scene",), "voice": ("rhetoric", "scene"),
                 "actor": ("voice",), "judge": ("voice",), "final": ("voice",)}.get(node, ())
    for role in preferred:
        item = next((a for a in inputs if a["node_id"] == role and not a.get("stale")), None)
        if item and ((item.get("review") or {}).get("attribution")):
            return item
    return None


def prompt_context(base, content):
    value = carry(base, content)
    return canonical_json({
        "inherited": [{"id": r["id"], "speaker": r["speaker"], "channel": r["channel"],
                       "status": r["status"]} for r in value["records"] if r["review_state"] == "reviewed"],
        "needs_review": [{"id": r["id"], "anchor": r["anchor"], "speaker": r["speaker"],
                          "status": r["status"]} for r in value["records"] if r["review_state"] != "reviewed"],
        "notice": "继承条目仅表示旧版本模型判断，不能证明读者可辨认；新改、含混或冲突处提交增量。"})


def parse_voice(raw):
    text = raw.strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)[:-3].strip()
    if not text.startswith("{"):
        # 旧协议照常交付正文，但没有增量的部分不自动升级为已复核。
        return raw, []
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), str) or not payload["content"].strip():
        raise ValueError("声线交付须包含非空 content 正文")
    return payload["content"], payload.get("dialogue_updates", [])


def bind(conn, pid, cid, revision, content, *, artifact=None, previous_revision=None):
    value = None
    if artifact:
        value = (artifact.get("review") or {}).get("attribution")
        if value and value.get("content_hash") != sha256_text(content):
            value = None
    elif previous_revision is not None:
        row = conn.execute("SELECT payload FROM v3_dialogue_bindings WHERE project_id=? AND chapter_id=? AND revision=?",
                           (pid, cid, previous_revision)).fetchone()
        if row:
            old = json.loads(row["payload"])
            # 指纹相同的记录才继承；改稿不会借内容相似度恢复已经失效的判断。
            value = carry({"content": old["content"], "review": {"attribution": old["attribution"]}}, content)
    if value is not None:
        payload = {"content": content, "attribution": value}
        conn.execute("INSERT INTO v3_dialogue_bindings VALUES(?,?,?,?,?,?,?)",
                     (pid, cid, revision, sha256_text(content), (artifact or {}).get("id", ""),
                      canonical_json(payload), utc_now()))


def binding(conn, pid, version):
    row = conn.execute("SELECT payload,content_hash FROM v3_dialogue_bindings WHERE project_id=? AND chapter_id=? AND revision=?",
                       (pid, version["chapter_id"], version["revision"])).fetchone()
    if not row or row["content_hash"] != sha256_text(version["content"]):
        return None
    value = json.loads(row["payload"])["attribution"]
    return value if value.get("content_hash") == row["content_hash"] else None


def memory_records(content, value, characters):
    if not value or value.get("content_hash") != sha256_text(content):
        return []
    scanned = {(r["start"], r["end"]): r for r in scan(content)}
    result = []
    for record in value.get("records", []):
        actual = scanned.get((record.get("start"), record.get("end")))
        if (not actual or actual["utterance"] != record.get("utterance")
                or actual["context_hash"] != record.get("context_hash")):
            continue
        item = {k: record[k] for k in ("start", "end", "channel", "status")}
        # 改名/重名或用同名新人替换旧角色后不能重新绑定；只认可复核时已解析的同一身份。
        resolved = _identity(record.get("speaker"), characters)
        speaker_id = resolved if resolved and resolved == record.get("speaker_id") else None
        item["speaker_id"] = speaker_id if record["status"] == "attributed" and record.get("review_state") == "reviewed" else None
        if record.get("review_state") != "reviewed":
            item.update(status="unresolved", channel="speech")
        result.append(item)
    return result


def issues(content, value, number):
    if not value or value.get("content_hash") != sha256_text(content):
        return []
    result = []
    for record in value.get("records", []):
        if record["status"] == "ambiguous" and record["review_state"] == "reviewed":
            result.append({"code": "DIALOGUE_AMBIGUOUS", "severity": "warn", "chapter_no": number,
                           "message": "声线/定稿模型认为此处说话人存在歧义，需结合上下文复核；并非程序已证明的文学错误。",
                           "evidence": record["anchor"], "source": "model_attribution"})
    return result

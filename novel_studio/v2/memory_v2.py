"""第二阶段 S1 的作者侧仓储；不接提炼、Agent 或第一阶段派生索引。

写 API 接收已有事务中的 connection，不自行提交。类别专用字段保存在
payload 中，原生写入严格校验；旧条目缺项仅在带旧来源引用时允许待定。
"""
from __future__ import annotations

import json
import math

from ..util import canonical_json, new_id, sha256_text, utc_now

KINDS = {"entity", "event", "state_change", "cognition", "utterance", "thread", "world_rule"}
STATUSES = {"confirmed", "unconfirmed", "rejected", "retired"}
REQUIRED = {
    "entity": ("entity_id", "entity_type", "formal_name"),
    "event": ("description", "participants", "location", "cause_event_id", "result_event_id"),
    "state_change": ("entity_id", "attribute", "new_value"),
    "cognition": ("holder", "proposition", "attitude", "channel", "source_event_id", "source_utterance_id"),
    "utterance": ("speaker", "listeners", "original_text"),
    "thread": ("thread_id", "thread_kind", "first_pos", "action", "status"),
    "world_rule": ("rule", "origin"),
}

DDL = '''
CREATE TABLE IF NOT EXISTS v4_memory_entities (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
 entity_type TEXT NOT NULL CHECK(entity_type IN ('person','place','item','faction')),
 formal_name TEXT NOT NULL CHECK(length(trim(formal_name))>0), created_at TEXT NOT NULL,
 UNIQUE(project_id,branch,id));
CREATE TABLE IF NOT EXISTS v4_memory_aliases (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
 entity_id TEXT NOT NULL, alias TEXT NOT NULL CHECK(length(trim(alias))>0),
 start_chapter INTEGER NOT NULL CHECK(start_chapter>=0),
 end_chapter INTEGER CHECK(end_chapter>=start_chapter),
 UNIQUE(entity_id,alias,start_chapter),
 FOREIGN KEY(project_id,branch,entity_id) REFERENCES v4_memory_entities(project_id,branch,id));
CREATE INDEX IF NOT EXISTS idx_v4_alias_name ON v4_memory_aliases(project_id,branch,alias,start_chapter,end_chapter);
CREATE TABLE IF NOT EXISTS v4_memory_threads (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
 thread_kind TEXT NOT NULL CHECK(thread_kind IN ('foreshadowing','promise','suspense')),
 UNIQUE(project_id,branch,id));
CREATE TABLE IF NOT EXISTS v4_memory_records (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
 kind TEXT NOT NULL CHECK(kind IN ('entity','event','state_change','cognition','utterance','thread','world_rule')),
 source_kind TEXT NOT NULL CHECK(source_kind IN ('chapter','setting','legacy')),
 source_chapter_id TEXT, source_revision INTEGER CHECK(source_revision>=0), source_field TEXT,
 evidence TEXT, char_start INTEGER CHECK(char_start>=0), char_end INTEGER,
 content_hash TEXT, source_hash TEXT, source_fingerprint TEXT NOT NULL,
 narrative_chapter INTEGER NOT NULL CHECK(narrative_chapter>=0),
 narrative_scene INTEGER CHECK(narrative_scene>=0),
 story_time TEXT, story_order REAL,
 confirmation_status TEXT NOT NULL CHECK(confirmation_status IN ('confirmed','unconfirmed','rejected','retired')),
 extraction_version TEXT NOT NULL CHECK(length(extraction_version)>0),
 payload TEXT NOT NULL CHECK(json_valid(payload) AND json_type(payload)='object'),
 pending_fields TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(pending_fields) AND json_type(pending_fields)='array'),
 legacy_baseline_id TEXT, legacy_entry_index INTEGER,
 invalidation_status TEXT NOT NULL DEFAULT 'unchecked' CHECK(invalidation_status IN ('unchecked','valid','stale')),
 created_at TEXT NOT NULL,
 UNIQUE(project_id,branch,id), UNIQUE(legacy_baseline_id,legacy_entry_index),
 CHECK((char_start IS NULL AND char_end IS NULL) OR
       (char_start IS NOT NULL AND char_end IS NOT NULL AND char_end>char_start)),
 CHECK((legacy_baseline_id IS NOT NULL AND legacy_entry_index IS NOT NULL) OR
       (legacy_baseline_id IS NULL AND legacy_entry_index IS NULL AND narrative_scene IS NOT NULL
        AND evidence IS NOT NULL AND length(evidence)>0 AND char_start IS NOT NULL
        AND char_end-char_start=length(evidence) AND content_hash IS NOT NULL
        AND length(content_hash)>0 AND source_hash IS NOT NULL AND length(source_hash)>0
        AND length(source_fingerprint)>0 AND source_field IS NOT NULL AND length(source_field)>0
        AND ((source_kind='chapter' AND source_chapter_id IS NOT NULL AND source_revision IS NOT NULL)
             OR (source_kind='setting' AND source_chapter_id IS NULL AND source_revision IS NULL)))),
 CHECK(legacy_baseline_id IS NOT NULL OR COALESCE(CASE kind
  WHEN 'entity' THEN json_type(payload,'$.entity_id')='text' AND json_type(payload,'$.entity_type')='text'
                    AND json_type(payload,'$.formal_name')='text'
  WHEN 'event' THEN json_type(payload,'$.participants')='array' AND json_type(payload,'$.location')='text'
                   AND json_type(payload,'$.description')='text'
                   AND json_type(payload,'$.cause_event_id') IS NOT NULL AND json_type(payload,'$.result_event_id') IS NOT NULL
  WHEN 'state_change' THEN json_type(payload,'$.entity_id')='text' AND json_type(payload,'$.attribute')='text'
                          AND json_type(payload,'$.new_value') IS NOT NULL AND json_type(payload,'$.new_value')!='null'
  WHEN 'cognition' THEN json_type(payload,'$.holder')='text' AND json_type(payload,'$.proposition')='text'
                       AND json_extract(payload,'$.attitude') IN ('known','unknown','belief','suspect','forgot')
                       AND json_type(payload,'$.channel')='text'
                       AND json_type(payload,'$.source_event_id') IS NOT NULL AND json_type(payload,'$.source_utterance_id') IS NOT NULL
  WHEN 'utterance' THEN json_type(payload,'$.speaker')='text' AND json_type(payload,'$.listeners')='array'
                       AND json_type(payload,'$.original_text')='text'
  WHEN 'thread' THEN json_type(payload,'$.thread_id')='text' AND json_type(payload,'$.thread_kind')='text'
                    AND json_type(payload,'$.first_pos')='array' AND json_type(payload,'$.action')='text'
                    AND json_type(payload,'$.status')='text'
  WHEN 'world_rule' THEN json_type(payload,'$.rule')='text' AND json_extract(payload,'$.origin') IN ('setting','prose')
 END,0)));
CREATE INDEX IF NOT EXISTS idx_v4_records_position ON v4_memory_records(project_id,branch,narrative_chapter,narrative_scene,kind);
CREATE TABLE IF NOT EXISTS v4_memory_dependencies (
 project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
 dependent_kind TEXT NOT NULL CHECK(dependent_kind IN ('candidate','memory','index','summary','association','artifact')),
 dependent_id TEXT NOT NULL, dependency_kind TEXT NOT NULL
 CHECK(dependency_kind IN ('prose','candidate','memory','index','summary','association','artifact','setting','legacy')),
 dependency_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
 PRIMARY KEY(project_id,branch,dependent_kind,dependent_id,dependency_kind,dependency_id));
CREATE INDEX IF NOT EXISTS idx_v4_dependencies_source
 ON v4_memory_dependencies(project_id,branch,dependency_kind,dependency_id);
CREATE TABLE IF NOT EXISTS v4_memory_legacy_map (
 baseline_id TEXT NOT NULL, entry_index INTEGER NOT NULL, project_id TEXT NOT NULL,
 record_id TEXT REFERENCES v4_memory_records(id), reason TEXT,
 raw_entry TEXT NOT NULL, source_hash TEXT NOT NULL,
 PRIMARY KEY(baseline_id,entry_index),
 CHECK((record_id IS NULL AND reason IS NOT NULL) OR (record_id IS NOT NULL AND reason IS NULL)));
'''


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name}须为非负整数")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}不能为空")
    return value


def _branch(branch):
    if branch != "formal":
        raise ValueError("S1仅支持formal分支")


def _entity(conn, pid, branch, eid, entity_type=None):
    _text(eid, "entity_id")
    row = conn.execute("SELECT entity_type FROM v4_memory_entities WHERE project_id=? AND branch=? AND id=?",
                       (pid, branch, eid)).fetchone()
    if not row:
        raise ValueError("实体不属于本作品/分支")
    if entity_type is not None and row[0] != entity_type:
        raise ValueError(f"此字段须引用{entity_type}实体")


def _payload(conn, pid, branch, kind, payload):
    if not isinstance(payload, dict) or not set(REQUIRED[kind]) <= payload.keys():
        raise ValueError(f"{kind}缺少类别必填字段")
    if kind=='event' and 'assertion' in payload:
        from .protection import assertion
        assertion(payload)  # 旧协议可以缺标记，但不能把未知枚举写作事实。
    if kind=='utterance' and payload.get('mode')=='thought' and payload['listeners']:
        raise ValueError('心声不可有听者')
    nullable = {"cause_event_id", "result_event_id", "source_event_id", "source_utterance_id"}
    for field in REQUIRED[kind]:
        if field not in nullable and payload[field] is None:
            raise ValueError(f"{field}不能为null")
    for key in ("entity_id", "location", "speaker", "holder"):
        if key in payload:
            _entity(conn, pid, branch, payload[key], {"location": "place", "speaker": "person", "holder": "person"}.get(key))
    for key in ("participants", "listeners"):
        if key in payload:
            if not isinstance(payload[key], list) or (key == "participants" and not payload[key]):
                raise ValueError(f"{key}须为实体列表")
            for eid in payload[key]:
                _entity(conn, pid, branch, eid, "person" if key == "listeners" else None)
    for key in ("description", "attribute", "proposition", "channel", "original_text", "rule", "formal_name"):
        if key in payload:
            _text(payload[key], key)
    if kind == "cognition":
        if payload["attitude"] not in {"known", "unknown", "belief", "suspect", "forgot"}:
            raise ValueError("认知态度无效")
        if not (payload["source_event_id"] or payload["source_utterance_id"]):
            raise ValueError("认知须引用来源事件或言论")
    if kind == "world_rule" and payload["origin"] not in {"setting", "prose"}:
        raise ValueError("世界规则来源无效")
    for key, target in (("cause_event_id", "event"), ("result_event_id", "event"),
                        ("source_event_id", "event"), ("source_utterance_id", "utterance")):
        if payload.get(key) is not None and not conn.execute(
                "SELECT 1 FROM v4_memory_records WHERE id=? AND project_id=? AND branch=? AND kind=?",
                (payload[key], pid, branch, target)).fetchone():
            raise ValueError(f"{key}来源不存在或跨作品")
    if kind == "thread":
        if (payload["action"], payload["status"]) not in {
                ("plant", "open"), ("advance", "advanced"), ("resolve", "resolved"), ("abandon", "abandoned")}:
            raise ValueError("叙事事项动作与状态不匹配")
        pos = payload["first_pos"]
        if not isinstance(pos, (list, tuple)) or len(pos) != 2:
            raise ValueError("first_pos须为章和场景")
        for value in pos:
            _number(value, "first_pos")
        thread = conn.execute("SELECT thread_kind FROM v4_memory_threads WHERE id=? AND project_id=? AND branch=?",
                              (payload["thread_id"], pid, branch)).fetchone()
        if not thread or thread[0] != payload["thread_kind"]:
            raise ValueError("叙事事项未注册或类别不符")
    if kind == "entity":
        entity = conn.execute("SELECT entity_type,formal_name FROM v4_memory_entities WHERE id=?",
                              (payload["entity_id"],)).fetchone()
        if tuple(entity) != (payload["entity_type"], payload["formal_name"]):
            raise ValueError("实体资料不一致")


def insert_record(conn, project_id, kind, *, narrative_pos, source, payload,
                  confirmation_status="unconfirmed", extraction_version,
                  story_time=None, story_order=None, branch="formal", dependencies=(), record_id=None):
    """写一条不可覆盖的变化/事实；调用者提供证据定位及已校验的来源指纹。"""
    _branch(branch)
    _text(project_id, "project_id")
    if kind not in KINDS or confirmation_status not in STATUSES:
        raise ValueError("类别或确认状态无效")
    if not isinstance(narrative_pos, (list, tuple)) or len(narrative_pos) != 2:
        raise ValueError("narrative_pos须为章和场景")
    chapter, scene = (_number(x, "narrative_pos") for x in narrative_pos)
    if story_time is not None:
        _text(story_time, "story_time")
    if story_order is not None and (isinstance(story_order, bool) or not isinstance(story_order, (int, float))
                                    or not math.isfinite(story_order)):
        raise ValueError("story_order须为有限数或null")
    _text(extraction_version, "extraction_version")
    _payload(conn, project_id, branch, kind, payload)
    if kind == "thread":
        first = tuple(payload["first_pos"])
        if first > (chapter, scene):
            raise ValueError("首次出现位置不能晚于本次历史记录")
        previous = conn.execute(
            "SELECT payload FROM v4_memory_records WHERE project_id=? AND branch=? AND kind='thread' "
            "AND json_extract(payload,'$.thread_id')=? LIMIT 1", (project_id, branch, payload["thread_id"])).fetchone()
        if previous and json.loads(previous[0])["first_pos"] != list(first):
            raise ValueError("同一叙事事项须保留首次出现位置")
    source = dict(source)
    for key in ("kind", "field", "evidence", "content_hash", "source_hash", "fingerprint"):
        _text(source.get(key), key)
    start, end = (_number(source.get(key), key) for key in ("start", "end"))
    if end - start != len(source["evidence"]):
        raise ValueError("引文与字符区间不一致")
    if source["kind"] == "chapter":
        _text(source.get("chapter_id"), "chapter_id")
        _number(source.get("revision"), "revision")
    elif source["kind"] != "setting" or source.get("chapter_id") is not None or source.get("revision") is not None:
        raise ValueError("来源须为签收正文或初始资料")
    if kind=='utterance' and any(k in payload for k in ('truth','truth_evidence_ids','truth_at','is_lie','proposition_id','deception_evidence_ids')):
        from .propositions import native_speech
        payload=native_speech(conn,project_id,payload,source,chapter,record_id)
    deps = []
    for dep in dependencies:
        deps.append(tuple(_text(dep.get(k), k) for k in ("kind", "id", "fingerprint")))
        if deps[-1][0] not in {"prose", "candidate", "memory", "index", "summary", "association", "artifact", "setting", "legacy"}:
            raise ValueError("依赖类别无效")
    source_dep = ("prose", f"{source['chapter_id']}:{source['revision']}", source["fingerprint"]) if source["kind"] == "chapter" else (
        "setting", source["field"], source["fingerprint"])
    if not any(d[:2] == source_dep[:2] for d in deps):
        deps.append(source_dep)
    elif source_dep not in deps:
        raise ValueError("来源依赖指纹不一致")
    if len(set((d[0], d[1]) for d in deps)) != len(deps):
        raise ValueError("依赖重复")
    rid = record_id or new_id("mem2")
    pending = [k for k, v in (("story_time", story_time), ("story_order", story_order)) if v is None]
    conn.execute("INSERT INTO v4_memory_records "
                 "(id,project_id,branch,kind,source_kind,source_chapter_id,source_revision,source_field,evidence,"
                 "char_start,char_end,content_hash,source_hash,source_fingerprint,narrative_chapter,narrative_scene,"
                 "story_time,story_order,confirmation_status,extraction_version,payload,pending_fields,created_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (rid, project_id, branch, kind, source["kind"], source.get("chapter_id"), source.get("revision"),
                  source["field"], source["evidence"], start, end, source["content_hash"], source["source_hash"],
                  source["fingerprint"], chapter, scene, story_time, story_order, confirmation_status,
                  extraction_version, canonical_json(payload), canonical_json(pending), utc_now()))
    conn.executemany("INSERT INTO v4_memory_dependencies VALUES(?,?,?,?,?,?,?)",
                     [(project_id, branch, "memory", rid, *d) for d in deps])
    return rid


def register_entity(conn, project_id, entity_type, formal_name, *, narrative_pos, source,
                    extraction_version, aliases=(), entity_id=None, confirmation_status="unconfirmed", branch="formal"):
    """稳定 ID 不以姓名生成；正式名也登记为有章区间的名称，解析不绕过区间。"""
    _branch(branch)
    if entity_type not in {"person", "place", "item", "faction"}:
        raise ValueError("实体类型无效")
    _text(formal_name, "formal_name")
    eid = entity_id or new_id("entity")
    # 局部保存点保证调用者捕获校验异常后也不会留下半个实体。
    conn.execute("SAVEPOINT memory_entity")
    try:
        conn.execute("INSERT INTO v4_memory_entities VALUES(?,?,?,?,?,?)",
                     (eid, project_id, branch, entity_type, formal_name, utc_now()))
        insert_record(conn, project_id, "entity", narrative_pos=narrative_pos, source=source,
                      payload={"entity_id": eid, "entity_type": entity_type, "formal_name": formal_name},
                      extraction_version=extraction_version, confirmation_status=confirmation_status, branch=branch)
        add_alias(conn, project_id, eid, formal_name, narrative_pos[0], branch=branch)
        for alias in aliases:
            add_alias(conn, project_id, eid, alias["alias"], alias["start_chapter"], alias.get("end_chapter"), branch=branch)
    except BaseException:
        conn.execute("ROLLBACK TO memory_entity")
        raise
    finally:
        conn.execute("RELEASE memory_entity")
    return eid


def add_alias(conn, project_id, entity_id, alias, start_chapter, end_chapter=None, *, branch="formal"):
    _branch(branch)
    _entity(conn, project_id, branch, entity_id)
    _alias_range(alias, start_chapter, end_chapter)
    aid = new_id("alias")
    conn.execute("INSERT INTO v4_memory_aliases VALUES(?,?,?,?,?,?,?)",
                 (aid, project_id, branch, entity_id, alias, start_chapter, end_chapter))
    return aid


def _alias_range(alias, start, end):
    _text(alias, "alias")
    _number(start, "start_chapter")
    if end is not None and _number(end, "end_chapter") < start:
        raise ValueError("别名结束章不能早于起始章")


def update_alias(conn, project_id, alias_id, *, alias, start_chapter, end_chapter=None, branch="formal"):
    """仅改名称区间；实体 ID 不变。S2 负责确认及对应状态变化写入。"""
    _branch(branch)
    _alias_range(alias, start_chapter, end_chapter)
    changed = conn.execute("UPDATE v4_memory_aliases SET alias=?,start_chapter=?,end_chapter=? "
                           "WHERE id=? AND project_id=? AND branch=?",
                           (alias, start_chapter, end_chapter, alias_id, project_id, branch)).rowcount
    if not changed:
        raise ValueError("别名不存在于本作品")


def resolve_entity(conn, project_id, name, chapter, *, branch="formal"):
    """精确名称匹配；闭区间重名返回全部候选，绝不静默合并身份。"""
    _branch(branch)
    _number(chapter, "chapter")
    return [dict(r) for r in conn.execute(
        "SELECT DISTINCT e.* FROM v4_memory_entities e JOIN v4_memory_aliases a ON a.entity_id=e.id "
        "WHERE a.project_id=? AND a.branch=? AND a.alias=? AND a.start_chapter<=? "
        "AND (a.end_chapter IS NULL OR a.end_chapter>=?) ORDER BY e.id",
        (project_id, branch, name, chapter, chapter))]


def register_thread(conn, project_id, thread_kind, *, thread_id=None, branch="formal"):
    _branch(branch)
    if thread_kind not in {"foreshadowing", "promise", "suspense"}:
        raise ValueError("叙事事项类别无效")
    tid = thread_id or new_id("thread")
    conn.execute("INSERT INTO v4_memory_threads VALUES(?,?,?,?)", (tid, project_id, branch, thread_kind))
    return tid


def read_records(conn, project_id, *, before=None, kind=None, branch="formal"):
    """作者仓储原始历史，非 Agent 可见集；before 为不含当前场景的叙述上界。

    返回所有确认状态和待定标志，不推算当前值，也不执行失效传播/角色权限。
    """
    _branch(branch)
    sql, args = "SELECT * FROM v4_memory_records WHERE project_id=? AND branch=?", [project_id, branch]
    if kind is not None:
        if kind not in KINDS:
            raise ValueError("类别无效")
        sql += " AND kind=?"
        args.append(kind)
    if before is not None:
        if not isinstance(before, (list, tuple)) or len(before) != 2:
            raise ValueError("before须为章和场景")
        ch, scene = (_number(x, "before") for x in before)
        # 旧记录场景待定时不能猜它在同章上界之前；只允许更早章通过。
        sql += " AND (narrative_chapter<? OR (narrative_chapter=? AND narrative_scene<?))"
        args += [ch, ch, scene]
    rows = []
    for row in conn.execute(sql + " ORDER BY narrative_chapter,narrative_scene,created_at,id", args):
        item = dict(row)
        for field in ("payload", "pending_fields"):
            item[field] = json.loads(item[field])
        item["narrative_pos"] = [item["narrative_chapter"], item["narrative_scene"]]
        rows.append(item)
    return rows


def unmapped_entries(conn, project_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM v4_memory_legacy_map WHERE project_id=? AND record_id IS NULL ORDER BY baseline_id,entry_index",
        (project_id,))]


def correct_story_time(conn, project_id, record_id, *, story_time, story_order, branch="formal"):
    """作者校正故事时间只更新排序与待定标志，不改变叙述可见性或确认历史。"""
    _branch(branch)
    if story_time is not None:
        _text(story_time, "story_time")
    if story_order is not None and (isinstance(story_order, bool) or not isinstance(story_order, (int, float))
                                    or not math.isfinite(story_order)):
        raise ValueError("story_order须为有限数或null")
    row = conn.execute("SELECT pending_fields FROM v4_memory_records WHERE id=? AND project_id=? AND branch=?",
                       (record_id, project_id, branch)).fetchone()
    if not row:
        raise ValueError("记忆不存在于本作品")
    pending = [p for p in json.loads(row[0]) if p not in {"story_time", "story_order"}]
    pending += [k for k, v in (("story_time", story_time), ("story_order", story_order)) if v is None]
    conn.execute("UPDATE v4_memory_records SET story_time=?,story_order=?,pending_fields=? WHERE id=?",
                 (story_time, story_order, canonical_json(pending), record_id))


def _legacy_source(conn, snap, entry, cache):
    """用旧快照哈希匹配历史签收版本，绝不用当前草稿/最新版本冒充原来源。"""
    values, revision, content_hash = cache.get(snap["id"], ({}, None, None))
    if snap["id"] not in cache and snap["kind"] == "chapter":
        matches = [r for r in conn.execute(
            "SELECT * FROM chapter_versions WHERE project_id=? AND chapter_id=? AND commit_id IS NOT NULL",
            (snap["project_id"], snap["chapter_id"]))
            if sha256_text(canonical_json({"content": r["content"]})) == snap["source_hash"]]
        if len(matches) == 1:
            values = {"content": matches[0]["content"]}
            revision, content_hash = matches[0]["revision"], matches[0]["content_hash"]
    elif snap["id"] not in cache and snap["kind"] == "initial":
        p = conn.execute("SELECT * FROM projects WHERE id=?", (snap["project_id"],)).fetchone()
        if p:
            try:
                values = {"premise": p["premise"], "world": p["world"],
                          "characters": canonical_json(json.loads(p["characters"]))}
            except (ValueError, TypeError):
                values = {}
            if sha256_text(canonical_json(values)) != snap["source_hash"]:
                values = {}
    cache[snap["id"]] = values, revision, content_hash
    field = entry.get("source")
    text = values.get(field) if isinstance(field, str) else None
    evidence = entry.get("evidence")
    start = end = None
    if isinstance(text, str):
        content_hash = sha256_text(text)
        if isinstance(evidence, str) and evidence:
            offset = text.find(evidence)
            if offset >= 0 and text.find(evidence, offset + 1) < 0:
                start, end = offset, offset + len(evidence)
    return revision, content_hash, start, end


def _legacy_payload(snap, entry, thread_root):
    old = entry.get("kind")
    text = entry.get("text")
    if snap["kind"] not in {"initial", "chapter"}:
        return None, None, "unsupported_source_kind"
    if not isinstance(old, str) or not isinstance(entry.get("holder"), str) or not isinstance(entry.get("state"), str):
        return None, None, "invalid_legacy_fields"
    if not isinstance(text, str) or not text.strip():
        return None, None, "missing_text"
    if entry.get("holder") == "author":
        if entry.get("state") != "known":
            return None, None, "invalid_author_attitude"
    elif old != "knowledge":
        return None, None, "invalid_legacy_holder"
    if old == "fact":
        if snap["kind"] == "initial":
            return "world_rule", {"rule": text, "origin": "setting"}, None
        return "event", {"description": text, "participants": None, "location": None,
                         "cause_event_id": None, "result_event_id": None}, None
    if old in {"state", "relationship"}:
        return "state_change", {"entity_id": None, "attribute": "relationship" if old == "relationship" else None,
                                "new_value": text}, None
    if old == "knowledge":
        if not isinstance(entry.get("holder"), str) or entry["holder"] in {"", "author"}:
            return None, None, "knowledge_without_character"
        if entry.get("state") not in {"known", "unknown", "belief"}:
            return None, None, "unsupported_attitude"
        return "cognition", {"holder": entry["holder"], "proposition": text, "attitude": entry["state"],
                             "channel": (entry.get('semantics') or {}).get('channel') or None, "source_event_id": None, "source_utterance_id": None}, None
    if old in {"foreshadowing", "promise"}:
        root = thread_root((snap["id"], entry["_index"]))
        if root is None:
            return None, None, "invalid_thread_ref"
        status = entry.get("status", "open")
        if not isinstance(status, str) or status not in {"open", "resolved", "cancelled"}:
            return None, None, "unsupported_thread_status"
        own = (snap["id"], entry["_index"])
        action = {"resolved": "resolve", "cancelled": "abandon"}.get(status, "plant" if root == own else "advance")
        tid = "legacy_thread_" + sha256_text(canonical_json([snap["project_id"], *root]))[:32]
        return "thread", {"thread_id": tid, "thread_kind": old, "first_pos": None, "description": text,
                          "action": action, "status": {"plant": "open", "advance": "advanced", "resolve": "resolved", "abandon": "abandoned"}[action]}, None
    return None, None, "navigation_summary" if old == "summary" else "unsupported_kind"


def migrate_schema15(conn):
    """调用者必须持有事务；可重入，已映射/未映射的旧条目均以来源唯一键去重。"""
    if not conn.in_transaction:
        raise RuntimeError("schema15迁移必须在事务中执行")
    for statement in DDL.split(";"):
        if statement.strip():
            conn.execute(statement)
    snapshots = list(conn.execute("SELECT * FROM v2_memory_baselines ORDER BY chapter_number,created_at,id"))
    entries, malformed = {}, []
    for snap in snapshots:
        try:
            items = json.loads(snap["entries"])
        except (ValueError, TypeError):
            items = None
        if not isinstance(items, list):
            malformed.append((snap, -1, snap["entries"], "invalid_entries_json"))
            continue
        for index, entry in enumerate(items):
            if not isinstance(entry, dict):
                malformed.append((snap, index, canonical_json(entry), "invalid_entry"))
            else:
                entries[(snap["id"], index)] = (snap, entry)

    roots = {}
    def thread_root(key, visiting=None):
        if key in roots:
            return roots[key]
        visiting = set() if visiting is None else visiting
        if key in visiting or key not in entries:
            return None
        visiting.add(key)
        snap, entry = entries[key]
        ref = entry.get("thread_ref")
        if ref is None:
            roots[key] = key
            return key
        try:
            bid, index = ref.rsplit(":", 1)
            target = (bid, int(index))
            prior_snap, prior = entries[target]
        except (AttributeError, ValueError, KeyError, TypeError):
            return None
        if (prior_snap["project_id"] != snap["project_id"] or prior.get("kind") != entry.get("kind")
                or prior.get("holder") != entry.get("holder")
                or prior_snap["chapter_number"] >= snap["chapter_number"]):
            return None
        roots[key] = thread_root(target, visiting)
        return roots[key]

    for snap, index, raw, reason in malformed:
        conn.execute("INSERT OR IGNORE INTO v4_memory_legacy_map VALUES(?,?,?,?,?,?,?)",
                     (snap["id"], index, snap["project_id"], None, reason, raw, snap["source_hash"]))
    source_cache = {}
    for (bid, index), (snap, original) in entries.items():
        if conn.execute("SELECT 1 FROM v4_memory_legacy_map WHERE baseline_id=? AND entry_index=?", (bid, index)).fetchone():
            continue
        kind, payload, reason = _legacy_payload(snap, original | {"_index": index}, thread_root)
        rid = None
        if kind:
            rid = "legacy_mem2_" + sha256_text(canonical_json([bid, index]))[:32]
            if kind == "thread":
                root = thread_root((bid, index))
                payload["first_pos"] = [entries[root][0]["chapter_number"], None]
                conn.execute("INSERT OR IGNORE INTO v4_memory_threads VALUES(?,?,?,?)",
                             (payload["thread_id"], snap["project_id"], "formal", payload["thread_kind"]))
            revision, digest, start, end = _legacy_source(conn, snap, original, source_cache)
            evidence = original.get("evidence")
            field = original.get("source")
            evidence = evidence if isinstance(evidence, str) and evidence else None
            field = field if isinstance(field, str) and field else None
            pending = ["narrative_scene", "story_time", "story_order"]
            if revision is None and snap["kind"] == "chapter":
                pending.append("source_revision")
            for key, value in (("content_hash", digest), ("char_range", start), ("evidence", evidence), ("source_field", field)):
                if value is None or value == "":
                    pending.append(key)
            pending += ["payload." + key for key, value in payload.items() if value is None]
            if kind == "thread":
                pending.append("payload.first_pos.scene")
            if kind == "cognition":
                pending.append("payload.holder_entity_id")
            fingerprint = sha256_text(canonical_json([bid, index, snap["source_hash"], original, revision, digest]))
            # active=0 的作者历史保留为 retired；不把候选任务或摘要升为确认事实。
            status = "confirmed" if snap["active"] else "retired"
            payload["legacy_entry"] = original
            conn.execute("INSERT INTO v4_memory_records "
                         "(id,project_id,branch,kind,source_kind,source_chapter_id,source_revision,source_field,evidence,"
                         "char_start,char_end,content_hash,source_hash,source_fingerprint,narrative_chapter,narrative_scene,"
                         "confirmation_status,extraction_version,payload,pending_fields,legacy_baseline_id,legacy_entry_index,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (rid, snap["project_id"], "formal", kind, "legacy", snap["chapter_id"], revision,
                          field if isinstance(field, str) else None, evidence if isinstance(evidence, str) else None,
                          start, end, digest, snap["source_hash"], fingerprint, snap["chapter_number"], None,
                          status, "legacy-schema14-map-1", canonical_json(payload), canonical_json(pending), bid, index, snap["created_at"]))
            conn.execute("INSERT INTO v4_memory_dependencies VALUES(?,?,?,?,?,?,?)",
                         (snap["project_id"], "formal", "memory", rid, "legacy", f"{bid}:{index}", fingerprint))
            candidate = conn.execute("SELECT baseline,result,status FROM v2_steward_jobs WHERE id=? AND project_id=?",
                                     (snap["job_id"], snap["project_id"])).fetchone()
            if candidate:
                conn.execute("INSERT INTO v4_memory_dependencies VALUES(?,?,?,?,?,?,?)",
                             (snap["project_id"], "formal", "memory", rid, "candidate", snap["job_id"], sha256_text(canonical_json(tuple(candidate)))))
            if revision is not None:
                conn.execute("INSERT INTO v4_memory_dependencies VALUES(?,?,?,?,?,?,?)",
                             (snap["project_id"], "formal", "memory", rid, "prose", f"{snap['chapter_id']}:{revision}", digest))
        conn.execute("INSERT INTO v4_memory_legacy_map VALUES(?,?,?,?,?,?,?)",
                     (bid, index, snap["project_id"], rid, reason, canonical_json(original), snap["source_hash"]))

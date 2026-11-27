"""作者岗位的派生角色履历。只归纳可定位的已确认条目，严格限知沿独立视图。"""
from pathlib import Path
from ..errors import validation
from ..util import canonical_json, sha256_text
from . import store

MODULES = ("角色核心定位", "当前剧情坐标", "近期关键事件链", "人物三层状态", "诉求分层",
           "能力与资源", "关键关系网", "未引爆伏笔与剧情债务", "人物弧光进度")
VERSION = "character-progress-3"
SPECIALIST = "character_progress"
TASK = ("你是角色进度总结岗位。仅对指定人物、正式线和章前已给出的来源进行专业文学归纳。"
        "已成立事实、人物认知、作者设计分别陈述。保持主语、时间、否定、渠道与条件。"
        "不得代作者确认、委派或新增未来经历。按九模块输出 JSON {modules:{模块名:[{text,refs:[来源ID]}]},"
        "unresolved:字符串}。没有依据的模块留空。每项说明对应材料，弧光等解读标明是文学分析。"
        "保留未完事项、限制、秘密和关系方向。")


def derive(conn, pid, before, exclude_chapters=(), *, full=False):
    from .steward import active_memories, project
    from .structured_memory import View
    profiles = project(conn, pid)["characters"]
    snapshots = [s for s in active_memories(conn, pid, before=before) if s["chapter_id"] not in exclude_chapters]
    if any(not snap["valid"] for snap in snapshots):
        return {"status":"refresh_required", "before":before, "items":[],
                "reason":"先更新来源已变化的原始记忆，再重建角色总结"}
    by_id = {p["id"]: {m:[] for m in MODULES} for p in profiles}
    for p in profiles:
        by_id[p["id"]][MODULES[0]].append({"name":p["name"], "source":"character:"+p["id"],
                                           "description":p["description"] if full else p["description"][:320],
                                           "detail_available":len(p["description"])>320,"layer":"作者设定，含计划的描述不代表经历或知情"})
    def add(holder, module, claim):
        if holder in by_id:
            by_id[holder][module].append(claim)
    threads, sources = {}, []
    for snap in snapshots:
        sources.append([snap['id'],sha256_text(canonical_json(snap['entries']))])
        for i,e in enumerate(snap["entries"]):
            if e["kind"] in {"foreshadowing","promise"}:
                threads[e.get("thread_ref") or f"{snap['id']}:{i}"] = (snap["id"],i)
    for snap in snapshots:
        for i, e in enumerate(snap["entries"]):
            if e["kind"] in {"foreshadowing","promise"} and threads[e.get("thread_ref") or f"{snap['id']}:{i}"] != (snap['id'],i):
                continue
            sem = e.get("semantics", {})
            holders = [e["holder"]] if e["holder"] != "author" else sem.get("subjects", [])
            module = sem.get("module") or (MODULES[7] if e["kind"] in {"foreshadowing","promise"}
                       else MODULES[6] if e['kind']=='relationship' else MODULES[5] if e['kind']=='state'
                       else MODULES[3] if e["kind"] == "knowledge" else MODULES[2])
            for holder in holders:
                add(holder, module, {"text":e["text"], "holder":e["holder"], "state":e["state"],
                    "kind":e["kind"], "status":e.get("status"), "chapter":snap["chapter_number"],
                    "source":f"baseline:{snap['id']}:{i}", "semantics":sem})
    from .legacy_memory import character_records
    data_dir = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent
    for record in character_records(conn,data_dir,pid,before,profiles,exclude_chapters=exclude_chapters):
        sources.append([record['id'],record['revision']])
        for unit in store.loads(record["content"],{})["units"]:
            add(record["holder"],MODULES[3],{"source":record["id"],"chapter":record["chapter_number"],
                "kind":"签收认知","text":canonical_json(unit),"holder":record["holder"]})
    mapping = {r["entity_id"]:r["profile_id"] for r in conn.execute(
        "SELECT entity_id,profile_id FROM v4_profile_links WHERE project_id=? AND branch='formal'", (pid,))}
    if mapping:
        view = View(conn,pid,(before,0),exclude_chapters=exclude_chapters)
        latest = {}
        for row in view.visible():
            if row["confirmation_status"] != "confirmed":
                continue
            p, kind = row["payload"], row["kind"]
            if kind in {"event","utterance"}:
                # S3 为旧协议过滤判据字段，派生总结必须取回原断言和言论性质。
                p = store.loads(conn.execute("SELECT payload FROM v4_memory_records WHERE id=?",(row["id"],)).fetchone()[0],{})
            people = p.get("participants",[]) if kind == "event" else [p.get("holder") or p.get("entity_id") or p.get("speaker")]
            module = {"cognition":MODULES[3],"state_change":MODULES[5],"event":MODULES[2],"utterance":MODULES[2]}.get(kind)
            if not module:
                continue
            for person in people:
                if person not in mapping:
                    continue
                sources.append([row['id'],row['source_fingerprint'],person,mapping[person],sha256_text(canonical_json(p))])
                if kind=='state_change':
                    attr=p['attribute']
                    if attr.startswith('relationship:') or (attr.startswith('与') and attr.endswith('关系')):
                        module=MODULES[6]
                    key=(mapping[person],module,attr)
                    pos=(row['narrative_chapter'],row['narrative_scene'])
                    order=row['story_order']
                    previous=latest.get(key)
                    if previous and order is not None and previous[1] is not None and order < previous[1]:
                        continue
                    if previous and previous[0]!=pos and order is not None and previous[1] is not None and order>previous[1]:
                        by_id[mapping[person]][module]=[c for c in by_id[mapping[person]][module] if c.get('attribute')!=attr]
                    latest[key]=(pos,order)
                if kind=='event' and p.get('assertion')=='established':
                    by_id[mapping[person]][MODULES[1]]=[dict(chapter=row['narrative_chapter'],scene=row['narrative_scene'],
                        story_time=row['story_time'],order=row['story_order'],source='s3:'+row['id'],layer='最后披露的已成立事件，不推定当前所在地')]
                add(mapping.get(person), module, {"kind":kind, "chapter":row["narrative_chapter"],
                    "source":"s3:"+row["id"], "state":p.get("attitude") or p.get("assertion") or kind,
                    **({'attribute':p['attribute'],'story_order':row['story_order'],
                        'layer':'按有据故事时序合并，先后不明的异值保留待核对'} if kind=='state_change' else {}),
                    **({'source_event':p.get('source_event_id'),'source_speech':p.get('source_utterance_id'),'channel':p.get('channel')} if kind=='cognition' else {}),
                    **({'speaker':person,'truth':p.get('truth','unknown'),'layer':'言论不是客观结论'} if kind=='utterance' else {}),
                    "text":p.get("proposition") or p.get("description") or p.get("original_text") or
                           canonical_json([p.get("attribute"),p.get("new_value")])})
    summaries = []
    for holder, modules in by_id.items():
        omitted = {}
        for module, items in modules.items():
            seen, selected = set(), []
            for claim in reversed(items):
                # 保留不同性质、归属及状态。同文重复记录仅下沉为精查来源。
                key = canonical_json({k:v for k,v in claim.items() if k not in {"source","chapter"}})
                if key not in seen:
                    seen.add(key)
                    selected.append(claim)
            limit = 8 if module == MODULES[2] else len(selected) if module in {MODULES[5],MODULES[6],MODULES[7]} else 12
            if full:
                limit = len(selected)
            if len(selected) > limit:
                omitted[module] = len(selected)-limit
            modules[module] = selected[:limit][::-1]
        summaries.append({"holder":holder, "before":before, "modules":modules, "omitted":omitted})
    return {"status":"available" if summaries else "empty", "before":before, "items":summaries,
            "source_version":sha256_text(canonical_json([profiles,sources])),"scope":"作者层，仅有效章前来源；空栏不代表明确不知"}


def specialist_key(pid, before, holder, source):
    return sha256_text(canonical_json([VERSION, pid, "formal", before, holder, source]))


def specialist_input(conn, pid, before, holder):
    value = derive(conn, pid, before, full=True)
    if value["status"] == "refresh_required":
        raise validation(value["reason"])
    item = next((i for i in value["items"] if i["holder"] == holder), None)
    if not item:
        raise validation("角色不属于当前作品。")
    return item, specialist_key(pid, before, holder, value["source_version"])


def validate_analysis(raw, item):
    from ..util import require_text
    modules = raw.get("modules")
    if not isinstance(modules, dict) or set(modules) != set(MODULES):
        raise validation("角色总结须交付九模块。资料不足可留空。")
    known = {claim["source"] for claims in item["modules"].values() for claim in claims}
    clean = {}
    for module, entries in modules.items():
        if not isinstance(entries, list) or len(entries) > 12:
            raise validation("总结模块须为不超过十二项的数组。")
        clean[module] = []
        for entry in entries:
            refs = entry.get("refs") if isinstance(entry, dict) else None
            if not isinstance(refs, list) or not 1 <= len(refs) <= 12 or any(
                    not isinstance(ref, str) or ref not in known for ref in refs):
                raise validation("总结结论缺少当前角色及目标时点的有效来源。")
            clean[module].append({"text":require_text(entry.get("text"), "总结", max_length=320, allow_empty=False),
                                  "refs":list(dict.fromkeys(refs))})
    if not any(clean.values()):
        raise validation("空总结未发布，请说明有依据的角色定位。")
    return {"modules":clean, "unresolved":require_text(raw.get("unresolved",""),"待核对",max_length=600),
            "layer":"基于引证的作者层归纳，客观和认知状态以来源为准"}


def packet(conn, pid, before, *, save=False, exclude_chapters=()):
    if not exclude_chapters:
        cached = conn.execute("SELECT p.* FROM v3_progress_lookup l JOIN v3_character_progress p ON p.version=l.version "
            "WHERE l.project_id=? AND l.before_chapter=? AND l.contract=?", (pid,before,VERSION)).fetchone()
        if cached:
            return dict(store.loads(cached['content'],{}),version=cached['version'])
    value = derive(conn,pid,before,exclude_chapters)
    for item in value['items']:
        key = specialist_key(pid,before,item['holder'],value['source_version'])
        job = conn.execute("SELECT id,result FROM v2_steward_jobs WHERE project_id=? AND kind=? AND baseline=? "
                           "AND status='completed' AND mode!='demo' ORDER BY rowid DESC LIMIT 1",(pid,SPECIALIST,key)).fetchone()
        if job:
            item['analysis'] = store.loads(job['result'],{})['analysis']
            item['analysis_job'] = job['id']
        if item['omitted']:
            item['detail_lookup'] = {"tool":"memory.search","scope":"characters","holder":item['holder'],
                                     "note":"仍有未展开来源。按实际线索搜索或按稳定 ID 读取，签收结构化记录可按实体精查。"}
    digest = sha256_text(canonical_json([VERSION,pid,before,value]))
    if save:
        conn.execute("INSERT OR IGNORE INTO v3_character_progress VALUES(?,?,?,?)",
                     (digest,pid,before,store.dumps(value)))
        if not exclude_chapters:
            # Install after all schema families exist. Changes invalidate pointers in the writer's transaction.
            for table in ('projects','chapter_versions','chapters','v2_memory_baselines','v3_dialogue_bindings',
                    'v4_profile_links','v4_memory_records','v4_memory_dependencies','v4_extract_candidates'):
                field = 'id' if table=='projects' else 'project_id'
                for operation, owner in (('INSERT','NEW'),('UPDATE','NEW'),('DELETE','OLD')):
                    conn.execute(f"CREATE TRIGGER IF NOT EXISTS progress_{table}_{operation} AFTER {operation} ON {table} "
                        f"BEGIN DELETE FROM v3_progress_lookup WHERE project_id={owner}.{field}; END")
            conn.execute("INSERT OR REPLACE INTO v3_progress_lookup VALUES(?,?,?,?)",(pid,before,VERSION,digest))
    return dict(value, version=digest)

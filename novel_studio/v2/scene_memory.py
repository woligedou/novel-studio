"""T2a 作者侧场景仓储。所有写入口借用调用方事务；不发布记忆或开放人物权限。"""
import json

from .. import repo
from ..util import canonical_json, new_id, sha256_text, utc_now
from . import extract_v2, memory_v2 as memory
from .structured_memory import plan_holder


DDL = (
    """CREATE TABLE IF NOT EXISTS v4_profile_links (
        project_id TEXT NOT NULL REFERENCES projects(id), branch TEXT NOT NULL CHECK(branch='formal'),
        profile_id TEXT NOT NULL, entity_id TEXT NOT NULL UNIQUE, profile_fingerprint TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>0), PRIMARY KEY(project_id,profile_id),
        FOREIGN KEY(project_id,branch,entity_id) REFERENCES v4_memory_entities(project_id,branch,id))""",
    """CREATE TABLE IF NOT EXISTS v4_scene_cards (
        scene_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), branch TEXT NOT NULL CHECK(branch='formal'),
        chapter_id TEXT NOT NULL REFERENCES chapters(id), source_revision INTEGER NOT NULL, content_hash TEXT NOT NULL,
        scene_no INTEGER NOT NULL CHECK(scene_no>0), start INTEGER NOT NULL CHECK(start>=0), end INTEGER NOT NULL CHECK(end>start),
        location_id TEXT, story_time TEXT, story_order REAL, pov_id TEXT, boundary_basis TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0), status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','retired')),
        UNIQUE(project_id,branch,scene_id),
        FOREIGN KEY(project_id,branch,location_id) REFERENCES v4_memory_entities(project_id,branch,id),
        FOREIGN KEY(project_id,branch,pov_id) REFERENCES v4_memory_entities(project_id,branch,id))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_v4_scene_version ON v4_scene_cards
        (project_id,branch,chapter_id,source_revision,scene_no) WHERE status='active'""",
    """CREATE TABLE IF NOT EXISTS v4_scene_presence (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'), scene_id TEXT NOT NULL,
        entity_id TEXT, candidate_ref TEXT CHECK(length(trim(candidate_ref))>0),
        from_char INTEGER NOT NULL CHECK(from_char>=0), to_char INTEGER NOT NULL CHECK(to_char>from_char),
        mode TEXT NOT NULL CHECK(mode IN ('onsite','overheard','received','remote')),
        channels TEXT NOT NULL CHECK(json_valid(channels) AND json_type(channels)='array' AND json_array_length(channels)>0),
        anchor_start INTEGER NOT NULL CHECK(anchor_start>=from_char), anchor_end INTEGER NOT NULL CHECK(anchor_end>anchor_start AND anchor_end<=to_char),
        certainty TEXT NOT NULL CHECK(certainty IN ('confirmed','candidate')), decision_revision INTEGER NOT NULL CHECK(decision_revision>0),
        CHECK((entity_id IS NULL) != (candidate_ref IS NULL)), CHECK(candidate_ref IS NULL OR certainty='candidate'),
        FOREIGN KEY(project_id,branch,scene_id) REFERENCES v4_scene_cards(project_id,branch,scene_id),
        FOREIGN KEY(project_id,branch,entity_id) REFERENCES v4_memory_entities(project_id,branch,id))""",
    """CREATE INDEX IF NOT EXISTS idx_v4_presence_scene ON v4_scene_presence(scene_id,from_char,to_char)""",
    """CREATE INDEX IF NOT EXISTS idx_v4_presence_person ON v4_scene_presence(project_id,branch,entity_id,scene_id,from_char)""",
    """CREATE TABLE IF NOT EXISTS v4_plan_views (
        chapter_id TEXT NOT NULL REFERENCES chapters(id), plan_revision INTEGER NOT NULL CHECK(plan_revision>=0),
        scene_no INTEGER NOT NULL CHECK(scene_no>=0), project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
        holder_id TEXT NOT NULL, cast_ids TEXT NOT NULL CHECK(json_valid(cast_ids) AND json_type(cast_ids)='array'),
        PRIMARY KEY(chapter_id,plan_revision,scene_no),
        FOREIGN KEY(project_id,branch,holder_id) REFERENCES v4_memory_entities(project_id,branch,id))""",
)


def _transaction(conn):
    if not conn.in_transaction:
        raise RuntimeError('写入须使用调用方事务')


def migrate_schema18(conn):
    _transaction(conn)
    for statement in DDL:
        conn.execute(statement)
    from .perception import install
    install(conn)


def register_profiles(conn, project_id):
    _transaction(conn)
    project = conn.execute('SELECT characters FROM projects WHERE id=?', (project_id,)).fetchone()
    if project is None:
        raise ValueError('作品不存在')
    profiles = json.loads(project[0])
    ids = [memory._text(p['id'], 'profile_id') for p in profiles]
    if len(set(ids)) != len(ids):
        raise ValueError('资料 ID 重复')
    links = []
    for p in profiles:
        name = memory._text(p['name'], 'name')
        key = (project_id, p['id'])
        digest = sha256_text(canonical_json(p))
        row = conn.execute('SELECT * FROM v4_profile_links WHERE project_id=? AND profile_id=?', key).fetchone()
        if not row:
            # 资料绑定只是身份注册；不伪造正文来源或 S1 正式记录。
            eid = new_id('entity')
            conn.execute("INSERT INTO v4_memory_entities VALUES(?,?,'formal','person',?,?)", (eid, project_id, name, utc_now()))
            conn.execute("INSERT INTO v4_profile_links VALUES(?,'formal',?,?,?,1)", (*key, eid, digest))
        elif row['profile_fingerprint'] != digest:
            conn.execute('UPDATE v4_profile_links SET profile_fingerprint=?,revision=revision+1 WHERE project_id=? AND profile_id=?',
                         (digest, *key))
        eid = row['entity_id'] if row else eid
        initial = conn.execute('SELECT formal_name FROM v4_memory_entities WHERE id=?',(eid,)).fetchone()[0]
        # 资料初始名以 0 表示非章节来源；后加的称谓不可倒灌到已经签收的历史。
        for alias in dict.fromkeys((initial, name)):
            if not conn.execute('SELECT 1 FROM v4_memory_aliases WHERE entity_id=? AND alias=?',(eid,alias)).fetchone():
                start = 0 if alias == initial else conn.execute('SELECT coalesce(max(number),0)+1 FROM chapters WHERE project_id=? AND committed_revision IS NOT NULL',(project_id,)).fetchone()[0]
                memory.add_alias(conn,project_id,eid,alias,start)
        links.append(dict(conn.execute('SELECT * FROM v4_profile_links WHERE project_id=? AND profile_id=?', key).fetchone()))
    return links


def _source(conn, pid, cid):
    chapter = conn.execute('SELECT number FROM chapters WHERE project_id=? AND id=?', (pid, cid)).fetchone()
    if chapter:
        # 先核对有效签收前缀，再只加载目标快照；草稿和存档 ID 不能绕开复核。
        eligible, _ = repo.committed_sources(conn, pid, chapter[0]+1, metadata_only=True)
        if eligible and eligible[-1]['chapter_id'] == cid:
            revision = eligible[-1]['committed_revision']
            v = repo.get_version_row(conn, cid, revision)
            if v and v['project_id'] == pid and v['content'].strip():
                return revision, sha256_text(v['content']), v['content']
    return None


def _cards(conn, pid, cid, source):
    if not source:
        return []
    return [dict(r) for r in conn.execute("""SELECT * FROM v4_scene_cards WHERE project_id=? AND branch='formal'
        AND chapter_id=? AND source_revision=? AND content_hash=? AND status='active' ORDER BY scene_no""",
        (pid, cid, *source[:2]))]


def read_scene_cards(conn, project_id, chapter_id):
    return _cards(conn, project_id, chapter_id, _source(conn, project_id, chapter_id))


def build_scene_cards(conn, project_id, chapter_id):
    _transaction(conn)
    source = _source(conn, project_id, chapter_id)
    if not source:
        raise ValueError('无有效签收正文')
    if cards := _cards(conn, project_id, chapter_id, source):
        return cards
    revision, digest, text = source
    ranges = extract_v2.scene_ranges(text)
    explicit = len(ranges)>1 or bool(extract_v2.explicit_scene_starts(text))
    for r in ranges:
        conn.execute("""INSERT INTO v4_scene_cards(scene_id,project_id,branch,chapter_id,source_revision,
            content_hash,scene_no,start,end,boundary_basis) VALUES(?,?,'formal',?,?,?,?,?,?,?)""",
            (new_id('scene'), project_id, chapter_id, revision, digest, r['scene'], r['start'], r['end'],
             '显式场标' if explicit else '边界待核'))
    return _cards(conn, project_id, chapter_id, source)


def _scene_source(conn, pid, scene_id):
    card = conn.execute("SELECT * FROM v4_scene_cards WHERE scene_id=? AND project_id=? AND branch='formal' AND status='active'",
                        (scene_id, pid)).fetchone()
    if card:
        src = _source(conn, pid, card['chapter_id'])
        if src and src[:2] == (card['source_revision'], card['content_hash']):
            return card, src[2]
    return None, None


CHANNELS = {'onsite': {'visible','audible'}, 'overheard': {'audible'}, 'received': {'letter'}, 'remote': {'remote'}}


def write_presence(conn, project_id, scene_id, *, from_char, to_char, mode, channels, evidence,
                   entity_id=None, candidate_ref=None, certainty=None, decision_revision=1):
    _transaction(conn)
    card, text = _scene_source(conn, project_id, scene_id)
    if not card or not card['start'] <= memory._number(from_char,'from_char') < memory._number(to_char,'to_char') <= card['end']:
        raise ValueError('场景无效或区间越界')
    anchor, error = extract_v2.locate(text, evidence, from_char, to_char)
    if error:
        raise ValueError('无有效证据锚点: ' + error)
    if (entity_id is None) == (candidate_ref is None):
        raise ValueError('须选实体或候选之一')
    if candidate_ref is not None:
        memory._text(candidate_ref, 'candidate_ref')
    else:
        memory._entity(conn, project_id, 'formal', entity_id, 'person')
    if (mode not in CHANNELS or not isinstance(channels, list) or not channels
            or any(not isinstance(ch,str) or ch not in CHANNELS[mode] for ch in channels)):
        raise ValueError('感知渠道与在场方式不符')
    if certainty is None:
        certainty = 'candidate' if candidate_ref is not None else 'confirmed'
    if certainty not in ('candidate','confirmed') or (candidate_ref is not None and certainty != 'candidate'):
        raise ValueError('未解析身份只能存为候选')
    if not memory._number(decision_revision, 'decision_revision'):
        raise ValueError('决定修订号须为正整数')
    rid = new_id('presence')
    conn.execute("INSERT INTO v4_scene_presence VALUES(?,?,'formal',?,?,?,?,?,?,?,?,?,?,?)",
                 (rid, project_id, scene_id, entity_id, candidate_ref, from_char, to_char, mode,
                  canonical_json(sorted(set(channels))), anchor, anchor+len(evidence), certainty, decision_revision))
    return rid


def read_presence(conn, project_id, scene_id):
    card, text = _scene_source(conn, project_id, scene_id)
    if not card:
        return []
    rows = [dict(r) | {'channels': json.loads(r['channels'])} for r in conn.execute(
        'SELECT * FROM v4_scene_presence WHERE scene_id=? ORDER BY from_char,to_char,id', (scene_id,))]
    # 决定只遮盖本场对应候选，底层锚点保留，撤销即可重现。
    resolved={r[0] for r in conn.execute('''SELECT i.item_id FROM v4_change_items i JOIN v4_card_decisions d ON d.group_id=i.group_id
        WHERE i.chapter_id=? AND i.source_revision=? AND json_extract(i.detail,'$.scene_id')=? AND json_extract(i.detail,'$.action')='identity'
        AND d.rowid=(SELECT max(x.rowid) FROM v4_card_decisions x WHERE x.group_id=d.group_id) AND d.action IN ('present','absent')''',
        (card['chapter_id'],card['source_revision'],scene_id))}
    rows=[r for r in rows if r['id'] not in resolved]
    from .presence_rules import inferred
    # 旧宿主曾把进入到离开作为单一 confirmed；未重建前只承认其持久化锚点。
    for r in rows:
        if r['id'].startswith('host_'): r['from_char'],r['to_char']=r['anchor_start'],r['anchor_end']
    return sorted(rows+inferred(conn,card,text,rows),key=lambda r:(r['from_char'],r['to_char'],r['id']))


def _people(conn, pid, holder, cast):
    if not isinstance(cast, list) or any(not isinstance(e,str) for e in cast) or len(cast)!=len(set(cast)):
        raise ValueError('出场 ID 非法或重复')
    for eid in [holder, *cast]:
        memory._entity(conn, pid, 'formal', eid, 'person')


def _plan(conn, pid, cid, revision, scene_no):
    memory._number(scene_no, 'scene_no')
    memory._number(revision, 'plan_revision')
    return conn.execute('SELECT plan FROM chapters WHERE project_id=? AND id=? AND revision=?', (pid,cid,revision)).fetchone()


def _plan_floor(conn, cid, revision):
    row = conn.execute('SELECT first_revision FROM v4_plan_epochs WHERE chapter_id=?',(cid,)).fetchone()
    return row[0] if row else revision


def write_plan_view(conn, project_id, chapter_id, plan_revision, scene_no, holder_id, cast_ids):
    _transaction(conn)
    key = (chapter_id, plan_revision, scene_no)
    if not _plan(conn, project_id, *key):
        return {'status':'conflict','reason':'plan_revision'}
    try:
        _people(conn, project_id, holder_id, cast_ids)
    except ValueError as e:
        return {'status':'conflict','reason':str(e)}
    # 同一版同一层只能写一个决定；不同值不覆盖，交由作者重新保存计划。
    existing = conn.execute('SELECT holder_id,cast_ids FROM v4_plan_views WHERE chapter_id=? AND plan_revision BETWEEN ? AND ? AND scene_no=?',
                            (chapter_id,_plan_floor(conn,chapter_id,plan_revision),plan_revision,scene_no)).fetchone()
    values = (holder_id, canonical_json(cast_ids))
    if existing and tuple(existing) != values:
        return {'status':'conflict','reason':'same_layer'}
    if not existing:
        conn.execute("INSERT INTO v4_plan_views VALUES(?,?,?,?,'formal',?,?)", (*key,project_id,*values))
    return {'status':'ok'}


def resolve_plan_view(conn, project_id, chapter_id, plan_revision, scene_no):
    memory._number(scene_no,'scene_no')
    memory._number(plan_revision,'plan_revision')
    plan = conn.execute('SELECT plan,revision FROM chapters WHERE project_id=? AND id=?',(project_id,chapter_id)).fetchone()
    floor = _plan_floor(conn,chapter_id,plan['revision']) if plan else 0
    if not plan or not floor <= plan_revision <= plan['revision']:
        return {'status':'conflict','reason':'plan_revision'}
    row = conn.execute("""SELECT * FROM v4_plan_views WHERE project_id=? AND branch='formal' AND chapter_id=?
        AND plan_revision BETWEEN ? AND ? AND scene_no IN (0,?) ORDER BY scene_no DESC,plan_revision DESC LIMIT 1""",
        (project_id,chapter_id,floor,plan['revision'],scene_no)).fetchone()
    if row:
        source = 'scene' if row['scene_no'] else 'chapter'
        holder, cast = row['holder_id'], json.loads(row['cast_ids'])
    else:
        if conn.execute('SELECT 1 FROM v4_plan_views WHERE chapter_id=? AND plan_revision<? AND scene_no IN (0,?) LIMIT 1',
                        (chapter_id,floor,scene_no)).fetchone():
            return {'status':'conflict','reason':'lost_binding'}
        holder, cast, source = plan_holder(plan[0]), [], 'legacy'
        if conn.execute('SELECT 1 FROM v4_plan_epochs WHERE chapter_id=? AND lost_legacy=1',(chapter_id,)).fetchone():
            return {'status':'conflict','reason':'lost_binding'}
        if holder is None:
            return {'status':'author','source':'undeclared','holder_id':None,'cast_ids':[]}
        if not holder:
            return {'status':'conflict','reason':'empty_or_duplicate_declaration'}
    try:
        _people(conn, project_id, holder, cast)
    except ValueError as e:
        return {'status':'conflict','reason':str(e)}
    return {'status':'bound','source':source,'holder_id':holder,'cast_ids':cast}

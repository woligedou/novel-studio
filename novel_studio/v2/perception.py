"""T2b-1 宿主证据仓储。只派生作者侧输入，不把发声直接广播给同场人物。"""
import json
import re

from ..util import canonical_json, sha256_text
from . import attribution, protection, scene_memory as scenes


DDL = (
    '''CREATE TABLE IF NOT EXISTS v4_plan_epochs(chapter_id TEXT PRIMARY KEY REFERENCES chapters(id) ON DELETE CASCADE,
        first_revision INTEGER NOT NULL CHECK(first_revision>=0), lost_legacy INTEGER NOT NULL DEFAULT 0)''',
    '''CREATE TRIGGER IF NOT EXISTS v4_plan_text_epoch AFTER UPDATE OF revision,plan ON chapters
        WHEN (NEW.revision != OLD.revision OR NEW.plan IS NOT OLD.plan) AND
        (EXISTS(SELECT 1 FROM v4_plan_views WHERE chapter_id=NEW.id) OR
         ((NEW.revision != OLD.revision) AND (instr(char(10)||OLD.plan,char(10)||'记忆视角ID：') OR instr(char(10)||OLD.plan,char(10)||'记忆视角ID:'))))
        BEGIN INSERT INTO v4_plan_epochs VALUES(NEW.id,CASE WHEN NEW.plan IS OLD.plan THEN OLD.revision
            WHEN NEW.revision=OLD.revision THEN OLD.revision+1 ELSE NEW.revision END,
            NEW.plan IS NOT OLD.plan AND (instr(char(10)||OLD.plan,char(10)||'记忆视角ID：') OR instr(char(10)||OLD.plan,char(10)||'记忆视角ID:')))
        ON CONFLICT(chapter_id) DO UPDATE SET first_revision=excluded.first_revision,lost_legacy=max(lost_legacy,excluded.lost_legacy)
        WHERE NEW.plan IS NOT OLD.plan; END''',
    '''CREATE TABLE IF NOT EXISTS v4_perception_spans (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'), scene_id TEXT NOT NULL,
        start INTEGER NOT NULL CHECK(start>=0), end INTEGER NOT NULL CHECK(end>start),
        class TEXT NOT NULL CHECK(class IN ('external','speech','directed','thought','omniscient','pending')),
        audience TEXT NOT NULL CHECK(json_valid(audience) AND json_type(audience)='array'), basis TEXT NOT NULL,
        source_fingerprint TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
        FOREIGN KEY(project_id,branch,scene_id) REFERENCES v4_scene_cards(project_id,branch,scene_id), UNIQUE(scene_id,start))''',
    '''CREATE TRIGGER IF NOT EXISTS v4_span_bounds BEFORE INSERT ON v4_perception_spans WHEN
        NOT EXISTS(SELECT 1 FROM v4_scene_cards WHERE scene_id=NEW.scene_id AND start<=NEW.start AND end>=NEW.end)
        OR EXISTS(SELECT 1 FROM v4_perception_spans WHERE scene_id=NEW.scene_id AND start<NEW.end AND end>NEW.start)
        BEGIN SELECT RAISE(ABORT,'span outside scene or overlapping'); END''',
    '''CREATE TRIGGER IF NOT EXISTS v4_span_immutable BEFORE UPDATE ON v4_perception_spans
        BEGIN SELECT RAISE(ABORT,'replace derived spans atomically'); END''',
)


def install(conn):
    scenes._transaction(conn)
    from . import presence_rules, propositions, extract_grants, extract_schedule, change_card
    for statement in (*DDL,*presence_rules.DDL,*propositions.DDL,*extract_grants.DDL,*extract_schedule.DDL,*change_card.DDL):
        conn.execute(statement)


def source_regions(conn,pid,cid,revision,text):
    version=dict(chapter_id=cid,revision=revision,content=text)
    value=attribution.binding(conn,pid,version)
    characters=json.loads(conn.execute('SELECT characters FROM projects WHERE id=?',(pid,)).fetchone()[0])
    return protection.regions(text,attribution.memory_records(text,value,characters))


def person_aliases(conn,pid,number):
    result={}
    for name,eid in conn.execute("""SELECT DISTINCT a.alias,a.entity_id FROM v4_memory_aliases a
        JOIN v4_memory_entities e ON e.id=a.entity_id AND e.entity_type='person' WHERE a.project_id=? AND a.branch='formal'
        AND a.start_chapter<=? AND (a.end_chapter IS NULL OR a.end_chapter>=?)""",(pid,number,number)):
        result.setdefault(name,[]).append(eid)
    return result


def _collective(name):
    return name in ('众人','他们','她们','他','她','大家','全体') or name.startswith('众') or name.endswith('们')


def _speaker(r,aliases,profiles):
    if _collective(r['subject']): return None
    if r['speaker_id']:
        return profiles.get(r['speaker_id'])
    name=re.sub(r'(?:在电话里|在电话中|通过电话)$','',r['subject'])
    ids=aliases.get(name,[])
    return ids[0] if len(ids)==1 else None


def _fragments(card,regions):
    cursor=card['start']
    for r in regions:
        a,b=max(cursor,r['start']),min(card['end'],r['end'])
        if a>=b: continue
        if cursor<a: yield cursor,a,None
        yield a,b,r
        cursor=b
    if cursor<card['end']: yield cursor,card['end'],None


def _actions(text,a,b,aliases):
    # 要求独立子句以完整主语起始。回忆、否定、假设、嵌套转述不做正向出场。
    for m in re.finditer(r'(?:^|(?<=[。！？!?；;\n]))[ \t]*(?P<body>[^。！？!?；;\n]+)',text[a:b]):
        pos=a+m.start('body'); body=m['body']
        if pos and text[pos-1] not in '。！？!?；;\n \t”’」』\"\'': continue
        from .presence_rules import TURN
        turn=re.match(TURN+r'[，,]\s*',body)
        if turn: pos+=turn.end(); body=body[turn.end():]
        # 同一主语的紧接离场动作也要关闭区间，否则会跨过“落座，随后转身离开”。
        compound=re.match(r'([^，,]+)[，,](?:随后|接着|然后)?(?:转身)?(?:离开|走出|出门)[^，,。！？]{0,20}',body)
        body=compound[1] if compound else re.split('[，,]',body)[0]
        if protection.NEGATIVE.search(body) or re.search('电话|隔门|读信|耳机|远端|屏幕',body): continue
        act=re.fullmatch(fr'(?P<name>[\w·]{{1,60}}?)(?P<verb>{protection.ACTION}|把(?=.{{1,20}}(?:扔|放|交|推))|冷笑|看着|转身离开|回到)(?P<object>[^，,：:；;]{{0,40}})',body)
        if not act: continue
        name=act['name']; ids=aliases.get(name,[])
        eid=ids[0] if len(ids)==1 and not _collective(name) else None
        yield pos,pos+(compound.end() if compound else len(body)),eid,name,'离开' if compound else act['verb']


def _receivers(text,a,b,aliases):
    # 只定位接收端的明示动作；不把整封信、门另一边或通话另一端写为接收者的现场。
    for m in re.finditer(r'(?:^|(?<=[。！？!?；;\n]))[ \t]*(?P<name>[\w·]{1,60}?)(?P<verb>隔门听见|隔门听到|读了信|拆信阅读|接起电话)',text[a:b]):
        start=a+m.start('name'); end=a+m.end(); name=m['name']; verb=m['verb']
        if start and text[start-1] not in '。！？!?；;\n \t”’」』': continue
        if protection.NEGATIVE.search(name): continue
        ids=aliases.get(name,[])
        eid=ids[0] if len(ids)==1 and not _collective(name) else None
        mode,channel=('overheard','audible') if verb.startswith('隔门') else ('remote','remote') if verb=='接起电话' else ('received','letter')
        yield start,end,eid,name,start,end,mode,channel


def rebuild(conn,project_id,chapter_id):
    """显式重建；仅替换本宿主管理的区间，保留手工在场与旧签收历史。"""
    scenes._transaction(conn)
    cards=scenes.build_scene_cards(conn,project_id,chapter_id)
    rev,digest,text=scenes._source(conn,project_id,chapter_id)
    number=conn.execute('SELECT number FROM chapters WHERE id=?',(chapter_id,)).fetchone()[0]
    aliases=person_aliases(conn,project_id,number)
    profiles=dict(conn.execute('SELECT profile_id,entity_id FROM v4_profile_links WHERE project_id=?',(project_id,)))
    regions=source_regions(conn,project_id,chapter_id,rev,text)
    for card in cards:
        sid=card['scene_id']; appearances=[]; spans=[]
        for a,b,r in _fragments(card,regions):
            kind='pending'; audience=[]; basis='unclassified'
            if r:
                who=_speaker(r,aliases,profiles); basis=r['basis']+':'+r['kind']
                # 主语+伴随动作+说，或闭引号后的明确署名；不得覆盖人工侧车及嵌套疑区。
                r=dict(r)
                if not who and r['basis']=='stack' and r['kind']=='speech':
                    suffix=re.match(r'([\w·]+?)(?:说道|说|问道|答道)[。！？]',text[b:card['end']]) if not r['subject'] else None
                    lead=re.fullmatch(r'([\w·]+?)(?:冷笑一声|点头|摇头)[，,]?',r['subject'])
                    if suffix or lead:
                        r['subject']=(suffix or lead)[1]; who=_speaker(r,aliases,profiles); r['uncertain']=not who
                if not r['uncertain'] and who:
                    if r['kind']=='speech':
                        kind='speech'; audience=['scene:audible'] if r['public'] else [who]
                    elif r['kind']=='thought': kind='thought'; audience=[who]
                    elif r['kind']=='letter': kind='directed'  # 写信人不是已定位的收信人。
                if r['kind']=='speech' and (who or r['subject']) and not r['uncertain']:
                    prefix=re.split('[。！？!?\n]',text[card['start']:a])[-1]
                    if not protection.NEGATIVE.search(prefix):
                        if re.search(r'(?:在电话里|在电话中|通过电话)(?:说|说道|回答|问)[：:,，]?\s*$',prefix):
                            appearances.append((a,b,who,r['subject'] or r['speaker_id'],a,b,'remote','remote'))
                        elif not re.search('电话|耳机|远端|隔门|广播|录音|屏幕',prefix):
                            appearances.append((a,b,who,r['subject'] or r['speaker_id'],a,b,'onsite','audible'))
            else:
                appearances.extend(_receivers(text,a,b,aliases))
                for x,y,eid,name,verb in _actions(text,a,b,aliases):
                    anchor=text[x:y]
                    if text.find(anchor)==x and text.find(anchor,x+1)<0:
                        appearances.append((x,y,eid,name,x,y,'onsite','visible'))
            spans.append((a,b,kind,audience,basis))
        wanted={}
        for a,b,kind,audience,basis in spans:
            stamp=sha256_text(canonical_json([sid,rev,digest,a,b,kind,audience,basis]))
            wanted['span_'+stamp]=(a,b,kind,canonical_json(audience),basis,stamp)
        old={r[0] for r in conn.execute('SELECT id FROM v4_perception_spans WHERE scene_id=?',(sid,))}
        for key in old-wanted.keys(): conn.execute('DELETE FROM v4_perception_spans WHERE id=?',(key,))
        for key in wanted.keys()-old:
            conn.execute("INSERT INTO v4_perception_spans VALUES(?,?,'formal',?,?,?,?,?,?,?,1)",(key,project_id,sid,*wanted[key]))
        # 生成区间也必须经唯一锚点校验；重跑只删除本宿主生成的旧项，不碰手工项。
        current={r[0] for r in conn.execute("SELECT id FROM v4_scene_presence WHERE scene_id=? AND id GLOB 'host_*'",(sid,))}
        kept=set()
        for a,b,eid,name,x,y,mode,channel in appearances:
            key='host_'+sha256_text(canonical_json([sid,a,b,eid,name,x,y,mode,channel]))
            if key in kept: continue
            if key not in current:
                if text.find(text[x:y])!=x or text.find(text[x:y],x+1)>=0: continue
                rid=scenes.write_presence(conn,project_id,sid,from_char=a,to_char=b,entity_id=eid,candidate_ref=None if eid else name,
                                          mode=mode,channels=[channel],evidence=text[x:y])
                conn.execute('UPDATE v4_scene_presence SET id=? WHERE id=?',(key,rid))
            kept.add(key)
        for key in current-kept: conn.execute('DELETE FROM v4_scene_presence WHERE id=?',(key,))
    return cards


def read_spans(conn,project_id,scene_id):
    card,_=scenes._scene_source(conn,project_id,scene_id)
    if not card: return []
    return [dict(r)|{'audience':json.loads(r['audience'])} for r in conn.execute(
        'SELECT * FROM v4_perception_spans WHERE project_id=? AND scene_id=? ORDER BY start',(project_id,scene_id))]

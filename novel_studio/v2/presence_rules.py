"""双锚点在场推定；只有局部证据和作者决定是持久输入。"""
import re
from itertools import groupby

from ..util import new_id
from . import scene_memory as scenes

DDL = ('''CREATE TABLE IF NOT EXISTS v4_presence_decisions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, branch TEXT NOT NULL CHECK(branch='formal'),
    scene_id TEXT NOT NULL, entity_id TEXT NOT NULL, start INTEGER NOT NULL CHECK(start>=0),
    end INTEGER NOT NULL CHECK(end>start), kind TEXT NOT NULL CHECK(kind IN ('left','absent')),
    FOREIGN KEY(project_id,branch,scene_id) REFERENCES v4_scene_cards(project_id,branch,scene_id),
    FOREIGN KEY(project_id,branch,entity_id) REFERENCES v4_memory_entities(project_id,branch,id))''',
    'CREATE INDEX IF NOT EXISTS idx_v4_presence_decision ON v4_presence_decisions(scene_id,entity_id,start)')

TURN = r'(?:次日|翌日|[一二两三四五六七八九十百数几\d]+(?:天|日|年|月)后|与此同时|另一边|回到[^，,。！？\n]{1,16}(?=[，,。]))'
LEAVE = re.compile(r'(?:走出|离开|出门)')


def transitions(card,text):
    if card['boundary_basis']!='边界待核': return []
    return [dict(start=m.start(1),end=m.end(1),cue=m[1]) for m in re.finditer(r'^[ \t　]*('+TURN+')',text,re.M)
            if card['start']<=m.start(1)<card['end']]


def read_transitions(conn,pid,sid):
    card,text=scenes._scene_source(conn,pid,sid)
    if not card: return []
    rows={r['start']:r for r in transitions(card,text)}
    # 确认的是本签收版切点；即使以后候选词表变动，显式决定也不丢失。
    for row in conn.execute('''SELECT i.detail,d.action FROM v4_change_items i JOIN v4_card_decisions d ON d.group_id=i.group_id
            WHERE i.project_id=? AND i.chapter_id=? AND i.source_revision=? AND json_extract(i.detail,'$.scene_id')=?
            AND json_extract(i.detail,'$.action')='cut' AND d.rowid=(SELECT max(x.rowid) FROM v4_card_decisions x WHERE x.group_id=d.group_id)''',
            (pid,card['chapter_id'],card['source_revision'],sid)):
        if row[1]=='cut':
            s=scenes.json.loads(row[0])['source']; rows[s['start']]=dict(start=s['start'],end=s['end'],cue=s['quote'],confirmed=True)
    return [rows[k] for k in sorted(rows)]


def decide(conn,pid,sid,eid,start,end,kind):
    scenes._transaction(conn)
    card,_=scenes._scene_source(conn,pid,sid)
    if not card or not card['start']<=start<end<=card['end'] or kind not in ('left','absent'):
        raise ValueError('无效手工在场决定')
    scenes.memory._entity(conn,pid,'formal',eid,'person')
    rid=new_id('presence_decision')
    conn.execute("INSERT INTO v4_presence_decisions VALUES(?,?,'formal',?,?,?,?,?)",(rid,pid,sid,eid,start,end,kind))
    return rid


def inferred(conn,card,text,rows):
    cuts=[x['start'] for x in read_transitions(conn,card['project_id'],card['scene_id'])]
    blocks={}
    for eid,a,b in conn.execute('SELECT entity_id,start,end FROM v4_presence_decisions WHERE scene_id=?',(card['scene_id'],)):
        blocks.setdefault(eid,[]).append((a,b))
    for row in rows:
        if row['certainty']=='confirmed' and row['mode']!='onsite':
            blocks.setdefault(row['entity_id'],[]).append((row['from_char'],row['to_char']))
    result=[]; exits={}
    if LEAVE.search(text,card['start'],card['end']):
        from . import perception
        pid=card['project_id']; cid=card['chapter_id']
        number=conn.execute('SELECT number FROM chapters WHERE id=?',(cid,)).fetchone()[0]
        aliases=perception.person_aliases(conn,pid,number)
        regions=perception.source_regions(conn,pid,cid,card['source_revision'],text)
        # 重复的“甲离开”不能作唯一授权锚点，但每次出现仍应截断推定。
        for a,b,r in perception._fragments(card,regions):
            if r: continue
            for _,end,eid,_,verb in perception._actions(text,a,b,aliases):
                if eid and LEAVE.search(verb): exits.setdefault(eid,[]).append(end)
    # 人工明确划出的离散区间不是宿主出场锚点，不能擅自填上作者留下的空档。
    reviewed={effect[1] for r in conn.execute("SELECT after_json FROM v4_card_decisions WHERE chapter_id=? AND source_revision=? AND action='present'",(card['chapter_id'],card['source_revision']))
              for effect in scenes.json.loads(r[0])['effects'] if effect[0]=='present'}
    for eid,items in groupby(sorted((r for r in rows if r['entity_id'] and r['certainty']=='confirmed' and (r['id'].startswith('host_') or r['id'] in reviewed)),
                                     key=lambda r:(r['entity_id'],r['anchor_start'])),key=lambda r:r['entity_id']):
        group=[]
        def finish():
            if len(group)>1:
                first,last=group[0],group[-1]
                result.append(dict(first,id='inferred:'+first['id']+':'+last['id'],certainty='inferred',
                    from_char=first['anchor_start'],to_char=last['anchor_end'],channels=['audible','visible'],
                    last_anchor_start=last['anchor_start'],last_anchor_end=last['anchor_end']))
            group.clear()
        for r in items:
            a,b=r['anchor_start'],r['anchor_end']; lo=group[-1]['anchor_start'] if group else a
            if any(lo<x<=a for x in cuts) or any(lo<x<=a for x in exits.get(eid,())) or any(lo<y and x<b for x,y in blocks.get(eid,())): finish()
            if r['mode']!='onsite' or any(a<y and x<b for x,y in blocks.get(eid,())):
                finish(); continue
            group.append(r)
        finish()
    return result

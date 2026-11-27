"""作者侧命题与按披露时点追加的判据。台账开关不参与权限判断。"""
import json
import re

from ..util import canonical_json, new_id
from . import protection, scene_memory as scenes

KEY_FIELDS={'matter','subject','predicate','object','time'}
FIELDS={'proposition_id','proposition','proposition_key','polarity','truth','truth_at','truth_evidence_ids',
        'is_lie','deception_evidence_ids','deception_target_id'}
DDL=('''CREATE TABLE IF NOT EXISTS v4_propositions(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    branch TEXT NOT NULL CHECK(branch='formal'), key TEXT NOT NULL CHECK(json_valid(key)), polarity INTEGER NOT NULL CHECK(polarity IN (-1,1)),
    tracked INTEGER NOT NULL DEFAULT 0 CHECK(tracked IN (0,1)), revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
    UNIQUE(project_id,branch,key,polarity))''',
    '''CREATE TABLE IF NOT EXISTS v4_truth_history(utterance_id TEXT NOT NULL REFERENCES v4_memory_records(id),
    chapter INTEGER NOT NULL, offset INTEGER NOT NULL, truth TEXT NOT NULL CHECK(truth IN ('true','false')),
    evidence_ids TEXT NOT NULL CHECK(json_valid(evidence_ids)), deception_ids TEXT NOT NULL CHECK(json_valid(deception_ids)),
    PRIMARY KEY(utterance_id,chapter,offset))''')


def get(conn,pid,prop_id):
    r=conn.execute("SELECT * FROM v4_propositions WHERE project_id=? AND branch='formal' AND id=?",(pid,prop_id)).fetchone()
    return dict(r) if r else None


def register(conn,pid,key=None,*,local_id=None,polarity=1):
    scenes._transaction(conn)
    if type(polarity) is not int or polarity not in (-1,1): raise ValueError('命题极性无效')
    if key is None: key={'local':scenes.memory._text(local_id,'local_id')}
    elif (not isinstance(key,dict) or set(key)!=KEY_FIELDS or not all(isinstance(x,str) for x in key.values())
          or not all(key[k].strip() for k in ('matter','subject','predicate'))): raise ValueError('命题结构键无效')
    encoded=canonical_json(key)
    conn.execute("INSERT INTO v4_propositions(id,project_id,branch,key,polarity) VALUES(?,?,'formal',?,?) ON CONFLICT(project_id,branch,key,polarity) DO NOTHING",
                 (new_id('prop'),pid,encoded,polarity))
    return conn.execute('SELECT id FROM v4_propositions WHERE project_id=? AND key=? AND polarity=?',(pid,encoded,polarity)).fetchone()[0]


def track(conn,pid,prop_id,tracked,revision):
    scenes._transaction(conn)
    if type(tracked) is not bool: raise ValueError('tracked 必须为布尔值')
    if not conn.execute('UPDATE v4_propositions SET tracked=?,revision=revision+(tracked!=?) WHERE id=? AND project_id=? AND revision=?',
                        (tracked,tracked,prop_id,pid,revision)).rowcount: raise ValueError('命题不存在或修订冲突')
    return get(conn,pid,prop_id)


def bind(conn,pid,p,local):
    if p.get('proposition_id'):
        row=get(conn,pid,p['proposition_id'])
        if not row or ('proposition_key' in p and json.loads(row['key'])!=p['proposition_key']) or row['polarity']!=p.get('polarity',row['polarity']):
            raise ValueError('命题引用冲突或跨作品')
        return row['id']
    return register(conn,pid,p.get('proposition_key'),local_id=local,polarity=p.get('polarity',1))


def _unknown(at):
    return dict(truth='unknown',truth_at=list(at),truth_evidence_ids=[],is_lie=False,deception_evidence_ids=[])


def _judge(conn,pid,p,cid,start,end,at,evidence,intent,utterance_id=None):
    unknown=_unknown(at)
    if not evidence or not isinstance(evidence,list) or not all(isinstance(i,str) for i in evidence): return unknown
    target=get(conn,pid,p.get('proposition_id'))
    if not target: return unknown
    from . import perception, structured_memory
    # 复用冻结的依赖闭包验证，但不从旧投影取已被剔除的命题字段。
    valid=structured_memory.View(conn,pid,(at[0]+1,0)).rows
    answers=set(); latest=(0,0)
    def event(rid,*,for_intent=False):
        r=valid.get(rid)
        if not r or r['kind']!='event' or (r['narrative_chapter'],r['char_end'])>tuple(at): return None
        if r['source_chapter_id']==cid and r['char_start']<end and start<r['char_end']: return None
        raw=json.loads(conn.execute('SELECT payload FROM v4_memory_records WHERE id=?',(rid,)).fetchone()[0])
        source=scenes._source(conn,pid,r['source_chapter_id'])
        if not source or source[2].count(r['evidence'])!=1: return None
        regions=perception.source_regions(conn,pid,r['source_chapter_id'],source[0],source[2])
        if protection.guard('event',raw,source[2],r['char_start'],r['char_end'],regions)['assertion']!='established': return None
        prop=get(conn,pid,raw.get('proposition_id'))
        if for_intent:
            if not utterance_id or raw.get('deception_target_id')!=utterance_id: return None
        elif not prop or prop['key']!=target['key'] or re.fullmatch(r'[\w·]{0,40}(?:说|说道|喊道|回答|问道)[：:，,。！!？?]*',r['evidence']):
            # 独立的“某人说”只证实发声，不能用邻接但不重叠的署名证实其内容。
            return None
        return r,raw,prop
    for rid in evidence:
        hit=event(rid)
        if not hit: return unknown
        r,_,prop=hit; answers.add(prop['polarity']==target['polarity']); latest=max(latest,(r['narrative_chapter'],r['char_end']))
    if len(answers)!=1: return unknown
    truth='true' if answers.pop() else 'false'; verified=[]
    # 意图必须是说话者自己的独立叙述依据，不能复用反证本身或模型自报的标签。
    if truth=='false' and isinstance(intent,list):
        for rid in intent:
            if not isinstance(rid,str) or rid in evidence: continue
            hit=event(rid,for_intent=True)
            if not hit: continue
            r,raw,_=hit
            names=perception.person_aliases(conn,pid,r['narrative_chapter'])
            if raw.get('participants')==[p['speaker']] and any(ids==[p['speaker']] and re.match(re.escape(name)+r'(?:故意欺骗|有意欺骗|蓄意说谎)',r['evidence']) for name,ids in names.items()):
                verified.append(rid); latest=max(latest,(r['narrative_chapter'],r['char_end']))
    return dict(truth=truth,truth_at=list(latest),truth_evidence_ids=sorted(set(evidence)),is_lie=bool(verified),deception_evidence_ids=sorted(set(verified)))


def publication(conn,pid,kind,p,src,item,local,*,utterance_id=None):
    if kind not in ('event','utterance') or (kind=='event' and not FIELDS.intersection(p)): return p
    p=dict(p,proposition_id=bind(conn,pid,p,local))
    if kind=='utterance':
        at=[src['number'],item['end']]; p.setdefault('proposition',p['original_text'])
        decision=_judge(conn,pid,p,src['chapter_id'],item['start'],item['end'],at,p.get('truth_evidence_ids'),p.get('deception_evidence_ids'),utterance_id)
        p.update(decision,truth_at=at)
    return p


def native_speech(conn,pid,p,source,chapter,utterance_id=None):
    """原生仓储同样不信任调用方写入的判定、位置或意图。旧协议没有这些键则不改。"""
    at=[chapter,source['end']]; d=_unknown(at)
    if not get(conn,pid,p.get('proposition_id')): raise ValueError('言论须绑定本作品命题')
    if p.get('truth_evidence_ids'):
        current=scenes._source(conn,pid,source.get('chapter_id'))
        if current and current[:2]==(source.get('revision'),source['content_hash']) and current[2][source['start']:source['end']]==source['evidence']:
            d=_judge(conn,pid,p,source['chapter_id'],source['start'],source['end'],at,p['truth_evidence_ids'],p.get('deception_evidence_ids',[]),utterance_id)
    return dict(p,**(d|{'truth_at':at}))


def _speech(conn,pid,rid,at):
    from .structured_memory import View
    if not isinstance(at,(tuple,list)) or len(at)!=2 or any(type(v) is not int or v<0 for v in at): raise ValueError('披露位置须为章号和字符结尾')
    r=View(conn,pid,(at[0]+1,0)).rows.get(rid)
    if not r or r['kind']!='utterance' or (r['narrative_chapter'],r['char_end'])>tuple(at): return None,None
    return r,json.loads(conn.execute('SELECT payload FROM v4_memory_records WHERE id=?',(rid,)).fetchone()[0])


def append_truth(conn,pid,rid,at,evidence,*,deception_ids=()):
    scenes._transaction(conn)
    r,p=_speech(conn,pid,rid,at)
    if not r: raise ValueError('言论无效或未披露')
    d=_judge(conn,pid,p,r['source_chapter_id'],r['char_start'],r['char_end'],at,evidence,list(deception_ids),rid)
    if d['truth']=='unknown': return d
    moment=tuple(d['truth_at']); initial=(r['narrative_chapter'],r['char_end'])
    if moment<=initial: raise ValueError('追加判据必须在言论之后披露')
    values=(rid,*moment,d['truth'],canonical_json(d['truth_evidence_ids']),canonical_json(d['deception_evidence_ids']))
    row=conn.execute('SELECT * FROM v4_truth_history WHERE utterance_id=? AND chapter=? AND offset=?',values[:3]).fetchone()
    if row and tuple(row)!=values: raise ValueError('同一披露位置的判据冲突')
    if not row:
        if conn.execute('SELECT 1 FROM v4_truth_history WHERE utterance_id=? AND (chapter,offset)>(?,?)',(rid,*moment)).fetchone():
            raise ValueError('不可倒填既有判定之前的真值')
        conn.execute('INSERT INTO v4_truth_history VALUES(?,?,?,?,?,?)',values)
    return d


def read_truth(conn,pid,rid,at):
    r,p=_speech(conn,pid,rid,at)
    if not r: return _unknown(at)
    row=conn.execute('SELECT * FROM v4_truth_history WHERE utterance_id=? AND (chapter,offset)<=(?,?) ORDER BY chapter DESC,offset DESC LIMIT 1',(rid,*at)).fetchone()
    moment=[row['chapter'],row['offset']] if row else [r['narrative_chapter'],r['char_end']]
    d=_judge(conn,pid,p,r['source_chapter_id'],r['char_start'],r['char_end'],moment,
             json.loads(row['evidence_ids']) if row else p.get('truth_evidence_ids') if 'truth' in p else [],
             json.loads(row['deception_ids']) if row else p.get('deception_evidence_ids'),rid)
    return dict(d,truth_at=moment)

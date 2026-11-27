"""作者侧变化卡。只对宿主核验的键分组，卡片不进入人物读取路径。"""
import json

from ..errors import ApiError, validation
from ..util import canonical_json, sha256_text, new_id
from . import scene_memory as sm, presence_rules, propositions, activity

DDL=('''CREATE TABLE IF NOT EXISTS v4_change_items(project_id TEXT NOT NULL,chapter_id TEXT NOT NULL,source_revision INTEGER NOT NULL,
 group_id TEXT NOT NULL,item_id TEXT NOT NULL,detail TEXT NOT NULL CHECK(json_valid(detail)),PRIMARY KEY(group_id,item_id))''',
 'CREATE INDEX IF NOT EXISTS idx_change_scope ON v4_change_items(project_id,chapter_id,source_revision)',
 '''CREATE TABLE IF NOT EXISTS v4_card_decisions(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,chapter_id TEXT NOT NULL,source_revision INTEGER NOT NULL,
 group_id TEXT NOT NULL,action TEXT NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL,actor TEXT NOT NULL CHECK(actor='author'))''',
 'CREATE INDEX IF NOT EXISTS idx_card_decision_scope ON v4_card_decisions(project_id,chapter_id,source_revision,group_id)')
RANK={'presence':0,'conflict':0,'secret':1,'lie':1,'reversal':2,'thread':2}


def _put(c,pid,src,sid,kind,target,item,source,*,old=None,people=(),candidate=None,action=None):
    group=sha256_text(canonical_json([pid,src['chapter_id'],src['revision'],sid,kind,target]))
    detail=dict(kind=kind,scene_id=sid,target=target,item_id=item,candidate=candidate,source=source,before=old,people=list(people),action=action)
    c.execute('INSERT OR REPLACE INTO v4_change_items VALUES(?,?,?,?,?,?)',(pid,src['chapter_id'],src['revision'],group,item,canonical_json(detail)))


def _anchor(src,start,end):
    return dict(chapter_id=src['chapter_id'],revision=src['revision'],start=start,end=end,quote=src['text'][start:end])


def presence_items(c,pid,src):
    from .perception import person_aliases
    aliases=person_aliases(c,pid,src['number'])
    for card in src['cards']:
        sid=card['scene_id']
        for r in presence_rules.read_transitions(c,pid,sid):
            _put(c,pid,src,sid,'presence','transition',f"cut:{r['start']}",_anchor(src,r['start'],r['end']),action='cut')
        for r in sm.read_presence(c,pid,sid):
            if r['certainty']=='candidate':
                _put(c,pid,src,sid,'presence','identity:'+str(r['candidate_ref']),r['id'],_anchor(src,r['anchor_start'],r['anchor_end']),action='identity',people=aliases.get(r['candidate_ref'],[]))


def _prior(c,pid,src):
    from . import memory_v2
    rows=[]; sources={}
    for r in memory_v2.read_records(c,pid):
        if r['confirmation_status'] not in ('unconfirmed','confirmed') or r['invalidation_status']!='valid' or r['source_kind']!='chapter' or r['narrative_chapter']>src['number']: continue
        cid=r['source_chapter_id']
        if cid not in sources: sources[cid]=sm._source(c,pid,cid)
        s=sources[cid]
        if s and s[:2]==(r['source_revision'],r['content_hash']): rows.append(r)
    return sorted(rows,key=lambda r:(r['narrative_chapter'],r['char_start'],r['char_end']))


def _origin(r):
    return dict(id=r['id'],chapter_id=r['source_chapter_id'],revision=r['source_revision'],start=r['char_start'],end=r['char_end'],quote=r['evidence'])


def speech_id(candidate):
    # 同批意图事件可先引用尚待决定的言论标识；仅发言通过校验才会有正式记录。
    return 'mem2_speech_'+sha256_text(candidate)


def audible(c,pid,sid,start,end):
    from .perception import read_spans
    if not sid: return set()
    spans=[s for s in read_spans(c,pid,sid) if s['class'] in ('speech','directed') and s['start']<end and start<s['end']]
    rows=sm.read_presence(c,pid,sid); result=set()
    for s in spans:
        for r in rows:
            if (r['certainty']=='candidate' or not r['entity_id'] or r['from_char']>max(start,s['start']) or r['to_char']<min(end,s['end'])): continue
            if ('audible' in r['channels'] and 'scene:audible' in s['audience']) or r['entity_id'] in s['audience']: result.add(r['entity_id'])
    return result


def classify(c,pid,src):
    from . import extract_v2 as ex
    # 先发布完全独立的普通事件作为判据；所有言论先扣住，不能先放行再补关键标签。
    args=(pid,src['chapter_id'],src['revision'])
    where="project_id=? AND chapter_id=? AND source_revision=? AND status='pending' AND invalidation_status='valid'"
    original=dict(c.execute(f'SELECT id,needs_confirmation FROM v4_extract_candidates WHERE {where}',args))
    proposals={}; opposed={}
    for r in c.execute(f'SELECT id,kind,data FROM v4_extract_candidates WHERE {where}',args):
        d=json.loads(r['data']); p=d['payload']; kind=r['kind']
        if d.get('removed_record'): continue
        if kind=='state_change': key=[p['entity_id'],p['attribute']]; value=p['new_value']
        elif kind=='cognition': key=[p['holder'],p['proposition']]; value=p['attitude']
        elif kind=='event' and p.get('assertion')=='established' and (p.get('proposition_id') or p.get('proposition_key')):
            prop=propositions.get(c,pid,p.get('proposition_id')); key=prop['key'] if prop else p.get('proposition_key'); value=prop['polarity'] if prop else p.get('polarity',1)
        else: continue
        k=canonical_json([kind,key,d['start'],d['end']]); proposals.setdefault(k,[]).append((r['id'],value,d))
    for key,items in proposals.items():
        if len({canonical_json(v) for _,v,_ in items})<2: continue
        for rid,value,d in items:
            peers=[{'candidate':i,'value':v,**_anchor(src,other['start'],other['end'])} for i,v,other in items if v!=value]
            opposed[rid]=('conflict',[key,value],peers,[])
            c.execute('UPDATE v4_extract_candidates SET needs_confirmation=1 WHERE id=?',(rid,))
    c.execute(f"UPDATE v4_extract_candidates SET needs_confirmation=1 WHERE {where} AND kind!='event'",args)
    ex.drain_automatic(c,pid,src)
    prior=_prior(c,pid,src); states={}; disclosed=set()
    rows=c.execute(f'SELECT * FROM v4_extract_candidates WHERE {where} ORDER BY json_extract(data,\'$.start\'),id',args).fetchall()
    presence_items(c,pid,src)
    for row in rows:
        d=json.loads(row['data']); kind=row['kind']; rid=row['id']; sid=d.get('scene_id'); a=d['start']; b=d['end']; details=[opposed[rid]] if rid in opposed else []
        source=_anchor(src,a,b) if not d.get('removed_record') else _origin(d['relations'][0]['record'])
        # 旧版已删除的证据只说明差异，不能作为本版重新埋设或传递的依据。
        try: p=None if d.get('removed_record') else ex.normalize(c,pid,src,d)
        except ValueError: p=None
        if d.get('relations') and not d.get('entity_id'):
            for rel in d['relations']:
                if 'record' in rel: details.append(('conflict',[kind,rel['record']['id'],d['payload']],_origin(rel['record']),[]))
        safe=bool(p) and kind!='entity' and not d.get('publication_block') and not d.get('removed_record')
        if p and kind=='state_change':
            key=(p['entity_id'],p['attribute']); previous=states.get(key)
            if not previous:
                old=next((r for r in reversed(prior) if r['kind']==kind and (r['narrative_chapter'],r['char_start'])<(src['number'],a) and (r['payload']['entity_id'],r['payload']['attribute'])==key),None)
                if old: previous=(old['payload']['new_value'],_origin(old))
            if previous and previous[0]!=p['new_value']:
                details.append(('reversal',[*key,previous[0],p['new_value']],previous[1],[key[0]]))
            if rid not in opposed and not d.get('publication_block') and not d.get('removed_record'): states[key]=(p['new_value'],source)
            safe=safe and p['attribute']!='aliases'
        if p and kind=='thread' and p['thread_kind'] in ('foreshadowing','promise') and p['action'] in ('plant','resolve'):
            old=next((r for r in reversed(prior) if r['kind']=='thread' and r['payload']['thread_id']==p['thread_id']),None)
            details.append(('thread',[p['thread_id'],p['action']],_origin(old) if old else None,[]))
        if p and kind=='cognition':
            # 明示认知只是候选，不从在场推导；无明确取得渠道或无有效来源仍走逐条审查。
            safe=safe and p.get('channel') not in ('未知','待定','unknown') and not any(x['start']<b and a<x['end'] for x in src['protected'])
            origin=next((r for r in prior if r['id']==p.get('source_utterance_id') and r['kind']=='utterance'),None)
            if origin:
                utter=origin['payload']; safe=safe and (p['holder']==utter['speaker'] or (utter.get('mode')=='spoken' and p['holder'] in utter['listeners']))
            else:
                fact=next((r for r in prior if r['id']==p.get('source_event_id') and r['kind']=='event'),None)
                safe=safe and bool(fact and fact['payload'].get('assertion')=='established' and p['holder'] in fact['payload']['participants'])
        if p and kind=='utterance':
            prop=propositions.bind(c,pid,p,rid); info=propositions.get(c,pid,prop)
            eligible=audible(c,pid,sid,a,b)
            listeners=set(p['listeners']); received=listeners & eligible
            regions=[r for r in src['protected'] if r['start']<b and a<r['end']]
            if not regions or any(r['kind']!='speech' or r['uncertain'] for r in regions): received=set()
            if p['mode']=='spoken':
                has_speaker=any(r['entity_id']==p['speaker'] and r['certainty']=='confirmed' and ('audible' in r['channels'] or r['mode']=='remote')
                                and any(r['anchor_start']==v['start'] and r['anchor_end']==v['end'] for v in regions) for r in sm.read_presence(c,pid,sid)) if sid else False
            else:
                from .perception import read_spans
                has_speaker=any(s['class']=='thought' and s['audience']==[p['speaker']] and s['start']<b and a<s['end'] for s in read_spans(c,pid,sid)) if sid else False
            if not has_speaker: received=set()
            safe=safe and has_speaker
            safe=safe and listeners<=received
            if info['tracked']:
                previous=set()
                for r in prior:
                    if r['kind']!='utterance' or r['payload'].get('proposition_id')!=prop or (r['narrative_chapter'],r['char_start'])>=(src['number'],a): continue
                    old=c.execute("SELECT json_extract(data,'$.scene_id') FROM v4_extract_candidates WHERE record_id=?",(r['id'],)).fetchone()
                    if old: previous.update(set(r['payload']['listeners']) & audible(c,pid,old[0],r['char_start'],r['char_end']))
                first=sorted(e for e in received-previous if (prop,e) not in disclosed)
                if first: details.append(('secret',[prop,'gain'],None,first)); disclosed.update((prop,e) for e in first)
            # 待审发言还没有正式记录 ID。意图只接受同一签收版明确指向此候选键的已发布事件。
            intent=[r['id'] for r in prior if r['source_chapter_id']==src['chapter_id'] and r['source_revision']==src['revision']
                    and r['kind']=='event' and r['payload'].get('deception_target_id')==speech_id(rid)]
            proof=p.get('truth_evidence_ids',[])
            if intent:
                # 模型可以漏列判据；只补精确同键且宿主已确立的叙述，正反并存交回未定。
                proof=sorted(set(proof)|{r['id'] for r in prior if r['kind']=='event' and r['payload'].get('assertion')=='established'
                    and r['id'] not in intent and (propositions.get(c,pid,r['payload'].get('proposition_id')) or {}).get('key')==info['key']})
            if intent and proof:
                judgment=propositions._judge(c,pid,dict(p,proposition_id=prop),src['chapter_id'],a,b,[src['number'],len(src['text'])],proof,intent,speech_id(rid))
                if judgment['is_lie']:
                    sources=[_origin(r) for r in prior if r['id'] in judgment['truth_evidence_ids']+judgment['deception_evidence_ids']]
                    details.append(('lie',[prop,p['speaker']],sources,[p['speaker']]))
                    d['payload'].update(truth_evidence_ids=judgment['truth_evidence_ids'],deception_evidence_ids=judgment['deception_evidence_ids'])
                    c.execute('UPDATE v4_extract_candidates SET data=? WHERE id=?',(canonical_json(d),rid))
        # 撤掉已确认交付只表示失去该条渠道，不推断人物遗忘。只比较宿主先前已核定的组。
        for rel in d.get('relations',[]):
            old=rel.get('record',{}); old_prop=old.get('payload',{}).get('proposition_id')
            info=propositions.get(c,pid,old_prop) if old_prop else None
            if old.get('kind')!='utterance' or not info or not info['tracked']: continue
            for prev in c.execute("SELECT i.detail FROM v4_change_items i JOIN v4_extract_candidates v ON v.id=i.item_id WHERE v.record_id=? AND v.status='confirmed' AND json_extract(i.detail,'$.kind')='secret'",(old['id'],)):
                lost=set(json.loads(prev[0])['people'])-(received if kind=='utterance' and p and not d.get('removed_record') and prop==old_prop else set())
                if lost: details.append(('secret',[old_prop,'loss'],_origin(old),sorted(lost)))
        for t,target,old,people in details:
            if t=='conflict' and p: people=[p[k] for k in ('holder','speaker','entity_id') if p.get(k)]+p.get('participants',[])+p.get('listeners',[])
            _put(c,pid,src,sid,t,target,rid,source,old=old,people=people,candidate=rid)
        needs=not safe if src.get('change_policy') else bool(original[rid])
        c.execute('UPDATE v4_extract_candidates SET needs_confirmation=? WHERE id=?',(int(needs or bool(details)),rid))
    # 已发表言论可能在后章才有反证与欺骗依据。此处只建待决定组，不回填早章真值。
    events=[r for r in prior if r['kind']=='event' and r['payload'].get('assertion')=='established']
    for intent in events:
        target=intent['payload'].get('deception_target_id')
        if not target or intent['source_chapter_id']!=src['chapter_id']: continue
        said=next((r for r in prior if r['id']==target and r['kind']=='utterance'),None)
        if not said: continue
        p=said['payload']; prop=propositions.get(c,pid,p.get('proposition_id'))
        if not prop: continue
        for e in events:
            opposite=propositions.get(c,pid,e['payload'].get('proposition_id'))
            if not opposite or opposite['key']!=prop['key'] or opposite['polarity']==prop['polarity']: continue
            at=[src['number'],len(src['text'])]; d=propositions._judge(c,pid,p,said['source_chapter_id'],said['char_start'],said['char_end'],at,[e['id']],[intent['id']],target)
            if not d['is_lie']: continue
            latest=max((e,intent),key=lambda r:(r['narrative_chapter'],r['char_end']))
            sid=next(s['scene_id'] for s in src['cards'] if s['start']<=latest['char_start']<s['end'])
            _put(c,pid,src,sid,'lie',[prop['id'],p['speaker']],target,_origin(latest),old=[_origin(said),_origin(e),_origin(intent)],people=[p['speaker']],
                 action=dict(utterance=target,at=d['truth_at'],evidence=[e['id']],intent=[intent['id']]))
            break


def card(c,pid,cid,*,expanded=False):
    from .extract_v2 import chapter_source, EXTRACT_V2_PROMPT_VERSION
    from .extract_schedule import status
    src=chapter_source(c,pid,cid); args=(pid,cid,src['revision']); groups={}
    for r in c.execute('SELECT group_id,detail FROM v4_change_items WHERE project_id=? AND chapter_id=? AND source_revision=? ORDER BY group_id,item_id',args):
        d=json.loads(r['detail']); g=groups.setdefault(r['group_id'],dict(id=r['group_id'],kind=d['kind'],scene_id=d['scene_id'],items=[],people=set(),status='pending'))
        if d['candidate']:
            row=c.execute('SELECT revision,status FROM v4_extract_candidates WHERE id=?',(d['candidate'],)).fetchone(); d.update(revision=row[0],status=row[1])
        g['items'].append(d); g['people'].update(d['people'])
    decisions=c.execute('SELECT * FROM v4_card_decisions WHERE project_id=? AND chapter_id=? AND source_revision=? ORDER BY rowid',args).fetchall()
    for row in decisions:
        if row['group_id'] in groups: groups[row['group_id']]['status']='pending' if row['action']=='undo' else row['action']
    for g in groups.values():
        g['people']=sorted(g['people']); states={i.get('status') for i in g['items']}
        if g['status']=='pending' and len(states)==1 and states<= {'confirmed','rejected','retired'}: g['status']=states.pop()
    ordered=sorted(groups.values(),key=lambda g:(RANK[g['kind']],min(i['source']['start'] for i in g['items']),g['id']))
    token=sha256_text(canonical_json([src['fingerprint'],ordered,[r['id'] for r in decisions]]))
    # 显示名称与场次不是权限依据；作者不应通过猜测内部标识区分同名资料人物。
    scenes={s['scene_id']:s['scene_no'] for s in src['cards']}
    for g in ordered: g['scene_no']=scenes.get(g['scene_id'])
    people=[dict(r) for r in c.execute("SELECT e.id,e.formal_name name,l.profile_id FROM v4_memory_entities e LEFT JOIN v4_profile_links l ON l.entity_id=e.id WHERE e.project_id=? AND e.branch='formal' AND e.entity_type='person' ORDER BY e.formal_name,e.rowid",(pid,))]
    task=status(c,*args,EXTRACT_V2_PROMPT_VERSION)
    if not task or not task.get('job_id'):
        j=c.execute("SELECT id,status,error FROM v2_steward_jobs WHERE project_id=? AND chapter_id=? AND kind='extract_v2' AND baseline=? AND json_extract(result,'$.extraction_version')=? ORDER BY rowid DESC LIMIT 1",(pid,cid,src['fingerprint'],EXTRACT_V2_PROMPT_VERSION)).fetchone()
        if j: task=dict(status=j['status'],job_id=j['id'],reason=j['error'] or 'EXPLICIT',required=None,remaining=None)
    if not task:
        cached=c.execute("SELECT json_extract(response,'$.extract_status') FROM commits WHERE project_id=? AND chapter_id=? AND revision=? ORDER BY rowid DESC LIMIT 1",args).fetchone()
        if cached and cached[0]: task=json.loads(cached[0])
    return dict(chapter_id=cid,source_revision=src['revision'],revision=token,groups=ordered if expanded else ordered[:8],group_count=len(ordered),
                raw_count=sum(len(g['items']) for g in ordered),overflow=max(0,len(ordered)-8),message='' if ordered else '本章没有待决定的关键变化',
                extract_status=task,people=people)


def _removed_states(c,pid,candidates):
    # 移除差异确认会同时退役旧记录并失效直接依赖；只跟踪这批行，不快照整部作品。
    refs=set()
    for row in candidates:
        rid=json.loads(row['data']).get('removed_record')
        if not rid: continue
        refs.add(('memory',rid))
        refs.update(tuple(r) for r in c.execute("SELECT dependent_kind,dependent_id FROM v4_memory_dependencies WHERE project_id=? AND dependency_kind='memory' AND dependency_id=?",(pid,rid)))
    result=[]
    for kind,rid in sorted(refs):
        if kind=='memory': sql='SELECT confirmation_status,invalidation_status FROM v4_memory_records WHERE project_id=? AND id=?'
        elif kind=='candidate': sql='SELECT revision,invalidation_status FROM v4_extract_candidates WHERE project_id=? AND id=?'
        else: continue
        r=c.execute(sql,(pid,rid)).fetchone()
        if r: result.append([kind,rid,*r])
    return result


def decide(officer,pid,cid,body):
    from .extract_v2 import chapter_source
    with officer.db.tx() as c:
        activity.assert_bot_access(c,pid)
        if c.execute("SELECT 1 FROM v2_steward_jobs WHERE project_id=? AND status='running'",(pid,)).fetchone(): raise ApiError('STEWARD_BUSY','等待当前任务结束。',status=409)
        current=card(c,pid,cid,expanded=True); src=chapter_source(c,pid,cid)
        if body.get('expected_revision')!=current['revision'] or body.get('source_revision')!=src['revision']: raise ApiError('CARD_STALE','卡或签收版已变化，请刷新。',status=409)
        if set(body)-{'expected_revision','source_revision','group_id','action','changes','entity_id'}: raise validation('决定含未知字段')
        g=next((g for g in current['groups'] if g['id']==body.get('group_id')),None)
        if not g: raise validation('未知决定组')
        act=body.get('action'); before=[]; after=[]; ids=[d['candidate'] for d in g['items'] if d['candidate']]; effects=[]
        if 'changes' in body and act!='modify_confirm' or 'entity_id' in body and act not in ('present','absent'): raise validation('决定参数与动作不匹配')
        if act=='undo':
            last=c.execute('SELECT * FROM v4_card_decisions WHERE group_id=? ORDER BY rowid DESC LIMIT 1',(g['id'],)).fetchone()
            if not last or last['action']=='undo': raise validation('没有可撤销决定')
            prev=json.loads(last['before_json']); applied=json.loads(last['after_json']); before=applied
            if 'removed_states' in applied:
                if _removed_states(c,pid,prev['candidates'])!=applied['removed_states']: raise ApiError('CARD_STALE','旧记录或依赖已有后续变化。',status=409)
                for old,new in zip(prev['removed_states'],applied['removed_states']):
                    if old==new: continue
                    kind,rid,first,valid=old
                    if kind=='memory': c.execute('UPDATE v4_memory_records SET confirmation_status=?,invalidation_status=? WHERE id=?',(first,valid,rid))
                    else: c.execute('UPDATE v4_extract_candidates SET invalidation_status=?,revision=revision+1 WHERE id=?',(valid,rid))
            for effect in applied['effects']:
                if effect[0]=='truth':
                    c.execute('DELETE FROM v4_truth_history WHERE utterance_id=? AND chapter=? AND offset=?',effect[1:]); continue
                table={'present':'v4_scene_presence','absent':'v4_presence_decisions','cut':None}[effect[0]]
                if table: c.execute(f'DELETE FROM {table} WHERE id=?',(effect[1],))
            for old,new in zip(prev['candidates'],applied['candidates']):
                r=c.execute('SELECT * FROM v4_extract_candidates WHERE id=?',(old['id'],)).fetchone()
                if r['revision']!=new['revision']: raise ApiError('CARD_STALE','条目已有后续决定。',status=409)
                if r['record_id'] and r['record_id']!=old['record_id']:
                    officer._restore_aliases(c,r); c.execute("UPDATE v4_memory_records SET confirmation_status='retired' WHERE id=?",(r['record_id'],)); officer._invalidate_dependents(c,pid,r['record_id'])
                if old['record_id']: c.execute('UPDATE v4_memory_records SET confirmation_status=? WHERE id=?',(old['status'],old['record_id']))
                c.execute('UPDATE v4_extract_candidates SET status=?,data=?,record_id=?,needs_confirmation=?,revision=revision+1 WHERE id=?',(old['status'],old['data'],old['record_id'],old['needs_confirmation'],old['id']))
            after={'effects':[],'candidates':[dict(c.execute('SELECT * FROM v4_extract_candidates WHERE id=?',(i,)).fetchone()) for i in ids]}
        else:
            if g['status']!='pending': raise validation('请先撤销此前决定')
            before={'candidates':[dict(c.execute('SELECT * FROM v4_extract_candidates WHERE id=?',(i,)).fetchone()) for i in ids],'effects':[]}
            before['removed_states']=_removed_states(c,pid,before['candidates'])
            if ids:
                if act not in ('confirm','modify_confirm','reject'): raise validation('候选决定无效')
                changes=body.get('changes',{})
                if not isinstance(changes,dict) or set(changes)-set(ids) or (act=='modify_confirm')!=bool(changes): raise validation('修改只能属于选定组，修改后确认须提供改动')
                ops=[]
                for r in before['candidates']:
                    other=[group for group in current['groups'] if group['id']!=g['id'] and any(i['candidate']==r['id'] for i in group['items'])]
                    if act!='reject' and any(group['status'] not in ('confirm','modify_confirm','confirmed') for group in other):
                        if act=='modify_confirm': raise validation('共享条目请先决定其他组再修改')
                        continue
                    # 一组可含多个锚点，只对确实提交修改的条目调用逐条修改校验。
                    op='confirm' if act=='modify_confirm' and r['id'] not in changes else act
                    ops.append(dict(id=r['id'],expected_revision=r['revision'],action=op,changes=changes.get(r['id'],{})))
                if ops: officer.decide(pid,cid,{'operations':ops},conn=c)
                if ops and g['kind']=='lie' and act!='reject':
                    for item in g['items']:
                        row=c.execute('SELECT * FROM v4_extract_candidates WHERE id=?',(item['candidate'],)).fetchone()
                        if row['status']!='confirmed': continue
                        rec=c.execute('SELECT * FROM v4_memory_records WHERE id=?',(row['record_id'],)).fetchone(); p=json.loads(rec['payload']); anchors=item['before']; evidence=[x['id'] for x in anchors]
                        proof=[x for x in evidence if c.execute("SELECT json_extract(payload,'$.deception_target_id') FROM v4_memory_records WHERE id=?",(x,)).fetchone()[0]!=rec['id']]
                        intent=[x for x in evidence if x not in proof]; moment=[src['number'],len(src['text'])]
                        d=propositions._judge(c,pid,p,cid,rec['char_start'],rec['char_end'],moment,proof,intent,rec['id'])
                        if not d['is_lie']: raise validation('修改后欺骗判据无效')
                        if tuple(d['truth_at'])>(src['number'],rec['char_end']):
                            propositions.append_truth(c,pid,rec['id'],moment,proof,deception_ids=intent); effects.append(('truth',rec['id'],*d['truth_at']))
            else:
                for d in g['items']:
                    s=d['source']; sid=d['scene_id']; eid=body.get('entity_id')
                    if act=='reject': continue
                    if g['kind']=='lie' and isinstance(d['action'],dict):
                        if act!='confirm': raise validation('判据组仅支持确认或驳回，不能改写证据')
                        proof=d['action']; rid=proof['utterance']; moment=proof['at']
                        existed=c.execute('SELECT 1 FROM v4_truth_history WHERE utterance_id=? AND chapter=? AND offset=?',(rid,*moment)).fetchone()
                        verified=propositions.append_truth(c,pid,rid,moment,proof['evidence'],deception_ids=proof['intent'])
                        if not verified['is_lie']: raise validation('当前依据不足以断定欺骗意图')
                        if not existed: effects.append(('truth',rid,*moment))
                        continue
                    if act=='cut' and d['action']=='cut': effects.append(('cut',s['start'])); continue
                    if d['action']!='identity' or act not in ('present','absent'): raise validation('在场疑项决定不匹配')
                    row=c.execute('SELECT * FROM v4_scene_presence WHERE id=? AND scene_id=?',(d['item_id'],sid)).fetchone()
                    if not row: raise validation('在场锚点已变化')
                    from .perception import person_aliases, _collective
                    names=person_aliases(c,pid,src['number']); name=row['candidate_ref']
                    if _collective(name) or names.get(name) and eid not in names[name]: raise validation('群体不可展开，歧义名称须选择对应身份')
                    if act=='present': key=sm.write_presence(c,pid,sid,from_char=s['start'],to_char=s['end'],entity_id=eid,mode=row['mode'],channels=json.loads(row['channels']),evidence=s['quote'])
                    else: key=presence_rules.decide(c,pid,sid,eid,s['start'],s['end'],'absent')
                    effects.append((act,key))
            after={'effects':effects,'candidates':[dict(c.execute('SELECT * FROM v4_extract_candidates WHERE id=?',(i,)).fetchone()) for i in ids]}
            after['removed_states']=_removed_states(c,pid,before['candidates'])
        c.execute("INSERT INTO v4_card_decisions VALUES(?,?,?,?,?,?,?,?,'author')",(new_id('carddecision'),pid,cid,src['revision'],g['id'],act,canonical_json(before),canonical_json(after)))
        return card(c,pid,cid)

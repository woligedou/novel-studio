"""S3：签收证据和依赖验证后的只读视图，不把全局别名表当作历史。"""
from collections import defaultdict, deque
import json
import math
import re

from .. import repo
from ..errors import validation
from ..util import canonical_json, sha256_text
from .protection import ASSERTION_EXTRACT_VERSION, TRUTH_EXTRACT_VERSION, REFERENCE_EXTRACT_VERSION

TOOLS = {'memory.entity', 'memory.relationship', 'memory.threads', 'memory.navigation'}
PREFIX = 's3:'


def install_indexes(conn):
    # 只增加可重建的派生索引，不改变 schema16 的业务行或记录格式。
    conn.execute("CREATE INDEX IF NOT EXISTS idx_s3_visible ON v4_memory_records(project_id,branch,narrative_chapter,narrative_scene,kind) WHERE invalidation_status='valid' AND confirmation_status IN ('confirmed','unconfirmed')")


def plan_holder(plan):
    """只接受章计划独立指令行；多个/空白声明均限知且不给数据，不退回作者权限。"""
    matches = re.findall(r'^记忆视角ID[：:]([^\r\n]*)', plan or '', re.M)
    return None if not matches else matches[0].strip() if len(matches) == 1 else ''


class View:
    def __init__(self, conn, pid, before, holder=None, *, exclude_chapters=()):
        self.before, self.holder = tuple(before), holder
        rows = conn.execute("SELECT * FROM v4_memory_records WHERE project_id=? AND branch='formal' "
            "AND invalidation_status='valid' AND confirmation_status IN ('confirmed','unconfirmed') "
            "AND (narrative_chapter,narrative_scene)<(?,?) AND narrative_scene IS NOT NULL "
            "AND source_kind='chapter' AND legacy_baseline_id IS NULL ORDER BY narrative_chapter,narrative_scene,char_start,id",
            (pid, *before)).fetchall()
        if exclude_chapters:
            rows = [r for r in rows if r['source_chapter_id'] not in exclude_chapters]
        self.rows, self.names, self.people = {}, {}, set()
        self.alias_versions = defaultdict(list)
        self.by_entity, self.by_kind, self.by_name = defaultdict(list), defaultdict(list), defaultdict(set)
        if not rows:
            return
        sources, _ = repo.committed_sources(conn, pid, before[0]+1, metadata_only=True)
        sources = {s['chapter_id']: s for s in sources}
        texts, candidates, parents, invalid = {}, {}, defaultdict(set), set()
        deps = defaultdict(list)
        # 按主键分批预取，避免每条记录再往返查询候选和依赖。候选只用来核验已发布记录。
        for offset in range(0,len(rows),400):
            ids=[r['id'] for r in rows[offset:offset+400]]
            marks=','.join('?' for _ in ids)
            for edge in conn.execute(f'''SELECT d.dependent_id,d.dependency_kind,d.dependency_id,d.fingerprint,c.data
                    FROM v4_memory_dependencies d JOIN v4_memory_records r ON r.id=d.dependent_id
                    LEFT JOIN v4_extract_candidates c ON d.dependency_kind='candidate' AND c.id=d.dependency_id
                      AND c.project_id=r.project_id AND c.chapter_id=r.source_chapter_id AND c.record_id=r.id
                      AND c.source_revision=r.source_revision AND c.status=r.confirmation_status AND c.invalidation_status='valid'
                    WHERE d.project_id=? AND d.branch='formal' AND d.dependent_kind='memory' AND d.dependent_id IN ({marks})''',
                    (pid,*ids)):
                deps[edge[0]].append(tuple(edge)[1:])
        for row in rows:
            r = dict(row); rid = r['id']; cid = r['source_chapter_id']; s = sources.get(cid)
            if not s or (s['committed_revision'], s['number']) != (r['source_revision'], r['narrative_chapter']):
                continue
            if cid not in texts:
                text = repo.get_version_row(conn, cid, s['committed_revision'])['content']
                digest = sha256_text(text)
                texts[cid] = text, digest, sha256_text(canonical_json([pid,cid,s['committed_revision'],digest]))
            text, digest, fp = texts[cid]
            if (r['source_field'] != 'content' or r['content_hash'] != digest or r['source_hash'] != digest
                    or r['source_fingerprint'] != fp or text[r['char_start']:r['char_end']] != r['evidence']):
                continue
            r['payload'] = json.loads(r['payload']); self.rows[rid] = r
            # S3 的检索文本、回执指纹和展开协议冻结；新版事实标记仅供新版宿主使用。
            if r['kind']=='event' and r['extraction_version'] in (ASSERTION_EXTRACT_VERSION,TRUTH_EXTRACT_VERSION,REFERENCE_EXTRACT_VERSION):
                r['payload'].pop('assertion',None)
            if r['kind'] in ('utterance','event') and r['extraction_version'] in (TRUTH_EXTRACT_VERSION,REFERENCE_EXTRACT_VERSION):
                from .propositions import FIELDS
                for field in FIELDS: r['payload'].pop(field,None)
            if r['confirmation_status'] != 'confirmed' and r['kind'] not in {'utterance','event'}:
                invalid.add(rid)
            prose = False
            for kind,target,stamp,data in deps[rid]:
                if kind == 'memory':
                    parents[rid].add((target,stamp))
                elif kind == 'prose' and target == f"{cid}:{r['source_revision']}" and stamp == fp:
                    prose = True
                elif kind == 'candidate':
                    if not data or sha256_text(data) != stamp:
                        invalid.add(rid)
                    else:
                        candidates[rid] = json.loads(data)
                else:
                    invalid.add(rid)
            if not prose:
                invalid.add(rid)

        # 双向因果允许成环；从无效端逆向传播，而非以“见过”冒充整组有效。
        children = defaultdict(set)
        for rid, deps in parents.items():
            for target, stamp in deps:
                children[target].add(rid)
                if target not in self.rows or self.rows[target]['source_fingerprint'] != stamp:
                    invalid.add(rid)
        queue = deque(invalid)
        while queue:
            for child in children[queue.popleft()] - invalid:
                invalid.add(child); queue.append(child)
        for rid in invalid:
            self.rows.pop(rid, None)

        # 别名区间只能取当时已发布的版本；晚章改名不能倒灌到早章。
        for rid,r in self.rows.items():
            p, d = r['payload'], candidates.get(rid,{})
            if r['kind'] == 'entity':
                eid = p['entity_id']
                if p['entity_type']=='person': self.people.add(eid)
                self.names.setdefault(eid, [{'alias':p['formal_name'],'start_chapter':r['narrative_chapter'],'end_chapter':None},
                    *d.get('payload',{}).get('aliases',[])])
            elif r['kind']=='state_change' and p['attribute']=='aliases' and p['entity_id'] in self.names:
                names = self.names[p['entity_id']]
                for change in p['new_value']:
                    old = next((a for a in d.get('alias_before',[]) if a['id']==change.get('alias_id')),None)
                    if old:
                        names[:] = [a for a in names if (a['alias'],a['start_chapter'])!=(old['alias'],old['start_chapter'])]
                    names.append(change)
            else:
                continue
            self.alias_versions[p['entity_id']].append(((r['narrative_chapter'],r['narrative_scene']),list(self.names[p['entity_id']])))

        # 关联表仅由本次视角可见记录构建，不从人物实际不可见的关键词/命中数反推秘密。
        for eid in self.names:
            if holder is None or holder == eid:
                for alias in self.aliases(eid):
                    self.by_name[alias].add(eid)
        for r in self.visible():
            self.by_kind[r['kind']].append(r)
            p = r['payload']
            refs = {p[k] for k in ('entity_id','speaker','location','holder') if isinstance(p.get(k),str)}
            for eid in refs.union(p.get('participants',[]),p.get('listeners',[])):
                self.by_entity[eid].append(r)

    def aliases(self,eid):
        chapter = self.before[0]
        return sorted({a['alias'] for a in self.names.get(eid,[]) if a['start_chapter'] <= chapter
            and (a.get('end_chapter') is None or chapter <= a['end_chapter'])})

    def historical_name(self, name, pos):
        matches=[]
        for eid,versions in self.alias_versions.items():
            aliases=next((snapshot for start,snapshot in reversed(versions) if start<=pos),[])
            if any(a['alias']==name and a['start_chapter']<=pos[0] and (a.get('end_chapter') is None or pos[0]<=a['end_chapter']) for a in aliases):
                matches.append(eid)
        return matches[0] if len(matches)==1 else None

    def resolve(self,value):
        if self.holder is not None:
            return self.holder if value == self.holder and value in self.names else None
        matches = self.by_name.get(value,set()) | ({value} if value in self.names else set())
        if len(matches)>1:
            raise validation('此时点同名实体不唯一，请使用稳定实体ID。')
        return next(iter(matches),None)

    def visible(self):
        return [r for r in self.rows.values() if self.holder is None or
                (r['kind']=='cognition' and r['payload']['holder']==self.holder and self.holder in self.names)]

    def document(self,r):
        p = r['payload']
        if self.holder is not None:
            # 原文引文可能在同一句中并列作者秘密；限知工具只展开已确认命题与态度。
            p = {k:p[k] for k in ('holder','proposition','attitude','channel')}
        item = dict(id=PREFIX+r['id'],kind=r['kind'],payload=p,confirmation_status=r['confirmation_status'],
            narrative_pos=[r['narrative_chapter'],r['narrative_scene']],story_time=r['story_time'],story_order=r['story_order'],
            source={'chapter_id':r['source_chapter_id'],'revision':r['source_revision'],'start':r['char_start'],'end':r['char_end']})
        if self.holder is None:
            item['evidence'] = r['evidence']
        return item

    def query(self,name,args):
        rows = self.visible(); extra = {}; offset = args.get('offset',0)
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise validation('offset 须为非负整数且不超过1000000。')
        order = args.get('story_at')
        if order is not None and (type(order) not in (int,float) or not math.isfinite(order)):
            raise validation('故事排序须为有限数字。')
        if name == 'memory.entity':
            eid = self.resolve(args.get('name_or_id'))
            rows = self.by_entity.get(eid,[])
            if order is not None:
                rows = sorted((r for r in rows if r['story_order'] is not None and r['story_order']<=order),key=lambda r:r['story_order'])
            if self.holder is None and eid:
                extra['entity_id'], extra['aliases'] = eid, self.aliases(eid)
                state = {}
                for r in rows:
                    p=r['payload']
                    if r['kind']=='state_change' and p['attribute']!='aliases':
                        pos = r['story_order'] if order is not None else (r['narrative_chapter'],r['narrative_scene'])
                        last, alternatives = state.get(p['attribute'],(None,[]))
                        state[p['attribute']] = (pos,(alternatives if last==pos else [])+[{'value':p['new_value'],'id':PREFIX+r['id']}])
                attrs=sorted(state)
                extra['state'] = {k:[{**v,'value':v['value'] if len(canonical_json(v['value']))<=420 else canonical_json(v['value'])[:420]+'…'} for v in state[k][1][:10]] for k in attrs[offset:offset+10]}
                extra['state_total']=len(attrs)
                extra['state_next_offset']=offset+10 if offset+10<len(attrs) else None
        elif name == 'memory.relationship':
            a,b = self.resolve(args.get('a')),self.resolve(args.get('b'))
            def pair(r):
                if not a or not b or a==b or r['kind']!='state_change': return False
                p=r['payload']; other={a:b,b:a}.get(p['entity_id'])
                match=re.fullmatch(r'与(.+)关系',p['attribute'])
                return bool(other and (p['attribute']==f'relationship:{other}' or (match and
                    self.historical_name(match[1],(r['narrative_chapter'],r['narrative_scene']))==other)))
            rows = [r for r in self.by_kind['state_change'] if pair(r)]
        elif name == 'memory.threads':
            rows = self.by_kind['thread']
            planted={r['payload']['thread_id'] for r in rows if r['payload']['action']=='plant'}
            rows=[r for r in rows if r['payload']['thread_id'] in planted]
            states = defaultdict(set); positions={}
            for r in rows:
                key=r['payload']['thread_id']; pos=(r['narrative_chapter'],r['narrative_scene'])
                if positions.get(key)!=pos: states[key].clear()
                positions[key]=pos; states[key].add(r['payload']['status'])
            status=args.get('status')
            if status and status not in {'open','advanced','resolved','abandoned'}: raise validation('未知事项状态。')
            rows = [r for r in rows if not status or status in states[r['payload']['thread_id']]]
        elif name=='memory.search':
            q=args.get('query')
            if not isinstance(q,str) or not q.strip() or len(q)>300: raise validation('须提供1至300字符的检索词。')
            rows=[r for r in rows if q.strip().casefold() in canonical_json(self.document(r)).casefold()]
        elif name=='memory.read':
            ids=args.get('ids'); byid={PREFIX+r['id']:r for r in rows}
            if not isinstance(ids,list) or not 1<=len(ids)<=4 or any(not isinstance(i,str) or i not in byid for i in ids):
                raise validation('记忆不存在、已过期或不在本任务可见范围。')
            limit=args.get('limit',4000)
            if type(limit) is not int or not 100<=limit<=8000: raise validation('limit须为100至8000。')
            items=[]
            for i in ids:
                doc=self.document(byid[i]); text=canonical_json(doc); end=offset+limit
                items.append({'id':i,'kind':doc['kind'],'confirmation_status':doc['confirmation_status'],'content':text[offset:end],
                    'next_offset':end if end<len(text) else None,'truncated':end<len(text)})
            return {'items':items,'coverage':'returned'}
        elif name=='memory.character_state' and self.holder is not None:
            if args.get('holder',self.holder)!=self.holder: raise validation('只允许本任务绑定的知情者。')
            if self.holder not in self.people:
                return {'items':[],'total':0,'next_offset':None,'coverage':'unbound',
                        'error':{'code':'MEMORY_VIEW_UNBOUND','message':'此时点没有可核验的限知人物，请作者核对章计划的稳定人物ID。'}}
        else:
            raise validation('此视角不可执行该查询。')
        docs=[self.document(r) for r in rows[offset:offset+10]]
        # 工具列表只给有界摘要；长引文/结构化内容由同权限 read 分页展开。
        items=[{'id':d['id'],'kind':d['kind'],'confirmation_status':d['confirmation_status'],'narrative_pos':d['narrative_pos'],
                'fingerprint':sha256_text(canonical_json(d)), 'source':d['source'], 'story_order':d['story_order'],'story_time':d['story_time'],
                'summary':canonical_json(d['payload'])[:420], **({'evidence':d['evidence'][:240]} if 'evidence' in d else {})} for d in docs]
        if name=='memory.character_state':
            for item,doc in zip(items,docs):
                text=canonical_json(doc)
                item.update(content=text[:2000],next_offset=2000 if len(text)>2000 else None)
        return {**extra,'items':items,'total':len(rows),'next_offset':offset+len(items) if offset+len(items)<len(rows) else None,
                'coverage':'returned' if items else 'no_match'}


def run(conn,pid,before,holder,name,args,*,views=None):
    if name=='memory.navigation':
        from .navigation import query
        if holder is not None: raise validation('限知视角不可读取作者导航。')
        return query(conn,pid,before[0],args)
    at=args.get('at')
    if at is not None:
        if not isinstance(at,list) or len(at)!=2 or any(type(x) is not int or not 0<=x<=100000 for x in at) or tuple(at)>tuple(before):
            requested = str(at)[:60] if isinstance(at, list) and all(type(v) is int for v in at) else '格式无效'
            raise validation(f'请求时点 {requested}，本任务允许上限 {list(before)}（不含该场景）。省略 at 即使用此边界；未来安排请使用规划资料。')
        before=at
    key=(pid,tuple(before),holder)
    if views is None: views={}
    if key not in views: views[key]=View(conn,pid,before,holder)
    return views[key].query(name,args)

"""签收正文的作者导航；内容寻址的派生块可复用，不以摘要替代原文。"""
from bisect import bisect_right
from collections import Counter, defaultdict
import json

from .. import repo
from ..errors import ApiError, validation
from ..util import canonical_json, new_id, sha256_text
from . import structured_memory

VERSION = 'navigation-1'
PAGE = 12


def migrate(conn):
    if not conn.in_transaction:
        raise RuntimeError('导航迁移必须在事务中执行')
    conn.execute('CREATE TABLE IF NOT EXISTS v4_navigation_blocks(project_id TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(project_id,id))')
    conn.execute("CREATE TABLE IF NOT EXISTS v4_navigation_builds(project_id TEXT PRIMARY KEY,job TEXT NOT NULL,manifest TEXT NOT NULL,cursor INTEGER NOT NULL,published TEXT NOT NULL DEFAULT '{}')")
    # 一个递归集合覆盖跨类型依赖和因果环；不依靠 SQLite 的递归触发器开关。
    for kind, table, status in [('memory','v4_memory_records','confirmation_status'),('candidate','v4_extract_candidates','status')]:
        if not conn.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone():
            continue
        children = f'''WITH RECURSIVE affected(k,id) AS (
            SELECT dependent_kind,dependent_id FROM v4_memory_dependencies WHERE project_id=NEW.project_id AND branch='formal'
              AND dependency_kind='{kind}' AND dependency_id=NEW.id UNION
            SELECT d.dependent_kind,d.dependent_id FROM affected a JOIN v4_memory_dependencies d
              ON d.dependency_kind=a.k AND d.dependency_id=a.id WHERE d.project_id=NEW.project_id AND d.branch='formal')'''
        conn.execute(f'''CREATE TRIGGER IF NOT EXISTS v4_nav_invalidate_{kind} AFTER UPDATE OF {status},invalidation_status ON {table}
            WHEN (NEW.invalidation_status='stale' AND OLD.invalidation_status!='stale') OR
                 (NEW.{status} IN ('retired','rejected') AND OLD.{status}!=NEW.{status}) BEGIN
            UPDATE v4_memory_records SET invalidation_status='stale' WHERE project_id=NEW.project_id AND invalidation_status!='stale'
              AND id IN ({children} SELECT id FROM affected WHERE k='memory');
            UPDATE v4_extract_candidates SET invalidation_status='stale',revision=revision+1 WHERE project_id=NEW.project_id AND invalidation_status!='stale'
              AND id IN ({children} SELECT id FROM affected WHERE k='candidate'); END''')
    if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('v4_memory_records','v4_extract_candidates','v4_memory_dependencies')").fetchone()[0]==3:
        # schema16 可能已经撤销了根，但只记了直接失效。迁移不重新确认，补标仍挂在旧根的后代。
        closure="""WITH RECURSIVE invalid(pid,k,id) AS (
          SELECT project_id,'memory',id FROM v4_memory_records WHERE branch='formal' AND (invalidation_status='stale' OR confirmation_status IN ('retired','rejected')) UNION
          SELECT project_id,'candidate',id FROM v4_extract_candidates WHERE invalidation_status='stale' OR status IN ('retired','rejected') UNION
          SELECT d.project_id,d.dependent_kind,d.dependent_id FROM invalid i JOIN v4_memory_dependencies d
          ON d.project_id=i.pid AND d.branch='formal' AND d.dependency_kind=i.k AND d.dependency_id=i.id)
          SELECT d.project_id,d.dependent_id FROM invalid i JOIN v4_memory_dependencies d ON d.project_id=i.pid
          AND d.branch='formal' AND d.dependency_kind=i.k AND d.dependency_id=i.id WHERE d.dependent_kind=?"""
        for table,kind,rev in [('v4_memory_records','memory',''),('v4_extract_candidates','candidate',',revision=revision+1')]:
            conn.execute(f"UPDATE {table} SET invalidation_status='stale'{rev} WHERE invalidation_status!='stale' AND (project_id,id) IN ({closure})",(kind,))


def digest(value):
    return sha256_text(canonical_json(value))


class Snapshot:
    def __init__(self, conn, pid, before=None):
        from .extract_v2 import scene_ranges
        from .steward import project
        project(conn,pid)
        sources, _ = repo.committed_sources(conn,pid,before,metadata_only=True)
        self.nodes, self.by_id, self.texts = {}, {}, {}
        self.records = {}; sections = defaultdict(list)
        ceiling = sources[-1]['number'] + 1 if sources else 1
        view = structured_memory.View(conn,pid,(ceiling,0))
        by_chapter = defaultdict(list)
        for r in view.visible():
            by_chapter[r['source_chapter_id']].append(r)
        links = dict(conn.execute("SELECT l.chapter_id,r.id FROM v3_creation_links l JOIN v3_creation_revisions r ON r.id=l.revision_id AND r.project_id=l.project_id WHERE l.project_id=? AND r.status='approved' AND r.kind='chapters'",(pid,)))
        for s in sources:
            cid, n, rev = s['chapter_id'], s['number'], s['committed_revision']
            text = repo.get_version_row(conn,cid,rev)['content']; self.texts[cid] = text
            spans = scene_ranges(text); starts = [span['start'] for span in spans]; buckets = defaultdict(list)
            for r in by_chapter[cid]:
                buckets[bisect_right(starts,r['char_start'])-1].append(r)
            scenes = []; stamp = digest([pid,cid,rev,sha256_text(text)])
            for i, span in enumerate(spans):
                start,end = span['start'],span['end']; refs=[]; skipped=0; stamps=[]
                for r in buckets[i]:
                    doc = view.document(r); stamps.append(digest(doc))
                    if r['confirmation_status'] != 'confirmed':
                        skipped += 1; continue
                    # 场景锚定逐字证据起点；模型建议的叙述场序保存在引用内，不猜无标记的分场。
                    rid=doc['id']; refs.append(rid); self.records[rid]=doc
                key=f'scene:{cid}:{i+1}'
                self._add(pid,key,'scene',f'第 {n} 章 · 第 {i+1} 段场景',[n,n],[],refs,skipped,
                          source=dict(chapter_id=cid,revision=rev,start=start,end=end,fingerprint=stamp), stamps=stamps)
                scenes.append(key)
            key='chapter:'+cid
            self._parent(pid,key,'chapter',f"第 {n} 章 · {s['title'] or '未命名章节'}",scenes)
            sections[links.get(cid,'')].append(key)
        for group, chapters in sections.items():
            low,high=self.nodes[chapters[0]]['range'][0],self.nodes[chapters[-1]]['range'][1]
            self._parent(pid,'section:'+group,'section',f'已交接节 · {low}–{high} 章' if group else '未分节章节',chapters)
        self._parent(pid,'book','book','全书导航',['section:'+g for g in sections])
        self.manifest=self.nodes['book']['id']

    def _parent(self,pid,key,level,title,children):
        nodes=[self.nodes[k] for k in children]
        span=[min(n['range'][0] for n in nodes),max(n['range'][1] for n in nodes)] if nodes else [0,0]
        self._add(pid,key,level,title,span,children,[r for n in nodes for r in n['refs']],sum(n['skipped'] for n in nodes))

    def _add(self,pid,key,level,title,span,children,refs,skipped,source=None,stamps=None):
        nid=digest([VERSION,pid,key,title,span,source,stamps,[self.nodes[k]['id'] for k in children]])
        node=dict(id=nid,key=key,level=level,title=title,range=span,children=children,refs=refs,skipped=skipped,source=source)
        self.nodes[key]=self.by_id[nid]=node

    def reference(self,rid):
        d=self.records[rid]; p=d['payload']; kind=d['kind']
        label = {'cognition':lambda:f"人物认知（{p['attitude']}）：{p['proposition']}",
                 'state_change':lambda:f"{p['attribute']}：{p['new_value']}",
                 'thread':lambda:f"{p['status']}：{d['evidence']}",
                 'entity':lambda:p['formal_name'],'world_rule':lambda:p['rule'],
                 'event':lambda:p['description'],'utterance':lambda:('心声' if p['mode']=='thought' else '言论')+'（非事实断言）：'+p['original_text']}[kind]()
        quote=d['evidence']
        return dict(id=rid,kind=kind,label=label[:120],label_truncated=len(label)>120,quote=quote[:120],
                    quote_truncated=len(quote)>120,source=d['source'],pos=d['narrative_pos'])

    def render(self,node,c,pid):
        refs=node['refs']; chosen=[]
        # 上层直接从该范围全部确认依据分类型抽样，不递归压缩子摘要；未展示项仍可分页。
        for kind in ('thread','cognition','state_change','event','utterance','world_rule','entity'):
            rid=next((r for r in reversed(refs) if self.records[r]['kind']==kind),None)
            if rid: chosen.append(rid)
        highlights=[self.reference(r) for r in chosen]
        cues=[]; children=node['children']
        if children:
            for i in sorted({0,len(children)//2,len(children)-1}):
                child=self.nodes[children[i]]
                block=c.execute('SELECT body FROM v4_navigation_blocks WHERE project_id=? AND id=?',(pid,child['id'])).fetchone()
                cues.append(dict(id=child['id'],title=child['title'],hint=json.loads(block[0])['summary'][:100]))
        first=node
        while first['children']: first=self.nodes[first['children'][0]]
        source=first['source']; lead=self.texts[source['chapter_id']][source['start']:min(source['end'],source['start']+100)] if source else ''
        return {k:node[k] for k in ('id','level','title','range','source')} | dict(navigation_only=True,lead=lead,
            lead_source=source,summary='；'.join(x['label'] for x in highlights) or lead,
            counts=dict(Counter(self.records[r]['kind'] for r in refs)),highlights=highlights,child_cues=cues,omitted_child_cues=len(children)-len(cues),
            omitted_confirmed=len(refs)-len(chosen),excluded_unconfirmed=node['skipped'],children_count=len(node['children']))


def _build(conn,pid):
    return conn.execute('SELECT * FROM v4_navigation_builds WHERE project_id=?',(pid,)).fetchone()


def _intact(c,pid):
    return {r['id'] for r in c.execute('SELECT id,body,digest FROM v4_navigation_blocks WHERE project_id=?',(pid,)) if sha256_text(r['body'])==r['digest']}


def _state(snap, row, intact):
    published=json.loads(row['published']) if row else {}
    valid=sum(published.get(k)==n['id'] and n['id'] in intact for k,n in snap.nodes.items())
    return dict(version=VERSION,total=len(snap.nodes),valid=valid,stale=len(published)-valid,
        root=snap.manifest if published.get('book')==snap.manifest and valid==len(snap.nodes) else None,
        job=row['job'] if row else None,cursor=row['cursor'] if row else 0,
        resumable=bool(row and row['manifest']==snap.manifest and row['cursor']<len(snap.nodes)))


def state(db,pid):
    with db.read() as c: return _state(Snapshot(c,pid),_build(c,pid),_intact(c,pid))


def advance(db,pid,body):
    from .activity import assert_bot_access
    if set(body)-{'job','cursor','limit'} or ('job' in body)!=('cursor' in body): raise validation('重建参数不正确。')
    limit=body.get('limit',12)
    if type(limit) is not int or not 1<=limit<=64: raise validation('每次处理 1 至 64 块。')
    with db.tx() as c:
        assert_bot_access(c,pid); snap=Snapshot(c,pid); row=_build(c,pid); total=len(snap.nodes)
        if 'job' in body:
            if not row or row['job']!=body['job'] or row['manifest']!=snap.manifest:
                raise ApiError('NAV_SOURCE_CHANGED','来源或任务已变化；请从当前来源开始重建。',status=409)
            if type(body['cursor']) is not int or body['cursor']!=row['cursor']:
                raise ApiError('NAV_CURSOR','进度已更新；刷新后再继续。',status=409)
        elif not row or row['manifest']!=snap.manifest:
            c.execute("INSERT INTO v4_navigation_builds(project_id,job,manifest,cursor) VALUES(?,?,?,0) ON CONFLICT(project_id) DO UPDATE SET job=excluded.job,manifest=excluded.manifest,cursor=0",(pid,new_id('nav'),snap.manifest))
            row=_build(c,pid)
        intact=_intact(c,pid); nodes=list(snap.nodes.values()); cursor=row['cursor']
        # 中断期间缓存也可能被清理；在已完成前缀中找到首个缺块，再推进一批。
        cursor=next((i for i,n in enumerate(nodes[:cursor]) if n['id'] not in intact),cursor)
        end=min(total,cursor+limit)
        for node in nodes[cursor:end]:
            if node['id'] in intact: continue
            raw=canonical_json(snap.render(node,c,pid))
            c.execute('INSERT OR REPLACE INTO v4_navigation_blocks VALUES(?,?,?,?)',(pid,node['id'],raw,sha256_text(raw)))
            intact.add(node['id'])
        if end==total:
            heads={k:n['id'] for k,n in snap.nodes.items()}
            c.execute('UPDATE v4_navigation_builds SET published=?,cursor=? WHERE project_id=?',(canonical_json(heads),end,pid))
            c.execute('DELETE FROM v4_navigation_blocks WHERE project_id=? AND id NOT IN (SELECT value FROM json_each(?))',(pid,canonical_json(heads)))
        else: c.execute('UPDATE v4_navigation_builds SET cursor=? WHERE project_id=?',(end,pid))
        return _state(snap,_build(c,pid),intact)


def query(conn,pid,before,args):
    offset=args.get('offset',0); nid=args.get('node'); mode=args.get('mode','children')
    if type(offset) is not int or offset<0 or mode not in ('children','references','prose') or (nid is not None and not isinstance(nid,str)):
        raise validation('导航分页或展开方式不正确。')
    snap=Snapshot(conn,pid,before); row=_build(conn,pid); heads=json.loads(row['published']) if row else {}
    def entry(n): return {k:n[k] for k in ('id','level','title','range')}
    if nid is None:
        # 章前任务只列当时完整可见、已发布且仍匹配的层；目录没有未来范围或全库统计。
        intact=_intact(conn,pid)
        valid=[n for n in reversed(snap.nodes.values()) if n['level']!='scene' and heads.get(n['key'])==n['id'] and n['id'] in intact]
        items=[entry(n) for n in valid[offset:offset+PAGE]]; total=len(valid)
        return dict(items=items,total=total,next_offset=offset+PAGE if offset+PAGE<total else None,navigation_only=True)
    node=snap.by_id.get(nid)
    if not node or heads.get(node['key'])!=nid: raise validation('摘要不存在、已过期或不在任务时点内。')
    block=conn.execute('SELECT body,digest FROM v4_navigation_blocks WHERE project_id=? AND id=?',(pid,nid)).fetchone()
    if not block or sha256_text(block['body'])!=block['digest']: raise validation('摘要块缺失或损坏，须重新构建。')
    result=json.loads(block['body'])
    if mode=='children':
        keys=node['children']; items=[entry(snap.nodes[k]) for k in keys[offset:offset+PAGE]]; total=len(keys); step=PAGE
    elif mode=='references':
        keys=node['refs']; items=[snap.reference(k) for k in keys[offset:offset+PAGE]]; total=len(keys); step=PAGE
    else:
        src=node['source']
        if not src: raise validation('请展开到场景后按字符位置读原文。')
        total=src['end']-src['start']; step=2000; start=src['start']+min(offset,total); end=min(src['end'],start+step)
        items=[dict(text=snap.texts[src['chapter_id']][start:end],start=start,end=end)] if start<end else []
    return dict(node=result,items=items,total=total,next_offset=offset+step if offset+step<total else None,navigation_only=True)

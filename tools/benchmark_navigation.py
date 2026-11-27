"""S6 本地容量基准；只在全新目录创建合成数据库，不调用模型。"""
import argparse
import json
import math
import multiprocessing
import platform
import sqlite3
import statistics
import sys
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from novel_studio import repo
from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.util import sha256_text, utc_now
from novel_studio.v2 import extract_v2, long_memory, memory_v2, navigation
from tools.memory_corpus.generate import build_corpus, load_script


def offline(event, args):
    if event.startswith('socket.') and event != 'socket.__new__':
        raise RuntimeError('S6 capacity benchmark forbids network access: ' + event)


def check(value, message):
    if not value:
        raise ValueError(message)


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def timed(fn, *args, **kwargs):
    start = perf_counter()
    result = fn(*args, **kwargs)
    return result, perf_counter() - start


def metrics(values):
    return dict(samples=len(values), p50_ms=statistics.median(values)*1000,
                p95_ms=sorted(values)[math.ceil(len(values)*.95)-1]*1000, max_ms=max(values)*1000)


def marker(n, scene, rev=1):
    return f'潮尺规约：S6C{n:03}S{scene}R{rev}。'


def fixture(c,pid,ch):
    n, text = ch['chapter'], ch['text']
    cid = f'capacity-{n}'
    anchors = []
    for span in ch['scenes']:
        s = span['scene']; q = marker(n,s); pos = span['end']-60
        anchors.append((s,q,pos)); text = text[:pos]+q+text[pos+len(q):]
    now = utc_now(); digest = sha256_text(text)
    row = dict(id=cid,project_id=pid,number=n,title=ch['title'],plan='',content=text,annotations='',
               revision=1,draft_hash=digest,status='committed',committed_revision=1,committed_hash=digest,
               extraction='partial',extraction_confirmed=False,needs_review=False,committed_at=now,updated_at=now)
    repo.insert_chapter(c,row)
    repo.insert_version(c,dict(row,id=f'{cid}-r1',chapter_id=cid,content_hash=digest,world_revision=0,created_at=now))
    src = extract_v2.chapter_source(c,pid,cid)
    for s,q,pos in anchors:
        source = extract_v2.source_for(src,dict(evidence=q,start=pos,end=pos+len(q)))
        rid = memory_v2.insert_record(c,pid,'world_rule',source=source,narrative_pos=(n,s),payload=dict(rule=q,origin='prose'),
                                      confirmation_status='confirmed',extraction_version='synthetic-capacity-v1')
        c.execute("UPDATE v4_memory_records SET invalidation_status='valid' WHERE id=?",(rid,))


def db_size(db):
    db.checkpoint()
    return db.path.stat().st_size


def seed_partial(folder, tier):
    sys.addaudithook(offline)
    book = build_corpus(load_script(),tier=tier); service = Service(folder/'db'); db = service.db
    try:
        pid = service.create_project({'title':'S6 本地容量 '+tier})['id']
        with db.tx() as c:
            for ch in book['chapters']: fixture(c,pid,ch)
            chars = c.execute('SELECT sum(length(content)) FROM chapters WHERE project_id=?',(pid,)).fetchone()[0]
        check(chars==book['characters'], 'fixture changed length')
        initial_bytes = db_size(db)
        index, elapsed = timed(long_memory.rebuild,db,pid); indexed_bytes = db_size(db)
        state, first = timed(navigation.advance,db,pid,{})
        check(state['cursor']==12 and state['root'] is None and state['valid']==0, 'partial root published')
        dump(folder/'checkpoint.json',dict(pid=pid,state=state,first_s=first,chapters=len(book['chapters']),characters=chars,
             index_s=elapsed,indexed=index['indexed_sources'],documents=index['document_count'],
             fixture_db_bytes=initial_bytes,indexed_db_bytes=indexed_bytes))
    finally:
        service.close()


def finish(db,pid,state,elapsed):
    calls = 1
    while state['root'] is None:
        previous = state['cursor']; job = state['job']
        state, delta = timed(navigation.advance,db,pid,dict(job=job,cursor=previous))
        check(state['job']==job and previous<state['cursor']<=previous+12, 'cursor did not advance in the same job')
        calls += 1; elapsed += delta
    check(state['valid']==state['total']==state['cursor'], 'incomplete publication')
    with db.read() as c:
        count = c.execute('SELECT count(*) FROM v4_navigation_blocks WHERE project_id=?',(pid,)).fetchone()[0]
    check(count==state['valid'], 'extra or missing blocks after publication')
    return state,calls,elapsed


def query(db,pid,node=None,mode='children',offset=0):
    with db.read() as c:
        return navigation.query(c,pid,None,dict(node=node,mode=mode,offset=offset))


def rewrite(db,pid,n):
    cid=f'capacity-{n}'
    with db.tx() as c:
        row=dict(repo.get_version_row(c,cid,1)); text=row['content'].replace(marker(n,4),marker(n,4,2))
        check(text!=row['content'], 'missing rewrite target'); h=sha256_text(text)
        repo.insert_version(c,dict(row,id=cid+'-r2',revision=2,content=text,content_hash=h,created_at=utc_now()))
        c.execute('UPDATE chapters SET content=?,draft_hash=?,committed_hash=?,revision=2,committed_revision=2 WHERE project_id=? AND id=?',
                  (text,h,h,pid,cid))


def verify_tier(folder,tier):
    folder.mkdir(); worker=multiprocessing.get_context('spawn').Process(target=seed_partial,args=(folder,tier))
    worker.start(); worker.join(); check(worker.exitcode==0, 'fixture worker failed')
    info=json.loads((folder/'checkpoint.json').read_text(encoding='utf-8')); pid=info['pid']; n=info['chapters']
    start=perf_counter(); service=Service(folder/'db'); db=service.db
    try:
        state=navigation.state(db,pid); reopen=perf_counter()-start
        check(state==info['state'], 'persisted state changed on reopen')
        state,calls,build_s=finish(db,pid,state,info['first_s']); built_bytes=db_size(db)
        root=state['root']; check(state['total']==5*n+2, 'unexpected scene or chapter coverage')
        root_view=query(db,pid,root); check(root_view['node']['counts']=={'world_rule':4*n},'missing scene records')
        nav_times=[]; paths=[]; fts_times=[]; raw=[]; nav_hits=fts_hits=0
        for i in range(60):
            chapter=1+i*(n-1)//59; s=1+i%4; q=marker(chapter,s); anchor=1250*s-60
            t=perf_counter(); found=long_memory.search(db,pid,query=q,chapter=n,limit=10)
            fts_ok=False
            for hit in found['items']:
                if hit['chapter_number']!=chapter: continue
                doc=long_memory.read(db,pid,hit['id'],chapter=n)['document']; src=doc['reference']; rel=anchor-src['start']
                if src['revision']==1 and rel>=0 and doc['text'][rel:rel+len(q)]==q:
                    fts_ok=True; break
            fts_times.append(perf_counter()-t); fts_hits+=fts_ok
            def step(*args):
                result,delta=timed(query,db,pid,*args); nav_times.append(delta); return result
            t=perf_counter(); sec=step(root)['items'][0]['id']; offset=(chapter-1)//12*12
            ch=step(sec,'children',offset)['items'][(chapter-1)%12]['id']; scene=step(ch)['items'][s-1]['id']
            ref=step(scene,'references')['items']; page=step(scene,'prose')['items'][0]; rel=anchor-page['start']
            nav_ok=(len(ref)==1 and ref[0]['quote']==q and ref[0]['source']==dict(chapter_id=f'capacity-{chapter}',revision=1,start=anchor,end=anchor+len(q))
                    and page['text'][rel:rel+len(q)]==q)
            paths.append(perf_counter()-t); nav_hits+=nav_ok
            raw.append(dict(chapter=chapter,scene=s,fts_hit=fts_ok,nav_hit=nav_ok,fts_s=fts_times[-1],nav_path_s=paths[-1],nav_requests_s=nav_times[-5:]))
            if i==0: first_ch=ch
        dump(folder/'query-samples.json',raw)
        rewrite(db,pid,n)
        check(navigation.state(db,pid)['root'] is None,'old root remained valid after rewrite')
        for stale in (root,scene):
            try: query(db,pid,stale)
            except ApiError: pass
            else: raise ValueError('old source still readable')
        check(query(db,pid,first_ch)['node']['id']==first_ch,'unrelated chapter invalidated')
        query_id=f'S6C{n:03}S4R1'; new_id=f'S6C{n:03}S4R2'
        check(not long_memory.search(db,pid,query=query_id)['items'],'old FTS entry still visible')
        reindex,index_delta=timed(long_memory.rebuild,db,pid); check(reindex['processed_sources']==1,'expected one changed source')
        check(long_memory.search(db,pid,query=new_id)['items'][0]['chapter_number']==n,'new FTS entry missing')
        partial,delta=timed(navigation.advance,db,pid,{}); new,new_calls,rebuild_s=finish(db,pid,partial,delta)
        book=query(db,pid,new['root']); sec=book['items'][0]['id']; last=query(db,pid,sec,offset=(n-1)//12*12)['items'][-1]['id']
        last_scene=query(db,pid,last)['items'][-1]['id']; prose=query(db,pid,last_scene,'prose')
        check(new['root']!=root and prose['node']['source']['revision']==2 and marker(n,4,2) in prose['items'][0]['text'] and
              not query(db,pid,last_scene,'references')['items'] and book['node']['counts']=={'world_rule':4*(n-1)},'invalid revision or old confirmations republished')
        fq=metrics(fts_times); nq=metrics(nav_times)
        gates=dict(index=info['index_s']<=30, reindex=index_delta<=30, build=build_s<=30,rebuild=rebuild_s<=30,
                   search_p95=fq['p95_ms']<=500,nav_p95=nq['p95_ms']<=500,fts_hits=fts_hits==60,nav_hits=nav_hits==60,
                   coverage=info['indexed']==n and info['characters']==5000*n)
        return dict(tier=tier,chapters=n,characters=info['characters'],indexed=info['indexed'],documents=info['documents'],
                    records_before=4*n,valid_blocks=state['valid'],batches=calls,rebuild_batches=new_calls,initial_cursor=info['state']['cursor'],
                    index_s=info['index_s'],build_s=build_s,reopen_and_state_s=reopen,rebuild_s=rebuild_s,reindex_s=index_delta,
                    fixture_db_bytes=info['fixture_db_bytes'],indexed_db_bytes=info['indexed_db_bytes'],built_db_bytes=built_bytes,
                    fts_hits=fts_hits,nav_hits=nav_hits,fts=fq,nav_requests=nq,nav_paths=metrics(paths),checks=gates,passed=all(gates.values()))
    finally:
        service.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--output',type=Path,required=True); args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False); sys.addaudithook(offline)
    result=dict(python=platform.python_version(),sqlite=sqlite3.sqlite_version,platform=sys.platform,model_calls=0,
                index_version=long_memory.INDEX_VERSION,nav_version=navigation.VERSION,limits='docs/S6_CAPACITY.md',tiers=[])
    for tier in ('500k','1m'):
        try: row=verify_tier(args.output/tier,tier)
        except Exception as exc:
            import traceback
            traceback.print_exc(); row=dict(tier=tier,passed=False,error=str(exc))
        result['tiers'].append(row); dump(args.output/'result.json',result); print(json.dumps(row,ensure_ascii=False),flush=True)
    return 0 if all(t['passed'] for t in result['tiers']) else 1


if __name__=='__main__':
    sys.exit(main())

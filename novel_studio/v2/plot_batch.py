"""送签只看有效前缀。快照文件先就绪，正文、批次和正式指针同事务发布。"""
import json
from .. import memory, repo
from ..errors import validation
from ..util import chapter_payload_hash, new_id, request_hash, utc_now, canonical_json, sha256_text
from . import plot_store as dbs, attribution
from .plot_store import stop, string


def versions(service,c,s,count):
    pid=s['pid']
    values=service._replay_versions(c,pid,'',None)
    if s.get('replace'):
        values=values[:s['drafts'][0]['number']-1]
    people=repo.project_payload(repo.get_project_row(c,pid))['characters']
    for d in s['drafts'][:count]:
        a=d['attribution']
        text=d['content']
        item={k:d[k] for k in ['chapter_id','title','revision','content','number','plan']}
        item.update(project_id=pid,annotations='',content_hash=chapter_payload_hash(d['title'],d['plan'],text,''),
            extraction='partial',extraction_confirmed=False,world_revision=s['base']['world']+1,
            dialogue_attributions=attribution.memory_records(text,a,people),dialogue_issues=attribution.issues(text,a,d['number']),
            dialogue_coverage=a.get('coverage',{}))
        if d['number']!=len(values)+1 or d['candidate']!=s['candidate']:
            stop('送签章次不连续或候选不一致。')
        values.append(item)
    return values


def report(service,values):
    from ..service import normalize_issues, _normalized_verdict, _has_blocking
    v=values[-1]
    with memory.staging_for_check(service.data_dir,values) as (vault,_):
        raw=memory.check_with_dialogue(vault,v['number'],values)
    issues=normalize_issues(raw.get('issues'),v['number'])
    verdict=_normalized_verdict(raw.get('verdict'),issues)
    if _has_blocking(issues):
        stop(f"第{v['number']}章有阻断问题，请先修订。",'PLOT_BLOCKED')
    return dict(issues=issues,verdict=verdict,coverage=raw.get('coverage',{}),extraction=raw.get('extraction') or v['extraction'])


def prepare(plot,c,s,count=None):
    dbs.check(c,s)
    count=len(s['drafts']) if count is None else count
    if s.get('replace') and count!=len(s['drafts']):
        stop('修订须对原批次整组复核。')
    if type(count) is not int or not 1<=count<=len(s['drafts']):
        raise validation('只能选连续前缀。')
    service=plot.v2.service
    values=versions(service,c,s,count)
    items=[]
    for i,v in enumerate(values[-count:]):
        check=report(service,values[:v['number']])
        items.append(dict(id=s['drafts'][i]['id'],chapter_id=v['chapter_id'],check_id=new_id('chk'),revision=v['revision'],
                          number=v['number'],title=v['title'],hash=v['content_hash'],check=check))
    obj=dict(id=new_id('batch'),pid=s['pid'],source=s['source'],candidate=s['candidate'],base=s['base']['hash'],
             items=items,reviews=request_hash(s['reviews']),ack=any(x['check']['verdict']!='clean' for x in items))
    s.update(manifest=dict(obj,hash=request_hash(obj)),phase='awaiting_signature',error='')


def confirm_speaker(plot,c,s,b):
    """只修订清单中的对白归属；模型交付、正文和知情引文保留原样。"""
    m=s['manifest']
    if not m or b.get('confirm') is not True or b.get('manifest')!=m['hash']:
        stop('请核对当前送签清单并明确确认说话人。')
    draft=next((d for d in s['drafts'][:len(m['items'])] if d['id']==b.get('draft')),None)
    if not draft or draft['chapter_id'] in s.get('frozen',[]) or draft['candidate']!=s['candidate']:
        stop('这份章稿不在当前待签范围。')
    text=draft['content']
    binding=draft['attribution']
    if binding['content_hash']!=sha256_text(text):
        stop('正文与对白记录版本不一致。')
    record=next((r for r in binding['records'] if r['id']==b.get('quote_id')),None)
    if not record or record['channel']!='speech' or record['status']=='anonymous':
        stop('请选择本章需要复核的对白。')
    # 重复台词按原始位置及相邻段落核验，不能用全局文本替换或沿用旧人物编号。
    if not any(all(x[k]==record[k] for k in ('start','end','utterance','context_hash'))
               for x in attribution.scan(text)):
        stop('对白原句或上下文已变，请重新核对。')
    people=repo.project_payload(repo.get_project_row(c,s['pid']))['characters']
    person=next((p for p in s['cast'] if p['id']==b.get('speaker_id')),None)
    if not person or not any(p['name']==person['name'] and p['id']==person['id'] for p in people):
        stop('说话人须在规划和作品人物表中匹配。')
    record.update(speaker=person['name'],speaker_id=person['id'],status='attributed',
                  review_state='reviewed',author_reviewed=True)
    draft['attribution']=attribution.package(text,binding['records'])
    verified=attribution.memory_records(text,draft['attribution'],people)
    if not any(x['start']==record['start'] and x['speaker_id']==person['id'] for x in verified):
        stop('说话人身份不唯一，请核对作品人物表。')
    prepare(plot,c,s,len(m['items']))


def verify(c,s,b):
    dbs.expected(s,b)
    dbs.ready(c,s['pid'])
    base=dbs.check(c,s)
    m=s.get('manifest')
    if not s['enabled'] or s['phase']!='awaiting_signature' or not m or b.get('confirm') is not True:
        stop('需要明确签收送签清单。')
    if (m['hash']!=request_hash({k:v for k,v in m.items() if k!='hash'}) or b.get('manifest')!=m['hash'] or
            b.get('batch')!=m['id'] or base['hash']!=m['base'] or base['world']!=s['base']['world'] or
            b.get('numbers')!=[x['number'] for x in m['items']] or b.get('checks')!=[x['check_id'] for x in m['items']] or
            m['candidate']!=s['candidate'] or m['source']!=s['source'] or request_hash(s['reviews'])!=m['reviews']):
        stop('清单、章次或依据已变化，请重查。')
    if m['ack']:
        if b.get('ack') is not True:
            stop('请确认检查覆盖不足或疑点。')
        string(b.get('reason'),'确认理由',2000)
    return m


def write_one(c,s,v,x,now,key,b):
    d=next(r for r in s['drafts'] if r['chapter_id']==v['chapter_id'])
    pid=s['pid']
    cid=v['chapter_id']
    ck=x['check_id']
    commit_id=new_id('cmt')
    if s.get('replace'):
        original=s['replace'][cid]
        changed=c.execute('UPDATE chapters SET title=?,plan=?,content=?,revision=?,draft_hash=?,updated_at=? '
                          'WHERE project_id=? AND id=? AND revision=? AND committed_hash=? AND annotations=?',
                          (v['title'],v['plan'],v['content'],v['revision'],v['content_hash'],now,pid,cid,original['revision'],original['hash'],''))
        if not changed.rowcount:
            stop('待改签的原始版本已变化。')
    else:
        repo.insert_chapter(c,dict(v,id=cid,draft_hash=v['content_hash'],status='draft',needs_review=False,updated_at=now))
    attribution.bind(c,pid,cid,v['revision'],v['content'],artifact=dict(id=d['id'],review=dict(attribution=d['attribution'])))
    repo.insert_check(c,dict(v,**{k:w for k,w in x['check'].items() if k!='extraction'},id=ck,world_revision=s['base']['world'],created_at=now))
    repo.insert_version(c,dict(v,id=new_id('ver'),check_id=ck,commit_id=None,created_at=now))
    c.execute("UPDATE chapters SET status='committed',committed_revision=?,committed_hash=?,committed_at=?,needs_review=0 WHERE id=?",(v['revision'],v['content_hash'],now,cid))
    repo.insert_commit(c,dict(v,id=commit_id,chapter_number=v['number'],check_id=ck,affected_chapters=[],
        idempotency_key='plot:'+key+':'+cid,request_hash=request_hash(b),acknowledge_insufficient=x['check']['verdict']!='clean',
        acknowledgement_reason=b.get('reason',''),response=dict(batch=b['batch'],number=v['number'],world_revision=v['world_revision']),created_at=now))


def settle(c,s,m,values):
    # 只认可有效签收原文中的原句；没有证据的得失不入实账。
    for i,e in enumerate(s['target']['effects'],1):
        evidence=s['effects'].get(str(i))
        if evidence and evidence['position']>len(m['items']):
            continue
        key=request_hash([e[k] for k in ('trade','person','effect')])
        status='待定'
        if evidence:
            v=values[evidence['position']-1]
            if v['content'].startswith(evidence['quote'],evidence['offset']):
                status='已证实'
                evidence=dict(evidence,chapter=v['number'],hash=v['content_hash'])
        c.execute('INSERT INTO plot_ledger VALUES(?,?,?,?)',(s['pid'],m['id'],key,canonical_json(dict(e,status=status,evidence=evidence))))
    prior=s.get('partial_bridge',[])
    s['bridge']=prior+[dict(number=v['number'],hash=v['content_hash'],text=v['content']) for v in values]
    s['partial_bridge']=s['bridge'] if len(values)<len(s['drafts']) else []


def sign(plot,pid,b):
    key=string(b.get('key'),'签收请求编号',128)
    digest=request_hash({k:v for k,v in b.items() if k!='key'})
    service=plot.v2.service
    with plot.lock,service._commit_lock:
        with plot.db.tx() as c:
            other=c.execute('SELECT manifest FROM plot_keys WHERE pid=? AND key=?',(pid,key)).fetchone()
            if other and other[0]!=b.get('manifest'):
                stop('签收编号已用于另一清单。')
            if not isinstance(b.get('manifest'),str):
                raise validation('缺少清单摘要。')
            old=c.execute('SELECT * FROM plot_batches WHERE pid=? AND (idem=? OR manifest=?)',(pid,key,b['manifest'])).fetchall()
            if old:
                if len(old)!=1 or json.loads(old[0]['receipt'])['request']!=digest:
                    stop('重复请求与原清单或确认不一致。')
                c.execute('INSERT OR IGNORE INTO plot_keys VALUES(?,?,?)',(pid,key,b['manifest']))
                return dict(plot.state(pid),receipt=json.loads(old[0]['receipt']))
            s=dbs.read(c,pid)
            m=verify(c,s,b)
            count=len(m['items'])
            values=versions(service,c,s,count)
        for v,x in zip(values[-count:],m['items']):
            checked=report(service,values[:v['number']])
            if v['content_hash']!=x['hash'] or any(checked[k]!=x['check'][k] for k in ('verdict','issues')):
                stop('正文或重放检查发生变化。')
        world=s['base']['world']+1
        now=utc_now()
        with memory.staging(service.data_dir,values,purpose='plot') as (vault,_):
            published=memory.publish(vault,service.data_dir,pid,world)
        try:
            with plot.db.tx() as c:
                # 另一进程可在隔离重放期间完成同一清单。先取回执，再检查是否过期。
                existing=c.execute('SELECT receipt FROM plot_batches WHERE pid=? AND manifest=?',(pid,m['hash'])).fetchone()
                if existing:
                    prior=json.loads(existing['receipt'])
                    other=c.execute('SELECT manifest FROM plot_keys WHERE pid=? AND key=?',(pid,key)).fetchone()
                    if prior['request']!=digest or (other and other[0]!=m['hash']):
                        stop('重复请求与原清单或确认不一致。')
                    c.execute('INSERT OR IGNORE INTO plot_keys VALUES(?,?,?)',(pid,key,m['hash']))
                    memory.resolve(service.data_dir,published).unlink(missing_ok=True)
                    return dict(plot.state(pid),receipt=prior)
                s=dbs.read(c,pid)
                verify(c,s,b)
                for v,x in zip(values[-count:],m['items']):
                    write_one(c,s,v,x,now,key,b)
                c.execute('UPDATE projects SET world_revision=?,memory_path=?,memory_world_revision=?,updated_at=? WHERE id=?',(world,published,world,now,pid))
                receipt=dict(batch=m['id'],request=digest,world=world,numbers=b['numbers'],manifest=m['hash'],created=now)
                postdata=dict(index='pending',extract=[dict(chapter=v['chapter_id'],revision=v['revision'],status='pending') for v in values[-count:]])
                c.execute('INSERT INTO plot_batches VALUES(?,?,?,?,?,?,?,?)',(m['id'],pid,s['source'],m['hash'],key,canonical_json(receipt),canonical_json(postdata),now))
                c.execute('INSERT INTO plot_keys VALUES(?,?,?)',(pid,key,m['hash']))
                if s.get('replace'):
                    c.execute('UPDATE plot_archive SET active=0 WHERE pid=? AND batch=?',(pid,s['replaces']))
                    c.execute('UPDATE chapters SET needs_review=1 WHERE project_id=? AND number>? AND committed_revision IS NOT NULL',(pid,values[-1]['number']))
                c.execute('INSERT INTO plot_archive VALUES(?,?,?,1)',(pid,m['id'],canonical_json(s)))
                settle(c,s,m,values[-count:])
                s.update(phase='signed',receipt=receipt,post=postdata,base=dbs.snapshot(c,pid),manifest=None)
                s['frozen']=s.get('frozen',[])+[x['chapter_id'] for x in m['items']]
                if s['base']['pending']:
                    s.update(phase='review_tail',error='改签已完成，后续章节需要依次复核。',bridge=None)
                if count<len(s['drafts']):
                    s.update(phase='paused',drafts=s['drafts'][count:],stage='check_prose',error='前缀已签收，继续复核剩余章节。')
                dbs.save(c,s,'signed',dict(receipt=receipt,manifest=m,reason=b.get('reason','')))
        except BaseException:
            memory.resolve(service.data_dir,published).unlink(missing_ok=True)
            raise
    try:
        return post(plot,pid,dict(version=s['version']))
    except Exception:
        # 已提交，调用方可凭原回执恢复待办，不可将索引失败误报为整批失败。
        return plot.state(pid)


def post(plot,pid,b):
    from .long_memory import sync_after_commit
    with plot.lock:
        with plot.db.read() as c:
            s=dbs.read(c,pid)
            dbs.expected(s,b)
            dbs.check(c,s)
            if not s.get('post') or s['phase'] not in ('signed','paused','review_tail'):
                stop('没有可恢复的签后工作。')
        data=s['post']
        if data['index']!='done':
            try:
                data['index']='failed' if sync_after_commit(plot.db,pid) else 'done'
            except Exception:
                data['index']='failed'
        for row in data['extract']:
            if row['status']=='done':
                continue
            if row.get('job_id'):
                with plot.db.read() as c:
                    job=c.execute('SELECT status FROM v2_steward_jobs WHERE id=?',(row['job_id'],)).fetchone()
                if job and job[0]=='completed':
                    row['status']='done'
                    continue
                break
            try:
                result=plot.v2.steward.extract_v2.start(dict(project_id=pid,chapter_id=row['chapter'],expected_revision=row['revision']),after_commit=True)
                row.update(status=result.get('status'),reason=result.get('reason'),job_id=result.get('job_id'))
            except Exception as exc:
                row.update(status='waiting',reason=getattr(exc,'code','EXTRACT_DISPATCH_FAILED'))
            if row.get('job_id') or row['status']!='waiting':
                break
        with plot.db.tx() as c:
            c.execute('UPDATE plot_batches SET post=? WHERE id=?',(canonical_json(data),s['receipt']['batch']))
            dbs.save(c,s,'post',data)
        return plot.state(pid)


def revision(c,s,b):
    """已签稿在候选区另开版本。只有显式改签才替换指针。"""
    if b.get('confirm') is not True or not isinstance(b.get('batch'),str):
        stop('请确认修订原批次。')
    row=c.execute('SELECT state FROM plot_archive WHERE pid=? AND batch=? AND active=1',(s['pid'],b['batch'])).fetchone()
    if not row:
        stop('该批次已失效。')
    prior=json.loads(row[0])
    items=prior['manifest']['items']
    base=s['base']
    if items[0]['number']>len(base['prefix'])+1:
        stop('请先复核较早的断点。')
    replace={x['chapter_id']:x for x in items}
    for cid,x in replace.items():
        chapter=repo.get_chapter_row(c,s['pid'],cid)
        if chapter['committed_hash']!=x['hash'] or chapter['revision']!=x['revision']:
            stop('当前章版本已经变化，不能使用旧清单。')
    source=request_hash([base['hash'],prior['source'],b['batch']])
    seq=[x for x in prior['scenes'] if x['chapter_id'] in replace]
    drafts=prior['drafts'][:len(items)]
    for draft in drafts:
        draft.update(id=new_id('draft'),revision=draft['revision']+1)
    prior.update(version=s['version'],phase='paused',source=source,id=new_id('plot'),base=base,
                 permit=new_id('permit'),stage='check_prose',cursor=0,scenes=seq,drafts=drafts,
                 manifest=None,replace=replace,replaces=b['batch'],frozen=[],partial_bridge=[],
                 reviews=[],check_pass=0,repairs={},used=0,error='修订工作稿，原签收本仍生效。')
    prior.pop('post',None)
    prior.pop('receipt',None)
    # 只对该批次的签收原件重建授权；改签前文后须从目前有效前缀重新核对。
    if items[0]['number']>1:
        signed,_=repo.committed_sources(c,s['pid'],before=items[0]['number'])
        prior['start']=[dict(number=v['number'],hash=v['content_hash'],text=v['content']) for v in signed]
    from .plot_context import writer
    for scene in seq:
        original=scene['artifacts']
        scene['artifacts']={}
        packet,_,_=writer(prior,scene,'skeleton')
        scene['artifacts']=original
        for a in original.values():
            a['scope']=packet.receipt
    s.clear()
    s.update(prior)

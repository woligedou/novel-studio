"""每部作品同一时间仅一个区间、一个出站尝试。重启不隐式续费。"""
import json
import threading
from .. import repo
from ..util import canonical_json, new_id, request_hash, utc_now
from ..errors import ApiError, validation
from . import plot_store as dbs, plot_plan as plan, plot_flow as flow, plot_context as ctx, prompts, store
from .plot_store import stop, string


class PlotService:
    def __init__(self,v2):
        self.v2,self.db=v2,v2.db
        self.lock=threading.RLock()
        self.workers={}
        self.closing=False
        with self.db.tx() as c:
            for row in c.execute('SELECT state FROM plot_work').fetchall():
                s=json.loads(row[0])
                if s['phase']=='running':
                    self.interrupt(c,s,'服务重启')

    @staticmethod
    def interrupt(c,s,msg):
        active=c.execute("SELECT * FROM plot_attempts WHERE pid=? AND status='sending'",(s['pid'],)).fetchall()
        for row in active:
            store.update_log(c,row['log_id'],status='failed',error=msg+'，发送结果未知')
            c.execute("UPDATE plot_attempts SET status='unknown' WHERE id=?",(row['id'],))
        s.update(phase='unknown' if active else 'paused',error=msg+('，结果未知，请核对后明确重试。' if active else '，可从当前步骤继续。'))
        dbs.save(c,s,'interrupt')

    def close(self):
        with self.lock:
            self.closing=True
            workers=list(self.workers.values())
            for _,ev in workers:
                ev.set()
            with self.db.tx() as c:
                for pid in self.workers:
                    s=dbs.read(c,pid)
                    if s['phase']=='running':
                        self.interrupt(c,s,'服务停止')
        for th,_ in workers:
            th.join(1)

    def extracted(self,pid,jid):
        from .plot_batch import post
        with self.lock:
            if self.closing:
                return
            with self.db.read() as c:
                s=dbs.read(c,pid)
            if s.get('enabled') and any(x.get('job_id')==jid for x in s.get('post',{}).get('extract',[])):
                post(self,pid,dict(version=s['version']))

    def state(self,pid):
        with self.db.read() as c:
            s=dbs.read(c,pid)
            current=dbs.snapshot(c,pid)
            s['preview']=current
            # 只给作者提示本次规划中尚未匹配的人物，绝不把整部作品的人物表带入投影。
            people=repo.project_payload(repo.get_project_row(c,pid))['characters']
            def unlinked(cast):
                if not isinstance(cast,list):
                    return []
                return [p['name'] for p in cast if isinstance(p,dict) and isinstance(p.get('name'),str)
                        and [r.get('id') for r in people if r.get('name')==p['name'] or r.get('id')==p['name']]!=[p.get('id')]]
            s['unlinked_cast']=unlinked(s.get('cast'))
            if s.get('proposal'):
                proposed=s['proposal'].get('targets',[])
                old=s.get('plan',{}).get('targets',[])
                diff=[i+1 for i in range(max(len(old),len(proposed))) if i>=len(old) or i>=len(proposed) or old[i]!=proposed[i]]
                s['impact']=dict(sections=diff,unlinked_cast=unlinked(s['proposal'].get('cast')),
                                 clues=len(s['proposal'].get('clues') or []) if isinstance(s['proposal'].get('clues'),list) else 0,
                                 drafts=[d['number'] for d in s.get('drafts',[]) if d['chapter_id'] not in s.get('frozen',[])],
                                 missing=[i+1 for i,t in enumerate(proposed) if not t.get('disclosures')])
            s['stale']=bool(s.get('base') and current['hash']!=s['base']['hash'])
            s['attempts']=[dict(r) for r in c.execute('SELECT id,stage,status,log_id,created FROM plot_attempts WHERE pid=? AND run=? ORDER BY rowid DESC LIMIT 100',(pid,s.get('id')))]
            s['events']=[dict(r) for r in c.execute('SELECT version,event,created FROM plot_history WHERE pid=? ORDER BY version DESC LIMIT 40',(pid,))]
            s['batches']=[dict(json.loads(r[0]),active=bool(r[1])) for r in c.execute(
                'SELECT b.receipt,a.active FROM plot_batches b JOIN plot_archive a ON a.batch=b.id WHERE b.pid=? ORDER BY b.rowid',(pid,))]
            ledger={}
            for row in c.execute('SELECT l.effect,l.record FROM plot_ledger l JOIN plot_archive a ON a.batch=l.batch WHERE l.pid=? AND a.active=1 ORDER BY l.rowid',(pid,)):
                x=json.loads(row[1])
                evidence=x.get('evidence')
                if evidence and not any(v['hash']==evidence['hash'] for v in current['prefix']):
                    continue
                if row[0] not in ledger or evidence:
                    ledger[row[0]]=x
            s['ledger']=list(ledger.values())
            return s

    def command(self,pid,b):
        op=string(b.get('action'),'操作',40)
        if op=='sign':
            from .plot_batch import sign
            return sign(self,pid,b)
        if op=='post':
            from .plot_batch import post
            return post(self,pid,b)
        with self.lock:
            if self.closing:
                stop('服务关闭中。')
            with self.db.tx() as c:
                s=dbs.read(c,pid)
                dbs.expected(s,b)
                if op=='pause' and s['phase']=='running':
                    if pid in self.workers:
                        self.workers[pid][1].set()
                    self.interrupt(c,s,'作者暂停')
                else:
                    if s['phase']=='running' or (pid in self.workers and self.workers[pid][0].is_alive()):
                        stop('上次请求尚未结束，请稍后操作。')
                    dbs.ready(c,pid)
                    before=json.loads(canonical_json(s)) if op in ('plan','lock','disable','edit','next','revise') else None
                    self.change(c,s,op,b)
                    # 规划版本、工作采用及修订历史独立保留，禁止将历史整包送入模型。
                    detail={'choices':s.get('choices',[])}
                    if op=='confirm_speaker':
                        detail['dialogue']={k:b[k] for k in ('manifest','draft','quote_id','speaker_id')}
                    if op=='lock':
                        detail['decisions']=[dict(step=label,value=value,actor='author') for label,value in zip(plan.STEPS,s['plan']['answers'])]
                        detail['approved']=s['plan']
                    if op in ('plan','lock','disable','edit','next','revise'):
                        detail['previous']=before
                    dbs.save(c,s,op,detail)
            if s['phase']=='running':
                ev=threading.Event()
                th=threading.Thread(target=self.execute,args=(pid,ev),daemon=True,name='plot-interval')
                self.workers[pid]=(th,ev)
                th.start()
            return self.state(pid)

    def change(self,c,s,op,b):
        phase=s['phase']
        pid=s['pid']
        if op=='suggest' and not s['enabled'] and phase=='off':
            if b.get('confirm') is not True:
                stop('请确认向主编发送意图和规划文字。')
            draft=b.get('plan')
            if not isinstance(draft,dict) or not isinstance(draft.get('answers'),list) or len(draft['answers'])!=7:
                raise validation('请先输入导演意图。')
            # 本地保留完整草案直到拟稿成功；chief_request 只取七项文字和起点。
            draft={'start':'','targets':[dict(goal='',constraints='')],**draft}
            plan.check_draft(draft)
            string(draft['answers'][0],'导演意图')
            for a in draft['answers'][1:]:
                if a:
                    string(a,'规划文字')
            if draft['start']:
                string(draft['start'],'起点')
            base=dbs.snapshot(c,pid)
            s.update(proposal=draft,base=base,source=request_hash([base,draft]),permit=new_id('permit'),
                     interval='规划',id=new_id('plan'),stage='suggest',phase='running',used=0,limit=1,error='',
                     choices=[],attempt=None,route_id=None,candidate=None)
            s.pop('proposal_hash',None)
            return
        if op=='plan':
            draft=b.get('plan')
            plan.check_draft(draft)
            if not s['enabled']:
                s.update(phase='off',error='')
            s.update(proposal=draft,proposal_hash=request_hash(draft),preview_hash=dbs.snapshot(c,pid)['hash'])
            return
        if op=='disable' and s['enabled'] and b.get('confirm') is True:
            if phase=='review_tail' or (s.get('partial_bridge') and phase!='signed'):
                stop('有部分签收或待复核断点，先处理本批次。')
            s.update(enabled=False,phase='off',manifest=None)
            return
        if op=='lock' and s.get('proposal'):
            if s.get('partial_bridge') and phase!='signed':
                stop('该节已签部分章节，请先完成剩余复核。')
            base=dbs.snapshot(c,pid)
            if b.get('plan_hash')!=s['proposal_hash'] or b.get('base')!=base['hash'] or s['preview_hash']!=base['hash'] or b.get('confirm') is not True:
                stop('请预览并确认当前规划和签收前缀。')
            if base['unmatched'] or base['pending'] or [x['number'] for x in base['prefix']]!=list(range(1,base['count']+1)):
                stop('旧作品有未签、待复核或不连续章节，请先处理。')
            approved=plan.validate(s['proposal'])
            version=s['version']
            s.clear()
            s.update(pid=pid,version=version,enabled=True,plan=approved,base=base)
            plan.begin(s,0)
            return
        if not s['enabled']:
            stop('请先锁定区间。')
        dbs.check(c,s)
        if op=='revise' and phase in ('signed','review_tail'):
            from .plot_batch import revision
            revision(c,s,b)
            return
        if op=='start' and phase=='ready':
            mode=b.get('mode','auto')
            if mode not in ('auto','route','candidate'):
                raise validation('未知选路方式。')
            s.update(mode=mode,assist=b.get('assist') is True,double=b.get('double') is True,limit=plan.options(b))
        elif op=='route' and phase=='choose_route':
            flow.route(s,b.get('id'),'author')
        elif op=='adopt' and phase=='choose_candidate':
            flow.adopt(s,b.get('id'),'author')
        elif op=='resume' and phase in ('budget','paused'):
            if phase=='budget':
                limit=plan.options(b)
                if limit is not None and limit<=s['used']:
                    stop('新上限未覆盖下一次调用。')
                s['limit']=limit
        elif op=='recheck' and phase=='check_failed' and s['stage'].startswith('check_'):
            # 仅重新校验已经收到的核对单，不重发请求、不改变当时的计费或失败日志。
            if not s.get('attempt') or b.get('attempt')!=s['attempt']:
                stop('请核对本次回执。')
            role,packet,_,_=flow.request(s)
            row=c.execute('SELECT a.receipt,l.output,l.error FROM plot_attempts a JOIN v2_logs l ON l.id=a.log_id '
                          "WHERE a.id=? AND a.pid=? AND a.run=? AND a.stage=? AND a.status='failed' "
                          "AND l.project_id=a.pid AND l.run_id=a.run AND l.node_id=? AND l.status='failed'",
                          (s['attempt'],pid,s['id'],s['stage'],role)).fetchone()
            if not row or not row['output'] or row['receipt']!=packet.receipt or row['error']=='响应截断，未采用。':
                stop('原核对单缺失、不完整或依据已变。')
            s.update(phase='paused',error='')
            try:
                flow.deliver(s,row['output'],packet.receipt)
            except (TypeError,ValueError) as exc:
                raise validation('核对单仍未通过校验。') from exc
            return
        elif op=='retry' and phase in ('failed','unknown','check_failed'):
            if b.get('attempt')!=s['attempt'] or b.get('confirm') is not True:
                stop('请明确重试该次请求。')
        elif op=='decision' and phase in ('blocked','decision') and s['scenes']:
            scene=flow.current(s)
            answer=string(b.get('answer'),'作者决定',2000)
            scene['answers'].append(dict(author=answer))
            if s['stage'].startswith('check_'):
                stop('核对未通过，请先修订原稿或重新锁定规划。')
            if phase=='decision':
                scene['decisions']=[dict(id=new_id('dec'),issue_index=i,artifact_id=scene['artifacts']['judge']['id'],choice='custom',text=answer,reason=answer) for i,_ in enumerate(s['issues'])]
            s.update(question=None)
        elif op=='edit' and phase in ('awaiting_signature','paused','blocked','failed','decision','check_failed','budget'):
            i,node=b.get('scene'),b.get('node')
            if type(i) is not int or not 0<=i<len(s['scenes']) or not isinstance(node,str) or node not in s['scenes'][i]['artifacts']:
                stop('指定稿件不存在。')
            flow.reset(s,i,node)
            packet,_,_=ctx.writer(s,flow.current(s),node)
            try:
                flow.deliver(s,b.get('content'),packet.receipt)
                if node not in s['scenes'][i]['artifacts']:
                    stop('修订稿不能是提问或阻塞指令。')
            except (ValueError,TypeError) as exc:
                raise validation(str(exc)) from exc
            if s['phase']!='decision' or node!='judge':
                s.update(phase='paused',error='稿件已更新，请继续复核。')
            return
        elif op=='next' and phase=='signed' and s.get('bridge') and s['index']+1<len(s['plan']['targets']):
            plan.begin(s,s['index']+1)
            return
        elif op=='prepare' and phase=='awaiting_signature':
            from .plot_batch import prepare
            prepare(self,c,s,b.get('count'))
            return
        elif op=='confirm_speaker' and phase=='awaiting_signature':
            from .plot_batch import confirm_speaker
            confirm_speaker(self,c,s,b)
            return
        else:
            stop('当前阶段不能执行此操作。')
        s.update(phase='running',error='')

    def execute(self,pid,ev):
        while not ev.is_set():
            attempt=log=None
            received=False
            result={}
            try:
                with self.db.read() as c:
                    s=dbs.read(c,pid)
                    if s['phase']!='running':
                        return
                    dbs.check(c,s)
                if s['stage']=='prepare':
                    from .plot_batch import prepare
                    with self.db.tx() as c:
                        dbs.expected(dbs.read(c,pid),s)
                        prepare(self,c,s)
                        dbs.save(c,s,'prepared',s['manifest'])
                    return
                if s['limit'] is not None and s['used']>=s['limit']:
                    with self.db.tx() as c:
                        s.update(phase='budget',error='调用额度已用完，未发送下一次请求。')
                        dbs.save(c,s,'budget')
                    return
                role,packet,system,prompt=plan.chief_request(s) if s['stage']=='suggest' else flow.request(s)
                prompts.require_prompt_budget(system,prompt)
                route=self.v2.providers.resolve(role)
                if route['mode']=='demo':
                    stop('剧情任务需要配置可交付结构化稿件的模型路由。')
                with self.db.tx() as c:
                    dbs.check(c,s)
                    dbs.expected(dbs.read(c,pid),s)
                    dbs.ready(c,pid)
                    reserved=new_id('try')
                    reserved_log=store.insert_log(c,project_id=pid,run_id=s['id'],node_id=role,status='running',model=route['model'],
                        provider_name=route['provider_name'],system_prompt=system,prompt=prompt,observation={'plot_attempt':reserved,'receipt':packet.receipt})
                    c.execute('INSERT INTO plot_attempts VALUES(?,?,?,?,?,?,?,?,?)',(reserved,pid,s['id'],s['stage'],'sending',packet.receipt,
                        request_hash([system,prompt,role,route['model'],route['provider_id']]),reserved_log,utc_now()))
                    s.update(attempt=reserved,used=s['used']+1)
                    dbs.save(c,s,'send',reserved)
                attempt,log=reserved,reserved_log
                if ev.is_set():
                    return
                result=ctx.send(route,system,prompt,ev.is_set)
                received=True
                if isinstance(result.get('content'),str):
                    result['content']=prompts.redact_text(result['content'],[route.get('api_key','')])
                if ev.is_set():
                    return
                with self.db.tx() as c:
                    dbs.check(c,s)
                    dbs.expected(dbs.read(c,pid),s)
                    if result.get('finish_reason') in ('length','content_filter','max_tokens'):
                        raise validation('响应截断，未采用。')
                    if s['stage']=='suggest':
                        plan.chief_result(s,prompts._extract_json(result['content']))
                    else:
                        flow.deliver(s,result['content'],packet.receipt)
                    c.execute("UPDATE plot_attempts SET status='completed' WHERE id=?",(attempt,))
                    store.update_log(c,log,status='completed',output=result['content'],usage=result.get('usage'),elapsed_seconds=result.get('elapsed_seconds'))
                    dbs.save(c,s,'delivery',dict(attempt=attempt,choices=s['choices']))
            except Exception as exc:
                if ev.is_set():
                    return
                with self.db.tx() as c:
                    cur=dbs.read(c,pid)
                    if cur['phase']!='running' or (attempt and cur.get('attempt')!=attempt):
                        return
                    phase='unknown' if attempt and not received else 'check_failed' if cur['stage'].startswith('check_') else 'failed'
                    message=('发送结果未知，请核对调用记录再决定是否重试。' if phase=='unknown' else
                             exc.message if isinstance(exc,ApiError) else str(exc)[:300] if isinstance(exc,ValueError) else '本步骤未完成：'+type(exc).__name__)
                    if log:
                        store.update_log(c,log,status='failed',output=result.get('content',''),error=message,
                                         usage=result.get('usage'),elapsed_seconds=result.get('elapsed_seconds'))
                        c.execute('UPDATE plot_attempts SET status=? WHERE id=?',('unknown' if phase=='unknown' else 'failed',attempt))
                    cur.update(phase=phase,error=message)
                    dbs.save(c,cur,'failure',message)
                return

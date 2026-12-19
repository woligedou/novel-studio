import { useEffect, useState, useRef } from 'react'
import { request } from './api'
import { countWords } from '../lib/format'
import './plot.css'

const steps = ['导演意图与阅读回报','开篇和结局状态','转 · 核心转折','承 · 怎样积累','起 · 入局理由','天平与伏笔','逐条确认假设']
const phases: Record<string,string> = {review_tail:'后文待复核',off:'待规划',ready:'规划已锁定',running:'创作中',budget:'调用额度用完',choose_route:'请挑选路线',choose_candidate:'请采用工作稿',failed:'交付未完成',unknown:'发送结果未知',paused:'已暂停',blocked:'需要处理',decision:'等待作者裁决',check_failed:'核对未完成',awaiting_signature:'待作者签收',signed:'已签收'}
const names: Record<string,string> = {suggest:'主编拟稿',routes:'分路',check_routes:'核对路线',chain:'展开行动链',check_chain:'核对行动链',skeleton:'骨架',action:'演进',scene:'场景',rhetoric:'修辞',voice:'声线',actor:'演员',judge:'裁判',final:'定稿',answer:'上问',check_prose:'整节核对',prepare:'准备清单'}
type Target = {goal:string; constraints:string; arc?:string; [k:string]:unknown}
type Plan = {answers:string[]; start:string; targets:Target[]; [k:string]:unknown}
type Character = {id:string;name:string}
type Line = {id:string; start:number; end:number; channel:string; status:string; review_state:string; speaker_id?:string; author_reviewed?:boolean}
type Draft = {number:number; title:string; content:string; id:string; attribution?:{records:Line[]}}
function checkLabel(check:{verdict:string;coverage?:{props_evaluated?:number;checkers?:{C1?:string}}}) {
  if(check.verdict==='clean')return '检查通过'
  if(check.verdict!=='insufficient')return '有疑点，需确认'
  if(check.coverage?.checkers?.C1==='insufficient'&&check.coverage.props_evaluated===0)
    return '检查覆盖不足：未核验到可判定人物知情的命题，请对照正文复核。'
  return '检查覆盖不足，请对照正文复核人物知情与时序。'
}
type State = CastFeedback & {cast?:Character[];batches:{active:boolean;batch:string;numbers:number[]}[];replace?:object;enabled:boolean; version:number; phase:string; stage:string; error:string; stale:boolean; interval:string; used:number; limit:number|null; attempt:string; impact?:CastFeedback & {sections:number[];clues:number;drafts:number[];missing:number[]};preview:{count:number; hash:string; unmatched:number[];plans:unknown[];unmapped:number[];legacy:{number:number;title:string;revision:number;linked:boolean}[]}; proposal?:Plan; proposal_hash?:string; plan?:Plan; index:number; routes:{id:string;data:Record<string,string>}[]; options:{id:string;chain:Target[]}[]; scenes:{title:string;artifacts:Record<string,{content:string;review:unknown;raw?:string}>}[]; drafts:Draft[]; manifest?:{hash:string;id:string;ack:boolean;items:{number:number;title:string;revision:number;check_id:string;check:{verdict:string;issues:unknown[]}}[]}; receipt?:{numbers:number[]}; post?:unknown; choices:unknown[]; reviews:unknown[]; ledger:unknown[]; issues?:unknown[]; question?:unknown}
type CastFeedback = {unlinked_cast?:string[]}
function CastNotice({value}:{value:CastFeedback}) {
  if(!value.unlinked_cast?.length)return null
  return <p role="status">剧情人物与作品人物表未唯一匹配：{value.unlinked_cast.join('、')}。请核对姓名和编号。仅在剧情里填写不会登记作品人物，可能导致对白知情检查覆盖不足。</p>
}
const blank = ():Plan=>({answers:steps.map(()=>''),start:'',targets:[{goal:'',constraints:''}]})
const pretty=(v:unknown)=>JSON.stringify(v,null,2)
const optional=(p:Plan)=>pretty({cast:p.cast||[],clues:p.clues||[],sections:p.targets.map(({goal,constraints,arc,...rest})=>rest)})

function Design({s,send,disabled}:{s:State;send:(action:string,args?:object)=>void;disabled:boolean}) {
  const [p,set]=useState<Plan>(s.proposal||s.plan||blank())
  const [extra,more]=useState(optional(p))
  const [warn,warning]=useState('')
  const [saved,save]=useState(!!s.proposal_hash)
  const update=(v:Plan)=>{set(v);save(false)}
  useEffect(()=>{if(s.proposal_hash)save(true)},[s.version,s.proposal_hash])
  function persist(suggest=false){
    try {
      const {cast,clues,sections}=JSON.parse(extra)
      if(!Array.isArray(sections)) throw Error()
      const plan={answers:p.answers,start:p.start,cast,clues,targets:p.targets.map((t,i)=>({...sections[i],goal:t.goal,constraints:t.constraints,arc:t.arc||'主线'}))}
      if(suggest){
        if(!window.confirm('调用一次创作主编，可能产生费用。只发送七项文字和起点。拟稿成功会替换未锁定的节点和扩展材料，请先保留需沿用的内容。'))return
        send('suggest',{plan,confirm:true})
      }else send('plan',{plan})
      warning('')
    } catch { warning('请检查扩展材料格式，或恢复空白格式后重试。') }
  }
  return <details className="plot-plan" open={!s.enabled||undefined}><summary>{s.enabled?'调整未来规划':'定全书 · 规划与接入'}</summary>
    <p>保留原有签收本，从第 {s.preview.count+1} 章开始。{s.preview.unmatched.length>0 && `请先处理第 ${s.preview.unmatched.join('、')} 章的未签修改或复核。`}</p>
    {!s.enabled&&<p>只填导演意图即可请主编拟一版。发送下方七项文字和起点，返回后逐项修改并确认。</p>}
    <div className="plot-fields">{steps.map((label,i)=><label key={label}>{i+1}. {label}<textarea rows={2} value={p.answers[i]||''} onChange={e=>update({...p,answers:p.answers.map((v,n)=>n===i?e.target.value:v)})}/></label>)}</div>
    <label>可交给创作方的起点 · 只写已确认前情<textarea rows={3} value={p.start} onChange={e=>update({...p,start:e.target.value})}/></label>
    {p.targets.map((t,i)=><div key={i} className="plot-fields"><label>第 {i+1} 节 · 必达结果<textarea value={t.goal} onChange={e=>update({...p,targets:p.targets.map((v,n)=>n===i?{...v,goal:e.target.value}:v)})}/></label><label>必要条件与边界<textarea value={t.constraints} onChange={e=>update({...p,targets:p.targets.map((v,n)=>n===i?{...v,constraints:e.target.value}:v)})}/></label></div>)}
    {!s.enabled&&s.phase==='off'&&<button disabled={!p.answers[0]?.trim()||disabled} onClick={()=>persist(true)}>请主编拟稿</button>}
    <button onClick={()=>update({...p,targets:[...p.targets,{goal:'',constraints:''}]})}>＋ 增加下一节</button>
    {p.targets.length>1&&<button onClick={()=>update({...p,targets:p.targets.slice(0,-1)})}>移除末节草案</button>}
    <details><summary>选填 · 人物、伏笔、支线与得失</summary><p>按节填写，顺序与上方一致。人物编号对应作品中的人物。以下为格式示例：</p><pre>{pretty({cast:[{id:'A',name:'船工'}],clues:[{truth:'暗线真相',reader:'N1',people:{A:'永不获知'}}],sections:[{disclosures:[{scene:1,time:1,audience:'reader',text:'封条未断'}],branches:[{choice:'影响谁',handoff:'交回主线',pending:'余事'}],effects:[{trade:'T1',person:'A',effect:'E1',change:'失去渡船',weight:'重'}]}]})}</pre><textarea rows={10} value={extra} onChange={e=>{more(e.target.value);save(false)}}/></details>
    {warn&&<p role="alert">{warn}</p>}<button disabled={disabled} onClick={()=>persist()}>保存规划草案</button>
    {saved&&s.impact&&<article><h4>锁定前核对</h4>
      <CastNotice value={s.impact}/>
      <p>从第 {s.preview.count+1} 章接入。原有 {s.preview.plans.length} 份已批准规划保留，旧纲和正文不会自动转成新节点。</p>
      {!!s.preview.count&&<details><summary>已签前缀与原章纲对应</summary>{s.preview.legacy.map(c=><p key={c.number}>第 {c.number} 章 {c.title} · 第 {c.revision} 版 · {c.linked?'有旧章纲':'未对应旧章纲'}</p>)}</details>}
      <p>重新核对第 {s.impact.sections.join('、')||'当前'} 节及 {s.impact.clues} 个伏笔。{s.impact.drafts.length>0&&`第 ${s.impact.drafts.join('、')} 章未签稿将归档。`}</p>
      {!!s.impact.missing.length&&<p>第 {s.impact.missing.join('、')} 节没有单独的披露许可，不允许提前揭晓。旧书若有隐藏信息，请先补入伏笔与时点。</p>}
    </article>}
    {saved&&s.proposal&&<button className="plot-main" disabled={disabled||!!s.preview.unmatched.length} onClick={()=>{if(window.confirm('确认以上规划、假设和可披露材料？锁定后将从已签前缀另起工作稿，原区间未签稿归档。'))send('lock',{confirm:true,plan_hash:s.proposal_hash,base:s.preview.hash})}}>8. 确认并锁定规划</button>}
  </details>
}

function SpeakerReview({draft,people,confirm}:{draft:Draft;people:Character[];confirm:(line:Line,person:Character)=>void}) {
  const [choice,select]=useState<Record<string,string>>({})
  const lines=draft.attribution?.records.filter(r=>r.channel==='speech'&&r.status!=='anonymous')||[]
  const pending=lines.filter(r=>r.review_state!=='reviewed'||!r.speaker_id||r.status!=='attributed')
  if(!lines.length)return null
  const chars=Array.from(draft.content)
  return <details><summary>第 {draft.number} 章对白 · {pending.length} 处待核</summary>
    <p>请结合上下文指定说话人。确认后只在本机重查清单，不改正文、不调用模型。无法判断时可保留待核。</p>
    {lines.map(r=>{
      const person=people.find(p=>p.id===choice[r.id])
      return <article key={r.id}>
        <p>{chars.slice(Math.max(0,r.start-42),r.start).join('')}<mark>{chars.slice(r.start,r.end).join('')}</mark>{chars.slice(r.end,r.end+42).join('')}</p>
        <p>{pending.includes(r)?'待核':r.author_reviewed?'作者已确认':'已复核'} · {people.find(p=>p.id===r.speaker_id)?.name||'未匹配'}</p>
        <label>说话人 <select value={choice[r.id]||''} onChange={e=>select({...choice,[r.id]:e.target.value})}>
          <option value="">请选择</option>{people.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
        </select></label>
        <button disabled={!person} onClick={()=>person&&confirm(r,person)}>确认说话人并重查</button>
      </article>
    })}
  </details>
}

export function PlotPanel({pid,dirty,changed,enabled}:{pid:string;dirty:boolean;changed:()=>void;enabled:(on:boolean)=>void}) {
  const [s,set]=useState<State>()
  const [busy,wait]=useState(false)
  const [error,fail]=useState('')
  const [mode,choose]=useState('auto')
  const [limit,budget]=useState('32')
  const [assist,audit]=useState(false)
  const [double,second]=useState(false)
  const [ack,agree]=useState(false)
  const [reason,explain]=useState('')
  const [editing,edit]=useState<{scene:number;node:string;content:string}>()
  const seq=useRef(0)
  const path=`/projects/${encodeURIComponent(pid)}/bot/plot`
  async function send(action='',args:object={}) {
    const id=++seq.current
    if(action)wait(true)
    try {
      const result=await request<State>(path,action?'POST':'GET',action?{action,version:s?.version,...args}:undefined)
      if(id!==seq.current)return
      set(result);enabled(result.enabled);fail('')
      if(action){agree(false);explain('');edit(undefined)}
      if(['sign','disable','lock'].includes(action))changed()
    } catch(e){if(id===seq.current)fail(e instanceof Error?e.message:'加载失败')}
    finally{if(id===seq.current)wait(false)}
  }
  useEffect(()=>{void send();return()=>{seq.current++}},[pid])
  useEffect(()=>{if(s?.phase==='running'&&!busy){const timer=window.setTimeout(()=>void send(),1200);return()=>clearTimeout(timer)}},[s,busy])
  if(!s)return error?<p role="alert">{error} <button onClick={()=>void send()}>重试加载剧情</button></p>:null
  const phase=s.phase, m=s.manifest
  const disabled=busy||dirty
  const budgetArgs={limit:limit===''?null:Number(limit),unlimited:limit===''}
  const ask=(text:string,op:string,body:object={})=>{if(window.confirm(text))void send(op,{...body,confirm:true})}
  return <details className="plot" open={s.enabled||!!s.proposal||undefined}>
    <summary>剧情生成流程　{phases[phase]} {s.interval} {phase==='running'&&names[s.stage]}</summary>
    {error&&<p role="alert">{error}</p>}{dirty&&<p>请先保存编辑器改动。</p>}
    <button disabled={busy} onClick={()=>void send()}>刷新剧情</button>
    {phase!=='running'&&<Design key={s.proposal_hash||s.interval} s={s} disabled={disabled} send={send}/>}
    {!s.enabled&&s.error&&<p role="alert">{s.error} 可直接补全并保存规划草案，保存不调用模型。{phase==='unknown'&&'上次拟稿可能已经计费，请先核对调用记录。'}</p>}
    {!s.enabled&&phase==='running'&&<button onClick={()=>void send('pause')}>停止拟稿</button>}
    {s.enabled&&<fieldset disabled={disabled}>
      <CastNotice value={s}/>
      <p>{s.plan?.targets[s.index]?.goal} · 已调用 {s.used} / {s.limit===null?'不限':s.limit}　{names[s.stage]}</p>
      {s.stale&&<p role="alert">作品资料或签收前缀变更，请核对后重新锁定。</p>}
      {s.error&&<p role="alert">{s.error}</p>}
      {phase==='ready'&&<div className="plot-bar"><label>推进方式 <select value={mode} onChange={e=>choose(e.target.value)}><option value="auto">按既定方向推进到待签</option><option value="route">我来选路线</option><option value="candidate">展开两稿再挑</option></select></label><label><input type="checkbox" checked={assist} onChange={e=>audit(e.target.checked)}/>演员与裁判</label><label><input type="checkbox" checked={double} onChange={e=>second(e.target.checked)}/>第二份核对</label></div>}
      {['ready','budget'].includes(phase)&&<div className="plot-bar"><label>本节调用上限（留空不限） <input type="number" min={1} value={limit} onChange={e=>budget(e.target.value)}/></label><button className="plot-main" onClick={()=>ask(`按现有模型路由运行，${limit?`本节最多 ${limit} 次调用`:'本节不限调用次数'}，可能产生费用。`,phase==='ready'?'start':'resume',{mode,assist,double,...budgetArgs})}>{phase==='ready'?'开始生成':'更新额度并继续'}</button></div>}
      {phase==='running'&&<button onClick={()=>void send('pause')}>暂停本节</button>}
      {phase==='paused'&&<button onClick={()=>void send('resume')}>继续复核与创作</button>}
      {phase==='check_failed'&&s.attempt&&<button onClick={()=>void send('recheck',{attempt:s.attempt})}>重新校验已有核对单（不调用模型）</button>}
      {['unknown','failed','check_failed'].includes(phase)&&<button onClick={()=>ask('发起新的尝试？先前请求可能已经计费。','retry',{attempt:s.attempt})}>重试{names[s.stage]}</button>}
      {phase==='choose_route'&&s.routes.map((r,i)=><article key={r.id}><h4>路线 {i+1}</h4>{Object.entries({motive:'动机',response:'回应',failure:'落空',turn:'转折',cost:'代价'}).map(([k,v])=><p key={k}>{v}：{r.data[k]}</p>)}<button onClick={()=>void send('route',{id:r.id})}>展开这条路线</button></article>)}
      {phase==='choose_candidate'&&s.options.map((o,i)=><article key={o.id}><h4>候选 {i+1}</h4><pre>{pretty(o.chain)}</pre><button onClick={()=>void send('adopt',{id:o.id})}>采用此工作稿</button></article>)}
      {phase==='blocked'&&s.stage.startsWith('check_')&&<p>请展开「选择记录、核对依据与签后待办」查看未解问题。可修订已有场稿，或在「调整未来规划」修改并重新锁定。</p>}
      {['decision','blocked'].includes(phase)&&!s.stage.startsWith('check_')&&s.scenes.length>0&&<><pre>{pretty(s.issues||s.question)}</pre><label>本场裁决<textarea value={reason} onChange={e=>explain(e.target.value)}/></label><button disabled={!reason.trim()} onClick={()=>void send('decision',{answer:reason})}>按裁决继续</button></>}
      {s.scenes?.length>0&&<details><summary>分场与六阶交付</summary>{s.scenes.map((scene,i)=><article key={i}><h4>{scene.title} · 第 {i+1} 场</h4>{Object.entries(scene.artifacts).map(([node,a])=><details key={node}><summary>{names[node]}</summary><pre>{a.content}</pre><pre>{pretty(a.review)}</pre>{!['signed','running','review_tail'].includes(phase)&&<button onClick={()=>edit({scene:i,node,content:a.raw||a.content})}>修订此稿</button>}</details>)}</article>)}{editing&&<><textarea rows={9} value={editing.content} onChange={e=>edit({...editing,content:e.target.value})}/><button onClick={()=>ask('从此处重新核对，下游未签交付将失效。','edit',editing)}>保存新稿</button></>}</details>}
      {s.drafts?.map(d=><details key={d.id}><summary>第 {d.number} 章　{d.title} · {countWords(d.content)} 字</summary><pre>{d.content}</pre></details>)}
      {phase==='awaiting_signature'&&m&&<article><h3>送签清单</h3><label>签收范围 <select disabled={!!s.replace} value={m.items.length} onChange={e=>void send('prepare',{count:Number(e.target.value)})}>{s.drafts.map((d,i)=><option key={d.id} value={i+1}>至第 {d.number} 章</option>)}</select></label>
        <p>本次送签共 {s.drafts.slice(0,m.items.length).reduce((n,d)=>n+countWords(d.content),0)} 字。请对照本节要求核对篇幅和正文。</p>
        {s.drafts.slice(0,m.items.length).map(d=><SpeakerReview key={m.hash+d.id} draft={d} people={(s.cast||[]).filter(p=>!s.unlinked_cast?.includes(p.name))}
          confirm={(r,p)=>ask(`确认第 ${d.number} 章这句对白由${p.name}说出？原送签清单将失效。`,'confirm_speaker',{manifest:m.hash,draft:d.id,quote_id:r.id,speaker_id:p.id})}/>)}
        {m.items.map(x=><div key={x.number}>
          <p>第 {x.number} 章《{x.title}》· 第 {x.revision} 版 · {checkLabel(x.check)}</p>
          {x.check.issues.length>0&&<details><summary>查看 {x.check.issues.length} 条检查记录</summary><pre>{pretty(x.check.issues)}</pre></details>}
        </div>)}
        {m.ack&&<><label><input type="checkbox" checked={ack} onChange={e=>agree(e.target.checked)}/>我已复核检查疑点或覆盖不足</label><textarea aria-label="签收理由" placeholder="说明确认理由" value={reason} onChange={e=>explain(e.target.value)}/></>}
        <button className="plot-main" disabled={m.ack&&(!ack||!reason.trim())} onClick={()=>ask(`明确签收第 ${m.items.map(x=>x.number).join('、')} 章指定版本？`,'sign',{batch:m.id,manifest:m.hash,key:crypto.randomUUID(),ack,reason,numbers:m.items.map(x=>x.number),checks:m.items.map(x=>x.check_id)})}>签收清单内正文</button></article>}
      {['signed','review_tail'].includes(phase)&&s.batches.some(b=>b.active)&&<details><summary>已签批次 · 另开修订</summary>
        <p>修订保存在工作稿中。改签整批后，后续章将标为待复核。</p>
        {s.batches.filter(b=>b.active).map(b=><button key={b.batch} onClick={()=>ask(`从第 ${b.numbers.join('、')} 章原签收版本另开修订？`,'revise',{batch:b.batch})}>修订第 {b.numbers.join('、')} 章</button>)}
      </details>}
      {s.receipt&&<p>第 {s.receipt.numbers.join('、')} 章已签收。</p>}
      {phase==='signed'&&<><button onClick={()=>void send('post')}>核对签后待办</button>{s.plan&&s.index+1<s.plan.targets.length?<button onClick={()=>void send('next')}>进入下一节</button>:<strong> 本书到达终点</strong>}</>}
      <details><summary>选择记录、核对依据与签后待办</summary><pre>{pretty([s.choices,s.reviews,s.ledger,s.post])}</pre></details>
      {phase!=='running'&&<button onClick={()=>ask('停用本作品的区间模式并保留记录？','disable')}>切回原流程</button>}
    </fieldset>}
  </details>
}

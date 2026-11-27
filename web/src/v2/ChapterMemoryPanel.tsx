import { useEffect, useRef, useState } from 'react'
import { Check, Play, RefreshCw, Square, X } from 'lucide-react'
import { api, errorMessage } from '../api'
import { Badge, Button, Callout, Input, Select, Spinner, Textarea } from '../components/ui'
import type { Chapter, Character } from '../types'
import { ChangeCardPanel, GrantPanel } from './ChangeCardPanel'
import { StorySandbox } from './StorySandbox'
import { clearDestination, destination } from './changeMemory'
import { extraction, type ExtractAction, type ExtractItem, type ExtractJob, type ExtractOperation } from './api'

const KINDS: Record<string, string> = { entity: '新实体', event: '事件', utterance: '言论', cognition: '人物认知', state_change: '状态变化', thread: '伏笔与承诺', world_rule: '正文规则' }
const STATUS: Record<string, string> = { pending: '待确认', unconfirmed: '已保存·未确认', confirmed: '已确认', rejected: '已驳回', retired: '已撤销', running: '提炼中', failed: '失败', cancelled: '已取消', completed: '提炼完成' }
const FIELDS: Record<string, string> = { entity_type: '实体类型', formal_name: '正式名称', aliases: '别名区间', description: '事件描述', participants: '参与者引用', location: '地点引用', cause_event_id: '原因事件引用', result_event_id: '结果事件引用', entity_id: '实体引用', attribute: '属性', new_value: '新值', holder: '知情者引用', proposition: '命题', attitude: '认知态度', channel: '获知渠道', source_event_id: '来源事件引用', source_utterance_id: '来源言论引用', speaker: '说话人引用', listeners: '听众引用', original_text: '言论原句', mode: '言论方式', thread_id: '事项引用', thread_kind: '事项类型', first_pos: '首次叙述位置', action: '事项动作', status: '事项状态', rule: '正文规则', origin: '规则来源' }
const OPTIONS: Record<string, string[]> = { entity_type: ['person', 'place', 'item', 'faction'], attitude: ['known', 'unknown', 'belief', 'suspect', 'forgot'], mode: ['spoken', 'thought'], thread_kind: ['foreshadowing', 'promise', 'suspense'], action: ['plant', 'advance', 'resolve', 'abandon'], status: ['open', 'advanced', 'resolved', 'abandoned'] }
const LABELS: Record<string, string> = { person: '人物', place: '地点', item: '物品', faction: '组织', known: '已知', unknown: '明确不知', belief: '信念', suspect: '怀疑', forgot: '遗忘', spoken: '说出', thought: '心声', foreshadowing: '伏笔', promise: '承诺', suspense: '悬念', plant: '埋设', advance: '推进', resolve: '兑现', abandon: '放弃', open: '开放', advanced: '已推进', resolved: '已兑现', abandoned: '已放弃' }
const RELATIONS: Record<string, string> = { conflict: '与既有记忆冲突', revision_diff: '改签差异', removed_or_unmatched: '旧确认条目已删除或未匹配', existing_entity: '对应既有实体' }
const PAGE_SIZE = 20
Object.assign(FIELDS,{assertion:'事件性质',truth:'说法真假',is_lie:'是否有意欺骗',truth_at:'核实时点',truth_evidence_ids:'真假依据',deception_evidence_ids:'欺骗意图依据',proposition_id:'所指事项',proposition_key:'事项线索',polarity:'肯定或否定',deception_target_id:'所指言论',revision:'稿次',scene_id:'所在场次',payload:'内容',schema:'格式',source_revision:'签收稿次',confirmation_status:'确认状态',invalidation_status:'依据状态'})
Object.assign(LABELS,{established:'已确立',claimed:'人物声称',undetermined:'尚待核实',true:'已证实',false:'与依据不符',unknown:'真假未知',unconfirmed:'未经你确认',confirmed:'已确认'})
function readable(v:unknown):string {if(v==null)return '未指定';if(Array.isArray(v))return v.map(readable).join('、')||'无';if(typeof v==='object')return Object.entries(v).map(([k,v])=>`${FIELDS[k]||KINDS[k]||'相关信息'}：${readable(v)}`).join('\n');return LABELS[String(v)]||String(v)}
function readableRaw(raw?:string){if(!raw)return '尚无返回内容';try{return readable(JSON.parse(raw))}catch{return '模型返回的内容无法识别，请核对任务后再决定是否恢复。'}}
const selectable = (item: ExtractItem) => item.invalidation_status === 'valid' && ['pending', 'unconfirmed'].includes(item.status)

export function ChapterMemoryPanel({ pid, refreshVersion, onChanged }: { pid: string; refreshVersion: number; onChanged: () => void }) {
  const [chapters, setChapters] = useState<Chapter[]>([])
  const [profiles,setProfiles]=useState<Character[]>([])
  const [target, setTarget] = useState(() => destination?.pid===pid?destination.cid:'')
  const more=useRef<HTMLDetailsElement>(null), heading=useRef<HTMLElement>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    void api.getProject(pid).then((data) => { if (active) { setChapters(data.chapters);setProfiles(data.project.characters);setTarget(old=>old||[...data.chapters].reverse().find(c=>c.committed_revision!=null)?.id||data.chapters[0]?.id||'');setError('') } })
      .catch((err) => { if (active) { setChapters([]); setError(errorMessage(err)) } })
    return () => { active = false }
  }, [pid, refreshVersion])
  // 与有效签收前缀一致；草稿发生编辑时仍可提炼当前有效的签收快照。
  let blocked = false
  const eligible = new Set(chapters.filter((c) => {
    if (c.committed_revision != null && c.needs_review) blocked = true
    return !blocked && c.committed_revision != null
  }).map((c) => c.id))
  const chapter = chapters.find((c) => c.id === target)
  useEffect(()=>{if(chapter&&destination?.pid===pid&&destination.cid===chapter.id){heading.current?.scrollIntoView({block:'start'});clearDestination()}},[pid,chapter])
  return <section ref={heading} aria-label="作者章节记忆" style={{ marginTop: 16 }}>
    <GrantPanel pid={pid} version={refreshVersion} onChange={onChanged}/>
    <StorySandbox key={pid} pid={pid} chapters={chapters} people={profiles}/>
    <div style={{ marginTop: 12 }}>
      <Select aria-label="提炼章节" value={target} onChange={(e) => {
        // 复用工作台导航守卫，让候选编辑也能阻止本地章节切换。
        if (window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) setTarget(e.target.value)
      }}><option value="">选择章节</option>{chapters.map((c) => <option key={c.id} value={c.id}>第 {c.number} 章 · {c.title || '未命名章节'}{eligible.has(c.id) ? ' · 已签收' : ' · 无有效签收来源'}</option>)}</Select>
      {chapter&&eligible.has(chapter.id)?<ChangeCardPanel key={chapter.id} pid={pid} chapter={chapter} chapters={chapters} profiles={profiles} version={refreshVersion} onChanged={onChanged} advanced={()=>{if(more.current){more.current.open=true;more.current.scrollIntoView({block:'start'})}}}/>:<p>签收后可查看本章的关键变化。</p>}
      <h4>全部条目（进阶）</h4><details ref={more}><summary>章节提炼与确认清单</summary>
      {chapter ? <ChapterChecklist key={`${pid}:${chapter.id}`} pid={pid} chapter={chapter} eligible={eligible.has(chapter.id)} refreshVersion={refreshVersion} onChanged={onChanged} /> : <p className="section-sub">{chapters.length ? '选择章节查看提炼记录与确认清单。' : '还没有章节。'}</p>}
      </details>{error ? <Callout tone="error" title="章节读取失败">{error}</Callout> : null}
    </div>
  </section>
}

function ChapterChecklist({ pid, chapter, eligible, refreshVersion, onChanged }: { pid: string; chapter: Chapter; eligible: boolean; refreshVersion: number; onChanged: () => void }) {
  const [items, setItems] = useState<ExtractItem[]>([])
  const [jobs, setJobs] = useState<ExtractJob[]>([])
  const [projectRunning, setProjectRunning] = useState(false)
  const [jobId, setJobId] = useState('')
  const [budget, setBudget] = useState(8)
  const [filter, setFilter] = useState('review')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<Record<string, number>>({})
  const [editing, setEditing] = useState<ExtractItem | null>(null)
  const [version, setVersion] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const alive = useRef(true)
  const writing = useRef(false)
  const latestRead = useRef(0)
  useEffect(() => { alive.current = true; return () => { alive.current = false; latestRead.current++ } }, [])
  useEffect(() => {
    if (writing.current) return
    const seq = ++latestRead.current
    void Promise.all([extraction.items(pid, chapter.id), extraction.jobs(pid)]).then(([data, state]) => {
      if (!alive.current || seq !== latestRead.current) return
      setItems(data.items)
      setJobs(state.jobs.filter((j): j is ExtractJob => j.kind === 'extract_v2' && j.chapter_id === chapter.id))
      setProjectRunning(state.jobs.some((j) => j.status === 'running'))
      setLoaded(true)
    }).catch((err) => { if (alive.current && seq === latestRead.current) { setLoaded(false); setError(errorMessage(err)) } })
    return () => { if (seq === latestRead.current) latestRead.current++ }
  }, [pid, chapter.id, chapter.committed_revision, chapter.needs_review, refreshVersion, version])
  useEffect(() => {
    if (!projectRunning) return
    const timer = window.setInterval(() => setVersion((v) => v + 1), 1200)
    return () => window.clearInterval(timer)
  }, [projectRunning])
  useEffect(() => {
    if (!editing) return
    const guard = (event: Event) => { if (!window.confirm('候选有未提交编辑，确定放弃并离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [editing])
  const job = jobs.find((j) => j.id === jobId) || jobs[0]
  const validBudget = Number.isInteger(budget) && budget >= 1 && budget <= 128
  const disabled = busy || projectRunning || !loaded || !eligible || !!editing
  const chosen = items.filter((i) => selectable(i) && i.source_revision === chapter.committed_revision && selected[i.id] === i.revision)
  const newEntities = items.filter((i) => i.kind === 'entity' && selectable(i) && i.source_revision === chapter.committed_revision)
  const visible = items.filter((i) => filter === 'all' || (filter === 'review' ? i.needs_confirmation && selectable(i) : filter === 'automatic' ? !i.needs_confirmation : i.invalidation_status === 'stale' || ['confirmed', 'rejected', 'retired'].includes(i.status)) || i.id === editing?.id)
  const currentPage = Math.min(page, Math.max(0, Math.ceil(visible.length / PAGE_SIZE) - 1))
  const pageItems = visible.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE)
  const mutate = async (work: () => Promise<void>) => {
    if (writing.current) return
    writing.current = true; setBusy(true); setError(''); setNotice('')
    // 丢弃写操作前已在途的读取，避免旧快照覆盖确认结果。
    latestRead.current++
    try { await work() } catch (err) { if (alive.current) setError(errorMessage(err)) }
    finally { writing.current = false; if (alive.current) { setBusy(false); setVersion((v) => v + 1) } }
  }
  const decide = async (operations: ExtractOperation[]) => {
    const result = await extraction.decide(pid, chapter.id, operations)
    if (alive.current) { setItems(result.items); setSelected({}); setEditing(null); setNotice(`已保存 ${operations.length} 项作者决定。`); onChanged() }
  }
  const batch = (action: 'confirm' | 'reject') => {
    if (action === 'confirm' && newEntities.length && chosen.some((i) => i.kind !== 'entity')) {
      setError('请先单独确认新实体，再确认引用它们的条目。'); return
    }
    // 新实体先确认，随后处理事件/言论，最后才是引用它们的认知。
    const order = ['entity', 'event', 'utterance', 'state_change', 'thread', 'world_rule', 'cognition']
    void mutate(() => decide([...chosen].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind)).map((i) => ({ id: i.id, expected_revision: i.revision, action }))))
  }
  return <section aria-label="章节记忆确认" style={{ marginTop: 12, overflowWrap: 'anywhere' }}>
    {!eligible ? <Callout tone="warn" title="当前章节没有有效签收来源">请先完成签收或前章复核；历史候选仍可查看。</Callout> : null}
    <div className="memory-toolbar">
      <label>累计调用上限 <Input aria-label="提炼累计调用上限" type="number" min={1} max={128} value={Number.isNaN(budget) ? '' : budget} onChange={(e) => setBudget(e.target.valueAsNumber)} style={{ width: 90 }} disabled={busy} /></label>
      <Button size="sm" icon={<Play size={14} />} disabled={disabled || !validBudget} onClick={() => void mutate(async () => {
        const data = await extraction.start(pid, chapter.id, chapter.committed_revision!, budget)
        if (alive.current) { setJobId(data.job.id); setJobs((old) => [data.job, ...old]); setProjectRunning(true);onChanged() }
      })}>提炼本章（模型调用）</Button>
      <Button size="sm" icon={<RefreshCw size={14} />} disabled={busy} onClick={() => { setError(''); setVersion((v) => v + 1) }}>刷新清单</Button>
    </div>
    {jobs.length ? <>
      <Select aria-label="章节提炼任务" value={job?.id || ''} onChange={(e) => setJobId(e.target.value)}>{jobs.map((j) => <option key={j.id} value={j.id}>{new Date(j.created_at).toLocaleString()} · 签收 r{j.result.source_revision} · {STATUS[j.status] || j.status}</option>)}</Select>
      {job ? <div style={{ marginTop: 8 }}>
        <p role="status">{STATUS[job.status] || job.status} · 完成 {job.result.parts.filter((p) => p.status === 'completed').length}/{job.result.parts.length} 段 · 已调用 {job.result.used_calls}/{job.result.max_calls} 次{job.cancel_requested && job.status === 'running' ? ' · 正在等待取消' : ''}</p>
        {job.status === 'running' ? <Button size="sm" icon={<Square size={14} />} disabled={busy || job.cancel_requested} onClick={() => void mutate(async () => { await extraction.cancel(pid, job); if (alive.current) setNotice('取消已提交，等待当前请求停止。') })}>取消本次提炼</Button> : null}
        {['failed', 'cancelled'].includes(job.status) && !job.result.complete ? <Button size="sm" icon={<Play size={14} />} disabled={disabled || !validBudget || job.result.source_revision !== chapter.committed_revision} onClick={() => void mutate(async () => {
          const data = await extraction.resume(pid, job, budget)
          if (alive.current) { setJobId(data.job.id); setJobs((old) => old.map((j) => j.id === data.job.id ? data.job : j)); setProjectRunning(true);onChanged() }
        })}>恢复未完成段（模型调用）</Button> : null}
        {job.error ? <Callout tone="error" title={`提炼未完成 · ${job.result.error_code || job.status}`}>{job.error}</Callout> : null}
        {job.result.discarded.length ? <details><summary>丢弃条目 · {job.result.discarded.length}</summary><pre className="issue-payload">{readable(job.result.discarded)}</pre></details> : null}
        <details><summary>分段原始结果</summary>{job.result.parts.map((part, i) => <details key={i}><summary>第 {i + 1} 段 · {STATUS[part.status] || '等待处理'}</summary>{part.error ? <p>未能完成本段。请核对预算后手动恢复。</p> : null}<pre className="issue-payload">{readableRaw(part.raw)}</pre></details>)}</details>
      </div> : null}
    </> : null}
    {error ? <Callout tone="error" title="章节记忆操作失败">{error}</Callout> : null}
    {notice ? <p role="status">{notice}</p> : null}
    {newEntities.length ? <p className="section-sub">尚有 {newEntities.length} 个新实体待确认；先确认实体，再处理引用它们的记忆。</p> : null}
    <div className="memory-toolbar" style={{ marginTop: 12 }}>
      <Select aria-label="候选状态筛选" value={filter} disabled={!!editing} style={{ flex: '1 0 150px', minWidth: 150 }} onChange={(e) => { setFilter(e.target.value); setPage(0) }}><option value="review">待作者确认</option><option value="automatic">自动项与阻塞</option><option value="history">确认与失效历史</option><option value="all">全部条目</option></Select>
      <Button size="sm" disabled={disabled || !pageItems.some((i) => selectable(i) && i.source_revision === chapter.committed_revision)} onClick={() => setSelected((old) => ({ ...old, ...Object.fromEntries(pageItems.filter((i) => selectable(i) && i.source_revision === chapter.committed_revision).map((i) => [i.id, i.revision])) }))}>选择本页</Button>
      {newEntities.length ? <Button size="sm" disabled={disabled} onClick={() => setSelected(Object.fromEntries(newEntities.map((i) => [i.id, i.revision])))}>仅选择新实体</Button> : null}
      <Button size="sm" disabled={!Object.keys(selected).length || busy} onClick={() => setSelected({})}>清空选择</Button>
      <Button size="sm" icon={<Check size={14} />} disabled={disabled || !chosen.length} onClick={() => batch('confirm')}>确认所选（{chosen.length}）</Button>
      <Button size="sm" icon={<X size={14} />} disabled={disabled || !chosen.length} onClick={() => batch('reject')}>驳回所选</Button>
    </div>
    {!loaded ? <Spinner label="正在读取章节候选…" /> : <p className="section-sub" aria-live="polite">当前筛选 {visible.length} 项 · 已选择 {chosen.length} 项</p>}
    {loaded && !visible.length ? <p>{items.length ? '当前筛选没有条目。' : '本章尚无提炼条目。'}</p> : null}
    <ul className="data-list">{pageItems.map((item) => {
      const stale = item.invalidation_status === 'stale' || item.source_revision !== chapter.committed_revision
      const actionable = !disabled && !stale
      const op = (action: ExtractAction) => void mutate(() => decide([{ id: item.id, expected_revision: item.revision, action }]))
      return <li className="data-item" key={item.id} aria-label={`${KINDS[item.kind]}候选 ${item.data.key}`}>
        <div className="data-item-head">
          <label><input type="checkbox" aria-label={`选择候选 ${item.data.key}`} disabled={!actionable || !selectable(item)} checked={selected[item.id] === item.revision} onChange={(e) => setSelected((old) => { const next = { ...old }; if (e.target.checked) next[item.id] = item.revision; else delete next[item.id]; return next })} /> {KINDS[item.kind] || item.kind}</label>
          <Badge tone={item.status === 'confirmed' ? 'ok' : 'neutral'}>{STATUS[item.status] || item.status}</Badge>
          {stale ? <Badge tone="warn">已过期</Badge> : null}
          <span>签收 r{item.source_revision} · 场景 {item.data.scene}</span>
        </div>
        <dl>{Object.entries(item.data.payload).map(([key, value]) => <div key={key}><dt>{FIELDS[key] || '补充资料'}</dt><dd style={{ whiteSpace: 'pre-wrap', marginInlineStart: 16 }}>{readable(value)}</dd></div>)}</dl>
        <blockquote style={{ whiteSpace: 'pre-wrap' }}>原文依据：{item.data.evidence}</blockquote>
        {item.data.story_time != null || item.data.story_order != null ? <p>故事时间：{item.data.story_time || '未指定'} · 排序：{item.data.story_order ?? '未指定'}</p> : null}
        {item.data.blocked_reason ? <Callout tone="warn" title="等待依赖确认">{item.data.blocked_reason}</Callout> : null}
        {item.data.removed_record ? <Callout tone="warn" title="旧确认条目已删除或未匹配">确认此差异会撤销对应旧条目；请核对原有证据。</Callout> : null}
        {item.data.relations?.map((relation, i) => <details key={i}><summary>{RELATIONS[relation.relation] || '对照依据'}</summary><pre className="issue-payload">{readable(relation.record || relation)}</pre></details>)}
        <div className="memory-toolbar">
          {selectable(item) ? <><Button size="sm" icon={<Check size={14} />} disabled={!actionable} onClick={() => op('confirm')}>确认此项</Button><Button size="sm" icon={<X size={14} />} disabled={!actionable} onClick={() => op('reject')}>驳回此项</Button></> : null}
          {['pending', 'unconfirmed', 'confirmed'].includes(item.status) && !item.data.removed_record && !(item.kind === 'entity' && item.record_id) ? <Button size="sm" disabled={!actionable} onClick={() => setEditing(item)}>修改此项</Button> : null}
          {item.status === 'confirmed' ? <Button size="sm" variant="danger" disabled={!actionable} onClick={() => op('retire')}>撤销确认</Button> : null}
        </div>
        {editing?.id === item.id ? <ItemEditor key={`${editing.id}:${editing.revision}`} item={editing} busy={busy} stale={stale || !eligible || projectRunning || item.revision !== editing.revision} onCancel={() => setEditing(null)} onSave={(changes) => void mutate(() => decide([{ id: editing.id, expected_revision: editing.revision, action: 'modify_confirm', changes }]))} /> : null}
      </li>
    })}</ul>
    {visible.length > PAGE_SIZE ? <div className="memory-toolbar"><Button size="sm" disabled={currentPage === 0 || !!editing} onClick={() => setPage(currentPage - 1)}>上一页候选</Button><span>第 {currentPage + 1}/{Math.ceil(visible.length / PAGE_SIZE)} 页</span><Button size="sm" disabled={(currentPage + 1) * PAGE_SIZE >= visible.length || !!editing} onClick={() => setPage(currentPage + 1)}>下一页候选</Button></div> : null}
  </section>
}

function ItemEditor({ item, busy, stale, onCancel, onSave }: { item: ExtractItem; busy: boolean; stale: boolean; onCancel: () => void; onSave: (changes: Record<string, unknown>) => void }) {
  // 复合引用和宿主判据原样保留，不要求作者编写数据结构。
  const [fields, setFields] = useState(() => Object.fromEntries(Object.entries(item.data.payload).filter(([k,v])=> (v==null||typeof v==='string') && k in FIELDS && !['assertion','truth','proposition_id','deception_target_id'].includes(k)).map(([k,v])=>[k,String(v??'')])))
  const [evidence, setEvidence] = useState(item.data.evidence)
  const [scene, setScene] = useState(String(item.data.scene))
  const [storyTime, setStoryTime] = useState(item.data.story_time || '')
  const [storyOrder, setStoryOrder] = useState(item.data.story_order == null ? '' : String(item.data.story_order))
  const [error, setError] = useState('')
  return <form aria-label="修改记忆候选" style={{ marginTop: 12 }} onSubmit={(e) => {
    e.preventDefault(); setError('')
    try {
      const payload = {...item.data.payload,...Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,item.data.payload[k]==null?v.trim()||null:v]))}
      if (!Number.isInteger(Number(scene)) || Number(scene) < 1 || (storyOrder !== '' && !Number.isFinite(Number(storyOrder)))) throw new Error('场景须为正整数，故事排序须为有效数字。')
      onSave({ payload, evidence, scene: Number(scene), story_time: storyTime || null, story_order: storyOrder === '' ? null : Number(storyOrder) })
    } catch (err) { setError(errorMessage(err)) }
  }}>
    {Object.entries(fields).map(([key, value]) => <label className="field" key={key}>{FIELDS[key] || key}{OPTIONS[key] ? <Select aria-label={`修改${FIELDS[key] || key}`} value={value} disabled={busy} onChange={(e) => setFields((old) => ({ ...old, [key]: e.target.value }))}>{OPTIONS[key].map((v) => <option key={v} value={v}>{LABELS[v] || v}</option>)}</Select> : <Textarea aria-label={`修改${FIELDS[key] || key}`} rows={2} value={value} disabled={busy} onChange={(e) => setFields((old) => ({ ...old, [key]: e.target.value }))} />}</label>)}
    <label className="field">原文依据<Textarea aria-label="修改原文依据" rows={3} value={evidence} disabled={busy} onChange={(e) => setEvidence(e.target.value)} /></label>
    <label className="field">场景<Input aria-label="修改场景" type="number" min={1} value={scene} disabled={busy} onChange={(e) => setScene(e.target.value)} /></label>
    <label className="field">故事时间<Input aria-label="修改故事时间" value={storyTime} disabled={busy} onChange={(e) => setStoryTime(e.target.value)} /></label>
    <label className="field">故事排序<Input aria-label="修改故事排序" type="number" step="any" value={storyOrder} disabled={busy} onChange={(e) => setStoryOrder(e.target.value)} /></label>
    {stale ? <Callout tone="warn" title="候选版本或来源已变化">请放弃当前编辑后刷新核对。</Callout> : null}
    {error ? <Callout tone="error" title="修改内容无效">{error}</Callout> : null}
    <div className="memory-toolbar"><Button type="submit" size="sm" icon={<Check size={14} />} disabled={busy || stale}>保存修改并确认</Button><Button size="sm" disabled={busy} onClick={onCancel}>放弃编辑</Button></div>
  </form>
}

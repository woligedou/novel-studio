import { useCallback, useEffect, useRef, useState } from 'react'
import { BookOpen, Bot, Brain, Lightbulb, RefreshCw } from 'lucide-react'
import { errorMessage } from '../api'
import { useWorkspace, WorkspaceViewScope, type ViewKind } from '../workspace'
import { Button, Callout, Field, Modal, Select, Textarea } from '../components/ui'
import { PlanningCandidate, planningMissingFields, confirmIdentities } from '../components/PlanningCandidate'
import { MemoryTiming } from '../components/MemoryTiming'
import { STATUS, v2, type MemoryEntry, type StewardJob, type StewardState, type TopicOption } from './api'
import { BotSupervisor } from './BotSupervisor'
import { BotWorkbench } from './BotWorkbench'

const KINDS = { topics: '题材推荐', planning: '作品设定', initial: '初始记忆', chapter: '章节记忆', character_progress: '角色进度总结' }
const STATES = { known: '已知', unknown: '明确不知', belief: '角色信念（未必真实）' }

export function StewardDesk() {
  const { project, progressTarget } = useWorkspace()
  const destination = progressTarget && progressTarget.projectId === project?.id && progressTarget.target.view === 'steward' ? progressTarget.target : null
  const [tab, setTab] = useState<'supervisor' | 'memory'>(() => destination ? 'memory' : 'supervisor')
  const [jobId, setJobId] = useState(destination?.revision_id || '')
  const [panel, setPanel] = useState<ViewKind | null>(null)
  const [request, setRequest] = useState<{ id: number; kind: 'project' | 'chapter' } | undefined>()
  const toolSequence = useRef(0)
  useEffect(() => {
    const open = (event: Event) => {
      const detail = (event as CustomEvent).detail
      if (!detail || !['bookshelf', 'write', 'models', 'logs'].includes(detail.view)) return
      setPanel(detail.view)
      if (['project', 'chapter'].includes(detail.dialog)) setRequest({ id: ++toolSequence.current, kind: detail.dialog })
    }
    window.addEventListener('novel-bot-tool', open)
    return () => window.removeEventListener('novel-bot-tool', open)
  }, [])
  const switchTab = (next: 'supervisor' | 'memory', id = '') => {
    if (next === tab) return true
    if (!window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) return false
    setJobId(id); setTab(next)
    return true
  }
  return <main className="v2-page bot-page" aria-label="Bot">
    <div className="v2-page-head"><div><h1><Bot size={23} /> Bot</h1><p>{project?.title || '从一个想法开始'}</p></div>{tab === 'memory' ? <Button onClick={() => setPanel('memory')}>记忆资料</Button> : null}</div>
    <div className="bot-tabs" role="tablist" aria-label="Bot 工作区" onKeyDown={(event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
      event.preventDefault()
      const next = event.key === 'Home' ? 'supervisor' : event.key === 'End' ? 'memory' : tab === 'supervisor' ? 'memory' : 'supervisor'
      if (switchTab(next)) document.getElementById(next === 'supervisor' ? 'bot-supervisor-tab' : 'bot-memory-tab')?.focus()
    }}>
      <button type="button" role="tab" id="bot-supervisor-tab" tabIndex={tab === 'supervisor' ? 0 : -1} aria-controls="bot-supervisor-panel" aria-selected={tab === 'supervisor'} onClick={() => switchTab('supervisor')}><Bot size={16} /> Bot 统筹</button>
      <button type="button" role="tab" id="bot-memory-tab" tabIndex={tab === 'memory' ? 0 : -1} aria-controls="bot-memory-panel" aria-selected={tab === 'memory'} onClick={() => switchTab('memory')}><Brain size={16} /> 设定与记忆</button>
    </div>
    <WorkspaceViewScope onNavigate={setPanel}>
      {tab === 'supervisor' ? <div role="tabpanel" id="bot-supervisor-panel" aria-labelledby="bot-supervisor-tab"><BotSupervisor key={project?.id || 'none'} workspaceOpen={!!panel} onOpenWorkbench={setPanel} onOpenSteward={(id) => switchTab('memory', id)} /></div> : <div role="tabpanel" id="bot-memory-panel" aria-labelledby="bot-memory-tab"><LegacyStewardDesk key={project?.id || 'none'} initialJobId={jobId} /></div>}
      <BotWorkbench key={project?.id || 'none'} view={panel} onView={setPanel} onClose={() => setPanel(null)} requestedDialog={request} onRequestHandled={() => setRequest(undefined)} />
    </WorkspaceViewScope>
  </main>
}

export function LegacyStewardDesk({ initialJobId }: { initialJobId: string }) {
  const { project, chapters, dirty, planDirty, planDraft, createProject, notify, setView, updatePlanDraft, progressTarget } = useWorkspace()
  const destination = progressTarget && progressTarget.projectId === project?.id && progressTarget.target.view === 'steward' ? progressTarget.target : null
  const requestedKind = destination?.kind || (destination?.material === 'initial_memory' ? 'initial' : destination?.material === 'chapter_memory' ? 'chapter' : '')
  const [global, setGlobal] = useState(false)
  const pid = global ? null : project?.id || null
  const [data, setData] = useState<StewardState>({ jobs: [], memories: [] })
  const [kind, setKind] = useState<StewardJob['kind']>('topics')
  const [cid, setCid] = useState('')
  const [profile, setProfile] = useState('')
  const [before, setBefore] = useState('')
  const [instruction, setInstruction] = useState('')
  const [selected, setSelected] = useState(initialJobId)
  const [entries, setEntries] = useState<MemoryEntry[]>([])
  const [included, setIncluded] = useState<boolean[]>([])
  const [holder, setHolder] = useState('all')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [confirm, setConfirm] = useState(false)
  const sequence = useRef(0)
  const generation = useRef(0)
  const job = data.jobs.find((j) => j.id === selected) || (destination
    ? (!selected ? data.jobs.find((j) => j.kind === requestedKind && (!destination.chapter_id || j.chapter_id === destination.chapter_id)) : undefined)
    : data.jobs[0])
  const active = data.jobs.find((j) => j.status === 'running')
  const adopted = data.memories.some((m) => m.job_id === job?.id)
  const load = useCallback(async () => {
    const n = ++sequence.current
    try { const next = await v2.steward(pid); if (n === sequence.current) { setData(next); setError('') } }
    catch (err) { if (n === sequence.current) setError(errorMessage(err)) }
  }, [pid])
  useEffect(() => {
    generation.current++
    setData({ jobs: [], memories: [] }); setSelected(initialJobId); setCid(destination?.chapter_id || ''); setHolder('all'); setBusy(''); setError('')
    if (requestedKind in KINDS) setKind(requestedKind as StewardJob['kind'])
    void load()
    return () => { sequence.current++; generation.current++ }
  }, [load, initialJobId, destination, requestedKind])
  useEffect(() => { if (!active && !data.extraction_running) return; const timer = window.setInterval(() => void load(), 1500); return () => clearInterval(timer) }, [active?.id, data.extraction_running, load])
  useEffect(() => { setEntries(job?.result.entries || []); setIncluded((job?.result.entries || []).map(() => true)); setConfirm(false) }, [job?.id, job?.status])
  const edited = !adopted && (JSON.stringify(entries) !== JSON.stringify(job?.result.entries || []) || included.some((value) => !value))
  useEffect(() => {
    if (!edited && !instruction.trim()) return
    const guard = (event: Event) => { if (!window.confirm(edited ? '候选条目有未确认修改，离开会丢弃编辑。确定离开？' : '任务要求尚未提交，离开会丢弃这些文字。确定离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [edited, instruction])
  const chooseJob = (id: string) => { if (!edited || window.confirm('切换会丢弃当前候选的未确认修改，确定切换？')) setSelected(id) }
  const start = async () => {
    if (edited && !window.confirm('生成新候选会切换结果，未确认修改将被丢弃。继续？')) return
    const epoch = generation.current
    setBusy('generate'); setError('')
    try {
      const reply = await v2.startSteward({ kind, project_id: pid, chapter_id: kind === 'chapter' ? cid : undefined, instruction,
        ...(kind === 'character_progress' ? { profile_id: profile, before: before ? Number(before) : undefined } : {}) })
      if (generation.current !== epoch) return
      setSelected(reply.job.id); setInstruction(''); await load()
    }
    catch (err) { if (generation.current === epoch) setError(errorMessage(err)) } finally { if (generation.current === epoch) setBusy('') }
  }
  const adopt = async () => {
    if (!job) return
    const epoch = generation.current
    setBusy('adopt'); setError('')
    try {
      const next = await v2.adoptMemory(job.id, entries.filter((_, i) => included[i]))
      if (generation.current !== epoch) return
      sequence.current++; setData(next); setConfirm(false); setEntries(job.result.entries || []); notify('success', '记忆已确认保存；后续六阶写作会按章节时点读取，旧稿不会自动改写。')
    }
    catch (err) { if (generation.current === epoch) setError(errorMessage(err)) } finally { if (generation.current === epoch) setBusy('') }
  }
  const recheck = async () => {
    if (!job) return
    setBusy('review'); setError('')
    try {
      const next=await v2.startSteward({kind:job.kind,project_id:pid,chapter_id:job.chapter_id,review_job_id:job.id,review_entries:entries})
      setSelected(next.job.id); await load()
    } catch (err) {setError(errorMessage(err))} finally {setBusy('')}
  }
  const cancel = async () => {
    if (!active || busy) return
    const epoch = generation.current
    setBusy('cancel'); setError('')
    try { await v2.cancelSteward(active.id); if (generation.current === epoch) await load() }
    catch (err) { if (generation.current === epoch) setError(errorMessage(err)) }
    finally { if (generation.current === epoch) setBusy('') }
  }
  const useTopic = async (topic: TopicOption) => {
    setBusy('create'); setError('')
    try { if (await createProject({ title: topic.title, genre: topic.genre, premise: topic.premise })) setView('plan') }
    catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }
  const usePlanning = () => {
    const settings = job?.result.settings
    if (!settings || job.status !== 'completed' || job.project_id !== project?.id) return
    const missing = planningMissingFields(settings)
    if (missing.length) { setError(`候选缺少${missing.join('、')}，请重新生成。`); return }
    const base = job.result.input_settings
    if (!base || !job.result.base_hash || job.result.applied_at) { setError('旧候选或已采用的候选仅供参考。'); return }
    if (!planDraft || (Object.keys(base) as (keyof typeof base)[]).some(key => key === 'characters'
      ? base.characters.length !== planDraft.characters.length || base.characters.some((c, i) => ['id', 'name', 'description'].some(k => c[k as keyof typeof c] !== planDraft.characters[i][k as keyof typeof c]))
      : planDraft[key] !== base[key])) { setError('当前资料与生成时的草稿不同，已保留当前编辑。'); return }
    const ids = confirmIdentities(job.result.character_changes)
    if (!ids) return
    updatePlanDraft({ ...settings, planning_job_id: job.id, confirm_new_ids:ids })
    setView('plan')
    notify('success', '世界设定、角色设定和全书规划已回填，请检查后保存资料。')
  }
  const name = (id: string) => id === 'author' ? '作者事实（不代表角色知情）' : project?.characters.find((c) => c.id === id)?.name || id

  return <div className="bot-legacy" aria-label="设定与记忆">
    <div className="v2-page-head bot-legacy-head"><p>审阅设定与记忆候选，确认后再保存。题材探索和原有专项任务仍可在这里发起。</p><Button icon={<RefreshCw size={15} />} onClick={() => void load()}>刷新</Button></div>
    <div className="v2-steward-grid">
      <section className="v2-card"><h2><Lightbulb size={18} /> 分派任务</h2>
        <Field label="工作范围" htmlFor="steward-scope"><Select id="steward-scope" value={global ? 'global' : 'project'} disabled={!!active || !!busy} onChange={(e) => { if (edited && !window.confirm('切换范围会丢弃候选编辑，确定切换？')) return; setGlobal(e.target.value === 'global'); setKind('topics') }}><option value="project">{project ? `当前作品 · ${project.title}` : '未选择作品（可先推荐题材）'}</option><option value="global">全局题材探索（不绑定作品）</option></Select></Field>
        <Field label="岗位任务" htmlFor="steward-kind"><Select id="steward-kind" value={kind} disabled={!!active || !!busy} onChange={(e) => setKind(e.target.value as StewardJob['kind'])}>{Object.entries(KINDS).map(([id, label]) => <option key={id} value={id} disabled={!pid && id !== 'topics'}>{label}</option>)}</Select></Field>
        {kind === 'character_progress' && <>
          <Field label="总结人物" htmlFor="progress-person"><Select id="progress-person" value={profile} onChange={e=>setProfile(e.target.value)}><option value="">选择人物</option>{project?.characters.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</Select></Field>
          <Field label="总结时点" htmlFor="progress-boundary"><Select id="progress-boundary" value={before} onChange={e=>setBefore(e.target.value)}><option value="">当前进度</option>{chapters.map(c=><option key={c.id} value={c.number}>第{c.number}章前</option>)}</Select></Field>
        </>}
        {kind === 'chapter' ? <Field label="已签收章节" htmlFor="steward-chapter"><Select id="steward-chapter" value={cid} onChange={(e) => setCid(e.target.value)} disabled={!!active || !!busy}><option value="">选择要整理的章节</option>{chapters.filter((c) => c.committed_revision !== null).map((c) => <option key={c.id} value={c.id}>第{c.number}章 {c.title} · 已签收 r{c.committed_revision}</option>)}</Select></Field> : null}
        <Field label="任务要求" htmlFor="steward-instruction" hint={kind === 'topics' ? '写题材偏好、篇幅、核心体验和禁区；推荐不是实时市场预测。' : '只整理有证据的内容，不把未来剧情当成初态；缺少依据应提示补充。'}><Textarea id="steward-instruction" rows={5} maxLength={8000} value={instruction} onChange={(e) => setInstruction(e.target.value)} disabled={!!active || !!busy} placeholder="例如：修仙长生，主角谨慎，重视人情与代价，避免无脑碾压。" /></Field>
        {dirty || planDirty ? <Callout tone="warn" title="存在未保存内容">任务只读取服务器保存的设定和已签收正文，不读取编辑器里未保存的内容。请先保存再运行。</Callout> : null}
        <div className="v2-actions"><Button variant="primary" loading={busy === 'generate'} disabled={!!active || data.extraction_running || !!busy || dirty || planDirty || (kind === 'chapter' && !cid) || (kind === 'character_progress' && !profile) || (kind !== 'topics' && !pid)} onClick={() => void start()}>生成{KINDS[kind]}{kind === 'character_progress' ? '' : '候选'}</Button>{active ? <Button disabled={active.cancel_requested || !!busy} onClick={() => void cancel()}>{active.cancel_requested ? '取消中…' : '取消任务'}</Button> : null}</div>
        {data.extraction_running ? <p role="status">章节提炼正在运行，可在记忆资料的章节确认清单中查看。</p> : null}
        <p className="v2-muted">任务由 Bot 模型处理；Bot 可按需委派最多 3 个已配置的专业 Agent，每次委派都会单独记日志并消耗上游额度。不自动保存规划、签收正文或重试。</p>
        <h2>任务历史</h2><div className="v2-steward-history">{data.jobs.length ? data.jobs.map((j) => <button type="button" key={j.id} disabled={!!busy} className={`v2-log-item ${job?.id === j.id ? 'is-active' : ''}`} onClick={() => chooseJob(j.id)}><strong>{KINDS[j.kind]} · {STATUS[j.status] || j.status}</strong><small>{j.mode === 'demo' ? '本地演示 · ' : ''}{j.model} · {new Date(j.created_at).toLocaleString()}</small></button>) : <p className="v2-muted">尚无任务。先在模型中心为“Bot”分配模型。</p>}</div>
      </section>
      <section className="v2-card"><h2>候选结果</h2>{job ? <>
        <p className="v2-muted">{KINDS[job.kind]} · {STATUS[job.status] || job.status}{job.mode === 'demo' ? ' · 演示占位，不是真实 AI 整理' : ''}</p>
        {job.error ? <Callout tone="error" title="任务未完成">{job.error}</Callout> : null}
        {job.status === 'running' ? <p role="status">正在调用岗位模型，结果尚未入库…</p> : null}
        <p>{job.result.summary}</p>
        {job.result.analysis && <>{Object.entries(job.result.analysis.modules).map(([module,items])=><section key={module}><h3>{module}</h3>{items.length ? items.map((item,i)=><p key={i}>{item.text} <small>{item.refs.join('、')}</small></p>) : <p>资料未明确</p>}</section>)}{job.result.analysis.unresolved && <p>{job.result.analysis.unresolved}</p>}</>}
        {job.result.unresolved && <Callout tone="warn" title="记忆待核对">{job.result.unresolved}</Callout>}
        {job.result.memory_audits?.some(a => a.status === 'author_override') ? <Callout tone="warn" title="作者授权越过记忆审查">此候选未完成全部记忆核对，请人工复核。</Callout> : null}
        {job.result.delegations?.length ? <details><summary>Bot 调用的专业 Agent：{job.result.delegations.length}</summary>{job.result.delegations.map((item, index) => <article className="v2-topic" key={`${item.agent}-${index}`}><h3>{item.agent}</h3><p>{item.task}</p><p>{item.output}</p></article>)}</details> : null}
        {job.result.options?.map((topic, i) => <article className="v2-topic" key={i}><h3>{i + 1}. {topic.title} <small>{topic.genre}</small></h3><p>{topic.premise}</p><p><strong>核心吸引力：</strong>{topic.appeal}</p><p><strong>写作风险：</strong>{topic.risks}</p><Button icon={<BookOpen size={15} />} disabled={!!busy} onClick={() => void useTopic(topic)}>以此新建作品</Button></article>)}
        {job.result.settings ? <article className="v2-topic"><Button variant="primary" disabled={!!busy || job.status !== 'completed' || job.project_id !== project?.id} onClick={usePlanning}>采用到作品资料</Button><PlanningCandidate settings={job.result.settings} changes={job.result.character_changes} /></article> : null}
        {job.result.entries ? <>
          <p className="v2-muted">请逐条核对性质、时点和原文。替换已有基线须确认完整候选。</p>
          {entries.map((entry, i) => <article className="v2-memory-entry" key={i}><label><input type="checkbox" aria-label={`确认第${i + 1}条记忆`} checked={included[i] || false} disabled={adopted || !!busy} onChange={(e) => setIncluded((old) => old.map((v, n) => n === i ? e.target.checked : v))} /> {name(entry.holder)} · {STATES[entry.state]}</label><MemoryTiming entry={entry} /><Textarea aria-label={`第${i + 1}条记忆内容`} rows={3} value={entry.text} disabled={adopted || !!busy} onChange={(e) => setEntries((old) => old.map((v, n) => n === i ? { ...v, text: e.target.value } : v))} /><blockquote>证据（{entry.source}）：{entry.evidence}</blockquote></article>)}
          {job.status === 'completed' && !adopted && (job.result.unresolved || JSON.stringify(entries)!==JSON.stringify(job.result.entries)) ? <Button disabled={!!busy || !!active} onClick={()=>void recheck()}>按原始资料重新核对整批候选</Button> : job.status === 'completed' ? <Button variant="primary" disabled={adopted || !!busy || !!active || (job.kind === 'initial' && !included.some(Boolean))} onClick={() => setConfirm(true)}>{adopted ? '此候选已确认' : '确认所选记忆入库'}</Button> : null}
        </> : null}
      </> : <div className="v2-empty"><h3>从任务开始</h3><p>题材给你方案列表；记忆给你带证据、分角色的候选条目。</p></div>}</section>
    </div>
    <section className="v2-card v2-steward-memory"><h2>已确认的写作记忆</h2><p className="v2-muted">初始基线 + 此前已签收章节的记忆，会自动装入六阶写作和声线样本的提示词；来源过期的记忆不装配。规则检查可在“记忆资料”中查看。</p>
      <Select aria-label="已确认记忆归属" value={holder} onChange={(e) => setHolder(e.target.value)}><option value="all">全部归属（作者视图）</option><option value="author">作者事实</option>{project?.characters.map((c) => <option key={c.id} value={c.id}>{c.name}的认知</option>)}</Select>
      {!data.memories.length ? <p>尚未建立初始记忆或章节记忆。请先保存作品资料，再生成初始记忆候选。</p> : data.memories.map((m) => <div key={m.id} className="v2-topic"><h3>{m.kind === 'initial' ? '故事开始前 · 初始记忆' : `第${m.chapter_number}章后 · 章节记忆`} · {m.valid ? '有效' : '来源已变化，需重新整理'}</h3>{m.entries.filter((e) => holder === 'all' || e.holder === holder).map((e, i) => <p key={i}><strong>{name(e.holder)} · {STATES[e.state]}：</strong>{e.text}</p>)}</div>)}
    </section>
    {error ? <Callout tone="error" title="岗位操作失败">{error}</Callout> : null}
    <Modal open={confirm} onOpenChange={(open) => { if (!busy) setConfirm(open) }} dismissible={!busy} title="确认记忆入库" description="你正在确认模型候选，不是签收正文。" footer={<><Button disabled={!!busy} onClick={() => setConfirm(false)}>取消</Button><Button variant="primary" loading={busy === 'adopt'} onClick={() => void adopt()}>确认保存记忆</Button></>}><p>将保存 {included.filter(Boolean).length} 条记忆，用于后续写作。请核对角色归属与原文证据。</p><p>如果已有同一时点的记忆，将保留旧版本并替换当前版本；之后章节的记忆需要重新整理，已有稿件会标为需更新，不会被覆盖。</p>{error ? <Callout tone="error" title="保存失败">{error}</Callout> : null}</Modal>
  </div>
}

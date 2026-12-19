import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, Download, MessageSquare, Play, RefreshCw, Square, X } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Field, Select } from '../components/ui'
import { useWorkspace } from '../workspace'
import { ALL_ROLES, STATUS, v2, type Log } from './api'
import { creationApi, CREATION_LABELS, type CreationKind, type CreationRevision, type CreationState, type PlanValue } from './creationApi'
import { RetainedOutput } from './RetainedOutput'
import { splitObservationText } from './observationText'
import './creation.css'

const LABELS: Record<string, string> = {
  incomplete_options: '待补充方向', missing: '缺少或超长的字段',
  reply: '主编回复', assumptions: '暂定假设', questions: '需要对齐', recommendation: '推荐方向', options: '可选方向',
  key: '编号', title: '名称', premise: '故事主张', conflict: '核心冲突', appeal: '阅读吸引力', ending: '结局 / 章末落点', risks: '风险',
  summary: '整体说明', opening: '开篇 / 承接', character_arcs: '人物弧光', world_rules: '世界规则', arcs: '全书各纲',
  goal: '阶段任务', turning_point: '关键转折', outcome: '结果与变化', handoff: '后续承接', threads: '伏笔与承诺', promise: '承诺', setup: '建立位置', payoff: '兑现计划',
  state: '状态', sections: '本纲各节', mission: '明面任务', completion: '完成标志', entry: '进入条件', events: '关键事件与代价',
  chapters: '本节各章', viewpoint: '视角', progression: '信息与情绪推进', constraints: '边界与伏笔任务', hypotheses: '诊断假设',
  cause: '原因', evidence: '原文依据', level: '修复层级', proposal: '修复方案', impact: '影响范围', issues: '发现的问题', severity: '严重度',
  problem: '问题', suggestion: '建议', reviewer: '审阅岗位', specialist_opinions: '专项意见', role: '岗位', output: '意见', reports: '独立报告', result: '报告内容',
}
const VALUES: Record<string, string> = { planned: '计划中，尚未发生', major: '重大', minor: '一般', info: '提示', prose: '正文', chapter: '章', section: '节', arc: '纲', book: '全书' }
const PLAN_STATUS: Record<string, string> = { proposed: '待确认', approved: '已确认', rejected: '已拒绝', superseded: '已替代' }
export function ReadValue({ value }: { value: PlanValue }) {
  if (Array.isArray(value)) return <ol className="creation-records">{value.map((item, i) => <li key={i}><ReadValue value={item} /></li>)}</ol>
  if (value && typeof value === 'object') return <dl className="creation-fields">{Object.entries(value).map(([k, v]) => <div key={k}><dt>{LABELS[k] || k}</dt><dd><ReadValue value={v} /></dd></div>)}</dl>
  const text = String(value ?? '')
  return <span>{ALL_ROLES.find((r) => r.id === text)?.name || VALUES[text] || text}</span>
}
function records(r: CreationRevision | undefined, field: string): Array<{ key: string; title: string }> {
  const list = r?.content[field]
  return Array.isArray(list) ? list.filter((x): x is { key: string; title: string } => !!x && typeof x === 'object' && !Array.isArray(x) && typeof x.key === 'string' && typeof x.title === 'string') : []
}
function ReturnedText({ text, streaming }: { text: string; streaming: boolean }) {
  return <div className="creation-returned">{splitObservationText(text, streaming).map((block) => block.kind === 'separator'
    ? <hr key={block.start} /> : <div key={block.start} className={`creation-returned-${block.kind}`}>{block.text}</div>)}</div>
}

export function CreationDesk() {
  const { project, chapters, activeChapterId, refreshProject, openChapter, setView, notify, progressTarget } = useWorkspace()
  const pid = project?.id
  const [state, setState] = useState<CreationState>({ revisions: [], jobs: [], links: [] })
  const [kind, setKind] = useState<CreationKind>('direction')
  const [selectedId, setSelectedId] = useState('')
  const [parentId, setParentId] = useState('')
  const [target, setTarget] = useState('')
  const [instruction, setInstruction] = useState('')
  const [designMode,setDesignMode]=useState('auto')
  const [resumeLimit,setResumeLimit]=useState('')
  const [reason, setReason] = useState('')
  const [choice, setChoice] = useState('')
  const [reviewChapter, setReviewChapter] = useState(activeChapterId || '')
  const [startChapter, setStartChapter] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [logs, setLogs] = useState<Log[]>([])
  const [rebind, setRebind] = useState(false)
  const [bindings, setBindings] = useState<string[]>([])
  const [loadedProject, setLoadedProject] = useState('')
  const appliedProgressTarget = useRef<typeof progressTarget>(null)
  const generation = useRef(0)
  const ownJob = useRef('')
  const selected = state.revisions.find((r) => r.id === selectedId)
  const parents = state.revisions.filter((r) => r.kind === ({ book: 'direction', arc: 'book', chapters: 'arc' } as Record<string, string>)[kind] && r.status === 'approved' && r.valid)
  const parent = parents.find((r) => r.id === parentId)
  const targets = records(parent, kind === 'arc' ? 'arcs' : 'sections')
  const active = state.jobs.find((j) => j.status === 'running')
  const disabled = !!busy || !!active

  const load = async (id: string, epoch: number) => {
    const next = await creationApi.state(id)
    if (generation.current !== epoch) return
    setState(next)
    setLoadedProject(id)
    const finished = next.jobs.find((j) => j.id === ownJob.current && j.status !== 'running')
    if (finished) ownJob.current = ''
    setSelectedId((current) => finished?.result.revision_id || (next.revisions.some((r) => r.id === current) ? current : next.revisions[0]?.id || ''))
    const latest = next.jobs.find((j) => j.status === 'running') || next.jobs[0]
    if (latest) {
      const response = await v2.logs({ project_id: id, run_id: latest.id, limit: '8', observation_only: '1' })
      if (generation.current === epoch) setLogs(response.logs.reverse())
    } else setLogs([])
  }
  useEffect(() => {
    const epoch = ++generation.current
    ownJob.current = ''
    setLoadedProject('')
    setState({ revisions: [], jobs: [], links: [] }); setSelectedId(''); setParentId(''); setTarget(''); setInstruction(''); setReason(''); setError(''); setLogs([]); setBusy(''); setStartChapter(''); setReviewChapter('')
    if (!pid) return
    let pending = false
    const poll = async () => { if (pending) return; pending = true; try { await load(pid, epoch) } catch (err) { if (generation.current === epoch) setError(errorMessage(err)) } finally { pending = false } }
    void poll()
    const interval = window.setInterval(() => void poll(), 1800)
    return () => { generation.current++; window.clearInterval(interval) }
  }, [pid])
  useEffect(() => { setChoice(selected?.decision_data.option_key || String(selected?.content.recommendation || '')); setReason(''); setRebind(false); setBindings([]) }, [selectedId])
  useEffect(() => { if (!parents.some((r) => r.id === parentId)) setParentId(parents[0]?.id || '') }, [kind, state.revisions, parentId])
  useEffect(() => { if (!targets.some((r) => r.key === target)) setTarget(targets[0]?.key || '') }, [parentId, kind, state.revisions, target])
  useEffect(() => {
    if (!progressTarget || progressTarget === appliedProgressTarget.current || progressTarget.projectId !== pid || loadedProject !== pid || progressTarget.target.view !== 'creation') return
    const destination = progressTarget.target
    const revision = state.revisions.find((r) => r.id === destination.revision_id)
    // 进度入口绑定具体版本与范围；轮询不覆盖作者之后手动选择的版本。
    appliedProgressTarget.current = progressTarget
    if (destination.kind && destination.kind in CREATION_LABELS) setKind(destination.kind as CreationKind)
    if (revision) setSelectedId(revision.id)
    setParentId(destination.parent_id || revision?.parent_id || '')
    setTarget(destination.target_key || revision?.target_key || '')
    if (destination.chapter_id) setReviewChapter(destination.chapter_id)
  }, [progressTarget, pid, loadedProject, state.revisions])
  useEffect(() => {
    if (!instruction.trim() && !reason.trim()) return
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const navigation = (event: Event) => { if (!window.confirm('主编工作区有未提交文字，确定离开？')) event.preventDefault() }
    window.addEventListener('beforeunload', unload); window.addEventListener('novel-v2-navigation', navigation)
    return () => { window.removeEventListener('beforeunload', unload); window.removeEventListener('novel-v2-navigation', navigation) }
  }, [instruction, reason])
  const act = async (name: string, run: (current: () => boolean) => Promise<void>) => {
    if (!pid) return
    const epoch = generation.current
    setBusy(name); setError('')
    try { await run(() => generation.current === epoch); if (generation.current === epoch) await load(pid, epoch) }
    catch (err) { if (generation.current === epoch) setError(errorMessage(err)) }
    finally { if (generation.current === epoch) setBusy('') }
  }
  const start = () => void act('start', async (current) => {
    const sameScope = selected?.kind === kind && (kind === 'direction' || kind === 'book' || (selected.parent_id === parentId && selected.target_key === target))
    const result = await creationApi.start(pid!, { kind, instruction, parent_id: parentId, target_key: target, source_revision_id: kind === 'diagnosis' || sameScope ? selectedId : '', chapter_id: reviewChapter, start_chapter_id: startChapter, ...(kind==='book' && designMode!=='auto'?{character_task:designMode}:{}) })
    if (!current()) return
    ownJob.current = result.job.id
    setInstruction(''); notify('success', '创作任务已启动。')
  })
  if (!project) return <main className="v2-page"><h1>创作主编</h1><p>请先新建或选择作品。</p></main>
  if (project.plot_enabled) return <main className="v2-page"><h1>剧情规划</h1><p>{project.title} 已启用区间创作。在 Bot 中查看全书节点、修订规划或继续当前节。</p><Button onClick={()=>setView('steward')}>打开剧情生成流程</Button></main>
  return <main className="v2-page creation-desk" aria-label="创作主编">
    <div className="v2-page-head"><div><h1>创作主编</h1><p>{project.title} · 全书 → 纲 → 节 → 章 → 六阶正文</p></div><div className="v2-actions"><Button onClick={() => setView('plan')}>作品资料</Button><Button icon={<RefreshCw size={15} />} disabled={!!busy} onClick={() => void act('refresh', async () => {})}>刷新</Button></div></div>
    {error ? <Callout tone="error" title="未完成操作">{error}</Callout> : null}
    <div className="creation-layout">
      <aside className="creation-history"><h2>创作版本</h2>
        {!state.revisions.length ? <p className="v2-muted">尚无创作方案。</p> : state.revisions.map((r) => <button key={r.id} className={`creation-history-item ${selectedId === r.id ? 'is-active' : ''}`} onClick={() => setSelectedId(r.id)}><strong>{CREATION_LABELS[r.kind]} {r.target_key} · r{r.revision}</strong><span>{PLAN_STATUS[r.status]}{!r.valid ? ' · 已过期' : ''}{r.mode === 'demo' ? ' · 演示' : ''}</span><small>{new Date(r.created_at).toLocaleString()}</small></button>)}
      </aside>
      <section className="creation-main">
        <div className="creation-compose"><h2><MessageSquare size={17} /> 与主编工作</h2>
          <div className="creation-selects"><Field label="本次任务" htmlFor="creation-kind"><Select id="creation-kind" value={kind} onChange={(e) => setKind(e.target.value as CreationKind)} disabled={disabled}>{Object.entries(CREATION_LABELS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</Select></Field>
          {['book', 'arc', 'chapters'].includes(kind) ? <Field label="已确认上级" htmlFor="creation-parent"><Select id="creation-parent" value={parentId} onChange={(e) => setParentId(e.target.value)} disabled={disabled}><option value="">请选择已确认版本</option>{parents.map((r) => <option value={r.id} key={r.id}>{CREATION_LABELS[r.kind]} {r.target_key} · r{r.revision}</option>)}</Select></Field> : null}
          {['arc', 'chapters'].includes(kind) ? <Field label={kind === 'arc' ? '展开哪一纲' : '当前节'} htmlFor="creation-target"><Select id="creation-target" value={target} onChange={(e) => setTarget(e.target.value)} disabled={disabled}><option value="">请选择</option>{targets.map((r) => <option value={r.key} key={r.key}>{r.key} · {r.title}</option>)}</Select></Field> : null}
          {kind === 'review' ? <Field label="复查章节最新定稿" htmlFor="creation-review-chapter"><Select id="creation-review-chapter" value={reviewChapter} onChange={(e) => setReviewChapter(e.target.value)}><option value="">请选择章节</option>{chapters.map((c) => <option key={c.id} value={c.id}>第{c.number}章 {c.title}</option>)}</Select></Field> : null}
          {kind === 'chapters' ? <Field label="章纲起点" htmlFor="creation-start-chapter"><Select id="creation-start-chapter" value={startChapter} onChange={(e) => setStartChapter(e.target.value)}><option value="">追加新章 / 沿用本节原起点</option>{chapters.map((c) => <option key={c.id} value={c.id}>从第{c.number}章 {c.title} 重新规划</option>)}</Select></Field> : null}</div>
          {kind === 'diagnosis' ? <p className="v2-muted">诊断对象：{selected ? `${CREATION_LABELS[selected.kind]} ${selected.target_key} r${selected.revision}` : '请先选择左侧版本'}</p> : null}
          <label htmlFor="creation-instruction">想法、要求或修改意见</label><textarea id="creation-instruction" rows={4} maxLength={8000} value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="说说你想写的故事，或指出当前方案哪里不满意。" />
          {kind==='book' && <Field label="人物任务" htmlFor="design-mode"><Select id="design-mode" value={designMode} onChange={e=>setDesignMode(e.target.value)}><option value="auto">沿用已有角色；空作品初始设计</option><option value="initial_design">初始设计或明确修订人设</option><option value="continuity">仅核对人物连续性</option></Select></Field>}
          <div className="v2-actions"><Button variant="primary" icon={<Play size={15} />} disabled={disabled || (['book', 'arc', 'chapters'].includes(kind) && !parentId) || (kind === 'diagnosis' && !selected) || (kind === 'review' && !reviewChapter)} onClick={start}>启动{CREATION_LABELS[kind]}</Button>{active ? <Button icon={<Square size={14} />} disabled={!!busy || active.cancel_requested} onClick={() => void act('cancel', async () => { await creationApi.cancel(pid!, active.id) })}>{active.cancel_requested ? '取消中' : '取消任务'}</Button> : null}</div>
        </div>
        {selected ? <article className="creation-document" aria-label="规划候选"><header><h2>{CREATION_LABELS[selected.kind]} {selected.target_key} · r{selected.revision}</h2><span>{PLAN_STATUS[selected.status]} · {selected.mode === 'demo' ? '本地演示，非 AI 创作' : selected.model}</span></header>
          {!selected.valid ? <Callout tone="warn" title="此版本已过期">{selected.invalid_reason}</Callout> : null}
          {Array.isArray(selected.content.memory_audits) && selected.content.memory_audits.some(a => a && typeof a === 'object' && !Array.isArray(a) && a.status === 'author_override') ? <Callout tone="warn" title="作者授权越过记忆审查">此候选未完成全部记忆核对，请人工复核。</Callout> : null}
          {selected.reason ? <p>作者决定：{selected.reason}</p> : null}
          <ReadValue value={selected.content} />
          {selected.decision_data.option_key && <p>已确认方向 {selected.decision_data.option_key}</p>}
          {Array.isArray(selected.content.incomplete_options) && <details><summary>查看主编原文</summary><RetainedOutput pid={pid!} runId={selected.job_id} stage="主编原文" /></details>}
          {selected.status === 'proposed' ? <div className="creation-decision">
            {selected.kind === 'direction' ? <Field label="确认的故事方向" htmlFor="creation-choice"><Select id="creation-choice" value={choice} onChange={(e) => setChoice(e.target.value)}><option value="">选择完整方向</option>{records(selected, 'options').map((o) => <option key={o.key} value={o.key}>{o.title}</option>)}</Select></Field> : null}
            <label htmlFor="creation-reason">决定理由与影响</label><textarea id="creation-reason" rows={2} maxLength={3000} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="拒绝方案或替换已有规划时必填。" />
            <div className="v2-actions"><Button icon={<Check size={15} />} variant="primary" disabled={disabled || !selected.valid || (selected.kind === 'direction' && !choice)} onClick={() => void act('approve', async (current) => { await creationApi.decide(pid!, selected.id, { decision: 'approve', reason, option_key: choice }); if (current()) setReason('') })}>确认此版本</Button><Button icon={<X size={15} />} disabled={disabled || !reason.trim()} onClick={() => void act('reject', async (current) => { await creationApi.decide(pid!, selected.id, { decision: 'reject', reason }); if (current()) setReason('') })}>拒绝并留意见</Button></div>
          </div> : null}
          {selected.kind === 'chapters' && selected.status === 'approved' && selected.valid ? <div className="creation-decision">
            <label><input type="checkbox" checked={rebind} onChange={(e) => setRebind(e.target.checked)} /> 将此版章纲接到已有章节</label>
            {rebind ? records(selected, 'chapters').map((p, i) => <Field key={p.key} label={`${p.key} · ${p.title}`} htmlFor={`bind-${i}`}><Select id={`bind-${i}`} value={bindings[i] || ''} onChange={(e) => setBindings((old) => { const next = [...old]; next[i] = e.target.value; return next })}><option value="">选择对应章节</option>{chapters.map((c) => <option key={c.id} value={c.id}>第{c.number}章 {c.title}</option>)}</Select></Field>) : null}
            <Button icon={<ArrowRight size={15} />} disabled={disabled || (rebind && (bindings.length !== records(selected, 'chapters').length || bindings.some((b) => !b)))} onClick={() => void act('materialize', async (current) => { if (rebind && !window.confirm('更新所选章节的标题和章纲，并将旧稿标为待复核。正文与签收历史保留。确定交接？')) return; const result = await creationApi.materialize(pid!, selected.id, rebind ? bindings : []); if (!current()) return; await refreshProject(); notify('success', `已交接 ${result.chapter_ids.length} 个章节。`) })}>交给六阶</Button>
            <div className="v2-actions">{state.links.filter((l) => l.revision_id === selected.id).map((l) => <Button key={l.chapter_id} onClick={() => { openChapter(l.chapter_id); setView('canvas') }}>打开 {l.plan_key} 六阶</Button>)}</div>
          </div> : null}
        </article> : null}
        <section className="creation-jobs"><h2>调用与任务</h2>
          {state.jobs[0]?.can_resume && <div><label>根任务总预算 <input type="number" min={1} max={100} value={resumeLimit} placeholder={String(state.jobs[0].max_calls)} onChange={e=>setResumeLimit(e.target.value)}/></label><Button disabled={disabled} onClick={()=>void act('resume',async current=>{const r=await creationApi.start(pid!,{resume_job_id:state.jobs[0].id,...(resumeLimit?{max_calls:Number(resumeLimit)}:{})});if(current()) ownJob.current=r.job.id})}>核验并续接未完成岗位</Button></div>}
          {logs.map((log) => <details key={log.id} open={log.status === 'running'}><summary>{ALL_ROLES.find((r) => r.id === log.node_id)?.name || log.node_id} · {STATUS[log.status] || log.status}</summary>{log.error ? <p role="alert">{log.error}</p> : null}<details><summary>上游推理内容 / 摘要</summary><ReturnedText text={log.reasoning || '接口尚未返回可展示内容。'} streaming={log.status === 'running'} /></details><ReturnedText text={log.output || '等待返回内容…'} streaming={log.status === 'running'} /></details>)}
          {state.jobs.slice(0, 12).map((j) => <div className="creation-job" key={j.id}><strong>{CREATION_LABELS[j.kind]} · {STATUS[j.status] || j.status}</strong><span>{j.instruction}</span>{j.error ? <span role="alert">{j.error}</span> : null}{j.status === 'failed' && <RetainedOutput key={j.id} pid={project.id} runId={j.id} stage="专业任务停止时的模型返回" />}</div>)}
          {state.revisions.length ? <Button icon={<Download size={15} />} onClick={() => { const url = URL.createObjectURL(new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' })); const a = document.createElement('a'); a.href = url; a.download = 'creation-history.json'; a.click(); URL.revokeObjectURL(url) }}>导出创作记录</Button> : null}
        </section>
      </section>
    </div>
  </main>
}

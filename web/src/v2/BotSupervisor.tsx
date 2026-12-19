import { PlotPanel } from './PlotPanel'
import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRight, BookOpen, Bot, Brain, Check, CircleHelp, Clock3, FileText, Globe2, History, MessageSquare, Play, RefreshCw, ScrollText, Settings2, Square, Workflow } from 'lucide-react'
import { errorMessage } from '../api'
import { Badge, Button, Callout, Field, Input, Select, Textarea } from '../components/ui'
import { useWorkspace, type ViewKind } from '../workspace'
import { ALL_ROLES, STATUS, v2, type Log } from './api'
import { botApi, type BotMode, type BotState, type BotStep, type BotTask } from './botApi'
import { RetainedOutput } from './RetainedOutput'
import { splitObservationText } from './observationText'
import { BotCreationDecision } from './BotCreationDecision'
import { BotMemoryDecision } from './BotMemoryDecision'
import { BotManuscript } from './BotManuscript'
import { BotJudgeDecision, type JudgeRecommendations } from './BotJudgeDecision'
import { BotQuestions } from './BotQuestions'
import './bot.css'

const TASK_STATUS: Record<string, string> = { running: '执行中', awaiting_author: '等你确认', completed: '已完成', failed: '未完成', cancelled: '已取消', budget_exhausted: '调用额度受限', step_limit: '已达调度步数上限' }
const STEP_STATUS: Record<string, string> = { proposed: '计划，尚未委派', dispatching: '正在委派', running: '执行中', completed: '已完成', paused: '待作者处理', failed: '未完成', cancelled: '已取消' }
const PHASES: Record<string, string> = { planning: 'Bot 正在分析要求', dispatching: 'Bot 正在委派', waiting_child: '专业 Agent 正在执行', cancelling: '等待当前调用停止', finished: '本次任务已停止' }
const ACTIONS: Record<string, string> = {
  direction: '故事方向', book: '全书规划', arc: '纲与节', chapters: '本节章纲',
  diagnosis: '反馈诊断', review: '定稿复查', materialize: '章纲交接', writing: '六阶写作',
  settings: '作品设定', initial_memory: '初始记忆', chapter_memory: '章节记忆',
  reply: 'Bot 答复', ask: '需要你决定', author_response: '你的回答',
}
const AGENTS: Record<string, string> = {
  direction: '创作主编', book: '全书策划与专项策划', arc: '纲策划与节策划', chapters: '章策划',
  diagnosis: '创作主编', review: '演员、读者观察与裁判', materialize: '章纲交接程序',
  writing: '六阶写作 Agent', settings: '设定整理', initial_memory: '记忆整理', chapter_memory: '记忆整理',
}
const emptyState = (): BotState => ({ tasks: [], active_task_id: null })
const resultString = (step: BotStep, key: string) => typeof step.result?.[key] === 'string' ? step.result[key] as string : ''
const taskTone = (status: string) => status === 'completed' ? 'ok' : status === 'failed' ? 'error' : status === 'awaiting_author' || status === 'budget_exhausted' ? 'warn' : 'neutral'
// 旧任务只转换显示文案；数据库中的原始失败和响应继续保留。
const taskError = (message: string) => message === 'Bot 返回未通过校验：JSONDecodeError'
  ? 'Bot 返回的调度格式有误，尚未派工。原始返回和你已提交的回答均已保留。'
  : message.replace(/^[A-Z][A-Z0-9_]+:\s*/, '')

function ReturnedText({ text, running = false }: { text: string; running?: boolean }) {
  return <div className="bot-returned">{splitObservationText(text, running).map((block) => {
    if (block.kind === 'separator') return <hr key={block.start} />
    if (block.kind === 'heading') return <h4 key={block.start}>{block.text}</h4>
    if (block.kind === 'code') return <pre key={block.start}>{block.text}</pre>
    if (block.kind === 'quote') return <blockquote key={block.start}>{block.text}</blockquote>
    if (block.kind === 'item') return <div className="bot-returned-item" key={block.start}><span>{block.marker}</span><span>{block.text}</span></div>
    return <p key={block.start}>{block.text}</p>
  })}</div>
}

function BotCalls({ pid, task }: { pid: string; task: BotTask }) {
  const [target, setTarget] = useState(task.id)
  const [logs, setLogs] = useState<Log[]>([])
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(false)
  const targets = [{ id: task.id, label: 'Bot 统筹', chapterId: '' }, ...task.steps.flatMap((step) => {
    const id = step.child_id || resultString(step, 'run_id') || resultString(step, 'job_id')
    if (!id) return []
    return [{ id, label: `${step.index}. ${ACTIONS[step.action] || step.action}`, chapterId: step.child_type === 'writing' || step.action === 'writing' ? step.chapter_id || resultString(step, 'chapter_id') || task.chapter_id || '' : '' }]
  })]
  const current = targets.find((item) => item.id === target) || targets[0]
  useEffect(() => {
    let disposed = false, pending = false
    setLogs([]); setError('')
    const load = async () => {
      if (pending) return
      pending = true; setLoading(true)
      try {
        const data = await v2.logs({ project_id: pid, run_id: current.id, chapter_id: current.chapterId, observation_only: '1' })
        // 作品、父任务或子任务切换后，旧请求不能覆盖新的观察范围。
        if (!disposed) { setLogs([...data.logs].reverse()); setError('') }
      } catch (err) { if (!disposed) setError(errorMessage(err)) }
      finally { pending = false; if (!disposed) setLoading(false) }
    }
    void load()
    const timer = task.status === 'running' ? window.setInterval(() => void load(), 1400) : undefined
    return () => { disposed = true; if (timer) window.clearInterval(timer) }
  }, [pid, task.id, task.status, current.id, current.chapterId, refresh])
  return <section className="bot-calls" aria-label="真实模型调用">
    <div className="bot-section-head"><h3>模型调用记录</h3><Button size="sm" icon={<RefreshCw size={14} />} disabled={loading} onClick={() => setRefresh((value) => value + 1)}>刷新记录</Button></div>
    <Field label="调用记录范围" htmlFor="bot-call-target"><Select id="bot-call-target" value={current.id} onChange={(event) => setTarget(event.target.value)}>{targets.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</Select></Field>
    {error ? <Callout tone="error" title="调用记录未能读取">{error}</Callout> : null}
    {!logs.length ? <p className="v2-muted">{loading ? '正在读取调用记录…' : '此任务暂无模型调用记录。'}</p> : logs.map((log, index) => <details className="bot-call" key={log.id} open={log.status === 'running' || undefined}>
      <summary><span>{index + 1}. {ALL_ROLES.find((role) => role.id === log.node_id)?.name || log.node_id}</span><span>{STATUS[log.status] || log.status}</span></summary>
      <p className="v2-muted">{log.provider_name} · {log.model}{log.elapsed_seconds ? ` · ${log.elapsed_seconds.toFixed(1)} 秒` : ''}</p>
      {log.error ? <Callout tone="error" title="调用未完成">{log.error}</Callout> : null}
      <details className="bot-call-pane"><summary>上游推理内容 / 摘要</summary>{log.reasoning ? <ReturnedText text={log.reasoning} running={log.status === 'running'} /> : <p className="v2-muted">接口未返回可展示的推理内容。</p>}</details>
      <details className="bot-call-pane" open><summary>实际生成输出</summary>{log.output ? <ReturnedText text={log.output} running={log.status === 'running'} /> : <p className="v2-muted">尚未收到生成输出。</p>}</details>
    </details>)}
  </section>
}

export function BotSupervisor({ onOpenSteward, onOpenWorkbench, workspaceOpen }: {
  onOpenSteward: (jobId?: string) => void; onOpenWorkbench: (view: ViewKind) => void; workspaceOpen: boolean
}) {
  const { project, chapters, dirty, planDirty, openChapter, setView, notify, refreshProject } = useWorkspace()
  const [plotOn,setPlotOn]=useState(false)
  const pid = project?.id
  const [state, setState] = useState<BotState>(emptyState)
  const [selectedId, setSelectedId] = useState('')
  const [instruction, setInstruction] = useState('')
  const [scope, setScope] = useState<'project' | 'chapter'>('project')
  const [chapterId, setChapterId] = useState('')
  const [maxCalls, setMaxCalls] = useState('12')
  const [busy, setBusy] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  const generation = useRef(0)
  const requestNumber = useRef(0)
  const version = useRef('')
  const [contextId, setContextId] = useState('')
  const submitting = useRef(false)
  const navigationApproved = useRef(false)
  const selected = state.tasks.find((task) => task.id === selectedId) || state.tasks[0]
  const active = state.tasks.find((task) => task.id === state.active_task_id && task.status === 'running') || state.tasks.find((task) => task.status === 'running')
  const budgetValid = /^\d+$/.test(maxCalls) && Number(maxCalls) >= 1 && Number(maxCalls) <= 30

  const load = useCallback(async (epoch: number, conditional = false) => {
    if (!pid) return
    const request = ++requestNumber.current
    try {
      const next = conditional && version.current ? await botApi.changes(pid, version.current) : await botApi.state(pid)
      if (generation.current !== epoch || request !== requestNumber.current) return
      setLoadError('')
      if ('unchanged' in next) return
      version.current = next.version || ''
      setState(next)
      setSelectedId((id) => next.tasks.some((task) => task.id === id) ? id : next.active_task_id || next.tasks[0]?.id || '')
    } catch (err) { if (generation.current === epoch && request === requestNumber.current) setLoadError(errorMessage(err)) }
    finally { if (generation.current === epoch && request === requestNumber.current) setLoading(false) }
  }, [pid])
  useEffect(() => {
    const epoch = ++generation.current
    version.current = ''; setContextId(''); setState(emptyState()); setSelectedId(''); setLoading(!!pid); setError(''); setLoadError('')
    if (!pid) return
    let pending = false
    const poll = async () => { if (pending) return; pending = true; try { await load(epoch, true) } finally { pending = false } }
    void poll()
    const timer = window.setInterval(() => void poll(), 1800)
    return () => { generation.current++; requestNumber.current++; window.clearInterval(timer) }
  }, [pid, load])
  useEffect(() => {
    if (!instruction.trim()) return
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const navigation = (event: Event) => {
      if (event instanceof CustomEvent && ['bot-task', 'bot-answer'].includes(event.detail?.scope)) return
      if (workspaceOpen && (!(event instanceof CustomEvent) || event.detail?.scope !== 'bot-project-change')) return
      if (!navigationApproved.current && !window.confirm('给 Bot 的要求尚未提交，离开会丢弃这些文字。确定离开？')) event.preventDefault()
    }
    window.addEventListener('beforeunload', unload); window.addEventListener('novel-v2-navigation', navigation)
    return () => { window.removeEventListener('beforeunload', unload); window.removeEventListener('novel-v2-navigation', navigation) }
  }, [instruction, workspaceOpen])
  const updateTask = (task: BotTask) => {
    requestNumber.current++
    setState((old) => ({ tasks: [task, ...old.tasks.filter((item) => item.id !== task.id)], active_task_id: task.status === 'running' ? task.id : old.active_task_id === task.id ? null : old.active_task_id }))
  }
  const start = async (mode: BotMode) => {
    if (!pid || submitting.current || active || !instruction.trim() || !budgetValid || dirty || planDirty || (scope === 'chapter' && !chapterId)) return
    if (!window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-task' } }))) return
    const epoch = generation.current
    const submittedInstruction = instruction.trim()
    submitting.current = true; setBusy(mode); setError('')
    try {
      const { task } = await botApi.start(pid, { instruction: submittedInstruction, author_note: submittedInstruction, mode, max_calls: Number(maxCalls), ...(contextId ? { context_task_id: contextId } : {}), ...(scope === 'chapter' ? { chapter_id: chapterId } : {}) })
      if (generation.current !== epoch) return
      updateTask(task); setSelectedId(task.id); setContextId(task.id); setInstruction('')
      notify('success', mode === 'discuss' ? 'Bot 已收到你的讨论要求。' : '任务已交给 Bot 统筹。')
    } catch (err) { if (generation.current === epoch) setError(errorMessage(err)) }
    finally { if (generation.current === epoch) { submitting.current = false; setBusy('') } }
  }
  const cancel = async () => {
    if (!pid || !active || busy) return
    const epoch = generation.current
    setBusy('cancel'); setError('')
    try { const { task } = await botApi.cancel(pid, active.id); if (generation.current === epoch) updateTask(task) }
    catch (err) { if (generation.current === epoch) setError(errorMessage(err)) }
    finally { if (generation.current === epoch) setBusy('') }
  }
  const continueTask = async (goal: string, mode: BotMode = 'execute', cid = '', submitted = '', authorNote = '') => {
    if (!budgetValid) throw new Error('请填写 1 至 30 的调用上限。')
    if (!pid || submitting.current || active || dirty || planDirty) throw new Error('请先保存当前修改或等待运行结束。')
    if (!window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-task', submitted } }))) throw new Error('已保留未提交的修改，没有开始下一轮。')
    const epoch = generation.current
    submitting.current = true; setBusy('continue'); setError('')
    try {
      const { task } = await botApi.start(pid, { instruction: goal, author_note: authorNote, mode, max_calls: Number(maxCalls), ...(selected ? { context_task_id: selected.id } : {}), ...(cid ? { chapter_id: cid } : {}) })
      if (generation.current !== epoch) return
      updateTask(task); setSelectedId(task.id); setContextId(task.id)
    } catch (err) { if (generation.current === epoch) setError(errorMessage(err)); throw err }
    finally { if (generation.current === epoch) { submitting.current = false; setBusy('') } }
  }
  const changed = async () => {
    const epoch = generation.current
    await refreshProject()
    if (generation.current === epoch) await load(epoch)
  }
  const goToChapter = (id: string) => {
    if (instruction.trim() && !window.confirm('给 Bot 的要求尚未提交，打开六阶会丢弃这些文字。继续？')) return
    // openChapter 与 setView 都触发导航事件；同一次明确跳转只确认一次。
    navigationApproved.current = true
    setInstruction('')
    try { openChapter(id); setView('canvas') } finally { navigationApproved.current = false }
  }
  const showResults = (step: BotStep) => {
    const summary = resultString(step, 'summary')
    const ids = step.result?.chapter_ids
    const chapterIds = Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : []
    const cid = resultString(step, 'chapter_id') || step.chapter_id || selected?.chapter_id
    return <>
      {summary ? <p className="bot-step-summary">{summary}</p> : null}
      <div className="v2-actions">
        {step.child_type === 'creation' || resultString(step, 'revision_id') ? <Button size="sm" icon={<ArrowRight size={14} />} onClick={() => setView('creation')}>前往主编审阅</Button> : null}
        {step.child_type === 'steward' || resultString(step, 'job_id') ? <Button size="sm" icon={<ArrowRight size={14} />} onClick={() => onOpenSteward(resultString(step, 'job_id') || step.child_id)}>查看设定与记忆候选</Button> : null}
        {step.action === 'writing' && cid ? <Button size="sm" icon={<ArrowRight size={14} />} disabled={dirty || planDirty} onClick={() => goToChapter(cid)}>打开六阶结果</Button> : null}
        {chapterIds.map((id, index) => <Button size="sm" key={id} icon={<ArrowRight size={14} />} disabled={dirty || planDirty} onClick={() => goToChapter(id)}>{chapters.find((chapter) => chapter.id === id)?.title || `交接章节 ${index + 1}`} · 六阶</Button>)}
      </div>
    </>
  }
  if (!project) return <section className="bot-no-project"><h2>从一部作品开始</h2><p>先选择作品，再把目标、问题或修改意见交给 Bot。</p><div className="v2-actions"><Button variant="primary" onClick={() => setView('bookshelf')}>前往书架</Button><Button onClick={() => onOpenSteward()}>探索题材</Button></div></section>
  const disabled = loading || !!busy || !!active || !instruction.trim() || !budgetValid || dirty || planDirty || (scope === 'chapter' && !chapterId)
  const decisionDisabled = !!busy || !!active || dirty || planDirty
  const delivery = [...(selected?.steps || [])].reverse().find((step) => step.status === 'completed' && step.child_id)
  const writingStep = [...(selected?.steps || [])].reverse().find((step) => step.action === 'writing' && step.child_id)
  const decisionChapter = writingStep?.chapter_id || (writingStep ? resultString(writingStep, 'chapter_id') : '') || selected?.chapter_id || ''
  return <div className="bot-supervisor">
    <div className="bot-quick-tools" role="toolbar" aria-label="Bot 创作工具">
      {([{ id: 'bookshelf', label: '作品管理', icon: BookOpen }, { id: 'plan', label: '作品资料', icon: Globe2 }, { id: 'creation', label: '规划与方案', icon: Workflow }, { id: 'write', label: '正文与签收', icon: FileText }, { id: 'memory', label: '记忆资料', icon: Brain }, { id: 'models', label: '模型与路由', icon: Settings2 }, { id: 'logs', label: '调用记录', icon: ScrollText }] as const).map((tool) => <Button size="sm" key={tool.id} variant="ghost" icon={<tool.icon size={15} />} onClick={() => onOpenWorkbench(tool.id)}>{tool.label}</Button>)}
    </div>
    {error ? <Callout tone="error" title="Bot 操作未完成">{error}</Callout> : null}
    {loadError ? <Callout tone="error" title="任务历史未能刷新">{loadError}</Callout> : null}
    <PlotPanel key={project.id} pid={project.id} dirty={dirty||planDirty} enabled={setPlotOn} changed={()=>void refreshProject()} />
    <div className="bot-layout" style={plotOn?{display:"none"}:undefined}>
      <div className="bot-main">
        <section className="bot-compose" aria-label="交给 Bot 的任务">
          <div className="bot-section-head"><h2><MessageSquare size={18} /> 和 Bot 继续创作</h2><Button size="sm" icon={<RefreshCw size={14} />} disabled={loading || !!busy} onClick={() => { setLoading(true); void load(generation.current) }}>刷新任务</Button></div>
          <Field label="消息上下文" htmlFor="bot-context"><Select id="bot-context" value={contextId} disabled={!!busy} onChange={e => setContextId(e.target.value)}><option value="">独立目标</option>{state.tasks.map(t => <option key={t.id} value={t.id}>接续 · {t.instruction.slice(0, 65)}</option>)}</Select></Field>
          <Field label="给 Bot 的要求" htmlFor="bot-instruction"><Textarea id="bot-instruction" rows={3} maxLength={5000} disabled={!!busy} value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="说说你的想法，或告诉我这次哪里需要调整。" /></Field>
          <div className="bot-compose-options">
            <Field label="工作范围" htmlFor="bot-scope"><Select id="bot-scope" value={scope} disabled={!!busy} onChange={(event) => setScope(event.target.value as 'project' | 'chapter')}><option value="project">整部作品 · {project.title}</option><option value="chapter">指定章节</option></Select></Field>
            {scope === 'chapter' ? <Field label="本次章节" htmlFor="bot-chapter"><Select id="bot-chapter" value={chapterId} disabled={!!busy} onChange={(event) => setChapterId(event.target.value)}><option value="">选择章节</option>{chapters.map((chapter) => <option key={chapter.id} value={chapter.id}>第{chapter.number}章 {chapter.title}</option>)}</Select></Field> : null}
            <Field label="总调用上限" htmlFor="bot-max-calls" error={!budgetValid ? '填写 1 至 30 的整数。' : undefined}><Input id="bot-max-calls" type="number" min={1} max={30} step={1} inputMode="numeric" value={maxCalls} disabled={!!busy} onChange={(event) => setMaxCalls(event.target.value)} /></Field>
          </div>
          {dirty || planDirty ? <Callout tone="warn" title="先保存当前内容">Bot 读取已保存的作品资料。当前正文或规划有未保存修改。</Callout> : null}
          <div className="v2-actions bot-compose-actions"><Button icon={<MessageSquare size={15} />} loading={busy === 'discuss'} disabled={disabled} onClick={() => void start('discuss')}>与 Bot 讨论</Button><Button variant="primary" icon={<Play size={15} />} loading={busy === 'execute'} disabled={disabled} onClick={() => void start('execute')}>交给 Bot 执行</Button></div>
          <p className="v2-muted">{active ? '正在处理当前任务' : '等待你的下一条消息'} · 本轮最多 {maxCalls} 次模型调用</p>
          {active ? <div className="bot-active" role="status"><span><Clock3 size={15} />{active.cancel_requested ? '正在取消，等待当前调用返回' : PHASES[active.phase] || 'Bot 任务正在运行'}</span><span>{active.used_calls} / {active.max_calls} 次调用</span><Button size="sm" icon={<Square size={13} />} disabled={!!busy || active.cancel_requested} onClick={() => void cancel()}>{active.cancel_requested ? '取消已请求' : '取消任务'}</Button></div> : null}
        </section>
        {selected ? <article className="bot-task" aria-label="Bot 任务详情">
          <header className="bot-section-head"><div><h2>{selected.mode === 'discuss' ? '讨论记录' : '任务进展'}</h2><p className="v2-muted">{new Date(selected.created_at).toLocaleString()} · {selected.used_calls} / {selected.max_calls} 次调用</p></div><Badge tone={taskTone(selected.status)}>{TASK_STATUS[selected.status] || selected.status}</Badge></header>
          <div className="bot-author-request"><span>你</span><p>{selected.instruction}</p></div>
          {selected.memory_authorization ? <Callout tone="warn" title="作者授权越过记忆审查">仅本次任务及其派发成果生效；这不是已完成记忆核对，后续任务需要重新审查。</Callout> : null}
          {selected.reply ? <section className="bot-reply" aria-label="Bot 回复"><h3><Bot size={17} /> Bot</h3><ReturnedText text={selected.reply} running={selected.status === 'running'} /></section> : selected.status === 'running' ? <p className="v2-muted" role="status">{PHASES[selected.phase] || 'Bot 正在处理你的要求。'}</p> : null}
          {selected.error ? <Callout tone={selected.status === 'awaiting_author' ? 'warn' : 'error'} title={selected.status === 'awaiting_author' ? '这一步需要你决定' : '本次任务未完成'}>{taskError(selected.error)}</Callout> : null}
          {selected.can_retry_plan && <RetainedOutput key={selected.id} pid={project.id} runId={selected.id} stage="调度返回未通过校验，本轮尚未派工" />}
          {selected.can_retry_plan ? <section className="bot-decisions" aria-label="重新分析未派工的任务">
            <p>沿用原目标和已提交的回答，读取最新资料重新分析。{selected.mode === 'discuss' ? '这次仍只讨论。' : '需要执行时，仍按本轮上限调用专业岗位。'}将产生新的模型调用。</p>
            <Button icon={<RefreshCw size={15} />} disabled={decisionDisabled || !budgetValid} loading={busy === 'continue'} onClick={() => {
              void continueTask(selected.instruction, selected.mode, selected.chapter_id || '').catch(() => {})
            }}>重新分析（新调用）</Button>
          </section> : null}
          {selected.status === 'awaiting_author' ? <p className="bot-waiting"><CircleHelp size={16} /> 等待你的选择</p> : null}
          {selected.memory_guidance ? <section className="bot-decisions" aria-label="从哪里开始"><h3>从哪里开始</h3><p>{selected.memory_guidance.explanation}</p><p>{selected.memory_guidance.start.label}：{selected.memory_guidance.start.reason}</p><Button icon={<ArrowRight size={15} />} disabled={decisionDisabled} onClick={() => {
            const start = selected.memory_guidance!.start
            if (start.chapter_id) openChapter(start.chapter_id)
            onOpenWorkbench(start.view as ViewKind)
          }}>打开推荐入口</Button></section> : null}
          <BotQuestions key={`questions-${selected.id}`} pid={project.id} task={selected} maxCalls={Number(maxCalls)} disabled={decisionDisabled || !budgetValid} onTask={(task) => {
            updateTask(task); setSelectedId(task.id); setContextId(task.id)
            if (task.memory_navigation) {
              if (task.memory_navigation.chapter_id) openChapter(task.memory_navigation.chapter_id)
              onOpenWorkbench(task.memory_navigation.view as ViewKind)
            }
          }} />
          {delivery?.child_type === 'creation' && resultString(delivery, 'revision_id') ? <BotCreationDecision key={resultString(delivery, 'revision_id')} pid={project.id} rid={resultString(delivery, 'revision_id')} disabled={decisionDisabled} onContinue={(goal, note) => continueTask(goal, 'execute', '', 'creation', note)} onChanged={changed} /> : null}
          {delivery?.child_type === 'steward' ? <BotMemoryDecision key={delivery.child_id} pid={project.id} jid={delivery.child_id!} disabled={decisionDisabled} onContinue={continueTask} onChanged={changed} /> : null}
          {decisionChapter ? <BotJudgeDecision key={`judge-${selected.id}-${selected.status}-${decisionChapter}`} pid={project.id} cid={decisionChapter} disabled={decisionDisabled} recommendations={writingStep?.result?.decision_recommendations as JudgeRecommendations | undefined} onContinue={(goal, mode) => continueTask(goal, mode || 'execute', decisionChapter)} onChanged={changed} /> : null}
          {writingStep && decisionChapter ? <BotManuscript key={`prose-${selected.id}-${decisionChapter}`} pid={project.id} cid={decisionChapter} runId={writingStep.child_id!} finalId={resultString(writingStep, 'artifact_id')} disabled={decisionDisabled} onChanged={changed} onMemory={()=>onOpenWorkbench('memory')} onContinue={(goal) => continueTask(goal, 'execute', decisionChapter)} /> : null}
          {selected.status === 'budget_exhausted' ? <Callout tone="warn" title={selected.used_calls >= selected.max_calls ? '本轮调用次数已用完' : '下一步所需调用超过剩余额度'}>本次结果和调用记录已保留。检查结果后，再决定是否发起下一次任务。</Callout> : null}
          {selected.steps.length ? <section className="bot-dispatches" aria-label={selected.mode === 'discuss' ? 'Bot 建议计划' : 'Bot 委派过程'}><h3><Workflow size={17} /> {selected.mode === 'discuss' ? '建议计划' : '委派过程'}</h3>
            <ol className="bot-timeline">{selected.steps.map((step) => <li className={`bot-step is-${step.status}`} key={step.index}>
              <span className="bot-step-marker" aria-hidden="true">{step.status === 'completed' ? <Check size={14} /> : step.status === 'paused' ? <CircleHelp size={14} /> : step.index}</span>
              <div className="bot-step-body"><div className="bot-step-heading"><h4>{ACTIONS[step.action] || step.action}</h4><span>{STEP_STATUS[step.status] || step.status}</span></div>
                <p className="bot-step-agent">{AGENTS[step.action] || step.child_type || 'Bot'}</p>
                {step.delivery ? <p><strong>交付方式：</strong>{step.delivery === 'direction_tool' ? '故事方向工具' : step.delivery === 'settings_tool' ? '作品设定工具' : '文本回复'}</p> : null}
                {step.reason ? <p><strong>原因：</strong>{step.reason}</p> : null}{step.expected_result ? <p><strong>预期交付：</strong>{step.expected_result}</p> : null}
                {step.error ? <Callout tone="error" title="此步未完成">{step.error}</Callout> : null}
                {step.status === 'failed' && step.child_type === 'creation' && step.child_id && <RetainedOutput key={step.child_id} pid={project.id} runId={step.child_id} stage="专业任务停止时的模型返回" />}
                {showResults(step)}
                <details className="bot-step-details"><summary>委派详情</summary><dl><div><dt>动作</dt><dd>{step.action}</dd></div>{step.child_id ? <div><dt>子任务 ID</dt><dd>{step.child_id}</dd></div> : null}{step.chapter_id ? <div><dt>章节 ID</dt><dd>{step.chapter_id}</dd></div> : null}</dl>{Object.keys(step.arguments || {}).length ? <><h5>提交参数</h5><pre>{JSON.stringify(step.arguments, null, 2)}</pre></> : null}{step.result ? <><h5>返回结果</h5><pre>{JSON.stringify(step.result, null, 2)}</pre></> : null}</details>
              </div>
            </li>)}</ol>
          </section> : null}
          <BotCalls key={selected.id} pid={project.id} task={selected} />
          <details className="bot-task-meta"><summary>任务详情</summary><dl><div><dt>任务 ID</dt><dd>{selected.id}</dd></div><div><dt>阶段</dt><dd>{PHASES[selected.phase] || selected.phase}</dd></div><div><dt>委派上限</dt><dd>{selected.max_steps} 步</dd></div><div><dt>更新时间</dt><dd>{new Date(selected.updated_at).toLocaleString()}</dd></div></dl></details>
        </article> : <section className="bot-empty"><h2>把目标交给 Bot</h2><p>故事方向、全书规划、当前章问题或记忆整理，都可以从一句话开始。</p></section>}
      </div>
      <aside className="bot-history" aria-label="Bot 任务历史"><h2><History size={17} /> 任务历史</h2>{state.tasks.length ? state.tasks.map((task) => <button type="button" className={`bot-history-item ${selected?.id === task.id ? 'is-active' : ''}`} key={task.id} onClick={() => {
        if (selected?.id === task.id) return
        if (window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-task' } }))) setSelectedId(task.id)
      }} aria-current={selected?.id === task.id ? 'true' : undefined}><span>{task.mode === 'discuss' ? '讨论' : '执行'} · {TASK_STATUS[task.status] || task.status}</span><strong>{task.instruction}</strong><small>{new Date(task.created_at).toLocaleString()} · {task.used_calls} 次调用</small></button>) : <p className="v2-muted">{loading ? '正在读取历史…' : '当前作品暂无 Bot 任务。'}</p>}</aside>
    </div>
  </div>
}

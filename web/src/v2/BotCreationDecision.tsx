import { useEffect, useState } from 'react'
import { ArrowRight, Check, RefreshCw, X } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Textarea } from '../components/ui'
import { creationApi, CREATION_LABELS, type CreationRevision, type PlanValue } from './creationApi'
import { ReadValue } from './CreationDesk'
import { RetainedOutput } from './RetainedOutput'

export function BotCreationDecision({ pid, rid, disabled, onContinue, onChanged }: {
  pid: string; rid: string; disabled: boolean
  onContinue: (instruction: string, authorNote?: string) => Promise<void>; onChanged: () => Promise<void>
}) {
  const [plan, setPlan] = useState<CreationRevision | null>(null)
  const [choice, setChoice] = useState('')
  const [reason, setReason] = useState('')
  const [custom, setCustom] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const load = async () => {
    const state = await creationApi.state(pid)
    const row = state.revisions.find((r) => r.id === rid)
    if (!row) throw new Error('方案已不存在，请刷新任务。')
    setPlan(row)
    setChoice((old) => row.decision_data.option_key || old || String(row.content.recommendation || ''))
  }
  useEffect(() => { let active = true; void creationApi.state(pid).then((s) => {
    if (!active) return
    const row = s.revisions.find((r) => r.id === rid)
    if (row) { setPlan(row); setChoice(row.decision_data.option_key || String(row.content.recommendation || '')) }
  }).catch((err) => { if (active) setError(errorMessage(err)) }); return () => { active = false } }, [pid, rid])
  useEffect(() => {
    if (!reason.trim()) return
    const guard = (event: Event) => { if (event instanceof CustomEvent && (event.detail?.scope === 'bot-panel' || event.detail?.submitted === 'creation')) return; if (!window.confirm('方案意见尚未提交，确定离开？')) event.preventDefault() }
    window.addEventListener('novel-v2-navigation', guard)
    return () => window.removeEventListener('novel-v2-navigation', guard)
  }, [reason])
  const act = async (name: string, run: () => Promise<void>) => {
    setBusy(name); setError('')
    try { await run(); await load(); await onChanged() } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }
  if (!plan) return error ? <Callout tone="error" title="方案读取失败" action={<Button onClick={() => void act('load', async () => {})}>重试读取</Button>}>{error}</Callout> : <p>正在读取本次方案…</p>
  const options = (Array.isArray(plan.content.options) ? plan.content.options : []) as Array<Record<string, PlanValue>>
  const next = plan.kind === 'direction' ? '请基于刚确认的故事方向，安排人物与世界策划后形成全书规划。'
    : plan.kind === 'book' ? '请继续为已确认全书规划中尚未完成的纲，设计各节安排。'
    : plan.kind === 'arc' ? '请检查全书各纲节的确认进度，按顺序完成剩余纲节；全部就绪后再展开当前节章纲。'
    : plan.kind === 'chapters' ? '请将刚确认的本节章纲交接为章节，再开始第一个尚未完成章节的六阶写作。'
    : '请结合刚才的报告，说明应先处理的问题与最小修改方案，不要代替我批准。'
  return <section className="bot-decisions" aria-label="Bot 内方案决策">
    <div className="bot-section-head"><h3>{CREATION_LABELS[plan.kind]} · 第 {plan.revision} 版</h3><Button size="sm" icon={<RefreshCw size={14} />} disabled={!!busy} onClick={() => void act('refresh', async () => {})}>刷新方案</Button></div>
    {!plan.valid ? <Callout tone="warn" title="方案需要重新核对">{plan.invalid_reason}</Callout> : null}
    {Array.isArray(plan.content.memory_audits) && plan.content.memory_audits.some(a => a && typeof a === 'object' && !Array.isArray(a) && a.status === 'author_override') ? <Callout tone="warn" title="作者授权越过记忆审查">此候选未完成全部记忆核对，请人工复核。</Callout> : null}
    {plan.kind === 'direction' ? <fieldset disabled={disabled || !!busy || plan.status !== 'proposed'}>
      <legend>你更想写哪一个方向？</legend>
      {Array.isArray(plan.content.incomplete_options) && plan.content.incomplete_options.length > 0 && <details><summary>待补充方向</summary><ReadValue value={plan.content.incomplete_options} /></details>}
      {options.map((o) => <label className={`bot-choice ${!custom && choice === o.key ? 'is-selected' : ''}`} key={String(o.key)}>
        <input type="radio" name={`direction-${rid}`} checked={!custom && choice === o.key} onChange={() => { setChoice(String(o.key)); setCustom(false) }} />
        <span><strong>{String(o.title)}{plan.content.recommendation === o.key ? <small>主编推荐</small> : null}</strong><span>{String(o.premise)}</span><span>核心冲突：{String(o.conflict)}</span><span>结局方向：{String(o.ending)}</span><span>吸引力与风险：{String(o.appeal)}；{String(o.risks)}</span></span>
      </label>)}
      <label className="bot-choice"><input type="radio" name={`direction-${rid}`} checked={custom} onChange={() => setCustom(true)} /><span>我有自己的方向，按我的想法重拟方案</span></label>
    </fieldset> : null}
    {Array.isArray(plan.content.incomplete_options) && <details><summary>查看主编原文</summary><RetainedOutput pid={pid} runId={plan.job_id} stage="主编原文" /></details>}
    {plan.kind !== 'direction' ? <details className="bot-delivery-content" open><summary>查看完整交付</summary><ReadValue value={plan.content} /></details> : <details className="bot-delivery-content"><summary>主编分析与待对齐事项</summary><ReadValue value={{ reply: plan.content.reply, assumptions: plan.content.assumptions, questions: plan.content.questions }} /></details>}
    {plan.status === 'proposed' ? <>
      <label className="field"><span className="field-label">{custom ? '你的故事方向' : '你的想法或修改意见'}</span><Textarea rows={3} maxLength={3000} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="可以直接说哪里不满意，或补充你真正想要的效果。" /></label>
      <div className="v2-actions">
        {!custom ? <Button variant="primary" icon={<Check size={15} />} disabled={disabled || !!busy || !plan.valid || (plan.kind === 'direction' && !choice)} onClick={() => void act('approve', async () => { await creationApi.decide(pid, rid, { decision: 'approve', option_key: choice, reason }); setReason('') })}>确认{plan.kind === 'direction' ? '这个方向' : '此版方案'}</Button> : null}
        <Button icon={<RefreshCw size={15} />} disabled={disabled || !!busy || !reason.trim()} onClick={() => void act('revise', async () => { const text = reason; await onContinue(`请修改 ${rid} 这版${CREATION_LABELS[plan.kind]}。作者自定义要求：${text}。这是重拟要求，不代表批准旧版。`, text); setReason('') })}>{custom ? '按我的方向重拟' : '按我的意见修改'}</Button>
        <Button variant="ghost" icon={<X size={15} />} disabled={disabled || !!busy || !reason.trim()} onClick={() => void act('reject', async () => { await creationApi.decide(pid, rid, { decision: 'reject', reason }); setReason('') })}>拒绝此版</Button>
      </div>
    </> : <p className="bot-receipt">{plan.status === 'approved' ? '你已确认这版方案。' : plan.status === 'rejected' ? '此版已拒绝，历史内容已保留。' : '此版已有后续版本。'}</p>}
    {plan.status === 'approved' && plan.valid ? <Button variant="primary" icon={<ArrowRight size={15} />} disabled={disabled || !!busy} onClick={() => void act('continue', () => onContinue(next))}>确认已保存，继续下一步</Button> : null}
    {error ? <Callout tone="error" title="本次操作未完成">{error}</Callout> : null}
  </section>
}

import { useEffect, useState } from 'react'
import { Check, CircleHelp } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Textarea } from '../components/ui'
import { latestArtifacts, v2, type Workflow } from './api'

export interface JudgeRecommendations { judge_artifact_id: string; items: { issue_index: number; option_id: string; reason: string }[] }

export function BotJudgeDecision({ pid, cid, disabled, onContinue, onChanged, recommendations }: {
  pid: string; cid: string; disabled: boolean; onContinue: (instruction: string, mode?: 'discuss' | 'execute') => Promise<void>; onChanged: () => Promise<void>
  recommendations?: JudgeRecommendations
}) {
  const [workflow, setWorkflow] = useState<Workflow | null>(null)
  const [choices, setChoices] = useState<Record<number, string>>({})
  const [custom, setCustom] = useState<Record<number, string>>({})
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [edited, setEdited] = useState(false)
  useEffect(() => { let active = true; void v2.workflow(pid, cid).then((wf) => { if (active) setWorkflow(wf) }).catch((err) => { if (active) setError(errorMessage(err)) }); return () => { active = false } }, [pid, cid])
  useEffect(() => {
    if (!edited) return
    const guard = (event: Event) => { if (event instanceof CustomEvent && event.detail?.scope === 'bot-panel') return; if (!window.confirm('剧情决定尚未确认，确定离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [edited])
  const judge = latestArtifacts(workflow).judge
  const blocking = (judge?.review?.issues || []).filter((issue) => ['major', 'blocking', '严重', '重大'].includes(issue.severity || ''))
  if (workflow?.automatic_start?.complete) return null
  if (!judge || judge.stale || !blocking.length) return error ? <Callout tone="error" title="裁判结果读取失败">{error}</Callout> : null
  const recorded = (workflow?.decisions || []).filter((d) => d.artifact_id === judge.id)
  const recommended = recommendations?.judge_artifact_id === judge.id && Array.isArray(recommendations.items) ? recommendations.items : []
  const customChoice = `author:${judge.id}`
  const ready = blocking.every((_, i) => choices[i] === customChoice ? !!custom[i]?.trim() : !!choices[i])
  return <section className="bot-decisions" aria-label="Bot 内裁判问题决策">
    <h3>需要你决定的剧情问题</h3>
    {recorded.length ? <p className="bot-receipt">已记录的决定：{recorded.map((d) => blocking.flatMap((i) => i.options || []).find((o) => o.id === d.choice)?.label || d.choice).join('；')}</p> : null}
    {blocking.map((issue, i) => <fieldset className="bot-question" key={i} disabled={disabled || busy}>
      <legend>{issue.problem}</legend><blockquote>{issue.evidence}</blockquote>
      {recommended.find((r) => r.issue_index === i) ? <p className="bot-recommendation">推荐理由：{recommended.find((r) => r.issue_index === i)?.reason}</p> : null}
      {issue.options?.map((o) => <label className="bot-choice" key={o.id}><input type="radio" name={`judge-${judge.id}-${i}`} checked={choices[i] === o.id} onChange={() => { setChoices({ ...choices, [i]: o.id }); setEdited(true) }} /><span><strong>{o.label}{recommended.some((r) => r.issue_index === i && r.option_id === o.id) ? <small>Bot 推荐</small> : null}</strong><span>{o.change}</span><span>影响：{o.impact}</span></span></label>)}
      <label className="bot-choice"><input type="radio" name={`judge-${judge.id}-${i}`} checked={choices[i] === customChoice} onChange={() => { setChoices({ ...choices, [i]: customChoice }); setEdited(true) }} /><span>按我的方案处理</span></label>
      {choices[i] === customChoice ? <Textarea aria-label={`第${i + 1}个剧情问题的自定义方案`} rows={3} maxLength={2000} value={custom[i] || ''} onChange={(e) => { setCustom({ ...custom, [i]: e.target.value }); setEdited(true) }} /> : null}
    </fieldset>)}
    <Textarea aria-label="剧情决定的理由" rows={2} maxLength={2000} value={reason} onChange={(e) => { setReason(e.target.value); setEdited(true) }} placeholder="补充你作出这些选择的理由或保留的边界。" />
    <div className="v2-actions">
      <Button icon={<CircleHelp size={15} />} disabled={disabled || busy} onClick={() => void onContinue(`请分析并推荐本章裁判问题的处理选项，给出推荐理由，并允许我自定义。以下仅供分析，不代表批准：${JSON.stringify(blocking)}`, 'discuss').catch((err) => setError(errorMessage(err)))}>让 Bot 分析推荐</Button>
      <Button variant="primary" icon={<Check size={15} />} disabled={disabled || busy || !ready} onClick={async () => {
        setBusy(true); setError('')
        try { const next = await v2.decide(pid, cid, { artifact_id: judge.id, reason, issue_choices: blocking.map((_, i) => ({ issue_index: i, choice: choices[i] === customChoice ? custom[i].trim() : choices[i], reason })) }); setWorkflow(next); setEdited(false); await onChanged() }
        catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
      }}>确认这些剧情决定</Button>
      {recorded.length ? <Button disabled={disabled || busy} onClick={() => void onContinue('作者已在界面记录本章裁判决定，请读取当前有效决定后接续六阶，不能改回未选方案。').catch((err) => setError(errorMessage(err)))}>决定已记录，继续成文</Button> : null}
    </div>
    {error ? <Callout tone="error" title="决定未保存">{error}</Callout> : null}
  </section>
}

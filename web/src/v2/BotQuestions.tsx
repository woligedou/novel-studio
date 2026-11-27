import { useEffect, useState } from 'react'
import { Check, MessageSquare } from 'lucide-react'
import { Button, Callout, Textarea } from '../components/ui'
import { botApi, type BotAnswer, type BotQuestion, type BotTask } from './botApi'
import { errorMessage } from '../api'
import { newIdempotencyKey } from '../workspace'

export function BotQuestions({ pid, task, disabled, maxCalls, onTask }: {
  pid: string; task: BotTask; maxCalls: number; disabled: boolean; onTask: (task: BotTask) => void
}) {
  const questions = task.questions || []
  const [answers, setAnswers] = useState<Record<string, BotAnswer>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [requestId] = useState(newIdempotencyKey)
  useEffect(() => { if (task.author_response) setAnswers(task.author_response.answers) }, [task.id, task.author_response?.request_id])
  useEffect(() => {
    if (!Object.keys(answers).length || task.author_response) return
    const guard = (event: Event) => { if (event instanceof CustomEvent && (event.detail?.scope === 'bot-panel' || event.detail?.submitted === 'question')) return; if (!window.confirm('问题回答尚未提交，确定离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [answers, task.author_response])
  if (!questions.length) return null
  const stale = task.questions_current === false && !task.author_response
  const valid = questions.every((q) => !!answers[q.id]?.option_id || !!answers[q.id]?.custom?.trim())
  const select = (q: BotQuestion, option: string) => setAnswers((old) => ({ ...old, [q.id]: option === 'custom' ? { custom: '' } : { option_id: option } }))
  return <section className="bot-decisions" aria-label="回答 Bot 的问题">
    <h3><MessageSquare size={17} /> 需要你决定</h3>
    {stale ? <Callout tone="warn" title="这个问题对应的资料已有变化">{task.question_changes?.join('、') || '作品资料'}已更新，请让 Bot 重新核对后提问。</Callout> : null}
    {questions.map((q) => <fieldset className="bot-question" key={q.id} disabled={disabled || busy || stale || !!task.author_response}>
      <legend>{q.question}</legend>
      {q.recommendation_reason ? <p className="bot-recommendation">推荐理由：{q.recommendation_reason}</p> : null}
      {q.options.map((o) => <label className={`bot-choice ${answers[q.id]?.option_id === o.id ? 'is-selected' : ''}`} key={o.id}>
        <input type="radio" name={`${task.id}-${q.id}`} checked={answers[q.id]?.option_id === o.id} onChange={() => select(q, o.id)} />
        <span><strong>{o.label}{q.recommended_option_id === o.id ? <small>推荐</small> : null}</strong><span>{o.description}</span></span>
      </label>)}
      {q.options.length ? <label className="bot-choice"><input type="radio" name={`${task.id}-${q.id}`} checked={!!answers[q.id] && !answers[q.id].option_id} onChange={() => select(q, 'custom')} /><span>{task.memory_guidance ? '自定义输入' : '我有自己的想法'}</span></label> : null}
      {!q.options.length || (answers[q.id] && !answers[q.id].option_id) ? <Textarea aria-label={`${q.question}的自定义回答`} rows={3} maxLength={2000} value={answers[q.id]?.custom || ''} onChange={(event) => setAnswers((old) => ({ ...old, [q.id]: { custom: event.target.value } }))} /> : null}
    </fieldset>)}
    {task.author_response ? <p className="bot-receipt"><Check size={15} /> 已记录你的回答</p> : <Button variant="primary" icon={<Check size={15} />} disabled={disabled || busy || stale || !valid} loading={busy} onClick={async () => {
      if (!window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-answer', submitted: 'question' } }))) return
      setBusy(true); setError('')
      try { const result = await botApi.respond(pid, task.id, { request_id: requestId, answers, max_calls: maxCalls }); setAnswers({}); onTask(result.task) }
      catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
    }}>提交回答并继续</Button>}
    {!task.author_response && Number.isInteger(maxCalls) && maxCalls > 0 && maxCalls <= 30 ? <small>续接上限 {maxCalls} 次模型调用</small> : null}
    {error ? <Callout tone="error" title="回答未提交">{error}</Callout> : null}
  </section>
}

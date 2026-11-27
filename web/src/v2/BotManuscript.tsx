import { useEffect, useRef, useState } from 'react'
import { Check, FileCheck2, RefreshCw, Save, ShieldCheck } from 'lucide-react'
import { api, errorMessage } from '../api'
import type { Chapter, ChapterDraft, Check as ChapterCheck } from '../types'
import { Button, Callout, Textarea } from '../components/ui'
import { commitGate, verdictMeta } from '../lib/format'
import { newIdempotencyKey, useWorkspace } from '../workspace'
import { statusText, pointTo } from './changeMemory'
import type { ExtractStatus } from '../types'
import { v2, type Artifact } from './api'

export function BotManuscript({ pid, cid, finalId, runId, disabled, onChanged, onContinue,onMemory }: {
  pid: string; cid: string; finalId?: string; runId: string; disabled: boolean
  onChanged: () => Promise<void>; onContinue: (instruction: string) => Promise<void>; onMemory:()=>void
}) {
  const [chapter, setChapter] = useState<Chapter | null>(null)
  const [receipt,saveReceipt]=useState<ExtractStatus>();const {setMemoryHolder}=useWorkspace()
  const [draft, setDraft] = useState<ChapterDraft | null>(null)
  const [check, setCheck] = useState<ChapterCheck | null>(null)
  const [candidate, setCandidate] = useState<Artifact | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [ack, setAck] = useState(false)
  const [reason, setReason] = useState('')
  const [commitKey, setCommitKey] = useState(newIdempotencyKey)
  const [refresh, setRefresh] = useState(0)
  const epoch = useRef(0)
  const of = (c: Chapter): ChapterDraft => ({ title: c.title, plan: c.plan, content: c.content, annotations: c.annotations })
  useEffect(() => {
    const n = ++epoch.current
    setBusy('load'); setError('')
    void Promise.all([api.getChapter(pid, cid), v2.workflow(pid, cid)]).then(([data, wf]) => {
      if (n !== epoch.current) return
      setChapter(data.chapter); setDraft(of(data.chapter)); setCheck(data.check)
      const final = wf.artifacts.filter((a) => a.node_id === 'final').sort((a, b) => b.revision - a.revision)[0]
      setCandidate(final && final.id === finalId && final.run_id === runId ? final : null)
    }).catch((err) => { if (n === epoch.current) setError(errorMessage(err)) }).finally(() => { if (n === epoch.current) setBusy('') })
    return () => { epoch.current++ }
  }, [pid, cid, finalId, runId, refresh])
  const edited = !!chapter && !!draft && JSON.stringify(of(chapter)) !== JSON.stringify(draft)
  useEffect(() => {
    if (!edited) return
    const guard = (event: Event) => { if (event instanceof CustomEvent && event.detail?.scope === 'bot-panel') return; if (!window.confirm('正文修改尚未保存，确定离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [edited])
  const act = async (name: string, run: (alive: () => boolean) => Promise<void>) => {
    const n = epoch.current
    setBusy(name); setError('')
    try { await run(() => n === epoch.current) }
    catch (err) { if (n === epoch.current) setError(errorMessage(err)) }
    finally { if (n === epoch.current) setBusy('') }
  }
  if (!chapter || !draft) return error ? <Callout tone="error" title="正文读取失败" action={<Button onClick={() => setRefresh((n) => n + 1)}>重试读取</Button>}>{error}</Callout> : <p>正在读取本章正文…</p>
  const gate = commitGate(check)
  const checkCurrent = !!check && check.revision === chapter.revision && check.content_hash === chapter.content_hash
  const committed = chapter.status === 'committed' && chapter.committed_revision === chapter.revision && !chapter.needs_review
  const save = async () => {
    const saved = await api.saveChapter(pid, cid, { ...draft, expected_revision: chapter.revision })
    setChapter(saved); setDraft(of(saved)); setCheck(null); setCommitKey(newIdempotencyKey())
    await onChanged()
  }
  return <section className="bot-decisions" aria-label="Bot 内正文验收">
    <div className="bot-section-head"><h3><FileCheck2 size={17} /> 第 {chapter.number} 章 · {chapter.title}</h3><Button size="sm" icon={<RefreshCw size={14} />} disabled={!!busy} onClick={() => {
      if (edited && !window.confirm('刷新将放弃尚未保存的正文修改，确定刷新？')) return
      setRefresh((n) => n + 1)
    }}>刷新本章</Button></div>
    {candidate?.review?.memory_audit?.status === 'author_override' ? <Callout tone="warn" title="作者授权越过记忆审查">此产出未完成全部记忆核对，请人工复核。</Callout> : null}
    {candidate ? <details className="bot-delivery-content" open><summary>本次定稿全文</summary><div className="bot-prose">{candidate.content}</div></details> : finalId ? <Callout tone="warn" title="这份定稿已有后续版本">请刷新任务或打开正文工作面板核对最新稿。</Callout> : null}
    {candidate && chapter.content !== candidate.content ? <>
      {chapter.content.trim() ? <p className="bot-warning">采用将替换本章当前正文草稿；已签收版本仍保留。</p> : null}
      <Button variant="primary" icon={<Check size={15} />} disabled={disabled || !!busy || candidate.stale || edited} onClick={() => void act('adopt', async (alive) => {
        if (chapter.content.trim() && !window.confirm('将本次定稿替换当前正文草稿，并运行检查。已签收历史保留。确定采用？')) return
        const saved = await api.saveChapter(pid, cid, { ...of(chapter), content: candidate.content, expected_revision: chapter.revision, source_artifact_id: candidate.id, source_run_id: runId })
        if (!alive()) return
        setChapter(saved); setDraft(of(saved)); setCheck(null); setCommitKey(newIdempotencyKey())
        const result = await api.checkChapter(pid, cid, saved.revision)
        if (!alive()) return
        setCheck(result); await onChanged()
      })}>采用这版正文并运行检查</Button>
    </> : null}
    <details className="bot-delivery-content" open={!candidate || !!chapter.content.trim()}>
      <summary>编辑本章正文</summary>
      <label className="field"><span className="field-label">章节标题</span><input className="input" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} disabled={disabled || !!busy} /></label>
      <Textarea aria-label="Bot 内章节正文" rows={14} value={draft.content} onChange={(e) => setDraft({ ...draft, content: e.target.value })} disabled={disabled || !!busy} />
      <div className="v2-actions"><Button icon={<Save size={15} />} disabled={disabled || !!busy || !edited} onClick={() => void act('save', async () => { await save() })}>保存正文修改</Button><Button icon={<FileCheck2 size={15} />} disabled={disabled || !!busy || edited || !chapter.content.trim()} onClick={() => void act('check', async (alive) => {
        const result = await api.checkChapter(pid, cid, chapter.revision)
        if (alive()) { setCheck(result); setAck(false); setReason('') }
      })}>检查当前正文</Button></div>
    </details>
    {check ? <section aria-label="本章检查结果">
      <h4>检查结果：{verdictMeta(check.verdict).label}</h4>
      {!checkCurrent || edited ? <p className="bot-warning">正文已有变化，请保存并重新检查。</p> : null}
      {check.issues.map((issue, i) => <div key={i} className="bot-check-issue"><strong>{issue.message || issue.code || '检查提示'}</strong><p>{issue.evidence || ''}</p></div>)}
      {gate === 'blocked' ? <Callout tone="error" title="先处理阻断问题">修正正文后重新检查，当前不能签收。</Callout> : null}
      {gate === 'ack' && !committed ? <>
        <label className="bot-choice"><input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} /><span>我已阅读检查结果，接受已知风险后签收。</span></label>
        <Textarea aria-label="本章签收理由" rows={2} maxLength={2000} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="请说明为什么可以接受这些检查缺口或警告。" />
      </> : null}
      {committed ? <p className="bot-receipt"><ShieldCheck size={16} /> 当前正文已签收</p> : <Button variant="primary" icon={<ShieldCheck size={15} />} disabled={disabled || !!busy || edited || !checkCurrent || gate === 'blocked' || (gate === 'ack' && (!ack || !reason.trim()))} onClick={() => void act('commit', async (alive) => {
        const result = await api.commitChapter(pid, cid, { expected_revision: chapter.revision, check_id: check.id, idempotency_key: commitKey,
          acknowledge_insufficient: gate === 'ack' && ack, acknowledgement_reason: gate === 'ack' ? reason : '' })
        if (alive()) { saveReceipt(result.extract_status);setChapter(result.chapter); setDraft(of(result.chapter)); await onChanged() }
      })}>确认签收本章</Button>}
    </section> : null}
    {committed&&receipt&&<p role="status">{statusText(receipt)} <Button size="sm" onClick={()=>{pointTo(pid,cid);setMemoryHolder('god');onMemory()}}>查看本章关键变化</Button></p>}
    {committed ? <Button icon={<ShieldCheck size={15} />} disabled={disabled || !!busy || edited} onClick={() => void act('next', () => onContinue(`第 ${chapter.number} 章已经由作者明确签收。请从已签收版本整理章节记忆候选，供我确认。`))}>整理本章记忆，继续下一步</Button> : null}
    {error ? <Callout tone="error" title="正文操作未完成">{error}</Callout> : null}
  </section>
}

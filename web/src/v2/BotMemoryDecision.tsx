import { useEffect, useState } from 'react'
import { Check, RefreshCw, Save } from 'lucide-react'
import { api, errorMessage } from '../api'
import { Button, Callout, Textarea } from '../components/ui'
import { PlanningCandidate, confirmIdentities } from '../components/PlanningCandidate'
import { MemoryTiming } from '../components/MemoryTiming'
import { useWorkspace } from '../workspace'
import { v2, type MemoryEntry, type StewardJob } from './api'

export function BotMemoryDecision({ pid, jid, disabled, onChanged, onContinue }: {
  pid: string; jid: string; disabled: boolean; onChanged: () => Promise<void>; onContinue: (instruction: string) => Promise<void>
}) {
  const [job, setJob] = useState<StewardJob | null>(null)
  const [entries, setEntries] = useState<MemoryEntry[]>([])
  const [included, setIncluded] = useState<boolean[]>([])
  const [receiptActive, setReceiptActive] = useState(true)
  const [adopted, setAdopted] = useState(false)
  const { planDirty } = useWorkspace()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let active = true
    setBusy(true); setError('')
    void v2.stewardJob(pid, jid).then((item) => {
      if (!active) return
      const row = item.job
      const savedEntries = item.receipt?.entries ?? row.result.entries ?? []
      setReceiptActive(item.receipt?.active ?? true)
      setJob(row); setEntries(savedEntries); setIncluded(savedEntries.map(() => true))
      setAdopted(!!row.result.applied_at || !!item.receipt)
    }).catch((err) => { if (active) setError(errorMessage(err)) }).finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [pid, jid, refresh])
  useEffect(() => {
    if (!job || adopted || (JSON.stringify(entries) === JSON.stringify(job.result.entries || []) && !included.some((v) => !v))) return
    const guard = (event: Event) => {
      if (event instanceof CustomEvent && event.detail?.scope === 'bot-panel') return
      if (!window.confirm('记忆候选有未提交的选择或修改，确定离开？')) event.preventDefault()
    }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [entries, included, job, adopted])
  if (!job) return error ? <Callout tone="error" title="候选读取失败" action={<Button onClick={() => setRefresh((n) => n + 1)}>重试读取</Button>}>{error}</Callout> : <p>正在读取本次候选…</p>
  const save = async () => {
    setBusy(true); setError('')
    try {
      if (job.result.settings) {
        if (planDirty) throw new Error('作品资料有未保存编辑，请先处理草稿。')
        const ids = confirmIdentities(job.result.character_changes)
        if (!ids) return
        await api.updateProject(pid, { ...job.result.settings, planning_job_id: job.id, confirm_new_ids: ids })
      }
      else {
        if (job.result.unresolved || JSON.stringify(entries)!==JSON.stringify(job.result.entries)) {
          const next=await v2.startSteward({project_id:pid,chapter_id:job.chapter_id,kind:job.kind,review_job_id:job.id,review_entries:entries})
          setError(`已提交独立复核任务 ${next.job.id}，请在“设定与记忆”核对新候选；当前基线未改变。`); return
        }
        const selected = entries.filter((_, i) => included[i])
        await v2.adoptMemory(jid, selected)
        setEntries(selected); setIncluded(selected.map(() => true))
      }
      setAdopted(true); await onChanged()
    } catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }
  return <section className="bot-decisions" aria-label="Bot 内设定与记忆确认">
    {job.result.memory_audits?.some(a => a.status === 'author_override') ? <Callout tone="warn" title="作者授权越过记忆审查">此候选未完成全部记忆核对，请人工复核。</Callout> : null}
    <div className="bot-section-head"><h3>{job.result.settings ? '作品设定候选' : '记忆候选'}</h3><Button size="sm" icon={<RefreshCw size={14} />} disabled={busy} onClick={() => {
      if (!adopted && (JSON.stringify(entries) !== JSON.stringify(job.result.entries || []) || included.some((v) => !v)) && !window.confirm('刷新将放弃当前未提交的记忆修改，确定刷新？')) return
      setRefresh((n) => n + 1)
    }}>刷新候选</Button></div><p>{job.result.summary}</p>
    {job.result.settings ? <details className="bot-delivery-content" open><summary>查看完整设定</summary><PlanningCandidate settings={job.result.settings} changes={job.result.character_changes} /></details> : entries.map((entry, i) => <div className="bot-memory-choice" key={i}>
      <label><input type="checkbox" checked={included[i] || false} disabled={disabled || busy || adopted} onChange={(e) => setIncluded((old) => old.map((v, n) => n === i ? e.target.checked : v))} /> {{ fact: '世界事实', relationship: '人物关系', knowledge: '人物认知', foreshadowing: '伏笔', promise: '承诺', state: '状态变化', summary: '导航摘要' }[entry.kind]} · {{ known: '已知', unknown: '明确不知', belief: '信念' }[entry.state]}</label>
      <Textarea aria-label={`Bot 第${i + 1}条记忆`} rows={2} value={entry.text} disabled={disabled || busy || adopted} onChange={(e) => setEntries((old) => old.map((v, n) => n === i ? { ...v, text: e.target.value } : v))} />
      <MemoryTiming entry={entry} /><blockquote>原文依据：{entry.evidence}</blockquote>
      {entry.kind === 'foreshadowing' || entry.kind === 'promise' ? <p className="v2-muted">状态：{{ open: '未完成', resolved: '已兑现', cancelled: '已取消' }[entry.status || 'open']} · 回收章：{entry.due_chapter || '未指定'} · 触发词：{entry.triggers?.join('、') || '无'}{entry.thread_ref ? ` · 承接事项 ${entry.thread_ref}` : ''}</p> : null}
    </div>)}
    {adopted ? <p className="bot-receipt"><Check size={15} /> 你已确认保存{receiptActive ? '' : '（历史版本）'}</p> : <Button variant="primary" icon={<Save size={15} />} disabled={disabled || busy || job.status !== 'completed' || (!job.result.settings && job.kind === 'initial' && !included.some(Boolean))} loading={busy} onClick={() => {
      if (job.result.settings && !window.confirm('将本次候选保存为作品资料，替换对应世界、角色和全书规划字段。确认采用？')) return
      void save()
    }}>{job.result.settings ? '确认采用并保存作品设定' : job.result.unresolved || JSON.stringify(entries)!==JSON.stringify(job.result.entries) ? '按原始资料重新核对整批候选' : '确认所选记忆入库'}</Button>}
    {job.result.unresolved && <Callout title="记忆待核对" tone="warn">{job.result.unresolved}</Callout>}
    {adopted && !job.result.settings && <details><summary>对照原始候选</summary>{job.result.entries?.map((entry, i) => <p key={i}>{entry.text}</p>)}</details>}
    {adopted && receiptActive ? <Button disabled={disabled || busy} onClick={() => void onContinue('我已明确确认保存刚才的设定或记忆。请检查当前作品进度，并按顺序推进下一项创作任务。').catch((err) => setError(errorMessage(err)))}>已保存，继续推进</Button> : null}
    {error ? <Callout tone="error" title="候选尚未保存">{error}</Callout> : null}
  </section>
}

import { useEffect, useRef, useState } from 'react'
import { Check, Database, Search } from 'lucide-react'
import { errorMessage } from '../api'
import { Badge, Button, Callout, Select, Spinner, Textarea } from '../components/ui'
import { v2, type LongMemoryCoverage, type LongMemoryDocument, type LongMemoryResults, type MemoryEntry, type StewardJob } from './api'
import { ChapterMemoryPanel } from './ChapterMemoryPanel'
import { NavigationPanel } from './NavigationPanel'

const KINDS: Record<string, string> = { prose: '正文证据（非确认事实）', fact: '作者事实', relationship: '人物关系', knowledge: '人物认知', foreshadowing: '伏笔', promise: '承诺', state: '状态变化', summary: '导航摘要（非独立事实）' }
const STATES: Record<string, string> = { known: '已知', unknown: '明确不知', belief: '信念（未必真实）' }

export function LongMemoryPanel({ pid, holder, chapter, refreshVersion, onChanged }: {
  pid: string; holder: string; chapter: number | null; refreshVersion: number; onChanged: () => void
}) {
  return <section aria-label="长篇记忆检索" style={{ marginBottom: 20 }}>
    <h3>长篇记忆 · 历史与证据</h3>
    <MemorySearch key={`${pid}:${holder}:${chapter}`} pid={pid} holder={holder} chapter={chapter} refreshVersion={refreshVersion} />
    {holder === 'god' && chapter == null ? <NavigationPanel key={`${pid}:${refreshVersion}`} pid={pid} /> : null}
    {holder === 'god' ? <ChapterMemoryPanel key={`checklist:${pid}`} pid={pid} refreshVersion={refreshVersion} onChanged={onChanged} /> : null}
    {holder === 'god' ? <MemoryCandidates key={`candidates:${pid}`} pid={pid} refreshVersion={refreshVersion} onChanged={onChanged} /> : null}
  </section>
}

function MemorySearch({ pid, holder, chapter, refreshVersion }: { pid: string; holder: string; chapter: number | null; refreshVersion: number }) {
  const [input, setInput] = useState('')
  const [query, setQuery] = useState('')
  const [scope, setScope] = useState('all')
  const [offset, setOffset] = useState(0)
  const [version, setVersion] = useState(0)
  const [result, setResult] = useState<LongMemoryResults | null>(null)
  const [coverage, setCoverage] = useState<LongMemoryCoverage | null>(null)
  const [document, setDocument] = useState<LongMemoryDocument | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [indexing, setIndexing] = useState(false)
  const [reading, setReading] = useState(false)
  const alive = useRef(true)
  const reads = useRef(0)
  const filter = { holder, ...(chapter == null ? {} : { chapter: String(chapter) }) }
  useEffect(() => { alive.current = true; return () => { alive.current = false; reads.current++ } }, [])
  useEffect(() => {
    let active = true
    reads.current++; setDocument(null); setReading(false); setResult(null); setCoverage(null); setError(''); setLoading(true)
    void v2.searchLongMemory(pid, { ...filter, query, scope, offset: String(offset) }).then((data) => {
      if (active) { setResult(data); setCoverage(data.coverage) }
    }).catch((err) => { if (active) setError(errorMessage(err)) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false; reads.current++ }
  }, [pid, holder, chapter, query, scope, offset, version, refreshVersion])
  const index = async () => {
    setIndexing(true); setError('')
    try { await v2.indexLongMemory(pid); if (alive.current) setVersion((n) => n + 1) }
    catch (err) { if (alive.current) setError(errorMessage(err)) }
    finally { if (alive.current) setIndexing(false) }
  }
  const read = async (id: string) => {
    const seq = ++reads.current
    setReading(true); setDocument(null); setError('')
    try { const data = await v2.readLongMemory(pid, id, filter); if (seq === reads.current) setDocument(data.document) }
    catch (err) { if (seq === reads.current) setError(errorMessage(err)) }
    finally { if (seq === reads.current) setReading(false) }
  }
  return <>
    {coverage ? <p className="section-sub" aria-live="polite">有效来源已索引 {coverage.indexed_sources}/{coverage.source_count} · {coverage.document_count} 个片段/条目 · 待索引 {coverage.unindexed_sources} · 旧索引 {coverage.stale_sources} · 待复核章节 {coverage.pending_review_chapters}</p> : null}
    {holder === 'god' ? <Button size="sm" icon={<Database size={14} />} disabled={loading || indexing} loading={indexing} onClick={() => void index()}>更新长篇索引</Button> : null}
    <form className="memory-toolbar" style={{ marginTop: 12 }} onSubmit={(event) => { event.preventDefault(); setOffset(0); setQuery(input.trim()); setVersion((n) => n + 1) }}>
      <input className="input" aria-label="历史关键词" placeholder="搜索历史关键词" maxLength={200} value={input} onChange={(event) => setInput(event.target.value)} style={{ flex: '1 1 160px', minWidth: 0 }} />
      <Select aria-label="记忆检索范围" value={scope} style={{ flex: '1 0 130px', minWidth: 130 }} onChange={(event) => { setScope(event.target.value); setOffset(0) }}>
        <option value="all">全部来源</option><option value="confirmed">已确认记忆</option>{holder === 'god' ? <option value="prose">签收正文</option> : null}
      </Select>
      <Button size="sm" type="submit" icon={<Search size={14} />} disabled={loading}>检索历史</Button>
    </form>
    {error ? <Callout tone="error" title="长篇记忆操作失败">{error}</Callout> : null}
    {loading ? <Spinner label="正在检索有效历史…" /> : result ? <>
      <p className="section-sub" aria-live="polite">命中 {result.total} 条{holder !== 'god' ? ' · 仅对应角色的已确认认知' : ''}</p>
      {!result.items.length ? <p>{coverage?.unindexed_sources ? '尚有来源未索引，请先更新长篇索引。' : coverage?.source_count === 0 ? '还没有可索引的有效签收正文或确认记忆。' : '当前条件没有命中；不代表已经确认没有此事或角色明确不知。'}</p> : null}
      <ul className="data-list">{result.items.map((item) => <li className="data-item" key={item.id}>
        <div className="data-item-head"><Badge tone="neutral">{KINDS[item.kind] || item.kind}</Badge><span>{item.chapter_number ? `第 ${item.chapter_number} 章后` : '故事开始前'}</span>{item.state ? <span>{STATES[item.state]}</span> : null}</div>
        <p className="data-summary">{item.text}</p><Button size="sm" variant="secondary" disabled={reading} onClick={() => void read(item.id)}>展开证据</Button>
      </li>)}</ul>
      {result.total > 10 || offset > 0 ? <div className="memory-toolbar"><Button size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 10))}>上一页</Button><span>第 {Math.floor(offset / 10) + 1} 页</span><Button size="sm" disabled={result.next_offset == null} onClick={() => setOffset(result.next_offset!)}>下一页</Button></div> : null}
    </> : null}
    {reading ? <Spinner label="正在读取证据…" /> : null}
    {document ? <section className="data-item" aria-label="历史证据原文" style={{ marginTop: 12, overflowWrap: 'anywhere' }}>
      <h4>{KINDS[document.kind]} · {document.chapter_number ? `第 ${document.chapter_number} 章后` : '故事开始前'}</h4>
      <p style={{ whiteSpace: 'pre-wrap' }}>{document.text}</p>
      {document.kind !== 'prose' ? <blockquote style={{ whiteSpace: 'pre-wrap' }}>原文依据：{document.evidence}</blockquote> : null}
      <p className="section-sub">来源字段：{document.reference?.field} · {document.reference?.revision ? `签收版本 r${document.reference.revision} · ` : ''}{document.reference?.start != null ? `字符区间 [${document.reference.start}, ${document.reference.end})` : '引文位置不唯一，需结合来源核对'}</p>
      <details><summary>来源标识</summary><pre className="issue-payload">{JSON.stringify(document.reference, null, 2)}</pre></details>
    </section> : null}
  </>
}

function MemoryCandidates({ pid, refreshVersion, onChanged }: { pid: string; refreshVersion: number; onChanged: () => void }) {
  const [coverage, setCoverage] = useState<LongMemoryCoverage | null>(null)
  const [jobs, setJobs] = useState<StewardJob[]>([])
  const [adoptedIds, setAdoptedIds] = useState<string[]>([])
  const [extractionRunning, setExtractionRunning] = useState(false)
  const [target, setTarget] = useState('')
  const [selected, setSelected] = useState('')
  const [entries, setEntries] = useState<MemoryEntry[]>([])
  const [included, setIncluded] = useState<boolean[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [version, setVersion] = useState(0)
  const alive = useRef(true)
  const job = jobs.find((j) => j.id === selected)
  const running = extractionRunning || jobs.some((j) => j.status === 'running')
  const adopted = adoptedIds.includes(selected)
  const edited = !adopted && !!job && (JSON.stringify(entries) !== JSON.stringify(job.result.entries || []) || included.some((v) => !v))
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    void Promise.all([v2.longMemory(pid), v2.steward(pid)]).then(([state, data]) => {
      if (!active) return
      setCoverage(state); setJobs(data.jobs.filter((j) => j.kind === 'initial' || j.kind === 'chapter'))
      setExtractionRunning(!!data.extraction_running)
      setAdoptedIds(data.memories.map((m) => m.job_id)); setError('')
    }).catch((err) => { if (active) { setCoverage(null); setError(errorMessage(err)) } })
    return () => { active = false }
  }, [pid, refreshVersion, version])
  useEffect(() => { if (!running) return; const timer = window.setInterval(() => setVersion((n) => n + 1), 1200); return () => clearInterval(timer) }, [running])
  useEffect(() => { setEntries(job?.result.entries || []); setIncluded((job?.result.entries || []).map(() => true)) }, [job?.id, job?.status])
  useEffect(() => {
    if (!edited) return
    const guard = (event: Event) => { if (!window.confirm('候选有未确认修改，确定放弃编辑并离开？')) event.preventDefault() }
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('novel-v2-navigation', guard); window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('novel-v2-navigation', guard); window.removeEventListener('beforeunload', unload) }
  }, [edited])
  const start = async () => {
    if (edited && !window.confirm('生成新候选将切换当前编辑，确定继续？')) return
    setBusy(true); setError('')
    try {
      const data = await v2.startSteward({ project_id: pid, kind: target ? 'chapter' : 'initial', ...(target ? { chapter_id: target } : {}) })
      if (alive.current) { setSelected(data.job.id); setVersion((n) => n + 1) }
    } catch (err) { if (alive.current) setError(errorMessage(err)) }
    finally { if (alive.current) setBusy(false) }
  }
  const adopt = async () => {
    if (!job) return
    setBusy(true); setError('')
    try {
      await v2.adoptMemory(job.id, entries.filter((_, i) => included[i]))
      if (alive.current) { setAdoptedIds((old) => [...old, job.id]); setVersion((n) => n + 1); onChanged() }
    } catch (err) { if (alive.current) setError(errorMessage(err)) }
    finally { if (alive.current) setBusy(false) }
  }
  const cancel = async () => {
    const active = jobs.find((j) => j.status === 'running')
    if (!active) return
    setBusy(true); setError('')
    try { await v2.cancelSteward(active.id); if (alive.current) setVersion((n) => n + 1) }
    catch (err) { if (alive.current) setError(errorMessage(err)) }
    finally { if (alive.current) setBusy(false) }
  }
  return <details style={{ marginTop: 16 }}>
    <summary>记忆整理与确认 · {coverage?.chapters_without_confirmed_memory.length ?? '…'} 章尚无有效确认记忆</summary>
    <div className="memory-toolbar" style={{ marginTop: 12 }}>
      <Select aria-label="待整理来源" value={target} style={{ flex: '1 0 130px', minWidth: 130 }} onChange={(event) => setTarget(event.target.value)}><option value="">初始设定</option>{coverage?.chapters_without_confirmed_memory.map((c) => <option key={c.id} value={c.id}>第 {c.number} 章 · {c.title || '未命名章节'}</option>)}</Select>
      <Button size="sm" disabled={!coverage || busy || running} onClick={() => void start()}>生成记忆候选（模型调用）</Button>
      {jobs.some((j) => j.status === 'running') ? <Button size="sm" disabled={busy} onClick={() => void cancel()}>取消记忆整理</Button> : null}
    </div>
    {jobs.length ? <Select aria-label="待确认记忆任务" value={selected} onChange={(event) => {
      if (edited && !window.confirm('切换任务将放弃当前编辑，确定继续？')) return
      setSelected(event.target.value)
    }}><option value="">选择候选任务</option>{jobs.map((j) => <option value={j.id} key={j.id}>{j.kind === 'initial' ? '初始记忆' : '章节记忆'} · {j.created_at} · {j.status === 'completed' ? adoptedIds.includes(j.id) ? '已采用' : '待确认' : j.status}</option>)}</Select> : null}
    {job?.status === 'running' ? <Spinner label="正在整理候选，尚未入库…" /> : null}
    {job?.error ? <Callout tone="error" title="记忆整理失败">{job.error}</Callout> : null}
    {job?.status === 'completed' ? <>
      {job.result.memory_audits?.some(a => a.status === 'author_override') ? <Callout tone="warn" title="作者授权越过记忆审查">此候选未完成全部记忆核对，请人工复核。</Callout> : null}
      {entries.map((entry, i) => <div className="bot-memory-choice" key={i}>
        <label><input type="checkbox" checked={included[i] || false} disabled={busy || adopted} onChange={(event) => setIncluded((old) => old.map((v, n) => n === i ? event.target.checked : v))} />{KINDS[entry.kind]} · {entry.holder === 'author' ? '作者' : entry.holder} · {STATES[entry.state]}</label>
        <Textarea aria-label={`长篇第${i + 1}条记忆`} rows={2} value={entry.text} disabled={busy || adopted} onChange={(event) => setEntries((old) => old.map((v, n) => n === i ? { ...v, text: event.target.value } : v))} />
        <blockquote>原文依据：{entry.evidence}</blockquote>
      </div>)}
      {adopted ? <p>已确认保存；索引自动同步，失败时可手动更新。</p> : <><p className="section-sub">确认初始或前章记忆会使后续确认记忆退役，后续章节须重新整理确认。</p><Button size="sm" variant="primary" icon={<Check size={14} />} disabled={busy || (job.kind === 'initial' && !included.some(Boolean))} loading={busy} onClick={() => void adopt()}>确认候选入库</Button></>}
    </> : null}
    {error ? <Callout tone="error" title="记忆候选操作失败">{error}</Callout> : null}
  </details>
}

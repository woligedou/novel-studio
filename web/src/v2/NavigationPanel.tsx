import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, BookOpen, ChevronRight, RefreshCw } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Select } from '../components/ui'
import { request } from './api'

type Build = { total: number; valid: number; stale: number; root: string | null; job: string; cursor: number; resumable: boolean }
type Source = { chapter_id: string; revision: number; start: number; end: number }
type Node = { id: string; level: string; title: string; summary: string; range: number[]; child_cues: {id:string;title:string;hint:string}[]; omitted_child_cues:number; omitted_confirmed: number; excluded_unconfirmed: number; source?: Source }
type Item = { id?: string; title?: string; label?: string; label_truncated?:boolean; quote?: string; quote_truncated?:boolean; source?: Source; text?: string; start?: number; end?: number }
type Result = { node?: Node; items: Item[]; next_offset: number | null; total: number }
const levels: Record<string,string> = { book:'全书',section:'节',chapter:'章',scene:'场景' }

export function NavigationPanel({ pid }: { pid: string }) {
  const [open, setOpen] = useState(false)
  return <details style={{ marginTop: 16 }} onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>分层导航摘要</summary>{open && <NavigationBrowser pid={pid} />}
  </details>
}

function NavigationBrowser({ pid }: { pid: string }) {
  const base = `/projects/${encodeURIComponent(pid)}/long-memory/navigation`
  const [state, setState] = useState<Build | null>(null)
  const [page, setPage] = useState<Result | null>(null)
  const [path, setPath] = useState<string[]>([])
  const [mode, setMode] = useState('children')
  const [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const current = path[path.length - 1] || state?.root
  useEffect(() => {
    let active = true
    void request<Build>(base).then(s => { if (active) setState(s) }).catch(e => { if (active) setError(errorMessage(e)) })
    return () => { active = false }
  }, [base, refresh])
  useEffect(() => {
    let active = true; setPage(null)
    if (state) void request<Result>(base + '/nodes?' + new URLSearchParams({ ...(current ? { node: current } : {}), mode, offset: String(offset) }))
      .then(p => { if (active) setPage(p) }).catch(e => { if (active) setError(errorMessage(e)) })
    return () => { active = false }
  }, [base, current, state, mode, offset])
  const go = (next: string[]) => { setPath(next); setMode('children'); setOffset(0); setPage(null); setError('') }
  const build = async () => {
    setBusy(true); setError(''); setPage(null)
    try {
      const s = await request<Build>(base + '/build','POST',state?.resumable ? { job:state.job,cursor:state.cursor } : {})
      setState(s); go([])
    } catch(e) { setError(errorMessage(e)); setRefresh(v => v+1) }
    finally { setBusy(false) }
  }
  return <section aria-label="作者分层导航">
    <div className="memory-toolbar"><Button size="sm" icon={<RefreshCw size={14} />} disabled={!state || busy} onClick={() => void build()}>{state?.resumable ? '继续重建' : '重建导航'}</Button>
      {state && <span aria-live="polite">有效 {state.valid}/{state.total} 块 · 过期 {state.stale} 块{state.resumable && ` · 已处理 ${state.cursor}/${state.total}`}</span>}</div>
    {error && <Callout tone="error" title="导航读取失败">{error}</Callout>}
    {page?.node && <><h4>{page.node.title}</h4><p>{page.node.summary || '尚无签收正文'}</p>
      <p className="section-sub">{levels[page.node.level]} · 第 {page.node.range.join('–')} 章 · 导航非独立事实 · 未摘入的确认依据 {page.node.omitted_confirmed} · 排除未确认 {page.node.excluded_unconfirmed}</p>
      {page.node.child_cues.length>0 && <details><summary>下层线索 · {page.node.child_cues.length} 条</summary>{page.node.child_cues.map(c => <p key={c.id}><strong>{c.title}</strong>：{c.hint}</p>)}{page.node.omitted_child_cues>0 && <small>其余 {page.node.omitted_child_cues} 项见下层目录</small>}</details>}
      <Select aria-label="导航展开方式" value={mode} onChange={e => { setMode(e.target.value); setOffset(0) }}>
        <option value="children">下层目录</option><option value="references">确认依据</option>{page.node.level==='scene' && <option value="prose">签收原文</option>}
      </Select></>}
    {path.length>0 && <Button size="sm" icon={<ArrowLeft size={14} />} onClick={() => go(path.slice(0,-1))}>上一级</Button>}
    {page && <ul className="data-list">{page.items.map((item,i) => <li className="data-item" key={item.id || i}>
      {item.title && item.id ? <Button size="sm" icon={<ChevronRight size={14} />} onClick={() => go([...path,item.id!])}>{item.title}</Button> : item.source ?
        <><strong>{item.label}{item.label_truncated && '…'}</strong><blockquote>{item.quote}{item.quote_truncated && '…（节选）'}</blockquote><small>签收版本 {item.source.revision} · 字符 [{item.source.start}, {item.source.end})</small></> :
        <><small>字符 [{item.start}, {item.end})</small><p style={{ whiteSpace:'pre-wrap' }}>{item.text}</p></>}
    </li>)}</ul>}
    {page?.node?.level==='scene' && mode==='children' && <Button size="sm" icon={<BookOpen size={14}/>} onClick={() => { setMode('prose'); setOffset(0) }}>展开签收原文</Button>}
    {page && (offset>0 || page.next_offset!==null) && <div className="memory-toolbar">
      <Button size="sm" disabled={!offset} icon={<ArrowLeft size={14}/>} onClick={() => setOffset(Math.max(0,offset-(mode==='prose'?2000:12)))}>上一页</Button>
      <Button size="sm" disabled={page.next_offset===null} icon={<ArrowRight size={14}/>} onClick={() => setOffset(page.next_offset!)}>下一页</Button></div>}
  </section>
}

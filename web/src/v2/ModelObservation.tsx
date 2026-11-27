import { useEffect, useMemo, useRef, useState } from 'react'
import { AlignLeft, Download, ListTree, RefreshCw, Square } from 'lucide-react'
import { Button, Callout, Modal, Segmented, Select } from '../components/ui'
import { downloadMarkdown } from '../lib/download'
import { errorMessage } from '../api'
import { ALL_NODES, STATUS, v2, type Log, type Run } from './api'
import { splitObservationText } from './observationText'

const roleName = (id: string) => ALL_NODES.find((node) => node.id === id)?.name || id
const callNames = { draft: '生成', question: '向上提问', answer: '上位答复', continuation: '答疑后续写' }
const callName = (log: Log) => callNames[log.observation?.call_type || 'draft']

export function ModelObservation({ open, onOpenChange, pid, cid, runs, onCancel }: {
  open: boolean; onOpenChange: (value: boolean) => void; pid: string; cid: string; runs: Run[]; onCancel: (run: Run) => Promise<void>
}) {
  const [selectedRun, setSelectedRun] = useState('')
  const [selectedCall, setSelectedCall] = useState('')
  const [logs, setLogs] = useState<Log[]>([])
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [pane, setPane] = useState<'reasoning' | 'output'>('reasoning')
  const [view, setView] = useState<'blocks' | 'raw'>('blocks')
  const [follow, setFollow] = useState(true)
  const [now, setNow] = useState(Date.now())
  const reading = useRef<HTMLDivElement>(null)
  const run = runs.find((item) => item.id === selectedRun) || runs[runs.length - 1]
  const active = run?.status === 'running' || run?.status === 'cancel_requested'
  const current = logs.find((item) => item.id === selectedCall) || logs[logs.length - 1]
  useEffect(() => { setSelectedRun(''); setSelectedCall(''); setLogs([]); setError('') }, [pid, cid])
  useEffect(() => { setSelectedCall(''); setLogs([]) }, [run?.id])
  useEffect(() => {
    if (!open || !active) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [open, active])
  useEffect(() => {
    if (!open || !run) return
    let disposed = false, pending = false
    const load = async () => {
      if (pending) return
      pending = true; setBusy(true)
      try {
        const data = await v2.logs({ project_id: pid, chapter_id: cid, run_id: run.id, observation_only: '1' })
        // 关窗、换运行或换章节后，慢请求不能覆盖新窗口的记录。
        if (!disposed) { setLogs([...data.logs].reverse()); setError('') }
      } catch (err) { if (!disposed) setError(errorMessage(err)) }
      finally { pending = false; if (!disposed) setBusy(false) }
    }
    void load()
    const timer = active ? window.setInterval(() => void load(), 900) : undefined
    return () => { disposed = true; if (timer) window.clearInterval(timer) }
  }, [open, pid, cid, run?.id, active, refresh])
  useEffect(() => {
    if (follow && reading.current) reading.current.scrollTop = reading.current.scrollHeight
  }, [current?.reasoning, current?.output, current?.status, current?.id, pane, view, follow, open])
  const text = (pane === 'reasoning' ? current?.reasoning : current?.output) || ''
  const receiving = current?.status === 'running'
  const blocks = useMemo(() => splitObservationText(text, receiving), [text, receiving])
  const blockCount = blocks.filter((block) => block.kind !== 'separator').length
  const elapsed = current?.status === 'running' ? Math.max(Number(current.elapsed_seconds || 0), (now - Date.parse(current.created_at)) / 1000, 0) : Number(current?.elapsed_seconds || 0)
  const phase = !current ? '等待调用记录' : current.status !== 'running' ? STATUS[current.status] || current.status : current.output ? '正在接收输出' : current.reasoning ? '正在接收推理' : '等待上游返回'
  const empty = pane === 'output' ? '尚未收到输出。' : current?.observation?.transport === 'demo' ? '本地演示不产生模型推理。' : current?.status === 'running' ? '等待接口返回可展示的推理内容；有些模型只返回结果。' : '此调用没有返回可展示的推理内容，旧日志也不会补造思考过程。'
  return <Modal open={open} onOpenChange={onOpenChange} title="模型思考" size="xl" description="上游返回的推理内容或摘要，与生成输出分开显示。未返回或加密内容不可展示。" footer={<>
    <span className="v2-muted">关闭窗口不影响后台运行。</span>
    {active && run ? <Button size="sm" variant="danger" icon={<Square size={14} />} disabled={cancelling || run.cancel_requested} onClick={async () => {
      setCancelling(true)
      try { await onCancel(run) } catch (err) { setError(errorMessage(err)) } finally { setCancelling(false) }
    }}>{run.cancel_requested ? '取消已请求' : '停止本次运行'}</Button> : null}
    <Button onClick={() => onOpenChange(false)}>关闭窗口</Button>
  </>}>
    <div className="v2-observation-controls">
      <label>运行记录<Select aria-label="思考窗口运行记录" value={selectedRun} onChange={(event) => setSelectedRun(event.target.value)}>
        <option value="">跟随最新运行</option>
        {[...runs].reverse().map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString()} · {roleName(item.node_id)} · {STATUS[item.status] || item.status}</option>)}
      </Select></label>
      <Button size="sm" icon={<RefreshCw size={14} />} disabled={busy || !run} onClick={() => setRefresh((value) => value + 1)}>刷新</Button>
      <Button size="sm" icon={<Download size={14} />} disabled={!logs.length} onClick={() => downloadMarkdown('模型思考-运行记录.md', logs.map((log) => `# ${roleName(log.node_id)} · ${callName(log)}\n\n${log.provider_name} / ${log.model}\n状态：${STATUS[log.status] || log.status}\n\n## 上游推理内容或摘要\n${log.reasoning || '接口未返回'}\n\n## 生成输出\n${log.output}\n\n## 错误\n${log.error || '无'}`).join('\n\n---\n\n'))}>导出记录</Button>
    </div>
    {error ? <Callout tone="error" title="读取观察记录失败">{error}</Callout> : null}
    {run?.usage_summary ? <p className="v2-muted" aria-label="运行实际用量">本次运行接口已报告：输入 {run.usage_summary.reported_input_tokens} / 输出 {run.usage_summary.reported_output_tokens} token · {run.usage_summary.reported_calls}/{run.usage_summary.calls} 次有完整账单{run.usage_summary.unreported_calls ? '；未报告部分未知' : ''}，包含失败与答疑调用。</p> : null}
    {!run ? <p className="v2-muted">当前章节还没有运行记录。</p> : <div className="v2-observation-layout">
      <nav className="v2-observation-calls" aria-label="模型调用记录">
        <button type="button" className={!selectedCall ? 'is-active' : ''} onClick={() => setSelectedCall('')}>跟随当前调用</button>
        {logs.map((log, index) => <button type="button" key={log.id} className={selectedCall === log.id ? 'is-active' : ''} onClick={() => setSelectedCall(log.id)}>
          <strong>{index + 1}. {roleName(log.node_id)}</strong><span>{callName(log)} · {STATUS[log.status] || log.status}</span>
        </button>)}
      </nav>
      <section className="v2-observation-reading" aria-label="模型观察内容">
        <div className="v2-observation-meta"><strong>{current ? `${roleName(current.node_id)} · ${callName(current)}` : '等待开始'}</strong><span role="status">{phase}</span>
          <span>{current?.provider_name} {current?.model}</span><span>{elapsed.toFixed(1)} 秒 · {current?.observation?.transport === 'stream' ? '流式接收' : current?.observation?.transport === 'buffered' ? '上游整包返回' : current?.observation?.transport === 'demo' ? '演示' : '等待响应'}</span>
        </div>
        {current?.error ? <p className="v2-inline-error">{current.error}</p> : null}
        <div className="v2-pane-tabs" role="tablist" aria-label="观察内容类型">
          <button type="button" role="tab" aria-selected={pane === 'reasoning'} onClick={() => setPane('reasoning')}>推理内容 / 摘要</button>
          <button type="button" role="tab" aria-selected={pane === 'output'} onClick={() => setPane('output')}>生成输出</button>
        </div>
        <div className="v2-observation-view"><Segmented value={view} onChange={setView} label="返回内容显示方式" options={[
          { value: 'blocks', label: '分块阅读', icon: <ListTree size={14} /> },
          { value: 'raw', label: '原始文本', icon: <AlignLeft size={14} /> },
        ]} /></div>
        <div ref={reading} className={`v2-observation-text is-${view}`} role="region" tabIndex={0} aria-label={pane === 'reasoning' ? '上游推理内容' : '实时生成输出'}>
          {!text ? <p className="v2-observation-empty">{empty}</p> : view === 'raw' ? <pre className="v2-observation-raw">{text}</pre> : blocks.map((block) => {
            // 原文起点作为 key；追加流片时保留已有段落和选择，不按显示序号重建整页。
            if (block.kind === 'separator') return <hr key={block.start} className="v2-observation-separator" />
            if (block.kind === 'heading') return <h3 key={block.start} className="v2-observation-heading">{block.text}</h3>
            if (block.kind === 'code') return <pre key={block.start} className="v2-observation-code">{block.text}</pre>
            if (block.kind === 'quote') return <blockquote key={block.start} className="v2-observation-quote">{block.text}</blockquote>
            if (block.kind === 'item') return <div key={block.start} className="v2-observation-item"><span className="v2-observation-marker">{block.marker}</span><span>{block.text}</span></div>
            return <p key={block.start} className="v2-observation-paragraph">{block.text}</p>
          })}
        </div>
        <div className="v2-observation-foot"><label><input type="checkbox" checked={follow} onChange={(event) => setFollow(event.target.checked)} />跟随文本末尾</label><span>{receiving ? <span className="v2-observation-receiving"><i className="v2-live-dot" aria-hidden="true" />接收中 · </span> : null}{view === 'blocks' ? `${blockCount} 段 · ` : ''}{text.length} 字符</span></div>
        {current?.observation?.reasoning_source ? <p className="v2-muted">上游字段：{current.observation.reasoning_source}</p> : null}
        {current?.usage ? <p className="v2-muted v2-wrap">接口报告用量：{JSON.stringify(current.usage)}</p> : null}
        {current?.observation?.context_budget ? <p className="v2-muted v2-wrap" aria-label="上下文预算估算">输入 {current.observation.context_budget.input_characters} 字符 · 保守估算 {current.observation.context_budget.input_token_estimate} token · 输出预留 {current.observation.context_budget.output_reserved_tokens} token · {current.observation.context_budget.configured_context_tokens ? `配置窗口 ${current.observation.context_budget.configured_context_tokens}` : '未配置模型窗口'}。估算不是实际账单。</p> : null}
      </section>
    </div>}
  </Modal>
}

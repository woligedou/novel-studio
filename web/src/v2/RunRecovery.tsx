import { useEffect, useState } from 'react'
import { FileCheck2, RefreshCw } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Field, Textarea } from '../components/ui'
import { ALL_NODES, v2, type Log, type Run } from './api'

export function RunRecovery({ pid, cid, run, disabled, instruction, onInstructionChange, onRetry, onRecover }: {
  pid: string; cid: string; run: Run; disabled: boolean; instruction: string
  onInstructionChange: (value: string) => void; onRetry: () => void; onRecover: () => void
}) {
  const [logs, setLogs] = useState<Log[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [reload, setReload] = useState(0)
  const node = run.current_node || run.node_id
  const name = ALL_NODES.find((item) => item.id === node)?.name || node
  const blocked = run.error?.startsWith('DRAFT_BLOCKED:')
  const incomplete = node === 'final' && run.error?.startsWith('INCOMPLETE_FINAL:')
  useEffect(() => {
    let cancelled = false
    setLoading(true); setLogs([]); setError('')
    v2.logs({ project_id: pid, chapter_id: cid, run_id: run.id }).then((result) => {
      if (!cancelled) setLogs(result.logs.filter((log) => log.status === 'failed' || log.status === 'paused'))
    }).catch((err) => { if (!cancelled) setError(errorMessage(err)) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [pid, cid, run.id, reload])
  return <details className="v2-run-recovery" open={blocked || incomplete} aria-label="运行问题与重试">
    <summary>{name} · {blocked ? '协作阻塞详情' : '运行问题详情'}</summary>
    {loading ? <p role="status">正在读取本次记录…</p> : error ? <p role="alert">{error}<Button size="sm" variant="ghost" onClick={() => setReload((value) => value + 1)}>重新读取</Button></p> : <>
      {logs.length ? logs.map((log) => <section key={log.id}>
        <p>{log.error}</p>
        {log.output ? <pre className="v2-prose">{log.output}</pre> : <p className="v2-muted">本次没有返回正文。</p>}
      </section>) : <p>{run.error}</p>}
    </>}
    {incomplete ? <><p>正文已保留在响应中时，可重新校验并恢复。不会调用模型或改写正文。</p><Button size="sm" icon={<FileCheck2 size={14} />} disabled={disabled || !!instruction.trim()} onClick={onRecover}>校验并恢复已生成正文</Button></> : null}
    <Field label="本次补充决定（可选）" htmlFor="v2-retry-instruction" hint="仅用于本次重试；需要长期沿用的设定请另行保存。">
      <Textarea id="v2-retry-instruction" rows={3} maxLength={5000} value={instruction} disabled={disabled} onChange={(event) => onInstructionChange(event.target.value)} />
    </Field>
    <Button size="sm" icon={<RefreshCw size={14} />} disabled={disabled} onClick={onRetry}>重试{name}</Button>
  </details>
}

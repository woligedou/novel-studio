import { useEffect, useState } from 'react'
import { Copy } from 'lucide-react'
import { errorMessage } from '../api'
import { Button } from '../components/ui'
import { v2 } from './api'

export function RetainedOutput({ pid, runId, stage }: { pid: string; runId: string; stage: string }) {
  const [output, setOutput] = useState('')
  const [status, setStatus] = useState('正在读取本轮返回…')
  useEffect(() => {
    let current = true
    void v2.logs({ project_id: pid, run_id: runId, observation_only: '1', limit: '1' }).then(({ logs }) => {
      if (!current) return
      const raw = logs[0]?.output || ''
      setOutput(raw)
      setStatus(raw ? '' : '本轮没有可展示的模型输出。')
    }).catch(err => { if (current) setStatus(errorMessage(err)) })
    return () => { current = false }
  }, [pid, runId])
  return <section aria-label="本轮保留的原文"><h4>{stage}</h4>
    {output && <><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: '20rem', overflowY: 'auto' }}>{output}</pre>
      <Button icon={<Copy size={14} />} onClick={async () => {
        try { await navigator.clipboard.writeText(output); setStatus('已复制原文。') }
        catch { setStatus('请选中上方原文后复制。') }
      }}>复制原文</Button></>}
    {status && <p role="status">{status}</p>}
  </section>
}

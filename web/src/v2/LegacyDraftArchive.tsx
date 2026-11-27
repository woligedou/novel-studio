import { useEffect, useState } from 'react'
import { Archive, Download } from 'lucide-react'
import { api, errorMessage } from '../api'
import type { LayerCandidate } from '../types'
import { Button, Callout, Modal, Select } from '../components/ui'
import { downloadMarkdown } from '../lib/download'

// 旧稿只供查阅与导出，不能从归档重新启动另一套生成链或覆盖正文。
export function LegacyDraftArchive({ pid, cid, chapterNumber }: { pid: string; cid: string; chapterNumber: number }) {
  const [items, setItems] = useState<LayerCandidate[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let disposed = false
    setItems([]); setSelectedId(''); setOpen(false); setError('')
    void api.listCandidates(pid, cid).then(({ candidates }) => {
      if (!disposed) { setItems(candidates); setSelectedId(candidates[0]?.id || '') }
    }).catch((err) => { if (!disposed) setError(errorMessage(err)) })
    return () => { disposed = true }
  }, [pid, cid])
  const selected = items.find((item) => item.id === selectedId)
  if (error) return <Callout tone="warn" title="旧稿归档暂不可读">{error}</Callout>
  if (!items.length) return null
  return <>
    <Button icon={<Archive size={15} />} onClick={() => setOpen(true)}>查看旧稿归档</Button>
    <Modal open={open} onOpenChange={setOpen} title="旧稿归档" size="xl" description={`第${chapterNumber}章 · ${items.length} 份历史稿 · 只读`} footer={<>
      <Button icon={<Download size={15} />} onClick={() => downloadMarkdown(`第${chapterNumber}章-旧稿归档.md`, [...items].reverse().map((item) =>
        `# ${item.stage_label} · ${item.id}\n\n时间：${item.created_at}\n模型：${item.model}\n基线：章节 r${item.base_revision} / 世界 r${item.world_revision}\n\n${item.content}`,
      ).join('\n\n---\n\n'))}>导出旧稿</Button>
      <Button onClick={() => setOpen(false)}>关闭归档</Button>
    </>}>
      <Select aria-label="选择历史旧稿" value={selectedId} onChange={(event) => setSelectedId(event.target.value)}>{items.map((item) => <option key={item.id} value={item.id}>{item.stage_label} · {new Date(item.created_at).toLocaleString()}</option>)}</Select>
      {selected ? <article aria-label="旧稿只读内容">
        <p className="v2-muted">{selected.model} · {selected.mode} · 章节 r{selected.base_revision} / 世界 r{selected.world_revision}</p>
        <pre className="v2-prose">{selected.content}</pre>
        {selected.trace ? <details><summary>历史输入与调用资料</summary><h3>输入稿</h3><pre className="v2-prose">{selected.trace.input_content}</pre><h3>调用指令</h3><pre className="v2-prose">{selected.trace.system_prompt}{'\n\n'}{selected.trace.request_prompt}</pre></details> : null}
      </article> : null}
    </Modal>
  </>
}

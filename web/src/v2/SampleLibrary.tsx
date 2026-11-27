import { useCallback, useEffect, useRef, useState } from 'react'
import { Check, Plus, Sparkles } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Field, Input, Modal, Select, Textarea } from '../components/ui'
import { useWorkspace } from '../workspace'
import { STATUS, v2, type SampleState } from './api'

export function SampleLibrary({ open, onClose, onSelected }: { open: boolean; onClose: () => void; onSelected: () => Promise<void> }) {
  const { project, chapter, notify } = useWorkspace()
  const pid = project?.id, cid = chapter?.id
  const [state, setState] = useState<SampleState | null>(null)
  const [kind, setKind] = useState<'style' | 'voice'>('style')
  const [character, setCharacter] = useState('')
  const [scene, setScene] = useState('')
  const [text, setText] = useState('')
  const [title, setTitle] = useState('')
  const [selected, setSelected] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [importOpen, setImportOpen] = useState(false)
  const version = useRef(0)
  const load = useCallback(async () => {
    if (!pid || !cid) return
    const current = ++version.current
    try { const data = await v2.samples(pid, cid); if (version.current === current) { setState(data); setError('') } }
    catch (err) { if (version.current === current) setError(errorMessage(err)) }
  }, [pid, cid])
  useEffect(() => { if (open) void load(); return () => { version.current++ } }, [open, load])
  const running = state?.runs.find((r) => r.status === 'running')
  useEffect(() => { if (!open || !running) return; const timer = window.setInterval(() => void load(), 1600); return () => window.clearInterval(timer) }, [open, running?.id, load])
  const items = (state?.samples || []).filter((sample) => sample.kind === kind && (kind !== 'voice' || !character || sample.character === character)).slice().reverse()
  const sample = items.find((item) => item.id === selected) || items[0]
  return <Modal open={open} onOpenChange={(next) => { if (!next) onClose() }} title="文风与角色声线样本" size="xl" description="同一个场景生成多个候选，再选择喜欢的写法；也可导入自己的参考文字。样本不占六个稿位，不改章节正文。" footer={<Button onClick={onClose}>返回画布</Button>}>
    {error ? <Callout tone="error" title="样本操作失败">{error}</Callout> : null}
    <div className="v2-sample-controls"><Select aria-label="样本类型" value={kind} onChange={(e) => { setKind(e.target.value as typeof kind); setSelected('') }}><option value="style">总体叙述文风</option><option value="voice">角色声线</option></Select>
      {kind === 'voice' ? <Input aria-label="样本角色" placeholder="角色名" value={character} onChange={(e) => setCharacter(e.target.value)} list="sample-characters" /> : null}
      <datalist id="sample-characters">{project?.characters.map((c) => <option key={c.id} value={c.name} />)}</datalist>
      <Button size="sm" icon={<Plus size={14} />} onClick={() => setImportOpen((prev) => !prev)}>导入自己的样本</Button></div>
    {importOpen ? <div className="v2-sample-import"><Field label="样本名称" htmlFor="sample-title"><Input id="sample-title" value={title} onChange={(e) => setTitle(e.target.value)} /></Field><Field label="参考文字" htmlFor="sample-content"><Textarea id="sample-content" rows={5} value={text} onChange={(e) => setText(e.target.value)} /></Field><Button disabled={!!busy || !!running || !text.trim() || (kind === 'voice' && !character.trim())} onClick={() => {
      setBusy('import'); void v2.importSample(pid!, cid!, { kind, character, title, content: text }).then(async () => { setText(''); setTitle(''); setImportOpen(false); await load(); notify('success', '参考样本已保存，选择采用后才会用于后续创作。') }).catch((err) => setError(errorMessage(err))).finally(() => setBusy(''))
    }}>保存导入样本</Button></div> : null}
    <Field label="同场景试写要求" htmlFor="sample-scene" hint="请明确同一个场景与不可改变的事实。生成 3 个候选会调用 3 次模型：文风使用修辞稿模型，声线使用声线稿模型。"><Textarea id="sample-scene" rows={3} value={scene} onChange={(e) => setScene(e.target.value)} placeholder="如：同写陈照修好漏雨屋檐后向七娘借宿，结局都是只允住一夜；比较克制、朴实、细腻三种表达。" /></Field>
    <div className="v2-actions"><Button variant="primary" icon={<Sparkles size={14} />} disabled={!!busy || !!running || !scene.trim() || (kind === 'voice' && !character.trim())} loading={busy === 'generate'} onClick={() => {
      setBusy('generate'); setError(''); void v2.generateSamples(pid!, cid!, { kind, character, instruction: scene, count: 3 }).then(async () => { await load() }).catch((err) => setError(errorMessage(err))).finally(() => setBusy(''))
    }}>生成三个同场景候选</Button>{running ? <><span className="v2-muted" role="status">生成中 · 已调用 {running.calls} / {running.count} 次；关闭窗口后仍继续。</span><Button size="sm" disabled={!!busy} onClick={() => { setBusy('cancel'); void v2.cancelSamples(pid!, cid!, running.id).then(load).catch((err) => setError(errorMessage(err))).finally(() => setBusy('')) }}>停止样本生成</Button></> : null}</div>
    {state?.runs[0] && !running ? <p className="v2-muted">最近样本任务：{STATUS[state.runs[0].status] || state.runs[0].status}{state.runs[0].error ? ` · ${state.runs[0].error}` : ''}</p> : null}
    <div className="v2-samples-grid"><nav aria-label="可选样本列表">{!items.length ? <p className="v2-muted">还没有样本。导入自己的文字，或先生成三个候选。</p> : items.map((item) => <button type="button" key={item.id} className={`v2-sample-option ${sample?.id === item.id ? 'is-active' : ''}`} onClick={() => setSelected(item.id)}><strong>{item.title || (item.kind === 'style' ? '文风样本' : `${item.character}声线`)}</strong><small>{item.selected ? '✓ 已采用' : item.source === 'manual' ? '作者导入' : `${item.model} · ${item.mode === 'demo' ? '演示' : '生成候选'}`}</small><p>{item.content.slice(0, 75)}…</p></button>)}</nav>
      <section className="v2-sample-reading">{sample ? <><h3>{sample.title || '样本文字'}</h3>{sample.mode === 'demo' ? <Callout tone="warn" title="本地演示，不代表模型文学质量">仅用于验证样本保存与选择链路。</Callout> : null}<pre className="v2-prose">{sample.content}</pre><Button variant="primary" icon={<Check size={14} />} disabled={!!busy || !!running || sample.selected} onClick={() => {
        setBusy('select'); void v2.workflow(pid!, cid!).then((wf) => v2.selectSample(pid!, cid!, sample.id, { selected: true, expected_revision: wf.revision })).then(async () => { await load(); await onSelected(); notify('success', '样本已采用。后续创作将以此为参考，既有稿件不会被直接改写。') }).catch((err) => setError(errorMessage(err))).finally(() => setBusy(''))
      }}>{sample.selected ? '当前已采用' : '采用这个样本'}</Button></> : <p className="v2-muted">选择一个样本，阅读完整文字后再决定。</p>}</section></div>
  </Modal>
}

import { useEffect, useState } from 'react'
import { BookOpen, RotateCcw, Trash2 } from 'lucide-react'
import { errorMessage } from '../api'
import type { Project } from '../types'
import { useWorkspace } from '../workspace'
import { Button, Callout, Modal } from '../components/ui'
import { v2 } from './api'

export function Bookshelf({ onNewProject }: { onNewProject: () => void }) {
  const { projects, switchProject, setView, removeProject, restoreProject } = useWorkspace()
  const [trash, setTrash] = useState<Project[]>([])
  const [target, setTarget] = useState<Project | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const load = async () => { try { setTrash((await v2.trash()).projects) } catch (err) { setError(errorMessage(err)) } }
  useEffect(() => { void load() }, [])
  const remove = async () => {
    if (!target) return
    setBusy(true); setError('')
    try { if (await removeProject(target.id, target.title)) { setTarget(null); await load() } }
    catch (err) { setError(errorMessage(err)) } finally { setBusy(false) }
  }
  return <main className="v2-page" aria-label="小说书架"><div className="v2-page-head"><div><h1>小说书架</h1><p>管理作品。删除后移入回收站，正文、稿件历史与记忆快照仍可恢复。</p></div><Button variant="primary" onClick={onNewProject}>新建作品</Button></div>
    <div className="v2-books-grid">{projects.map((p) => <article className="v2-card" key={p.id}><h2><BookOpen size={18} /> {p.title}</h2><p className="v2-muted">{p.genre || '未设题材'}</p><p>{p.premise || '尚未填写故事方向'}</p><div className="v2-actions"><Button disabled={busy} onClick={() => { switchProject(p.id); setView('steward') }}>打开作品</Button><Button variant="danger" icon={<Trash2 size={15} />} disabled={busy} onClick={() => { setTarget(p); setError('') }}>删除作品</Button></div></article>)}</div>
    {!projects.length ? <p>书架暂无作品，可以新建作品或从回收站恢复。</p> : null}
    <section className="v2-card v2-steward-memory"><h2><Trash2 size={18} /> 回收站</h2>{trash.length ? trash.map((p) => <div className="v2-trash-row" key={p.id}><span>{p.title} <small>{p.genre}</small></span><Button disabled={busy} icon={<RotateCcw size={14} />} onClick={() => { setBusy(true); setError(''); void restoreProject(p.id).then(load).catch((err) => setError(errorMessage(err))).finally(() => setBusy(false)) }}>恢复作品</Button></div>) : <p className="v2-muted">回收站为空。当前不提供不可恢复的永久删除。</p>}</section>
    {error && !target ? <Callout tone="error" title="书架操作失败">{error}</Callout> : null}
    <Modal open={!!target} onOpenChange={(open) => { if (!busy && !open) setTarget(null) }} dismissible={!busy} title="删除作品" description="作品将移入回收站，可在书架恢复。" footer={<><Button disabled={busy} onClick={() => setTarget(null)}>取消</Button><Button variant="danger" loading={busy} onClick={() => void remove()}>确认移入回收站</Button></>}><p>确定删除《{target?.title}》吗？书架与作品切换列表将不再显示它。</p><p>正文、章节、历史版本、六阶候选、记忆和日志全部保留；恢复后可以继续创作。作品有生成任务运行时，删除会被拒绝。</p>{error ? <Callout tone="error" title="删除失败">{error}</Callout> : null}</Modal>
  </main>
}

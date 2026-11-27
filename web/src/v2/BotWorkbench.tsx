import { lazy, Suspense, useEffect, useState } from 'react'
import { BookOpen, Download, FileText, Globe2, Network, Plus, ScrollText, Settings2 } from 'lucide-react'
import { useWorkspace, WorkspaceViewScope, type ViewKind } from '../workspace'
import { Button, Modal, Spinner } from '../components/ui'
import { EditorPane } from '../components/EditorPane'
import { RightPanel } from '../components/RightPanel'
import { Sidebar } from '../components/Sidebar'
import { PlanView } from '../components/PlanView'
import { MemoryView } from '../components/MemoryView'
import { CommitDialog } from '../components/dialogs/CommitDialog'
import { ExportDialog } from '../components/dialogs/ExportDialog'
import { NewProjectDialog } from '../components/dialogs/NewProjectDialog'
import { NewChapterDialog } from '../components/dialogs/NewChapterDialog'

const CreationDesk = lazy(() => import('./CreationDesk').then((m) => ({ default: m.CreationDesk })))
const Canvas = lazy(() => import('./CreativeCanvas').then((m) => ({ default: m.CreativeCanvas })))
const Models = lazy(() => import('./ModelCenter').then((m) => ({ default: m.ModelCenter })))
const Logs = lazy(() => import('./RunLogs').then((m) => ({ default: m.RunLogs })))
const Books = lazy(() => import('./Bookshelf').then((m) => ({ default: m.Bookshelf })))
const Steward = lazy(() => import('./StewardDesk').then((m) => ({ default: m.LegacyStewardDesk })))
const NAMES: Record<ViewKind, string> = { write: '正文与签收', plan: '作品资料', memory: '记忆资料', canvas: '六阶工作台', models: '模型设置', logs: '调用记录', steward: '设定与记忆', bookshelf: '作品管理', creation: '规划与方案', progress: '制作进度' }

export function BotWorkbench({ view, onView, onClose, requestedDialog, onRequestHandled }: {
  view: ViewKind | null; onView: (view: ViewKind) => void; onClose: () => void
  requestedDialog?: { id: number; kind: 'project' | 'chapter' }; onRequestHandled?: () => void
}) {
  const { project } = useWorkspace()
  const [dialog, setDialog] = useState<'commit' | 'export' | 'project' | 'chapter' | null>(null)
  useEffect(() => { if (requestedDialog) { setDialog(requestedDialog.kind); onRequestHandled?.() } }, [requestedDialog?.id])
  const navigate = (next: ViewKind) => {
    if (next === 'steward') { close(); return }
    if (window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-panel' } }))) onView(next)
  }
  const close = () => {
    if (dialog) return
    if (window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-panel' } }))) onClose()
  }
  return <WorkspaceViewScope onNavigate={navigate}>
    <Modal open={!!view} onOpenChange={(open) => { if (!open) close() }} title={`Bot 工作面板 · ${view ? NAMES[view] : ''}`} size="xl"
      description={project?.title || '当前作品'} footer={<Button onClick={close}>回到对话</Button>}>
      <div className="bot-work-tools" role="toolbar" aria-label="Bot 工作工具">
        {([{ id: 'bookshelf', name: '作品管理', icon: BookOpen }, { id: 'plan', name: '作品资料', icon: Globe2 }, { id: 'creation', name: '规划与方案', icon: Network }, { id: 'write', name: '正文与签收', icon: FileText }, { id: 'models', name: '模型设置', icon: Settings2 }, { id: 'logs', name: '调用记录', icon: ScrollText }] as const).map((tool) => <Button size="sm" key={tool.id} icon={<tool.icon size={14} />} variant={view === tool.id ? 'primary' : 'ghost'} onClick={() => navigate(tool.id)}>{tool.name}</Button>)}
        <Button size="sm" icon={<Plus size={14} />} onClick={() => setDialog('chapter')} disabled={!project}>新建章节</Button>
        <Button size="sm" icon={<Download size={14} />} onClick={() => setDialog('export')} disabled={!project}>导出作品</Button>
      </div>
      <div className="bot-work-panel"><Suspense fallback={<Spinner label="正在打开工作面板" />}>
        {view === 'creation' ? <CreationDesk /> : view === 'canvas' ? <Canvas /> : view === 'plan' ? <PlanView /> : view === 'memory' ? <MemoryView /> : view === 'models' ? <Models /> : view === 'logs' ? <Logs /> : view === 'bookshelf' ? <Books onNewProject={() => setDialog('project')} /> : view === 'steward' ? <Steward initialJobId="" /> : view === 'write' ? <div className="bot-editor-layout"><Sidebar onNewChapter={() => setDialog('chapter')} /><EditorPane onNewChapter={() => setDialog('chapter')} onNewProject={() => setDialog('project')} onOpenCommit={() => setDialog('commit')} onOpenExport={() => setDialog('export')} /><RightPanel onOpenCommit={() => setDialog('commit')} /></div> : null}
      </Suspense></div>
    </Modal>
    <CommitDialog open={dialog === 'commit'} onClose={() => setDialog(null)} />
    <ExportDialog open={dialog === 'export'} onClose={() => setDialog(null)} />
    <NewProjectDialog open={dialog === 'project'} onClose={() => setDialog(null)} />
    <NewChapterDialog open={dialog === 'chapter'} onClose={() => setDialog(null)} />
  </WorkspaceViewScope>
}

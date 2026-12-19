import { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import { Feather, RefreshCw } from 'lucide-react'
import { useWorkspace } from './workspace'
import { useMediaQuery } from './lib/useMediaQuery'
import { APP_VERSION_LABEL } from './lib/version'
import { Header } from './components/Header'
import { Sidebar } from './components/Sidebar'
import { EditorPane } from './components/EditorPane'
import { RightPanel } from './components/RightPanel'
import { PlanView } from './components/PlanView'
import { MemoryView } from './components/MemoryView'
import { Toasts } from './components/Toasts'
import { Button, Callout, Spinner } from './components/ui'
import { NewProjectDialog } from './components/dialogs/NewProjectDialog'
import { NewChapterDialog } from './components/dialogs/NewChapterDialog'
import { CommitDialog } from './components/dialogs/CommitDialog'
import { ExportDialog } from './components/dialogs/ExportDialog'
import { UnsavedGuardDialog } from './components/dialogs/UnsavedGuardDialog'
import './v2/v2.css'

const CreativeCanvas = lazy(() => import('./v2/CreativeCanvas').then((module) => ({ default: module.CreativeCanvas })))
const ModelCenter = lazy(() => import('./v2/ModelCenter').then((module) => ({ default: module.ModelCenter })))
const RunLogs = lazy(() => import('./v2/RunLogs').then((module) => ({ default: module.RunLogs })))
const StewardDesk = lazy(() => import('./v2/StewardDesk').then((module) => ({ default: module.StewardDesk })))
const Bookshelf = lazy(() => import('./v2/Bookshelf').then((module) => ({ default: module.Bookshelf })))
const CreationDesk = lazy(() => import('./v2/CreationDesk').then((module) => ({ default: module.CreationDesk })))
const ProductionProgress = lazy(() => import('./v2/ProductionProgress').then((module) => ({ default: module.ProductionProgress })))

type DialogKind = 'newProject' | 'newChapter' | 'export' | null

export default function App() {
  const { bootState, bootError, retryBoot, view, setView, openProgressTarget, project } = useWorkspace()
  const rightDrawer = useMediaQuery('(max-width: 1180px)')
  const leftDrawer = useMediaQuery('(max-width: 900px)')
  const [leftOpen, setLeftOpen] = useState(false)
  const [rightOpen, setRightOpen] = useState(false)
  const [dialog, setDialog] = useState<DialogKind>(null)
  const [committing, setCommitting] = useState(false)

  useEffect(() => {
    if (!leftDrawer) setLeftOpen(false)
  }, [leftDrawer])

  useEffect(() => {
    if (!rightDrawer) setRightOpen(false)
  }, [rightDrawer])

  useEffect(() => {
    setLeftOpen(false)
    setRightOpen(false)
  }, [view])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setLeftOpen(false)
        setRightOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const openDialog = useCallback((kind: Exclude<DialogKind, null>) => setDialog(kind), [])
  const closeDialog = useCallback(() => setDialog(null), [])
  const botTool = (target: string, dialog?: string) => window.dispatchEvent(new CustomEvent('novel-bot-tool', { detail: { view: target, dialog } }))
  const closeDrawers = useCallback(() => {
    setLeftOpen(false)
    setRightOpen(false)
  }, [])

  if (bootState === 'loading') {
    return (
      <div className="boot-screen">
        <div className="boot-card">
          <div className="boot-brand">
            <span className="brand-mark" aria-hidden="true">
              <Feather size={17} />
            </span>
            <div>
              <h1 className="boot-title">小说工作台</h1>
              <span className="brand-sub">{APP_VERSION_LABEL}</span>
            </div>
          </div>
          <p className="boot-text">正在连接本机后端并读取作品与样例章节…</p>
          <Spinner label="正在连接后端" />
        </div>
      </div>
    )
  }

  if (bootState === 'error') {
    return (
      <div className="boot-screen">
        <div className="boot-card" role="alert">
          <div className="boot-brand">
            <span className="brand-mark" aria-hidden="true">
              <Feather size={17} />
            </span>
            <div>
              <h1 className="boot-title">无法打开小说工作台</h1>
              <span className="brand-sub">需要本机后端服务</span>
            </div>
          </div>
          <p className="boot-text">
            前端没有启动任何模拟数据；写作、检查、记忆与导出都必须请求真实后端。请先启动后端服务后重试。
          </p>
          <Callout tone="error" title="后端连接失败">
            {bootError || '未知错误'}
          </Callout>
          <p className="boot-text" style={{ marginTop: 12 }}>
            默认地址：<code className="mono-path">http://127.0.0.1:8765</code>
          </p>
          <div className="boot-actions">
            <Button variant="primary" icon={<RefreshCw size={15} />} onClick={() => void retryBoot()}>
              重试连接
            </Button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="app">
      <Header
        onNewProject={() => view === 'steward' ? botTool('bookshelf', 'project') : openDialog('newProject')}
        onNewChapter={() => view === 'steward' ? botTool('write', 'chapter') : openDialog('newChapter')}
        onOpenAi={() => view === 'steward' ? botTool('models') : setView('models')}
        onOpenExport={() => openDialog('export')}
        leftDrawer={leftDrawer}
        rightDrawer={rightDrawer}
        rightOpen={rightOpen}
        onToggleLeft={() => setLeftOpen((open) => !open)}
        onToggleRight={() => setRightOpen((open) => !open)}
      />

      <div className={`workspace ${view !== 'write' ? 'without-right' : ''} ${view === 'canvas' ? 'is-canvas' : ''} ${['models', 'logs', 'steward', 'bookshelf', 'creation', 'progress'].includes(view) ? 'is-v2-page' : ''}`.trim()}>
        {!leftDrawer && !['models', 'logs', 'steward', 'bookshelf', 'creation', 'progress'].includes(view) ? <Sidebar onNewChapter={() => openDialog('newChapter')} /> : null}

        <Suspense fallback={<main className="v2-canvas-empty"><Spinner label="正在打开工作区" /></main>}>{view === 'write' ? (
          <EditorPane
            onNewChapter={() => openDialog('newChapter')}
            onNewProject={() => openDialog('newProject')}
            onOpenCommit={() => setCommitting(true)}
            onOpenExport={() => openDialog('export')}
          />
        ) : view === 'canvas' ? (
          <CreativeCanvas />
        ) : view === 'models' ? (
          <ModelCenter />
        ) : view === 'logs' ? (
          <RunLogs />
        ) : view === 'plan' ? (
          <PlanView />
        ) : view === 'steward' ? (
          <StewardDesk />
        ) : view === 'creation' ? (
          <CreationDesk />
        ) : view === 'progress' ? (
          <ProductionProgress onOpen={openProgressTarget} />
        ) : view === 'bookshelf' ? (
          <Bookshelf onNewProject={() => openDialog('newProject')} />
        ) : (
          <MemoryView />
        )}</Suspense>

        {view === 'write' && !project?.plot_enabled && !rightDrawer ? (
          <RightPanel onOpenCommit={() => setCommitting(true)} />
        ) : null}
      </div>

      {leftOpen && leftDrawer ? (
        <>
          <div className="drawer-backdrop" onClick={closeDrawers} aria-hidden="true" />
          <div className="drawer-panel drawer-left" role="dialog" aria-modal="true" aria-label="作品与章节导航">
            <div className="drawer-head">
              <strong>作品与章节</strong>
              <Button variant="secondary" size="sm" onClick={() => setLeftOpen(false)}>
                关闭
              </Button>
            </div>
            <div className="drawer-body">
              <Sidebar onNewChapter={() => openDialog('newChapter')} onNavigate={() => setLeftOpen(false)} />
            </div>
          </div>
        </>
      ) : null}

      {rightOpen && rightDrawer && view === 'write' ? (
        <>
          <div className="drawer-backdrop" onClick={closeDrawers} aria-hidden="true" />
          <div className="drawer-panel drawer-right" role="dialog" aria-modal="true" aria-label="章节辅助面板">
            <div className="drawer-head">
              <strong>章计划 / 检查与签收</strong>
              <Button variant="secondary" size="sm" onClick={() => setRightOpen(false)}>
                关闭
              </Button>
            </div>
            <div className="drawer-body">
              <RightPanel
                onOpenCommit={() => {
                  setRightOpen(false)
                  setCommitting(true)
                }}
              />
            </div>
          </div>
        </>
      ) : null}

      <NewProjectDialog open={dialog === 'newProject'} onClose={closeDialog} />
      <NewChapterDialog open={dialog === 'newChapter'} onClose={closeDialog} />
      <ExportDialog open={dialog === 'export'} onClose={closeDialog} />
      <CommitDialog open={committing} onClose={() => setCommitting(false)} />
      <UnsavedGuardDialog />
      <Toasts />
    </div>
  )
}

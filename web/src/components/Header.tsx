import {
  Download,
  Feather,
  Menu,
  PanelRight,
  PenLine,
  Plus,
  Settings2,
  Workflow,
  ScrollText,
  BookOpen,
  Sparkles,
  ListChecks,
} from 'lucide-react'
import { useWorkspace, type ViewKind } from '../workspace'
import { IconButton } from './ui'
import { APP_VERSION_LABEL } from '../lib/version'

const VIEW_ITEMS: Array<{ value: ViewKind; label: string; icon: typeof PenLine }> = [
  { value: 'bookshelf', label: '书架', icon: BookOpen },
  { value: 'steward', label: 'Bot', icon: Sparkles },
  { value: 'progress', label: '进度', icon: ListChecks },
  { value: 'creation', label: '主编', icon: Sparkles },
  { value: 'canvas', label: '六阶画布', icon: Workflow },
  { value: 'write', label: '正文', icon: PenLine },
]

function ViewTabs() {
  const { view, setView } = useWorkspace()
  // 旧链接仍可直达二级页面，导航归属到对应工作区。
  const activeView = view === 'plan' ? 'creation' : view === 'memory' ? 'steward' : view
  return (
    <nav className="view-tabs" aria-label="工作台视图">
      {VIEW_ITEMS.map((item) => {
        const Icon = item.icon
        return (
          <button
            key={item.value}
            type="button"
            className="view-tab"
            aria-current={activeView === item.value ? 'page' : undefined}
            onClick={() => setView(item.value)}
          >
            <Icon size={15} aria-hidden="true" />
            <span>{item.label}</span>
          </button>
        )
      })}
    </nav>
  )
}

export interface HeaderProps {
  onNewProject: () => void
  onNewChapter: () => void
  onOpenAi: () => void
  onOpenExport: () => void
  onToggleLeft: () => void
  onToggleRight: () => void
  leftDrawer: boolean
  rightDrawer: boolean
  rightOpen: boolean
}

export function Header({
  onNewProject,
  onNewChapter,
  onOpenAi,
  onOpenExport,
  onToggleLeft,
  onToggleRight,
  leftDrawer,
  rightDrawer,
  rightOpen,
}: HeaderProps) {
  const { projects, activeProjectId, project, switchProject, view, setView } = useWorkspace()
  const canEdit = Boolean(project)
  const openLogs = () => view === 'steward'
    ? window.dispatchEvent(new CustomEvent('novel-bot-tool', { detail: { view: 'logs' } }))
    : setView('logs')

  return (
    <header className="app-header">
      <div className="header-main">
        {leftDrawer ? (
          <IconButton label="打开章节导航" onClick={onToggleLeft}>
            <Menu size={18} />
          </IconButton>
        ) : null}

        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <Feather size={17} />
          </span>
          <span className="brand-text">
            <span className="brand-name">小说工作台</span>
            <span className="brand-sub">{APP_VERSION_LABEL}</span>
          </span>
        </div>

        <div className="project-switch">
          <select
            className="select"
            aria-label="切换作品"
            title="切换作品"
            value={activeProjectId ?? ''}
            onChange={(event) => switchProject(event.target.value)}
            disabled={projects.length === 0}
          >
            {projects.length === 0 ? <option value="">暂无作品</option> : null}
            {projects.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title || '未命名作品'}
              </option>
            ))}
          </select>
          <IconButton label="新建作品" onClick={onNewProject}>
            <Plus size={17} />
          </IconButton>
        </div>

        <div className="header-center">
          <ViewTabs />
        </div>

        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onNewChapter}
            disabled={!canEdit}
            title={canEdit ? '新建章节' : '请先新建或选择一个作品'}
          >
            <Plus size={15} aria-hidden="true" />
            <span>新建章节</span>
          </button>
          <IconButton label="模型设置" onClick={onOpenAi} aria-current={view === 'models' ? 'page' : undefined}>
            <Settings2 size={17} />
          </IconButton>
          <IconButton label="运行日志" onClick={openLogs} aria-current={view === 'logs' ? 'page' : undefined}>
            <ScrollText size={17} />
          </IconButton>
          <IconButton label="导出作品与检查报告" onClick={onOpenExport}>
            <Download size={17} />
          </IconButton>
          {rightDrawer && view === 'write' ? (
            <IconButton label={rightOpen ? '收起右侧面板' : '展开右侧面板'} onClick={onToggleRight}>
              <PanelRight size={17} />
            </IconButton>
          ) : null}
        </div>
      </div>

      <div className="header-mobile-row">
        <ViewTabs />
        <div className="header-mobile-actions">
          <IconButton label="模型设置" onClick={onOpenAi} aria-current={view === 'models' ? 'page' : undefined}>
            <Settings2 size={17} />
          </IconButton>
          <IconButton label="运行日志" onClick={openLogs} aria-current={view === 'logs' ? 'page' : undefined}>
            <ScrollText size={17} />
          </IconButton>
          <IconButton label={canEdit ? '新建章节' : '新建章节（请先新建作品）'} onClick={onNewChapter} disabled={!canEdit}>
            <Plus size={17} />
          </IconButton>
          <IconButton label="导出" onClick={onOpenExport}>
            <Download size={17} />
          </IconButton>
          {rightDrawer && view === 'write' ? (
            <IconButton label={rightOpen ? '收起右侧面板' : '展开右侧面板'} onClick={onToggleRight}>
              <PanelRight size={17} />
            </IconButton>
          ) : null}
        </div>
      </div>
    </header>
  )
}

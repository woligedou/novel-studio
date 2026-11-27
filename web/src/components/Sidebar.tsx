import { AlertTriangle, BookOpen, FileText, Plus } from 'lucide-react'
import { useWorkspace } from '../workspace'
import { Badge, EmptyState, Spinner } from './ui'
import { countWords, formatTime } from '../lib/format'

export function Sidebar({
  onNewChapter,
  onNavigate,
}: {
  onNewChapter: () => void
  onNavigate?: () => void
}) {
  const { project, chapters, activeChapterId, openChapter, projectLoading } = useWorkspace()
  const committed = chapters.filter((item) => item.status === 'committed').length

  return (
    <aside className="pane pane-left" aria-label="作品与章节导航">
      <div className="sidebar-head">
        <div className="sidebar-title-row">
          <h2 className="sidebar-title" title={project?.title || '未选择作品'}>
            {project?.title || '未选择作品'}
          </h2>
          {project ? <Badge tone="primary">{project.genre || '未设题材'}</Badge> : null}
        </div>
        {project ? (
          <div className="sidebar-meta">
            <span>世界版本 r{project.world_revision}</span>
            <span aria-hidden="true">·</span>
            <span>{chapters.length} 章</span>
            <span aria-hidden="true">·</span>
            <span>更新 {formatTime(project.updated_at)}</span>
          </div>
        ) : (
          <div className="sidebar-meta">从样例项目开始，或新建一部作品。</div>
        )}
      </div>

      <div className="pane-scroll">
        <div className="sidebar-section-head">
          <h3 className="sidebar-section-title">章节</h3>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-icon-only"
            onClick={onNewChapter}
            disabled={!project}
            aria-label="新建章节"
            title={project ? '新建章节' : '请先选择作品'}
          >
            <Plus size={15} aria-hidden="true" />
          </button>
        </div>

        {projectLoading && chapters.length === 0 ? (
          <div style={{ padding: '10px 14px' }}>
            <Spinner label="载入章节…" />
          </div>
        ) : !project ? (
          <EmptyState compact icon={<BookOpen size={18} />} title="尚无作品">
            使用顶部的“新建作品”开始。
          </EmptyState>
        ) : chapters.length === 0 ? (
          <EmptyState compact icon={<FileText size={18} />} title="还没有章节">
            <button type="button" className="btn btn-secondary btn-sm" onClick={onNewChapter}>
              <Plus size={14} aria-hidden="true" />
              新建第一章
            </button>
          </EmptyState>
        ) : (
          <ul className="chapter-list" aria-label="章节列表">
            {chapters.map((item) => {
              const active = item.id === activeChapterId
              const dot = item.status === 'committed' ? 'is-committed' : item.needs_review ? 'is-review' : 'is-draft'
              return (
                <li key={item.id}>
                  <button
                    type="button"
                    className={`chapter-item ${active ? 'is-active' : ''}`}
                    aria-current={active ? 'page' : undefined}
                    aria-label={`第${item.number}章 ${item.title || '未命名章节'}，${item.status === 'committed' ? '已签收' : '草稿'}`}
                    onClick={() => {
                      openChapter(item.id)
                      onNavigate?.()
                    }}
                  >
                    <span className="chapter-num" aria-hidden="true">
                      {String(item.number).padStart(2, '0')}
                    </span>
                    <span className="chapter-item-main">
                      <span className="chapter-item-title">{item.title || '未命名章节'}</span>
                      <span className="chapter-item-sub">
                        <span className={`status-dot ${dot}`} aria-hidden="true" />
                        <span>
                          {item.status === 'committed'
                            ? `已签收 r${item.committed_revision ?? '—'}`
                            : `草稿 r${item.revision}`}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span>{countWords(item.content)} 字</span>
                        {item.needs_review ? (
                          <span className="needs-review" title="上游改动后需要重新检查">
                            <AlertTriangle size={11} aria-hidden="true" />
                            需复查
                          </span>
                        ) : null}
                      </span>
                    </span>
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      <div className="sidebar-foot">
        <BookOpen size={13} aria-hidden="true" />
        <span>
          共 {chapters.length} 章 · {committed} 章已签收
        </span>
      </div>
    </aside>
  )
}

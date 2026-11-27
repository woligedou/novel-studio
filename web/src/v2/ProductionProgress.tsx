import { useEffect, useRef, useState } from 'react'
import { ArrowRight, ArrowUpRight, CheckSquare, ChevronRight, CircleAlert, FileText, Loader2, RefreshCw, Square } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, IconButton, Spinner } from '../components/ui'
import { useWorkspace } from '../workspace'
import {
  loadProductionProgress,
  PROGRESS_STATUS_LABELS,
  type ProductionProgressState,
  type ProgressGroup,
  type ProgressStatus,
  type ProgressStep,
  type ProgressTarget,
} from './productionProgressApi'
import './productionProgress.css'

const SCOPE_LABELS = { book: '全书', arc: '纲', section: '节', chapter: '章' } as const
const STATUS_ICONS = {
  missing: Square,
  generated: FileText,
  complete: CheckSquare,
  stale: RefreshCw,
  running: Loader2,
  blocked: CircleAlert,
}

function StepStatus({ status }: { status: ProgressStatus }) {
  const Icon = STATUS_ICONS[status]
  return <span className={`production-status is-${status}`}>
    <Icon size={17} aria-hidden="true" />
    <span>{PROGRESS_STATUS_LABELS[status]}</span>
  </span>
}

function ProgressRow({ step, isNext, onOpen }: {
  step: ProgressStep
  isNext: boolean
  onOpen: (target: ProgressTarget) => void
}) {
  const action = ['complete', 'generated', 'stale', 'running'].includes(step.status) ? '查看' : '前往'
  return <li
    className={`production-step${isNext ? ' is-next' : ''}`}
    data-progress-step={step.id}
    data-status={step.status}
  >
    <StepStatus status={step.status} />
    <div className="production-step-copy">
      <div className="production-step-label">
        <strong>{step.label}</strong>
        {step.optional ? <span className="production-optional">选做</span> : null}
        {isNext ? <span className="production-next-tag">下一步</span> : null}
      </div>
      {step.detail ? <p>{step.detail}</p> : null}
    </div>
    <Button
      variant="ghost"
      size="sm"
      icon={<ArrowUpRight size={15} />}
      aria-label={`${action}${step.label}`}
      onClick={() => onOpen(step.target)}
    >{action}</Button>
  </li>
}

function ancestry(group: ProgressGroup, groups: Map<string, ProgressGroup>): string {
  const titles: string[] = []
  const seen = new Set([group.id])
  let parentId = group.parent_id
  while (parentId && !seen.has(parentId)) {
    seen.add(parentId)
    const parent = groups.get(parentId)
    if (!parent) break
    titles.unshift(parent.title)
    parentId = parent.parent_id
  }
  return titles.join(' / ')
}

export function ProductionProgress({ onOpen }: { onOpen: (target: ProgressTarget) => void }) {
  const { activeProjectId, activeChapterId, project, projectLoading } = useWorkspace()
  const pid = !projectLoading && project?.id === activeProjectId ? activeProjectId : null
  const [state, setState] = useState<ProductionProgressState | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const generation = useRef(0)

  useEffect(() => {
    setExpanded({})
  }, [pid])

  useEffect(() => {
    const epoch = ++generation.current
    // 切作品立即作废旧请求；失败时不保留旧的完成勾和下一步。
    setState(null)
    setError('')
    setLoading(Boolean(pid))
    if (!pid) return
    const controller = new AbortController()
    let pending = false
    const load = async () => {
      if (pending) return
      pending = true
      setLoading(true)
      try {
        const result = await loadProductionProgress(pid, controller.signal)
        if (generation.current !== epoch) return
        setState(result)
        setError('')
      } catch (err) {
        if (generation.current !== epoch) return
        setState(null)
        setError(errorMessage(err))
      } finally {
        pending = false
        if (generation.current === epoch) setLoading(false)
      }
    }
    const visibleRefresh = () => {
      if (document.visibilityState === 'visible') void load()
    }
    void load()
    const interval = window.setInterval(visibleRefresh, 15000)
    window.addEventListener('focus', visibleRefresh)
    document.addEventListener('visibilitychange', visibleRefresh)
    return () => {
      generation.current++
      controller.abort()
      window.clearInterval(interval)
      window.removeEventListener('focus', visibleRefresh)
      document.removeEventListener('visibilitychange', visibleRefresh)
    }
  }, [pid, refreshKey])

  const current = state?.project_id === pid ? state : null
  const groups = new Map(current?.groups.map((group) => [group.id, group]) || [])
  const next = current?.next_step
  const refresh = () => setRefreshKey((value) => value + 1)

  return <main className="v2-page production-progress" aria-label="制作进度">
    <div className="v2-page-head">
      <div>
        <h1>制作进度</h1>
        <p>{projectLoading ? '正在切换作品…' : project?.title || '当前作品'}</p>
      </div>
      <IconButton label="刷新制作进度" disabled={!pid || loading} onClick={refresh}>
        <RefreshCw size={17} />
      </IconButton>
    </div>

    {projectLoading || (loading && !current) ? <div className="production-loading">
      <Spinner label="正在读取制作进度" />
    </div> : !project ? <p className="v2-muted">请先新建或选择作品。</p> : null}

    {error && pid ? <Callout
      tone="error"
      title="读取进度失败"
      action={<Button onClick={refresh}>重试</Button>}
    >{error}</Callout> : null}

    {current ? <>
      <section className="production-overview" aria-label="当前清单进度" aria-busy={loading}>
        <div className="production-total">
          <span>当前清单</span>
          <strong>{current.summary.complete}<small> / {current.summary.total}</small></strong>
          <span>项已完成</span>
        </div>
        <div className="production-counts">
          <span><FileText size={15} aria-hidden="true" />待确认 <strong>{current.summary.generated}</strong></span>
          <span><RefreshCw size={15} aria-hidden="true" />待更新 <strong>{current.summary.stale}</strong></span>
          {loading ? <span className="production-refreshing" role="status">正在更新…</span> : null}
        </div>
      </section>

      <section className="production-next" aria-label="下一步">
        <div>
          <span className="production-eyebrow">下一步</span>
          <h2>{next?.label || (current.summary.total > 0 && current.summary.complete === current.summary.total
            ? '当前清单已完成' : '暂无可推进步骤')}</h2>
          {next?.reason ? <p>{next.reason}</p> : null}
        </div>
        {next ? <Button
          variant="primary"
          icon={<ArrowRight size={16} />}
          onClick={() => onOpen(next.target)}
        >前往处理</Button> : null}
      </section>

      <div className="production-groups" aria-label="制作步骤">
        {current.groups.map((group) => {
          const completed = group.steps.filter((step) => step.status === 'complete').length
          const containsNext = group.steps.some((step) => step.id === next?.step_id)
          const open = expanded[group.id] ?? (group.scope !== 'chapter'
            || group.chapter_id === activeChapterId || containsNext)
          const path = ancestry(group, groups)
          return <details
            key={group.id}
            className={`production-group scope-${group.scope}`}
            data-progress-group={group.id}
            open={open}
            onToggle={(event) => {
              const value = event.currentTarget.open
              setExpanded((previous) => previous[group.id] === value ? previous : { ...previous, [group.id]: value })
            }}
          >
            <summary className="production-group-heading">
              <ChevronRight className="production-chevron" size={17} aria-hidden="true" />
              <span className="production-scope">{SCOPE_LABELS[group.scope]}</span>
              <span className="production-group-copy">
                {path ? <span className="production-path">{path}</span> : null}
                <strong>{group.title}</strong>
                {group.detail ? <span className="production-group-detail">{group.detail}</span> : null}
              </span>
              {group.steps.length ? <span className="production-group-count">{completed} / {group.steps.length}</span> : null}
            </summary>
            {group.steps.length ? <ol className="production-steps">
              {group.steps.map((step) => <ProgressRow
                key={step.id}
                step={step}
                isNext={step.id === next?.step_id}
                onOpen={onOpen}
              />)}
            </ol> : <p className="production-group-empty">尚无已展开步骤。</p>}
          </details>
        })}
      </div>
    </> : null}
  </main>
}

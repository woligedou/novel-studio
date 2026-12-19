import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { api, ApiError, errorCode, errorMessage } from './api'
import { verdictMeta } from './lib/format'
import { v2 } from './v2/api'
import { pointTo } from './v2/changeMemory'
import type { ProgressTarget } from './v2/productionProgressApi'
import type {
  AISettings,
  Bootstrap,
  Chapter,
  ChapterDraft,
  Check,
  CommitResult,
  MemoryData,
  Project,
  ProjectDraft,
  ToastMessage,
} from './types'

export type ViewKind = 'write' | 'plan' | 'memory' | 'canvas' | 'models' | 'logs' | 'steward' | 'bookshelf' | 'creation' | 'progress'
export type SaveState = 'idle' | 'saving' | 'saved' | 'error'
export type LoadState = 'loading' | 'ready' | 'error'

export interface PendingGuard {
  description: string
  run: () => void | Promise<void>
  /** 用户选择「取消」时用于释放被守卫挂起的异步操作。 */
  cancel?: () => void
}

export function draftOf(chapter: Chapter): ChapterDraft {
  return {
    title: chapter.title,
    plan: chapter.plan,
    content: chapter.content,
    annotations: chapter.annotations,
  }
}

export function projectDraftOf(project: Project): ProjectDraft {
  return {
    title: project.title,
    genre: project.genre,
    premise: project.premise,
    world: project.world,
    outline: project.outline,
    characters: project.characters.map((item) => ({ ...item })),
  }
}

export function newIdempotencyKey(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    /* fall through */
  }
  return `idem-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

interface WorkspaceValue {
  botWorkbenchScoped?: boolean
  bootState: LoadState
  bootError: string
  projects: Project[]
  activeProjectId: string | null
  project: Project | null
  projectLoading: boolean
  loadError: string
  chapters: Chapter[]
  activeChapterId: string | null
  chapter: Chapter | null
  check: Check | null
  checkError: string
  checkRunning: boolean
  draft: ChapterDraft | null
  baseRevision: number
  dirty: boolean
  saveState: SaveState
  saveError: string
  savedAt: string | null
  ai: AISettings | null
  view: ViewKind
  toasts: ToastMessage[]
  pendingGuard: PendingGuard | null
  memory: MemoryData | null
  memoryState: LoadState
  memoryError: string
  memoryHolder: string
  memoryChapter: number | null
  planDraft: ProjectDraft | null
  planDirty: boolean
  planSaving: boolean
  planSaveError: string

  retryBoot: () => Promise<void>
  setView: (view: ViewKind) => void
  progressTarget: { projectId: string; target: ProgressTarget } | null
  openProgressTarget: (target: ProgressTarget) => void
  switchProject: (pid: string, options?: { navigationChecked?: boolean }) => void
  openChapter: (cid: string) => void
  refreshProject: () => Promise<void>
  updateDraft: (patch: Partial<ChapterDraft>, sourceArtifactId?: string) => void
  saveChapter: () => Promise<boolean>
  runCheck: () => Promise<void>
  reloadChapter: () => Promise<void>
  commitChapter: (input: {
    checkId: string
    acknowledgeInsufficient: boolean
    acknowledgementReason: string
    idempotencyKey?: string
  }) => Promise<CommitResult>
  createProject: (input: { title: string; genre?: string; premise?: string }) => Promise<boolean>
  createChapter: (input: { title?: string; plan?: string }, options?: { stayInView?: boolean }) => Promise<boolean>
  removeProject: (id: string, title: string) => Promise<boolean>
  restoreProject: (id: string) => Promise<void>
  updatePlanDraft: (patch: Partial<ProjectDraft>) => void
  savePlan: () => Promise<boolean>
  resetPlanDraft: () => void
  setMemoryHolder: (holder: string) => void
  setMemoryChapter: (chapter: number | null) => void
  refreshMemory: () => Promise<void>
  notify: (tone: ToastMessage['tone'], text: string) => void
  dismissToast: (id: number) => void
  confirmGuardSave: () => Promise<void>
  confirmGuardDiscard: () => Promise<void>
  cancelGuard: () => void
  lastCommit: (CommitResult & { chapterNumber: number }) | null
  clearLastCommit: () => void
}

const WorkspaceContext = createContext<WorkspaceValue | null>(null)

export function useWorkspace(): WorkspaceValue {
  const value = useContext(WorkspaceContext)
  if (!value) throw new Error('useWorkspace 必须在 WorkspaceProvider 内使用')
  return value
}

// Bot 内的专业面板复用原组件与数据，只在本地切换工作面板，不离开 Bot。
export function WorkspaceViewScope({ children, onNavigate }: { children: ReactNode; onNavigate: (view: ViewKind) => void }) {
  const value = useWorkspace()
  const projectChange = () => window.dispatchEvent(new CustomEvent('novel-v2-navigation', { cancelable: true, detail: { scope: 'bot-project-change' } }))
  return <WorkspaceContext.Provider value={{
    ...value, setView: onNavigate, botWorkbenchScoped: true,
    createChapter: (input) => value.createChapter(input, { stayInView: true }),
    // 面板里可能再开确认窗；只在最外层拦截一次，避免同一动作弹两次确认。
    createProject: value.botWorkbenchScoped ? value.createProject : (input) => projectChange() ? value.createProject(input) : Promise.resolve(false),
    switchProject: value.botWorkbenchScoped ? value.switchProject : (pid) => { if (pid !== value.activeProjectId && projectChange()) value.switchProject(pid, { navigationChecked: true }) },
    removeProject: value.botWorkbenchScoped ? value.removeProject : (id, title) => (id !== value.activeProjectId || projectChange()) ? value.removeProject(id, title) : Promise.resolve(false),
  }}>{children}</WorkspaceContext.Provider>
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [bootState, setBootState] = useState<LoadState>('loading')
  const [bootError, setBootError] = useState('')
  const [projects, setProjects] = useState<Project[]>([])
  const [activeProjectId, setActiveProjectId] = useState<string | null>(null)
  const activeProjectRef = useRef<string | null>(null)
  const [project, setProject] = useState<Project | null>(null)
  const [projectLoading, setProjectLoading] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [chapters, setChapters] = useState<Chapter[]>([])
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null)
  const [chapter, setChapter] = useState<Chapter | null>(null)
  const [check, setCheck] = useState<Check | null>(null)
  const [checkError, setCheckError] = useState('')
  const [checkRunning, setCheckRunning] = useState(false)
  const [draft, setDraft] = useState<ChapterDraft | null>(null)
  const [baseRevision, setBaseRevision] = useState(0)
  const [dirty, setDirty] = useState(false)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [saveError, setSaveError] = useState('')
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const [ai, setAi] = useState<AISettings | null>(null)
  const [view, setView] = useState<ViewKind>(() => {
    const initial = new URLSearchParams(window.location.search).get('view')
    // 显式旧链接继续兼容；无入口参数时先进入 Bot。
    return ['write', 'plan', 'memory', 'canvas', 'models', 'logs', 'steward', 'bookshelf', 'creation', 'progress'].includes(initial || '') ? initial as ViewKind : 'steward'
  })
  const [progressTarget, setProgressTarget] = useState<WorkspaceValue['progressTarget']>(null)
  const progressNavigation = useRef(0)
  const [toasts, setToasts] = useState<ToastMessage[]>([])
  const [pendingGuard, setPendingGuard] = useState<PendingGuard | null>(null)
  const [memory, setMemory] = useState<MemoryData | null>(null)
  const [memoryState, setMemoryState] = useState<LoadState>('loading')
  const [memoryError, setMemoryError] = useState('')
  const [memoryHolder, setMemoryHolder] = useState<string>('god')
  const [memoryChapter, setMemoryChapter] = useState<number | null>(null)
  const [planDraft, setPlanDraft] = useState<ProjectDraft | null>(null)
  const [planDirty, setPlanDirty] = useState(false)
  const [planSaving, setPlanSaving] = useState(false)
  const [planSaveError, setPlanSaveError] = useState('')
  const [lastCommit, setLastCommit] = useState<(CommitResult & { chapterNumber: number }) | null>(null)
  const toastSeq = useRef(0)
  const savingRef = useRef(false)
  const dirtyRef = useRef(false)
  const chapterRef = useRef<Chapter | null>(null)
  const draftRef = useRef<ChapterDraft | null>(null)
  const draftArtifactRef = useRef<{ chapterId: string; id: string; content: string } | null>(null)
  const planDirtyRef = useRef(false)
  const planDraftRef = useRef<ProjectDraft | null>(null)
  const planSavingRef = useRef(false)

  const notify = useCallback((tone: ToastMessage['tone'], text: string) => {
    const id = ++toastSeq.current
    setToasts((prev) => [...prev.slice(-3), { id, tone, text }])
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((toast) => toast.id !== id))
    }, 6500)
  }, [])

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((toast) => toast.id !== id))
  }, [])

  useEffect(() => {
    dirtyRef.current = dirty
  }, [dirty])
  useEffect(() => {
    chapterRef.current = chapter
  }, [chapter])
  useEffect(() => {
    draftRef.current = draft
  }, [draft])
  useEffect(() => {
    planDirtyRef.current = planDirty
  }, [planDirty])
  useEffect(() => {
    planDraftRef.current = planDraft
  }, [planDraft])

  useEffect(() => {
    const handler = (event: BeforeUnloadEvent) => {
      if (!dirtyRef.current && !planDirtyRef.current) return
      event.preventDefault()
      event.returnValue = planDirtyRef.current
        ? '当前章节或作品规划有未保存的修改，确定离开吗？'
        : '当前章节有未保存的修改，确定离开吗？'
    }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [])

  const fetchChapter = useCallback(
    async (pid: string, cid: string, isCurrent: () => boolean = () => true) => {
      const envelope = await api.getChapter(pid, cid)
      if (!isCurrent()) return envelope.chapter
      setActiveChapterId(envelope.chapter.id)
      setChapter(envelope.chapter)
      setCheck(envelope.check)
      setCheckError('')
      setDraft(draftOf(envelope.chapter))
      draftArtifactRef.current = null
      setBaseRevision(envelope.chapter.revision)
      setDirty(false)
      setSaveState('idle')
      setSaveError('')
      setSavedAt(null)
      setLastCommit(null)
      return envelope.chapter
    },
    [],
  )

  const memorySeqRef = useRef(0)
  const loadProject = useCallback(
    async (pid: string, preferredCid?: string) => {
      // 切换作品立即作废旧记忆请求，不能让旧响应在新作品载入后回填。
      memorySeqRef.current++
      progressNavigation.current++
      setProgressTarget(null)
      setProjectLoading(true)
      setLoadError('')
      setActiveProjectId(pid)
      activeProjectRef.current = pid
      try {
        const detail = await api.getProject(pid)
        setProject(detail.project)
        setProjects((prev) => {
          const exists = prev.some((item) => item.id === detail.project.id)
          return exists
            ? prev.map((item) => (item.id === detail.project.id ? detail.project : item))
            : [...prev, detail.project]
        })
        setChapters(detail.chapters)
        setPlanDraft(projectDraftOf(detail.project))
        setPlanDirty(false)
        setPlanSaveError('')
        setMemoryHolder('god')
        setMemoryChapter(null)
        setMemory(null)
        const pick =
          preferredCid ??
          detail.chapters.find((item) => item.status === 'committed')?.id ??
          detail.chapters[0]?.id ??
          null
        if (pick) {
          await fetchChapter(pid, pick)
        } else {
          setActiveChapterId(null)
          setChapter(null)
          setCheck(null)
          setDraft(null)
          setBaseRevision(0)
          setDirty(false)
          setSaveState('idle')
          setSavedAt(null)
        }
      } catch (error) {
        setLoadError(errorMessage(error))
        setProject(null)
        setChapters([])
        setChapter(null)
        setDraft(null)
        setPlanDraft(null)
        setPlanDirty(false)
      } finally {
        setProjectLoading(false)
      }
    },
    [fetchChapter],
  )

  const boot = useCallback(async () => {
    setBootState('loading')
    setBootError('')
    try {
      const data: Bootstrap = await api.bootstrap()
      setProjects(data.projects)
      setAi(data.ai)
      const pid = data.active_project_id ?? data.projects[0]?.id ?? null
      if (pid) {
        await loadProject(pid)
      } else {
        setProject(null)
        setChapters([])
        setChapter(null)
        setDraft(null)
        setPlanDraft(null)
        setPlanDirty(false)
        setActiveProjectId(null)
      }
      setBootState('ready')
    } catch (error) {
      setBootState('error')
      setBootError(errorMessage(error))
    }
  }, [loadProject])

  useEffect(() => {
    void boot()
  }, [boot])

  const notifyActionError = useCallback(
    (label: string, error: unknown) => {
      if (error instanceof ApiError && error.code === 'STALE_REVISION') {
        notify('warn', `${label}失败：草稿已在别处更新（STALE_REVISION），请重新载入后再试。`)
        return
      }
      if (error instanceof ApiError && error.status === 0) {
        notify('error', `${label}失败：${error.message}`)
        return
      }
      notify('error', `${label}失败：${errorMessage(error)}`)
    },
    [notify],
  )

  const updateDraft = useCallback((patch: Partial<ChapterDraft>, sourceArtifactId?: string) => {
    // 画布采用仍是未保存草稿；只保留确切来源，不按同文搜索其他稿件来补认证。
    if (sourceArtifactId && typeof patch.content === 'string' && chapterRef.current) {
      draftArtifactRef.current = { chapterId: chapterRef.current.id, id: sourceArtifactId, content: patch.content }
    } else if (typeof patch.content === 'string' && patch.content !== draftArtifactRef.current?.content) {
      draftArtifactRef.current = null
    }
    setDraft((prev) => (prev ? { ...prev, ...patch } : prev))
    setDirty(true)
    setSaveState('idle')
    setSaveError('')
  }, [])

  const saveChapter = useCallback(async (): Promise<boolean> => {
    const activeProject = project
    const currentChapter = chapterRef.current
    const currentDraft = draftRef.current
    if (!activeProject || !currentChapter || !currentDraft) return false
    if (savingRef.current) return false
    savingRef.current = true
    setSaveState('saving')
    setSaveError('')
    try {
      const source = draftArtifactRef.current
      const saved = await api.saveChapter(activeProject.id, currentChapter.id, {
        expected_revision: baseRevision,
        title: currentDraft.title,
        plan: currentDraft.plan,
        content: currentDraft.content,
        annotations: currentDraft.annotations,
        ...(source?.chapterId === currentChapter.id && source.content === currentDraft.content
          ? { source_artifact_id: source.id } : {}),
      })
      setChapter(saved)
      setActiveChapterId(saved.id)
      setBaseRevision(saved.revision)
      setDraft(draftOf(saved))
      draftArtifactRef.current = null
      setDirty(false)
      setSaveState('saved')
      setSavedAt(new Date().toISOString())
      setChapters((prev) => prev.map((item) => (item.id === saved.id ? saved : item)))
      return true
    } catch (error) {
      setSaveState('error')
      setSaveError(errorMessage(error))
      if (error instanceof ApiError && error.code === 'STALE_REVISION') {
        setSaveError(
          '保存被拒绝：服务器上的草稿版本已更新（STALE_REVISION）。你的修改仍保留在编辑器中，可载入服务器版本对比或重试。',
        )
      }
      return false
    } finally {
      savingRef.current = false
    }
  }, [baseRevision, project])

  const updatePlanDraft = useCallback((patch: Partial<ProjectDraft>) => {
    setPlanDraft((prev) => (prev ? { ...prev, ...patch } : prev))
    setPlanDirty(true)
    setPlanSaveError('')
  }, [])

  const resetPlanDraft = useCallback(() => {
    if (!project) {
      setPlanDraft(null)
      setPlanDirty(false)
      return
    }
    setPlanDraft(projectDraftOf(project))
    setPlanDirty(false)
    setPlanSaveError('')
  }, [project])

  const savePlan = useCallback(async (): Promise<boolean> => {
    const activeProject = project
    const current = planDraftRef.current
    if (!activeProject || !current || planSavingRef.current) return false
    planSavingRef.current = true
    setPlanSaving(true)
    setPlanSaveError('')
    try {
      const updated = await api.updateProject(activeProject.id, current)
      setProject({ ...updated, plot_enabled: project.plot_enabled })
      setProjects((prev) => prev.map((item) => (item.id === updated.id ? updated : item)))
      setPlanDraft(projectDraftOf(updated))
      setPlanDirty(false)
      notify('success', '作品规划与角色设定已保存。')
      return true
    } catch (error) {
      setPlanSaveError(errorMessage(error))
      notifyActionError('保存规划', error)
      return false
    } finally {
      planSavingRef.current = false
      setPlanSaving(false)
    }
  }, [notify, notifyActionError, project])

  const reloadChapter = useCallback(async () => {
    if (!project || !activeChapterId) return
    try {
      await fetchChapter(project.id, activeChapterId)
      const detail = await api.getProject(project.id)
      if (activeProjectRef.current !== project.id) return
      setChapters(detail.chapters)
      setProject(detail.project)
      notify('info', '已载入服务器上的最新草稿。')
    } catch (error) {
      notifyActionError('载入最新草稿', error)
    }
  }, [activeChapterId, fetchChapter, notify, notifyActionError, project])

  const guard = useCallback((description: string, run: () => void | Promise<void>) => {
    if (dirtyRef.current || planDirtyRef.current) {
      setPendingGuard({ description, run })
      return false
    }
    void run()
    return true
  }, [])

  /**
   * 与 guard 相同的未保存拦截，但返回被挂起的操作结果：
   * 用户在守卫对话框里选择保存/放弃后才会真正执行；取消时返回 null。
   * 用于「新建作品/章节」这类必须等用户决定后才能完成的动作。
   */
  const guardAsync = useCallback(
    <T,>(description: string, run: () => Promise<T>): Promise<T | null> => {
      if (!dirtyRef.current && !planDirtyRef.current) return run()
      return new Promise<T | null>((resolve, reject) => {
        setPendingGuard({
          description,
          run: async () => {
            try {
              resolve(await run())
            } catch (error) {
              reject(error)
            }
          },
          cancel: () => resolve(null),
        })
      })
    },
    [],
  )

  const switchProject = useCallback(
    (pid: string, options?: { navigationChecked?: boolean }) => {
      if (pid === activeProjectId) return
      if (!options?.navigationChecked && !window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) return
      guard(`切换到作品「${projects.find((item) => item.id === pid)?.title ?? pid}」`, async () => {
        await loadProject(pid)
      })
    },
    [activeProjectId, guard, loadProject, projects],
  )

  const openChapter = useCallback(
    (cid: string) => {
      if (!project || cid === activeChapterId) return
      if (!window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) return
      progressNavigation.current++
      const entry = chapters.find((item) => item.id === cid)
      guard(`切换到第${entry?.number ?? ''}章「${entry?.title || '未命名章节'}」`, async () => {
        try {
          await fetchChapter(project.id, cid)
        } catch (error) {
          notifyActionError('打开章节', error)
        }
      })
    },
    [activeChapterId, chapters, fetchChapter, guard, notifyActionError, project],
  )

  const refreshProject = useCallback(async () => {
    if (!project) return
    try {
      const detail = await api.getProject(project.id)
      if (activeProjectRef.current !== project.id) return
      setProject(detail.project)
      setChapters(detail.chapters)
      if (!planDirtyRef.current) setPlanDraft(projectDraftOf(detail.project))
      const current = chapterRef.current
      const latest = current ? detail.chapters.find((item) => item.id === current.id) : null
      if (latest) {
        setChapter(latest)
        if (!dirtyRef.current) { setDraft(draftOf(latest)); setBaseRevision(latest.revision) }
      }
    } catch (error) {
      notifyActionError('刷新作品', error)
    }
  }, [notifyActionError, project])

  const setViewSafely = useCallback((next: ViewKind) => {
    if (!window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) return
    progressNavigation.current++
    setProgressTarget(null)
    setView(next)
  }, [])

  const openProgressTarget = useCallback((target: ProgressTarget) => {
    const pid = activeProjectRef.current
    if (!pid || !window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) return
    const navigation = ++progressNavigation.current
    const isCurrent = () => activeProjectRef.current === pid && progressNavigation.current === navigation
    // 切章成功后才进入目标页面，避免用上一章内容打开新章的稿位。
    void guardAsync('打开制作进度中的资料', async () => {
      try {
        if (!isCurrent()) return false
        if (target.chapter_id && target.chapter_id !== chapterRef.current?.id) {
          await fetchChapter(pid, target.chapter_id, isCurrent)
          if (!isCurrent()) return false
        }
        if (target.view === 'memory') {
          setMemoryHolder('god')
          setMemoryChapter(null)
          if (target.chapter_id) pointTo(pid, target.chapter_id)
        }
        setProgressTarget({ projectId: pid, target })
        setView(target.view)
        return true
      } catch (error) {
        if (isCurrent()) notifyActionError('打开进度资料', error)
        return false
      }
    })
  }, [fetchChapter, guardAsync, notifyActionError])

  const runCheck = useCallback(async () => {
    if (!project || !chapter) return
    if (dirty) {
      notify('warn', '请先保存当前草稿，再对已保存版本运行检查。')
      return
    }
    setCheckRunning(true)
    setCheckError('')
    try {
      const result = await api.checkChapter(project.id, chapter.id, chapter.revision)
      setCheck(result)
      notify('info', `检查完成：${verdictMeta(result.verdict).label}（基于 r${result.revision}）`)
    } catch (error) {
      setCheckError(errorMessage(error))
      notifyActionError('检查', error)
    } finally {
      setCheckRunning(false)
    }
  }, [chapter, dirty, notify, notifyActionError, project])

  const commitChapter = useCallback<WorkspaceValue['commitChapter']>(
    async (input) => {
      if (!project || !chapter) throw new Error('没有可签收的章节')
      const payload = {
        expected_revision: chapter.revision,
        check_id: input.checkId,
        idempotency_key: input.idempotencyKey ?? newIdempotencyKey(),
        acknowledge_insufficient: input.acknowledgeInsufficient,
        acknowledgement_reason: input.acknowledgementReason,
      }
      const result = await api.commitChapter(project.id, chapter.id, payload)
      setChapter(result.chapter)
      setActiveChapterId(result.chapter.id)
      setDraft(draftOf(result.chapter))
      setBaseRevision(result.chapter.revision)
      setDirty(false)
      setSaveState('saved')
      setSavedAt(new Date().toISOString())
      setLastCommit({ ...result, chapterNumber: result.chapter.number })
      setCheck(null)
      try {
        const detail = await api.getProject(project.id)
        setProject(detail.project)
        setChapters(detail.chapters)
        const envelope = await api.getChapter(project.id, result.chapter.id)
        setCheck(envelope.check)
        setChapter(envelope.chapter)
        setDraft(draftOf(envelope.chapter))
        setBaseRevision(envelope.chapter.revision)
      } catch {
        /* 签收已成功，刷新失败不改变结果 */
      }
      return result
    },
    [chapter, project],
  )

  const createProject = useCallback(
    async (input: { title: string; genre?: string; premise?: string }) => {
      const created = await guardAsync(`新建作品「${input.title}」`, async () => {
        const project = await api.createProject(input)
        setProjects((prev) => [...prev, project])
        setActiveProjectId(project.id)
        await loadProject(project.id)
        return project
      })
      return created !== null
    },
    [guardAsync, loadProject],
  )

  const createChapter = useCallback(
    async (input: { title?: string; plan?: string }, options?: { stayInView?: boolean }) => {
      if (!project) return false
      const created = await guardAsync(
        `新建章节「${input.title || '未命名章节'}」`,
        async () => {
          progressNavigation.current++
          const chapter = await api.createChapter(project.id, input)
          setChapters((prev) => [...prev, chapter].sort((a, b) => a.number - b.number))
          await fetchChapter(project.id, chapter.id)
          if (!options?.stayInView) setView('write')
          return chapter
        },
      )
      return created !== null
    },
    [fetchChapter, guardAsync, project],
  )

  const removeProject = useCallback(async (id: string, title: string) => {
    const result = await guardAsync(`将作品「${title}」移入回收站`, async () => {
      await v2.deleteProject(id, title)
      const data = await api.bootstrap()
      setProjects(data.projects)
      if (id === activeProjectId) {
        const next = data.projects[0]?.id
        if (next) await loadProject(next)
        else {
          setActiveProjectId(null); setProject(null); setChapters([]); setChapter(null)
          setActiveChapterId(null); setDraft(null); setPlanDraft(null); setDirty(false); setPlanDirty(false)
          setCheck(null); setMemory(null); setLastCommit(null)
        }
      }
      notify('success', '作品已移入回收站，正文、版本和记忆快照保留。')
      return true
    })
    return result === true
  }, [activeProjectId, guardAsync, loadProject, notify])

  const restoreProject = useCallback(async (id: string) => {
    await v2.restoreProject(id)
    const data = await api.bootstrap()
    setProjects(data.projects)
    if (!activeProjectId) await loadProject(id)
    notify('success', '作品已恢复到书架。')
  }, [activeProjectId, loadProject, notify])

  const refreshMemory = useCallback(async () => {
    if (!project) return
    const seq = ++memorySeqRef.current
    setMemoryState('loading')
    setMemoryError('')
    try {
      const data = await api.getMemory(project.id, {
        chapter: memoryChapter,
        holder: memoryHolder,
      })
      if (seq !== memorySeqRef.current) return
      setMemory(data)
      setMemoryState('ready')
    } catch (error) {
      if (seq !== memorySeqRef.current) return
      setMemory(null)
      setMemoryError(errorMessage(error))
      setMemoryState('error')
    }
  }, [memoryChapter, memoryHolder, project])

  const setMemoryHolderSafe = useCallback((holder: string) => {
    setMemoryHolder(holder)
    setMemoryChapter(null)
  }, [])

  const confirmGuardSave = useCallback(async () => {
    const guardAction = pendingGuard
    if (!guardAction) return
    let ok = true
    if (dirtyRef.current) ok = await saveChapter()
    if (ok && planDirtyRef.current) ok = await savePlan()
    if (!ok) {
      notify('warn', '保存未成功，已取消切换。请处理错误后重试。')
      return
    }
    setPendingGuard(null)
    await guardAction.run()
  }, [notify, pendingGuard, saveChapter, savePlan])

  const confirmGuardDiscard = useCallback(async () => {
    const guardAction = pendingGuard
    if (!guardAction) return
    setPendingGuard(null)
    // 进度入口可能仍打开当前章；放弃时必须恢复正文，不能只清除 dirty。
    const saved = chapterRef.current
    setDraft(saved ? draftOf(saved) : null)
    draftArtifactRef.current = null
    if (saved) setBaseRevision(saved.revision)
    setDirty(false)
    setSaveState('idle')
    setSaveError('')
    resetPlanDraft()
    await guardAction.run()
  }, [pendingGuard, resetPlanDraft])

  const cancelGuard = useCallback(() => {
    pendingGuard?.cancel?.()
    setPendingGuard(null)
  }, [pendingGuard])

  const clearLastCommit = useCallback(() => setLastCommit(null), [])

  const retryBoot = useCallback(async () => {
    await boot()
  }, [boot])

  const value = useMemo<WorkspaceValue>(
    () => ({
      bootState,
      bootError,
      projects,
      activeProjectId,
      project,
      projectLoading,
      loadError,
      chapters,
      activeChapterId,
      chapter,
      check,
      checkError,
      checkRunning,
      draft,
      baseRevision,
      dirty,
      saveState,
      saveError,
      savedAt,
      ai,
      view,
      toasts,
      pendingGuard,
      memory,
      memoryState,
      memoryError,
      memoryHolder,
      memoryChapter,
      planDraft,
      planDirty,
      planSaving,
      planSaveError,
      updatePlanDraft,
      savePlan,
      resetPlanDraft,
      retryBoot,
      setView: setViewSafely,
      progressTarget,
      openProgressTarget,
      switchProject,
      openChapter,
      refreshProject,
      updateDraft,
      saveChapter,
      runCheck,
      reloadChapter,
      commitChapter,
      createProject,
      createChapter,
      removeProject,
      restoreProject,
      setMemoryHolder: setMemoryHolderSafe,
      setMemoryChapter,
      refreshMemory,
      notify,
      dismissToast,
      confirmGuardSave,
      confirmGuardDiscard,
      cancelGuard,
      lastCommit,
      clearLastCommit,
    }),
    [
      activeChapterId,
      activeProjectId,
      ai,
      baseRevision,
      bootError,
      bootState,
      cancelGuard,
      chapter,
      chapters,
      check,
      checkError,
      checkRunning,
      clearLastCommit,
      commitChapter,
      confirmGuardDiscard,
      confirmGuardSave,
      createChapter,
      removeProject,
      restoreProject,
      createProject,
      updatePlanDraft,
      savePlan,
      resetPlanDraft,
      dirty,
      dismissToast,
      draft,
      lastCommit,
      loadError,
      memory,
      memoryChapter,
      memoryError,
      memoryHolder,
      memoryState,
      notify,
      openChapter,
      pendingGuard,
      planDraft,
      planDirty,
      planSaveError,
      planSaving,
      project,
      projectLoading,
      projects,
      refreshMemory,
      refreshProject,
      reloadChapter,
      resetPlanDraft,
      retryBoot,
      runCheck,
      saveChapter,
      saveError,
      savePlan,
      saveState,
      savedAt,
      setMemoryChapter,
      setMemoryHolderSafe,
      setViewSafely,
      progressTarget,
      openProgressTarget,
      switchProject,
      toasts,
      updateDraft,
      updatePlanDraft,
      view,
      errorCode,
    ],
  )

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>
}

export { errorCode }

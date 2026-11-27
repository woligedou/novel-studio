import { fetchJson } from '../lib/transport'

export type ProgressStatus = 'missing' | 'generated' | 'complete' | 'stale' | 'running' | 'blocked'

export interface ProgressTarget {
  view: 'creation' | 'plan' | 'canvas' | 'write' | 'memory' | 'steward'
  chapter_id?: string
  kind?: string
  revision_id?: string
  parent_id?: string
  target_key?: string
  node_id?: string
  material?: string
}

export interface ProgressStep {
  id: string
  label: string
  status: ProgressStatus
  detail: string
  optional?: boolean
  target: ProgressTarget
}

export interface ProgressGroup {
  id: string
  title: string
  scope: 'book' | 'arc' | 'section' | 'chapter'
  parent_id?: string
  chapter_id?: string
  detail?: string
  steps: ProgressStep[]
}

export interface ProductionProgressState {
  project_id: string
  groups: ProgressGroup[]
  summary: { complete: number; total: number; generated: number; stale: number }
  next_step: { step_id: string; label: string; reason: string; target: ProgressTarget } | null
}

export const PROGRESS_STATUS_LABELS: Record<ProgressStatus, string> = {
  missing: '未完成',
  generated: '已生成 · 待确认',
  complete: '已完成',
  stale: '待更新',
  running: '生成中',
  blocked: '待处理',
}

export async function loadProductionProgress(projectId: string, signal?: AbortSignal): Promise<ProductionProgressState> {
  const value = await fetchJson<ProductionProgressState>(
    `/api/v2/projects/${encodeURIComponent(projectId)}/progress`,
    { signal },
  )
  if (value.project_id !== projectId || !Array.isArray(value.groups) || !value.summary) {
    throw new Error('进度数据与当前作品不一致，请重新读取。')
  }
  return value
}

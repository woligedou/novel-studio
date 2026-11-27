import type {
  LayerCandidate,
  AISettings,
  Bootstrap,
  Chapter,
  ChapterDraft,
  ChapterEnvelope,
  Check,
  CheckIssue,
  CommitResult,
  MemoryData,
  Project,
} from './types'

import { ApiError, fetchJson, fetchResponse } from './lib/transport'
export { ApiError } from './lib/transport'

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : value == null ? fallback : String(value)
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function normalizeProject(raw: unknown): Project {
  const r = asRecord(raw)
  const characters = Array.isArray(r.characters)
    ? r.characters.map((item, index) => {
        const c = asRecord(item)
        return {
          id: asString(c.id, `char-${index}`),
          name: asString(c.name, '未命名角色'),
          description: asString(c.description),
        }
      })
    : []
  return {
    id: asString(r.id),
    title: asString(r.title, '未命名作品'),
    genre: asString(r.genre),
    premise: asString(r.premise),
    world: asString(r.world),
    outline: asString(r.outline),
    characters,
    world_revision: asNumber(r.world_revision),
    created_at: asString(r.created_at),
    updated_at: asString(r.updated_at),
  }
}

export function normalizeChapter(raw: unknown): Chapter {
  const r = asRecord(raw)
  return {
    id: asString(r.id),
    project_id: asString(r.project_id),
    number: asNumber(r.number, 1),
    title: asString(r.title),
    plan: asString(r.plan),
    content: asString(r.content),
    annotations: asString(r.annotations),
    revision: asNumber(r.revision, 1),
    content_hash: asString(r.content_hash),
    status: r.status === 'committed' ? 'committed' : 'draft',
    committed_revision:
      typeof r.committed_revision === 'number' ? r.committed_revision : null,
    needs_review: Boolean(r.needs_review),
    updated_at: asString(r.updated_at),
  }
}

export function normalizeIssue(raw: unknown): CheckIssue {
  const r = asRecord(raw)
  const severity = r.severity === 'error' || r.severity === 'warn' ? r.severity : 'info'
  return {
    code: asString(r.code, 'UNKNOWN'),
    severity,
    message: asString(r.message),
    evidence: asString(r.evidence),
    payload: r.payload ?? null,
  }
}

export function normalizeCheck(raw: unknown): Check | null {
  if (!raw || typeof raw !== 'object') return null
  const r = asRecord(raw)
  if (!asString(r.id) && !asString(r.chapter_id)) return null
  const coverage = r.coverage
  return {
    id: asString(r.id),
    chapter_id: asString(r.chapter_id),
    revision: asNumber(r.revision),
    content_hash: asString(r.content_hash),
    world_revision: asNumber(r.world_revision),
    verdict: asString(r.verdict, 'unknown'),
    coverage:
      coverage && typeof coverage === 'object' && !Array.isArray(coverage)
        ? (coverage as Record<string, unknown>)
        : asString(coverage),
    issues: Array.isArray(r.issues) ? r.issues.map(normalizeIssue) : [],
    created_at: asString(r.created_at),
  }
}

export function normalizeSettings(raw: unknown): AISettings {
  const r = asRecord(raw)
  const mode = asString(r.mode, 'unconfigured')
  return {
    base_url: asString(r.base_url),
    model: asString(r.model),
    has_api_key: Boolean(r.has_api_key),
    mode: mode === 'remote' || mode === 'demo' ? mode : 'unconfigured',
  }
}

export function normalizeMemory(raw: unknown): MemoryData {
  const r = asRecord(raw)
  const units = Array.isArray(r.units) ? (r.units as MemoryData['units']) : []
  return {
    world_revision: asNumber(r.world_revision),
    chapter: typeof r.chapter === 'number' ? r.chapter : null,
    holder: asString(r.holder, 'god'),
    characters: Array.isArray(r.characters)
      ? r.characters.map((item) => {
          const c = asRecord(item)
          return { id: asString(c.id), name: asString(c.name) }
        })
      : [],
    facts: Array.isArray(r.facts) ? (r.facts as Array<Record<string, unknown>>) : [],
    events: Array.isArray(r.events) ? (r.events as Array<Record<string, unknown>>) : [],
    units,
    coverage:
      r.coverage && typeof r.coverage === 'object' && !Array.isArray(r.coverage)
        ? (r.coverage as Record<string, unknown>)
        : asString(r.coverage),
    readiness: asString(r.readiness, 'ready'),
    empty: Boolean(r.empty),
    empty_reason: asString(r.empty_reason),
  }
}

async function jsonRequest<T>(path: string, method: string, body?: unknown): Promise<T> {
  return fetchJson<T>(`/api${path}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

function decodeFilename(header: string | null, fallback: string): string {
  if (!header) return fallback
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header)
  if (star?.[1]) {
    try {
      return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''))
    } catch {
      return star[1].trim()
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header)
  if (plain?.[1]) {
    const value = plain[1].trim()
    try {
      return decodeURIComponent(value)
    } catch {
      return value
    }
  }
  return fallback
}

async function downloadText(path: string, fallbackName: string): Promise<{ text: string; filename: string }> {
  const response = await fetchResponse(`/api${path}`, { headers: { Accept: 'text/markdown, text/plain;q=0.9' } })
  return {
    text: await response.text(),
    filename: decodeFilename(response.headers.get('content-disposition'), fallbackName),
  }
}

export const api = {
  health: () => jsonRequest<{ ok: boolean; version: string }>('/health', 'GET'),

  async bootstrap(): Promise<Bootstrap> {
    const raw = await jsonRequest<Record<string, unknown>>('/bootstrap', 'GET')
    return {
      projects: Array.isArray(raw.projects) ? raw.projects.map(normalizeProject) : [],
      active_project_id: raw.active_project_id == null ? null : String(raw.active_project_id),
      ai: normalizeSettings(raw.ai),
    }
  },

  getProject: async (pid: string): Promise<{ project: Project; chapters: Chapter[] }> => {
    const raw = await jsonRequest<Record<string, unknown>>(
      `/projects/${encodeURIComponent(pid)}`,
      'GET',
    )
    return {
      project: normalizeProject(raw.project),
      chapters: Array.isArray(raw.chapters) ? raw.chapters.map(normalizeChapter) : [],
    }
  },

  createProject: async (input: { title: string; genre?: string; premise?: string }): Promise<Project> =>
    normalizeProject(await jsonRequest<unknown>('/projects', 'POST', input)),

  updateProject: async (
    pid: string,
    input: {
      title: string
      genre: string
      premise: string
      world: string
      outline: string
      characters: Array<{ id: string; name: string; description: string }>
      expected_project_hash?: string
      planning_job_id?: string
      confirm_new_ids?: string[]
    },
  ): Promise<Project> =>
    normalizeProject(await jsonRequest<unknown>(`/projects/${encodeURIComponent(pid)}`, 'PUT', input)),

  createChapter: async (
    pid: string,
    input: { title?: string; plan?: string },
  ): Promise<Chapter> =>
    normalizeChapter(
      await jsonRequest<unknown>(`/projects/${encodeURIComponent(pid)}/chapters`, 'POST', input),
    ),

  getChapter: async (pid: string, cid: string): Promise<ChapterEnvelope> => {
    const raw = await jsonRequest<Record<string, unknown>>(
      `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}`,
      'GET',
    )
    return {
      chapter: normalizeChapter(raw.chapter),
      check: normalizeCheck(raw.check),
    }
  },

  saveChapter: async (
    pid: string,
    cid: string,
    draft: ChapterDraft & { expected_revision: number; source_artifact_id?: string; source_run_id?: string },
  ): Promise<Chapter> =>
    normalizeChapter(
      await jsonRequest<unknown>(
        `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}`,
        'PUT',
        draft,
      ),
    ),

  checkChapter: async (pid: string, cid: string, expectedRevision: number): Promise<Check> => {
    const raw = await jsonRequest<unknown>(
      `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}/check`,
      'POST',
      { expected_revision: expectedRevision },
    )
    const check = normalizeCheck(raw)
    if (!check) {
      throw new ApiError(502, 'BAD_CHECK_RESPONSE', '检查接口返回了无法识别的数据。')
    }
    return check
  },

  commitChapter: async (
    pid: string,
    cid: string,
    input: {
      expected_revision: number
      check_id: string
      idempotency_key: string
      acknowledge_insufficient: boolean
      acknowledgement_reason: string
    },
  ): Promise<CommitResult> => {
    const raw = await jsonRequest<Record<string, unknown>>(
      `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}/commit`,
      'POST',
      input,
    )
    return {
      chapter: normalizeChapter(raw.chapter),
      world_revision: asNumber(raw.world_revision),
      affected_chapters: Array.isArray(raw.affected_chapters)
        ? raw.affected_chapters.map((item) => asNumber(item))
        : [],
      readiness: asString(raw.readiness, 'ready'),
      extract_status: raw.extract_status as CommitResult['extract_status'],
    }
  },

  listCandidates: (pid: string, cid: string) =>
    jsonRequest<{ candidates: LayerCandidate[] }>(
      `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}/candidates`, 'GET'),

  getMemory: async (
    pid: string,
    params: { chapter?: number | null; holder?: string },
  ): Promise<MemoryData> => {
    const search = new URLSearchParams()
    if (params.chapter != null) search.set('chapter', String(params.chapter))
    if (params.holder) search.set('holder', params.holder)
    const query = search.toString()
    const raw = await jsonRequest<unknown>(
      `/projects/${encodeURIComponent(pid)}/memory${query ? `?${query}` : ''}`,
      'GET',
    )
    return normalizeMemory(raw)
  },

  exportProject: (pid: string) =>
    downloadText(`/projects/${encodeURIComponent(pid)}/export`, `${pid}-正文.md`),

  exportReport: (pid: string) =>
    downloadText(`/projects/${encodeURIComponent(pid)}/report`, `${pid}-检查报告.md`),
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return '发生未知错误。'
}

export function errorCode(error: unknown): string {
  return error instanceof ApiError ? error.code : 'UNKNOWN_ERROR'
}

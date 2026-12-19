export type Severity = 'error' | 'warn' | 'info'
export type Verdict = 'pass' | 'warn' | 'fail' | 'insufficient' | 'error' | string

export interface Character {
  id: string
  name: string
  description: string
}

export interface Project {
  plot_enabled?: boolean
  id: string
  title: string
  genre: string
  premise: string
  world: string
  outline: string
  characters: Character[]
  world_revision: number
  created_at: string
  updated_at: string
}

export type ChapterStatus = 'draft' | 'committed'

export interface Chapter {
  id: string
  project_id: string
  number: number
  title: string
  plan: string
  content: string
  annotations: string
  revision: number
  content_hash: string
  status: ChapterStatus
  committed_revision: number | null
  needs_review: boolean
  updated_at: string
}

export interface CheckIssue {
  code: string
  severity: Severity
  message: string
  evidence: string
  payload: unknown
}

export interface CheckCoverage {
  [key: string]: unknown
}

export interface Check {
  id: string
  chapter_id: string
  revision: number
  content_hash: string
  world_revision: number
  verdict: Verdict
  coverage: CheckCoverage | string
  issues: CheckIssue[]
  created_at: string
}

export interface AISettings {
  base_url: string
  model: string
  has_api_key: boolean
  mode: 'unconfigured' | 'remote' | 'demo' | string
}

export interface Bootstrap {
  projects: Project[]
  active_project_id: string | null
  ai: AISettings
}

export interface ChapterEnvelope {
  chapter: Chapter
  check: Check | null
}

export interface CommitResult {
  extract_status?: ExtractStatus
  chapter: Chapter
  world_revision: number
  affected_chapters: number[]
  readiness: string
}
export interface ExtractStatus { status: string; reason: string; required: number | null; remaining: number | null; job_id: string | null }

export type WritingTask = 'draft' | 'revise' | 'expand' | 'deepen' | 'polish'
export interface LayerCandidate {
  id: string
  chapter_id: string
  base_revision: number
  world_revision: number
  task: WritingTask
  stage_label: string
  instruction: string
  content: string
  mode: string
  model: string
  status: string
  stale: boolean
  created_at: string
  trace: null | {
    parent_candidate_id: string | null
    input_content: string
    original_content: string
    request_prompt: string
    system_prompt: string
    elapsed_seconds: number
  }
}

export interface MemoryUnit {
  ref?: string
  summary?: string
  belief?: string
  visible_props?: unknown
  status?: string
  [key: string]: unknown
}

export interface MemoryData {
  world_revision: number
  chapter: number | null
  holder: string
  characters: Array<{ id: string; name: string }>
  facts: Array<Record<string, unknown>>
  events: Array<Record<string, unknown>>
  units: MemoryUnit[]
  coverage: CheckCoverage | string
  readiness: string
  empty: boolean
  empty_reason?: string
}

export interface ProjectDraft {
  planning_job_id?: string
  confirm_new_ids?: string[]
  title: string
  genre: string
  premise: string
  world: string
  outline: string
  characters: Character[]
}

export interface ChapterDraft {
  title: string
  plan: string
  content: string
  annotations: string
}

export interface ToastMessage {
  id: number
  tone: 'info' | 'success' | 'warn' | 'error'
  text: string
}

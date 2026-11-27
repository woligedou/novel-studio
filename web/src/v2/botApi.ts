import { request } from './api'

export type BotMode = 'discuss' | 'execute'
export type BotTaskStatus = 'running' | 'awaiting_author' | 'completed' | 'failed' | 'cancelled' | 'budget_exhausted' | 'step_limit'
export type BotChildType = 'creation' | 'writing' | 'steward'
export interface BotQuestion {
  id: string; question: string
  options: { id: string; label: string; description: string }[]
  recommended_option_id: string; recommendation_reason: string; allow_custom: boolean
}
export interface BotAnswer { option_id?: string; custom?: string }
export interface BotStep {
  delivery?: 'direction_tool' | 'settings_tool' | 'text'
  index: number
  action: string
  reason: string
  expected_result: string
  status: string
  arguments: Record<string, string>
  child_type?: BotChildType
  child_id?: string
  chapter_id?: string
  result?: Record<string, unknown>
  error?: string
  questions?: BotQuestion[]
}
export interface BotTask {
  memory_guidance?: { explanation: string; start: { kind: string; label: string; reason: string; view: string; chapter_id?: string } }
  memory_navigation?: { view: string; chapter_id?: string }
  memory_authorization?: { created_at: string; missing: string[] }
  id: string
  project_id: string
  instruction: string
  mode: BotMode
  status: BotTaskStatus
  phase: string
  reply: string
  error: string
  steps: BotStep[]
  max_calls: number
  used_calls: number
  max_steps: number
  cancel_requested: boolean
  child_type?: BotChildType
  child_id?: string
  chapter_id?: string
  created_at: string
  updated_at: string
  questions?: BotQuestion[]
  questions_current?: boolean
  question_changes?: string[]
  author_response?: { request_id: string; answers: Record<string, BotAnswer>; next_task_id: string }
  can_retry_plan?: boolean
}
export interface BotState { version?: string; tasks: BotTask[]; active_task_id: string | null; project_hash?: string }
const base = (pid: string) => `/projects/${encodeURIComponent(pid)}/bot`
export const botApi = {
  state: (pid: string) => request<BotState>(base(pid)),
  changes: (pid: string, since: string) => request<BotState | { unchanged: true }>(base(pid) + '?since=' + encodeURIComponent(since)),
  start: (pid: string, body: { instruction: string; mode: BotMode; max_calls: number; chapter_id?: string; context_task_id?: string; author_note?: string }) =>
    request<{ task: BotTask }>(base(pid) + '/tasks', 'POST', body),
  cancel: (pid: string, tid: string) =>
    request<{ task: BotTask }>(base(pid) + `/tasks/${encodeURIComponent(tid)}/cancel`, 'POST', {}),
  respond: (pid: string, tid: string, body: { request_id: string; answers: Record<string, BotAnswer>; max_calls: number }) =>
    request<{ task: BotTask }>(base(pid) + `/tasks/${encodeURIComponent(tid)}/respond`, 'POST', body),
}

import { request } from './api'

export type CreationKind = 'direction' | 'book' | 'arc' | 'chapters' | 'diagnosis' | 'review'
export type PlanValue = string | number | boolean | null | PlanValue[] | { [key: string]: PlanValue }
export interface CreationRevision {
  job_id: string
  id: string; kind: CreationKind; scope_key: string; parent_id: string | null; target_key: string
  revision: number; content: Record<string, PlanValue>; status: string; reason: string
  mode: string; model: string; created_at: string; valid: boolean; invalid_reason: string
  decision_data: { option_key?: string }
}
export interface CreationJob { id: string; kind: CreationKind; status: string; instruction: string; error: string; result: { revision_id?: string }; created_at: string; cancel_requested: boolean; can_resume?:boolean; max_calls?:number }
export interface CreationState { revisions: CreationRevision[]; jobs: CreationJob[]; links: { chapter_id: string; revision_id: string; plan_key: string }[] }
const base = (pid: string) => `/projects/${encodeURIComponent(pid)}/creation`
export const creationApi = {
  state: (pid: string) => request<CreationState>(base(pid)),
  start: (pid: string, body: unknown) => request<{ job: CreationJob }>(base(pid) + '/jobs', 'POST', body),
  cancel: (pid: string, jid: string) => request(base(pid) + `/jobs/${encodeURIComponent(jid)}/cancel`, 'POST', {}),
  decide: (pid: string, rid: string, body: unknown) => request(base(pid) + `/revisions/${encodeURIComponent(rid)}/decision`, 'POST', body),
  materialize: (pid: string, rid: string, chapter_ids: string[]) => request<{ chapter_ids: string[] }>(base(pid) + `/revisions/${encodeURIComponent(rid)}/materialize`, 'POST', { chapter_ids }),
}
export const CREATION_LABELS: Record<CreationKind, string> = { direction: '故事方向', book: '全书规划', arc: '纲与节', chapters: '本节章纲', diagnosis: '反馈诊断', review: '定稿复查' }

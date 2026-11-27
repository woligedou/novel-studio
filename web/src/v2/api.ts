import { fetchJson } from '../lib/transport'
import type { ProjectDraft } from '../types'

export const STAGES = [
  { id: 'skeleton', name: '骨架稿', subtitle: '事件与因果', description: '先写剧本式骨架：谁要什么、遇到什么阻力、做了什么、结果如何。不在这里把文字写满。' },
  { id: 'action', name: '演进稿', subtitle: '调度与动作链', description: '按场次交付动作链，明确人物调度、道具状态和信息边界，区分必须继承与表现建议，交给场景稿成文。' },
  { id: 'scene', name: '场景稿', subtitle: '场面与对白批注', description: '接收动作链、必要调度与信息边界，写出完整正文；为关键对白附定位原句、发言目的和隐瞒边界，交给声线稿。' },
  { id: 'rhetoric', name: '修辞稿', subtitle: '语言与节奏', description: '调整词句与节奏，保留关键事件及对白任务；独立批注随稿传递。' },
  { id: 'voice', name: '声线稿', subtitle: '人物与潜台词', description: '以最新修辞正文为底稿，参考场景对白批注，按身份、所知、目标与关系打磨言行，守住隐瞒与揭示边界。' },
  { id: 'final', name: '正文定稿', subtitle: '收束与终检', description: '落实作者裁决，最终核验阅读节奏、分段衔接、对白辨识和基础格式；保留既有叙述主次，只做必要的局部修整。这仍是候选，不代表作者已签收。' },
] as const
export const AUX = [
  { id: 'actor', name: '演员', subtitle: '角色可信度', description: '依据角色所知、欲望、情绪和关系，指出哪里不像这个人会做、会说的事，并给出证据。' },
  { id: 'judge', name: '裁判', subtitle: '方案与取舍', description: '把冲突整理成带证据和影响的可选方案。裁判不代替作者决定关键剧情，也不保证判断绝对正确。' },
] as const
export const ALL_NODES = [...STAGES, ...AUX]
export const CREATION_ROLES = [
  { id: 'chief', name: '创作主编', subtitle: 'Bot 下属 · 故事方向与诊断', description: '接受 Bot 委派或作者专项要求，负责故事方向、规划反馈和定稿复查；统筹任务由 Bot 负责。' },
  { id: 'character_planner', name: '人物策划', subtitle: '人物动机与弧光', description: '为全书规划提供人物专项意见。' },
  { id: 'world_planner', name: '世界策划', subtitle: '规则与代价', description: '为全书规划提供世界专项意见。' },
  { id: 'book_planner', name: '全书策划', subtitle: '开篇到全书结局', description: '形成贯通全书的候选规划。' },
  { id: 'arc_planner', name: '纲策划', subtitle: '阶段因果与承接', description: '设计此纲内各节的推进顺序。' },
  { id: 'section_planner', name: '节策划', subtitle: '任务完成与跨节伏笔', description: '细化此纲所有节。' },
  { id: 'chapter_planner', name: '章策划', subtitle: '本节章纲与揭示边界', description: '将当前节分配到章，交给六阶。' },
  { id: 'reader', name: '读者观察', subtitle: '仅依据已披露正文', description: '独立检查理解、情绪与期待。' },
] as const
export const ALL_ROLES = [{ id: 'steward', name: 'Bot', subtitle: 'SuperAgent · 创作统筹', description: '作者的自然语言总入口，理解要求并统筹创作主编、策划、六阶写作和记忆 Agent，按预算委派并汇总结果，关键决定仍由作者确认。' }, ...CREATION_ROLES, ...ALL_NODES] as const
export type NodeId = typeof ALL_NODES[number]['id']
export type RoleId = typeof ALL_ROLES[number]['id']
export type Routes = Partial<Record<RoleId, { provider_id: string; model: string }>>
export interface Provider { id: string; name: string; base_url: string; protocol: string; mode: string; has_api_key: boolean; timeout: number; temperature: number }
export interface ModelCatalog { models: Array<{ id: string }>; fetched_at: string }
export interface GraphNode { id: NodeId; position: { x: number; y: number } }
export interface GraphEdge { id: string; source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null }
export interface Graph { nodes: GraphNode[]; edges: GraphEdge[]; viewport: { x: number; y: number; zoom: number } }
export interface Artifact { id: string; node_id: NodeId; content: string; revision: number; created_at: string; parent_ids: string[]; stale: boolean; mode: string; model: string; run_id?: string; review?: Review }
export interface Consultation { id: string; requester: NodeId; target: NodeId; artifact_id: string; question: string; reason: string; evidence: string; answer?: { status: 'answered' | 'needs_author' | 'requires_revision'; answer: string; evidence: string }; model?: string; mode?: string }
export interface CallDetail { id?: string; node_id: NodeId; requester?: NodeId; call_type?: 'draft' | 'question' | 'answer' | 'continuation'; status?: string; artifact_id?: string; consultation?: Consultation }
export interface DialogueNote { id: string; anchor: string; speaker: string; addressee: string; intent: string; subtext: string; knowledge_boundary: string; delivery?: string; source?: string; anchor_status?: 'exact' | 'context_required' }
export interface DialogueAttribution { version: number; content_hash: string; coverage: { total: number; reviewed: number; pending: number }; records: Array<{ id: string; anchor: string; speaker: string; speaker_id?: string; channel: string; status: string; review_state: string }> }
export interface Review { attribution?: DialogueAttribution }
export interface Run { usage_summary?: { calls: number; reported_calls: number; unreported_calls: number; reported_input_tokens: number; reported_output_tokens: number; complete: boolean } }
export interface Settings { context_window_tokens?: number; max_output_tokens?: number }
export interface Review { memory_audit?: { status: string } }
export interface StewardJobResult { unresolved?: string; memory_audits?: Array<{ status: string }>; analysis?: { modules: Record<string, { text: string; refs: string[] }[]>; unresolved: string } }
export interface Observation { context_budget?: { input_characters: number; input_token_estimate: number; output_reserved_tokens: number; configured_context_tokens: number; estimate_method: string } }
export interface Review { kind?: 'completion' | 'collaboration' | 'dialogue'; dialogue_notes?: DialogueNote[]; dialogue_source?: { artifact_id: string; revision: number }; dialogue_origin?: { artifact_id: string; revision: number }; dialogue_status?: 'annotated' | 'needs_review'; consultations?: Consultation[]; prompt_version?: string; checks?: Array<{ item: string; status: string; note: string; evidence?: string; evidence_quotes?: string[] }>; decision_coverage?: Array<{ decision_id: string; evidence: string; evidence_quotes?: string[] }>; recovery?: { source_run_id: string; source_log_id: string; method: string }; valid?: boolean; error?: string; summary?: string; issues?: Array<{ character?: string; location?: string; evidence?: string; problem?: string; severity?: string; suggestion?: string; options?: Array<{ id: string; label: string; change?: string; impact?: string }> }> }
export interface Run { id: string; node_id: NodeId; status: string; current_node?: NodeId; error?: string; created_at: string; updated_at: string; calls: number; call_details?: CallDetail[]; cancel_requested?: boolean }
export interface Decision { id: string; artifact_id: string; choice: string; reason: string; issue_index?: number | null; created_at: string }
export interface Settings { instruction: string; style_sample: string; voice_samples: string; locked_facts: string; pause_after_skeleton: boolean; max_calls: number }
export interface InputHandoff { source_nodes: NodeId[]; artifact_ids: string[]; missing_nodes: NodeId[]; stale_nodes: NodeId[]; empty_nodes: NodeId[]; ready: boolean }
export interface AutomaticStart { node_id: NodeId | null; plan: NodeId[]; anchor: { node_id: NodeId; artifact_id: string; revision: number } | null; complete: boolean; blocked: boolean; reason: string }
export interface Workflow { revision: number; graph: Graph; settings: Settings; artifacts: Artifact[]; runs: Run[]; decisions?: Decision[]; input_handoffs?: Partial<Record<NodeId, InputHandoff>>; automatic_start?: AutomaticStart }
export interface Observation { call_id?: string; requester?: NodeId; call_type?: 'draft' | 'question' | 'answer' | 'continuation'; transport?: 'waiting' | 'stream' | 'buffered' | 'demo'; reasoning_source?: string }
export interface Log { id: string; project_id: string; chapter_id: string; run_id: string; node_id: string; provider_name: string; model: string; status: string; created_at: string; elapsed_seconds: number; system_prompt: string; prompt: string; output: string; error: string; input_artifact_ids: string[]; artifact_id?: string; usage?: Record<string, unknown>; reasoning?: string; observation?: Observation }
export interface StyleSample { id: string; kind: 'style' | 'voice'; content: string; character: string; title: string; source: string; mode: string; model: string; run_id?: string; selected: boolean; created_at: string }
export interface SampleRun { id: string; kind: string; count: number; instruction: string; status: string; error: string; calls: number; created_at: string; updated_at: string }
export interface SampleState { samples: StyleSample[]; runs: SampleRun[]; selection: { style_sample: string; voice_samples: string } }
export interface MemoryEntry { kind: 'fact' | 'relationship' | 'knowledge' | 'foreshadowing' | 'promise' | 'state' | 'summary'; holder: string; state: 'known' | 'unknown' | 'belief'; text: string; source: string; evidence: string; triggers?: string[]; due_chapter?: number; status?: 'open' | 'resolved' | 'cancelled'; thread_ref?: string }
export interface MemoryEntry { semantics?: { nature: string; disclosed: string; established: string; acquired?: string; channel?: string; attitude?: string } }
export interface TopicOption { title: string; genre: string; premise: string; appeal: string; risks: string }
export interface StewardJob { id: string; project_id: string | null; chapter_id: string | null; kind: 'topics' | 'planning' | 'initial' | 'chapter' | 'character_progress'; status: string; error: string; mode: string; model: string; created_at: string; cancel_requested: boolean; result: StewardJobResult & { summary?: string; entries?: MemoryEntry[]; options?: TopicOption[]; settings?: ProjectDraft; input_settings?: ProjectDraft; base_hash?: string; applied_at?: string; character_changes?: Array<{op: string; before: Partial<ProjectDraft['characters'][number]>; after: ProjectDraft['characters'][number]}>; delegations?: Array<{ agent: string; task: string; output: string }> } }
export interface MemoryBaseline { id: string; kind: string; chapter_number: number; valid: boolean; entries: MemoryEntry[]; job_id: string }
export interface StewardState { jobs: StewardJob[]; memories: MemoryBaseline[]; extraction_running?: boolean }
export interface AgentMemoryEntry { id: string; project_id: string; kind: string; title: string; content: string; revision: number; holder: string; chapter_number: number; source_id: string; task_id: string; role: string; status: string; triggers: string[]; valid: boolean; created_at: string; updated_at: string }
export interface AgentMemoryEvent { id: string; task_id: string; role: string; session_id: string; tool: string; arguments: Record<string, unknown>; result: Record<string, unknown>; created_at: string }
export interface AgentMemoryState { enabled: boolean; entries: AgentMemoryEntry[]; events: AgentMemoryEvent[]; mode: string; limits: { rounds: number; total_operations: number } }
export interface LongMemoryCoverage { indexed_sources: number; source_count: number; unindexed_sources: number; stale_sources: number; document_count: number; signed_chapters: number; pending_review_chapters: number; invalid_memories: number; chapters_without_confirmed_memory: Array<{ id: string; number: number; title: string }>; processed_sources?: number }
export interface LongMemoryDocument { id: string; kind: string; holder: string; chapter_number: number; title: string; text: string; evidence: string; state: string | null; source_key: string; reference?: { chapter_id: string | null; revision?: number; field: string; start: number | null; end: number | null; baseline_id?: string; source_hash?: string; content_hash?: string; unique_evidence?: boolean } }
export interface LongMemoryResults { items: LongMemoryDocument[]; total: number; next_offset: number | null; coverage: LongMemoryCoverage | null }

export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  return fetchJson<T>('/api/v2' + path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
}
export const workflowPath = (pid: string, cid: string) => `/projects/${encodeURIComponent(pid)}/chapters/${encodeURIComponent(cid)}`
export type ExtractAction = 'confirm' | 'modify_confirm' | 'reject' | 'retire'
export interface ExtractItem {
  id: string; kind: string; source_revision: number; revision: number
  status: string; invalidation_status: string; needs_confirmation: boolean; record_id: string | null
  data: { key: string; evidence: string; scene: number; story_time: string | null; story_order: number | null
    payload: Record<string, unknown>; blocked_reason?: string; removed_record?: string
    relations?: Array<{ relation: string; record?: Record<string, unknown>; entity_id?: string }> }
}
export interface ExtractJob {
  id: string; chapter_id: string; kind: 'extract_v2'; status: string; error: string; created_at: string; cancel_requested: boolean
  result: { revision: number; source_revision: number; complete: boolean; used_calls: number; max_calls: number
    error_code?: string; discarded: unknown[]; parts: Array<{ status: string; raw?: string; error?: string }> }
}
export interface ExtractOperation { id: string; expected_revision: number; action: ExtractAction; changes?: Record<string, unknown> }
export const extraction = {
  jobs: (pid: string) => request<{ jobs: Array<StewardJob | ExtractJob> }>('/steward?project_id=' + encodeURIComponent(pid)),
  items: (pid: string, cid: string) => request<{ items: ExtractItem[] }>(workflowPath(pid, cid) + '/memory-v2/items'),
  start: (pid: string, cid: string, revision: number, maxCalls: number) => request<{ job: ExtractJob }>(workflowPath(pid, cid) + '/memory-v2/extract', 'POST', { expected_revision: revision, max_calls: maxCalls }),
  decide: (pid: string, cid: string, operations: ExtractOperation[]) => request<{ items: ExtractItem[] }>(workflowPath(pid, cid) + '/memory-v2/decisions', 'POST', { operations }),
  cancel: (pid: string, job: ExtractJob) => request(`/steward/jobs/${encodeURIComponent(job.id)}/cancel`, 'POST', { project_id: pid, expected_revision: job.result.revision }),
  resume: (pid: string, job: ExtractJob, maxCalls: number) => request<{ job: ExtractJob }>(`/steward/jobs/${encodeURIComponent(job.id)}/resume`, 'POST', { project_id: pid, expected_revision: job.result.revision, max_calls: maxCalls }),
}
export const v2 = {
  providers: () => request<{ providers: Provider[]; routes: Routes; model_catalogs?: Record<string, ModelCatalog> }>('/providers'),
  saveProvider: (id: string | null, body: unknown) => request<{ provider: Provider }>(`/providers${id ? '/' + encodeURIComponent(id) : ''}`, id ? 'PUT' : 'POST', body),
  deleteProvider: (id: string) => request<{ deleted: boolean; provider_id: string; cleared_nodes: RoleId[] }>(`/providers/${encodeURIComponent(id)}`, 'DELETE', { confirm: true }),
  models: (id: string) => request<ModelCatalog>(`/providers/${encodeURIComponent(id)}/models`, 'POST', {}),
  test: (id: string, model: string) => request<{ ok: boolean; output: string; elapsed_seconds: number }>(`/providers/${encodeURIComponent(id)}/test`, 'POST', { model }),
  routes: (routes: Routes) => request<{ routes: Routes }>('/routes', 'PUT', { routes, replace: true }),
  workflow: (pid: string, cid: string) => request<Workflow>(workflowPath(pid, cid) + '/workflow'),
  saveWorkflow: (pid: string, cid: string, body: unknown) => request<Workflow>(workflowPath(pid, cid) + '/workflow', 'PUT', body),
  artifact: (pid: string, cid: string, body: unknown) => request<Workflow>(workflowPath(pid, cid) + '/artifacts', 'POST', body),
  run: (pid: string, cid: string, node_id: NodeId, sequence: boolean, instruction = '') => request<{ run: Run }>(workflowPath(pid, cid) + '/runs', 'POST', { node_id, sequence, instruction }),
  autoRun: (pid: string, cid: string) => request<{ run: Run }>(workflowPath(pid, cid) + '/runs', 'POST', { automatic: true }),
  cancel: (pid: string, cid: string, rid: string) => request<{ run: Run }>(workflowPath(pid, cid) + `/runs/${encodeURIComponent(rid)}/cancel`, 'POST', {}),
  recoverFinal: (pid: string, cid: string, rid: string, expected_revision: number) => request<Workflow>(workflowPath(pid, cid) + `/runs/${encodeURIComponent(rid)}/recover-final`, 'POST', { expected_revision }),
  decide: (pid: string, cid: string, body: unknown) => request<Workflow>(workflowPath(pid, cid) + '/decisions', 'POST', body),
  logs: (query: Record<string, string>) => request<{ logs: Log[] }>('/logs?' + new URLSearchParams(Object.entries(query).filter(([, value]) => !!value))),
  samples: (pid: string, cid: string) => request<SampleState>(workflowPath(pid, cid) + '/samples'),
  importSample: (pid: string, cid: string, body: unknown) => request(workflowPath(pid, cid) + '/samples', 'POST', body),
  generateSamples: (pid: string, cid: string, body: unknown) => request<{ run: SampleRun }>(workflowPath(pid, cid) + '/samples/generate', 'POST', body),
  selectSample: (pid: string, cid: string, id: string, body: unknown) => request(workflowPath(pid, cid) + `/samples/${encodeURIComponent(id)}/select`, 'POST', body),
  cancelSamples: (pid: string, cid: string, rid: string) => request(workflowPath(pid, cid) + `/samples/runs/${encodeURIComponent(rid)}/cancel`, 'POST', {}),
  steward: async (pid: string | null): Promise<StewardState> => {
    const data = await request<{ jobs: Array<StewardJob | ExtractJob>; memories: MemoryBaseline[] }>('/steward' + (pid ? '?project_id=' + encodeURIComponent(pid) : ''))
    // 新提炼有独立候选和并发版本，不能进入旧采用/无版本取消入口。
    return { ...data, jobs: data.jobs.filter((j): j is StewardJob => j.kind !== 'extract_v2'), extraction_running: data.jobs.some((j) => j.kind === 'extract_v2' && j.status === 'running') }
  },
  agentMemory: (pid: string) => request<AgentMemoryState>(`/projects/${encodeURIComponent(pid)}/agent-memory`),
  longMemory: (pid: string) => request<LongMemoryCoverage>(`/projects/${encodeURIComponent(pid)}/long-memory`),
  indexLongMemory: (pid: string) => request<LongMemoryCoverage>(`/projects/${encodeURIComponent(pid)}/long-memory/index`, 'POST', {}),
  searchLongMemory: (pid: string, query: Record<string, string>) => request<LongMemoryResults>(`/projects/${encodeURIComponent(pid)}/long-memory/search?` + new URLSearchParams(query)),
  readLongMemory: (pid: string, id: string, query: Record<string, string>) => request<{ document: LongMemoryDocument }>(`/projects/${encodeURIComponent(pid)}/long-memory/documents/${encodeURIComponent(id)}?` + new URLSearchParams(query)),
  saveAgentMemoryRule: (pid: string, body: unknown, id?: string) => request<AgentMemoryState>(`/projects/${encodeURIComponent(pid)}/agent-memory/rules${id ? '/' + encodeURIComponent(id) : ''}`, id ? 'PUT' : 'POST', body),
  stewardJob: (pid: string, id: string) => request<{ job: StewardJob; receipt?: { entries: MemoryEntry[]; active: boolean } }>(`/steward/jobs/${encodeURIComponent(id)}?project_id=${encodeURIComponent(pid)}`),
  startSteward: (body: unknown) => request<{ job: { id: string; status: string } }>('/steward/jobs', 'POST', body),
  cancelSteward: (id: string) => request(`/steward/jobs/${encodeURIComponent(id)}/cancel`, 'POST', {}),
  adoptMemory: (id: string, entries: MemoryEntry[]) => request<StewardState>(`/steward/jobs/${encodeURIComponent(id)}/adopt`, 'POST', { confirm: true, entries }),
  trash: () => request<{ projects: import('../types').Project[] }>('/bookshelf/trash'),
  deleteProject: (id: string, title: string) => request(`/projects/${encodeURIComponent(id)}`, 'DELETE', { confirm: true, title }),
  restoreProject: (id: string) => request(`/projects/${encodeURIComponent(id)}/restore`, 'POST', {}),
}
export function latestArtifacts(workflow: Workflow | null): Partial<Record<NodeId, Artifact>> {
  const result: Partial<Record<NodeId, Artifact>> = {}
  for (const artifact of workflow?.artifacts || []) {
    const previous = result[artifact.node_id]
    if (!previous || previous.revision < artifact.revision) result[artifact.node_id] = artifact
  }
  return result
}
export const STATUS: Record<string, string> = { running: '运行中', completed: '已完成', failed: '失败', paused: '待作者继续', awaiting_author: '待作者决定', cancelled: '已取消', interrupted: '已中断', cancel_requested: '取消中' }

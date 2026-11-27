import type { Chapter, Check, Project } from '../types'

export function countWords(text: string): number {
  if (!text) return 0
  const cjk = text.match(/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/g)?.length ?? 0
  const latin = text
    .replace(/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/g, ' ')
    .match(/[A-Za-z0-9]+/g)?.length ?? 0
  return cjk + latin
}

export function formatTime(iso: string): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date)
}

export function shortHash(hash: string): string {
  if (!hash) return '—'
  return hash.length > 10 ? `${hash.slice(0, 8)}…` : hash
}

export function checkIsStale(
  check: Check | null,
  chapter: Chapter | null,
  project: Project | null,
): boolean {
  if (!check || !chapter) return false
  if (check.revision !== chapter.revision) return true
  if (check.content_hash && chapter.content_hash && check.content_hash !== chapter.content_hash) {
    return true
  }
  if (project && check.world_revision !== project.world_revision) return true
  return false
}

export type Tone = 'neutral' | 'primary' | 'warn' | 'error' | 'ok' | 'demo' | 'info'

export function verdictMeta(verdict: string): { label: string; tone: Tone } {
  const value = (verdict || '').toLowerCase()
  if (value === 'clean' || value === 'pass' || value === 'ok' || value === 'passed' || value === '通过') {
    return { label: '通过', tone: 'ok' }
  }
  if (value === 'issues_found' || value === '有问题') {
    return { label: '有问题', tone: 'warn' }
  }
  if (value === 'warn' || value === 'warning' || value === '警告') {
    return { label: '有警告', tone: 'warn' }
  }
  if (value === 'insufficient' || value === 'need_more' || value === '信息不足') {
    return { label: '信息不足', tone: 'warn' }
  }
  if (value === 'fail' || value === 'failed' || value === 'blocked' || value === 'rejected' || value === '不通过') {
    return { label: '未通过', tone: 'error' }
  }
  if (value === 'error' || value === '检查错误') {
    return { label: '检查错误', tone: 'error' }
  }
  return { label: verdict ? `未知（${verdict}）` : '未知', tone: 'neutral' }
}

export type CommitGate = 'ok' | 'ack' | 'blocked' | 'stale'

export function commitGate(check: Check | null): CommitGate {
  if (!check) return 'blocked'
  const verdict = (check.verdict || '').toLowerCase()
  if (verdict === 'fail' || verdict === 'failed' || verdict === 'error' || verdict === 'blocked' || verdict === 'rejected') {
    return 'blocked'
  }
  if (check.issues.some((issue) => issue.severity === 'error')) return 'blocked'
  if (verdict === 'clean' || verdict === 'pass' || verdict === 'ok' || verdict === 'passed') return 'ok'
  // 后端约定：只要 verdict 不是 clean，签收就必须勾选承认不足并填写理由。
  // 兼容 fixture 的 warn/issues_found/insufficient；未知词也走承认，避免真实后端 422 时没有 UI 入口。
  return 'ack'
}

export function severityLabel(severity: string): string {
  if (severity === 'error') return '错误'
  if (severity === 'warn') return '警告'
  return '提示'
}

export function issueCounts(check: Check | null): { error: number; warn: number; info: number } {
  const counts = { error: 0, warn: 0, info: 0 }
  if (!check) return counts
  for (const issue of check.issues) {
    if (issue.severity === 'error') counts.error += 1
    else if (issue.severity === 'warn') counts.warn += 1
    else counts.info += 1
  }
  return counts
}

const COVERAGE_LABELS: Record<string, string> = {
  facts: '事实覆盖',
  events: '事件覆盖',
  units: '记忆单元',
  plan: '计划覆盖',
  world_facts: '世界事实覆盖',
  pov: '视角覆盖',
  outline: '大纲覆盖',
  characters: '角色覆盖',
  chapters: '章节覆盖',
  world_revision: '世界版本',
  checked_revision: '检查版本',
  covered: '已覆盖',
  missing: '缺失项',
  total: '总数',
  checked: '已检查',
  ratio: '覆盖率',
  score: '得分',
  unresolved: '未解决',
  open_questions: '未解决疑问',
  word_count: '字数',
  words: '字数',
}

export function coverageLabel(key: string): string {
  return COVERAGE_LABELS[key] ?? key
}

function scalarText(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (typeof value === 'object') {
    const named = (value as Record<string, unknown>).name
    if (typeof named === 'string' && named.trim()) return named.trim()
    const id = (value as Record<string, unknown>).id
    if (typeof id === 'string' && id.trim()) return id.trim()
  }
  return ''
}

/**
 * 记忆事实的可读回退文本。
 *
 * 真实后端有时只返回 subject / predicate / object 等结构化字段，content 为空；
 * 这种情况下按“主体 谓词 对象”组合成一行，不能一律显示“无正文摘要”。
 * 若 content 或其它正文字段已存在，则返回空串，由调用方优先使用正文字段。
 */
export function composeFactSummary(record: Record<string, unknown>): string {
  for (const key of ['summary', 'fact', 'content', 'description', 'belief', 'name', 'title']) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return ''
  }

  const subject = scalarText(record.subject)
  const predicate = scalarText(record.predicate ?? record.relation)
  const object = scalarText(record.object)
  if (subject && object) return [subject, predicate, object].filter(Boolean).join(' ')

  const entity = scalarText(record.entity)
  const attribute = scalarText(record.attribute)
  const value = scalarText(record.value)
  if (entity && (attribute || value)) return [entity, attribute, value].filter(Boolean).join(' ')
  return ''
}

export function displayValue(value: unknown): string {
  if (value == null) return '—'
  if (typeof value === 'string') return value || '—'
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) {
    if (value.length === 0) return '—'
    return value
      .map((item) => (item && typeof item === 'object' ? JSON.stringify(item) : String(item)))
      .join('、')
  }
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value, null, 0)
    } catch {
      return String(value)
    }
  }
  return String(value)
}

export function coverageEntries(coverage: Check['coverage']): Array<[string, unknown]> {
  if (!coverage) return []
  if (typeof coverage === 'string') return coverage ? [['coverage', coverage]] : []
  return Object.entries(coverage)
}

export function prettyPayload(payload: unknown): string {
  if (payload == null) return ''
  try {
    return JSON.stringify(payload, null, 2)
  } catch {
    return String(payload)
  }
}

import type { ProjectDraft } from '../types'

export function planningMissingFields(settings: ProjectDraft): string[] {
  const missing: string[] = []
  if (!settings.world?.trim()) missing.push('世界设定')
  if (!settings.outline?.trim()) missing.push('全书规划')
  if (!settings.characters?.length || settings.characters.some((c) => !c.name?.trim() || !c.description?.trim())) missing.push('角色设定')
  return missing
}

type Change = {op:string; before:Partial<ProjectDraft['characters'][number]>; after:ProjectDraft['characters'][number]; similar?:string[]}

export function confirmIdentities(changes: Change[] = []) {
  const matches = changes.filter(change => change.similar?.length)
  return matches.length && !window.confirm('确认以下同名或相似角色均为独立新人物？\n'+matches.map(c=>c.after.name).join('、'))
    ? null : matches.map(c => c.after.id)
}

export function PlanningCandidate({ settings, changes = [] }: { settings: ProjectDraft; changes?: Change[] }) {
  return <details open>
    <summary>完整设定 · 世界设定、全书规划、{settings.characters.length} 个角色</summary>
    <section aria-label="AI 设定候选">
      <h3>{settings.title} · {settings.genre}</h3>
      <p style={{ whiteSpace: 'pre-wrap' }}>{settings.premise}</p>
      <h4>世界设定</h4>
      <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{settings.world || '未生成'}</p>
      <h4>全书规划</h4>
      <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{settings.outline || '未生成'}</p>
      <h4>角色设定</h4>
      {changes.map(c => <details key={c.after.id}><summary>{c.op === 'create' ? '新增' : '修改'} · {c.after.name}{c.similar?.length ? ' · 身份待核对' : ''}</summary>
        {c.before.name && <p>原资料 · {c.before.name} · {c.before.description}</p>}<p>候选 · {c.after.description}</p></details>)}
      {settings.characters.map((character) => <div key={character.id}>
        <strong>{character.name}</strong>
        <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{character.description || '未生成'}</p>
      </div>)}
    </section>
  </details>
}

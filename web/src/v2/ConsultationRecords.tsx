import { ALL_NODES, type Consultation } from './api'

const name = (id: string) => ALL_NODES.find((node) => node.id === id)?.name || id
const statuses = { answered: '已答复', needs_author: '待作者决定', requires_revision: '需重做上位稿' }

export function ConsultationRecords({ records, title }: { records: Consultation[]; title: string }) {
  if (!records.length) return null
  const unique = new Map(records.map((record) => [record.id, record]))
  return <details className="v2-review" aria-label={title}><summary>{title} · {unique.size} 条</summary>
    {[...unique.values()].map((record) => <section className="v2-review-issue" key={record.id}>
      <h4>{name(record.requester)} → {name(record.target)} · {record.answer ? statuses[record.answer.status] : '尚无有效答复'}</h4>
      <p>{record.question}</p><p className="v2-muted">{record.reason}</p><blockquote>{record.evidence}</blockquote>
      {record.answer ? <><p>{record.answer.answer}</p>{record.answer.evidence ? <blockquote>{record.answer.evidence}</blockquote> : null}</> : null}
      <small className="v2-muted v2-wrap">依据版本：{record.artifact_id}{record.model ? ` · 答复模型：${record.model}` : ''}</small>
    </section>)}
  </details>
}

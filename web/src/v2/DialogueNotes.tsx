import { LocateFixed } from 'lucide-react'
import { Button } from '../components/ui'
import type { Artifact, Review } from './api'

export function DialogueNotes({ review, content, edited = false, onLocate }: { review?: Review; content: string; edited?: boolean; onLocate?: (anchor: string) => void }) {
  if (review?.kind !== 'dialogue' && !review?.attribution) return null
  const notes = review?.dialogue_notes || []
  const attribution = review?.attribution
  return <details className="v2-review v2-dialogue-notes" aria-label="对白批注">
    <summary>对白批注 · {notes.length} 处{attribution ? ` · 归属 ${attribution.coverage.total} 处` : ''}{edited || review?.dialogue_status === 'needs_review' ? ' · 改稿后待复核' : ''}</summary>
    {review?.dialogue_source ? <p className="v2-muted">来源：场景稿 r{review.dialogue_source.revision}</p> : null}
    {edited || review?.dialogue_status === 'needs_review' ? <p className="v2-muted">正文已修改，旧批注仅供参考，意图与边界需重新核对。</p> : null}
    {attribution ? <div aria-label="对白归属记录">
      <p>归属记录 {attribution.coverage.total} 处 · 模型已复核 {edited ? 0 : attribution.coverage.reviewed} 处 · 待复核 {edited ? attribution.coverage.total : attribution.coverage.pending} 处</p>
      <p className="v2-muted">原句定位通过不等于文学判断正确；归属记录也不代表人物已经获得台词中的知识。</p>
      {attribution.records.map((record) => <p key={record.id}>
        <strong>{record.id} · {record.speaker || '身份未确认'}</strong> · {edited || record.review_state !== 'reviewed' ? '待复核' : record.status === 'ambiguous' ? '模型提示归属歧义' : record.status === 'anonymous' ? '刻意匿名' : record.status === 'unresolved' ? '仍未识别' : '模型归属'}
        {record.channel === 'quotation' ? ' · 引用文字' : record.channel === 'thought' ? ' · 心声' : record.channel === 'letter' ? ' · 书信' : ''}
        <br />{record.anchor}
      </p>)}
    </div> : null}
    {!notes.length && !attribution ? <p className="v2-muted">本版未标注需要处理的对白。</p> : notes.map((note) => {
      // 当前文字重新定位，避免未保存编辑后仍跳到旧偏移；不做模糊高亮。
      const start = content.indexOf(note.anchor)
      const exact = start >= 0 && content.indexOf(note.anchor, start + 1) < 0
      return <section className="v2-review-issue" key={note.id}>
        <h4>{note.id} · {note.speaker} → {note.addressee}</h4>
        <blockquote>{note.anchor}</blockquote>
        {onLocate && exact ? <Button size="sm" variant="ghost" icon={<LocateFixed size={14} />} onClick={() => onLocate(note.anchor)}>定位原句</Button> : null}
        {!exact ? <p className="v2-muted">原句已变化或不唯一，需按语境定位。</p> : null}
        <p><strong>发言任务：</strong>{note.intent}</p>
        <p><strong>潜台词与隐瞒：</strong>{note.subtext}</p>
        <p><strong>知情与揭示边界：</strong>{note.knowledge_boundary}</p>
        {note.delivery ? <p><strong>可选表达建议：</strong>{note.delivery}</p> : null}
        {note.source ? <p className="v2-muted">上游依据：{note.source}</p> : null}
      </section>
    })}
  </details>
}

export function exportDialogueNotes(artifact: Artifact): string {
  const review = artifact.review
  if (review?.kind !== 'dialogue' && !review?.attribution) return ''
  return '\n\n## 对白批注（工作资料，不属于正文）\n\n' +
    (review?.dialogue_status === 'needs_review' ? '改稿后待复核，旧意图仅供参考。\n\n' : '') +
    (review?.dialogue_source ? `来源：场景稿 r${review.dialogue_source.revision}\n\n` : '') +
    (review?.dialogue_notes || []).map((note) => `### ${note.id} · ${note.speaker} → ${note.addressee}\n\n原句：${note.anchor}\n\n发言任务：${note.intent}\n\n潜台词：${note.subtext}\n\n信息边界：${note.knowledge_boundary}\n\n可选建议：${note.delivery || '无'}\n\n依据：${note.source || '见上游稿件'}`).join('\n\n') +
    (review?.attribution ? '\n\n### 版本绑定的归属记录\n\n```json\n' + JSON.stringify(review.attribution, null, 2) + '\n```' : '')
}

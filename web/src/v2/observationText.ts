export interface ObservationBlock {
  start: number
  kind: 'paragraph' | 'heading' | 'item' | 'quote' | 'code' | 'separator'
  text: string
  marker?: string
}

// 仅用于观察窗口排版：不回写日志、不参与稿件解析，也不把模型文本当 HTML。
export function splitObservationText(text: string, streaming: boolean): ObservationBlock[] {
  const blocks: ObservationBlock[] = []
  let pending: ObservationBlock | undefined
  let fence: { marker: string; length: number } | undefined
  let offset = 0
  const flush = () => {
    if (pending) blocks.push({ ...pending, text: pending.text.replace(/\r?\n$/, '') })
    pending = undefined
  }
  const append = (raw: string, kind: 'paragraph' | 'code') => {
    if (!pending) pending = { start: offset, kind, text: '' }
    pending.text += raw
  }
  for (const raw of text.match(/[^\n]*(?:\n|$)/g) || []) {
    if (!raw) continue
    const line = raw.replace(/\r?\n$/, '')
    const trimmed = line.trim()
    const complete = raw.endsWith('\n') || !streaming
    const fenceMatch = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line)
    if (fence) {
      append(raw, 'code')
      // 围栏内的标题、列表和分隔线均是原文；围栏跨流片接收时也不能提前闭合。
      if (complete && fenceMatch && fenceMatch[1][0] === fence.marker && fenceMatch[1].length >= fence.length && !fenceMatch[2].trim()) {
        flush(); fence = undefined
      }
    } else if (complete && fenceMatch) {
      flush()
      fence = { marker: fenceMatch[1][0], length: fenceMatch[1].length }
      append(raw, 'code')
    } else if (!trimmed && complete) {
      flush()
    } else if (!complete) {
      // 未结束的最后一行立即显示，等换行或调用结束再识别语法，避免半个分隔符误切正文。
      append(raw, 'paragraph')
    } else if (/^(?:-{3,}|\*{3,}|_{3,}|={3,}|─{3,}|━{3,}|(?:-[ \t]+){2,}-|(?:\*[ \t]+){2,}\*|(?:_[ \t]+){2,}_)$/.test(trimmed)) {
      flush()
      blocks.push({ start: offset, kind: 'separator', text: line })
    } else {
      const heading = /^ {0,3}#{1,6}[ \t]+(\S.*)$/.exec(line)
      const boldHeading = /^\*\*([^\n]{1,100})\*\*([：:]?)$/.exec(trimmed)
      const item = /^[ \t]*(?:([-+*•])[ \t]+|((?:\d{1,6}[.)])(?=[ \t])|\d{1,6}、|[一二三四五六七八九十百]{1,6}[、．]|[（(][一二三四五六七八九十百\d]{1,6}[)）])[ \t]*)(\S.*)$/.exec(line)
      const quote = /^ {0,3}>[ \t]?(.*)$/.exec(line)
      if (heading || boldHeading || /^【[^【】\n]{1,80}】$/.test(trimmed)) {
        flush()
        blocks.push({ start: offset, kind: 'heading', text: heading?.[1] || (boldHeading ? boldHeading[1] + boldHeading[2] : trimmed) })
      } else if (item) {
        flush()
        blocks.push({ start: offset, kind: 'item', text: item[3], marker: item[1] || item[2] })
      } else if (quote) {
        flush()
        blocks.push({ start: offset, kind: 'quote', text: quote[1] })
      } else append(raw, 'paragraph')
    }
    offset += raw.length
  }
  flush()
  return blocks
}

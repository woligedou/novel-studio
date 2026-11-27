import type { MemoryEntry } from '../v2/api'

export function MemoryTiming({ entry }: { entry: MemoryEntry }) {
  const s = entry.semantics
  const labels: Record<string,string> = { opening_background:'开篇已成立', earlier_event:'此前发生', narrated_event:'本章发生', author_setting:'作者设定', source_chapter:'本章披露', by_opening:'开篇前获知', in_source:'本章获知', prior_revealed_here:'本章披露此前所知' }
  const attitudes:Record<string,string>={heard:'仅听到',believes:'相信',disbelieves:'不信',suspects:'怀疑',knows:'知道',explicit_unknown:'明确不知'}
  return <p>{s ? [s.nature === 'cognition' ? `人物认知 · ${entry.holder}` : '作者事实', labels[s.established], labels[s.disclosed], s.acquired && labels[s.acquired], s.channel,s.attitude && attitudes[s.attitude]].filter(Boolean).join(' · ') : '时点与归属尚待核对'}</p>
}

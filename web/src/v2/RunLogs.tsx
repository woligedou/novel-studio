import { useCallback, useEffect, useRef, useState } from 'react'
import { Download, RefreshCw } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Select } from '../components/ui'
import { downloadMarkdown } from '../lib/download'
import { useWorkspace } from '../workspace'
import { ALL_ROLES, ALL_NODES, STATUS, v2, type Log } from './api'
import { LegacyDraftArchive } from './LegacyDraftArchive'

function logTitle(log: Log) {
  if (/^srun[_-]/.test(log.run_id)) return log.node_id === 'voice' ? '角色声线样本' : '文风候选样本'
  const name = ALL_ROLES.find((n) => n.id === log.node_id)?.name || log.node_id
  if (log.system_prompt.startsWith('【上位答疑】')) return `${name} · 上位答复`
  if (log.output.trim().startsWith('【向上提问】') || /"kind"\s*:\s*"upstream_question"/.test(log.output)) return `${name} · 向上提问`
  if (log.prompt.includes('【本次上位答疑｜')) return `${name} · 答疑后续写`
  return name
}

export function RunLogs() {
  const { project, chapter } = useWorkspace()
  const [scope, setScope] = useState('chapter')
  const [node, setNode] = useState('')
  const [status, setStatus] = useState('')
  const [logs, setLogs] = useState<Log[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [selected, setSelected] = useState('')
  const requestSequence = useRef(0)
  const load = useCallback(async () => {
    const sequence = ++requestSequence.current
    setBusy(true); setError('')
    try { const data = await v2.logs({ project_id: scope === 'all' ? '' : project?.id || '', chapter_id: scope === 'chapter' ? chapter?.id || '' : '', node_id: node, status }); if (sequence === requestSequence.current) setLogs(data.logs) }
    catch (err) { if (sequence === requestSequence.current) setError(errorMessage(err)) } finally { if (sequence === requestSequence.current) setBusy(false) }
  }, [scope, project?.id, chapter?.id, node, status])
  useEffect(() => { setLogs([]); void load(); return () => { requestSequence.current++ } }, [load])
  const current = logs.find((l) => l.id === selected) || logs[0]
  const exportRange = `# 运行日志（有限范围）\n\n范围：当前筛选最近最多 500 条，本次 ${logs.length} 条；不是全部历史日志。\n记录时间：${logs[logs.length - 1]?.created_at || '无'} 至 ${logs[0]?.created_at || '无'}\n\n---\n\n`
  return <main className="v2-page" aria-label="运行日志">
    <div className="v2-page-head"><div><h1>运行日志</h1><p>实际请求、输入版本、上游返回的推理内容、输出与失败原因。</p></div>
      <div className="v2-actions"><Button icon={<RefreshCw size={15} />} disabled={busy} onClick={() => void load()}>刷新日志</Button><Button icon={<Download size={15} />} disabled={busy || !logs.length} onClick={() => downloadMarkdown('六阶成文-运行日志.md', exportRange + logs.map((l) => `# ${l.created_at} · ${l.node_id} · ${l.status}\n\n运行：${l.run_id}\n模型：${l.provider_name} / ${l.model}\n输入稿：${l.input_artifact_ids?.join(', ')}\n耗时：${l.elapsed_seconds}秒\n\n## 系统指令\n${l.system_prompt}\n\n## 输入\n${l.prompt}\n\n## 上游推理内容或摘要\n${l.reasoning || '接口未返回'}\n\n## 输出\n${l.output}\n\n## 错误\n${l.error || '无'}\n`).join('\n---\n'))}>导出筛选结果</Button></div></div>
    <div className="v2-log-filters"><Select aria-label="日志范围" value={scope} onChange={(e) => setScope(e.target.value)}><option value="chapter">当前章节</option><option value="project">当前作品</option><option value="all">全部作品</option></Select>
      <Select aria-label="日志稿位" value={node} onChange={(e) => { setNode(e.target.value); if (e.target.value && !ALL_NODES.some((n) => n.id === e.target.value) && scope === 'chapter') setScope(project ? 'project' : 'all') }}><option value="">全部岗位</option>{ALL_ROLES.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</Select>
      <Select aria-label="日志状态" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部状态</option>{['running', 'completed', 'failed', 'paused', 'cancelled'].map((s) => <option key={s} value={s}>{STATUS[s]}</option>)}</Select><span className="v2-muted">当前筛选最近最多 500 条，本次 {logs.length} 条；导出仅含此范围</span></div>
    {project && chapter ? <div className="v2-actions"><LegacyDraftArchive key={`${project.id}:${chapter.id}`} pid={project.id} cid={chapter.id} chapterNumber={chapter.number} /></div> : null}
    {error ? <Callout tone="error" title="读取日志失败">{error}</Callout> : null}
    <div className="v2-logs-grid"><section className="v2-card v2-log-list" aria-label="日志列表">{!logs.length ? <div className="v2-empty" role="status"><h2>{busy ? '正在读取日志…' : error ? '日志暂时无法读取' : '当前范围还没有记录'}</h2><p>{busy ? '正在获取所选范围的实际运行记录。' : error ? '请检查后台连接后点击刷新日志。' : '在六阶画布运行节点，或调整上方筛选范围。'}</p></div> : logs.map((log) => <button key={log.id} type="button" className={`v2-log-item ${current?.id === log.id ? 'is-active' : ''}`} onClick={() => setSelected(log.id)}>
      <span><strong>{logTitle(log)}</strong><span className={`v2-state ${log.status}`}>{STATUS[log.status] || log.status}</span></span><small>{log.provider_name} · {log.model}</small><small>{new Date(log.created_at).toLocaleString()} · {Number(log.elapsed_seconds || 0).toFixed(1)} 秒</small></button>)}</section>
      <section className="v2-card v2-log-detail">{current ? <><h2>{logTitle(current)} · {STATUS[current.status] || current.status}</h2><p className="v2-muted v2-wrap">运行 {current.run_id}<br />输入稿：{current.input_artifact_ids?.join(' / ') || '作品规划与章计划'}<br />用量：{current.usage ? JSON.stringify(current.usage) : '上游未报告，不估造 token 和费用'}</p>
        {current.error ? <Callout tone="error" title="运行错误">{current.error}</Callout> : null}
        <details><summary>上游推理内容 / 摘要</summary><pre className="v2-prose">{current.reasoning || '此日志没有上游提供的推理内容。'}</pre></details>
        {[['系统指令', current.system_prompt], ['实际输入', current.prompt], ['完整输出', current.output]].map(([title, text]) => <details key={title} open={title === '完整输出'}><summary>{title}</summary><pre className="v2-prose">{text || '（无）'}</pre></details>)}</> : <p className="v2-muted">选择一条日志查看详情。</p>}</section>
    </div>
  </main>
}

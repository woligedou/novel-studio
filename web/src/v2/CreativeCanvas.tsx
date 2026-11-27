import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ReactFlow, ReactFlowProvider, Background, Controls, MiniMap, Handle, Position, useNodesState, useEdgesState, useReactFlow, MarkerType, type NodeProps, type Node, type Edge, type Connection, type Viewport } from '@xyflow/react'
import { ArrowRight, BrainCircuit, Check, Download, FileText, Play, Save, Settings2, Square, Workflow as WorkflowIcon, Scan, LayoutGrid, FastForward } from 'lucide-react'
import '@xyflow/react/dist/style.css'
import { errorMessage } from '../api'
import { Button, Callout, Field, Input, Modal, Textarea } from '../components/ui'
import { useWorkspace } from '../workspace'
import { countWords } from '../lib/format'
import { downloadMarkdown } from '../lib/download'
import { ALL_NODES, STAGES, STATUS, latestArtifacts, v2, type Artifact, type Graph, type GraphEdge, type NodeId, type Review, type Routes, type Settings, type Workflow } from './api'
import { ConsultationRecords } from './ConsultationRecords'
import { SampleLibrary } from './SampleLibrary'
import { RunRecovery } from './RunRecovery'
import { DialogueNotes, exportDialogueNotes } from './DialogueNotes'
import { ModelObservation } from './ModelObservation'

type DraftNode = Node<{ id: NodeId; active: boolean; artifact?: Artifact; running: boolean; route?: string; problem?: string }, 'draft'>
function DraftCard({ data }: NodeProps<DraftNode>) {
  const meta = ALL_NODES.find((n) => n.id === data.id)!
  const rank = STAGES.findIndex((n) => n.id === data.id)
  const auxiliary = rank < 0
  const invalid = data.artifact?.review?.valid === false
  const status = data.running ? '运行中' : data.artifact?.stale ? '需重做' : invalid ? '审阅无效' : data.artifact ? '有稿件' : '待运行'
  return <div className={`v2-node ${data.active ? 'is-active' : ''} ${auxiliary ? 'is-aux' : ''}`} data-testid={`node-${data.id}`}>
    {data.id !== 'skeleton' ? <Handle type="target" id={data.id === 'judge' ? 'report' : 'draft'} position={Position.Left} className={data.id === 'judge' ? 'report-handle' : ''} /> : null}
    {data.id === 'final' ? <Handle type="target" id="report" position={Position.Top} className="report-handle" /> : null}
    <div className="v2-node-top"><span className="v2-node-index">{auxiliary ? data.id === 'actor' ? 'A' : 'J' : `0${rank + 1}`}</span><span className={`v2-state ${data.running ? 'running' : data.artifact?.stale ? 'paused' : invalid ? 'failed' : data.artifact ? 'completed' : ''}`}>{status}</span></div>
    <h3>{meta.name}</h3><p>{meta.subtitle}</p>
    <div className="v2-node-meta">{data.artifact ? `r${data.artifact.revision} · ${countWords(data.artifact.content)} 字` : '点击查看职责与输入'}</div>
    <div className="v2-node-route" title={data.route}>{data.route || '尚未分配模型'}</div>
    {data.artifact?.mode === 'demo' ? <span className="v2-demo-tag">演示样本 · 非 AI 创作</span> : null}
    <Handle type="source" id={auxiliary ? 'report' : 'draft'} position={Position.Right} className={auxiliary ? 'report-handle' : ''} />
  </div>
}
const nodeTypes = { draft: DraftCard }
const blockingSeverity = new Set(['blocking', 'critical', 'major', 'high', 'error', 'severe'])
const completionLabels: Record<string, string> = { continuity: '前文与章末衔接', events: '关键事件与因果', constraints: '作者锁定与设定', knowledge: '人物认知与视角', style: '叙述与人物声线' }
function parsedReview(artifact?: Artifact): Review | null {
  if (artifact?.node_id !== 'actor' && artifact?.node_id !== 'judge') return null
  if (artifact?.review && typeof artifact.review === 'object') return artifact.review
  if (!artifact) return null
  try { const parsed = JSON.parse(artifact.content.replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '')); return Array.isArray(parsed.issues) ? parsed : null } catch { return null }
}

function CanvasBody() {
  const { project, chapter, dirty: chapterDirty, updateDraft, setView, notify, progressTarget } = useWorkspace()
  const pid = project?.id, cid = chapter?.id
  const destination = progressTarget && progressTarget.projectId === pid && progressTarget.target.chapter_id === cid && progressTarget.target.view === 'canvas' ? progressTarget.target : null
  const requestedNode = ALL_NODES.find((node) => node.id === destination?.node_id)?.id || 'skeleton'
  const [workflow, setWorkflow] = useState<Workflow | null>(null)
  const wfRef = useRef<Workflow | null>(null)
  const contextKey = `${pid}/${cid}`
  const contextRef = useRef(contextKey); contextRef.current = contextKey
  const [nodes, setNodes, onNodesChange] = useNodesState<DraftNode>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([])
  const flow = useReactFlow<DraftNode>()
  const [selectedNode, setSelectedNode] = useState<NodeId>('skeleton')
  const [selectedVersion, setSelectedVersion] = useState('')
  const [text, setText] = useState('')
  const outputRef = useRef<HTMLTextAreaElement>(null)
  const [pane, setPane] = useState<'output' | 'input' | 'diff'>('output')
  const [busy, setBusy] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [routes, setRoutes] = useState<Routes>({})
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [samplesOpen, setSamplesOpen] = useState(false)
  const [observationOpen, setObservationOpen] = useState(false)
  const [settings, setSettings] = useState<Settings | null>(null)
  const [decision, setDecision] = useState<Record<number, string>>({})
  const [customDecision, setCustomDecision] = useState<Record<number, string>>({})
  const [reason, setReason] = useState('')
  const [retryInstruction, setRetryInstruction] = useState('')
  const current = useMemo(() => latestArtifacts(workflow), [workflow])
  const history = (workflow?.artifacts || []).filter((a) => a.node_id === selectedNode).sort((a, b) => b.revision - a.revision)
  const artifact = history.find((a) => a.id === selectedVersion) || history[0]
  const edited = text !== (artifact?.content || '')
  const settingsEdited = !!workflow && !!settings && JSON.stringify(settings) !== JSON.stringify(workflow.settings)
  const decisionEdited = !!reason.trim() || Object.keys(decision).length > 0 || Object.values(customDecision).some((value) => value.trim())
  const retryEdited = !!retryInstruction.trim()
  const activeRun = (workflow?.runs || []).find((r) => r.status === 'running' || r.status === 'cancel_requested')
  // The API orders by timestamp then insertion order; timestamps can tie within a second.
  const lastRun = workflow?.runs[workflow.runs.length - 1]
  useEffect(() => { setRetryInstruction('') }, [pid, cid, lastRun?.id])
  const applyWorkflow = useCallback((next: Workflow | null) => { wfRef.current = next; setWorkflow(next) }, [])
  useEffect(() => {
    if (!edited && !settingsEdited && !decisionEdited && !retryEdited) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const navigation = (event: Event) => { if (!window.confirm('画布中有未保存的稿件、创作约束或作者决定。离开将丢弃这些编辑，确定离开？')) event.preventDefault() }
    window.addEventListener('beforeunload', warn); window.addEventListener('novel-v2-navigation', navigation)
    return () => { window.removeEventListener('beforeunload', warn); window.removeEventListener('novel-v2-navigation', navigation) }
  }, [edited, settingsEdited, decisionEdited, retryEdited])
  useEffect(() => {
    if (!pid || !cid) { applyWorkflow(null); return }
    let cancelled = false
    setLoading(true); setBusy(''); setSettings(null); setError(''); setSelectedNode(requestedNode); setSelectedVersion(''); setText(''); setWorkflow(null); wfRef.current = null
    Promise.all([v2.workflow(pid, cid), v2.providers()]).then(([wf, models]) => {
      if (cancelled) return
      applyWorkflow(wf); setSettings(wf.settings); setRoutes(models.routes)
      setNodes(wf.graph.nodes.map((n) => ({ ...n, type: 'draft', data: { id: n.id, active: n.id === requestedNode, running: false } })))
      setEdges(wf.graph.edges.map((e) => ({ ...e, sourceHandle: e.sourceHandle || (e.source === 'actor' || e.source === 'judge' ? 'report' : 'draft'), targetHandle: e.targetHandle || (e.target === 'judge' || e.source === 'judge' ? 'report' : 'draft') })))
      requestAnimationFrame(() => { if (wf.revision === 0 && wf.artifacts.length === 0) void flow.fitView({ padding: 0.13 }); else void flow.setViewport(wf.graph.viewport || { x: 20, y: 80, zoom: 0.6 }) })
    }).catch((err) => { if (!cancelled) setError(errorMessage(err)) }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [pid, cid, requestedNode, applyWorkflow, setNodes, setEdges])
  useEffect(() => {
    if (!workflow || !destination) return
    if (['style', 'voice', 'samples'].includes(destination.material || '')) setSamplesOpen(true)
    if (['settings', 'constraints'].includes(destination.material || '')) setSettingsOpen(true)
  }, [!!workflow, destination])
  useEffect(() => { setText(artifact?.content || ''); setDecision({}); setCustomDecision({}); setReason('') }, [artifact?.id])
  useEffect(() => {
    setNodes((existing) => existing.map((n) => ({ ...n, selected: n.id === selectedNode, data: { id: n.id as NodeId, active: n.id === selectedNode, artifact: current[n.id as NodeId], route: routes[n.id as NodeId]?.model, running: activeRun?.current_node === n.id || (!activeRun?.current_node && activeRun?.node_id === n.id) } })))
  }, [current, selectedNode, routes, activeRun?.id, activeRun?.current_node, activeRun?.status, setNodes])
  useEffect(() => {
    if (!pid || !cid || !activeRun) return
    let cancelled = false, pending = false
    const timer = window.setInterval(() => {
      if (pending) return
      pending = true
      v2.workflow(pid, cid).then((next) => { if (!cancelled) { applyWorkflow(next); setError('') } }).catch((err) => { if (!cancelled) setError('读取运行状态失败：' + errorMessage(err) + '。后台运行不会因此被取消。') }).finally(() => { pending = false })
    }, 1500)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [pid, cid, activeRun?.id, applyWorkflow])
  const selectNode = (id: NodeId) => {
    if ((edited || decisionEdited) && !window.confirm('当前稿件或作者决定尚未保存，切换稿位会丢弃编辑。确定切换？')) return
    setSelectedNode(id); setSelectedVersion(''); setPane(!current[id] && workflow?.input_handoffs?.[id]?.source_nodes.length ? 'input' : 'output'); setText(current[id]?.content || ''); setDecision({}); setCustomDecision({}); setReason('')
  }
  const graphSnapshot = (overrides?: Partial<Graph>): Graph => ({
    nodes: flow.getNodes().map((n) => ({ id: n.id as NodeId, position: n.position })),
    edges: flow.getEdges().map((e) => ({ id: e.id, source: e.source, target: e.target, sourceHandle: e.sourceHandle, targetHandle: e.targetHandle })),
    viewport: flow.getViewport(), ...overrides,
  })
  const saveGraph = async (graph: Graph) => {
    if (!pid || !cid || !wfRef.current || busy) return
    const key = contextRef.current
    setBusy('layout'); setError('')
    try { const next = await v2.saveWorkflow(pid, cid, { expected_revision: wfRef.current.revision, graph }); if (contextRef.current === key) applyWorkflow(next) }
    catch (err) {
      if (contextRef.current !== key) return
      setError('画布未保存：' + errorMessage(err))
      const previous = wfRef.current?.graph
      if (previous) { setNodes((existing) => existing.map((n) => ({ ...n, position: previous.nodes.find((p) => p.id === n.id)?.position || n.position }))); setEdges(previous.edges) }
    } finally { if (contextRef.current === key) setBusy('') }
  }
  const validConnection = (connection: Connection | GraphEdge) => {
    if (!connection.source || !connection.target || connection.source === connection.target) return false
    const kind = connection.sourceHandle || 'draft', targetKind = connection.targetHandle || 'draft'
    if (kind !== targetKind) return false
    if (connection.target === 'skeleton') return false
    if (edges.some((e) => e.source === connection.source && e.target === connection.target && e.targetHandle === connection.targetHandle)) return false
    const src = STAGES.findIndex((n) => n.id === connection.source), dest = STAGES.findIndex((n) => n.id === connection.target)
    if (kind === 'draft' && src >= 0 && dest >= 0 && dest !== src + 1) return false
    if (kind === 'report' && !((connection.source === 'actor' && connection.target === 'judge') || (connection.source === 'judge' && connection.target === 'final'))) return false
    return true
  }
  const onConnect = (connection: Connection) => {
    if (!validConnection(connection) || busy || activeRun) return
    const edge = { ...connection, id: `edge-${connection.source}-${connection.target}-${connection.targetHandle}` }
    setEdges((existing) => [...existing, edge]); void saveGraph(graphSnapshot({ edges: [...flow.getEdges(), edge] }))
  }
  const run = async (sequence: boolean, target: NodeId = selectedNode, automatic = false, instruction = '') => {
    if (!pid || !cid || !workflow || busy || activeRun || edited || decisionEdited || chapterDirty || settingsEdited || (retryEdited && !instruction.trim())) return
    setBusy('run'); setError('')
    const key = contextRef.current
    try { const result = automatic ? await v2.autoRun(pid, cid) : await v2.run(pid, cid, target, sequence, instruction); target = result.run.node_id; const next = await v2.workflow(pid, cid); if (contextRef.current === key) { applyWorkflow(next); setSelectedNode(target); setSelectedVersion(''); setPane('output'); setText(latestArtifacts(next)[target]?.content || ''); setDecision({}); setCustomDecision({}); setReason(''); setRetryInstruction('') } }
    catch (err) { if (contextRef.current === key) setError(errorMessage(err)) } finally { if (contextRef.current === key) setBusy('') }
  }
  const saveText = async () => {
    if (!pid || !cid || !workflow) return
    const key = contextRef.current
    setBusy('text'); setError('')
    try { const next = await v2.artifact(pid, cid, { node_id: selectedNode, content: text, expected_revision: workflow.revision, ...(artifact ? { source_artifact_id: artifact.id } : {}) }); if (contextRef.current !== key) return; applyWorkflow(next); setSelectedVersion(''); notify('success', '新稿位版本已保存，依赖旧稿的下游将需要重做。') }
    catch (err) { if (contextRef.current === key) setError(errorMessage(err)) } finally { if (contextRef.current === key) setBusy('') }
  }
  const recoverFinal = async () => {
    if (!pid || !cid || !workflow || !lastRun || busy || activeRun || edited || decisionEdited || chapterDirty || settingsEdited || retryEdited) return
    const key = contextRef.current
    setBusy('recover'); setError('')
    try {
      const next = await v2.recoverFinal(pid, cid, lastRun.id, workflow.revision)
      if (contextRef.current !== key) return
      applyWorkflow(next); setSelectedNode('final'); setSelectedVersion(''); setPane('output'); setText(latestArtifacts(next).final?.content || '')
      notify('success', '已从保留响应恢复正文候选，未调用模型，尚未签收。')
    } catch (err) { if (contextRef.current === key) setError(errorMessage(err)) } finally { if (contextRef.current === key) setBusy('') }
  }
  const meta = ALL_NODES.find((n) => n.id === selectedNode)!
  const nodeName = (id: string) => ALL_NODES.find((n) => n.id === id)?.name || id
  const automaticStart = workflow?.automatic_start
  const automaticStatus = activeRun ? `正在运行${nodeName(activeRun.current_node || activeRun.node_id)}` : !automaticStart ? '读取接续位置…' : automaticStart.complete ? '最新有效定稿已完成' : automaticStart.blocked ? '待作者处理裁判问题' : automaticStart.anchor ? `接续${nodeName(automaticStart.anchor.node_id)} r${automaticStart.anchor.revision} · 下一步：${nodeName(automaticStart.node_id!)}` : '尚无有效稿件 · 从骨架稿开始'
  // parents 仅解释所选历史版本；nextInputs 使用后端实时交接单，首次下游尚无稿件也能展示。
  // 二者合并会让“骨架已有输出，演进输入却为空”或旧版本被误交接的问题再次出现。
  const parents = (artifact?.parent_ids || []).map((id) => workflow?.artifacts.find((a) => a.id === id)).filter((a): a is Artifact => !!a)
  const handoff = workflow?.input_handoffs?.[selectedNode]
  const nextInputs = (handoff?.artifact_ids || []).map((id) => workflow?.artifacts.find((a) => a.id === id)).filter((a): a is Artifact => !!a)
  const stageIndex = STAGES.findIndex((stage) => stage.id === selectedNode)
  const nextStage = stageIndex >= 0 ? STAGES[stageIndex + 1] : undefined
  const canHandoff = !!nextStage && !!artifact && artifact.id === current[selectedNode]?.id && !artifact.stale && !!workflow?.input_handoffs?.[nextStage.id]?.ready
  const review = parsedReview(artifact)
  const decided = (workflow?.decisions || []).filter((d) => d.artifact_id === artifact?.id)
  const blocking = (review?.issues || []).map((issue, index) => ({ issue, index })).filter(({ issue }) => blockingSeverity.has((issue.severity || '').trim().toLowerCase()))
  const issueChoices = blocking.flatMap(({ index }, issueIndex) => {
    const selected = decision[index]
    const choice = selected === '__custom__' ? customDecision[index]?.trim() : selected
    return choice ? [{ issue_index: issueIndex, choice, reason }] : []
  })
  const decoratedEdges = edges.map((e) => ({ ...e, animated: !!activeRun && e.target === activeRun.current_node, style: { stroke: e.sourceHandle === 'report' ? '#a87738' : '#5c857e', strokeWidth: 1.7, strokeDasharray: e.sourceHandle === 'report' ? '5 5' : undefined }, markerEnd: { type: MarkerType.ArrowClosed, color: e.sourceHandle === 'report' ? '#a87738' : '#5c857e' } }))
  if (!chapter || !project) return <main className="v2-canvas-empty"><WorkflowIcon size={30} /><h1>从一章开始六阶成文</h1><p>请先选择作品和章节。每章都有独立画布、稿件版本和运行历史。</p></main>
  return <main className="v2-studio" aria-label="六阶成文画布">
    <div className="v2-studio-head"><div><h1>六阶成文 <span>第 {chapter.number} 章 · {chapter.title || '未命名'}</span></h1></div>
      <div className="v2-actions"><span className="v2-muted">{busy === 'layout' ? '保存布局…' : workflow ? `画布 r${workflow.revision} · 已保存` : '读取中…'}</span>
        <Button size="sm" variant="primary" icon={<FastForward size={15} />} onClick={() => void run(true, selectedNode, true)} disabled={!automaticStart || automaticStart.complete || automaticStart.blocked || !!busy || !!activeRun || chapterDirty || edited || decisionEdited || settingsEdited || retryEdited} title={automaticStart?.reason || automaticStatus}>全自动启动</Button>
        <Button size="sm" onClick={() => setSamplesOpen(true)} disabled={!workflow || !!busy || !!activeRun || edited || settingsEdited}>文风与声线样本</Button>
        <Button size="sm" icon={<BrainCircuit size={15} />} onClick={() => setObservationOpen(true)} disabled={!workflow}>模型思考</Button>
        <Button size="sm" icon={<Settings2 size={15} />} onClick={() => setSettingsOpen(true)} disabled={!workflow || !!busy}>创作约束与样本</Button>
        <Button size="sm" icon={<Download size={15} />} disabled={!workflow?.artifacts.length} onClick={() => downloadMarkdown(`第${chapter.number}章-六阶稿件.md`, (workflow?.artifacts || []).map((a) => `# ${ALL_NODES.find((n) => n.id === a.node_id)?.name} r${a.revision}\n\n时间：${a.created_at}\n模型：${a.model}；模式：${a.mode}；${a.stale ? '已过期' : '当前输入链'}\n来源：${a.parent_ids.join(', ') || '作品与章计划'}\n\n${a.content}${exportDialogueNotes(a)}`).join('\n\n---\n\n'))}>导出稿件</Button></div></div>
    <div className="v2-canvas-notice"><span className="v2-live-dot" /><span>决策优先级：骨架 ＞ 演进 ＞ 场景 ＞ 修辞 ＞ 声线 ＞ 定稿。下位可向上位提问，作者决定最高。</span><button type="button" onClick={() => setView('models')}>配置模型 →</button></div>
    <div className="v2-auto-status" role="status" aria-label="全自动接续状态"><span>{automaticStatus}</span>{automaticStart?.blocked && !activeRun ? <Button size="sm" variant="ghost" onClick={() => selectNode('judge')}>处理裁判问题</Button> : <span className="v2-muted">本次预算 {workflow?.settings.max_calls ?? 8} 次 · 全自动跳过骨架暂停</span>}</div>
    {error ? <div className="v2-inline-error" role="alert">{error}<button type="button" onClick={() => { setError(''); if (pid && cid) void v2.workflow(pid, cid).then(applyWorkflow).catch((e) => setError(errorMessage(e))) }}>刷新状态</button></div> : null}
    {chapterDirty ? <div className="v2-inline-error">编辑器中有未保存草稿，请先保存，再运行创作节点。<button type="button" onClick={() => setView('write')}>返回编辑器</button></div> : null}
    <div className="v2-studio-body"><section className="v2-flow" aria-label="无限画布" onKeyUp={(event) => {
      const node = (event.target as HTMLElement).closest<HTMLElement>('.react-flow__node')
      if (!node) return
      if ((event.key === 'Enter' || event.key === ' ') && node.dataset.id) selectNode(node.dataset.id as NodeId)
      if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) void saveGraph(graphSnapshot())
    }}>
      <div className="v2-canvas-tools"><Button size="sm" icon={<Scan size={14} />} onClick={() => { void flow.fitView({ padding: 0.15 }) }}>总览</Button>
        <Button size="sm" icon={<LayoutGrid size={14} />} disabled={!!busy || !!activeRun || !workflow} onClick={() => {
          const positions: Record<string, { x: number; y: number }> = { skeleton: { x: 40, y: 40 }, action: { x: 340, y: 40 }, scene: { x: 640, y: 40 }, rhetoric: { x: 40, y: 340 }, voice: { x: 340, y: 340 }, final: { x: 640, y: 340 }, actor: { x: 340, y: 640 }, judge: { x: 640, y: 640 } }
          setNodes((existing) => existing.map((node) => ({ ...node, position: positions[node.id] })))
          void saveGraph(graphSnapshot({ nodes: nodes.map((node) => ({ id: node.id as NodeId, position: positions[node.id] })) })).then(() => flow.fitView({ padding: 0.15 }))
        }}>自动排列</Button></div>
      {loading ? <div className="v2-flow-loading">正在读取工作流…</div> : null}
      <ReactFlow nodes={nodes} edges={decoratedEdges} nodeTypes={nodeTypes} onNodesChange={onNodesChange} onEdgesChange={onEdgesChange} onNodeClick={(_e, n) => selectNode(n.id as NodeId)}
        onNodeDragStop={() => void saveGraph(graphSnapshot())} onMoveEnd={(event, viewport: Viewport) => { if (event && !busy && !activeRun) void saveGraph(graphSnapshot({ viewport })) }}
        onConnect={onConnect} isValidConnection={validConnection} nodesConnectable={!busy && !activeRun} nodesDraggable={!busy && !activeRun}
        onEdgesDelete={(deleted) => { void saveGraph(graphSnapshot({ edges: flow.getEdges().filter((e) => !deleted.some((d) => d.id === e.id)) })) }}
        deleteKeyCode={activeRun || busy ? null : 'Delete'} minZoom={0.15} maxZoom={1.8} defaultViewport={{ x: 15, y: 65, zoom: 0.6 }} proOptions={{ hideAttribution: true }}>
        <Background gap={22} color="#d5d9d0" /><Controls showInteractive={false} /><MiniMap nodeColor={(n) => n.id === 'actor' || n.id === 'judge' ? '#b38d52' : '#527d72'} pannable zoomable />
      </ReactFlow><div className="v2-canvas-legend"><span>实线 · 稿件</span><span>虚线 · 审阅意见</span><span>拖动画布平移 · 滚轮缩放 · 拖动端口连线</span></div>
    </section>
    <aside className="v2-inspector" aria-label="稿位阅读与编辑">
      <div className="v2-inspector-head"><div><h2>{meta.name}</h2></div><span className={`v2-state ${artifact?.stale ? 'paused' : activeRun?.current_node === selectedNode ? 'running' : artifact ? 'completed' : ''}`}>{artifact?.stale ? '上游已变更' : artifact ? `r${artifact.revision}` : '尚无输出'}</span></div>
      <div className="v2-stage-picker"><label htmlFor="v2-node-picker">选择稿位</label><select id="v2-node-picker" className="select" value={selectedNode} disabled={loading || !workflow} onChange={(e) => selectNode(e.target.value as NodeId)}>{ALL_NODES.map((n, i) => <option key={n.id} value={n.id}>{i < 6 ? `${i + 1}. ` : ''}{n.name}</option>)}</select><Button size="sm" variant="ghost" onClick={() => { void flow.fitView({ nodes: [{ id: selectedNode }], padding: 0.4, maxZoom: 0.95 }) }}>定位</Button></div>
      <p className="v2-stage-description">{meta.description}</p>
      {handoff?.source_nodes.length ? <p className="v2-stage-description" role="status">{handoff.ready ? `稿件输入已就绪：${nextInputs.map((item) => `${nodeName(item.node_id)} r${item.revision}`).join('、')}` : '稿件输入待补齐或更新，详见输入稿。'}</p> : null}
      <div className="v2-run-buttons"><Button variant="primary" size="sm" icon={<Play size={14} />} onClick={() => void run(false)} disabled={!!busy || !!activeRun || chapterDirty || edited || decisionEdited || settingsEdited || retryEdited || !workflow}>运行{meta.name}</Button>
        {STAGES.some((n) => n.id === selectedNode) ? <Button size="sm" onClick={() => void run(true)} disabled={!!busy || !!activeRun || chapterDirty || edited || decisionEdited || settingsEdited || retryEdited || !workflow}>从此运行后续</Button> : null}
        {nextStage && artifact ? <Button size="sm" icon={<ArrowRight size={14} />} onClick={() => void run(false, nextStage.id)} disabled={!canHandoff || !!busy || !!activeRun || chapterDirty || edited || decisionEdited || settingsEdited || retryEdited} title="使用最新有效稿件运行下一稿位">交给{nextStage.name}</Button> : null}
        {activeRun ? <Button variant="danger" size="sm" icon={<Square size={12} />} disabled={busy === 'cancel' || activeRun.cancel_requested} onClick={() => {
          const key = contextRef.current
          setBusy('cancel'); void v2.cancel(pid!, cid!, activeRun.id).then(() => v2.workflow(pid!, cid!)).then((next) => { if (contextRef.current === key) applyWorkflow(next) }).catch((err) => { if (contextRef.current === key) setError(errorMessage(err)) }).finally(() => { if (contextRef.current === key) setBusy('') })
        }}>{activeRun.cancel_requested ? '等待当前请求结束' : '停止运行'}</Button> : null}</div>
      {activeRun || lastRun ? <div className={`v2-run-status ${lastRun?.status === 'failed' ? 'has-error' : ''}`} role="status">{activeRun ? <><span className="v2-live-dot" />{ALL_NODES.find((n) => n.id === activeRun.current_node)?.name || '节点'}运行中，已调用 {activeRun.calls} 次。关闭页面不会停止后台任务。</> : <>{STATUS[lastRun!.status] || lastRun!.status} · 本次调用 {lastRun!.calls} 次{lastRun!.error ? ` · ${lastRun!.error}` : ''}</>}</div> : null}
      <ConsultationRecords title="本次运行的向上提问" records={(activeRun || lastRun)?.call_details?.flatMap((call) => call.consultation ? [call.consultation] : []) || []} />
      <div className="v2-history-row"><label htmlFor="v2-version">稿位版本</label><select id="v2-version" className="select" value={artifact?.id || ''} onChange={(e) => { if ((edited || decisionEdited) && !window.confirm('放弃未保存的稿件或作者决定，并切换版本？')) return; setSelectedVersion(e.target.value) }}><option value="" disabled>尚无版本</option>{history.map((a) => <option key={a.id} value={a.id}>r{a.revision}{a.stale ? ' · 过期' : ''} · {a.mode === 'demo' ? '演示' : a.mode === 'manual' ? '人工' : a.model} · {new Date(a.created_at).toLocaleTimeString()}</option>)}</select></div>
      <div className="v2-pane-tabs" role="tablist" aria-label="稿件查看方式">{[['output', '本层文字'], ['input', '输入稿'], ['diff', '前后对照']].map(([value, label]) => <button type="button" role="tab" aria-selected={pane === value} key={value} onClick={() => setPane(value as typeof pane)}>{label}</button>)}</div>
      <div className="v2-inspector-content">
        {!activeRun && lastRun?.error && ['failed', 'paused'].includes(lastRun.status) ? <RunRecovery key={`${pid}/${cid}/${lastRun.id}`} pid={pid!} cid={cid!} run={lastRun} disabled={!!busy || chapterDirty || edited || decisionEdited || settingsEdited} instruction={retryInstruction} onInstructionChange={setRetryInstruction} onRetry={() => void run(false, lastRun.current_node || lastRun.node_id, false, retryInstruction)} onRecover={() => void recoverFinal()} /> : null}
        {selectedNode === 'final' && (!current.judge || current.judge.stale || current.judge.review?.valid !== true) ? <Callout tone="warn" title="当前没有有效的裁判意见">画布接有裁判时，请先完成裁判节点。主动断开辅助审阅或人工保存终稿，不等于通过 AI 审阅，更不代表作者已签收。</Callout> : null}
        {artifact?.mode === 'demo' ? <Callout tone="warn" title="本地演示 · 非真实 AI 创作">用于验证流转、版本和页面，不用于评判小说质量。</Callout> : null}
        {artifact?.stale ? <Callout tone="warn" title="这份稿件的输入已变化">保留供阅读与比较；重新运行前序节点后，才能用于有效后续生成。</Callout> : null}
        {pane === 'output' ? <>
          <ConsultationRecords title="稿件采用的上位答疑" records={artifact?.review?.consultations || []} />
          <DialogueNotes review={artifact?.review} content={text} edited={edited} onLocate={(anchor) => {
            const start = text.indexOf(anchor), output = outputRef.current
            if (start < 0 || !output) return
            output.focus(); output.setSelectionRange(start, start + anchor.length); output.scrollIntoView({ block: 'center' })
          }} />
          {artifact?.review?.memory_audit?.status === 'author_override' ? <Callout tone="warn" title="作者授权越过记忆审查">此产出未完成全部记忆核对，请人工复核。</Callout> : null}
          {artifact?.review?.recovery ? <p className="v2-muted">此候选从此前保留的模型响应恢复；正文原样保留，本次未调用模型，仍待作者验收。</p> : null}
          {artifact?.review?.kind === 'completion' ? <details className="v2-review" aria-label="定稿核对记录"><summary>定稿核对记录 · 模型自检，待作者复核</summary>
            {(artifact.review.checks || []).map((check) => <section className="v2-review-issue" key={check.item}><h4>{completionLabels[check.item] || check.item} · {check.status === 'not_applicable' ? '不适用' : '已核对'}</h4><p>{check.note}</p>{(check.evidence_quotes || (check.evidence ? [check.evidence] : [])).map((quote, index) => <blockquote key={index}>{quote}</blockquote>)}</section>)}
            {(artifact.review.decision_coverage || []).map((item, index) => <section className="v2-review-issue" key={item.decision_id}><h4>作者决定落实 {index + 1}</h4><p>{workflow?.decisions?.find((d) => d.id === item.decision_id)?.reason}</p>{(item.evidence_quotes || [item.evidence]).map((quote, position) => <blockquote key={position}>{quote}</blockquote>)}</section>)}
          </details> : null}
          {review ? <div className="v2-review"><h3>{review.summary || '审阅意见'}</h3>{review.valid === false ? <Callout tone="error" title="审阅结果无效">{review.error || '输出结构不完整，不能据此判断通过。'} 请查看原始输出和日志后重新运行。</Callout> : (review.issues || []).length === 0 ? <p>未提出具体问题。这是模型判断，不等于事实已被验证。</p> : (review.issues || []).map((issue, index) => <section key={index} className="v2-review-issue"><h4>{index + 1}. {issue.character ? `${issue.character} · ` : ''}{issue.problem}</h4><p>{issue.location}</p><blockquote>{issue.evidence || '未提供可核查证据，请人工复核'}</blockquote>{issue.suggestion ? <p>建议：{issue.suggestion}</p> : null}{(issue.options || []).map((option) => <label className="v2-option" key={option.id}><input type="radio" name={`issue-${index}`} value={option.id} checked={decision[index] === option.id} onChange={() => setDecision({ ...decision, [index]: option.id })} disabled={!!artifact.stale} /><span><strong>{option.label}</strong><small>{option.change}</small><small>影响：{option.impact || '需作者评估'}</small></span></label>)}</section>)}
            {selectedNode === 'judge' && review.valid !== false ? <>
              {blocking.map(({ issue, index }, issueIndex) => <section key={index} className="v2-review-issue"><h4>重大问题 {issueIndex + 1}：{issue.problem}</h4><p className="v2-muted">{decided.some((d) => d.issue_index === issueIndex) ? '已有作者决定；可再记录补充方案。' : '尚待作者决定，未处理前不能定稿。'}</p><Field label={`问题 ${index + 1} 的自拟方案（可选）`} htmlFor={`v2-custom-${index}`} hint="不采用上面的选项时，可在这里写自己的具体处理方案。"><Textarea id={`v2-custom-${index}`} rows={2} value={customDecision[index] || ''} disabled={!!artifact.stale || !!activeRun} onChange={(e) => { setCustomDecision({ ...customDecision, [index]: e.target.value }); setDecision({ ...decision, [index]: '__custom__' }) }} /></Field></section>)}
              <Field label="作者决定 / 自拟方案" htmlFor="v2-decision" hint="重大问题请逐项选择上方方案或填写自拟方案。此处记录理由；保存不会直接改动正文。"><Textarea id="v2-decision" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></Field><Button size="sm" icon={<Check size={14} />} disabled={!!busy || !!activeRun || !!artifact.stale || !reason.trim() || (blocking.length > 0 && issueChoices.length === 0)} onClick={() => {
                const key = contextRef.current
                setBusy('decision'); void v2.decide(pid!, cid!, { artifact_id: artifact!.id, choice: Object.entries(decision).map(([i, option]) => `问题${Number(i) + 1}:${option}`).join('；') || '作者自拟', reason, ...(issueChoices.length ? { issue_choices: issueChoices } : {}) }).then((next) => { if (contextRef.current !== key) return; applyWorkflow(next); setDecision({}); setCustomDecision({}); setReason(''); notify('success', '作者决定已保存，后续定稿将参考这份决定。') }).catch((err) => { if (contextRef.current === key) setError(errorMessage(err)) }).finally(() => { if (contextRef.current === key) setBusy('') })
              }}>记录作者决定</Button>{decided.map((d) => <p className="v2-saved-decision" key={d.id}>已记录{d.issue_index == null ? '' : ` · 重大问题 ${d.issue_index + 1}`}：{d.choice} · {d.reason}</p>)}</> : null}
          </div> : null}
          <label className="v2-output-label" htmlFor="v2-output">{review ? '完整结构化输出（可编辑为新版本）' : selectedNode === 'action' ? '动作链（可人工编辑）' : '本层完整文字（可人工编辑）'}</label>
          {/* 场次与可选调度仍是普通文本；此处只提示交付格式，不迁移或改写历史稿。 */}
          <textarea ref={outputRef} id="v2-output" className={`v2-output ${selectedNode === 'skeleton' || selectedNode === 'action' ? 'v2-script' : ''}`} value={text} onChange={(e) => setText(e.target.value)} placeholder={selectedNode === 'action' ? '场次 S1｜开场状态｜本场任务\n必须继承（注明来源）\nA1｜承接 → 触发与目标 → 动作 → 反应 → 调整 → 结果与衔接\n知情变化；按需补关键调度、信息边界、表现建议' : `运行${meta.name}后，完整输出会保留在这里。也可以手动输入，保存为稿位版本。`} readOnly={!!activeRun || !!busy} />
        </> : pane === 'input' ? <div aria-label="本次运行的输入稿">
          <h3>本次运行将使用的输入</h3>
          {!handoff ? <Callout tone="warn" title="输入清单尚未就绪">请刷新状态，取得后台的当前输入版本。</Callout> : handoff.source_nodes.length === 0 ? <><h3>作品规划与章计划</h3><pre className="v2-prose">{project.premise}\n\n{project.outline}\n\n{chapter.plan}</pre></> : <>
            {handoff.missing_nodes.length ? <Callout tone="warn" title="缺少上游稿件">{handoff.missing_nodes.map(nodeName).join('、')}</Callout> : null}
            {handoff.stale_nodes.length ? <Callout tone="warn" title="上游稿件需更新">{handoff.stale_nodes.map(nodeName).join('、')}</Callout> : null}
            {handoff.empty_nodes.length ? <Callout tone="warn" title="上游稿件为空">{handoff.empty_nodes.map(nodeName).join('、')}</Callout> : null}
            {nextInputs.map((input) => <section key={input.id} data-input-artifact={input.id}><h3>{nodeName(input.node_id)} · r{input.revision}{input.stale ? ' · 过期，不可用于运行' : ''}</h3><pre className="v2-prose">{input.content}</pre><DialogueNotes review={input.review} content={input.node_id === 'scene' && selectedNode === 'voice' ? current.rhetoric?.content || input.content : input.content} /></section>)}
          </>}
          <p className="v2-muted">上游保存后自动接入；完整请求中的设定、前文和约束可在运行日志查看。</p>
          {artifact ? <details aria-label="所选版本的历史输入"><summary>所选版本 r{artifact.revision} 的历史输入</summary>{parents.length ? parents.map((parent) => <section key={parent.id}><h3>{nodeName(parent.node_id)} · r{parent.revision}</h3><pre className="v2-prose">{parent.content}</pre></section>) : <p className="v2-muted">该版本未记录上游稿件。</p>}</details> : null}
        </div> : <div className="v2-comparison"><p className="v2-muted">对照所选稿件生成时的历史输入；下次运行使用的最新版本见“输入稿”。</p><div><section><h3>历史输入稿</h3><pre className="v2-prose">{parents.filter((p) => STAGES.some((s) => s.id === p.node_id)).map((p) => p.content).join('\n\n') || (artifact ? '作品规划与章计划' : '尚无稿件版本；待运行输入见“输入稿”。')}</pre></section><section><h3>本层输出</h3><pre className="v2-prose">{artifact?.content || '尚无输出'}</pre></section></div></div>}
      </div>
      <div className="v2-inspector-foot"><span>{countWords(text)} 字{edited ? ' · 未保存编辑' : ''}</span><div className="v2-actions"><Button size="sm" icon={<Save size={14} />} disabled={!edited || !text.trim() || !!busy || !!activeRun} onClick={() => void saveText()}>保存新版本</Button>
        {selectedNode === 'final' ? <Button variant="primary" size="sm" icon={<FileText size={14} />} disabled={!artifact || !!artifact.stale || edited || chapterDirty || !!busy || !!activeRun} onClick={() => { updateDraft({ content: artifact!.content }, artifact!.id === current.final?.id ? artifact!.id : undefined); setView('write'); notify('success', '最终候选已放入编辑器草稿，尚未保存或签收。请阅读后保存、检查与人工验收。') }}>放入编辑器草稿</Button> : null}</div></div>
    </aside></div>
    <Modal open={settingsOpen} onOpenChange={setSettingsOpen} title="创作约束与样本" size="lg" description="这些内容会进入每次节点调用。设置只影响后续运行；既有稿件保留。" footer={<><Button onClick={() => { setSettings(workflow?.settings || null); setSettingsOpen(false) }}>取消编辑</Button><Button variant="primary" disabled={!!busy || !!activeRun || !settingsEdited} loading={busy === 'settings'} onClick={() => {
      if (!workflow || !settings) return
      const key = contextRef.current
      setBusy('settings'); void v2.saveWorkflow(pid!, cid!, { expected_revision: workflow.revision, settings }).then((next) => { if (contextRef.current !== key) return; applyWorkflow(next); setSettings(next.settings); setSettingsOpen(false); notify('success', '创作约束已保存。') }).catch((err) => { if (contextRef.current === key) setError(errorMessage(err)) }).finally(() => { if (contextRef.current === key) setBusy('') })
    }}>保存创作约束</Button></>}>
      {settings ? <div className="v2-fields">
        <Field label="本次创作指令" htmlFor="v2-instruction"><Textarea id="v2-instruction" rows={3} value={settings.instruction || ''} onChange={(e) => setSettings({ ...settings, instruction: e.target.value })} placeholder="例如：先试写雨夜借宿这一场，不跳到第二天，保持克制的修仙长生叙事。" /></Field>
        <Field label="作者锁定的剧情 / 事实" htmlFor="v2-locked"><Textarea id="v2-locked" rows={3} value={settings.locked_facts || ''} onChange={(e) => setSettings({ ...settings, locked_facts: e.target.value })} placeholder="不可擅自修改的事件、角色关系、结果。裁判发现冲突时应提供方案，由你决定。" /></Field>
        <Field label="总体叙述文风参考" htmlFor="v2-style" hint="可粘贴自己的样本；不要求角色都用同一种声线。"><Textarea id="v2-style" rows={4} value={settings.style_sample || ''} onChange={(e) => setSettings({ ...settings, style_sample: e.target.value })} /></Field>
        <Field label="角色声线样本" htmlFor="v2-voices" hint="按角色写身份、所知、关系、说话方式与例句；不要仅设置口头禅。"><Textarea id="v2-voices" rows={4} value={settings.voice_samples || ''} onChange={(e) => setSettings({ ...settings, voice_samples: e.target.value })} /></Field>
        <label className="v2-check"><input type="checkbox" checked={settings.pause_after_skeleton} onChange={(e) => setSettings({ ...settings, pause_after_skeleton: e.target.checked })} />骨架完成后暂停，先由作者确认方向（安全默认，可调整）</label>
        <Field label="单次运行调用预算（含答疑）" htmlFor="v2-max-calls" hint="1–32 次，默认 8 次；提问、上位答复、续写各计一次，失败尝试也计入。每个稿位最多两轮答疑。"><Input id="v2-max-calls" type="number" min={1} max={32} value={settings.max_calls} onChange={(e) => setSettings({ ...settings, max_calls: Number(e.target.value) })} /></Field>
        <Field label="模型上下文窗口（token）" htmlFor="v2-context-tokens" hint="0 表示容量未知；填写已核实的容量后，按保守输入估算加输出预留在调用前拦截超限。"><Input id="v2-context-tokens" type="number" min={0} max={2000000} value={settings.context_window_tokens || 0} onChange={(e) => setSettings({ ...settings, context_window_tokens: Number(e.target.value) })} /></Field>
        <Field label="单次输出上限（token）" htmlFor="v2-output-tokens" hint="0 沿用接口默认；配置窗口而此处为 0 时，预留并请求 8192。上限需与当前模型兼容，截断响应仍不会当作完整稿。"><Input id="v2-output-tokens" type="number" min={0} max={128000} value={settings.max_output_tokens || 0} onChange={(e) => setSettings({ ...settings, max_output_tokens: Number(e.target.value) })} /></Field>
      </div> : null}
    </Modal>
    <SampleLibrary open={samplesOpen} onClose={() => setSamplesOpen(false)} onSelected={async () => { const key = contextRef.current; const next = await v2.workflow(pid!, cid!); if (contextRef.current === key) { applyWorkflow(next); setSettings(next.settings) } }} />
    <ModelObservation key={contextKey} open={observationOpen} onOpenChange={setObservationOpen} pid={pid!} cid={cid!} runs={workflow?.runs || []} onCancel={async (observedRun) => {
      const key = contextRef.current
      await v2.cancel(pid!, cid!, observedRun.id)
      const next = await v2.workflow(pid!, cid!)
      if (contextRef.current === key) applyWorkflow(next)
    }} />
  </main>
}
export function CreativeCanvas() { return <ReactFlowProvider><CanvasBody /></ReactFlowProvider> }

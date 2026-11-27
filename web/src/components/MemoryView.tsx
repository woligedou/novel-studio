import { useEffect, useMemo, useRef, useState } from 'react'
import { errorMessage } from '../api'
import { v2, type AgentMemoryState, type MemoryBaseline } from '../v2/api'
import { LongMemoryPanel } from '../v2/LongMemoryPanel'
import { Brain, Plus, RefreshCw, ShieldQuestion, UserRound } from 'lucide-react'
import { useWorkspace } from '../workspace'
import { Badge, Button, Callout, EmptyState, Select, Spinner } from './ui'
import {
  composeFactSummary,
  coverageEntries,
  coverageLabel,
  displayValue,
} from '../lib/format'

const FIELD_LABELS: Record<string, string> = {
  ref: '引用',
  summary: '摘要',
  belief: '角色认知',
  fact: '事实',
  content: '内容',
  description: '描述',
  status: '状态',
  chapter: '章节',
  holder: '持有者',
  visible_props: '可见属性',
  type: '类型',
  name: '名称',
  subject: '主体',
  predicate: '谓词',
  relation: '关系',
  object: '对象',
  entity: '实体',
  attribute: '属性名',
  value: '值',
  source: '来源',
  created_at: '创建时间',
  updated_at: '更新时间',
  chapter_id: '章节 ID',
  id: 'ID',
  kind: '类型',
  channel: '获取渠道',
  story_time: '故事时间',
  participants: '参与者',
  props: '属性',
}

const PRIMARY_FIELDS = ['summary', 'fact', 'content', 'description', 'belief', 'name', 'title']

function MemoryRecord({ record }: { record: Record<string, unknown> }) {
  const entries = useMemo(() => Object.entries(record), [record])
  const primaryKey = PRIMARY_FIELDS.find((key) => {
    const value = record[key]
    return typeof value === 'string' && value.trim().length > 0
  })
  const primary = primaryKey ? record[primaryKey] : null
  const composed = !primary ? composeFactSummary(record) : ''
  const primaryText = primary ? displayValue(primary) : composed
  const structuredKeys = ['subject', 'predicate', 'relation', 'object', 'entity', 'attribute', 'value']
  const rest = entries.filter(
    ([key, value]) =>
      key !== primaryKey &&
      value != null &&
      value !== '' &&
      key !== 'visible_props' &&
      !Array.isArray(value) &&
      !(composed && structuredKeys.includes(key)),
  )
  const visibleProps = record.visible_props
  const props = Array.isArray(record.props) ? record.props : []

  return (
    <li className="data-item">
      <div className="data-item-head">
        {record.ref ? <Badge tone="neutral">{String(record.ref)}</Badge> : null}
        {record.status ? <Badge tone="info">{String(record.status)}</Badge> : null}
        {record.chapter != null ? <Badge tone="neutral">第 {String(record.chapter)} 章</Badge> : null}
      </div>
      {primaryText ? <p className="data-summary">{primaryText}</p> : null}
      {!primaryText ? (
        <p className="data-empty">无正文摘要（后端仅返回结构化字段）</p>
      ) : null}
      {props.length > 0 ? (
        <p className="data-props">
          属性：
          {props.map((prop) => (
            <Badge key={String(prop)} tone="neutral">
              {String(prop)}
            </Badge>
          ))}
        </p>
      ) : null}
      {rest.length > 0 ? (
        <dl className="data-kv">
          {rest.map(([key, value]) => (
            <div key={key} style={{ display: 'contents' }}>
              <dt>{FIELD_LABELS[key] ?? key}</dt>
              <dd>{displayValue(value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {visibleProps != null ? (
        <details className="visible-props">
          <summary>可见属性</summary>
          <pre className="issue-payload">{displayValue(visibleProps)}</pre>
        </details>
      ) : null}
    </li>
  )
}

export function MemoryView() {
  const {
    project,
    chapters,
    projectLoading,
    memory,
    memoryState,
    memoryError,
    memoryHolder,
    memoryChapter,
    setMemoryHolder,
    setMemoryChapter,
    refreshMemory,
    setView,
  } = useWorkspace()
  const [baselines, setBaselines] = useState<MemoryBaseline[]>([])
  const [baselineError, setBaselineError] = useState('')
  const [agentMemory, setAgentMemory] = useState<AgentMemoryState | null>(null)
  const [ruleTitle, setRuleTitle] = useState('')
  const [ruleContent, setRuleContent] = useState('')
  const [ruleTriggers, setRuleTriggers] = useState('')
  const [agentMemoryError, setAgentMemoryError] = useState('')
  const [agentMemoryLoading, setAgentMemoryLoading] = useState(false)
  const [savingRule, setSavingRule] = useState(false)
  const [refreshVersion, setRefreshVersion] = useState(0)
  const ruleSaveSeq = useRef(0)
  // Bot 内嵌面板不改变主导航 view；由真正挂载的记忆页触发读取及筛选刷新。
  useEffect(() => { if (project) void refreshMemory() }, [project, refreshMemory])
  useEffect(() => {
    let cancelled = false
    setBaselines([]); setBaselineError('')
    if (project) void v2.steward(project.id).then((next) => { if (!cancelled) setBaselines(next.memories) }).catch((err) => { if (!cancelled) setBaselineError(errorMessage(err)) })
    return () => { cancelled = true }
  }, [project?.id, project?.world_revision, memoryState, refreshVersion])
  useEffect(() => {
    let cancelled = false
    setAgentMemory(null); setAgentMemoryError('')
    setAgentMemoryLoading(!!project)
    if (project) void v2.agentMemory(project.id).then((next) => { if (!cancelled) setAgentMemory(next) }).catch((err) => { if (!cancelled) setAgentMemoryError(errorMessage(err)) }).finally(() => { if (!cancelled) setAgentMemoryLoading(false) })
    return () => { cancelled = true }
  }, [project?.id, refreshVersion])
  useEffect(() => {
    setRuleTitle(''); setRuleContent(''); setRuleTriggers(''); setSavingRule(false)
    return () => { ruleSaveSeq.current++ }
  }, [project?.id])

  const characterOptions = useMemo(() => {
    return [...new Map([...(memory?.characters || []), ...(project?.characters || [])].map((c) => [c.id, c])).values()]
  }, [memory, project])

  if (!project) {
    return (
      <section className="pane pane-center" aria-label="记忆视图">
        <div className="pane-scroll">
          <div style={{ maxWidth: 560, margin: '0 auto', padding: '48px 24px' }}>
            {projectLoading ? (
              <Spinner label="正在载入作品…" />
            ) : (
              <EmptyState icon={<Brain size={20} />} title="还没有作品">
                选择一个作品后，可以按作者或角色视角查看已签收章节产生的记忆。
              </EmptyState>
            )}
          </div>
        </div>
      </section>
    )
  }

  const isGod = memoryHolder === 'god'
  const holderName = isGod
    ? '作者（全知）'
    : (characterOptions.find((item) => item.id === memoryHolder)?.name ?? '角色')
  const saveRule = async () => {
    if (!project || savingRule || !ruleTitle.trim() || !ruleContent.trim()) return
    const seq = ++ruleSaveSeq.current
    setSavingRule(true); setAgentMemoryError('')
    try {
      const next = await v2.saveAgentMemoryRule(project.id, { title: ruleTitle, content: ruleContent, triggers: ruleTriggers.split(/[,，\n]/).map((v) => v.trim()).filter(Boolean) })
      // 保存可在切换作品后完成；旧响应不能覆盖新作品的规则和输入框。
      if (seq !== ruleSaveSeq.current) return
      setAgentMemory(next); setRuleTitle(''); setRuleContent(''); setRuleTriggers('')
    } catch (error) { if (seq === ruleSaveSeq.current) setAgentMemoryError(errorMessage(error)) } finally { if (seq === ruleSaveSeq.current) setSavingRule(false) }
  }

  return (
    <section className="pane pane-center" aria-label="记忆视图">
      <div className="plan-scroll">
        <div className="plan-sheet">
          <div className="view-head">
            <div>
              <h2 className="view-title">记忆资料</h2>
              <p className="view-sub">
                已确认的语义记忆与签收后的规则记录。
              </p>
            </div>
            <Button size="sm" onClick={() => setView('steward')}>返回 Bot</Button>
            <Button
              size="sm"
              variant="secondary"
              icon={<RefreshCw size={14} />}
              onClick={() => { setRefreshVersion((value) => value + 1); void refreshMemory() }}
              disabled={memoryState === 'loading'}
            >
              刷新记忆
            </Button>
          </div>

          <div className="memory-toolbar">
            <label className="field-inline" htmlFor="memory-holder">
              <UserRound size={14} aria-hidden="true" />
              视角
            </label>
            <select
              id="memory-holder"
              className="select"
              value={memoryHolder}
              onChange={(event) => {
                // 角色视角会卸载作者确认清单，切换前也须询问未提交的候选编辑。
                if (window.dispatchEvent(new Event('novel-v2-navigation', { cancelable: true }))) setMemoryHolder(event.target.value)
              }}
            >
              <option value="god">作者（全知）</option>
              {characterOptions.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name || item.id}
                </option>
              ))}
            </select>

            <label className="field-inline" htmlFor="memory-chapter">
              章节时点
            </label>
            <Select
              id="memory-chapter"
              value={memoryChapter == null ? '' : String(memoryChapter)}
              onChange={(event) =>
                setMemoryChapter(event.target.value === '' ? null : Number(event.target.value))
              }
            >
              <option value="">最新已签收</option>
              <option value="0">故事开始前 · 初始记忆</option>
              {chapters.map((item) => (
                <option key={item.id} value={item.number}>
                  第 {item.number} 章 · {item.title || '未命名章节'}
                </option>
              ))}
            </Select>

            <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <Badge tone="neutral">世界 r{memory?.world_revision ?? project.world_revision}</Badge>
              {memory?.chapter != null ? <Badge tone="neutral">第 {memory.chapter} 章</Badge> : null}
              <Badge tone={isGod ? 'primary' : 'info'}>{holderName}</Badge>
              {memory ? <Badge tone={memory.readiness === 'ready' ? 'ok' : 'warn'}>规则库：{memory.readiness}</Badge> : null}
            </span>
          </div>

          <p className="memory-note">
            {isGod
              ? '作者视角（全知）：显示世界事实与事件。角色认知仍保留在「记忆单元」中，可切换角色查看。'
              : `角色视角：只显示「${holderName}」可见或相信的内容；作者私有信息不会暴露在这里。`}
          </p>

          <LongMemoryPanel pid={project.id} holder={memoryHolder} chapter={memoryChapter} refreshVersion={refreshVersion} onChanged={() => setRefreshVersion((value) => value + 1)} />

          <section className="v2-card" aria-label="已确认的语义记忆" style={{ marginBottom: 20 }}>
            <h3>初始与章节记忆（作者已确认）</h3>
            {baselineError ? <Callout tone="error" title="语义记忆读取失败">{baselineError}</Callout> : !baselines.length ? <p>尚未建立初始记忆。请前往“Bot”，生成并确认候选。</p> : baselines.filter((m) => memoryChapter == null || m.chapter_number <= memoryChapter).map((m) => <div className="v2-topic" key={m.id}>
              <strong>{m.kind === 'initial' ? '故事开始前 · 初始记忆' : `第${m.chapter_number}章后`} · {m.valid ? '有效' : '已过期，不用于写作'}</strong>
              {m.entries.filter((e) => isGod || e.holder === memoryHolder).map((e, i) => <p key={i}><small>{e.holder === 'author' ? '作者事实' : characterOptions.find((c) => c.id === e.holder)?.name || e.holder} · {{ known: '已知', unknown: '明确不知', belief: '角色信念' }[e.state]}</small><br /><span>{e.text}</span></p>)}
            </div>)}
            <p className="v2-muted">候选管理和确认在“Bot”；以下为独立的旧版规则库检查，不把 AI 整理结果冒充为检查通过。</p>
          </section>

          <section className="v2-card" aria-label="Agent 记忆库" style={{ marginBottom: 20 }}>
            <h3>Agent 记忆库 · 规则与查询记录</h3>
            <p className="v2-muted">与旧角色记忆体分开。规则按任务时点供岗位查询；工作记录绑定任务，不自动变成正式人物认知。</p>
            {agentMemoryError ? <Callout tone="error" title="Agent 记忆读取或保存失败">{agentMemoryError}</Callout> : null}
            {agentMemoryLoading ? <Spinner label="正在读取 Agent 规则与查询记录…" /> : null}
            <div className="v2-form-grid">
              <label className="field"><span className="field-label">规则名称</span><input className="input" value={ruleTitle} onChange={(e) => setRuleTitle(e.target.value)} /></label>
              <label className="field"><span className="field-label">触发词（逗号分隔；留空表示始终生效）</span><input className="input" value={ruleTriggers} onChange={(e) => setRuleTriggers(e.target.value)} /></label>
              <label className="field" style={{ gridColumn: '1 / -1' }}><span className="field-label">小说规则正文</span><textarea className="textarea" rows={3} value={ruleContent} onChange={(e) => setRuleContent(e.target.value)} /></label>
            </div>
            <Button size="sm" variant="primary" icon={<Plus size={14} />} disabled={savingRule || !ruleTitle.trim() || !ruleContent.trim()} onClick={() => void saveRule()}>{savingRule ? '保存中' : '添加规则'}</Button>
            <div className="data-list" style={{ marginTop: 12 }}>
              {(agentMemory?.entries || []).filter((item) => item.kind === 'rule').map((rule) => <article className="data-item" key={rule.id}><div className="data-item-head"><strong>{rule.title}</strong><Badge tone={rule.status === 'active' ? 'ok' : 'neutral'}>{rule.status === 'active' ? '生效' : '已停用'}</Badge><Badge tone="neutral">r{rule.revision}</Badge>{rule.triggers.length ? <Badge tone="info">{rule.triggers.join('、')}</Badge> : null}</div><p className="data-summary">{rule.content}</p></article>)}
              {!agentMemoryLoading && !agentMemoryError && !agentMemory?.entries.some((item) => item.kind === 'rule') ? <p className="section-sub">还没有小说规则。新增规则会保留版本历史。</p> : null}
            </div>
            <h4>最近的 Agent 实际工具活动</h4>
            {!agentMemory?.events.length ? !agentMemoryLoading && !agentMemoryError ? <p className="section-sub">尚无 Agent 查询记录。</p> : null : <ul className="data-list">{agentMemory.events.map((event) => <li className="data-item" key={event.id}><div className="data-item-head"><Badge tone="info">{event.role}</Badge><Badge tone="neutral">{event.tool}</Badge><span>{event.created_at}</span></div><p className="data-summary">{JSON.stringify(event.arguments)} → {JSON.stringify(event.result)}</p></li>)}</ul>}
          </section>

          {memoryState === 'loading' ? (
            <div style={{ padding: '28px 0' }}>
              <Spinner label="正在读取记忆…" />
            </div>
          ) : memoryState === 'error' ? (
            <Callout
              tone="error"
              title="记忆读取失败"
              action={
                <Button size="sm" variant="secondary" onClick={() => void refreshMemory()}>
                  重试
                </Button>
              }
            >
              {memoryError}
            </Callout>
          ) : !memory ? (
            <EmptyState compact icon={<ShieldQuestion size={18} />} title="暂无记忆数据">
              请先签收至少一个章节，再回到这里检查。
            </EmptyState>
          ) : (
            <>
              <h3>规则库检查（独立于上方语义记忆）</h3>
              <div className="memory-stats">
                <div className="stat">
                  <span className="stat-label">已签收事实</span>
                  <span className="stat-value">{memory.facts.length}</span>
                </div>
                <div className="stat">
                  <span className="stat-label">事件</span>
                  <span className="stat-value">{memory.events.length}</span>
                </div>
                <div className="stat">
                  <span className="stat-label">记忆单元</span>
                  <span className="stat-value">{memory.units.length}</span>
                </div>
                <div className="stat">
                  <span className="stat-label">当前时点</span>
                  <span className="stat-value" style={{ fontSize: 13 }}>
                    {memory.chapter != null ? `第 ${memory.chapter} 章` : '最新已签收'}
                  </span>
                </div>
              </div>

              {memory.empty ? (
                <Callout tone="info" title={memory.empty_reason === 'no_character_records' ? '该角色尚无旧规则库记录' : '规则库在该时点没有可见条目'}>
                  {memory.empty_reason === 'no_character_records'
                    ? '角色已存在于作品资料，但尚未产生对应的旧规则库认知记录。上方已确认的语义记忆仍可按该角色查看；这里为空不代表角色明确不知。'
                    : '可能尚无签收章节或结构化标注；不代表上方已确认的初始记忆为空。'}
                </Callout>
              ) : null}

              {coverageEntries(memory.coverage).length > 0 ? (
                <div className="card" style={{ marginBottom: 12 }}>
                  <div className="card-head">
                    <h3 className="card-title">覆盖情况</h3>
                  </div>
                  <div className="coverage-grid">
                    {coverageEntries(memory.coverage).map(([key, value]) => (
                      <div className="coverage-cell" key={key}>
                        <span className="coverage-key" title={key}>{coverageLabel(key)}</span>
                        <span className="coverage-value">{displayValue(value)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              {!isGod ? (
                <Callout tone="info" title="角色视角说明">
                  角色认知位于「记忆单元」，包含 ref / summary / belief / visible_props / status。作者私有事实不会出现在角色视角。
                </Callout>
              ) : null}

              <div className="memory-grid" style={{ marginTop: 12 }}>
                <section className="card">
                  <div className="card-head">
                    <h3 className="card-title">事实</h3>
                    <Badge tone="neutral">{memory.facts.length}</Badge>
                  </div>
                  {memory.facts.length === 0 ? (
                    <p className="section-sub">没有可见事实。</p>
                  ) : (
                    <ul className="data-list">
                      {memory.facts.map((record, index) => (
                        <MemoryRecord key={`fact-${index}`} record={record} />
                      ))}
                    </ul>
                  )}
                </section>

                <section className="card">
                  <div className="card-head">
                    <h3 className="card-title">事件</h3>
                    <Badge tone="neutral">{memory.events.length}</Badge>
                  </div>
                  {memory.events.length === 0 ? (
                    <p className="section-sub">没有可见事件。</p>
                  ) : (
                    <ul className="data-list">
                      {memory.events.map((record, index) => (
                        <MemoryRecord key={`event-${index}`} record={record} />
                      ))}
                    </ul>
                  )}
                </section>

                <section className="card span-2">
                  <div className="card-head">
                    <h3 className="card-title">
                      <Brain size={15} aria-hidden="true" />
                      记忆单元 / 角色认知
                    </h3>
                    <Badge tone="neutral">{memory.units.length}</Badge>
                  </div>
                  <p className="card-desc">
                    此处展示旧规则库的角色认知单元，包含引用、摘要、角色信念、可见属性与可用状态。岗位确认的角色认知见上方语义记忆。
                  </p>
                  {memory.units.length === 0 ? (
                    <p className="section-sub">没有与当前视角/时点匹配的记忆单元。</p>
                  ) : (
                    <ul className="data-list">
                      {memory.units.map((unit, index) => (
                        <MemoryRecord key={`unit-${index}`} record={unit} />
                      ))}
                    </ul>
                  )}
                </section>
              </div>

              <div className="memory-foot">
                此区为规则检查结果，不代表模型已审查全文。
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  )
}

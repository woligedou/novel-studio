import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Info,
  ScanSearch,
  ShieldCheck,
} from 'lucide-react'
import { useWorkspace } from '../workspace'
import {
  Badge,
  Button,
  Callout,
  EmptyState,
  Field,
} from './ui'
import {
  checkIsStale,
  commitGate,
  countWords,
  coverageEntries,
  coverageLabel,
  displayValue,
  formatTime,
  issueCounts,
  prettyPayload,
  severityLabel,
  shortHash,
  verdictMeta,
} from '../lib/format'

type PanelTab = 'plan' | 'check'

export function RightPanel({
  onOpenCommit,
}: {
  onOpenCommit: () => void
}) {
  const {
    project,
    chapter,
    draft,
    dirty,
    saveState,
    check,
    checkRunning,
    checkError,
    updateDraft,
    saveChapter,
    runCheck,
  } = useWorkspace()

  const [tab, setTab] = useState<PanelTab>('plan')

  const counts = useMemo(() => issueCounts(check), [check])
  const gate = commitGate(check)
  const stale = Boolean(check) && checkIsStale(check, chapter, project)
  const planWords = countWords(draft?.plan ?? '')

  if (!chapter || !draft) {
    return (
      <aside className="pane pane-right" aria-label="章节辅助面板">
        <div className="panel-head">
          <div className="panel-tabs" role="tablist" aria-label="章节辅助">
            <span className="panel-tab" aria-selected="false">章计划</span>
            <span className="panel-tab" aria-selected="false">检查与签收</span>
          </div>
        </div>
        <div className="panel-body">
          <EmptyState compact title="未打开章节" icon={<Info size={18} />}>
            从左侧选择一个章节后，这里会显示章计划和检查与签收。分阶段正文生成请使用六阶画布。
          </EmptyState>
        </div>
      </aside>
    )
  }

  return (
    <aside className="pane pane-right" aria-label="章节辅助面板">
      <div className="panel-head">
        <div className="panel-tabs" role="tablist" aria-label="章节辅助">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'plan'}
            className="panel-tab"
            onClick={() => setTab('plan')}
          >
            章计划
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'check'}
            className="panel-tab"
            onClick={() => setTab('check')}
          >
            检查与签收
            {counts.error > 0 ? (
              <span className="tab-badge" style={{ background: 'var(--error)' }} aria-label={`${counts.error} 个错误`}>
                {counts.error}
              </span>
            ) : counts.warn > 0 ? (
              <span className="tab-badge" style={{ background: 'var(--warn)' }} aria-label={`${counts.warn} 个警告`}>
                {counts.warn}
              </span>
            ) : null}
          </button>
        </div>
      </div>

      <div className="panel-body" role="tabpanel">
        {tab === 'plan' ? (
          <>
            <section className="section">
              <div className="section-head">
                <h3 className="section-title">本章计划</h3>
                <Badge tone={draft.plan.trim() ? 'primary' : 'neutral'}>{planWords} 字</Badge>
              </div>
              <p className="section-sub">
                章计划与正文一起保存。检查会结合章计划评估覆盖度，签收时会引用当前版本。
              </p>
              <Field label="计划内容" htmlFor="chapter-plan">
                <textarea
                  id="chapter-plan"
                  className="panel-textarea"
                  value={draft.plan}
                  placeholder="本章要推进的事件、人物变化、场景与需要埋伏笔的细节。"
                  onChange={(event) => updateDraft({ plan: event.target.value })}
                />
              </Field>
              <div className="ai-actions">
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<CheckCircle2 size={14} />}
                  loading={saveState === 'saving'}
                  disabled={!dirty}
                  onClick={() => void saveChapter()}
                >
                  保存章节
                </Button>
                <span style={{ color: 'var(--muted)', fontSize: 11.5, alignSelf: 'center' }}>
                  {dirty ? '有未保存修改' : '已同步到当前草稿'}
                </span>
              </div>
            </section>

            <section className="section">
              <div className="section-head">
                <h3 className="section-title">本章绑定</h3>
              </div>
              <dl className="binding-list">
                <dt>revision</dt>
                <dd>r{chapter.revision}</dd>
                <dt>content_hash</dt>
                <dd className="mono" title={chapter.content_hash}>{shortHash(chapter.content_hash)}</dd>
                <dt>状态</dt>
                <dd>{chapter.status === 'committed' ? '已签收' : '草稿'}</dd>
                <dt>检查结果</dt>
                <dd>{check ? `r${check.revision} · ${verdictMeta(check.verdict).label}` : '尚未检查'}</dd>
                <dt>世界版本</dt>
                <dd>r{project?.world_revision ?? '—'}</dd>
              </dl>
            </section>
          </>
        ) : null}

        {tab === 'check' ? (
          <>
            <section className="section">
              <div className="section-head">
                <h3 className="section-title">
                  <ClipboardCheck size={14} aria-hidden="true" />
                  检查
                </h3>
                <div style={{ display: 'flex', gap: 6 }}>
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<ScanSearch size={14} />}
                    loading={checkRunning}
                    disabled={dirty || checkRunning}
                    onClick={() => void runCheck()}
                    title={dirty ? '请先保存，再运行检查' : '基于已保存版本运行检查'}
                  >
                    运行检查
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    icon={<ShieldCheck size={14} />}
                    disabled={dirty || !check}
                    onClick={onOpenCommit}
                    title={dirty ? '请先保存' : !check ? '请先运行检查' : '打开签收确认'}
                  >
                    签收…
                  </Button>
                </div>
              </div>

              {checkError ? (
                <Callout tone="error" title="检查失败">
                  {checkError}
                </Callout>
              ) : null}

              {check ? (
                <>
                  <div className="check-summary">
                    <Badge tone={verdictMeta(check.verdict).tone}>{verdictMeta(check.verdict).label}</Badge>
                    <Badge tone="neutral">r{check.revision}</Badge>
                    <Badge tone="neutral">世界 r{check.world_revision}</Badge>
                    {stale ? <Badge tone="warn">已过期</Badge> : <Badge tone="ok">与当前草稿匹配</Badge>}
                  </div>
                  {stale ? (
                    <Callout tone="warn" title="检查结果已过期">
                      检查基于 r{check.revision}，当前为 r{chapter.revision}。签收会被服务端拒绝；请先重新运行检查。
                    </Callout>
                  ) : null}
                  <div className="issue-counts">
                    <Badge tone={counts.error ? 'error' : 'neutral'}>错误 {counts.error}</Badge>
                    <Badge tone={counts.warn ? 'warn' : 'neutral'}>警告 {counts.warn}</Badge>
                    <Badge tone="info">提示 {counts.info}</Badge>
                    <span className="check-time">创建于 {formatTime(check.created_at)}</span>
                  </div>

                  {coverageEntries(check.coverage).length > 0 ? (
                    <>
                      <h4 className="mini-title">覆盖度</h4>
                      <div className="coverage-grid">
                        {coverageEntries(check.coverage).map(([key, value]) => (
                          <div className="coverage-cell" key={key}>
                            <span className="coverage-key" title={key}>{coverageLabel(key)}</span>
                            <span className="coverage-value">{displayValue(value)}</span>
                          </div>
                        ))}
                      </div>
                    </>
                  ) : (
                    <p className="section-sub">本次检查未返回覆盖度数据。</p>
                  )}

                  <h4 className="mini-title">问题（{check.issues.length}）</h4>
                  {check.issues.length === 0 ? (
                    <p className="section-sub">没有发现问题。</p>
                  ) : (
                    <ul className="issue-list">
                      {check.issues.map((issue, index) => (
                        <li className={`issue sev-${issue.severity}`} key={`${issue.code}-${index}`}>
                          <div className="issue-head">
                            {issue.severity === 'error' ? (
                              <AlertTriangle size={13} style={{ color: 'var(--error)' }} aria-hidden="true" />
                            ) : issue.severity === 'warn' ? (
                              <AlertTriangle size={13} style={{ color: 'var(--warn)' }} aria-hidden="true" />
                            ) : (
                              <Info size={13} style={{ color: 'var(--muted)' }} aria-hidden="true" />
                            )}
                            <Badge
                              tone={issue.severity === 'error' ? 'error' : issue.severity === 'warn' ? 'warn' : 'info'}
                            >
                              {severityLabel(issue.severity)}
                            </Badge>
                            <span className="issue-code">{issue.code}</span>
                          </div>
                          <p className="issue-msg">{issue.message || '（无说明）'}</p>
                          {issue.evidence ? <blockquote className="issue-evidence">{issue.evidence}</blockquote> : null}
                          {issue.payload != null ? (
                            <details>
                              <summary className="issue-payload-toggle">payload</summary>
                              <pre className="issue-payload">{prettyPayload(issue.payload)}</pre>
                            </details>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  )}

                  <div className="commit-gate">
                    {dirty ? (
                      <span>有未保存修改：保存后才能签收。</span>
                    ) : gate === 'blocked' ? (
                      <span style={{ color: 'var(--error)' }}>存在错误级问题，签收会被阻止。</span>
                    ) : gate === 'ack' ? (
                      <span style={{ color: 'var(--warn)' }}>签收需勾选承认问题并填写理由。</span>
                    ) : gate === 'stale' || stale ? (
                      <span style={{ color: 'var(--warn)' }}>检查已过期，请重新运行检查。</span>
                    ) : (
                      <span style={{ color: 'var(--ok)' }}>检查与当前版本匹配，可以签收。</span>
                    )}
                  </div>
                </>
              ) : (
                <EmptyState compact icon={<ClipboardCheck size={18} />} title="尚未运行检查">
                  检查基于已保存正文，签收前必须存在与当前 revision 匹配的检查结果。
                </EmptyState>
              )}
            </section>
          </>
        ) : null}
      </div>
    </aside>
  )
}

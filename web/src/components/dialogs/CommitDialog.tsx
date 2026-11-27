import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, ShieldCheck } from 'lucide-react'
import { newIdempotencyKey, useWorkspace } from '../../workspace'
import { Badge, Button, Callout, Modal } from '../ui'
import {
  checkIsStale,
  commitGate,
  issueCounts,
  shortHash,
  verdictMeta,
} from '../../lib/format'
import { errorMessage } from '../../api'

export function CommitDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { project, chapter, check, commitChapter, notify } = useWorkspace()
  const [acknowledged, setAcknowledged] = useState(false)
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [idempotencyKey, setIdempotencyKey] = useState('')

  useEffect(() => {
    if (!open) return
    setAcknowledged(false)
    setReason('')
    setSubmitting(false)
    setError('')
    setIdempotencyKey(newIdempotencyKey())
  }, [open])

  const counts = useMemo(() => issueCounts(check), [check])
  const gate = commitGate(check)
  const stale = Boolean(check) && checkIsStale(check, chapter, project)
  const ackRequired = gate === 'ack'
  const alreadyCommitted = Boolean(
    chapter &&
      chapter.status === 'committed' &&
      chapter.committed_revision === chapter.revision &&
      !chapter.needs_review,
  )
  const blockedReason = !check
    ? '本章还没有与当前版本匹配的检查结果，请先保存并运行检查。'
    : stale
      ? `检查结果基于 r${check.revision}，当前章节为 r${chapter?.revision ?? '—'}。服务端会拒绝过期签收，请重新运行检查。`
      : alreadyCommitted
        ? '当前版本已经签收。如需再次签收，请先修改正文、保存并重新检查。'
        : gate === 'blocked'
          ? '检查存在错误级问题，签收会被阻止。请先修复问题并重新检查。'
          : ''

  const canSubmit =
    Boolean(check && chapter) &&
    !blockedReason &&
    !submitting &&
    (!ackRequired || (acknowledged && reason.trim().length > 0))

  const submit = async () => {
    if (!check || !chapter || !canSubmit) return
    setSubmitting(true)
    setError('')
    try {
      const result = await commitChapter({
        checkId: check.id,
        acknowledgeInsufficient: ackRequired && acknowledged,
        acknowledgementReason: ackRequired ? reason.trim() : '',
        idempotencyKey,
      })
      const affected =
        result.affected_chapters.length > 0
          ? `受影响后续章节：第 ${result.affected_chapters.join('、')} 章。`
          : '暂无后续章节受影响。'
      notify(
        'success',
        `第 ${result.chapter.number} 章已签收，世界版本更新为 r${result.world_revision}。${affected}`,
      )
      onClose()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
      title="签收本章"
      description={
        chapter
          ? `第 ${chapter.number} 章「${chapter.title || '未命名章节'}」· 只签收与本次检查一致的正文。`
          : '请先打开一个章节。'
      }
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={submitting}>
            取消
          </Button>
          <Button
            variant="primary"
            icon={<ShieldCheck size={15} />}
            loading={submitting}
            disabled={!canSubmit}
            onClick={() => void submit()}
          >
            确认签收
          </Button>
        </>
      }
    >
      {check ? (
        <>
          <div className="check-summary">
            <Badge tone={verdictMeta(check.verdict).tone}>{verdictMeta(check.verdict).label}</Badge>
            <Badge tone="neutral">检查 r{check.revision}</Badge>
            <Badge tone="neutral">世界 r{check.world_revision}</Badge>
            <Badge tone={stale ? 'warn' : 'ok'}>{stale ? '已过期' : '与当前版本匹配'}</Badge>
          </div>

          <div className="issue-counts">
            <Badge tone={counts.error ? 'error' : 'neutral'}>错误 {counts.error}</Badge>
            <Badge tone={counts.warn ? 'warn' : 'neutral'}>警告 {counts.warn}</Badge>
            <Badge tone="info">提示 {counts.info}</Badge>
          </div>

          <dl className="binding-list">
            <dt>章节 revision</dt>
            <dd>r{chapter?.revision ?? '—'}</dd>
            <dt>check_id</dt>
            <dd className="mono">{check.id}</dd>
            <dt>检查内容哈希</dt>
            <dd className="mono" title={check.content_hash}>{shortHash(check.content_hash)}</dd>
            <dt>本次 revision 哈希</dt>
            <dd className="mono" title={chapter?.content_hash}>{shortHash(chapter?.content_hash ?? '')}</dd>
            <dt>幂等键</dt>
            <dd className="mono" title={idempotencyKey}>{shortHash(idempotencyKey)}</dd>
          </dl>
        </>
      ) : null}

      {blockedReason ? (
        <Callout tone="error" title="暂时不能签收">
          {blockedReason}
        </Callout>
      ) : ackRequired ? (
        <Callout tone="warn" title="需要确认的检查结果">
          检查结果为「{verdictMeta(check?.verdict ?? '').label}」。请先阅读右侧问题，勾选承认并填写理由后才能签收。
        </Callout>
      ) : (
        <Callout tone="ok" title="检查通过">
          检查与当前 revision 匹配，且没有错误级问题，可以直接签收。
        </Callout>
      )}

      {ackRequired && !blockedReason ? (
        <>
          <label className="commit-check">
            <input
              type="checkbox"
              checked={acknowledged}
              onChange={(event) => setAcknowledged(event.target.checked)}
            />
            <span>我已阅读检查问题与警告，确认在已知风险下签收本章。</span>
          </label>
          <label className="field" htmlFor="commit-reason">
            <span className="field-label">
              承认理由 <span className="field-required">*</span>
            </span>
            <textarea
              id="commit-reason"
              className="textarea"
              value={reason}
              placeholder="说明为什么可以接受这些问题（必填，服务端会记录）。"
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          {acknowledged && !reason.trim() ? (
            <p className="field-error" role="alert">
              勾选承认后还需填写非空理由。
            </p>
          ) : null}
        </>
      ) : null}

      {error ? (
        <Callout tone="error" title="签收失败">
          {error}
        </Callout>
      ) : null}

      {!check ? (
        <div className="ui-row" style={{ color: 'var(--muted)', fontSize: 12 }}>
          <AlertTriangle size={14} aria-hidden="true" />
          签收必须携带与当前 revision 匹配的 check_id，前端不会伪造检查结果。
        </div>
      ) : null}
    </Modal>
  )
}

import { useEffect, useState } from 'react'
import { ClipboardCopy, Download, FileText } from 'lucide-react'
import { api, errorMessage } from '../../api'
import { useWorkspace } from '../../workspace'
import { Button, Callout, Modal, Spinner } from '../ui'
import { copyText, downloadMarkdown } from '../../lib/download'

type ExportKind = 'content' | 'report'

export function ExportDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { project, notify } = useWorkspace()
  const [kind, setKind] = useState<ExportKind>('content')
  const [data, setData] = useState<{ text: string; filename: string } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const projectId = project?.id

  useEffect(() => {
    if (!open || !projectId) return
    let cancelled = false
    setLoading(true)
    setError('')
    setData(null)
    const request = kind === 'content' ? api.exportProject(projectId) : api.exportReport(projectId)
    request
      .then((result) => {
        if (!cancelled) setData(result)
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [open, kind, projectId])

  const download = () => {
    if (!data) return
    downloadMarkdown(data.filename, data.text)
    notify('success', `已开始下载 ${data.filename}`)
  }

  const copy = async () => {
    if (!data) return
    try {
      await copyText(data.text)
      notify('success', '已复制到剪贴板。')
    } catch {
      notify('error', '复制失败，请手动选择文本复制。')
    }
  }

  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
      title="导出"
      description={
        project
          ? `「${project.title}」的 Markdown 导出；只包含已签收章节，未签收草稿不会写入。`
          : '请先选择作品。'
      }
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            关闭
          </Button>
          <Button variant="secondary" icon={<ClipboardCopy size={15} />} onClick={() => void copy()} disabled={!data}>
            复制
          </Button>
          <Button variant="primary" icon={<Download size={15} />} onClick={download} disabled={!data}>
            下载 Markdown
          </Button>
        </>
      }
    >
      <div className="segmented" role="tablist" aria-label="导出内容">
        <button
          type="button"
          role="tab"
          aria-selected={kind === 'content'}
          className={`segmented-item ${kind === 'content' ? 'is-active' : ''}`}
          onClick={() => setKind('content')}
        >
          <FileText size={14} aria-hidden="true" className="segmented-icon" />
          签收正文
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={kind === 'report'}
          className={`segmented-item ${kind === 'report' ? 'is-active' : ''}`}
          onClick={() => setKind('report')}
        >
          <FileText size={14} aria-hidden="true" className="segmented-icon" />
          检查报告
        </button>
      </div>

      <Callout tone="info" title={kind === 'content' ? '正文导出范围' : '报告导出范围'}>
        {kind === 'content'
          ? '文件来自后端 /export 端点，包含按章顺序排列的已签收正文；当前未签收的修改不会出现。'
          : '文件来自后端 /report 端点，包含已签收章节的检查结果、覆盖度与问题列表，便于留档。'}
      </Callout>

      {loading ? <Spinner label="正在从后端生成导出内容…" /> : null}

      {error ? (
        <Callout tone="error" title="导出失败">
          {error}
        </Callout>
      ) : null}

      {data && !loading ? (
        <>
          <div className="export-meta">
            <span className="mono">{data.filename}</span>
            <span>{data.text.length.toLocaleString('zh-CN')} 字符</span>
          </div>
          <pre className="export-preview" aria-label="导出预览">
            {data.text}
          </pre>
        </>
      ) : null}

      {!project && !loading ? <Callout tone="warn" title="没有可导出的作品">请先新建或选择作品。</Callout> : null}
    </Modal>
  )
}

import { useEffect, useState } from 'react'
import { FilePlus2 } from 'lucide-react'
import { useWorkspace } from '../../workspace'
import { Button, Callout, Field, Modal } from '../ui'
import { errorMessage } from '../../api'

export function NewChapterDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { createChapter, project } = useWorkspace()
  const [title, setTitle] = useState('')
  const [plan, setPlan] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setTitle('')
    setPlan('')
    setSaving(false)
    setError('')
  }, [open])

  const submit = async () => {
    setError('')
    if (!project) {
      setError('请先选择或新建作品。')
      return
    }
    setSaving(true)
    try {
      const created = await createChapter({ title: title.trim(), plan: plan.trim() })
      if (created) onClose()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
      title="新建章节"
      description={project ? `在「${project.title}」中追加一章，章节号由后端按顺序分配。` : '请先选择作品。'}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            取消
          </Button>
          <Button variant="primary" icon={<FilePlus2 size={15} />} loading={saving} onClick={() => void submit()}>
            创建章节
          </Button>
        </>
      }
    >
      <Field label="章节标题" htmlFor="new-chapter-title" hint="留空时后端会生成默认标题。">
        <input
          id="new-chapter-title"
          className="input"
          value={title}
          placeholder="例如：雾里来客"
          autoFocus
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit()
          }}
        />
      </Field>
      <Field label="章计划" htmlFor="new-chapter-plan" hint="可稍后在写作视图右侧「章计划」中完善。">
        <textarea
          id="new-chapter-plan"
          className="textarea"
          value={plan}
          placeholder="本章要推进什么？"
          onChange={(event) => setPlan(event.target.value)}
        />
      </Field>
      {error ? <Callout tone="error" title="创建失败">{error}</Callout> : null}
    </Modal>
  )
}

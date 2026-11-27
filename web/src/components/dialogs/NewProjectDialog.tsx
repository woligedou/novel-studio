import { useEffect, useState } from 'react'
import { Plus } from 'lucide-react'
import { useWorkspace } from '../../workspace'
import { Button, Callout, Field, Modal } from '../ui'
import { errorMessage } from '../../api'

export function NewProjectDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { createProject } = useWorkspace()
  const [title, setTitle] = useState('')
  const [genre, setGenre] = useState('')
  const [premise, setPremise] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setTitle('')
    setGenre('')
    setPremise('')
    setSaving(false)
    setError('')
  }, [open])

  const submit = async () => {
    setError('')
    if (!title.trim()) {
      setError('书名不能为空。')
      return
    }
    setSaving(true)
    try {
      const created = await createProject({
        title: title.trim(),
        genre: genre.trim(),
        premise: premise.trim(),
      })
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
      title="新建作品"
      description="创建后会立即载入；随后可添加章节并编辑完整规划。"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            取消
          </Button>
          <Button variant="primary" icon={<Plus size={15} />} loading={saving} onClick={() => void submit()}>
            创建作品
          </Button>
        </>
      }
    >
      <Field label="书名" htmlFor="new-project-title" required>
        <input
          id="new-project-title"
          className="input"
          value={title}
          placeholder="例如：雾灯镇"
          autoFocus
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submit()
          }}
        />
      </Field>
      <Field label="题材" htmlFor="new-project-genre" hint="可稍后在主编的「作品资料」中补充。">
        <input
          id="new-project-genre"
          className="input"
          value={genre}
          placeholder="悬疑 / 民俗 / 长篇"
          onChange={(event) => setGenre(event.target.value)}
        />
      </Field>
      <Field label="创作意图" htmlFor="new-project-premise" hint="一两句话即可，之后可完整编辑。">
        <textarea
          id="new-project-premise"
          className="textarea"
          value={premise}
          placeholder="想写一个怎样的故事？"
          onChange={(event) => setPremise(event.target.value)}
        />
      </Field>
      {error ? <Callout tone="error" title="创建失败">{error}</Callout> : null}
    </Modal>
  )
}

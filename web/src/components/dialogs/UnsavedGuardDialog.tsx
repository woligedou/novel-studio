import { useState } from 'react'
import { AlertTriangle, Save, Trash2 } from 'lucide-react'
import { useWorkspace } from '../../workspace'
import { Button, Callout, Modal } from '../ui'

export function UnsavedGuardDialog() {
  const {
    pendingGuard,
    dirty,
    planDirty,
    saveState,
    planSaving,
    confirmGuardSave,
    confirmGuardDiscard,
    cancelGuard,
  } = useWorkspace()
  const [saving, setSaving] = useState(false)
  const [discarding, setDiscarding] = useState(false)

  const busy = saving || discarding || saveState === 'saving' || planSaving

  const saveAndContinue = async () => {
    setSaving(true)
    try {
      await confirmGuardSave()
    } finally {
      setSaving(false)
    }
  }

  const discardAndContinue = async () => {
    setDiscarding(true)
    try {
      await confirmGuardDiscard()
    } finally {
      setDiscarding(false)
    }
  }

  return (
    <Modal
      open={Boolean(pendingGuard)}
      onOpenChange={() => {
        /* 必须显式选择操作，点击外部或 Esc 不关闭 */
      }}
      dismissible={false}
      size="sm"
      title="有未保存的修改"
      description={pendingGuard?.description ?? '当前操作会离开正在编辑的内容。'}
      footer={
        <>
          <Button variant="secondary" onClick={cancelGuard} disabled={busy}>
            取消
          </Button>
          <Button
            variant="danger"
            icon={<Trash2 size={15} />}
            onClick={() => void discardAndContinue()}
            loading={discarding}
            disabled={busy}
          >
            放弃修改并继续
          </Button>
          <Button
            variant="primary"
            icon={<Save size={15} />}
            onClick={() => void saveAndContinue()}
            loading={saving}
            disabled={busy}
          >
            保存并继续
          </Button>
        </>
      }
    >
      <Callout tone="warn" title="继续前请先处理">
        {dirty ? '当前章节正文/标题/章计划有未保存修改。' : null}
        {planDirty ? '作品规划或角色设定有未保存修改。' : null}
        选择「保存并继续」会依次保存章节与规划；保存失败时不会切换，并保留当前编辑。
      </Callout>
      <div className="ui-row" style={{ color: 'var(--muted)', fontSize: 12 }}>
        <AlertTriangle size={14} aria-hidden="true" />
        直接关闭浏览器标签页也会触发原生未保存提示，但可能丢失内容，请优先在此保存。
      </div>
    </Modal>
  )
}

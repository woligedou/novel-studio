import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { useWorkspace } from '../workspace'

const icons = {
  info: Info,
  success: CheckCircle2,
  warn: AlertTriangle,
  error: XCircle,
} as const

export function Toasts() {
  const { toasts, dismissToast } = useWorkspace()

  return (
    <div className="toast-viewport" aria-live="polite" aria-atomic="false">
      {toasts.map((toast) => {
        const Icon = icons[toast.tone]
        return (
          <div
            key={toast.id}
            className={`toast toast-${toast.tone}`}
            role={toast.tone === 'error' ? 'alert' : 'status'}
          >
            <span className="toast-icon" aria-hidden="true">
              <Icon size={16} />
            </span>
            <span className="toast-body">{toast.text}</span>
            <button
              type="button"
              className="toast-close"
              aria-label="关闭提示"
              title="关闭提示"
              onClick={() => dismissToast(toast.id)}
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        )
      })}
    </div>
  )
}

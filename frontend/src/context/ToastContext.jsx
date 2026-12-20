import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '../utils.js'
import { IconAlert, IconCheck, IconInfo, IconX } from '../components/Icons.jsx'

const ToastCtx = createContext(null)

const TONES = {
  good: { box: 'border-good/40', icon: 'text-good', Icon: IconCheck },
  bad: { box: 'border-bad/50', icon: 'text-bad', Icon: IconAlert },
  warn: { box: 'border-warn/45', icon: 'text-warn', Icon: IconAlert },
  info: { box: 'border-info/40', icon: 'text-info', Icon: IconInfo },
}

export function ToastProvider({ children }) {
  const [items, setItems] = useState([])
  const seq = useRef(0)

  const dismiss = useCallback((id) => {
    setItems((list) => list.filter((it) => it.id !== id))
  }, [])

  const push = useCallback(
    (message, opts = {}) => {
      const id = ++seq.current
      const tone = opts.tone || 'info'
      setItems((list) => [...list.slice(-4), { id, message, tone, title: opts.title || '' }])
      const ttl = opts.ttl ?? (tone === 'bad' ? 6500 : 4200)
      window.setTimeout(() => dismiss(id), ttl)
      return id
    },
    [dismiss],
  )

  const api = useMemo(
    () => ({
      push,
      success: (message, title) => push(message, { tone: 'good', title }),
      error: (message, title) => push(message, { tone: 'bad', title }),
      warn: (message, title) => push(message, { tone: 'warn', title }),
      info: (message, title) => push(message, { tone: 'info', title }),
    }),
    [push],
  )

  return (
    <ToastCtx.Provider value={api}>
      {children}
      {createPortal(
        <div className="pointer-events-none fixed right-4 bottom-4 z-[80] flex w-[min(360px,calc(100vw-2rem))] flex-col gap-2">
          {items.map((it) => {
            const t = TONES[it.tone] || TONES.info
            const Icon = t.Icon
            return (
              <div
                key={it.id}
                className={cn(
                  'anim-slide pointer-events-auto flex items-start gap-2.5 rounded-xl border bg-panel/95 px-3.5 py-3 shadow-xl shadow-black/50 backdrop-blur',
                  t.box,
                )}
              >
                <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', t.icon)} />
                <div className="min-w-0 flex-1 text-[12.5px] leading-relaxed">
                  {it.title ? <div className="font-semibold text-ink">{it.title}</div> : null}
                  <div className="break-words text-dim">{it.message}</div>
                </div>
                <button
                  type="button"
                  className="mt-0.5 text-faint hover:text-ink"
                  onClick={() => dismiss(it.id)}
                  aria-label="关闭提示"
                >
                  <IconX className="h-3.5 w-3.5" />
                </button>
              </div>
            )
          })}
        </div>,
        document.body,
      )}
    </ToastCtx.Provider>
  )
}

export function useToast() {
  const ctx = useContext(ToastCtx)
  if (!ctx) throw new Error('useToast 必须在 ToastProvider 内使用')
  return ctx
}

import { createContext, useCallback, useContext, useRef, useState } from 'react'
import { Modal } from '../components/ui.jsx'

const ConfirmCtx = createContext(null)

export function ConfirmProvider({ children }) {
  const [state, setState] = useState(null)
  const resolverRef = useRef(null)

  const confirm = useCallback((opts) => {
    return new Promise((resolve) => {
      resolverRef.current = resolve
      setState({
        title: opts.title || '确认操作',
        message: opts.message || '',
        confirmText: opts.confirmText || '确认',
        cancelText: opts.cancelText || '取消',
        danger: Boolean(opts.danger),
        details: opts.details || null,
      })
    })
  }, [])

  const finish = (result) => {
    setState(null)
    const res = resolverRef.current
    resolverRef.current = null
    res?.(result)
  }

  return (
    <ConfirmCtx.Provider value={confirm}>
      {children}
      <Modal
        open={Boolean(state)}
        onClose={() => finish(false)}
        title={state?.title}
        footer={
          <>
            <button type="button" className="btn" onClick={() => finish(false)}>
              {state?.cancelText}
            </button>
            <button
              type="button"
              className={state?.danger ? 'btn-danger' : 'btn-primary'}
              onClick={() => finish(true)}
            >
              {state?.confirmText}
            </button>
          </>
        }
      >
        {state?.message ? (
          <p className="text-[13px] leading-relaxed text-dim">{state.message}</p>
        ) : null}
        {state?.details ? (
          <div className="mt-3 rounded-lg border border-line bg-bg/50 px-3 py-2 text-[12.5px] leading-relaxed text-dim">
            {state.details}
          </div>
        ) : null}
      </Modal>
    </ConfirmCtx.Provider>
  )
}

export function useConfirm() {
  const ctx = useContext(ConfirmCtx)
  if (!ctx) throw new Error('useConfirm 必须在 ConfirmProvider 内使用')
  return ctx
}

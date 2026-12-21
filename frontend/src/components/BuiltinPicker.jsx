import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { cn, fmtSize } from '../utils.js'
import { IconCheck, IconChevronDown, IconImage, IconUpload } from './Icons.jsx'
import { Spinner } from './ui.jsx'

/** 预览样张选择浮层（内置 RAW + 自定义导入 RAW，Portal + fixed 定位，避免被滚动容器裁切） */
export default function BuiltinPicker({
  items = [], currentId = '', loading = false, onSelect, onImport, importing = false,
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState(null)
  const boxRef = useRef(null)
  const popRef = useRef(null)

  const reposition = useCallback(() => {
    const el = boxRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const width = Math.min(380, vw - 16)
    const left = Math.min(Math.max(8, rect.left), vw - width - 8)
    const spaceBelow = vh - rect.bottom - 12
    const spaceAbove = rect.top - 12
    const openUp = spaceBelow < 260 && spaceAbove > spaceBelow
    const maxHeight = Math.max(180, Math.min(440, openUp ? spaceAbove - 10 : spaceBelow - 6))
    if (openUp) setPos({ left, width, maxHeight, bottom: vh - rect.top + 8 })
    else setPos({ left, width, maxHeight, top: rect.bottom + 8 })
  }, [])

  useEffect(() => {
    if (!open) return undefined
    reposition()
    const onDown = (e) => {
      if (boxRef.current?.contains(e.target)) return
      if (popRef.current?.contains(e.target)) return
      setOpen(false)
    }
    const onKey = (e) => {
      if (e.key === 'Escape') setOpen(false)
    }
    const onScrollOrResize = () => reposition()
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', onScrollOrResize)
    window.addEventListener('scroll', onScrollOrResize, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', onScrollOrResize)
      window.removeEventListener('scroll', onScrollOrResize, true)
    }
  }, [open, reposition])

  return (
    <div className="relative" ref={boxRef}>
      <button
        type="button"
        className="btn"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        title="选择预览样张（内置 RAW 或自定义导入 RAW）"
      >
        <IconImage className="h-3.5 w-3.5" />
        预览样张
        <span className="ml-0.5 rounded bg-panel3 px-1.5 py-0.5 text-[11px] text-dim">{items.length}</span>
        <IconChevronDown className={cn('h-3.5 w-3.5 text-faint transition-transform', open && 'rotate-180')} />
      </button>

      {open && pos
        ? createPortal(
            <div
              ref={popRef}
              style={{
                position: 'fixed',
                left: pos.left,
                width: pos.width,
                maxHeight: pos.maxHeight,
                ...(pos.top !== undefined ? { top: pos.top } : { bottom: pos.bottom }),
              }}
              className="anim-pop z-[70] flex flex-col overflow-hidden rounded-xl border border-line2 bg-panel shadow-2xl shadow-black/60"
            >
              <div className="flex shrink-0 items-center justify-between border-b border-line px-3.5 py-2.5">
                <span className="text-[12.5px] font-medium text-ink">预览样张</span>
                <span className="text-[11px] text-faint">内置 RAW 已预解码；自定义 RAW 来自本地导入</span>
              </div>
              <div className="min-h-0 flex-1 overflow-auto p-2">
                {loading && items.length === 0 ? (
                  <div className="flex items-center justify-center gap-2 px-3 py-8 text-[12.5px] text-dim">
                    <Spinner className="h-4 w-4 text-accent" />
                    正在加载样张…
                  </div>
                ) : items.length === 0 ? (
                  <div className="px-3 py-8 text-center text-[12.5px] text-dim">
                    未找到内置 RAW（放入 assets/ 下的 .arw 文件，或点击下方导入自定义 RAW）
                  </div>
                ) : (
                  <div className="space-y-1">
                    {items.map((it) => {
                      const active = it.id === currentId
                      const disabled = !it.ready
                      return (
                        <button
                          key={it.id}
                          type="button"
                          disabled={disabled}
                          onClick={() => {
                            onSelect?.(it)
                            setOpen(false)
                          }}
                          title={disabled ? it.error || '尚未就绪' : it.filename}
                          className={cn(
                            'flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors',
                            active ? 'bg-accent/10' : 'hover:bg-panel2',
                            disabled && 'cursor-not-allowed opacity-45',
                          )}
                        >
                          <span className="flex h-12 w-16 shrink-0 items-center justify-center overflow-hidden rounded-md border border-line bg-black/50">
                            {it.ready && it.urls?.before ? (
                              <img
                                src={it.urls.before}
                                alt={it.name}
                                className="max-h-full max-w-full object-contain"
                                loading="lazy"
                              />
                            ) : (
                              <IconImage className="h-4 w-4 text-faint" />
                            )}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="flex items-center gap-1.5">
                              <span className="truncate text-[12.5px] font-medium text-ink">{it.filename}</span>
                              {it.custom ? <span className="chip !py-0 text-[10px] text-info">自定义</span> : null}
                              {it.default ? <span className="chip !py-0 text-[10px] text-accent">默认</span> : null}
                            </span>
                            <span className="mt-1 block text-[11px] text-faint">
                              {it.ready
                                ? (it.custom
                                  ? `自定义 RAW · ${fmtSize(it.size)}`
                                  : `${it.orig_width} × ${it.orig_height} · ${fmtSize(it.size)}`)
                                : it.error || '预处理失败'}
                            </span>
                          </span>
                          {active ? <IconCheck className="h-4 w-4 shrink-0 text-accent" /> : null}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
              {onImport ? (
                <div className="shrink-0 border-t border-line p-2">
                  <button
                    type="button"
                    className="btn w-full justify-center px-2.5 py-1.5 text-[12px]"
                    disabled={importing}
                    onClick={() => {
                      setOpen(false)
                      onImport()
                    }}
                  >
                    {importing ? <Spinner className="h-3.5 w-3.5" /> : <IconUpload className="h-3.5 w-3.5" />}
                    {importing ? '导入中…' : '导入自定义 RAW'}
                  </button>
                </div>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </div>
  )
}

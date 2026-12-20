import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { IconChevronLeft, IconChevronRight, IconX } from './Icons.jsx'

/** 全屏灯箱：左右切换原图 / 各 Look 渲染 / 差异图 */
export default function Lightbox({ views, index, onIndex, onClose }) {
  const open = views.length > 0 && index >= 0 && index < views.length
  const current = open ? views[index] : null

  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => {
      if (e.key === 'Escape') onClose()
      else if (e.key === 'ArrowLeft') onIndex((index - 1 + views.length) % views.length)
      else if (e.key === 'ArrowRight') onIndex((index + 1) % views.length)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, index, views.length, onIndex, onClose])

  if (!open) return null

  return createPortal(
    <div
      className="anim-fade fixed inset-0 z-[60] flex flex-col bg-black/95 backdrop-blur-sm"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-white/8 px-3 sm:gap-4 sm:px-5">
        <div className="flex min-w-0 items-center gap-3">
          <span className="rounded-md border border-accent/40 bg-accent/12 px-2 py-0.5 font-mono text-[11px] text-accent">
            {current.tag}
          </span>
          <span className="truncate text-[14px] font-medium text-ink">{current.title}</span>
          <span className="hidden truncate text-[12px] text-dim sm:inline">{current.subtitle}</span>
        </div>
        <div className="flex items-center gap-3">
          <span className="font-mono text-[12px] text-dim">
            {index + 1} / {views.length}
          </span>
          <button
            type="button"
            className="rounded-lg p-2 text-dim transition-colors hover:bg-white/8 hover:text-ink"
            onClick={onClose}
            aria-label="关闭灯箱"
          >
            <IconX className="h-5 w-5" />
          </button>
        </div>
      </div>

      <div className="relative flex min-h-0 flex-1 items-center justify-center p-2 sm:p-6">
        <button
          type="button"
          className="absolute left-2 z-10 flex h-9 w-9 items-center justify-center rounded-full border border-white/12 bg-black/55 text-ink transition-colors hover:bg-white/12 sm:left-4 sm:h-10 sm:w-10"
          onClick={() => onIndex((index - 1 + views.length) % views.length)}
          aria-label="上一张"
        >
          <IconChevronLeft className="h-5 w-5" />
        </button>
        <img
          src={current.src}
          alt={current.title}
          className="max-h-full max-w-full rounded-lg object-contain shadow-2xl shadow-black"
          draggable={false}
        />
        <button
          type="button"
          className="absolute right-2 z-10 flex h-9 w-9 items-center justify-center rounded-full border border-white/12 bg-black/55 text-ink transition-colors hover:bg-white/12 sm:right-4 sm:h-10 sm:w-10"
          onClick={() => onIndex((index + 1) % views.length)}
          aria-label="下一张"
        >
          <IconChevronRight className="h-5 w-5" />
        </button>
      </div>

      <div className="hidden h-11 shrink-0 items-center justify-center gap-2 border-t border-white/8 px-5 text-[11.5px] text-faint sm:flex">
        <kbd className="rounded border border-white/12 px-1.5 py-0.5 font-mono">←</kbd>
        <kbd className="rounded border border-white/12 px-1.5 py-0.5 font-mono">→</kbd>
        <span>切换</span>
        <span className="mx-1 text-white/15">|</span>
        <kbd className="rounded border border-white/12 px-1.5 py-0.5 font-mono">Esc</kbd>
        <span>关闭</span>
      </div>
    </div>,
    document.body,
  )
}

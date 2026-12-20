import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '../utils.js'
import { IconAlert, IconInfo, IconSearch, IconX } from './Icons.jsx'

export function Spinner({ className = 'h-4 w-4' }) {
  return (
    <svg className={cn('animate-spin', className)} viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.22" strokeWidth="2.4" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" />
    </svg>
  )
}

const BADGE_TONES = {
  default: 'border-line2 bg-panel3 text-dim',
  accent: 'border-accent/35 bg-accent/12 text-accent',
  good: 'border-good/35 bg-good/12 text-good',
  warn: 'border-warn/35 bg-warn/12 text-warn',
  bad: 'border-bad/35 bg-bad/12 text-bad',
  info: 'border-info/35 bg-info/12 text-info',
}

export function Badge({ tone = 'default', className, children }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] leading-none font-medium whitespace-nowrap',
        BADGE_TONES[tone] || BADGE_TONES.default,
        className,
      )}
    >
      {children}
    </span>
  )
}

export function Modal({ open, onClose, title, subtitle, children, footer, size = 'md', busy = false }) {
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => {
      if (e.key === 'Escape' && !busy) onClose?.()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose, busy])

  if (!open) return null
  const widths = { sm: 'max-w-sm', md: 'max-w-lg', lg: 'max-w-2xl', xl: 'max-w-4xl' }
  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-2 backdrop-blur-sm anim-fade sm:p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose?.()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        className={cn(
          'anim-pop flex max-h-[90vh] w-full flex-col overflow-hidden rounded-xl border border-line2 bg-panel shadow-2xl shadow-black/60 sm:max-h-[88vh] sm:rounded-2xl',
          widths[size] || widths.md,
        )}
      >
        <div className="flex items-start justify-between gap-4 border-b border-line px-4 py-3.5 sm:px-5 sm:py-4">
          <div className="min-w-0">
            <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
            {subtitle ? <p className="mt-0.5 text-[12px] text-dim">{subtitle}</p> : null}
          </div>
          <button
            type="button"
            className="btn-ghost -mr-1.5 -mt-1 p-1.5"
            onClick={onClose}
            disabled={busy}
            aria-label="关闭"
          >
            <IconX />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-4 py-3.5 sm:px-5 sm:py-4">{children}</div>
        {footer ? (
          <div className="flex items-center justify-end gap-2 border-t border-line bg-panel2/50 px-4 py-3 sm:px-5">
            {footer}
          </div>
        ) : null}
      </div>
    </div>,
    document.body,
  )
}

export function PageHeader({ title, desc, children }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3 sm:mb-5 sm:gap-4">
      <div>
        <h1 className="text-[19px] font-semibold tracking-tight text-ink sm:text-[22px]">{title}</h1>
        {desc ? <p className="mt-1 text-[13px] text-dim">{desc}</p> : null}
      </div>
      {children ? <div className="flex items-center gap-2">{children}</div> : null}
    </div>
  )
}

export function SearchInput({ value, onChange, placeholder = '搜索…', className }) {
  return (
    <div className={cn('relative', className)}>
      <IconSearch className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
      <input
        className="field py-1.5 pr-7 pl-8"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
      />
      {value ? (
        <button
          type="button"
          onClick={() => onChange('')}
          className="absolute top-1/2 right-2 -translate-y-1/2 text-faint hover:text-ink"
          aria-label="清空搜索"
        >
          <IconX className="h-3.5 w-3.5" />
        </button>
      ) : null}
    </div>
  )
}

export function Notice({ tone = 'info', className, children, action }) {
  const tones = {
    info: 'border-info/30 bg-info/8 text-info',
    good: 'border-good/30 bg-good/8 text-good',
    warn: 'border-warn/30 bg-warn/8 text-warn',
    bad: 'border-bad/35 bg-bad/10 text-bad',
  }
  const Icon = tone === 'info' || tone === 'good' ? IconInfo : IconAlert
  return (
    <div
      className={cn(
        'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12.5px] leading-relaxed',
        tones[tone] || tones.info,
        className,
      )}
    >
      <Icon className="mt-0.5 h-4 w-4 shrink-0" />
      <div className="min-w-0 flex-1">{children}</div>
      {action}
    </div>
  )
}

export function EmptyState({ icon: Icon, title, desc, action, className }) {
  return (
    <div className={cn('flex flex-col items-center justify-center px-4 py-10 text-center sm:px-6 sm:py-14', className)}>
      {Icon ? (
        <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-xl border border-line2 bg-panel2 text-dim">
          <Icon className="h-5 w-5" />
        </div>
      ) : null}
      <p className="text-[14px] font-medium text-ink">{title}</p>
      {desc ? <p className="mt-1 max-w-sm text-[12.5px] leading-relaxed text-dim">{desc}</p> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  )
}

/** 拖拽文件区域：仅负责 drag 高亮，点击/选择由内部控件处理 */
export function DropSurface({ onFiles, className, children, disabled = false }) {
  const [over, setOver] = useState(false)
  const depth = useRef(0)

  const onDragEnter = (e) => {
    e.preventDefault()
    if (disabled) return
    depth.current += 1
    setOver(true)
  }
  const onDragOver = (e) => {
    e.preventDefault()
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
  }
  const onDragLeave = (e) => {
    e.preventDefault()
    depth.current -= 1
    if (depth.current <= 0) {
      depth.current = 0
      setOver(false)
    }
  }
  const onDrop = (e) => {
    e.preventDefault()
    depth.current = 0
    setOver(false)
    if (disabled) return
    const files = e.dataTransfer?.files
    if (files && files.length) onFiles(Array.from(files))
  }

  return (
    <div
      onDragEnter={onDragEnter}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      className={cn('relative transition-colors', over && 'ring-2 ring-accent/60 ring-offset-2 ring-offset-bg', className)}
    >
      {children}
      {over ? (
        <div className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center rounded-[inherit] bg-accent/8">
          <span className="rounded-lg border border-accent/50 bg-panel px-3 py-1.5 text-[13px] font-medium text-accent">
            松开以放入
          </span>
        </div>
      ) : null}
    </div>
  )
}

export function Slider({ value, min, max, step = 1, onChange, disabled = false }) {
  const pct = ((Number(value) - min) / (max - min)) * 100
  return (
    <input
      type="range"
      className="tone"
      min={min}
      max={max}
      step={step}
      value={value}
      disabled={disabled}
      style={{ '--fill': `${Math.max(0, Math.min(100, pct))}%` }}
      onChange={(e) => onChange(Number(e.target.value))}
    />
  )
}

export function ProgressBar({ value, className, tone = 'accent' }) {
  const tones = { accent: 'bg-accent', good: 'bg-good', bad: 'bg-bad' }
  return (
    <div className={cn('h-1.5 w-full overflow-hidden rounded-full bg-panel3', className)}>
      <div
        className={cn('h-full rounded-full transition-[width] duration-200', tones[tone] || tones.accent)}
        style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
      />
    </div>
  )
}

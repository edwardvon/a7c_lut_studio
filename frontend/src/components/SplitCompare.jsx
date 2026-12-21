import { useCallback, useRef, useState } from 'react'
import { cn } from '../utils.js'
import { IconImage } from './Icons.jsx'

/**
 * 分屏对比组件：左原片 / 右目标效果，可拖动中线或键盘左右键调整。
 * 同时支持图片样式（afterStyle）用于预览近似/叠加。
 */
export default function SplitCompare({
  beforeSrc,
  afterSrc,
  beforeLabel = '原片',
  afterLabel = '目标效果',
  afterStyle,
  alt = '滤镜前后对比',
  className,
  emptyAfterHint = '目标效果预览将在后续阶段接入',
  initial = 50,
  value,
  onChange,
  aspectRatio = '3 / 2',
}) {
  const [internalPos, setInternalPos] = useState(initial)
  const pos = value !== undefined ? value : internalPos
  const boxRef = useRef(null)
  const draggingRef = useRef(false)

  const setPos = useCallback((updater) => {
    const next = typeof updater === 'function' ? updater(pos) : updater
    if (value === undefined) setInternalPos(next)
    onChange?.(next)
  }, [value, pos, onChange])

  const setFromClientX = useCallback((clientX) => {
    const rect = boxRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0) return
    const pct = ((clientX - rect.left) / rect.width) * 100
    setPos(Math.max(0, Math.min(100, pct)))
  }, [setPos])

  const onPointerDown = (e) => {
    if (!afterSrc) return
    draggingRef.current = true
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId)
    } catch {
      /* 忽略 */
    }
    setFromClientX(e.clientX)
  }
  const onPointerMove = (e) => {
    if (draggingRef.current) setFromClientX(e.clientX)
  }
  const onPointerUp = (e) => {
    draggingRef.current = false
    try {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    } catch {
      /* 忽略 */
    }
  }
  const onKeyDown = (e) => {
    if (!afterSrc) return
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      setPos((p) => Math.max(0, p - 2))
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      setPos((p) => Math.min(100, p + 2))
    } else if (e.key === 'Home') {
      e.preventDefault()
      setPos(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      setPos(100)
    }
  }

  return (
    <div
      ref={boxRef}
      role="slider"
      tabIndex={afterSrc ? 0 : -1}
      aria-label="原片与滤镜效果分屏对比"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pos)}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onKeyDown={onKeyDown}
      className={cn(
        'relative w-full touch-none overflow-hidden rounded-lg border border-line bg-black/70 select-none focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
        afterSrc && 'cursor-ew-resize',
        className,
      )}
      style={{ aspectRatio }}
    >
      {beforeSrc ? (
        <img
          src={beforeSrc}
          alt={alt}
          draggable={false}
          className="pointer-events-none absolute inset-0 h-full w-full object-contain"
        />
      ) : (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-faint">
          <IconImage className="h-6 w-6" />
          <span className="text-[12px]">预览图不可用</span>
        </div>
      )}

      {/* 右侧目标效果（按分割线裁剪显示） */}
      <div
        className="pointer-events-none absolute inset-0 overflow-hidden"
        style={{ clipPath: `inset(0 0 0 ${pos}%)` }}
      >
        {afterSrc ? (
          <img
            src={afterSrc}
            alt={`${alt} · ${afterLabel}`}
            draggable={false}
            className="absolute inset-0 h-full w-full object-contain"
            style={afterStyle}
          />
        ) : (
          <div className="absolute inset-0 flex items-center justify-center bg-bg/70 px-4 text-center text-[12px] leading-relaxed text-dim">
            {emptyAfterHint}
          </div>
        )}
      </div>

      <span className="pointer-events-none absolute top-2 left-2 rounded-md border border-line2 bg-bg/75 px-2 py-0.5 text-[11px] font-medium text-ink backdrop-blur-sm">
        {beforeLabel}
      </span>
      <span className="pointer-events-none absolute top-2 right-2 rounded-md border border-accent/35 bg-bg/75 px-2 py-0.5 text-[11px] font-medium text-accent backdrop-blur-sm">
        {afterLabel}
      </span>

      {afterSrc ? (
        <>
          <div
            className="pointer-events-none absolute inset-y-0 w-[2px] bg-white/85 shadow-[0_0_8px_rgba(0,0,0,0.7)]"
            style={{ left: `calc(${pos}% - 1px)` }}
          />
          <div
            className="pointer-events-none absolute top-1/2 flex h-8 w-8 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-white/80 bg-bg/85 text-ink shadow-lg shadow-black/50"
            style={{ left: `${pos}%` }}
          >
            <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
              <path d="m9 7-4 5 4 5M15 7l4 5-4 5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </div>
        </>
      ) : null}
    </div>
  )
}

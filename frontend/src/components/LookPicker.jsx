import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { MAX_COMPARE, cn } from '../utils.js'
import { IconCheck, IconChevronDown, IconX } from './Icons.jsx'
import { SearchInput } from './ui.jsx'

/** 可搜索的 Look 多选浮层（最多 max 个）；使用 fixed 定位 + Portal，避免被滚动容器裁切遮挡 */
export default function LookPicker({ looks, selectedIds, onChange, max = MAX_COMPARE, trigger }) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [pos, setPos] = useState(null)
  const boxRef = useRef(null)
  const popRef = useRef(null)

  const reposition = useCallback(() => {
    const el = boxRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const width = Math.min(400, vw - 16)
    const left = Math.min(Math.max(8, rect.right - width), vw - width - 8)
    const spaceBelow = vh - rect.bottom - 12
    const spaceAbove = rect.top - 12
    const openUp = spaceBelow < 240 && spaceAbove > spaceBelow
    const maxHeight = Math.max(180, Math.min(460, openUp ? spaceAbove - 10 : spaceBelow - 6))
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

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase()
    const filtered = q
      ? looks.filter((l) =>
          [l.name, l.look_id, l.code, l.pack_name].some((v) => String(v || '').toLowerCase().includes(q)),
        )
      : looks
    const map = new Map()
    for (const l of filtered) {
      const key = l.pack_name || '未命名包'
      if (!map.has(key)) map.set(key, [])
      map.get(key).push(l)
    }
    return Array.from(map.entries()).map(([pack, items]) => ({ pack, items }))
  }, [looks, query])

  const toggle = (look) => {
    if (selectedIds.includes(look.id)) {
      onChange(selectedIds.filter((id) => id !== look.id))
    } else if (selectedIds.length < max) {
      onChange([...selectedIds, look.id])
    }
  }

  const full = selectedIds.length >= max

  return (
    <div className="relative" ref={boxRef}>
      <button
        type="button"
        className="btn"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        {trigger || (
          <>
            选择 Look
            <span className="ml-0.5 rounded bg-panel3 px-1.5 py-0.5 text-[11px] text-dim">
              {selectedIds.length}/{max}
            </span>
            <IconChevronDown className={cn('h-3.5 w-3.5 text-faint transition-transform', open && 'rotate-180')} />
          </>
        )}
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
              <div className="shrink-0 border-b border-line p-3">
                <SearchInput value={query} onChange={setQuery} placeholder="搜索 Look 名称 / ID / 短码 / 包名" />
                <div className="mt-2 flex items-center justify-between text-[11.5px] text-faint">
                  <span>
                    已选 <span className="font-semibold text-accent">{selectedIds.length}</span> / {max}
                    {full ? ' · 已达上限' : ''}
                  </span>
                  {selectedIds.length > 0 ? (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 text-dim hover:text-bad"
                      onClick={() => onChange([])}
                    >
                      <IconX className="h-3 w-3" />
                      清空
                    </button>
                  ) : null}
                </div>
              </div>

              <div className="min-h-0 flex-1 overflow-auto p-2">
                {groups.length === 0 ? (
                  <div className="px-3 py-8 text-center text-[12.5px] text-dim">
                    {looks.length === 0 ? '素材库暂无 Look，请先到「素材库」导入 .bin 包。' : '没有匹配的 Look'}
                  </div>
                ) : (
                  groups.map(({ pack, items }) => (
                    <div key={pack} className="mb-2">
                      <div className="sticky top-0 z-10 bg-panel/95 px-2 py-1.5 text-[10.5px] font-semibold tracking-wide text-faint backdrop-blur">
                        {pack} · {items.length}
                      </div>
                      {items.map((look) => {
                        const selected = selectedIds.includes(look.id)
                        const order = selectedIds.indexOf(look.id) + 1
                        const blocked = !selected && full
                        return (
                          <button
                            key={look.id}
                            type="button"
                            disabled={blocked}
                            onClick={() => toggle(look)}
                            className={cn(
                              'flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left transition-colors',
                              selected ? 'bg-accent/10' : 'hover:bg-panel2',
                              blocked && 'cursor-not-allowed opacity-40',
                            )}
                          >
                            <span
                              className={cn(
                                'flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors',
                                selected ? 'border-accent bg-accent text-[#1a1208]' : 'border-line2 bg-bg',
                              )}
                            >
                              {selected ? <IconCheck className="h-3 w-3" strokeWidth={2.4} /> : null}
                            </span>
                            <span className="w-11 shrink-0 font-mono text-[11px] text-accent">{look.code}</span>
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-[12.5px] text-ink">{look.name}</span>
                              <span className="block truncate font-mono text-[10.5px] text-faint">
                                {look.look_id}
                              </span>
                            </span>
                            {selected ? (
                              <span className="rounded bg-accent/15 px-1.5 py-0.5 font-mono text-[10px] text-accent">
                                {order}
                              </span>
                            ) : null}
                          </button>
                        )
                      })}
                    </div>
                  ))
                )}
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  )
}

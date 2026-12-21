import { useMemo, useRef, useState } from 'react'
import { cn } from '../utils.js'
import { IconRefresh } from './Icons.jsx'
import { histogramPath } from './Histogram.jsx'

const W = 300
const H = 220
const PAD = 16
const CW = W - PAD * 2
const CH = H - PAD * 2
const DEFAULT_CHANNELS = [
  { key: 'rgb', label: 'RGB', color: '#f0a35e' },
  { key: 'r', label: '红', color: '#e0655a' },
  { key: 'g', label: '绿', color: '#6cba6e' },
  { key: 'b', label: '蓝', color: '#5b8fde' },
]
const IDENTITY = [[0, 0], [1, 1]]

function clamp01(v) {
  return Math.max(0, Math.min(1, v))
}

/** 单调三次 Hermite（PCHIP）求值，与后端 eval_curve 数学一致 */
export function evalCurve(points, x) {
  const pts = Array.isArray(points) && points.length >= 2 ? points : IDENTITY
  const n = pts.length
  const xq = clamp01(x)
  if (n === 2) {
    const slope = (pts[1][1] - pts[0][1]) / Math.max(pts[1][0] - pts[0][0], 1e-9)
    return clamp01(pts[0][1] + slope * (xq - pts[0][0]))
  }
  const xs = pts.map((p) => p[0])
  const ys = pts.map((p) => p[1])
  const h = []
  const delta = []
  for (let i = 0; i < n - 1; i += 1) {
    h.push(xs[i + 1] - xs[i])
    delta.push((ys[i + 1] - ys[i]) / h[i])
  }
  const d = new Array(n).fill(0)
  for (let i = 1; i < n - 1; i += 1) {
    if (delta[i - 1] * delta[i] > 0) {
      const w1 = 2 * h[i] + h[i - 1]
      const w2 = h[i] + 2 * h[i - 1]
      d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    }
  }
  const endpoint = (h0, h1, d0, d1) => {
    const val = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
    if (val * d0 <= 0) return 0
    if (d0 * d1 <= 0 && Math.abs(val) > 3 * Math.abs(d0)) return 3 * d0
    return val
  }
  d[0] = endpoint(h[0], h[1], delta[0], delta[1])
  d[n - 1] = endpoint(h[n - 2], h[n - 3], delta[n - 2], delta[n - 3])
  let i = 0
  while (i < n - 2 && xq > xs[i + 1]) i += 1
  const hh = h[i]
  const t = (xq - xs[i]) / hh
  const t2 = t * t
  const t3 = t2 * t
  const y = (2 * t3 - 3 * t2 + 1) * ys[i]
    + (t3 - 2 * t2 + t) * hh * d[i]
    + (-2 * t3 + 3 * t2) * ys[i + 1]
    + (t3 - t2) * hh * d[i + 1]
  return clamp01(y)
}

function ensureCurves(raw, channels) {
  const out = {}
  for (const ch of channels) {
    const pts = raw?.[ch.key]
    out[ch.key] = Array.isArray(pts) && pts.length >= 2 ? pts.map((p) => [Number(p[0]), Number(p[1])]) : IDENTITY.map((p) => [...p])
  }
  return out
}

function isIdentity(points) {
  return Array.isArray(points) && points.length === 2
    && Math.abs(points[0][0]) < 1e-6 && Math.abs(points[0][1]) < 1e-6
    && Math.abs(points[1][0] - 1) < 1e-6 && Math.abs(points[1][1] - 1) < 1e-6
}

function toSvg(pt) {
  return [PAD + pt[0] * CW, PAD + (1 - pt[1]) * CH]
}

function buildPath(points) {
  const segs = []
  for (let i = 0; i <= 72; i += 1) {
    const t = i / 72
    const [sx, sy] = toSvg([t, evalCurve(points, t)])
    segs.push(`${i === 0 ? 'M' : 'L'}${sx.toFixed(2)} ${sy.toFixed(2)}`)
  }
  return segs.join(' ')
}

/**
 * 专业色调曲线编辑器：支持 RGB 主通道与 R/G/B 分通道；点击空白加点、拖拽调整、
 * 双击控制点删除；曲线使用与后端一致的单调三次 Hermite 求值。
 */
export default function CurveEditor({ channels, value, histogram, onChange, disabled = false }) {
  const list = channels?.length ? channels : DEFAULT_CHANNELS
  const [activeKey, setActiveKey] = useState(list[0]?.key || 'rgb')
  const svgRef = useRef(null)
  const dragRef = useRef(null)
  const curves = useMemo(() => ensureCurves(value, list), [value, list])
  const activeChannel = list.find((c) => c.key === activeKey) || list[0]
  const activePoints = curves[activeChannel.key] || IDENTITY
  const changed = (ch) => !isIdentity(curves[ch.key])
  const anyChanged = list.some(changed)

  const commit = (channelKey, points) => {
    onChange?.({ ...curves, [channelKey]: points })
  }

  const eventToNormalized = (e) => {
    const rect = svgRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0 || rect.height <= 0) return null
    const sx = ((e.clientX - rect.left) / rect.width) * W
    const sy = ((e.clientY - rect.top) / rect.height) * H
    return [clamp01((sx - PAD) / CW), clamp01(1 - (sy - PAD) / CH)]
  }

  const onPointerDown = (e) => {
    if (disabled) return
    e.preventDefault()
    const idxAttr = e.target?.getAttribute?.('data-point')
    const pts = activePoints.map((p) => [...p])
    if (idxAttr !== null && idxAttr !== undefined && idxAttr !== '') {
      dragRef.current = Number(idxAttr)
    } else {
      const norm = eventToNormalized(e)
      if (!norm) return
      if (pts.length >= 12) return
      // 空白处点击：插入新控制点并立即进入拖拽
      let insertAt = pts.findIndex((p) => p[0] > norm[0])
      if (insertAt <= 0) insertAt = pts.length - 1
      if (insertAt >= pts.length) insertAt = pts.length - 1
      const prevX = pts[insertAt - 1]?.[0] ?? 0
      const nextX = pts[insertAt]?.[0] ?? 1
      const minGap = 0.02
      if (nextX - prevX < minGap * 2) return
      const nx = Math.max(prevX + minGap, Math.min(nextX - minGap, norm[0]))
      pts.splice(insertAt, 0, [nx, norm[1]])
      commit(activeChannel.key, pts)
      dragRef.current = insertAt
    }
    try {
      svgRef.current?.setPointerCapture?.(e.pointerId)
    } catch {
      /* 忽略 */
    }
  }

  const onPointerMove = (e) => {
    if (dragRef.current === null || disabled) return
    const norm = eventToNormalized(e)
    if (!norm) return
    const idx = dragRef.current
    const pts = activePoints.map((p) => [...p])
    if (!pts[idx]) return
    let x = norm[0]
    if (idx === 0) x = 0
    else if (idx === pts.length - 1) x = 1
    else {
      const minGap = 0.02
      x = Math.max(pts[idx - 1][0] + minGap, Math.min(pts[idx + 1][0] - minGap, x))
    }
    pts[idx] = [Number(x.toFixed(4)), Number(norm[1].toFixed(4))]
    commit(activeChannel.key, pts)
  }

  const onPointerUp = (e) => {
    dragRef.current = null
    try {
      svgRef.current?.releasePointerCapture?.(e.pointerId)
    } catch {
      /* 忽略 */
    }
  }

  const onDoubleClick = (e) => {
    if (disabled) return
    const idxAttr = e.target?.getAttribute?.('data-point')
    if (idxAttr === null || idxAttr === undefined || idxAttr === '') return
    const idx = Number(idxAttr)
    if (idx <= 0 || idx >= activePoints.length - 1) return
    if (activePoints.length <= 2) return
    const pts = activePoints.filter((_, i) => i !== idx)
    commit(activeChannel.key, pts)
  }

  const resetChannel = () => {
    if (disabled) return
    commit(activeChannel.key, IDENTITY.map((p) => [...p]))
  }
  const resetAll = () => {
    if (disabled) return
    const next = {}
    for (const ch of list) next[ch.key] = IDENTITY.map((p) => [...p])
    onChange?.(next)
  }

  const path = buildPath(activePoints)

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-1 rounded-lg border border-line bg-bg/50 p-1">
        {list.map((ch) => (
          <button
            key={ch.key}
            type="button"
            onClick={() => setActiveKey(ch.key)}
            className={cn(
              'relative inline-flex flex-1 items-center justify-center gap-1 rounded-md px-2 py-1.5 text-[11.5px] font-medium transition-colors',
              ch.key === activeChannel.key ? 'bg-panel3 text-ink' : 'text-dim hover:text-ink',
            )}
          >
            <span className="h-2 w-2 rounded-full" style={{ background: ch.color }} />
            {ch.label}
            {changed(ch) ? <span className="h-1.5 w-1.5 rounded-full bg-accent" /> : null}
          </button>
        ))}
      </div>

      <div className="rounded-lg border border-line bg-bg/50 p-2">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${W} ${H}`}
          className={cn('block w-full touch-none select-none', disabled ? 'cursor-default' : 'cursor-crosshair')}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onDoubleClick={onDoubleClick}
          role="img"
          aria-label={`${activeChannel.label} 通道曲线编辑器`}
        >
          <rect x={PAD} y={PAD} width={CW} height={CH} fill="rgba(255,255,255,0.015)" stroke="#242a35" strokeWidth="1" />

          {/* 背景直方图：帮助判断曲线调整对应的亮度分布 */}
          {histogram ? (
            <g opacity="0.45" style={{ pointerEvents: 'none' }}>
              {[['r', '#e0655a'], ['g', '#6cba6e'], ['b', '#5b8fde']].map(([key, color]) => (
                <path
                  key={key}
                  d={histogramPath(histogram[key], PAD, PAD, CW, CH)}
                  fill={color}
                  fillOpacity="0.5"
                  style={{ mixBlendMode: 'screen' }}
                />
              ))}
              <path
                d={histogramPath(histogram.luma, PAD, PAD, CW, CH)}
                fill="#e8ecf4"
                fillOpacity="0.12"
              />
            </g>
          ) : null}

          {[0.25, 0.5, 0.75].map((t) => (
            <g key={t} stroke="#1d222c" strokeWidth="1">
              <line x1={PAD + t * CW} y1={PAD} x2={PAD + t * CW} y2={H - PAD} />
              <line x1={PAD} y1={PAD + (1 - t) * CH} x2={W - PAD} y2={PAD + (1 - t) * CH} />
            </g>
          ))}
          <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={PAD}
            stroke="#3a4352" strokeWidth="1" strokeDasharray="3 4" />

          {/* 其他已修改通道淡显 */}
          {list.filter((ch) => ch.key !== activeChannel.key && changed(ch)).map((ch) => (
            <path key={ch.key} d={buildPath(curves[ch.key])} fill="none" stroke={ch.color}
              strokeWidth="1.2" opacity="0.35" strokeLinecap="round" strokeLinejoin="round" />
          ))}

          <path d={path} fill="none" stroke={activeChannel.color} strokeWidth="1.9"
            strokeLinecap="round" strokeLinejoin="round" />

          {activePoints.map((pt, idx) => {
            const [cx, cy] = toSvg(pt)
            const endpoint = idx === 0 || idx === activePoints.length - 1
            return (
              <g key={idx}>
                <circle cx={cx} cy={cy} r="9" fill="transparent" data-point={idx} style={{ cursor: disabled ? 'default' : 'grab' }} />
                <circle cx={cx} cy={cy} r={endpoint ? 4 : 4.5} fill="#10141c"
                  stroke={activeChannel.color} strokeWidth="2" data-point={idx}
                  style={{ cursor: disabled ? 'default' : 'grab' }} />
              </g>
            )
          })}

          <text x={PAD + 3} y={PAD + 11} fill="#5f6878" fontSize="9">高光</text>
          <text x={W - PAD - 3} y={H - PAD - 4} textAnchor="end" fill="#5f6878" fontSize="9">阴影</text>
        </svg>
        <div className="mt-1.5 flex items-center justify-between gap-2 text-[10px] text-faint">
          <span>点击空白加控制点 · 拖拽调整 · 双击中间点删除{histogram ? ' · 背景为成片直方图' : ''}</span>
          <span className="font-mono">{activePoints.length} 点</span>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2">
        <span className="text-[10.5px] text-faint">输入输出范围 0–1 · 单调三次 Hermite</span>
        <span className="flex items-center gap-2">
          {changed(activeChannel) && !disabled ? (
            <button type="button" onClick={resetChannel}
              className="inline-flex items-center gap-1 text-[11px] text-faint transition-colors hover:text-accent">
              <IconRefresh className="h-3 w-3" />
              重置 {activeChannel.label}
            </button>
          ) : null}
        </span>
      </div>
      {anyChanged && !disabled ? (
        <button type="button" onClick={resetAll}
          className="text-[11px] text-faint transition-colors hover:text-accent">
          重置全部曲线
        </button>
      ) : null}
    </div>
  )
}

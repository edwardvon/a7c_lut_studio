import { useEffect, useState } from 'react'
import Histogram from './Histogram.jsx'
import { cn } from '../utils.js'

const PIXEL_CACHE = new Map()
const HIST_BINS = 64

function clamp01(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(1, n))
}

function percentile(values, p) {
  if (!values.length) return 0
  const sorted = [...values].sort((a, b) => a - b)
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.floor((sorted.length - 1) * p)))
  return sorted[idx]
}

function computeHistogram(data, width, height) {
  const counts = {
    r: new Float64Array(HIST_BINS),
    g: new Float64Array(HIST_BINS),
    b: new Float64Array(HIST_BINS),
    luma: new Float64Array(HIST_BINS),
  }
  let clipHigh = 0
  let clipLow = 0
  const total = Math.max(1, width * height)
  for (let i = 0; i < data.length; i += 4) {
    const r = data[i]
    const g = data[i + 1]
    const b = data[i + 2]
    const luma = r * 0.2126 + g * 0.7152 + b * 0.0722
    counts.r[Math.min(HIST_BINS - 1, Math.floor(r * HIST_BINS / 256))] += 1
    counts.g[Math.min(HIST_BINS - 1, Math.floor(g * HIST_BINS / 256))] += 1
    counts.b[Math.min(HIST_BINS - 1, Math.floor(b * HIST_BINS / 256))] += 1
    counts.luma[Math.min(HIST_BINS - 1, Math.floor(luma * HIST_BINS / 256))] += 1
    const maxC = Math.max(r, g, b)
    if (maxC >= 254) clipHigh += 1
    if (maxC <= 2) clipLow += 1
  }
  const nonzero = []
  for (const arr of Object.values(counts)) {
    for (const v of arr) if (v > 0) nonzero.push(v)
  }
  const scale = Math.max(percentile(nonzero, 0.97), 1)
  const norm = (arr) => Array.from(arr, (v) => Math.min(1, v / scale))
  return {
    bins: HIST_BINS,
    r: norm(counts.r),
    g: norm(counts.g),
    b: norm(counts.b),
    luma: norm(counts.luma),
    clip_highlight: clipHigh / total,
    clip_shadow: clipLow / total,
  }
}

function rgbToLab(r, g, b) {
  const srgb = [r / 255, g / 255, b / 255].map((v) => (
    v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
  ))
  const [lr, lg, lb] = srgb
  const x = (0.4124564 * lr + 0.3575761 * lg + 0.1804375 * lb) / 0.95047
  const y = (0.2126729 * lr + 0.7151522 * lg + 0.072175 * lb)
  const z = (0.0193339 * lr + 0.119192 * lg + 0.9503041 * lb) / 1.08883
  const f = (t) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116)
  const fx = f(x)
  const fy = f(y)
  const fz = f(z)
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)]
}

function loadImagePixels(url, maxSide = 160) {
  const key = `${url}|${maxSide}`
  if (PIXEL_CACHE.has(key)) return PIXEL_CACHE.get(key)
  const promise = new Promise((resolve, reject) => {
    const img = new Image()
    img.decoding = 'async'
    img.onload = () => {
      try {
        const scale = Math.min(1, maxSide / Math.max(img.naturalWidth || 1, img.naturalHeight || 1))
        const w = Math.max(1, Math.round((img.naturalWidth || 1) * scale))
        const h = Math.max(1, Math.round((img.naturalHeight || 1) * scale))
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        const ctx = canvas.getContext('2d', { willReadFrequently: true })
        ctx.drawImage(img, 0, 0, w, h)
        const pixels = ctx.getImageData(0, 0, w, h).data
        const histogram = computeHistogram(pixels, w, h)
        const total = w * h
        const stride = Math.max(1, Math.floor(total / 900))
        const samples = []
        for (let p = 0; p < total; p += stride) {
          const i = p * 4
          samples.push([pixels[i], pixels[i + 1], pixels[i + 2]])
        }
        resolve({ width: w, height: h, histogram, samples })
      } catch (err) {
        reject(err)
      }
    }
    img.onerror = () => reject(new Error('图片加载失败'))
    img.src = url
  })
  promise.catch(() => PIXEL_CACHE.delete(key))
  PIXEL_CACHE.set(key, promise)
  return promise
}

/** 当前样张直方图：可选目标 / 机内模拟 / 原图来源。 */
export function ImageHistogramPanel({ sources = [] }) {
  const validSources = sources.filter((s) => s && s.url)
  const [selectedKey, setSelectedKey] = useState(validSources[0]?.key || '')
  const [histogram, setHistogram] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!validSources.some((s) => s.key === selectedKey)) {
      setSelectedKey(validSources[0]?.key || '')
    }
  }, [validSources, selectedKey])

  const current = validSources.find((s) => s.key === selectedKey) || validSources[0]

  useEffect(() => {
    if (!current?.url) {
      setHistogram(null)
      return undefined
    }
    let alive = true
    setLoading(true)
    setError('')
    loadImagePixels(current.url)
      .then((res) => {
        if (!alive) return
        setHistogram(res.histogram)
      })
      .catch((err) => {
        if (!alive) return
        setHistogram(null)
        setError(err.message || '直方图计算失败')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => { alive = false }
  }, [current?.url])

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-1">
          {validSources.map((s) => (
            <button
              key={s.key}
              type="button"
              onClick={() => setSelectedKey(s.key)}
              className={cn(
                'rounded-md border px-2 py-1 text-[11px] font-medium transition-colors',
                current?.key === s.key
                  ? 'border-accent/50 bg-accent/12 text-accent'
                  : 'border-line bg-bg/45 text-dim hover:text-ink',
              )}
            >
              {s.label}
            </button>
          ))}
        </div>
        <span className="text-[10.5px] text-faint">采样自当前样张</span>
      </div>
      {error ? (
        <div className="rounded-lg border border-line bg-bg/50 px-3 py-8 text-center text-[11.5px] text-bad">
          {error}
        </div>
      ) : (
        <Histogram
          histogram={histogram}
          height={150}
          title={loading ? '正在计算直方图…' : `直方图 · ${current?.label || '当前样张'}`}
          className={loading && !histogram ? 'opacity-70' : undefined}
        />
      )}
    </div>
  )
}

/** 中性灰阶上的 RGB 三通道响应曲线（目标 vs 拟合模型）。 */
export function RgbResponseCurves({ target, model, height = 168 }) {
  const [mode, setMode] = useState('target')
  const hasTarget = Boolean(target?.r?.length && target?.g?.length && target?.b?.length)
  const hasModel = Boolean(model?.r?.length && model?.g?.length && model?.b?.length)
  const activeMode = mode === 'target' && !hasTarget ? 'model' : mode === 'model' && !hasModel ? 'target' : mode
  const data = activeMode === 'target' ? target : model
  const available = activeMode === 'target' ? hasTarget : hasModel
  const W = 300
  const H = 150
  const PAD = 12
  const buildPath = (arr) => {
    if (!arr?.length) return ''
    return arr.map((v, i) => {
      const t = arr.length === 1 ? 0 : i / (arr.length - 1)
      const x = PAD + t * (W - PAD * 2)
      const y = PAD + (1 - clamp01(v)) * (H - PAD * 2)
      return `${i === 0 ? 'M' : 'L'}${x.toFixed(2)} ${y.toFixed(2)}`
    }).join(' ')
  }
  const channels = [
    ['r', '#e0655a', 'R'],
    ['g', '#6cba6e', 'G'],
    ['b', '#5b8fde', 'B'],
  ]

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-[12px] font-medium text-ink">RGB 通道响应曲线</div>
          <div className="mt-0.5 text-[10.5px] text-faint">96 点 · 中性灰阶输入 · 横轴为 Standard 渲染参考 0→1</div>
        </div>
        <div className="flex items-center gap-0.5 rounded-lg border border-line bg-bg/50 p-0.5">
          {[
            ['target', '目标参考', hasTarget],
            ['model', '机内模拟', hasModel],
          ].map(([key, label, enabled]) => (
            <button
              key={key}
              type="button"
              disabled={!enabled}
              onClick={() => setMode(key)}
              className={cn(
                'rounded-md px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-40',
                activeMode === key ? 'bg-panel3 text-ink' : 'text-dim hover:text-ink',
              )}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="rounded-lg border border-line bg-bg/50 p-2">
        {available ? (
          <>
            <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" style={{ height }} role="img" aria-label="RGB 通道响应曲线">
              <rect x={PAD} y={PAD} width={W - PAD * 2} height={H - PAD * 2}
                fill="rgba(255,255,255,0.015)" stroke="#242a35" strokeWidth="1" />
              {[0.25, 0.5, 0.75].map((t) => (
                <g key={t} stroke="#1d222c" strokeWidth="1">
                  <line x1={PAD + t * (W - PAD * 2)} y1={PAD} x2={PAD + t * (W - PAD * 2)} y2={H - PAD} />
                  <line x1={PAD} y1={PAD + t * (H - PAD * 2)} x2={W - PAD} y2={PAD + t * (H - PAD * 2)} />
                </g>
              ))}
              <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={PAD}
                stroke="#3a4352" strokeWidth="1" strokeDasharray="3 4" />
              {channels.map(([key, color]) => (
                <path key={key} d={buildPath(data?.[key])} fill="none" stroke={color}
                  strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
              ))}
            </svg>
            <div className="mt-1 flex items-center justify-between border-t border-line/60 pt-1.5 text-[10px] text-faint">
              <span>横轴 0 → 1</span>
              <span className="flex items-center gap-2">
                {channels.map(([key, color, label]) => (
                  <span key={key} className="inline-flex items-center gap-1">
                    <span className="inline-block h-[2px] w-3" style={{ background: color }} />
                    {label}
                  </span>
                ))}
              </span>
            </div>
          </>
        ) : (
          <div className="py-12 text-center text-[11.5px] text-faint">暂无 RGB 曲线数据</div>
        )}
      </div>
    </div>
  )
}

/** 当前样张在 CIELAB a*b* 平面的色彩分布（目标 vs 机内模拟）。 */
export function ColorDistributionChart({ targetUrl, fittedUrl, height = 170 }) {
  const [state, setState] = useState({ loading: false, error: '', target: [], fitted: [] })

  useEffect(() => {
    if (!targetUrl || !fittedUrl) {
      setState({ loading: false, error: '', target: [], fitted: [] })
      return undefined
    }
    let alive = true
    setState({ loading: true, error: '', target: [], fitted: [] })
    Promise.all([loadImagePixels(targetUrl), loadImagePixels(fittedUrl)])
      .then(([a, b]) => {
        if (!alive) return
        const target = a.samples.map(([r, g, bl]) => {
          const [, la, lb] = rgbToLab(r, g, bl)
          return [la, lb]
        })
        const fitted = b.samples.map(([r, g, bl]) => {
          const [, la, lb] = rgbToLab(r, g, bl)
          return [la, lb]
        })
        setState({ loading: false, error: '', target, fitted })
      })
      .catch((err) => {
        if (!alive) return
        setState({ loading: false, error: err.message || '色彩分布计算失败', target: [], fitted: [] })
      })
    return () => { alive = false }
  }, [targetUrl, fittedUrl])

  const W = 300
  const H = 180
  const PAD = 16
  const all = [...state.target, ...state.fitted]
  const absVals = all.flatMap(([a, b]) => [Math.abs(a), Math.abs(b)])
  const p95 = percentile(absVals, 0.95)
  const extent = Math.max(25, Math.min(100, Math.ceil((p95 || 30) / 10) * 10))
  const toX = (a) => PAD + ((a + extent) / (extent * 2)) * (W - PAD * 2)
  const toY = (b) => PAD + ((extent - b) / (extent * 2)) * (H - PAD * 2)

  return (
    <div className="space-y-2">
      <div>
        <div className="text-[12px] font-medium text-ink">色彩分布 · CIELAB a*b*</div>
        <div className="mt-0.5 text-[10.5px] text-faint">
          当前样张采样约 900 像素 · 范围 ±{extent} · 横轴 a*（绿↔红）/ 纵轴 b*（蓝↔黄）
        </div>
      </div>
      <div className="rounded-lg border border-line bg-bg/50 p-2">
        {state.error ? (
          <div className="py-12 text-center text-[11.5px] text-bad">{state.error}</div>
        ) : state.loading ? (
          <div className="py-12 text-center text-[11.5px] text-faint">正在分析色彩分布…</div>
        ) : !all.length ? (
          <div className="py-12 text-center text-[11.5px] text-faint">暂无色彩分布数据</div>
        ) : (
          <>
            <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" style={{ height }} role="img" aria-label="色彩分布图">
              <rect x={PAD} y={PAD} width={W - PAD * 2} height={H - PAD * 2}
                fill="rgba(255,255,255,0.015)" stroke="#242a35" strokeWidth="1" />
              {[-0.5, 0, 0.5].map((t) => (
                <g key={t} stroke={t === 0 ? '#323b48' : '#1d222c'} strokeWidth="1">
                  <line x1={toX(t * extent)} y1={PAD} x2={toX(t * extent)} y2={H - PAD} />
                  <line x1={PAD} y1={toY(t * extent)} x2={W - PAD} y2={toY(t * extent)} />
                </g>
              ))}
              {state.target.map(([a, b], i) => (
                <circle key={`t${i}`} cx={toX(a)} cy={toY(b)} r="1.15" fill="#f0a35e" fillOpacity="0.28" />
              ))}
              {state.fitted.map(([a, b], i) => (
                <circle key={`f${i}`} cx={toX(a)} cy={toY(b)} r="1.15" fill="#6aa6f0" fillOpacity="0.26" />
              ))}
              <text x={W - PAD + 2} y={H - PAD + 3} fill="#5f6878" fontSize="8" textAnchor="end">a*</text>
              <text x={PAD - 2} y={PAD - 4} fill="#5f6878" fontSize="8">b*</text>
            </svg>
            <div className="mt-1 flex items-center justify-between border-t border-line/60 pt-1.5 text-[10px] text-faint">
              <span>a* / b* 平面投影</span>
              <span className="flex items-center gap-2">
                <span className="inline-flex items-center gap-1">
                  <span className="inline-block h-2 w-2 rounded-full bg-[#f0a35e]" />
                  目标参考
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="inline-block h-2 w-2 rounded-full bg-[#6aa6f0]" />
                  机内模拟
                </span>
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

/** 3×3 颜色矩阵热图：显示相对单位矩阵的偏移方向与幅度。 */
export function MatrixHeatmap({ matrix }) {
  if (!Array.isArray(matrix) || matrix.length !== 9) {
    return <div className="py-8 text-center text-[11.5px] text-faint">暂无矩阵数据</div>
  }
  const vals = matrix.map((v) => Number(v) / 1024)
  const deltas = vals.map((v, i) => v - (Math.floor(i / 3) === i % 3 ? 1 : 0))
  const maxAbs = Math.max(...deltas.map((v) => Math.abs(v)), 0.02)
  const labels = ['R', 'G', 'B']
  return (
    <div className="space-y-2">
      <div>
        <div className="text-[12px] font-medium text-ink">3×3 颜色矩阵分布</div>
        <div className="mt-0.5 text-[10.5px] text-faint">
          行 = 输出通道，列 = 输入通道；暖色表示高于单位矩阵、冷色表示低于单位矩阵
        </div>
      </div>
      <div className="grid grid-cols-[28px_repeat(3,minmax(0,1fr))] gap-1 text-[11px]">
        <span />
        {labels.map((l) => (
          <span key={l} className="pb-1 text-center font-mono text-[10px] text-faint">入 {l}</span>
        ))}
        {[0, 1, 2].map((row) => (
          <div key={row} className="contents">
            <span className="flex items-center font-mono text-[10px] text-faint">出 {labels[row]}</span>
            {[0, 1, 2].map((col) => {
              const i = row * 3 + col
              const v = vals[i]
              const d = deltas[i]
              const alpha = 0.08 + 0.72 * Math.min(1, Math.abs(d) / maxAbs)
              const bg = d >= 0 ? `rgba(240, 163, 94, ${alpha.toFixed(3)})` : `rgba(106, 166, 240, ${alpha.toFixed(3)})`
              return (
                <span
                  key={col}
                  className="rounded-md border border-line px-1 py-2 text-center font-mono text-[11px] text-ink"
                  style={{ background: bg }}
                  title={`${labels[row]}←${labels[col]}：${v.toFixed(4)}（相对单位矩阵 ${d >= 0 ? '+' : ''}${d.toFixed(4)}）`}
                >
                  {v.toFixed(3)}
                </span>
              )
            })}
          </div>
        ))}
      </div>
    </div>
  )
}

import { cn } from '../utils.js'

export function histogramPath(values, x0, y0, width, height) {
  const n = values?.length || 0
  if (!n) return ''
  const pts = []
  for (let i = 0; i < n; i += 1) {
    const v = Math.max(0, Math.min(1, Number(values[i]) || 0))
    const x = x0 + (n === 1 ? 0 : (i / (n - 1)) * width)
    const y = y0 + (1 - v) * height
    pts.push(`${x.toFixed(2)} ${y.toFixed(2)}`)
  }
  return `M${x0.toFixed(2)} ${(y0 + height).toFixed(2)} L${pts.join(' L')} L${(x0 + width).toFixed(2)} ${(y0 + height).toFixed(2)} Z`
}

const CHANNELS = [
  ['r', '#e0655a'],
  ['g', '#6cba6e'],
  ['b', '#5b8fde'],
]

/** 成片直方图：RGB 通道叠加 + 亮度曲线，并提示明显的高光 / 阴影裁切。 */
export default function Histogram({ histogram, className, height = 84, compact = false, title }) {
  const W = 300
  const H = 88
  const bins = histogram?.bins || 64
  const clipHigh = Number(histogram?.clip_highlight || 0) * 100
  const clipLow = Number(histogram?.clip_shadow || 0) * 100

  return (
    <div className={cn('rounded-lg border border-line bg-bg/50', compact ? 'p-1.5' : 'p-2', className)}>
      <div className={cn('flex items-center justify-between gap-2', compact ? 'mb-1 text-[9.5px]' : 'mb-1 text-[10.5px]')}>
        <span className="font-medium text-dim">{title || (compact ? '直方图' : '直方图 · 当前效果')}</span>
        {histogram ? (
          <span className="flex items-center gap-2 text-faint">
            {clipLow >= 0.1 ? (
              <span className="text-info">阴影裁切 {clipLow.toFixed(1)}%</span>
            ) : null}
            {clipHigh >= 0.1 ? (
              <span className="text-warn">高光裁切 {clipHigh.toFixed(1)}%</span>
            ) : null}
            {!compact ? <span className="font-mono">0–255</span> : null}
          </span>
        ) : (
          <span className="font-mono text-faint">等待预览…</span>
        )}
      </div>
      {histogram ? (
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="block w-full"
          style={{ height }}
          preserveAspectRatio="none"
          role="img"
          aria-label="当前效果直方图"
        >
          <rect x="0" y="0" width={W} height={H} fill="rgba(255,255,255,0.015)" />
          {CHANNELS.map(([key, color]) => (
            <path
              key={key}
              d={histogramPath(histogram[key], 0, 0, W, H)}
              fill={color}
              fillOpacity="0.42"
              style={{ mixBlendMode: 'screen' }}
            />
          ))}
          <path
            d={histogramPath(histogram.luma, 0, 0, W, H)}
            fill="#e8ecf4"
            fillOpacity="0.08"
          />
          <path
            d={histogramPath(histogram.luma, 0, 0, W, H)}
            fill="none"
            stroke="#e8ecf4"
            strokeWidth="1"
            strokeOpacity="0.55"
          />
          {[0.25, 0.5, 0.75].map((t) => (
            <line key={t} x1={t * W} y1="0" x2={t * W} y2={H}
              stroke="#1d222c" strokeWidth="1" />
          ))}
          <line x1="0" y1={H - 0.5} x2={W} y2={H - 0.5} stroke="#242a35" strokeWidth="1" />
          <text x="2" y="9" fill="#5f6878" fontSize="8">阴影</text>
          <text x={W - 2} y="9" textAnchor="end" fill="#5f6878" fontSize="8">高光</text>
        </svg>
      ) : (
        <div className="flex items-center justify-center text-[11px] text-faint"
          style={{ height }}>
          渲染目标预览后显示直方图
        </div>
      )}
      <div className="sr-only">{bins} 段直方图</div>
    </div>
  )
}

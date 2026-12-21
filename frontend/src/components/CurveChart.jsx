import { cn } from '../utils.js'

const W = 260
const H = 120
const PAD_X = 10
const PAD_Y = 10

function clamp01(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(1, n))
}

function buildPoints(profile) {
  const arr = Array.isArray(profile) ? profile : []
  if (!arr.length) return []
  return arr.map((v, i) => {
    const t = arr.length === 1 ? 0 : i / (arr.length - 1)
    const x = PAD_X + t * (W - PAD_X * 2)
    const y = PAD_Y + (1 - clamp01(v)) * (H - PAD_Y * 2)
    return [x, y]
  })
}

function toPath(points) {
  return points.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(2)} ${y.toFixed(2)}`).join(' ')
}

/**
 * 色调曲线图：支持主曲线（目标/拟合）与可选对比曲线（如拟合 gamma96 叠加目标）。
 */
export default function CurveChart({
  curve,
  compareCurve,
  title = '色调曲线',
  subtitle,
  emptyText = '暂无曲线数据',
  primaryLabel = '目标亮度',
  compareLabel = '拟合 gamma96',
  className,
}) {
  const primary = buildPoints(curve)
  const compare = buildPoints(compareCurve)
  const hasCurve = primary.length > 0
  const hasCompare = compare.length > 0
  const fillPath = hasCurve
    ? `${toPath(primary)} L${primary[primary.length - 1][0].toFixed(2)} ${H - PAD_Y} L${primary[0][0].toFixed(2)} ${H - PAD_Y} Z`
    : ''

  return (
    <div className={cn('space-y-2', className)}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[12.5px] font-medium text-ink">{title}</span>
        {subtitle ? <span className="truncate font-mono text-[10.5px] text-faint">{subtitle}</span> : null}
      </div>
      <div className="rounded-lg border border-line bg-bg/50 p-2">
        <svg viewBox={`0 0 ${W} ${H}`} className="block h-[130px] w-full" role="img" aria-label={title}>
          <defs>
            <linearGradient id="curveFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#f0a35e" stopOpacity="0.22" />
              <stop offset="100%" stopColor="#f0a35e" stopOpacity="0.02" />
            </linearGradient>
          </defs>
          <rect x={PAD_X} y={PAD_Y} width={W - PAD_X * 2} height={H - PAD_Y * 2}
            fill="rgba(255,255,255,0.015)" stroke="#242a35" strokeWidth="1" />
          {[0.25, 0.5, 0.75].map((t) => (
            <g key={t} stroke="#1d222c" strokeWidth="1">
              <line x1={PAD_X + t * (W - PAD_X * 2)} y1={PAD_Y}
                x2={PAD_X + t * (W - PAD_X * 2)} y2={H - PAD_Y} />
              <line x1={PAD_X} y1={PAD_Y + t * (H - PAD_Y * 2)}
                x2={W - PAD_X} y2={PAD_Y + t * (H - PAD_Y * 2)} />
            </g>
          ))}
          <line x1={PAD_X} y1={H - PAD_Y} x2={W - PAD_X} y2={PAD_Y}
            stroke="#3a4352" strokeWidth="1" strokeDasharray="3 4" />
          {hasCurve ? (
            <>
              <path d={fillPath} fill="url(#curveFill)" />
              <path d={toPath(primary)} fill="none" stroke="#f0a35e" strokeWidth="1.8"
                strokeLinecap="round" strokeLinejoin="round" />
            </>
          ) : null}
          {hasCompare ? (
            <path d={toPath(compare)} fill="none" stroke="#6aa6f0" strokeWidth="1.6"
              strokeDasharray="4 3" strokeLinecap="round" strokeLinejoin="round" />
          ) : null}
          {!hasCurve ? (
            <text x={W / 2} y={H / 2 + 4} textAnchor="middle" fill="#5f6878" fontSize="11">
              {emptyText}
            </text>
          ) : null}
        </svg>
        <div className="mt-1 flex items-center justify-between gap-2 text-[10px] text-faint">
          <span>输入亮度 0 → 1</span>
          <span className="flex items-center gap-2">
            {hasCurve ? (
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-[2px] w-3 bg-accent" />
                {primaryLabel}
              </span>
            ) : null}
            {hasCompare ? (
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-[2px] w-3 border-t border-dashed border-info" />
                {compareLabel}
              </span>
            ) : null}
          </span>
        </div>
      </div>
    </div>
  )
}

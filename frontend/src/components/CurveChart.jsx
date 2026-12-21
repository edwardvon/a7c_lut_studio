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
  xLabel = '输入亮度 0 → 1',
  className,
  compact = false,
  height = 130,
}) {
  const primary = buildPoints(curve)
  const compare = buildPoints(compareCurve)
  const hasCurve = primary.length > 0
  const hasCompare = compare.length > 0

  return (
    <div className={cn(compact ? 'space-y-1' : 'space-y-2', className)}>
      <div className="flex items-baseline justify-between gap-2">
        <span className={cn('font-medium text-ink', compact ? 'text-[11px]' : 'text-[12.5px]')}>{title}</span>
        {subtitle && !compact ? <span className="truncate font-mono text-[10.5px] text-faint">{subtitle}</span> : null}
      </div>
      <div className={cn('rounded-lg border border-line bg-bg/50', compact ? 'p-1.5' : 'p-2')}>
        <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" style={{ height }} role="img" aria-label={title}>
          <rect x={PAD_X} y={PAD_Y} width={W - PAD_X * 2} height={H - PAD_Y * 2}
            fill="rgba(255,255,255,0.015)" stroke="#242a35" strokeWidth="1" />
          {[0.25, 0.5, 0.75].map((t) => (
            <g key={t} stroke="#1d222c" strokeWidth="1">
              <line x1={PAD_X + t * (W - PAD_X * 2)} y1={PAD_Y}
                x2={PAD_X + t * (W - PAD_X * 2)} y2={H - PAD_Y} />
              <line x1={PAD_X} y1={PAD_Y + t * (H - PAD_Y * 2)}
                x2={W - PAD_X} y2={H - PAD_Y} />
            </g>
          ))}
          <line x1={PAD_X} y1={H - PAD_Y} x2={W - PAD_X} y2={PAD_Y}
            stroke="#3a4352" strokeWidth="1" strokeDasharray="3 4" />
          {hasCurve ? (
            <path d={toPath(primary)} fill="none" stroke="#f0a35e" strokeWidth="2"
              strokeLinecap="round" strokeLinejoin="round" />
          ) : null}
          {hasCompare ? (
            <path d={toPath(compare)} fill="none" stroke="#6aa6f0" strokeWidth="1.8"
              strokeDasharray="4 3" strokeLinecap="round" strokeLinejoin="round" />
          ) : null}
          {!hasCurve ? (
            <text x={W / 2} y={H / 2 + 4} textAnchor="middle" fill="#5f6878" fontSize="11">
              {emptyText}
            </text>
          ) : null}
        </svg>
        <div className="mt-0.5 flex justify-between px-[3px] font-mono text-[9px] text-faint">
          <span>0</span>
          <span>0.5</span>
          <span>1</span>
        </div>
        <div className={cn(
          'flex items-center justify-between gap-2 border-t border-line/60 text-faint',
          compact ? 'mt-0.5 pt-1 text-[9px]' : 'mt-1 pt-1.5 text-[10px]',
        )}>
          {compact ? <span /> : <span className="truncate">{xLabel}</span>}
          <span className="flex shrink-0 items-center gap-2">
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

import { useEffect, useMemo, useState } from 'react'
import { cn } from '../utils.js'
import { Slider } from './ui.jsx'
import { IconRefresh } from './Icons.jsx'
import CurveEditor from './CurveEditor.jsx'

function isIdentityCurve(points) {
  return Array.isArray(points) && points.length === 2
    && Math.abs(Number(points[0][0])) < 1e-6 && Math.abs(Number(points[0][1])) < 1e-6
    && Math.abs(Number(points[1][0]) - 1) < 1e-6 && Math.abs(Number(points[1][1]) - 1) < 1e-6
}

function quantize(def, raw) {
  const n = Number(String(raw).replace(',', '.'))
  if (!Number.isFinite(n)) return null
  const lo = Number(def.min)
  const hi = Number(def.max)
  const step = Number(def.step) || 1
  const clamped = Math.max(lo, Math.min(hi, n))
  const q = lo + Math.round((clamped - lo) / step) * step
  const decimals = def.decimals ?? 0
  return Number(q.toFixed(decimals))
}

function unitOf(def) {
  if (def.unit !== undefined) return def.unit
  return '%'
}

function ValueField({ def, value, onChange, disabled }) {
  const decimals = def.decimals ?? 0
  const [focused, setFocused] = useState(false)
  const [text, setText] = useState('')
  const current = Number(value ?? def.default)
  const display = focused ? text : current.toFixed(decimals)

  return (
    <span className="flex shrink-0 items-center gap-0.5">
      <input
        type="text"
        inputMode="decimal"
        disabled={disabled}
        value={display}
        aria-label={`${def.label}数值`}
        onFocus={(e) => {
          setFocused(true)
          setText(current.toFixed(decimals))
          e.target.select?.()
        }}
        onChange={(e) => {
          const raw = e.target.value
          setText(raw)
          const q = quantize(def, raw)
          if (q !== null && q !== current) onChange(q)
        }}
        onBlur={() => {
          setFocused(false)
          const q = quantize(def, text)
          if (q !== null && q !== current) onChange(q)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.currentTarget.blur()
          if (e.key === 'Escape') {
            setText(current.toFixed(decimals))
            e.currentTarget.blur()
          }
        }}
        className="w-[48px] rounded border border-line bg-bg/60 px-1.5 py-0.5 text-right font-mono text-[11px] text-ink transition-colors focus:border-accent/60 focus:ring-1 focus:ring-accent/20 disabled:opacity-45"
      />
      <span className="w-4 text-right text-[10px] text-faint">{unitOf(def)}</span>
    </span>
  )
}

function SliderRow({ def, value, changed, onChange, disabled }) {
  const current = Number(value ?? def.default)
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          title={`双击重置「${def.label}」`}
          onDoubleClick={() => !disabled && onChange(def.default)}
          className="flex min-w-0 items-center gap-1.5 text-left text-[12px] text-dim"
        >
          <span>{def.label}</span>
          {changed ? <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" /> : null}
        </button>
        <span className="flex items-center gap-1">
          {changed && !disabled ? (
            <button
              type="button"
              title={`重置${def.label}`}
              aria-label={`重置${def.label}`}
              onClick={() => onChange(def.default)}
              className="rounded p-0.5 text-faint transition-colors hover:bg-panel3 hover:text-ink"
            >
              <IconRefresh className="h-3 w-3" />
            </button>
          ) : null}
          <ValueField def={def} value={current} onChange={onChange} disabled={disabled} />
        </span>
      </div>
      <Slider
        value={current}
        min={def.min}
        max={def.max}
        step={def.step}
        disabled={disabled}
        onChange={(v) => onChange(v)}
      />
    </div>
  )
}

function SplitTonePreview({ value }) {
  const shHue = Number(value?.split_shadow_hue ?? 210) % 360
  const shSat = Number(value?.split_shadow_sat ?? 0)
  const hiHue = Number(value?.split_highlight_hue ?? 40) % 360
  const hiSat = Number(value?.split_highlight_sat ?? 0)
  const balance = Number(value?.split_balance ?? 0)
  const shColor = `hsl(${shHue} ${Math.max(0, Math.min(100, shSat))}% 38%)`
  const hiColor = `hsl(${hiHue} ${Math.max(0, Math.min(100, hiSat))}% 64%)`
  const mid = 50 - balance * 0.28
  return (
    <div className="space-y-1.5">
      <div
        className="h-9 w-full rounded-lg border border-line"
        style={{
          background: `linear-gradient(90deg, ${shColor} 0%, #6d7178 ${Math.max(15, mid - 18)}%, #b9bcc1 ${Math.min(85, mid + 18)}%, ${hiColor} 100%)`,
        }}
      />
      <div className="flex items-center justify-between text-[10px] text-faint">
        <span className="inline-flex items-center gap-1">
          <span className="h-2 w-2 rounded-full border border-white/20" style={{ background: shColor }} />
          阴影
        </span>
        <span className="font-mono">平衡 {balance > 0 ? `+${balance}` : balance}</span>
        <span className="inline-flex items-center gap-1">
          高光
          <span className="h-2 w-2 rounded-full border border-white/20" style={{ background: hiColor }} />
        </span>
      </div>
    </div>
  )
}

/** 专业预调节面板：影调 / 色彩 / 颜色混合(HSL) / 分离色调 标签页 + 固定强度栏。 */
export default function PreAdjustPanel({
  defs = [],
  groups = [],
  channels = [],
  curveChannels = [],
  histogram = null,
  value = {},
  onChange,
  disabled = false,
  strengthLabel = '强度（与未预调目标混合）',
}) {
  const tabs = useMemo(() => groups.filter((g) => g.key !== 'effect'), [groups])
  const [activeGroup, setActiveGroup] = useState(() => tabs[0]?.key || 'tone')
  const [activeChannel, setActiveChannel] = useState(() => channels[0]?.key || 'red')

  useEffect(() => {
    if (tabs.length && !tabs.some((g) => g.key === activeGroup)) setActiveGroup(tabs[0].key)
  }, [tabs, activeGroup])

  const byKey = useMemo(() => {
    const map = {}
    for (const d of defs) map[d.key] = d
    return map
  }, [defs])

  const current = (key) => Number(value?.[key] ?? byKey[key]?.default ?? 0)
  const isChanged = (def) => Math.abs(current(def.key) - Number(def.default)) > 1e-9
  const applyPatch = (patch) => onChange?.(patch)
  const setDef = (def, v) => applyPatch({ [def.key]: v })
  const resetDefs = (list) => {
    const patch = {}
    for (const d of list) patch[d.key] = d.default
    applyPatch(patch)
  }

  const groupDefs = (key) => defs.filter((d) => d.group === key)
  const curveChanged = useMemo(() => {
    const curves = value?.curves
    if (!curves) return false
    return curveChannels.some((ch) => !isIdentityCurve(curves[ch.key]))
  }, [value?.curves, curveChannels])
  const groupChanged = (key) => (key === 'curve' ? curveChanged : groupDefs(key).some(isChanged))
  const channelDefs = (chKey) => defs.filter((d) => d.group === 'hsl' && d.channel === chKey)
  const channelChanged = (chKey) => channelDefs(chKey).some(isChanged)

  const activeItems = groupDefs(activeGroup)
  const strengthDef = byKey.strength
  const splitItems = groupDefs('split')
  const selectedChannel = channels.find((c) => c.key === activeChannel) || channels[0]

  return (
    <div className="space-y-3">
      {/* 标签页 */}
      <div
        className="grid gap-1 rounded-lg border border-line bg-bg/50 p-1"
        style={{ gridTemplateColumns: `repeat(${Math.max(1, tabs.length)}, minmax(0, 1fr))` }}
      >
        {tabs.map((g) => {
          const active = g.key === activeGroup
          const changed = groupChanged(g.key)
          return (
            <button
              key={g.key}
              type="button"
              onClick={() => setActiveGroup(g.key)}
              className={cn(
                'relative inline-flex items-center justify-center whitespace-nowrap rounded-md px-1 py-1.5 text-[11px] font-medium transition-colors',
                active ? 'bg-panel3 text-ink shadow-sm shadow-black/30' : 'text-dim hover:text-ink',
              )}
            >
              {g.label}
              {changed ? <span className="absolute top-1 right-1 h-1.5 w-1.5 rounded-full bg-accent" /> : null}
            </button>
          )
        })}
      </div>

      {/* 当前分组内容 */}
      {activeGroup === 'curve' ? (
        <CurveEditor
          channels={curveChannels}
          value={value?.curves}
          histogram={histogram}
          onChange={(nextCurves) => applyPatch({ curves: nextCurves })}
          disabled={disabled}
        />
      ) : activeGroup === 'hsl' ? (
        <div className="space-y-3">
          <div className="grid grid-cols-8 gap-1">
            {channels.map((ch) => {
              const active = ch.key === selectedChannel?.key
              const changed = channelChanged(ch.key)
              return (
                <button
                  key={ch.key}
                  type="button"
                  title={ch.label}
                  aria-label={`选择${ch.label}通道`}
                  onClick={() => setActiveChannel(ch.key)}
                  className={cn(
                    'relative flex h-8 items-center justify-center rounded-md border transition-all',
                    active ? 'border-accent/80 ring-2 ring-accent/30' : 'border-line hover:border-line2',
                  )}
                >
                  <span
                    className="h-4 w-4 rounded-full border border-white/25"
                    style={{ background: ch.color }}
                  />
                  {changed ? (
                    <span className="absolute -top-1 -right-1 h-2 w-2 rounded-full border border-bg bg-accent" />
                  ) : null}
                </button>
              )
            })}
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-[12px] font-medium text-ink">
              <span className="h-2.5 w-2.5 rounded-full" style={{ background: selectedChannel?.color }} />
              {selectedChannel?.label} 色带
            </span>
            <span className="flex items-center gap-2">
              {channelDefs(selectedChannel?.key).some(isChanged) && !disabled ? (
                <button
                  type="button"
                  onClick={() => resetDefs(channelDefs(selectedChannel?.key))}
                  className="text-[11px] text-faint transition-colors hover:text-accent"
                >
                  重置色带
                </button>
              ) : null}
              <span className="text-[10.5px] text-faint">H 色相 ±30° · S ±80% · L ±45%</span>
            </span>
          </div>
          <div className="space-y-3">
            {channelDefs(selectedChannel?.key).map((d) => (
              <SliderRow
                key={d.key}
                def={{ ...d, label: { h: '色相', s: '饱和度', l: '明亮度' }[d.aspect] || d.label }}
                value={current(d.key)}
                changed={isChanged(d)}
                onChange={(v) => setDef(d, v)}
                disabled={disabled}
              />
            ))}
          </div>
        </div>
      ) : activeGroup === 'split' ? (
        <div className="space-y-3">
          <SplitTonePreview value={value} />
          <div className="space-y-3">
            {splitItems.map((d) => (
              <SliderRow
                key={d.key}
                def={d}
                value={current(d.key)}
                changed={isChanged(d)}
                onChange={(v) => setDef(d, v)}
                disabled={disabled}
              />
            ))}
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[10.5px] text-faint">双击项目名称可重置</span>
            {activeItems.some(isChanged) && !disabled ? (
              <button
                type="button"
                onClick={() => resetDefs(activeItems)}
                className="text-[11px] text-faint transition-colors hover:text-accent"
              >
                重置本页
              </button>
            ) : null}
          </div>
          <div className="space-y-3">
            {activeItems.map((d) => (
              <SliderRow
                key={d.key}
                def={d}
                value={current(d.key)}
                changed={isChanged(d)}
                onChange={(v) => setDef(d, v)}
                disabled={disabled}
              />
            ))}
          </div>
        </div>
      )}

      {/* 固定强度栏 */}
      {strengthDef ? (
        <div className="border-t border-line pt-3">
          <SliderRow
            def={{ ...strengthDef, label: strengthLabel }}
            value={current(strengthDef.key)}
            changed={isChanged(strengthDef)}
            onChange={(v) => setDef(strengthDef, v)}
            disabled={disabled}
          />
        </div>
      ) : null}
    </div>
  )
}

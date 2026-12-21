import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  apiFetch,
  studioApproveDraft,
  studioConfig,
  studioCopyDraft,
  studioDeleteDraft,
  studioGetDraft,
  studioImportLookBundle,
  studioInspectLookBundle,
  studioListDrafts,
  studioLookFromLibrary,
  studioLookPreview,
  studioPatchDraft,
} from '../api.js'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import {
  Badge,
  EmptyState,
  Modal,
  Notice,
  PageHeader,
  SearchInput,
  Spinner,
} from '../components/ui.jsx'
import BuiltinPicker from '../components/BuiltinPicker.jsx'
import CurveChart from '../components/CurveChart.jsx'
import Histogram from '../components/Histogram.jsx'
import PreAdjustPanel from '../components/PreAdjustPanel.jsx'
import SplitCompare from '../components/SplitCompare.jsx'
import {
  IconAlert,
  IconChevronLeft,
  IconCircleCheck,
  IconCopy,
  IconDownload,
  IconImage,
  IconInfo,
  IconRefresh,
  IconSliders,
  IconTrash,
  IconUpload,
  IconWand,
} from '../components/Icons.jsx'
import { ADJUST_DEFS, cn, fmtAdjustValue, fmtSize } from '../utils.js'

const FORMAT_LABEL = '已有 Look 微调'
const STATUS_META = {
  preview: { label: '待微调', tone: 'accent' },
  awaiting: { label: '待验收', tone: 'warn' },
  training: { label: '处理中', tone: 'info' },
  approved: { label: '已入库', tone: 'good' },
  failed: { label: '失败', tone: 'bad' },
}
const VIEW_MODES = [
  { key: 'before', label: '源 Look' },
  { key: 'split', label: '分屏对比' },
  { key: 'after', label: '微调后' },
  { key: 'diff', label: '差异 ×4' },
]
const GRADE_KEYS = new Set([
  'exposure', 'contrast', 'highlights', 'shadows', 'whites', 'blacks', 'fade',
  'temperature', 'tint', 'vibrance', 'saturation', 'hue', 'strength',
])
const MATRIX_GRADE_KEYS = ['exposure', 'temperature', 'tint', 'vibrance', 'saturation', 'hue', 'fade']
const DEFAULT_GRADE = {
  exposure: 0,
  contrast: 0,
  highlights: 0,
  shadows: 0,
  whites: 0,
  blacks: 0,
  fade: 0,
  temperature: 0,
  tint: 0,
  vibrance: 0,
  saturation: 0,
  hue: 0,
  strength: 100,
  curves: { rgb: [[0, 0], [1, 1]] },
}
const COEF_LABELS = ['剪切 1', '剪切 2', '剪切 3', '剪切 4', '增益 1', '增益 2', '增益 3', '增益 4']

function byteLen(text) {
  return new TextEncoder().encode(String(text || '')).length
}

function validateMetaClient(meta) {
  let err = ''
  const name = String(meta?.look_name ?? '')
  if (!name.trim()) err = '显示名不能为空'
  else if (byteLen(name) > 63) err = '显示名最长 63 字节（UTF-8）'
  else if (/[\u0000-\u001f\u007f]/.test(name)) err = '显示名不能包含控制字符'
  if (err) return err
  const lid = String(meta?.look_id ?? '')
  if (!lid.trim()) err = '唯一 ID 不能为空'
  else if (byteLen(lid) > 31) err = '唯一 ID 最长 31 字节（UTF-8）'
  else if (/[\u0000-\u001f\u007f]/.test(lid)) err = '唯一 ID 不能包含控制字符'
  if (err) return err
  const rev = Number(meta?.revision)
  if (!Number.isInteger(rev) || rev < 1 || rev > 4294967295) err = '修订号需为 1..4294967295 的整数'
  return err
}

function suggestPackName(meta) {
  const clean = (text) => Array.from(String(text || ''))
    .filter((ch) => ch.charCodeAt(0) < 128 && /[A-Za-z0-9._-]/.test(ch))
    .join('')
    .replace(/^[._-]+|[._-]+$/g, '')
    .slice(0, 56)
  return clean(meta?.look_name) || clean(meta?.look_id) || 'tuned_look'
}

function preloadImage(src) {
  return new Promise((resolve) => {
    if (!src) {
      resolve(false)
      return
    }
    const img = new Image()
    img.onload = () => resolve(true)
    img.onerror = () => resolve(false)
    img.src = src
  })
}

function defaultResetControls(draft) {
  const baseDefaults = draft?.look?.base?.defaults || {
    contrast: 0, highlights: 0, shadows: 0, saturation: 0, fade: 0, strength10: 10,
  }
  return {
    schema: 'studio-look-tune/2',
    grade: {
      ...DEFAULT_GRADE,
      curves: { rgb: [[0, 0], [1, 1]] },
    },
    defaults: { ...baseDefaults },
    matrix_override: null,
    coef8_override: null,
  }
}

function normalizeLoadedControls(ctrl, draft) {
  const baseDefaults = draft?.look?.base?.defaults || {
    contrast: 0, highlights: 0, shadows: 0, saturation: 0, fade: 0, strength10: 10,
  }
  if (!ctrl || typeof ctrl !== 'object') return defaultResetControls(draft)
  if (ctrl.grade) {
    return {
      ...ctrl,
      schema: 'studio-look-tune/2',
      grade: { ...DEFAULT_GRADE, ...ctrl.grade, curves: { rgb: [[0, 0], [1, 1]], ...(ctrl.grade.curves || {}) } },
      defaults: { ...baseDefaults, ...(ctrl.defaults || {}) },
    }
  }
  // 兼容旧 studio-look-tune/1（common/tone）草稿
  const common = ctrl.common || {}
  const tone = ctrl.tone || {}
  const grade = {
    ...DEFAULT_GRADE,
    exposure: common.exposure ?? 0,
    temperature: common.temperature ?? 0,
    tint: common.tint ?? 0,
    saturation: common.vibrance ?? 0,
    contrast: tone.contrast ?? 0,
    blacks: tone.black ? -Math.min(100, Math.round((Number(tone.black) * 100) / 60)) : 0,
    highlights: tone.highlight ? -Math.min(100, Math.round((Number(tone.highlight) * 100) / 60)) : 0,
    strength: 100,
    curves: { rgb: [[0, 0], [1, 1]] },
  }
  return {
    schema: 'studio-look-tune/2',
    grade,
    defaults: { ...baseDefaults, ...(ctrl.defaults || {}) },
    matrix_override: ctrl.matrix_override ?? null,
    coef8_override: ctrl.coef8_override ?? null,
  }
}

function originLine(summary = {}, origin = {}) {
  if (origin.kind === 'library' || summary.source_kind === 'library') {
    const pack = origin.pack_name || summary.pack_name || '素材库'
    return `素材库 · ${pack}${origin.slot ? ` · 槽 ${origin.slot}` : ''}`
  }
  if (origin.kind === 'upload' || summary.source_kind === 'upload') {
    return `上传包 · ${origin.filename || summary.filename || '.bin'}${origin.slot ? ` · 槽 ${origin.slot}` : ''}`
  }
  return '已有 Look'
}

function SliderRow({ label, value, min, max, step, display, note, disabled, onChange, onReset }) {
  const num = Number(value)
  return (
    <div className={cn('space-y-1', disabled && 'opacity-55')}>
      <div className="flex items-center justify-between gap-2 text-[11.5px]">
        <span className="text-dim">{label}</span>
        <span className="flex items-center gap-1.5">
          <span className="font-mono text-[11px] text-ink">{display ?? value}</span>
          {onReset ? (
            <button
              type="button"
              className="rounded px-1 text-[10px] text-faint transition-colors hover:bg-panel3 hover:text-accent"
              onClick={onReset}
              disabled={disabled}
              title="重置为 0 / 默认"
            >
              ↺
            </button>
          ) : null}
        </span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={Number.isFinite(num) ? num : min}
        disabled={disabled}
        onChange={(e) => onChange(Number(e.target.value))}
        className="h-1.5 w-full cursor-pointer disabled:cursor-not-allowed"
        style={{ accentColor: '#f0a35e' }}
      />
      {note ? <div className="text-[10px] leading-snug text-faint">{note}</div> : null}
    </div>
  )
}

function CellNumber({ value, min, max, disabled, onChange }) {
  const [text, setText] = useState(String(value ?? ''))
  useEffect(() => {
    setText(String(value ?? ''))
  }, [value])
  const commit = () => {
    const num = Number(text)
    if (!Number.isFinite(num)) {
      setText(String(value ?? ''))
      return
    }
    const next = Math.max(min, Math.min(max, Math.round(num)))
    setText(String(next))
    if (next !== value) onChange(next)
  }
  return (
    <input
      type="text"
      inputMode="numeric"
      value={text}
      disabled={disabled}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
      }}
      className="field w-full px-1 py-1 text-center font-mono text-[11px] disabled:opacity-55"
    />
  )
}

/* ============================== 入口 / 来源选择 ============================== */

export default function LookTunePage() {
  const { draftId } = useParams()
  if (draftId) return <LookTuneWorkspace key={draftId} draftId={draftId} />
  return <LookTuneHome />
}

function LookTuneHome() {
  const toast = useToast()
  const confirm = useConfirm()
  const navigate = useNavigate()
  const [looks, setLooks] = useState([])
  const [looksLoading, setLooksLoading] = useState(true)
  const [looksError, setLooksError] = useState('')
  const [drafts, setDrafts] = useState([])
  const [draftsLoading, setDraftsLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [packFilter, setPackFilter] = useState('')
  const [busy, setBusy] = useState('')
  const [pending, setPending] = useState(null)
  const fileRef = useRef(null)

  const loadLooks = useCallback(async () => {
    setLooksLoading(true)
    try {
      const d = await apiFetch('/api/library/looks')
      setLooks(d.looks || [])
      setLooksError('')
    } catch (e) {
      setLooksError(e.message || '加载素材库 Look 失败')
    } finally {
      setLooksLoading(false)
    }
  }, [])

  const loadDrafts = useCallback(async () => {
    setDraftsLoading(true)
    try {
      const d = await studioListDrafts()
      setDrafts((d.drafts || []).filter((it) => it.format === 'look'))
    } catch (e) {
      toast.error(e.message || '加载微调草稿失败')
    } finally {
      setDraftsLoading(false)
    }
  }, [toast])

  useEffect(() => {
    loadLooks()
    loadDrafts()
  }, [loadLooks, loadDrafts])

  const packNames = useMemo(
    () => Array.from(new Set(looks.map((l) => l.pack_name).filter(Boolean))),
    [looks],
  )
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return looks.filter((l) => {
      if (packFilter && l.pack_name !== packFilter) return false
      if (!q) return true
      return [l.name, l.look_id, l.code, l.pack_name].some((v) =>
        String(v || '').toLowerCase().includes(q))
    })
  }, [looks, query, packFilter])

  const pickLibrary = async (look) => {
    if (busy) return
    setBusy(`lib:${look.id}`)
    try {
      const res = await studioLookFromLibrary(look.id)
      toast.success('已创建 Look 微调草稿')
      navigate(`/studio/look/${res.draft.id}`)
    } catch (e) {
      toast.error(e.message || '创建微调草稿失败')
    } finally {
      setBusy('')
    }
  }

  const pickUpload = async (files) => {
    const file = files?.[0]
    if (!file) return
    if (!/\.bin$/i.test(file.name)) {
      toast.error('只支持 ZVLOOK01 .bin 包（v1/v2）')
      return
    }
    setBusy('inspect')
    try {
      const info = await studioInspectLookBundle(file)
      if (info.count === 1) {
        setBusy('import')
        const res = await studioImportLookBundle(file, 1)
        toast.success('已创建 Look 微调草稿')
        navigate(`/studio/look/${res.draft.id}`)
      } else {
        setPending({ file, info })
      }
    } catch (e) {
      toast.error(e.message || '解析 Look 包失败')
    } finally {
      setBusy('')
    }
  }

  const confirmSlot = async (slot) => {
    if (!pending || busy) return
    setBusy(`slot:${slot}`)
    try {
      const res = await studioImportLookBundle(pending.file, slot)
      setPending(null)
      toast.success('已创建 Look 微调草稿')
      navigate(`/studio/look/${res.draft.id}`)
    } catch (e) {
      toast.error(e.message || '导入失败')
    } finally {
      setBusy('')
    }
  }

  const handleCopy = async (item) => {
    try {
      const res = await studioCopyDraft(item.id)
      toast.success('已复制为新的微调草稿')
      if (res?.draft?.id) navigate(`/studio/look/${res.draft.id}`)
      else loadDrafts()
    } catch (e) {
      toast.error(e.message || '复制草稿失败')
    }
  }

  const handleDelete = async (item) => {
    const ok = await confirm({
      title: `删除微调草稿「${item.meta?.look_name || item.filename}」？`,
      message: '将删除草稿及源配方副本，不影响素材库中已入库的包。',
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await studioDeleteDraft(item.id)
      toast.success('草稿已删除')
      loadDrafts()
    } catch (e) {
      toast.error(e.message || '删除失败')
    }
  }

  return (
    <div className="mx-auto max-w-[1500px] p-3 sm:p-6">
      <div className="mb-2">
        <Link to="/studio" className="btn-ghost -ml-2 px-2 py-1 text-[12px]">
          <IconChevronLeft className="h-4 w-4" />
          滤镜工坊
        </Link>
      </div>
      <PageHeader
        title="Look 微调"
        desc="从素材库或上传的 .bin 包选取已有 Look，直接编辑机内原生参数；实时预览走机内前向模型，全程不走训练拟合。"
      />

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,0.65fr)]">
        <section className="panel overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-3 sm:px-4">
            <div className="flex items-center gap-2">
              <IconSliders className="h-4 w-4 text-accent" />
              <span className="text-[13.5px] font-semibold text-ink">从素材库选取</span>
              <Badge tone="default">{filtered.length}</Badge>
            </div>
            <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
              <select
                className="field w-[150px] flex-1 py-1.5 sm:w-[170px] sm:flex-none"
                value={packFilter}
                onChange={(e) => setPackFilter(e.target.value)}
              >
                <option value="">全部来源包</option>
                {packNames.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
              <SearchInput
                value={query}
                onChange={setQuery}
                placeholder="搜索名称 / ID / 短码"
                className="w-full sm:w-[220px]"
              />
            </div>
          </div>
          {looksError ? (
            <div className="p-4">
              <Notice tone="bad" action={
                <button type="button" className="btn-ghost shrink-0 px-2 py-1 text-[12px]" onClick={loadLooks}>
                  <IconRefresh className="h-3.5 w-3.5" />重试
                </button>
              }>
                加载素材库失败：{looksError}
              </Notice>
            </div>
          ) : looksLoading ? (
            <div className="flex items-center justify-center gap-2 px-6 py-16 text-[12.5px] text-dim">
              <Spinner className="h-4 w-4 text-accent" />
              正在加载素材库 Look…
            </div>
          ) : filtered.length === 0 ? (
            <EmptyState
              icon={IconWand}
              title={looks.length ? '没有匹配的 Look' : '素材库还没有 Look'}
              desc={looks.length ? '调整搜索词或来源包筛选试试' : '先在素材库导入包，或直接上传 .bin 包'}
              className="py-14"
            />
          ) : (
            <div className="max-h-[560px] overflow-auto">
              <div className="hidden min-w-[600px] md:block">
                <table className="w-full text-left text-[12.5px]">
                  <thead className="sticky top-0 z-10 bg-panel2 text-[11.5px] text-faint">
                    <tr>
                      <th className="w-16 px-4 py-2.5 font-medium">短码</th>
                      <th className="px-2 py-2.5 font-medium">Look</th>
                      <th className="px-2 py-2.5 font-medium">来源包</th>
                      <th className="px-2 py-2.5 font-medium">格式</th>
                      <th className="px-4 py-2.5 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line/60">
                    {filtered.map((l) => (
                      <tr key={l.id} className="transition-colors hover:bg-panel2/40">
                        <td className="px-4 py-2.5 font-mono text-[11.5px] text-accent">{l.code}</td>
                        <td className="px-2 py-2.5">
                          <div className="truncate font-medium text-ink" title={l.name}>{l.name}</div>
                          <div className="truncate font-mono text-[10.5px] text-faint" title={l.look_id}>{l.look_id}</div>
                        </td>
                        <td className="max-w-[180px] truncate px-2 py-2.5 text-dim" title={l.pack_name}>{l.pack_name}</td>
                        <td className="px-2 py-2.5">
                          <div className="flex items-center gap-1">
                            <Badge tone={l.is_v2 ? 'info' : 'warn'}>v{l.is_v2 ? 2 : 1}</Badge>
                            {l.grid_enabled ? <Badge tone="default">网格</Badge> : null}
                          </div>
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <button
                            type="button"
                            className="btn-primary px-3 py-1.5 text-[12px]"
                            disabled={Boolean(busy)}
                            onClick={() => pickLibrary(l)}
                          >
                            {busy === `lib:${l.id}` ? <Spinner className="h-3.5 w-3.5" /> : <IconSliders className="h-3.5 w-3.5" />}
                            微调
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="divide-y divide-line/60 md:hidden">
                {filtered.map((l) => (
                  <div key={l.id} className="flex items-center gap-2 p-3">
                    <span className="font-mono text-[11px] text-accent">{l.code}</span>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[12.5px] font-medium text-ink">{l.name}</div>
                      <div className="truncate text-[11px] text-faint">{l.pack_name}</div>
                    </div>
                    <button
                      type="button"
                      className="btn-primary shrink-0 px-2.5 py-1.5 text-[11.5px]"
                      disabled={Boolean(busy)}
                      onClick={() => pickLibrary(l)}
                    >
                      {busy === `lib:${l.id}` ? <Spinner className="h-3.5 w-3.5" /> : '微调'}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>

        <div className="space-y-4">
          <section className="panel p-4">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">上传已有 Look 包</span>
              <Badge tone="info">.bin · v1 / v2</Badge>
            </div>
            <p className="text-[11.5px] leading-relaxed text-dim">
              上传 ZVLOOK01 <span className="font-mono text-ink">.bin</span> 包，单 Look 直接进入微调；
              多 Look 包会先列出槽位供选择。上传只在本机解析，不会自动进入素材库。
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary"
                onClick={() => fileRef.current?.click()}
                disabled={Boolean(busy)}
              >
                {busy === 'inspect' || busy === 'import' ? <Spinner className="h-3.5 w-3.5" /> : <IconUpload className="h-3.5 w-3.5" />}
                选择 .bin 包
              </button>
              <span className="text-[11px] text-faint">单包 ≤ 64 MB</span>
            </div>
            <input
              ref={fileRef}
              type="file"
              accept=".bin"
              className="hidden"
              onChange={(e) => {
                const files = e.target.files ? Array.from(e.target.files) : []
                e.target.value = ''
                pickUpload(files)
              }}
            />
          </section>

          <section className="panel space-y-2 p-4 text-[11.5px] leading-relaxed text-dim">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-ink">
              <IconInfo className="h-4 w-4 text-accent" />
              微调口径说明
            </div>
            <p>
              所有调整都会直接写进 <span className="font-mono text-ink">ZVLOOK01 v2</span> 字段：
              机内默认参数（defaults）、96 点 <span className="font-mono text-ink">gamma96</span> 曲线、
              3×3 色彩矩阵与 8 项色度系数；405 网格保留源 Look 原值。
            </p>
            <p>
              预览使用机内前向模型（matrix → gamma96 → coef8 → 405 网格），不使用训练拟合；
              导出的新 Look 在机内默认状态下应与预览一致。
            </p>
            <p className="text-faint">
              微调会生成新的 Look ID 与名称（默认加 <span className="font-mono">-tune</span> /「微调」后缀），
              不会覆盖原 Look。
            </p>
          </section>
        </div>
      </div>

      <section className="panel mt-4 overflow-hidden">
        <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
          <div className="flex items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink">微调草稿</span>
            <Badge tone="default">{drafts.length}</Badge>
          </div>
          <button type="button" className="btn-ghost px-2 py-1 text-[11.5px]" onClick={loadDrafts}>
            <IconRefresh className="h-3.5 w-3.5" />
            刷新
          </button>
        </div>
        {draftsLoading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-[12.5px] text-dim">
            <Spinner className="h-4 w-4 text-accent" />
            正在加载草稿…
          </div>
        ) : drafts.length === 0 ? (
          <div className="px-4 py-10 text-center text-[12px] text-dim">
            还没有 Look 微调草稿。从上方素材库选一个 Look，或上传 .bin 包开始。
          </div>
        ) : (
          <div className="grid gap-3 p-3 sm:grid-cols-2 xl:grid-cols-3">
            {drafts.map((item) => {
              const st = STATUS_META[item.status] || STATUS_META.preview
              const summary = item.summary || {}
              return (
                <div key={item.id} className="panel flex flex-col p-3.5">
                  <div className="flex items-start gap-2.5">
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line2 bg-panel2 text-accent">
                      <IconSliders className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="truncate text-[12.5px] font-medium text-ink" title={item.filename}>
                          {item.meta?.look_name || item.filename}
                        </span>
                        <Badge tone="info">{FORMAT_LABEL}</Badge>
                        {item.copied_from ? <Badge tone="default">副本</Badge> : null}
                      </div>
                      <div className="mt-1 truncate font-mono text-[10.5px] text-faint">
                        {item.meta?.look_id || '-'} · v{summary.source_version || '?'}
                      </div>
                    </div>
                    <Badge tone={st.tone}>{st.label}</Badge>
                  </div>
                  <div className="mt-2.5 line-clamp-2 text-[11.5px] leading-relaxed text-faint">
                    {originLine(summary, { kind: summary.source_kind, pack_name: summary.pack_name, slot: summary.slot })}
                    {summary.grid_enabled ? ' · 含 405 网格' : ' · 无网格'}
                  </div>
                  <div className="mt-1 text-[11px] text-faint">
                    更新于 {item.updated_at}
                    {item.result?.pack_name ? ` · 已入库 ${item.result.pack_name}` : ''}
                  </div>
                  <div className="mt-3 flex items-center justify-between gap-1 border-t border-line pt-2.5">
                    <button
                      type="button"
                      className="btn-primary px-3 py-1.5 text-[12px]"
                      onClick={() => navigate(`/studio/look/${item.id}`)}
                    >
                      打开微调
                    </button>
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        className="btn-ghost px-2 py-1.5 text-[11.5px] text-faint hover:text-ink"
                        onClick={() => handleCopy(item)}
                        title="复制配方与控件状态为新草稿"
                      >
                        <IconCopy className="h-3.5 w-3.5" />
                        复制
                      </button>
                      <button
                        type="button"
                        className="btn-ghost px-2 py-1.5 text-[11.5px] text-faint hover:text-bad"
                        onClick={() => handleDelete(item)}
                      >
                        <IconTrash className="h-3.5 w-3.5" />
                        删除
                      </button>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      <Modal
        open={Boolean(pending)}
        onClose={() => (busy ? null : setPending(null))}
        title="选择要微调的 Look"
        subtitle={pending ? `${pending.file.name} · ZVLOOK01 v${pending.info.version} · ${pending.info.count} 个 Look` : ''}
        size="lg"
        busy={Boolean(busy)}
      >
        {pending ? (
          <div className="space-y-2">
            {pending.info.entries.map((ent) => (
              <div
                key={ent.slot}
                className="flex items-center gap-3 rounded-lg border border-line bg-bg/40 px-3 py-2.5"
              >
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-panel3 font-mono text-[11px] text-accent">
                  {ent.slot}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-[12.5px] font-medium text-ink">{ent.name}</span>
                    <Badge tone={ent.is_v2 ? 'info' : 'warn'}>v{ent.is_v2 ? 2 : 1}</Badge>
                    {ent.grid_enabled ? <Badge tone="default">含 405 网格</Badge> : null}
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10.5px] text-faint">
                    {ent.id} · rev {ent.revision} · 短码 {ent.code}
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-primary shrink-0 px-2.5 py-1.5 text-[12px]"
                  disabled={Boolean(busy)}
                  onClick={() => confirmSlot(ent.slot)}
                >
                  {busy === `slot:${ent.slot}` ? <Spinner className="h-3.5 w-3.5" /> : '选择'}
                </button>
              </div>
            ))}
          </div>
        ) : null}
      </Modal>
    </div>
  )
}

/* ============================== 微调工作区 ============================== */

function LookTuneWorkspace({ draftId }) {
  const toast = useToast()
  const navigate = useNavigate()
  const [draft, setDraft] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [controls, setControls] = useState(null)
  const [meta, setMeta] = useState(null)
  const [metaError, setMetaError] = useState('')
  const [cfg, setCfg] = useState(null)
  const [builtins, setBuiltins] = useState([])
  const [builtinId, setBuiltinId] = useState('iso100')
  const [preview, setPreview] = useState(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState('')
  const [viewMode, setViewMode] = useState('split')
  const [saveState, setSaveState] = useState('idle')
  const [saveError, setSaveError] = useState('')
  const [approving, setApproving] = useState(false)
  const [packName, setPackName] = useState('')
  const [packTouched, setPackTouched] = useState(false)

  const controlsRef = useRef(null)
  const metaRef = useRef(null)
  const draftRef = useRef(null)
  const imageRef = useRef({ kind: 'builtin', id: 'iso100' })
  const seqRef = useRef(0)
  const saveTimerRef = useRef(null)
  const previewTimerRef = useRef(null)
  const metaTimerRef = useRef(null)
  const savingRef = useRef(false)
  const pendingSaveRef = useRef(null)
  const saveChainRef = useRef(Promise.resolve())

  const locked = draft?.status === 'approved'

  const imageForId = (id) => (
    String(id || '').startsWith('custom:')
      ? { kind: 'custom', id }
      : { kind: 'builtin', id: id || 'iso100' }
  )

  const runPreview = useCallback(async (ctrl, image) => {
    const seq = ++seqRef.current
    setPreviewLoading(true)
    setPreviewError('')
    try {
      const res = await studioLookPreview(draftId, { controls: ctrl, image })
      if (seq !== seqRef.current) return
      await Promise.all([
        preloadImage(res.urls?.before),
        preloadImage(res.urls?.after),
        preloadImage(res.urls?.diff),
      ])
      if (seq !== seqRef.current) return
      setPreview(res)
    } catch (e) {
      if (seq === seqRef.current && e?.name !== 'AbortError') {
        setPreviewError(e.message || '预览渲染失败')
      }
    } finally {
      if (seq === seqRef.current) setPreviewLoading(false)
    }
  }, [draftId])

  const flushSave = useCallback(() => {
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    const run = async () => {
      while (savingRef.current) {
        await new Promise((r) => setTimeout(r, 50))
      }
      const pending = pendingSaveRef.current
      if (!pending) return
      pendingSaveRef.current = null
      savingRef.current = true
      setSaveState('saving')
      try {
        const res = await studioPatchDraft(draftId, { look_controls: pending })
        setDraft(res.draft)
        draftRef.current = res.draft
        if (!pendingSaveRef.current) {
          setSaveState('saved')
          setSaveError('')
        }
      } catch (e) {
        if (!pendingSaveRef.current) pendingSaveRef.current = pending
        setSaveState('error')
        setSaveError(e.message || '保存失败')
        throw e
      } finally {
        savingRef.current = false
      }
    }
    const chain = saveChainRef.current.then(run, run)
    saveChainRef.current = chain.catch(() => {})
    return chain
  }, [draftId])

  const flushMeta = useCallback(async () => {
    if (metaTimerRef.current) {
      clearTimeout(metaTimerRef.current)
      metaTimerRef.current = null
    }
    const current = metaRef.current
    if (!current) return
    const err = validateMetaClient(current)
    if (err) throw new Error(err)
    const res = await studioPatchDraft(draftId, {
      meta: {
        look_name: current.look_name,
        look_id: current.look_id,
        revision: Number(current.revision),
      },
    })
    setDraft(res.draft)
    draftRef.current = res.draft
    const nextMeta = res.draft?.meta || current
    metaRef.current = nextMeta
    setMeta(nextMeta)
  }, [draftId])

  const schedulePreview = useCallback((ctrl) => {
    if (previewTimerRef.current) clearTimeout(previewTimerRef.current)
    previewTimerRef.current = setTimeout(() => {
      runPreview(ctrl, imageRef.current)
    }, 220)
  }, [runPreview])

  const applyControls = useCallback((next) => {
    if (!next || locked) return
    controlsRef.current = next
    setControls(next)
    pendingSaveRef.current = next
    setSaveState('saving')
    if (saveTimerRef.current) clearTimeout(saveTimerRef.current)
    saveTimerRef.current = setTimeout(() => {
      flushSave().catch(() => {})
    }, 520)
    schedulePreview(next)
  }, [flushSave, locked, schedulePreview])

  useEffect(() => {
    let alive = true
    setLoading(true)
    setLoadError('')
    ;(async () => {
      try {
        const [d, conf, bis] = await Promise.all([
          studioGetDraft(draftId),
          studioConfig().catch(() => null),
          apiFetch('/api/preview/builtin').catch(() => ({ items: [] })),
        ])
        if (!alive) return
        if (d.draft?.source?.format !== 'look') {
          setLoadError('该草稿不是 Look 微调草稿')
          return
        }
        const ctrl = normalizeLoadedControls(d.draft.look?.controls, d.draft)
        setDraft(d.draft)
        draftRef.current = d.draft
        setControls(ctrl)
        controlsRef.current = ctrl
        const initialMeta = {
          look_name: d.draft.meta?.look_name || '',
          look_id: d.draft.meta?.look_id || '',
          revision: d.draft.meta?.revision ?? 1,
          short_code: d.draft.meta?.short_code || '',
        }
        setMeta(initialMeta)
        metaRef.current = initialMeta
        setPackName(suggestPackName(initialMeta))
        setCfg(conf)
        setBuiltins(bis.items || [])
        imageRef.current = { kind: 'builtin', id: 'iso100' }
        setBuiltinId('iso100')
        runPreview(ctrl, imageRef.current)
      } catch (e) {
        if (alive) setLoadError(e.message || '读取草稿失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current)
      if (previewTimerRef.current) clearTimeout(previewTimerRef.current)
      if (metaTimerRef.current) clearTimeout(metaTimerRef.current)
    }
  }, [draftId, runPreview])

  const frameItems = cfg?.training_frames?.items || []
  const customPreviewItems = useMemo(
    () => frameItems.filter((f) => f.source === 'custom').map((f) => ({
      id: f.id,
      filename: f.filename,
      name: f.filename,
      size: f.size,
      ready: true,
      custom: true,
      default: false,
      urls: { before: `/api/studio/frames/${encodeURIComponent(f.id)}/preview` },
    })),
    [frameItems],
  )
  const previewItems = useMemo(
    () => [...customPreviewItems, ...builtins],
    [customPreviewItems, builtins],
  )
  const currentBuiltin = previewItems.find((b) => b.id === builtinId) || previewItems.find((b) => b.ready)
  const lookDefs = useMemo(
    () => (cfg?.pre_adjust_defs || []).filter((d) => GRADE_KEYS.has(d.key)),
    [cfg],
  )
  const lookGroups = useMemo(
    () => (cfg?.pre_adjust_groups || []).filter((g) => ['tone', 'curve', 'color'].includes(g.key)),
    [cfg],
  )
  const lookCurveChannels = useMemo(
    () => (cfg?.curve_channels || []).filter((c) => c.key === 'rgb'),
    [cfg],
  )

  const handleSelectImage = (item) => {
    setBuiltinId(item.id)
    imageRef.current = imageForId(item.id)
    runPreview(controlsRef.current, imageRef.current)
  }

  const patchGrade = (patch) => {
    const cur = controlsRef.current
    if (!cur || locked) return
    const prevGrade = cur.grade || DEFAULT_GRADE
    const nextGrade = { ...prevGrade, ...patch }
    if (patch.curves) {
      nextGrade.curves = { ...(prevGrade.curves || {}), ...patch.curves }
    }
    const next = { ...cur, grade: nextGrade }
    if (MATRIX_GRADE_KEYS.some((k) => k in patch)) next.matrix_override = null
    applyControls(next)
  }
  const patchDefaults = (key, value) => {
    const cur = controlsRef.current
    applyControls({
      ...cur,
      defaults: { ...cur.defaults, [key]: Math.round(Number(value)) },
    })
  }
  const resetControl = () => {
    if (!draftRef.current || locked) return
    applyControls(defaultResetControls(draftRef.current))
  }

  const effectiveMatrix = controls?.matrix_override || preview?.effective?.matrix || draft?.look?.base?.matrix || []
  const effectiveCoef = controls?.coef8_override || preview?.effective?.model_coef8 || []
  const baseGamma = draft?.look?.base?.gamma96 || []
  const effGamma = preview?.effective?.gamma96 || baseGamma

  const setMatrixCell = (idx, val) => {
    const cur = controlsRef.current
    const next = cur.matrix_override
      ? [...cur.matrix_override]
      : [...(preview?.effective?.matrix || draft?.look?.base?.matrix || new Array(9).fill(0))]
    next[idx] = val
    applyControls({ ...cur, matrix_override: next })
  }
  const setCoefCell = (idx, val) => {
    const cur = controlsRef.current
    const next = cur.coef8_override
      ? [...cur.coef8_override]
      : [...(preview?.effective?.model_coef8 || new Array(8).fill(0))]
    next[idx] = val
    applyControls({ ...cur, coef8_override: next })
  }

  const handleMetaField = (key, value) => {
    if (locked) return
    const next = { ...(metaRef.current || {}), [key]: value }
    metaRef.current = next
    setMeta(next)
    const err = validateMetaClient(next)
    setMetaError(err)
    if (err) return
    if (metaTimerRef.current) clearTimeout(metaTimerRef.current)
    metaTimerRef.current = setTimeout(async () => {
      try {
        const res = await studioPatchDraft(draftId, {
          meta: {
            look_name: next.look_name,
            look_id: next.look_id,
            revision: Number(next.revision),
          },
        })
        setDraft(res.draft)
        draftRef.current = res.draft
        setMetaError('')
      } catch (e) {
        setMetaError(e.message || '滤镜信息保存失败')
      }
    }, 550)
  }

  const handleExport = async (fmt) => {
    try {
      await flushSave()
      if (!locked) await flushMeta()
      const resp = await fetch(`/api/studio/drafts/${encodeURIComponent(draftId)}/export?format=${fmt}`)
      if (!resp.ok) {
        let msg = `导出失败 (${resp.status})`
        try {
          const data = await resp.json()
          msg = data.message || msg
        } catch {
          /* ignore */
        }
        throw new Error(msg)
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${(metaRef.current?.look_id || 'look')}_${fmt}.bin`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      toast.success(`已导出 ${fmt} 包`)
    } catch (e) {
      toast.error(e.message || '导出失败')
    }
  }

  const handleApprove = async () => {
    if (!draft || locked) return
    if (!packName.trim()) {
      toast.warn('请填写入库包名')
      return
    }
    const mErr = validateMetaClient(metaRef.current || {})
    if (mErr) {
      toast.error(mErr)
      return
    }
    setApproving(true)
    try {
      await flushSave()
      await flushMeta()
      const res = await studioApproveDraft(draftId, { pack_name: packName.trim() })
      setDraft(res.draft)
      draftRef.current = res.draft
      toast.success(res.duplicate ? '已关联素材库中的同名包' : '已入库到素材库')
    } catch (e) {
      toast.error(e.message || '入库失败')
    } finally {
      setApproving(false)
    }
  }

  const handleCopy = async () => {
    if (!draft) return
    try {
      await flushSave()
      if (!locked) await flushMeta()
      const res = await studioCopyDraft(draftId)
      toast.success('已复制为新的微调草稿')
      if (res?.draft?.id) navigate(`/studio/look/${res.draft.id}`)
    } catch (e) {
      toast.error(e.message || '复制失败')
    }
  }

  if (loading) {
    return (
      <div className="mx-auto max-w-[1500px] p-3 sm:p-6">
        <div className="panel flex items-center justify-center gap-2 py-24 text-[13px] text-dim">
          <Spinner className="h-4 w-4 text-accent" />
          正在读取 Look 微调草稿…
        </div>
      </div>
    )
  }
  if (loadError || !draft || !controls || !meta) {
    return (
      <div className="mx-auto max-w-[1500px] p-3 sm:p-6">
        <div className="mb-3">
          <Link to="/studio/look" className="btn-ghost -ml-2 px-2 py-1 text-[12px]">
            <IconChevronLeft className="h-4 w-4" />
            Look 微调
          </Link>
        </div>
        <Notice tone="bad">{loadError || '草稿不存在或已删除'}</Notice>
      </div>
    )
  }

  const summary = draft.report?.summary || {}
  const origin = draft.look?.origin || {}
  const statusInfo = STATUS_META[draft.status] || STATUS_META.preview
  const pack = draft.result?.pack
  const beforeSrc = preview?.urls?.before
  const afterSrc = preview?.urls?.after
  const activeSrc = preview?.urls?.[viewMode]
  const qualityWarnings = preview?.quality?.warnings || summary.quality?.warnings || []

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Link to="/studio/look" className="btn-ghost -ml-2 px-2 py-1 text-[12px]">
          <IconChevronLeft className="h-4 w-4" />
          Look 微调
        </Link>
        <span className="truncate text-[13px] font-semibold text-ink" title={draft.filename}>
          {meta.look_name || draft.filename}
        </span>
        <Badge tone="info">{FORMAT_LABEL}</Badge>
        <Badge tone="default">v{summary.source_version || 1}</Badge>
        <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge>
        {locked ? <Badge tone="good">已锁定</Badge> : null}
        <div className="ml-auto flex items-center gap-2">
          {!locked ? (
            saveState === 'saving' ? (
              <span className="inline-flex items-center gap-1.5 text-[11.5px] text-dim">
                <Spinner className="h-3.5 w-3.5" />
                保存中…
              </span>
            ) : saveState === 'saved' ? (
              <span className="text-[11.5px] text-good">已保存</span>
            ) : saveState === 'error' ? (
              <span className="inline-flex items-center gap-1 text-[11.5px] text-bad" title={saveError}>
                <IconAlert className="h-3.5 w-3.5" />
                保存失败
              </span>
            ) : null
          ) : null}
          <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={handleCopy}>
            <IconCopy className="h-3.5 w-3.5" />
            复制草稿
          </button>
        </div>
      </div>

      {locked ? (
        <Notice tone="good" className="mb-3">
          该微调草稿已入库封装（包「{pack?.name || draft.result?.pack_name}」），参数已锁定。
          需要继续调整请点击右上角「复制草稿」生成新草稿。
        </Notice>
      ) : null}

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_390px]">
        {/* 左：预览 + 曲线/直方图/来源 */}
        <div className="min-w-0 space-y-3">
          <section className="panel overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1.5">
                  <IconImage className="h-4 w-4 text-faint" />
                  <span className="text-[13px] font-semibold text-ink">机内渲染对比</span>
                </div>
                <BuiltinPicker
                  items={previewItems}
                  currentId={currentBuiltin?.id || builtinId}
                  loading={false}
                  onSelect={handleSelectImage}
                />
                <div className="flex items-center gap-0.5 rounded-lg border border-line bg-bg/50 p-0.5">
                  {VIEW_MODES.map((m) => (
                    <button
                      key={m.key}
                      type="button"
                      onClick={() => setViewMode(m.key)}
                      className={cn(
                        'rounded-md px-2 py-1 text-[11px] font-medium transition-colors',
                        viewMode === m.key ? 'bg-panel3 text-ink' : 'text-dim hover:text-ink',
                      )}
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex items-center gap-2 text-[11px]">
                {previewLoading ? (
                  <span className="inline-flex items-center gap-1.5 text-accent">
                    <Spinner className="h-3.5 w-3.5" />
                    渲染中…
                  </span>
                ) : preview ? (
                  <span className="font-mono text-faint">
                    {preview.elapsed_ms} ms · {preview.width}×{preview.height}
                  </span>
                ) : null}
              </div>
            </div>
            <div className="p-3 sm:p-4">
              {previewError ? (
                <Notice tone="bad" className="mb-3" action={
                  <button
                    type="button"
                    className="btn-ghost shrink-0 px-2 py-1 text-[12px]"
                    onClick={() => runPreview(controlsRef.current, imageRef.current)}
                  >
                    <IconRefresh className="h-3.5 w-3.5" />
                    重试
                  </button>
                }>
                  预览失败：{previewError}
                </Notice>
              ) : null}
              <div className="relative overflow-hidden rounded-lg border border-line bg-black/75">
                {!preview ? (
                  <div className="flex items-center justify-center" style={{ aspectRatio: '3 / 2' }}>
                    <div className="flex items-center gap-2 text-[12px] text-dim">
                      <Spinner className="h-5 w-5 text-accent" />
                      正在渲染源 Look 与微调后效果…
                    </div>
                  </div>
                ) : viewMode === 'split' ? (
                  <SplitCompare
                    beforeSrc={beforeSrc}
                    afterSrc={afterSrc}
                    beforeLabel="源 Look"
                    afterLabel="微调后 · 机内默认渲染"
                    alt={`${meta.look_name} Look 微调预览`}
                    initial={50}
                  />
                ) : (
                  <img
                    src={activeSrc}
                    alt={`${meta.look_name} ${viewMode}`}
                    className="block h-auto w-full"
                    draggable={false}
                  />
                )}
                {previewLoading && preview ? (
                  <span className="absolute top-2 right-2 rounded-md bg-black/65 px-2 py-1 text-[10.5px] text-accent">
                    更新中…
                  </span>
                ) : null}
              </div>
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-faint">
                <span>
                  {originLine(summary, origin)}
                  {' '}· 源 Look <span className="font-mono text-dim">{summary.look_id || '-'}</span>
                  {summary.grid_enabled ? ' · 含 405 网格（保留）' : ' · 无网格'}
                </span>
                <span className="font-mono">
                  预览样张：{currentBuiltin?.filename || builtinId}
                </span>
              </div>
            </div>
          </section>

          <div className="grid items-start gap-3 lg:grid-cols-2">
            <section className="panel p-4">
              <CurveChart
                curve={effGamma.map((v) => Number(v) / 1023)}
                compareCurve={baseGamma.map((v) => Number(v) / 1023)}
                title="gamma96 色调曲线"
                subtitle="96 点 10-bit · 直接写回 Look"
                primaryLabel="微调后"
                compareLabel="源 Look"
                xLabel="矩阵后线性输入 0 → 1"
              />
              <p className="mt-2 text-[11px] leading-relaxed text-faint">
                曲线图显示 gamma96 的生效结果（含影调滑杆与 RGB 主曲线映射）；所有改动都直接写入机内条目。
              </p>
            </section>

            <section className="panel p-4">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold text-ink">直方图与质量</span>
                {preview?.quality?.level ? (
                  <Badge tone={qualityWarnings.length ? 'warn' : 'good'}>
                    {qualityWarnings.length ? '提示' : '通过'}
                  </Badge>
                ) : null}
              </div>
              <Histogram histogram={preview?.histogram} />
              <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[10.5px] text-faint">
                <span>
                  网格顶轨 {preview?.quality?.stats?.grid_rails ?? summary.quality?.stats?.grid_rails ?? 0}
                  /{preview?.quality?.stats?.grid_total ?? 1215}
                </span>
                <span>网格：{summary.grid_enabled ? '启用（源 Look 保留）' : '未启用'}</span>
                {preview?.effective?.defaults ? (
                  <span>强度 {Number(preview.effective.defaults.strength10) / 10}</span>
                ) : null}
              </div>
              {qualityWarnings.length ? (
                <div className="mt-2 space-y-1">
                  {qualityWarnings.map((w) => (
                    <Notice key={`${w.key}-${w.detail}`} tone="warn">
                      {w.label}：{w.detail}
                    </Notice>
                  ))}
                </div>
              ) : null}
            </section>
          </div>
        </div>

        {/* 右：专业参数面板 */}
        <div className="min-w-0 space-y-3">
          <section className="panel p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <div>
                <div className="text-[13px] font-semibold text-ink">专业微调</div>
                <div className="mt-0.5 text-[11px] text-faint">
                  与预调节同款影调 / 曲线 / 色彩控件；确定性映射到 Look 原生字段
                </div>
              </div>
              <button
                type="button"
                className="btn-ghost shrink-0 px-2 py-1 text-[11.5px]"
                onClick={resetControl}
                disabled={locked}
              >
                <IconRefresh className="h-3 w-3" />
                重置全部
              </button>
            </div>
            <Notice tone="info" className="mb-3">
              曝光/色温/色调/自然饱和度/饱和度/色相写入 3×3 matrix；对比/高光/阴影/白色/黑色/褪色与 RGB 主曲线写入 gamma96。
              HSL 颜色混合与分离色调要改 405 网格或拟合，不在本路径提供。
            </Notice>
            {lookDefs.length ? (
              <PreAdjustPanel
                defs={lookDefs}
                groups={lookGroups}
                channels={cfg?.hsl_channels || []}
                curveChannels={lookCurveChannels}
                histogram={preview?.histogram}
                value={controls.grade || DEFAULT_GRADE}
                onChange={patchGrade}
                disabled={locked}
                strengthLabel="强度（微调效果与源 Look 混合）"
              />
            ) : (
              <div className="flex items-center gap-2 py-4 text-[12px] text-dim">
                <Spinner className="h-4 w-4 text-accent" />
                正在加载预调控件配置…
              </div>
            )}
          </section>

          <section className="panel space-y-2 p-4">
            <div className="text-[13px] font-semibold text-ink">高级：Look 原生字段</div>
            <p className="text-[10.5px] leading-relaxed text-faint">
              日常调色用上方专业微调即可；这里是直接写进机内条目的原始字段，手动修改会覆盖对应的映射值。
            </p>

            <details className="group border-t border-line pt-2">
              <summary className="flex cursor-pointer list-none items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold text-ink">机内默认参数（defaults）</span>
                <span className="text-[10.5px] text-faint">写入 Look entry</span>
              </summary>
              <div className="mt-3 space-y-3">
                {ADJUST_DEFS.map((d) => (
                  <SliderRow
                    key={d.key}
                    label={d.label}
                    value={controls.defaults?.[d.key] ?? 0}
                    min={d.min}
                    max={d.max}
                    step={d.step}
                    display={fmtAdjustValue(d.key, controls.defaults?.[d.key] ?? 0)}
                    disabled={locked}
                    onChange={(v) => patchDefaults(d.key, v)}
                    onReset={controls.defaults?.[d.key] === (d.key === 'strength10' ? 10 : 0)
                      ? undefined
                      : () => patchDefaults(d.key, d.key === 'strength10' ? 10 : 0)}
                  />
                ))}
                <p className="text-[10.5px] leading-relaxed text-faint">
                  相机原生默认微调项（强度 1–10、反差/高光/阴影/饱和 -9..9、褪色 0..9），导出后机内默认即按此显示。
                </p>
              </div>
            </details>

            <details className="group border-t border-line pt-2">
              <summary className="flex cursor-pointer list-none items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-[12.5px] font-semibold text-ink">
                  色彩矩阵 3×3（q10）
                  {controls.matrix_override ? <Badge tone="warn">手动覆盖</Badge> : <Badge tone="default">映射自动</Badge>}
                </span>
                <button
                  type="button"
                  className="btn-ghost px-1.5 py-0.5 text-[11px]"
                  onClick={(e) => {
                    e.preventDefault()
                    applyControls({ ...controlsRef.current, matrix_override: null })
                  }}
                  disabled={locked || !controls.matrix_override}
                >
                  恢复自动
                </button>
              </summary>
              <div className="mt-3 space-y-2">
                <div className="grid grid-cols-3 gap-1.5">
                  {Array.from({ length: 9 }).map((_, idx) => (
                    <CellNumber
                      key={idx}
                      value={effectiveMatrix[idx] ?? 0}
                      min={-4096}
                      max={4096}
                      disabled={locked}
                      onChange={(v) => setMatrixCell(idx, v)}
                    />
                  ))}
                </div>
                <p className="text-[10.5px] leading-relaxed text-faint">
                  手动矩阵优先于影调/色彩映射；修改曝光、色温、色调、饱和度或色相会自动清除手动覆盖。
                  数值范围 -4096..4096（1024 = 1.0）。
                </p>
              </div>
            </details>

            <details className="group border-t border-line pt-2">
              <summary className="flex cursor-pointer list-none items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-[12.5px] font-semibold text-ink">
                  色度系数 coef8（模型域）
                  {controls.coef8_override ? <Badge tone="warn">手动覆盖</Badge> : <Badge tone="default">原 Look</Badge>}
                </span>
                <button
                  type="button"
                  className="btn-ghost px-1.5 py-0.5 text-[11px]"
                  onClick={(e) => {
                    e.preventDefault()
                    applyControls({ ...controlsRef.current, coef8_override: null })
                  }}
                  disabled={locked || !controls.coef8_override}
                >
                  恢复原值
                </button>
              </summary>
              <div className="mt-3 space-y-2">
                <div className="grid grid-cols-4 gap-1.5">
                  {effectiveCoef.map((val, idx) => (
                    <div key={idx} className="space-y-0.5">
                      <div className="text-[10px] text-faint">{COEF_LABELS[idx]}</div>
                      <CellNumber
                        value={val}
                        min={-16384}
                        max={16384}
                        disabled={locked}
                        onChange={(v) => setCoefCell(idx, v)}
                      />
                    </div>
                  ))}
                </div>
                <p className="text-[10.5px] leading-relaxed text-faint">
                  前 4 项为有符号剪切、后 4 项为增益；修改会写回 coef24 基准值并保留源 Look 的
                  delta 组，最终需通过机内设备域校验，越界时预览/保存会报错。
                </p>
              </div>
            </details>
          </section>

          <section className="panel space-y-2.5 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">滤镜信息</span>
              <span className="text-[10.5px] text-faint">新 Look 默认 revision=1</span>
            </div>
            <label className="block space-y-1">
              <span className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="text-dim">机内显示名</span>
                <span className={cn('font-mono text-[10.5px]', byteLen(meta.look_name) > 63 ? 'text-bad' : 'text-faint')}>
                  {byteLen(meta.look_name)} / 63 B
                </span>
              </span>
              <input
                className="field py-1.5"
                value={meta.look_name ?? ''}
                disabled={locked}
                spellCheck={false}
                onChange={(e) => handleMetaField('look_name', e.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="text-dim">唯一 ID（新 Look，不覆盖原 Look）</span>
                <span className={cn('font-mono text-[10.5px]', byteLen(meta.look_id) > 31 ? 'text-bad' : 'text-faint')}>
                  {byteLen(meta.look_id)} / 31 B
                </span>
              </span>
              <input
                className="field py-1.5 font-mono text-[12px]"
                value={meta.look_id ?? ''}
                disabled={locked}
                spellCheck={false}
                onChange={(e) => handleMetaField('look_id', e.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-[11.5px] text-dim">修订号</span>
              <input
                type="number"
                min={1}
                max={4294967295}
                className="field py-1.5 font-mono text-[12px]"
                value={meta.revision ?? 1}
                disabled={locked}
                onChange={(e) => handleMetaField('revision', e.target.value === '' ? '' : Number(e.target.value))}
              />
            </label>
            {metaError ? <span className="block text-[11px] text-bad">{metaError}</span> : null}
          </section>

          <section className="panel space-y-3 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">验收与入库</span>
              {locked ? <Badge tone="good">已入库</Badge> : <Badge tone="warn">待验收</Badge>}
            </div>

            <div className="grid gap-2">
              <button
                type="button"
                className="btn justify-center"
                onClick={() => handleExport('v2')}
              >
                <IconDownload className="h-3.5 w-3.5" />
                导出 v2 包（默认）
              </button>
              <button
                type="button"
                className="btn justify-center"
                onClick={() => handleExport('v1')}
              >
                <IconDownload className="h-3.5 w-3.5" />
                导出 v1 兼容包
              </button>
              <span className="text-[10.5px] leading-relaxed text-faint">
                v2 含 coef24 动态色度，为当前相机生态默认；v1 为 2156 B/条兼容格式（社区旧版壳/工具），导出会丢弃 coef24。
              </span>
            </div>

            {locked && pack ? (
              <>
                <Notice tone="good">
                  已入库：包「{pack.name}」#{pack.id}（{fmtSize(pack.size)}）
                </Notice>
                <div className="grid gap-2">
                  <a className="btn justify-center" href={`/api/library/packs/${pack.id}/download`} download>
                    <IconDownload className="h-3.5 w-3.5" />
                    下载入库包（v2）
                  </a>
                  <a className="btn justify-center" href={`/api/library/packs/${pack.id}/download?format=v1`} download>
                    <IconDownload className="h-3.5 w-3.5" />
                    下载 v1 兼容包
                  </a>
                  <Link to="/library" className="btn-primary justify-center">
                    前往素材库查看
                  </Link>
                </div>
              </>
            ) : (
              <>
                <label className="block space-y-1">
                  <span className="flex items-center justify-between text-[11.5px]">
                    <span className="text-dim">入库包名</span>
                    <span className="font-mono text-[10.5px] text-faint">{packName.length} / 56</span>
                  </span>
                  <input
                    className="field py-1.5 font-mono text-[12px]"
                    value={packName}
                    maxLength={56}
                    spellCheck={false}
                    placeholder="例如 tuned_look"
                    onChange={(e) => {
                      setPackTouched(true)
                      setPackName(e.target.value)
                    }}
                  />
                  <span className="block text-[10.5px] leading-relaxed text-faint">
                    入库生成单 Look ZVLOOK01 v2 包；不覆盖源 Look，素材库可查看详情并再次微调。
                  </span>
                </label>
                <button
                  type="button"
                  className="btn-primary w-full justify-center py-2"
                  disabled={approving || saveState === 'saving' || Boolean(metaError)}
                  onClick={handleApprove}
                >
                  {approving ? <Spinner className="h-3.5 w-3.5" /> : <IconCircleCheck className="h-3.5 w-3.5" />}
                  {approving ? '正在入库…' : '满意，入库为新 Look'}
                </button>
              </>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}

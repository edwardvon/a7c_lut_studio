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
  studioStyleParse,
  studioStyleSimulate,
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
  IconMenu,
  IconRefresh,
  IconSliders,
  IconTrash,
  IconUpload,
  IconWand,
} from '../components/Icons.jsx'
import { ADJUST_DEFS, cn, fmtAdjustValue, fmtSize } from '../utils.js'

const EXTERNAL_STYLE_PROMPT = `你是专业影像调色师。我会给你两张图片：
1) 基础图：用 Sony A7C「Adobe Standard」基础 Look 渲染的样张；
2) 参考风格图：我想接近的目标风格照片。

请根据参考风格图，为「基础图」给出一组全局调色参数，让基础图经过这些参数后，整体影调、白平衡/色偏、饱和度、阴影与高光染色、色彩分离接近参考图的风格。
注意：
- 只迁移整体风格，不要复制参考图的场景内容、构图或物体颜色；
- 以自然肤色、中性灰和不过曝/不死黑为约束，避免极端色偏；
- 只使用下面列出的参数，数值可适度保守；
- 返回结果必须是一个 JSON 对象，不要 Markdown 代码围栏，不要解释文字。

可用参数与范围（全部可选，只返回需要调整的键）：
- 影调：exposure -1.5~1.5（显示域 EV）；contrast/highlights/shadows/whites/blacks -100~100；fade 0~100
- 色彩：temperature/tint/vibrance/saturation -100~100；hue -60~60（整体色相旋转；temperature 正值偏暖，tint 正值偏洋红）
- 颜色混合 HSL（8 色：red/orange/yellow/green/aqua/blue/purple/magenta，每色 _h -60~60、_s -100~100、_l -100~100）
- 分离色调：split_shadow_hue 0~360、split_shadow_sat 0~100、split_highlight_hue 0~360、split_highlight_sat 0~100、split_balance -100~100
- 强度：strength 0~100
- 可选曲线（0~1，x 递增，2~8 个点）：curves: {"rgb":[[0,0],[1,1]],"r":[],"g":[],"b":[]}

请只输出类似下面的 JSON：
{"exposure":0.2,"contrast":15,"highlights":-10,"shadows":12,"whites":5,"blacks":-5,"fade":0,"temperature":12,"tint":-4,"vibrance":10,"saturation":-8,"hue":0,"orange_h":-8,"orange_s":12,"orange_l":4,"blue_h":6,"blue_s":-10,"blue_l":-3,"split_shadow_hue":215,"split_shadow_sat":12,"split_highlight_hue":42,"split_highlight_sat":10,"split_balance":4,"strength":100}`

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
const IDENTITY_CURVES = {
  rgb: [[0, 0], [1, 1]],
  r: [[0, 0], [1, 1]],
  g: [[0, 0], [1, 1]],
  b: [[0, 0], [1, 1]],
}
const FALLBACK_ADJ = {
  exposure: 0, contrast: 0, highlights: 0, shadows: 0, whites: 0, blacks: 0, fade: 0,
  temperature: 0, tint: 0, vibrance: 0, saturation: 0, hue: 0,
  split_shadow_hue: 210, split_shadow_sat: 0,
  split_highlight_hue: 40, split_highlight_sat: 0, split_balance: 0,
  strength: 100,
  curves: IDENTITY_CURVES,
}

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

function cloneJson(value) {
  return JSON.parse(JSON.stringify(value))
}

function makeDefaultAdj(cfg) {
  const src = cfg?.default_pre_adjust
  if (src && typeof src === 'object') {
    const copy = cloneJson(src)
    copy.curves = { ...cloneJson(IDENTITY_CURVES), ...(copy.curves || {}) }
    return copy
  }
  return cloneJson(FALLBACK_ADJ)
}

function defaultResetControls(draft, cfg) {
  return { schema: 'studio-look-tune/3', adj: makeDefaultAdj(cfg) }
}

function normalizeLoadedControls(ctrl, draft, cfg) {
  const adj = makeDefaultAdj(cfg)
  if (!ctrl || typeof ctrl !== 'object') return { schema: 'studio-look-tune/3', adj }
  if (ctrl.adj && typeof ctrl.adj === 'object') {
    const loaded = cloneJson(ctrl.adj)
    const next = { ...adj, ...loaded }
    next.curves = { ...cloneJson(IDENTITY_CURVES), ...(adj.curves || {}), ...(loaded.curves || {}) }
    return { schema: 'studio-look-tune/3', adj: next }
  }
  // 兼容 studio-look-tune/1（common/tone）与 /2（grade）旧草稿
  if (ctrl.grade && typeof ctrl.grade === 'object') {
    const grade = ctrl.grade
    for (const key of ['exposure', 'contrast', 'highlights', 'shadows', 'whites', 'blacks',
      'fade', 'temperature', 'tint', 'vibrance', 'saturation', 'hue', 'strength']) {
      if (grade[key] !== undefined) adj[key] = grade[key]
    }
    if (grade.curves?.rgb) adj.curves.rgb = cloneJson(grade.curves.rgb)
    return { schema: 'studio-look-tune/3', adj }
  }
  const common = ctrl.common || {}
  const tone = ctrl.tone || {}
  if (common.exposure !== undefined) adj.exposure = common.exposure
  if (common.temperature !== undefined) adj.temperature = common.temperature
  if (common.tint !== undefined) adj.tint = common.tint
  if (common.vibrance !== undefined) adj.saturation = common.vibrance
  if (tone.contrast !== undefined) adj.contrast = tone.contrast
  if (tone.black) adj.blacks = -Math.min(100, Math.round((Number(tone.black) * 100) / 60))
  if (tone.highlight) adj.highlights = -Math.min(100, Math.round((Number(tone.highlight) * 100) / 60))
  return { schema: 'studio-look-tune/3', adj }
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

export default function LookTunePage({ onOpenNav } = {}) {
  const { draftId } = useParams()
  if (draftId) return <LookTuneWorkspace key={draftId} draftId={draftId} onOpenNav={onOpenNav} />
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
  const adobeBase = useMemo(
    () => looks.find((l) => /adobe\s*standard/i.test(l.name || ''))
      || looks.find((l) => /adobe[-_ ]?standard/i.test(l.look_id || '')),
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
              <span className="text-[13px] font-semibold text-ink">A7C Adobe Base</span>
              <Badge tone="info">个人风格起点</Badge>
            </div>
            <p className="text-[11.5px] leading-relaxed text-dim">
              以 <span className="font-mono text-ink">Sony ILCE-7C Adobe Standard</span> 作为统一底片，
              在它上面做专业预调、参考图风格模拟或导入参考图，再烘焙成新的个人风格 Look。
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary"
                disabled={!adobeBase || Boolean(busy)}
                onClick={() => adobeBase && pickLibrary(adobeBase)}
              >
                {adobeBase && busy === `lib:${adobeBase.id}` ? <Spinner className="h-3.5 w-3.5" /> : <IconSliders className="h-3.5 w-3.5" />}
                从 Adobe Base 新建风格
              </button>
              {!adobeBase ? (
                <span className="text-[11px] text-faint">
                  {looksLoading ? '正在定位 Adobe Standard…' : '素材库中未找到 Adobe Standard'}
                </span>
              ) : null}
            </div>
          </section>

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

function LookTuneWorkspace({ draftId, onOpenNav }) {
  const toast = useToast()
  const confirm = useConfirm()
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
  const [scopeOpen, setScopeOpen] = useState(true)
  const [showHistogram, setShowHistogram] = useState(true)
  const [showGamma, setShowGamma] = useState(false)
  const [scopePos, setScopePos] = useState(null)
  const [refFile, setRefFile] = useState(null)
  const [refUrl, setRefUrl] = useState('')
  const [refBusy, setRefBusy] = useState(false)
  const [styleMode, setStyleMode] = useState('external')
  const [pastedText, setPastedText] = useState('')
  const [styleParsing, setStyleParsing] = useState(false)
  const [showPrompt, setShowPrompt] = useState(false)
  const scopePanelRef = useRef(null)
  const previewStageRef = useRef(null)
  const refInputRef = useRef(null)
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
  const fastTimerRef = useRef(null)
  const fastInFlightRef = useRef(false)
  const fastPendingRef = useRef(null)
  const finalTimerRef = useRef(null)
  const finalInFlightRef = useRef(false)
  const finalPendingRef = useRef(null)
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

  const runPreviewJob = useCallback(async (ctrl, image, fast) => {
    const seq = ++seqRef.current
    setPreviewLoading(true)
    setPreviewError('')
    try {
      const res = await studioLookPreview(draftId, { controls: ctrl, image, fast })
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

  const drainFinal = useCallback(async () => {
    if (finalInFlightRef.current) return
    const job = finalPendingRef.current
    if (!job) return
    finalPendingRef.current = null
    finalInFlightRef.current = true
    try {
      await runPreviewJob(job.ctrl, job.image, false)
    } finally {
      finalInFlightRef.current = false
      if (finalPendingRef.current && !fastInFlightRef.current && !fastPendingRef.current) {
        drainFinal()
      }
    }
  }, [runPreviewJob])

  const drainFast = useCallback(async () => {
    if (fastInFlightRef.current) return
    const job = fastPendingRef.current
    if (!job) {
      if (finalPendingRef.current && !finalInFlightRef.current) drainFinal()
      return
    }
    fastPendingRef.current = null
    fastInFlightRef.current = true
    try {
      await runPreviewJob(job.ctrl, job.image, true)
    } finally {
      fastInFlightRef.current = false
      if (fastPendingRef.current) drainFast()
      else if (finalPendingRef.current && !finalInFlightRef.current) drainFinal()
    }
  }, [drainFinal, runPreviewJob])

  const queueFastPreview = useCallback((ctrl, image) => {
    if (!ctrl) return
    fastPendingRef.current = { ctrl, image }
    drainFast()
  }, [drainFast])

  const queueFinalPreview = useCallback((ctrl, image) => {
    if (!ctrl) return
    finalPendingRef.current = { ctrl, image }
    if (!fastInFlightRef.current && !fastPendingRef.current) drainFinal()
  }, [drainFinal])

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

  const schedulePreview = useCallback(() => {
    // 拖动期间按节流持续发快速预览（仅网格拟合），停手后再做一次高精度联合细化
    if (!fastTimerRef.current) {
      fastTimerRef.current = setTimeout(() => {
        fastTimerRef.current = null
        queueFastPreview(controlsRef.current, imageRef.current)
      }, 90)
    }
    if (finalTimerRef.current) clearTimeout(finalTimerRef.current)
    finalTimerRef.current = setTimeout(() => {
      finalTimerRef.current = null
      queueFinalPreview(controlsRef.current, imageRef.current)
    }, 750)
  }, [queueFastPreview, queueFinalPreview])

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
    schedulePreview()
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
        const ctrl = normalizeLoadedControls(d.draft.look?.controls, d.draft, conf)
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
        queueFastPreview(ctrl, imageRef.current)
        queueFinalPreview(ctrl, imageRef.current)
      } catch (e) {
        if (alive) setLoadError(e.message || '读取草稿失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current)
      if (fastTimerRef.current) clearTimeout(fastTimerRef.current)
      if (finalTimerRef.current) clearTimeout(finalTimerRef.current)
      if (metaTimerRef.current) clearTimeout(metaTimerRef.current)
    }
  }, [draftId, queueFastPreview, queueFinalPreview])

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

  const handleSelectImage = (item) => {
    setBuiltinId(item.id)
    imageRef.current = imageForId(item.id)
    queueFastPreview(controlsRef.current, imageRef.current)
    queueFinalPreview(controlsRef.current, imageRef.current)
  }

  const patchAdj = (patch) => {
    const cur = controlsRef.current
    if (!cur || locked) return
    const prev = cur.adj || makeDefaultAdj(cfg)
    const nextAdj = { ...prev, ...patch }
    if (patch.curves) {
      nextAdj.curves = { ...(prev.curves || IDENTITY_CURVES), ...patch.curves }
    }
    applyControls({ ...cur, adj: nextAdj })
  }
  const resetControl = () => {
    if (!draftRef.current || locked) return
    applyControls(defaultResetControls(draftRef.current, cfg))
  }

  const handleRefSelect = (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    if (!/\.(jpe?g|png|webp|bmp)$/i.test(file.name || '') && !/^image\//i.test(file.type || '')) {
      toast.error('参考图支持 JPG / PNG / WebP / BMP')
      return
    }
    if (file.size > 24 * 1024 * 1024) {
      toast.error('参考图不能超过 24 MB')
      return
    }
    if (refUrl) URL.revokeObjectURL(refUrl)
    setRefFile(file)
    setRefUrl(URL.createObjectURL(file))
  }

  const runStyleSimulation = async () => {
    if (!refFile || refBusy || locked) return
    setRefBusy(true)
    try {
      const res = await studioStyleSimulate(draftId, refFile)
      const cur = controlsRef.current
      if (!cur || !res?.adj) return
      applyControls({ ...cur, adj: res.adj })
      toast.success('已根据参考图生成初始调色，可继续手动微调')
    } catch (e) {
      toast.error(e.message || '参考图风格分析失败')
    } finally {
      setRefBusy(false)
    }
  }

  const copyStylePrompt = async () => {
    try {
      await navigator.clipboard.writeText(EXTERNAL_STYLE_PROMPT)
      toast.success('提示词已复制，可发给你的 AI')
    } catch {
      setShowPrompt(true)
      toast.error('自动复制失败，请展开提示词手动复制')
    }
  }

  const runParsePasted = async () => {
    if (!pastedText.trim() || styleParsing || locked) return
    setStyleParsing(true)
    try {
      const res = await studioStyleParse(draftId, pastedText)
      const cur = controlsRef.current
      if (!cur || !res?.adj) return
      applyControls({ ...cur, adj: res.adj })
      const n = res.applied_count || 0
      const ig = res.ignored?.length || 0
      toast.success(`已应用返回参数（${n} 项${ig ? `，忽略 ${ig} 项未知字段` : ''}）`)
    } catch (e) {
      toast.error(e.message || '解析返回结果失败')
    } finally {
      setStyleParsing(false)
    }
  }

  const baseGamma = draft?.look?.base?.gamma96 || []
  const effGamma = preview?.effective?.gamma96 || baseGamma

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
      let res
      try {
        res = await studioApproveDraft(draftId, { pack_name: packName.trim() })
      } catch (e) {
        if (e.code !== 'quality_gate') throw e
        const ok = await confirm({
          title: '烘焙质量门禁未通过',
          message: `${e.message || '烘焙精度未通过'}。仍要强制入库吗？记录中会保留该信息。`,
          confirmText: '强制入库',
          danger: true,
        })
        if (!ok) return
        res = await studioApproveDraft(draftId, { pack_name: packName.trim(), force: true })
      }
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

  const startScopeDrag = (e) => {
    if (e.button !== 0) return
    const panel = scopePanelRef.current
    const stage = previewStageRef.current
    if (!panel || !stage) return
    const pr = panel.getBoundingClientRect()
    const sr = stage.getBoundingClientRect()
    const start = {
      px: e.clientX, py: e.clientY,
      x: pr.left - sr.left, y: pr.top - sr.top,
      w: pr.width, h: pr.height, sw: sr.width, sh: sr.height,
    }
    setScopePos({ x: start.x, y: start.y })
    const move = (ev) => {
      const nx = Math.max(4, Math.min(Math.max(4, start.sw - start.w - 4), start.x + ev.clientX - start.px))
      const ny = Math.max(4, Math.min(Math.max(4, start.sh - start.h - 4), start.y + ev.clientY - start.py))
      setScopePos({ x: nx, y: ny })
    }
    const up = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col p-2 sm:p-3 xl:h-full xl:min-h-0 xl:overflow-hidden">
      <div className="mb-2 flex flex-none items-center gap-1.5">
        {onOpenNav ? (
          <button
            type="button"
            onClick={onOpenNav}
            aria-label="打开导航菜单"
            className="btn-ghost -ml-1 p-1.5 lg:hidden"
          >
            <IconMenu className="h-4 w-4" />
          </button>
        ) : null}
        <Link to="/studio/look" className="btn-ghost -ml-1 shrink-0 px-1.5 py-1 text-[11.5px]">
          <IconChevronLeft className="h-3.5 w-3.5" />
          微调
        </Link>
        <span className="min-w-0 truncate text-[12.5px] font-semibold text-ink" title={draft.filename}>
          {meta.look_name || draft.filename}
        </span>
        <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge>
        {locked ? <Badge tone="good">已锁定</Badge> : null}
        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          {!locked ? (
            saveState === 'saving' ? (
              <span className="inline-flex items-center gap-1 text-[10.5px] text-dim">
                <Spinner className="h-3 w-3" />
                保存中
              </span>
            ) : saveState === 'saved' ? (
              <span className="text-[10.5px] text-good">已保存</span>
            ) : saveState === 'error' ? (
              <span className="inline-flex items-center gap-1 text-[10.5px] text-bad" title={saveError}>
                <IconAlert className="h-3 w-3" />
                保存失败
              </span>
            ) : null
          ) : null}
          <button type="button" className="btn px-2 py-1 text-[11px]" onClick={handleCopy}>
            <IconCopy className="h-3 w-3" />
            复制草稿
          </button>
        </div>
      </div>

      <div className="grid items-start gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-[minmax(0,1fr)_410px] xl:items-stretch">
        {/* 左：主预览工作区（视口高度内铺满，照片按 contain 自适应） */}
        <div className="flex min-h-0 min-w-0 flex-col xl:h-full">
          <section className="panel flex min-h-0 flex-1 flex-col overflow-hidden">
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
                <button
                  type="button"
                  className="btn-ghost px-1.5 py-0.5 text-[10.5px]"
                  onClick={() => setScopeOpen((v) => !v)}
                >
                  {scopeOpen ? '隐藏分析' : '显示分析'}
                </button>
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
            <div className="flex min-h-0 flex-1 flex-col p-3 sm:p-4">
              {previewError ? (
                <Notice tone="bad" className="mb-3 flex-none" action={
                  <button
                    type="button"
                    className="btn-ghost shrink-0 px-2 py-1 text-[12px]"
                    onClick={() => {
                      queueFastPreview(controlsRef.current, imageRef.current)
                      queueFinalPreview(controlsRef.current, imageRef.current)
                    }}
                  >
                    <IconRefresh className="h-3.5 w-3.5" />
                    重试
                  </button>
                }>
                  预览失败：{previewError}
                </Notice>
              ) : null}
              <div
                ref={previewStageRef}
                className="relative aspect-[3/2] w-full min-h-0 overflow-hidden rounded-lg border border-line bg-black/75 xl:aspect-auto xl:flex-1"
              >
                {!preview ? (
                  <div className="flex h-full w-full items-center justify-center">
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
                    className="h-full w-full"
                  />
                ) : (
                  <img
                    src={activeSrc}
                    alt={`${meta.look_name} ${viewMode}`}
                    className="block h-full w-full object-contain"
                    draggable={false}
                  />
                )}
                {previewLoading && preview ? (
                  <span className="absolute top-2 right-2 rounded-md bg-black/65 px-2 py-1 text-[10.5px] text-accent">
                    更新中…
                  </span>
                ) : null}

                {scopeOpen ? (
                  <div
                    ref={scopePanelRef}
                    className="absolute z-20 w-[296px] max-w-[calc(100%-16px)] max-h-[calc(100%-16px)] overflow-y-auto rounded-lg border border-line2 bg-bg/92 shadow-2xl shadow-black/55 backdrop-blur"
                    style={scopePos ? { left: scopePos.x, top: scopePos.y } : { right: 12, top: 12 }}
                  >
                    <div
                      onPointerDown={startScopeDrag}
                      className="flex cursor-move touch-none items-center justify-between gap-2 border-b border-line px-2 py-1.5 select-none"
                    >
                      <div className="flex items-center gap-1" onPointerDown={(e) => e.stopPropagation()}>
                        <span className="mr-0.5 text-[10px] font-semibold tracking-wide text-faint">分析</span>
                        <button
                          type="button"
                          onClick={() => setShowHistogram((v) => !v)}
                          className={cn(
                            'rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors',
                            showHistogram ? 'bg-accent/15 text-accent' : 'text-faint hover:bg-panel3 hover:text-ink',
                          )}
                        >
                          直方图
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowGamma((v) => !v)}
                          className={cn(
                            'rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors',
                            showGamma ? 'bg-accent/15 text-accent' : 'text-faint hover:bg-panel3 hover:text-ink',
                          )}
                        >
                          gamma
                        </button>
                      </div>
                      <button
                        type="button"
                        aria-label="隐藏分析"
                        title="隐藏分析"
                        onPointerDown={(e) => e.stopPropagation()}
                        onClick={() => setScopeOpen(false)}
                        className="rounded px-1 text-[12px] leading-none text-faint hover:bg-panel3 hover:text-ink"
                      >
                        ×
                      </button>
                    </div>
                    <div className="space-y-1.5 p-1.5">
                      {showHistogram ? (
                        <Histogram histogram={preview?.histogram} height={86} />
                      ) : null}
                      {showGamma ? (
                        <CurveChart
                          curve={effGamma.map((v) => Number(v) / 1023)}
                          compareCurve={baseGamma.map((v) => Number(v) / 1023)}
                          title="gamma96 色调曲线"
                          subtitle="96 点 10-bit"
                          primaryLabel="微调后"
                          compareLabel="源 Look"
                          height={112}
                        />
                      ) : null}
                      {!showHistogram && !showGamma ? (
                        <div className="py-3 text-center text-[10.5px] text-faint">
                          点击上方开关显示直方图或 gamma
                        </div>
                      ) : null}
                    </div>
                  </div>
                ) : null}
              </div>
              <div className="mt-2 flex flex-none flex-wrap items-center justify-between gap-2 text-[11px] text-faint">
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

        </div>

        {/* 右：独立滚动的专业调参栏 */}
        <div className="flex min-h-0 min-w-0 flex-col xl:h-full">
          <div className="min-h-0 flex-1 space-y-3 xl:overflow-y-auto xl:pr-0.5">
            {locked ? (
              <Notice tone="good">
                该微调草稿已入库封装（包「{pack?.name || draft.result?.pack_name}」），参数已锁定。
                需要继续调整请点击顶部「复制草稿」生成新草稿。
              </Notice>
            ) : null}
            {qualityWarnings.length ? (
              <div className="space-y-1">
                {qualityWarnings.map((w) => (
                  <Notice key={`${w.key}-${w.detail}`} tone={w.severity === 'error' ? 'bad' : 'warn'}>
                    {w.label}：{w.detail}
                  </Notice>
                ))}
              </div>
            ) : null}
            <section className="panel space-y-2.5 p-3.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <IconWand className="h-3.5 w-3.5 text-accent" />
                  <span className="text-[13px] font-semibold text-ink">参考图风格初调</span>
                </div>
                <Badge tone="info">{styleMode === 'external' ? '外部 AI 提示词' : '本地算法'}</Badge>
              </div>
              <div className="grid grid-cols-2 gap-1 rounded-md border border-line bg-bg/50 p-0.5">
                <button
                  type="button"
                  className={`rounded px-2 py-1 text-[11px] transition-colors ${styleMode === 'external' ? 'bg-accent/15 text-accent' : 'text-dim hover:text-ink'}`}
                  onClick={() => setStyleMode('external')}
                >
                  外部 AI 提示词
                </button>
                <button
                  type="button"
                  className={`rounded px-2 py-1 text-[11px] transition-colors ${styleMode === 'local' ? 'bg-accent/15 text-accent' : 'text-dim hover:text-ink'}`}
                  onClick={() => setStyleMode('local')}
                >
                  本地自动初调
                </button>
              </div>
              <p className="text-[10.5px] leading-relaxed text-faint">
                {styleMode === 'external'
                  ? '下载基础图，连同参考图与你自己的 AI 对话（使用下方提示词），把返回的 JSON 粘贴回来解析应用。不接入、不保存任何 API Key。'
                  : '上传参考图，从源 Base Look 的渲染样本中匹配影调、色偏、饱和度与阴影/高光色调，直接生成本地初始调色参数。'}
              </p>
              <input
                ref={refInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/bmp"
                className="hidden"
                onChange={handleRefSelect}
              />
              <div className="flex items-center gap-2">
                {refUrl ? (
                  <img
                    src={refUrl}
                    alt="风格参考图"
                    className="h-12 w-16 shrink-0 rounded border border-line object-cover"
                  />
                ) : (
                  <div className="flex h-12 w-16 shrink-0 items-center justify-center rounded border border-dashed border-line2 text-faint">
                    <IconImage className="h-4 w-4" />
                  </div>
                )}
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    className="btn px-2 py-1 text-[11px]"
                    onClick={() => refInputRef.current?.click()}
                    disabled={refBusy || locked}
                  >
                    <IconUpload className="h-3 w-3" />
                    {refFile ? '更换参考图' : '选择参考图'}
                  </button>
                  {styleMode === 'local' && refFile ? (
                    <button
                      type="button"
                      className="btn-primary px-2 py-1 text-[11px]"
                      onClick={runStyleSimulation}
                      disabled={refBusy || locked}
                    >
                      {refBusy ? <Spinner className="h-3 w-3" /> : <IconWand className="h-3 w-3" />}
                      {refBusy ? '分析中…' : '自动初调'}
                    </button>
                  ) : null}
                  {refFile && refUrl ? (
                    <a
                      href={refUrl}
                      download={refFile.name || 'reference.png'}
                      className="btn-ghost px-1.5 py-1 text-[10.5px]"
                    >
                      <IconDownload className="h-3 w-3" />
                      保存参考图
                    </a>
                  ) : null}
                </div>
              </div>
              {refFile ? (
                <div className="truncate text-[10.5px] text-faint" title={refFile.name}>
                  参考图：{refFile.name}
                </div>
              ) : null}
              {styleMode === 'external' ? (
                <div className="space-y-2 rounded-lg border border-line bg-bg/30 p-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {preview?.urls?.before ? (
                      <a
                        href={preview.urls.before}
                        download={`base_${meta?.look_id || 'adobe_base'}.png`}
                        className="btn px-2 py-1 text-[11px]"
                      >
                        <IconDownload className="h-3 w-3" />
                        下载基础图
                      </a>
                    ) : (
                      <span className="btn px-2 py-1 text-[11px] opacity-50">基础图加载中…</span>
                    )}
                    <button
                      type="button"
                      className="btn px-2 py-1 text-[11px]"
                      onClick={copyStylePrompt}
                    >
                      <IconCopy className="h-3 w-3" />
                      复制提示词
                    </button>
                    <button
                      type="button"
                      className="btn-ghost px-1.5 py-1 text-[10.5px]"
                      onClick={() => setShowPrompt((v) => !v)}
                    >
                      {showPrompt ? '收起提示词' : '查看提示词'}
                    </button>
                  </div>
                  <div className="text-[10px] leading-relaxed text-faint">
                    把「基础图」「参考图」和提示词一起发给你自己的 AI（如 ChatGPT / Gemini / Claude / 豆包），再把 AI 返回的 JSON 粘贴到下面。
                  </div>
                  {showPrompt ? (
                    <pre className="max-h-44 overflow-auto whitespace-pre-wrap rounded-md border border-line bg-bg/60 p-2 font-mono text-[10px] leading-relaxed text-dim">
                      {EXTERNAL_STYLE_PROMPT}
                    </pre>
                  ) : null}
                  <textarea
                    className="field min-h-[88px] w-full resize-y font-mono text-[10.5px] leading-relaxed"
                    placeholder='粘贴 AI 返回的 JSON，例如 {"exposure":0.2,"contrast":15,"temperature":8}'
                    value={pastedText}
                    onChange={(e) => setPastedText(e.target.value)}
                    disabled={styleParsing || locked}
                  />
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[10px] text-faint">支持裸 JSON 或带 ```json 围栏的返回内容</span>
                    <button
                      type="button"
                      className="btn-primary px-2.5 py-1 text-[11px]"
                      onClick={runParsePasted}
                      disabled={!pastedText.trim() || styleParsing || locked}
                    >
                      {styleParsing ? <Spinner className="h-3 w-3" /> : <IconWand className="h-3 w-3" />}
                      {styleParsing ? '解析中…' : '解析并应用'}
                    </button>
                  </div>
                </div>
              ) : null}
            </section>

            <section className="panel p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <div>
                <div className="text-[13px] font-semibold text-ink">专业微调</div>
                <div className="mt-0.5 text-[11px] text-faint">
                  与预调节同款影调 / 曲线 / 色彩 / 颜色混合 / 分离色调控件；完整烘焙进机内 Look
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
              所有专业参数（含 HSL、分离色调、分通道 R/G/B 曲线）都会由烘焙模型写进 405 网格残差，在合法范围内联合细化 matrix / gamma96 / coef8，保留源 Look 的 defaults 与整体风格；预览直接渲染烘焙后的 Look，与机内导出一致。
            </Notice>
            {cfg?.pre_adjust_defs?.length ? (
              <PreAdjustPanel
                defs={cfg.pre_adjust_defs}
                groups={cfg.pre_adjust_groups || []}
                channels={cfg.hsl_channels || []}
                curveChannels={cfg.curve_channels || []}
                histogram={preview?.histogram}
                value={controls.adj || makeDefaultAdj(cfg)}
                onChange={patchAdj}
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
            <div className="flex items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">色彩烘焙模型</span>
              {preview?.bake?.identity ? <Badge tone="default">未调节</Badge> : null}
              {preview?.bake && !preview.bake.identity ? (
                <Badge tone={
                  preview.bake.metrics?.de00_mean > 3.0 || preview.bake.metrics?.de00_p95 > 8.0
                    ? 'bad' : 'info'
                }>
                  {preview.bake.candidate === 'display-map' ? '显示域映射 + 网格' : '源 Look + 网格'}
                  {preview.bake.fast ? ' · 快速预览' : ''}
                  {preview.bake.refined ? ' · 联合细化' : ''}
                </Badge>
              ) : null}
            </div>
            {preview?.bake?.identity ? (
              <Notice tone="good">当前未调节，直接保持源 Look 原配方（零误差）。</Notice>
            ) : preview?.bake?.metrics ? (
              <>
                <div className="grid grid-cols-3 gap-2 text-center">
                  <div className="rounded-lg border border-line bg-bg/40 px-2 py-2">
                    <div className="font-mono text-[15px] text-ink">{Number(preview.bake.metrics.de00_mean).toFixed(2)}</div>
                    <div className="text-[10px] text-faint">ΔE00 均值</div>
                  </div>
                  <div className="rounded-lg border border-line bg-bg/40 px-2 py-2">
                    <div className="font-mono text-[15px] text-ink">{Number(preview.bake.metrics.de00_p95).toFixed(2)}</div>
                    <div className="text-[10px] text-faint">P95</div>
                  </div>
                  <div className="rounded-lg border border-line bg-bg/40 px-2 py-2">
                    <div className="font-mono text-[15px] text-ink">{Number(preview.bake.grid_rail_pct ?? 0).toFixed(1)}%</div>
                    <div className="text-[10px] text-faint">网格顶轨</div>
                  </div>
                </div>
                <p className="text-[10.5px] leading-relaxed text-faint">
                  全色域验证集（合成色立体 + 内置 RAW 像素，含极端合成色）：对比“源 Look + 预调节目标”与“烘焙后机内渲染”，并联合细化 matrix/gamma96/coef8 + 405 网格。
                  均值 ≤1.5 / P95 ≤4.0 且顶轨 &lt;10% 为通过；超出会给出提示或入库阻断（可强制）。
                </p>
              </>
            ) : (
              <p className="text-[11px] text-faint">修改任意参数后自动建立烘焙模型并更新精度指标。</p>
            )}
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
    </div>
  )
}

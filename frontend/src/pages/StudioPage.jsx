import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  apiFetch,
  studioApproveDraft,
  studioCancelTraining,
  studioConfig,
  studioCopyDraft,
  studioDeleteDraft,
  studioDeleteFrame,
  studioDraftJob,
  studioDraftResult,
  studioEvaluateDraft,
  studioGetDraft,
  studioImportFile,
  studioImportFrame,
  studioListDrafts,
  studioPatchDraft,
  studioPreviewDraft,
  studioReviewImage,
  studioStartTraining,
} from '../api.js'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import { useBareLayout } from '../context/ChromeContext.jsx'
import {
  Badge,
  DropSurface,
  EmptyState,
  Notice,
  PageHeader,
  Spinner,
} from '../components/ui.jsx'
import BuiltinPicker from '../components/BuiltinPicker.jsx'
import CurveChart from '../components/CurveChart.jsx'
import Histogram from '../components/Histogram.jsx'
import PreAdjustPanel from '../components/PreAdjustPanel.jsx'
import {
  ColorDistributionChart,
  ImageHistogramPanel,
  MatrixHeatmap,
  RgbResponseCurves,
} from '../components/ReviewAnalysis.jsx'
import SplitCompare from '../components/SplitCompare.jsx'
import {
  IconAlert,
  IconCheck,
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
  IconX,
} from '../components/Icons.jsx'
import { cn, fmtSize } from '../utils.js'

const FORMAT_LABELS = { cube: '3D .cube', dcp: 'DCP', look: 'Look 微调' }
const STATUS_META = {
  preview: { label: '待预览', tone: 'accent' },
  training: { label: '训练中', tone: 'info' },
  awaiting: { label: '待验收', tone: 'warn' },
  approved: { label: '已入库', tone: 'good' },
  failed: { label: '失败', tone: 'bad' },
}
const STUDIO_STEPS = ['导入校验', '预览微调', '训练拟合', '对比验收', '入库']
const VIEW_MODES = [
  { key: 'before', label: '原片' },
  { key: 'split', label: '分屏对比' },
  { key: 'after', label: '效果' },
  { key: 'diff', label: '差异 ×4' },
]
const RESULT_VIEWS = [
  { key: 'before', label: '原片' },
  { key: 'split', label: '分屏对比' },
  { key: 'target', label: '目标参考' },
  { key: 'fitted', label: '机内模拟' },
  { key: 'diff', label: '差异 ×4' },
]
const SPLIT_LABELS = { all: '全部', train: '训练集', dev: '调参集', test: '测试集' }

function fmtNum(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toFixed(digits)
}

function utf8Bytes(text) {
  return new TextEncoder().encode(text || '').length
}

function hasControl(text) {
  return /[\u0000-\u001f\u007f]/.test(text || '')
}

function validateMetaClient(meta) {
  const errs = {}
  const name = meta?.look_name ?? ''
  const nameBytes = utf8Bytes(name)
  if (!name.trim()) errs.look_name = '显示名不能为空'
  else if (nameBytes > 63) errs.look_name = `已 ${nameBytes} B，超过 63 B 上限`
  else if (hasControl(name)) errs.look_name = '不能包含控制字符'

  const lookId = meta?.look_id ?? ''
  const idBytes = utf8Bytes(lookId)
  if (!lookId.trim()) errs.look_id = '唯一 ID 不能为空'
  else if (idBytes > 31) errs.look_id = `已 ${idBytes} B，超过 31 B 上限`
  else if (hasControl(lookId)) errs.look_id = '不能包含控制字符'

  const code = meta?.short_code ?? ''
  const codeBytes = utf8Bytes(code)
  if (codeBytes > 16) errs.short_code = `已 ${codeBytes} B，超过 16 B 上限`
  else if (hasControl(code)) errs.short_code = '不能包含控制字符'

  const rev = Number(meta?.revision)
  if (!Number.isInteger(rev) || rev < 1 || rev > 4294967295) {
    errs.revision = '修订号需为 1..4294967295'
  }
  return errs
}

function mergePatch(base, patch) {
  if (!base) return patch
  if (!patch) return base
  const out = { ...base, ...patch }
  for (const key of ['meta', 'pre_adjust']) {
    if (base[key] || patch[key]) out[key] = { ...(base[key] || {}), ...(patch[key] || {}) }
  }
  return out
}

function mergeLocalDraft(draft, patch) {
  const next = { ...draft }
  if (patch.meta) next.meta = { ...(draft.meta || {}), ...patch.meta }
  if (patch.pre_adjust) next.pre_adjust = { ...(draft.pre_adjust || {}), ...patch.pre_adjust }
  if ('input_domain' in patch) next.input_domain = patch.input_domain
  return next
}

function preloadImage(url) {
  return new Promise((resolve) => {
    if (!url) {
      resolve()
      return
    }
    const img = new Image()
    let done = false
    const finish = () => {
      if (done) return
      done = true
      resolve()
    }
    img.onload = finish
    img.onerror = finish
    img.src = url
    if (img.decode) img.decode().then(finish).catch(finish)
    setTimeout(finish, 5000)
  })
}

function CheckIcon({ status }) {
  if (status === 'ok') return <IconCircleCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-good" />
  if (status === 'warn') return <IconAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" />
  return <IconAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-bad" />
}

function ValidationChecks({ checks = [] }) {
  if (!checks.length) return null
  return (
    <div className="space-y-2">
      {checks.map((c, idx) => (
        <div key={`${c.key}-${idx}`} className="flex items-start gap-2 text-[12px] leading-relaxed">
          <CheckIcon status={c.status} />
          <div className="min-w-0 flex-1">
            <span className={cn('font-medium', c.status === 'error' ? 'text-bad' : c.status === 'warn' ? 'text-warn' : 'text-ink')}>
              {c.label}
            </span>
            {c.detail ? <span className="ml-1.5 break-words text-dim">{c.detail}</span> : null}
          </div>
        </div>
      ))}
    </div>
  )
}

function SummaryRows({ report }) {
  const s = report?.summary || {}
  const rows = []
  const add = (label, value) => {
    if (value === null || value === undefined || value === '') return
    rows.push([label, value])
  }
  if (report?.format === 'cube') {
    add('标题', s.title)
    if (s.size) add('尺寸', `${s.size}×${s.size}×${s.size}（${s.entries} 条）`)
    if (Array.isArray(s.domain_min)) {
      add('输入域', `${s.domain_min.join(', ')} → ${s.domain_max?.join(', ')}`)
    }
    if (s.output_min !== null && s.output_min !== undefined) {
      add('输出范围', `${s.output_min} .. ${s.output_max}`)
    }
  } else if (report?.format === 'dcp') {
    add('Profile', s.profile_name)
    add('设备', [s.unique_camera_model, s.model, s.make].filter(Boolean).join(' / '))
    add('颜色矩阵', (s.color_matrices || []).join(' + '))
    add('光源', (s.illuminants || []).join(' / '))
    add('look 部件', (s.stages || []).join(' / '))
    if (s.baseline_exposure) add('基线曝光', `${s.baseline_exposure} EV`)
  }
  if (!rows.length) return null
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-[12px]">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="whitespace-nowrap text-faint">{label}</dt>
          <dd className="min-w-0 break-words text-dim">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function draftSummaryLine(d) {
  const s = d.summary || {}
  let base = d.filename || ''
  if (d.format === 'cube') {
    const title = s.title ? `${s.title} · ` : ''
    base = `${title}${s.size || '?'}³ · ${s.entries || 0} 条`
  } else if (d.format === 'dcp') {
    base = `${s.profile_name || 'DCP'} · ${(s.stages || []).join(' / ') || '便携 look'}`
  } else if (d.format === 'look') {
    const origin = s.source_kind === 'library'
      ? `库内 · ${s.pack_name || '素材库'}`
      : `上传 .bin${s.slot ? ` · 槽 ${s.slot}` : ''}`
    base = `已有 Look 微调 · ${s.look_name || d.filename || ''} · ${origin}${s.grid_enabled ? ' · 含 405 网格' : ''}`
  }
  const r = d.result
  if (r) {
    const parts = [r.mode_label || r.mode]
    if (r.de00_mean !== null && r.de00_mean !== undefined) parts.push(`ΔE00 ${fmtNum(r.de00_mean)}`)
    if (r.replay_passed === false) parts.push('重放异常')
    if (r.pack_name) parts.push(`已入库 ${r.pack_name}`)
    return `${base} · ${parts.filter(Boolean).join(' · ')}`
  }
  return base
}

function StudioSteps({ step, maxStep, onJump }) {
  return (
    <div className="flex items-center gap-1 overflow-x-auto pb-0.5">
      {STUDIO_STEPS.map((label, idx) => {
        const n = idx + 1
        const active = n === step
        const done = n < step
        const clickable = n <= maxStep && onJump
        const locked = n > maxStep
        const lockedHint = n === 4
          ? '完成训练后可查看对比验收'
          : n === 5
            ? '在对比验收页点击「满意，入库」'
            : '后续里程碑'
        return (
          <div key={label} className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              disabled={!clickable}
              title={locked ? lockedHint : `切换到「${label}」`}
              onClick={() => clickable && onJump(n)}
              className={cn(
                'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors',
                active
                  ? 'border-accent/50 bg-accent/12 text-accent'
                  : done
                    ? 'border-good/35 bg-good/8 text-good hover:border-good/55'
                    : locked
                      ? 'cursor-not-allowed border-line bg-panel2/60 text-faint/70'
                      : 'border-line bg-panel2 text-dim hover:border-line2 hover:text-ink',
              )}
            >
              <span className={cn(
                'flex h-4 w-4 items-center justify-center rounded-full text-[10px] font-bold',
                active ? 'bg-accent text-[#1a1208]' : done ? 'bg-good/25 text-good' : 'bg-panel3 text-faint',
              )}>
                {done ? '✓' : n}
              </span>
              {label}
              {locked ? <span className="text-[9px] opacity-70">{n === 4 ? '待验收' : '入库'}</span> : null}
            </button>
            {idx < STUDIO_STEPS.length - 1 ? <span className="h-px w-2.5 bg-line2" /> : null}
          </div>
        )
      })}
    </div>
  )
}

const PRECISE_TRAINING_ENABLED = false
const CUSTOM_REVIEW_KEY = '__custom__'

export default function StudioPage({ onOpenNav } = {}) {
  const toast = useToast()
  const confirm = useConfirm()
  const navigate = useNavigate()

  const [cfg, setCfg] = useState(null)
  const [cfgError, setCfgError] = useState('')
  const [drafts, setDrafts] = useState([])
  const [draftsLoading, setDraftsLoading] = useState(true)
  const [activeId, setActiveId] = useState(null)
  useBareLayout(Boolean(activeId))
  const [draft, setDraft] = useState(null)
  const [draftLoading, setDraftLoading] = useState(false)
  const [step, setStep] = useState(1)
  const [importing, setImporting] = useState(false)
  const [frameImporting, setFrameImporting] = useState(false)
  const [importError, setImportError] = useState('')
  const [invalidReport, setInvalidReport] = useState(null)
  const [invalidName, setInvalidName] = useState('')
  const [saveState, setSaveState] = useState('idle')
  const [builtins, setBuiltins] = useState([])
  const [builtinId, setBuiltinId] = useState('iso100')

  // 真实预览状态
  const [preview, setPreview] = useState(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState('')
  const [viewMode, setViewMode] = useState('split')
  const [previewNonce, setPreviewNonce] = useState(0)

  // 训练拟合 / 对比验收 / 入库状态
  const [trainMode, setTrainMode] = useState(PRECISE_TRAINING_ENABLED ? 'precise' : 'quick')
  const [advanced, setAdvanced] = useState(null)
  const [selectedFrameIds, setSelectedFrameIds] = useState(null)
  const [job, setJob] = useState(null)
  const [result, setResult] = useState(null)
  const [resultLoading, setResultLoading] = useState(false)
  const [resultView, setResultView] = useState('split')
  const [resultFrameKey, setResultFrameKey] = useState(null)
  const [reviewCustom, setReviewCustom] = useState(null)
  const [reviewCustomLoading, setReviewCustomLoading] = useState(false)
  const [reviewCustomError, setReviewCustomError] = useState('')
  const [analysisTab, setAnalysisTab] = useState('gamma')
  const [trainError, setTrainError] = useState('')
  const [starting, setStarting] = useState(false)
  const [approving, setApproving] = useState(false)
  const [evaluating, setEvaluating] = useState(false)

  const fileRef = useRef(null)
  const frameFileRef = useRef(null)
  const reviewFileRef = useRef(null)
  const timerRef = useRef(null)
  const pendingRef = useRef(null)
  const savingRef = useRef(false)
  const draftRef = useRef(null)
  const previewReqRef = useRef({ seq: 0, inFlight: false, dirty: false, timer: null, params: null })
  const runPreviewRef = useRef(null)
  const viewModeRef = useRef(viewMode)

  useEffect(() => {
    viewModeRef.current = viewMode
  }, [viewMode])

  useEffect(() => {
    draftRef.current = draft
  }, [draft])

  useEffect(() => {
    setReviewCustom(null)
    setReviewCustomError('')
    setReviewCustomLoading(false)
    setAnalysisTab('gamma')
  }, [activeId, result?.trained_at])

  const refreshDraftList = useCallback(async () => {
    try {
      const res = await studioListDrafts()
      setDrafts(res.drafts || [])
    } catch (e) {
      toast.error(e.message || '加载草稿列表失败')
    } finally {
      setDraftsLoading(false)
    }
  }, [toast])

  const syncListFromDraft = useCallback((d) => {
    if (!d) return
    const source = d.source || {}
    const report = d.report || {}
    const r = d.result || null
    const t = d.training || null
    const summary = {
      id: d.id,
      status: d.status,
      created_at: d.created_at,
      updated_at: d.updated_at,
      filename: source.filename,
      format: source.format,
      size: source.size,
      sha256: source.sha256,
      meta: d.meta || {},
      input_domain: d.input_domain,
      valid: Boolean(report.valid),
      summary: report.summary || {},
      warning_count: (report.warnings || []).length,
      result: r ? {
        mode: r.mode,
        mode_label: r.mode_label,
        de00_mean: r.de00_mean ?? r.metrics?.all?.de00_mean,
        de00_p95: r.de00_p95 ?? r.metrics?.all?.de00_p95,
        replay_passed: r.replay_passed ?? r.replay?.passed,
        trained_at: r.trained_at,
        pack_id: r.pack?.id ?? r.pack_id,
        pack_name: r.pack_name ?? r.pack?.name,
      } : null,
      training: t ? {
        mode: t.mode,
        status: t.status,
        stage: t.stage,
        progress: t.progress,
        error: t.error,
      } : null,
    }
    setDrafts((prev) => {
      const next = prev.some((x) => x.id === d.id)
        ? prev.map((x) => (x.id === d.id ? summary : x))
        : [summary, ...prev]
      return next.sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')))
    })
  }, [])

  const flushSave = useCallback(async () => {
    if (timerRef.current) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
    if (savingRef.current) return
    savingRef.current = true
    let currentPatch = null
    try {
      while (pendingRef.current) {
        const current = draftRef.current
        if (!current) break
        currentPatch = pendingRef.current
        pendingRef.current = null
        setSaveState('saving')
        const res = await studioPatchDraft(current.id, currentPatch)
        currentPatch = null
        syncListFromDraft(res.draft)
        if (!pendingRef.current) {
          const localErrors = validateMetaClient(draftRef.current?.meta || {})
          if (!Object.keys(localErrors).length) {
            setDraft(res.draft)
            draftRef.current = res.draft
            setSaveState('saved')
          } else {
            setDraft((prev) => (prev ? { ...prev, updated_at: res.draft.updated_at } : prev))
            setSaveState('idle')
          }
        }
      }
    } catch (e) {
      if (currentPatch) pendingRef.current = mergePatch(currentPatch, pendingRef.current)
      setSaveState('error')
      toast.error(e.message || '保存草稿失败')
    } finally {
      savingRef.current = false
    }
  }, [syncListFromDraft, toast])

  const queuePatch = useCallback((patch) => {
    pendingRef.current = mergePatch(pendingRef.current, patch)
    setSaveState('saving')
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(() => {
      flushSave()
    }, 450)
  }, [flushSave])

  const updateLocalDraft = useCallback((patch) => {
    setDraft((prev) => {
      if (!prev) return prev
      const next = mergeLocalDraft(prev, patch)
      draftRef.current = next
      return next
    })
  }, [])

  const handleMetaChange = (key, value) => {
    const nextMeta = { ...(draftRef.current?.meta || {}), [key]: value }
    updateLocalDraft({ meta: { [key]: value } })
    if (!Object.keys(validateMetaClient(nextMeta)).length) {
      queuePatch({ meta: { [key]: value } })
    }
  }

  const handlePreAdjust = useCallback((patch) => {
    updateLocalDraft({ pre_adjust: patch })
    queuePatch({ pre_adjust: patch })
  }, [queuePatch, updateLocalDraft])

  const handleResetPreAdjust = () => {
    const defaults = cfg?.default_pre_adjust
    if (!defaults) return
    updateLocalDraft({ pre_adjust: defaults })
    queuePatch({ pre_adjust: defaults })
  }

  const handleDomainChange = (value) => {
    updateLocalDraft({ input_domain: value })
    queuePatch({ input_domain: value })
    setPreview(null)
    setPreviewError('')
  }

  // ---------------- 真实预览调度（节流 + 最新参数） ----------------
  const runPreview = useCallback(async () => {
    const st = previewReqRef.current
    st.timer = null
    if (st.inFlight) {
      st.dirty = true
      return
    }
    const params = st.params
    if (!params) return
    st.inFlight = true
    st.dirty = false
    const seq = ++st.seq
    setPreviewLoading(true)
    setPreviewError('')
    try {
      const res = await studioPreviewDraft(params.draftId, {
        image: params.builtinId.startsWith('custom:')
          ? { kind: 'custom', id: params.builtinId }
          : { kind: 'builtin', id: params.builtinId },
        pre_adjust: params.preAdjust,
      })
      if (seq === previewReqRef.current.seq) {
        // 先把新图完整解码并放入浏览器缓存，再切换显示，避免调参时闪白/抖动
        const toPreload = [res.urls.after]
        if (viewModeRef.current === 'diff' && res.urls.diff) toPreload.push(res.urls.diff)
        await Promise.all(toPreload.map(preloadImage))
      }
      if (seq === previewReqRef.current.seq) {
        setPreview(res)
        setPreviewError('')
      }
    } catch (e) {
      if (seq === previewReqRef.current.seq) {
        setPreviewError(e.message || '预览渲染失败')
      }
    } finally {
      st.inFlight = false
      if (seq === previewReqRef.current.seq) setPreviewLoading(false)
      if (st.params && (st.dirty || st.params.key !== params.key)) {
        st.dirty = false
        st.timer = setTimeout(() => {
          runPreviewRef.current?.()
        }, 40)
      }
    }
  }, [])
  runPreviewRef.current = runPreview

  const preKey = useMemo(
    () => JSON.stringify(draft?.pre_adjust || {}),
    [draft?.pre_adjust],
  )

  useEffect(() => {
    const st = previewReqRef.current
    if (step !== 2 || !draft?.id || !builtinId) {
      if (st.timer) {
        clearTimeout(st.timer)
        st.timer = null
      }
      st.params = null
      st.seq += 1
      return
    }
    const key = `${draft.id}:${builtinId}:${draft.input_domain || ''}:${preKey}:${previewNonce}`
    st.params = {
      key,
      draftId: draft.id,
      builtinId,
      preAdjust: draft.pre_adjust || {},
    }
    if (st.inFlight) {
      st.dirty = true
      return
    }
    if (!st.timer) {
      st.timer = setTimeout(() => {
        runPreviewRef.current?.()
      }, 110)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, draft?.id, draft?.input_domain, preKey, builtinId, previewNonce])

  useEffect(() => {
    const st = previewReqRef.current
    return () => {
      if (st.timer) clearTimeout(st.timer)
      st.seq += 1
      st.params = null
    }
  }, [])

  // 首次加载
  useEffect(() => {
    let alive = true
    studioConfig()
      .then((data) => {
        if (alive) setCfg(data)
      })
      .catch((e) => {
        if (alive) setCfgError(e.message || '加载滤镜工坊配置失败')
      })
    refreshDraftList()
    apiFetch('/api/preview/builtin')
      .then((data) => {
        if (!alive) return
        const items = data.items || []
        setBuiltins(items)
        const def = items.find((it) => it.default && it.ready) || items.find((it) => it.ready)
        if (def) setBuiltinId(def.id)
      })
      .catch(() => {
        /* 预览图失败时回退 */
      })
    return () => {
      alive = false
      if (timerRef.current) clearTimeout(timerRef.current)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const resetPreviewState = () => {
    const st = previewReqRef.current
    if (st.timer) clearTimeout(st.timer)
    st.timer = null
    st.params = null
    st.seq += 1
    setPreview(null)
    setPreviewError('')
    setPreviewLoading(false)
    setViewMode('split')
  }

  const resetTrainState = () => {
    setJob(null)
    setResult(null)
    setResultFrameKey(null)
    setResultView('split')
    setTrainError('')
    setStarting(false)
    setApproving(false)
  }

  const loadResult = useCallback(async (id) => {
    setResultLoading(true)
    try {
      const res = await studioDraftResult(id)
      setResult(res)
      const keys = (res.frames || []).map((f) => f.key)
      setResultFrameKey((prev) => (prev && keys.includes(prev) ? prev : (keys[0] || null)))
    } catch (e) {
      toast.error(e.message || '读取训练结果失败')
      setResult(null)
    } finally {
      setResultLoading(false)
    }
  }, [toast])

  const openDraft = useCallback(async (id) => {
    if (pendingRef.current) await flushSave()
    resetPreviewState()
    resetTrainState()
    setStep(1)
    setActiveId(id)
    setDraftLoading(true)
    try {
      const res = await studioGetDraft(id)
      if (res.draft?.source?.format === 'look') {
        setActiveId(null)
        setDraft(null)
        navigate(`/studio/look/${id}`)
        return
      }
      setDraft(res.draft)
      draftRef.current = res.draft
      setSaveState('idle')
      if (res.draft.status === 'training') setStep(3)
      else if (res.draft.status === 'approved' && res.draft.result) setStep(5)
      else if (res.draft.status === 'awaiting' && res.draft.result) setStep(4)
    } catch (e) {
      toast.error(e.message || '读取草稿失败')
      if (e.status === 404) {
        setActiveId(null)
        setDraft(null)
        refreshDraftList()
      }
    } finally {
      setDraftLoading(false)
    }
  }, [flushSave, navigate, refreshDraftList, toast])

  const backToList = async () => {
    if (pendingRef.current) await flushSave()
    resetPreviewState()
    resetTrainState()
    setActiveId(null)
    setDraft(null)
    setStep(1)
    setSaveState('idle')
    refreshDraftList()
  }

  const askDeleteDraft = async (target) => {
    const ok = await confirm({
      title: `删除草稿「${target.filename}」？`,
      message: '将删除草稿及其源文件与缓存，不会影响素材库中已入库的包。',
      confirmText: '删除草稿',
      danger: true,
    })
    if (!ok) return
    try {
      await studioDeleteDraft(target.id)
      toast.success('草稿已删除')
      if (activeId === target.id) {
        resetPreviewState()
        setActiveId(null)
        setDraft(null)
        setStep(1)
        setSaveState('idle')
      }
      refreshDraftList()
    } catch (e) {
      toast.error(e.message || '删除草稿失败')
    }
  }

  const handleCopyDraft = async (target) => {
    if (!target) return
    try {
      const res = await studioCopyDraft(target.id)
      const copy = res.draft
      toast.success(`已复制为新草稿：${copy?.meta?.look_name || copy?.source?.filename || target.filename}`)
      refreshDraftList()
      return copy
    } catch (e) {
      toast.error(e.message || '复制草稿失败')
      return null
    }
  }

  const handleFiles = async (files) => {
    const file = files?.[0]
    if (!file) return
    if (!/\.(cube|dcp)$/i.test(file.name)) {
      toast.error('只支持 .cube 或 .dcp 文件')
      return
    }
    setImporting(true)
    setImportError('')
    setInvalidReport(null)
    setInvalidName('')
    try {
      const res = await studioImportFile(file)
      if (res.valid) {
        toast.success(`已导入并校验通过：${file.name}`)
        resetPreviewState()
        setDrafts((prev) => {
          const summary = {
            id: res.draft.id,
            status: res.draft.status,
            created_at: res.draft.created_at,
            updated_at: res.draft.updated_at,
            filename: res.draft.source.filename,
            format: res.draft.source.format,
            size: res.draft.source.size,
            sha256: res.draft.source.sha256,
            meta: res.draft.meta,
            input_domain: res.draft.input_domain,
            valid: true,
            summary: res.draft.report.summary || {},
            warning_count: (res.draft.report.warnings || []).length,
          }
          return [summary, ...prev.filter((x) => x.id !== summary.id)]
        })
        setActiveId(res.draft.id)
        setDraft(res.draft)
        draftRef.current = res.draft
        setStep(1)
        setSaveState('idle')
        refreshDraftList()
      } else {
        setInvalidReport(res.report)
        setInvalidName(file.name)
        toast.error('校验未通过，请查看校验报告')
      }
    } catch (e) {
      setImportError(e.message || '导入失败')
      toast.error(e.message || '导入失败')
    } finally {
      setImporting(false)
    }
  }

  const openFilePicker = () => fileRef.current?.click()

  const allFrameIds = useMemo(
    () => (cfg?.training_frames?.items || []).map((f) => f.id),
    [cfg],
  )
  const activeFrameIds = selectedFrameIds ?? allFrameIds

  // 训练中轮询任务进度
  useEffect(() => {
    if (!activeId || draft?.status !== 'training') return undefined
    let alive = true
    let timer = null
    const tick = async () => {
      try {
        const res = await studioDraftJob(activeId)
        if (!alive) return
        setJob(res.job || null)
        if (res.draft) {
          setDraft(res.draft)
          draftRef.current = res.draft
          syncListFromDraft(res.draft)
        }
        const status = res.job?.status
        if (status === 'done') {
          toast.success('训练完成，已生成对比结果')
          setTrainError('')
          setStep(4)
          refreshDraftList()
          loadResult(activeId)
          return
        }
        if (status === 'failed') {
          setTrainError(res.job?.error || res.job?.detail || '训练失败')
          toast.error(res.job?.error || res.job?.detail || '训练失败')
          refreshDraftList()
          return
        }
        if (status === 'cancelled') {
          setTrainError('训练已取消')
          refreshDraftList()
          return
        }
      } catch (e) {
        if (!alive) return
        setTrainError(e.message || '读取训练进度失败')
      }
      timer = setTimeout(tick, 700)
    }
    tick()
    return () => {
      alive = false
      if (timer) clearTimeout(timer)
    }
  }, [activeId, draft?.status, loadResult, refreshDraftList, toast, syncListFromDraft])

  // 打开已有训练结果时按需读取完整结果
  useEffect(() => {
    if (step !== 4 || !activeId || result) return
    if (draftRef.current?.result) loadResult(activeId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, activeId])

  const toggleFrame = (id) => {
    const current = selectedFrameIds ?? allFrameIds
    setSelectedFrameIds(current.includes(id)
      ? current.filter((x) => x !== id)
      : [...current, id])
  }

  const openFramePicker = () => frameFileRef.current?.click()

  const handleFrameFiles = async (e) => {
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (!files.length) return
    setFrameImporting(true)
    const importedIds = []
    let failed = 0
    try {
      for (const file of files) {
        if (!/\.arw$/i.test(file.name)) {
          failed += 1
          toast.error(`${file.name} 不是 .ARW 文件`)
          continue
        }
        try {
          const res = await studioImportFrame(file)
          if (res.frame?.id) importedIds.push(res.frame.id)
        } catch (err) {
          failed += 1
          toast.error(`${file.name} 导入失败：${err.message || '未知错误'}`)
        }
      }
      const data = await studioConfig()
      setCfg(data)
      if (selectedFrameIds !== null && importedIds.length) {
        setSelectedFrameIds((prev) => {
          const base = prev ?? allFrameIds
          return [...base, ...importedIds.filter((id) => !base.includes(id))]
        })
      }
      if (importedIds.length) {
        if (step === 2) setBuiltinId(importedIds[0])
        toast.success(`已导入 ${importedIds.length} 张 RAW，将用于预览、训练与结果对比`)
      }
    } catch (err) {
      toast.error(err.message || '导入 RAW 失败')
    } finally {
      setFrameImporting(false)
      if (failed && !importedIds.length) {
        // 错误已逐个提示
      }
    }
  }

  const handleReviewFile = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file || !draft) return
    if (!/\.(arw|jpg|jpeg|png|webp)$/i.test(file.name)) {
      const msg = '仅支持 .ARW / .JPG / .PNG / .WEBP 图片'
      setReviewCustomError(msg)
      toast.error(msg)
      return
    }
    setReviewCustomLoading(true)
    setReviewCustomError('')
    try {
      const res = await studioReviewImage(draft.id, file)
      setReviewCustom({ draftId: draft.id, ...res })
      setResultFrameKey(CUSTOM_REVIEW_KEY)
      toast.success(res.domain === 'arw'
        ? '已用所选 RAW 生成对比预览'
        : '已用所选图片生成对比预览（JPG/PNG 为近似管线）')
    } catch (err) {
      const msg = err.message || '所选图片渲染失败'
      setReviewCustomError(msg)
      toast.error(msg)
    } finally {
      setReviewCustomLoading(false)
    }
  }

  const handleDeleteFrame = async (frame) => {
    const ok = await confirm({
      title: '删除自定义 RAW？',
      message: `将从本地移除 ${frame.filename} 及其预览缓存，不会影响已入库的滤镜包。`,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await studioDeleteFrame(frame.id)
      setSelectedFrameIds((prev) => (
        prev === null ? null : prev.filter((id) => id !== frame.id)
      ))
      if (builtinId === frame.id) {
        const def = builtins.find((b) => b.default && b.ready) || builtins.find((b) => b.ready)
        setBuiltinId(def?.id || 'iso100')
      }
      const data = await studioConfig()
      setCfg(data)
      toast.success('已删除自定义 RAW')
    } catch (err) {
      toast.error(err.message || '删除自定义 RAW 失败')
    }
  }

  const handleStartTraining = async (mode) => {
    if (!draft) return
    if (mode === 'precise' && !PRECISE_TRAINING_ENABLED) {
      setTrainError('精训管线待优化，暂未开放')
      toast.info('精训管线待优化，暂未开放')
      return
    }
    setTrainError('')
    if (pendingRef.current) await flushSave()
    setStarting(true)
    try {
      const orderedFrames = allFrameIds.filter((id) => activeFrameIds.includes(id))
      const adv = advanced || cfg?.advanced_params?.defaults || {
        fit_matrix: true, fit_gamma: true, polish_rounds: 1, dcp_target_sat: 0.78,
      }
      const payload = {
        mode,
        frames: mode === 'precise' ? orderedFrames : [],
      }
      if (mode === 'precise') {
        payload.advanced = {
          fit_matrix: Boolean(adv.fit_matrix),
          fit_gamma: Boolean(adv.fit_gamma),
          polish_rounds: Math.max(0, Math.min(3, Number(adv.polish_rounds) || 0)),
          dcp_target_sat: Math.max(0, Math.min(2, Number(adv.dcp_target_sat) || 0)),
        }
      }
      const res = await studioStartTraining(draft.id, payload)
      setJob(res.job || null)
      setDraft(res.draft)
      draftRef.current = res.draft
      syncListFromDraft(res.draft)
      setResult(null)
      setResultFrameKey(null)
      setReviewCustom(null)
      setReviewCustomError('')
      setStep(3)
      toast.success(mode === 'quick' ? '已开始快速拟合' : '已开始精训')
    } catch (e) {
      setTrainError(e.message || '启动训练失败')
      toast.error(e.message || '启动训练失败')
    } finally {
      setStarting(false)
    }
  }

  const handleCancelTraining = async () => {
    if (!draft) return
    const ok = await confirm({
      title: '取消当前训练任务？',
      message: '将终止训练子进程；上一次已完成的训练结果（如有）会保留。',
      confirmText: '取消训练',
      danger: true,
    })
    if (!ok) return
    try {
      const res = await studioCancelTraining(draft.id)
      setJob(res.job || null)
      setDraft(res.draft)
      draftRef.current = res.draft
      syncListFromDraft(res.draft)
      setTrainError('训练已取消')
      toast.success('已取消训练')
      refreshDraftList()
    } catch (e) {
      toast.error(e.message || '取消训练失败')
    }
  }

  const approveWarnings = useMemo(() => {
    const list = result?.quality?.warnings
    if (Array.isArray(list) && list.length) return list
    const fallback = []
    if (result && !result.replay?.passed) {
      fallback.push({ key: 'replay', label: '重放校验失败', severity: 'error', detail: '重放校验未通过' })
    }
    const postMean = result?.metrics?.all?.post?.de00_mean
    const preMean = result?.metrics?.all?.pre?.de00_mean
    if (postMean !== undefined && preMean !== undefined && postMean > preMean) {
      fallback.push({
        key: 'worse', label: 'ΔE00 未改善', severity: 'warn',
        detail: `拟合后均值 ${postMean.toFixed(2)} 高于拟合前 ${preMean.toFixed(2)}`,
      })
    }
    return fallback
  }, [result])
  const approveErrors = approveWarnings.filter((w) => w.severity === 'error')

  const handleEvaluate = async () => {
    if (!draft) return
    setEvaluating(true)
    try {
      const res = await studioEvaluateDraft(draft.id, {})
      setDraft(res.draft)
      draftRef.current = res.draft
      syncListFromDraft(res.draft)
      const ev = res.evaluation || {}
      toast.success(`AI 评价完成：${ev.verdict || '已生成'}${ev.overall_score ? ` · ${ev.overall_score}` : ''}`)
    } catch (e) {
      toast.error(e.message || 'AI 评价失败')
    } finally {
      setEvaluating(false)
    }
  }

  const handleApprove = async () => {
    if (!draft || !result) return
    if (Object.keys(metaErrors).length) {
      toast.error('Look 信息不合法，请先修正名称、ID、短码或修订号')
      setStep(5)
      return
    }
    if (pendingRef.current) await flushSave()
    let force = approveErrors.length > 0
    if (approveWarnings.length) {
      const text = approveWarnings
        .map((w) => `${w.label}${w.detail ? `（${w.detail}）` : ''}`)
        .join('；')
      const ok = await confirm({
        title: force ? '质量门禁未通过' : '质量提示',
        message: `${text}。${force ? '仍要强制入库吗？记录中会保留该信息。' : '仍要入库吗？'}`,
        confirmText: force ? '强制入库' : '仍然入库',
        danger: force,
      })
      if (!ok) return
    }
    setApproving(true)
    try {
      const submit = (forceFlag) => studioApproveDraft(draft.id, {
        force: forceFlag,
      })
      let res
      try {
        res = await submit(force)
      } catch (e) {
        if (e.code !== 'quality_gate' || force) throw e
        const ok = await confirm({
          title: '质量门禁未通过',
          message: `${e.message || '质量门禁未通过'}。仍要强制入库吗？记录中会保留该信息。`,
          confirmText: '强制入库',
          danger: true,
        })
        if (!ok) return
        force = true
        res = await submit(true)
      }
      setDraft(res.draft)
      draftRef.current = res.draft
      syncListFromDraft(res.draft)
      setResult((prev) => (prev ? {
        ...prev,
        draft_status: 'approved',
        pack: res.pack,
        approved_at: res.draft?.result?.approved_at || prev.approved_at,
      } : prev))
      toast.success(res.duplicate ? '已关联素材库中的同名包' : (force ? '已强制入库到素材库' : '已入库到素材库'))
      refreshDraftList()
    } catch (e) {
      toast.error(e.message || '入库失败')
    } finally {
      setApproving(false)
    }
  }

  const metaErrors = useMemo(() => (draft ? validateMetaClient(draft.meta || {}) : {}), [draft])
  const frameDefs = cfg?.training_frames?.items || []
  const customFrames = frameDefs.filter((f) => f.source === 'custom')
  const customPreviewItems = useMemo(() => customFrames.map((f) => ({
    id: f.id,
    filename: f.filename,
    name: f.filename,
    size: f.size,
    ready: true,
    custom: true,
    default: false,
    urls: { before: `/api/studio/frames/${encodeURIComponent(f.id)}/preview` },
  })), [customFrames])
  const previewItems = useMemo(
    () => [...customPreviewItems, ...builtins],
    [customPreviewItems, builtins],
  )
  const currentBuiltin = previewItems.find((b) => b.id === builtinId) || previewItems.find((b) => b.ready)
  const domainInfo = cfg?.input_domains?.find((d) => d.key === draft?.input_domain)
  const statusInfo = draft ? (STATUS_META[draft.status] || STATUS_META.preview) : STATUS_META.preview
  const checks = draft?.report?.checks || []
  const okCount = checks.filter((c) => c.status === 'ok').length
  const warnCount = checks.filter((c) => c.status === 'warn').length

  // ======================= 训练 / 验收派生状态 =======================
  const hasResult = Boolean(draft?.result) || Boolean(result) || ['awaiting', 'approved'].includes(draft?.status)
  const maxStep = hasResult ? 5 : (cfg?.features?.train ? 3 : 2)
  const trainBusy = draft?.status === 'training'
  const jobActive = job && ['queued', 'running'].includes(job.status)
  const showTrainProgress = trainBusy || jobActive
  const readiness = {
    base: Boolean(cfg?.base_pack?.ready),
    params: Boolean(cfg?.training_params?.ready),
  }
  const quickAllowed = Boolean(cfg?.features?.quick_fit)
    && readiness.base
    && draft?.source?.format === 'cube'
    && (draft?.input_domain || 'display') === 'display'
  const preciseReady = readiness.base && readiness.params && frameDefs.length >= 3
  const advDefaults = cfg?.advanced_params?.defaults || {
    fit_matrix: true, fit_gamma: true, polish_rounds: 1, dcp_target_sat: 0.78,
  }
  const adv = advanced || advDefaults
  const advOverridden = ['fit_matrix', 'fit_gamma', 'polish_rounds', 'dcp_target_sat']
    .some((k) => adv?.[k] !== advDefaults?.[k])
  const progressPct = Math.max(0, Math.min(100, Number(job?.progress ?? draft?.training?.progress ?? 0)))
  const progressStage = job?.stage || draft?.training?.stage || '排队中'
  const progressDetail = job?.detail || ''
  const progressSteps = job?.steps || []
  const trainFailed = draft?.status === 'failed' || job?.status === 'failed'

  // ======================= 第 3 步：训练拟合 =======================
  const step3View = (
    <div className="grid items-start gap-3 sm:gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="min-w-0 space-y-3">
        {showTrainProgress ? (
          <section className="panel p-4 sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Spinner className="h-4 w-4 text-accent" />
                <span className="text-[13px] font-semibold text-ink">训练进行中</span>
                <Badge tone="info">{draft?.training?.mode_label || (draft?.training?.mode === 'quick' ? '快速拟合' : '精训')}</Badge>
              </div>
              <button type="button" className="btn-danger px-2.5 py-1.5 text-[12px]" onClick={handleCancelTraining}>
                取消训练
              </button>
            </div>
            <div className="mt-4">
              <div className="mb-1.5 flex items-center justify-between text-[12px]">
                <span className="font-medium text-ink">{progressStage}</span>
                <span className="font-mono text-faint">{progressPct}%</span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-panel3">
                <div className="h-full rounded-full bg-accent transition-all duration-300" style={{ width: `${progressPct}%` }} />
              </div>
              {progressDetail ? <div className="mt-1.5 text-[11.5px] text-dim">{progressDetail}</div> : null}
            </div>
            {progressSteps.length ? (
              <ol className="mt-4 space-y-1.5 border-t border-line pt-3">
                {progressSteps.map((s, i) => (
                  <li key={`${s.stage}-${i}`} className="flex items-start gap-2 text-[11.5px]">
                    <IconCheck className="mt-0.5 h-3 w-3 shrink-0 text-good" />
                    <span className="text-ink">{s.stage}</span>
                    {s.detail ? <span className="min-w-0 flex-1 truncate text-faint">{s.detail}</span> : null}
                  </li>
                ))}
              </ol>
            ) : null}
            <div className="mt-4 rounded-lg border border-line bg-bg/45 px-3 py-2 text-[11.5px] leading-relaxed text-dim">
              训练在独立子进程中执行，可继续浏览其它页面或返回草稿列表；进度与结果会持久化到草稿。
            </div>
          </section>
        ) : (
          <>
            {trainFailed && trainError ? (
              <Notice tone="bad" title="训练失败">{trainError}</Notice>
            ) : null}
            {trainError && !trainFailed ? <Notice tone="warn">{trainError}</Notice> : null}
            <section className="panel p-4">
              <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold text-ink">选择拟合模式</span>
                <span className="text-[11px] text-faint">预调会烘焙进训练目标</span>
              </div>
              <div className="grid gap-3 md:grid-cols-2">
                {(cfg?.training_modes || [
                  { key: 'precise', label: '精训', desc: 'v17 流程：联合精修 matrix / gamma / coef8（ΔE00 polish），再拟合 405 网格' },
                  { key: 'quick', label: '快速拟合', desc: '从 cube 格点秒级拟合（显示域 cube）' },
                ]).filter((m) => PRECISE_TRAINING_ENABLED || m.key !== 'precise').map((m) => {
                  const selected = trainMode === m.key
                  const isQuick = m.key === 'quick'
                  const blocked = isQuick && !quickAllowed
                  return (
                    <button
                      key={m.key}
                      type="button"
                      onClick={() => setTrainMode(m.key)}
                      className={cn(
                        'rounded-xl border p-3.5 text-left transition-colors',
                        selected
                          ? 'border-accent/60 bg-accent/8'
                          : 'border-line bg-bg/40 hover:border-line2',
                      )}
                    >
                      <div className="flex items-center gap-2">
                        <span className="text-[13px] font-semibold text-ink">{m.label}</span>
                        {isQuick ? <Badge tone="info">秒级</Badge> : <Badge tone="accent">推荐</Badge>}
                        {selected ? <IconCircleCheck className="ml-auto h-4 w-4 text-accent" /> : null}
                      </div>
                      <div className="mt-1.5 text-[11.5px] leading-relaxed text-dim">{m.desc}</div>
                      {blocked ? (
                        <div className="mt-2 text-[11px] leading-relaxed text-warn">
                          {!readiness.base
                            ? '快速拟合需要本地基础风格包。'
                            : draft?.source?.format !== 'cube'
                              ? 'DCP 精训管线待优化，当前暂不支持训练。'
                              : '快速拟合仅支持显示域 .cube（当前输入域不是 display）。'}
                        </div>
                      ) : null}
                    </button>
                  )
                })}
                {!PRECISE_TRAINING_ENABLED ? (
                  <div className="rounded-xl border border-dashed border-line bg-bg/20 p-3.5 opacity-75">
                    <div className="flex items-center gap-2">
                      <span className="text-[13px] font-semibold text-dim">精训</span>
                      <Badge tone="warn">管线待优化</Badge>
                      <span className="ml-auto text-[11px] text-faint">暂未开放</span>
                    </div>
                    <div className="mt-1.5 text-[11.5px] leading-relaxed text-faint">
                      v17 联合精修流程暂时隐藏，待管线优化完成后重新开放；当前请使用快速拟合。
                    </div>
                  </div>
                ) : null}
              </div>
            </section>

            {trainMode === 'precise' ? (
              <>
              <section className="panel p-4">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-[13px] font-semibold text-ink">训练帧</span>
                    <Badge tone={activeFrameIds.length >= 3 ? 'info' : 'warn'}>
                      已选 {activeFrameIds.length} / {frameDefs.length}
                    </Badge>
                    <span className="text-[11px] text-faint">整帧划分 train / dev / test，至少 3 张</span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      className="btn-ghost px-2 py-1 text-[11.5px]"
                      disabled={frameImporting}
                      onClick={openFramePicker}
                    >
                      {frameImporting ? <Spinner className="h-3 w-3" /> : <IconUpload className="h-3 w-3" />}
                      {frameImporting ? '导入中…' : '导入 RAW'}
                    </button>
                    <button type="button" className="btn-ghost px-2 py-1 text-[11.5px]" onClick={() => setSelectedFrameIds(null)}>
                      全选
                    </button>
                    <button type="button" className="btn-ghost px-2 py-1 text-[11.5px]" onClick={() => setSelectedFrameIds([])}>
                      清空
                    </button>
                  </div>
                </div>
                {frameDefs.length ? (
                  <div className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                    {frameDefs.map((f) => {
                      const checked = activeFrameIds.includes(f.id)
                      const isCustom = f.source === 'custom'
                      return (
                        <div
                          key={f.id}
                          className={cn(
                            'flex items-center gap-1 rounded-lg border pr-1 text-[11.5px] transition-colors',
                            checked
                              ? 'border-accent/45 bg-accent/8 text-ink'
                              : 'border-line bg-bg/35 text-dim hover:border-line2',
                          )}
                        >
                          <button
                            type="button"
                            onClick={() => toggleFrame(f.id)}
                            className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left"
                          >
                            <span className={cn(
                              'flex h-4 w-4 shrink-0 items-center justify-center rounded border',
                              checked ? 'border-accent bg-accent text-[#1a1208]' : 'border-line2',
                            )}>
                              {checked ? <IconCheck className="h-3 w-3" /> : null}
                            </span>
                            {isCustom ? (
                              <img
                                src={`/api/studio/frames/${encodeURIComponent(f.id)}/preview`}
                                alt=""
                                loading="lazy"
                                className="h-7 w-10 shrink-0 rounded border border-line object-cover"
                              />
                            ) : null}
                            <span className="min-w-0 flex-1 truncate font-mono" title={f.filename}>{f.filename}</span>
                            <Badge tone={f.source === 'builtin' ? 'default' : isCustom ? 'accent' : 'info'}>
                              {f.source === 'builtin' ? '内置' : isCustom ? '自定义' : '本地'}
                            </Badge>
                          </button>
                          {isCustom ? (
                            <button
                              type="button"
                              title="删除自定义 RAW"
                              aria-label={`删除 ${f.filename}`}
                              onClick={() => handleDeleteFrame(f)}
                              className="rounded p-1 text-faint transition-colors hover:bg-bad/10 hover:text-bad"
                            >
                              <IconTrash className="h-3.5 w-3.5" />
                            </button>
                          ) : null}
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <Notice tone="warn">未发现可用训练帧：请检查本地帧池配置。</Notice>
                )}
                <p className="mt-2.5 text-[11px] leading-relaxed text-faint">
                  默认全选本地可用帧池；可点击「导入 RAW」加入自己的 .ARW 文件（会保存到本地数据目录并生成预览缓存），自定义 RAW 训练后会优先出现在结果页对比帧中。
                </p>
              </section>
              <details className="panel p-4">
                <summary className="flex cursor-pointer list-none items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-[13px] font-semibold text-ink">高级参数（精训）</span>
                    <Badge tone={advOverridden ? 'warn' : 'default'}>
                      {advOverridden ? '已覆盖默认' : '本机默认'}
                    </Badge>
                  </div>
                  <span className="text-[11px] text-faint">展开调整</span>
                </summary>
                <div className="mt-3 space-y-3 border-t border-line pt-3">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <label className="flex items-center gap-2 rounded-lg border border-line bg-bg/35 px-3 py-2 text-[12px] text-ink">
                      <input
                        type="checkbox"
                        checked={Boolean(adv.fit_matrix)}
                        onChange={(e) => setAdvanced({ ...adv, fit_matrix: e.target.checked })}
                      />
                      <span>matrix 联合精修</span>
                    </label>
                    <label className="flex items-center gap-2 rounded-lg border border-line bg-bg/35 px-3 py-2 text-[12px] text-ink">
                      <input
                        type="checkbox"
                        checked={Boolean(adv.fit_gamma)}
                        onChange={(e) => setAdvanced({ ...adv, fit_gamma: e.target.checked })}
                      />
                      <span>gamma96 联合精修</span>
                    </label>
                    <label className="flex items-center justify-between gap-2 rounded-lg border border-line bg-bg/35 px-3 py-2 text-[12px] text-ink">
                      <span>ΔE00 polish 轮数</span>
                      <input
                        type="number"
                        min={0}
                        max={3}
                        step={1}
                        className="field w-20 py-1 text-[12px]"
                        value={adv.polish_rounds}
                        onChange={(e) => setAdvanced({ ...adv, polish_rounds: e.target.value })}
                      />
                    </label>
                    <label className={cn(
                      'flex items-center justify-between gap-2 rounded-lg border border-line bg-bg/35 px-3 py-2 text-[12px]',
                      draft?.source?.format === 'dcp' ? 'text-ink' : 'text-faint',
                    )}>
                      <span>DCP 目标饱和度{draft?.source?.format !== 'dcp' ? '（仅 DCP）' : ''}</span>
                      <input
                        type="number"
                        min={0}
                        max={2}
                        step={0.01}
                        disabled={draft?.source?.format !== 'dcp'}
                        className="field w-20 py-1 text-[12px] disabled:opacity-50"
                        value={adv.dcp_target_sat}
                        onChange={(e) => setAdvanced({ ...adv, dcp_target_sat: e.target.value })}
                      />
                    </label>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] leading-relaxed text-faint">
                    <span>
                      网格模型 {cfg?.advanced_params?.grid_model || 'nonlinear'} · 其余关键参数读自本机 data/studio/training_params.json（不入公开仓库）
                    </span>
                    <button
                      type="button"
                      className="btn-ghost px-2 py-1 text-[11.5px]"
                      onClick={() => setAdvanced(null)}
                    >
                      恢复默认
                    </button>
                  </div>
                </div>
              </details>
              </>
            ) : (
              <section className="panel space-y-2 p-4">
                <div className="text-[13px] font-semibold text-ink">快速拟合说明</div>
                <p className="text-[11.5px] leading-relaxed text-dim">
                  直接从 cube 格点与基础风格包拟合矩阵、96 点色调曲线与 405 网格，不读取训练帧、不依赖 scipy/rawpy；
                  仅支持显示域 3D .cube，预调同样会烘焙进目标。适合秒级查看机内近似效果。
                </p>
                <p className="text-[11px] leading-relaxed text-faint">
                  精训管线待优化，当前暂未开放；DCP 精训也暂不可用。
                </p>
                <div className="border-t border-line pt-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[12px] font-medium text-ink">预览用 RAW（可选）</span>
                    <button
                      type="button"
                      className="btn-ghost px-2 py-1 text-[11.5px]"
                      disabled={frameImporting}
                      onClick={openFramePicker}
                    >
                      {frameImporting ? <Spinner className="h-3 w-3" /> : <IconUpload className="h-3 w-3" />}
                      {frameImporting ? '导入中…' : '导入 RAW'}
                    </button>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-faint">
                    快速拟合不读训练帧；导入的自定义 RAW 会优先生成结果页的原片 / 目标 / 拟合 / 差异对比图。
                  </p>
                  {customFrames.length ? (
                    <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
                      {customFrames.map((f) => (
                        <div key={f.id} className="flex items-center gap-2 rounded-lg border border-line bg-bg/35 px-2 py-1.5 text-[11.5px]">
                          <img
                            src={`/api/studio/frames/${encodeURIComponent(f.id)}/preview`}
                            alt=""
                            loading="lazy"
                            className="h-7 w-10 shrink-0 rounded border border-line object-cover"
                          />
                          <span className="min-w-0 flex-1 truncate font-mono text-dim" title={f.filename}>{f.filename}</span>
                          <Badge tone="accent">自定义</Badge>
                          <button
                            type="button"
                            title="删除自定义 RAW"
                            aria-label={`删除 ${f.filename}`}
                            onClick={() => handleDeleteFrame(f)}
                            className="rounded p-1 text-faint transition-colors hover:bg-bad/10 hover:text-bad"
                          >
                            <IconTrash className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              </section>
            )}

            <section className="panel flex flex-wrap items-center gap-2 p-3.5">
              <button type="button" className="btn" onClick={() => setStep(2)}>
                <IconChevronLeft className="h-3.5 w-3.5" />
                返回预览微调
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={starting || (trainMode === 'precise'
                  ? (!preciseReady || activeFrameIds.length < 3)
                  : !quickAllowed)}
                onClick={() => handleStartTraining(trainMode)}
              >
                {starting ? <Spinner className="h-3.5 w-3.5" /> : <IconWand className="h-3.5 w-3.5" />}
                {starting ? '正在启动…' : trainMode === 'quick' ? '开始快速拟合' : '开始精训'}
              </button>
              <span className="text-[11.5px] text-faint">
                {trainMode === 'precise'
                  ? (activeFrameIds.length < 3
                    ? '请至少选择 3 张训练帧'
                    : !preciseReady
                      ? (!readiness.base ? '请先配置本地基础风格包' : '请先配置本地训练关键参数')
                      : '训练完成后自动进入第 4 步对比验收')
                  : (quickAllowed
                    ? '预计数秒完成并生成对比结果'
                    : !readiness.base
                      ? '需要先配置本地基础风格包'
                      : draft?.source?.format !== 'cube'
                        ? 'DCP 精训管线待优化，当前暂不支持训练'
                        : '快速拟合仅支持显示域 .cube')}
              </span>
            </section>
          </>
        )}
      </div>

      <div className="min-w-0 space-y-3">
        <section className="panel p-4">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="text-[13px] font-semibold text-ink">当前滤镜</span>
            <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge>
          </div>
          <div className="space-y-1.5 text-[12px]">
            <div className="truncate text-ink">{draft?.meta?.look_name || '未命名'}</div>
            <div className="font-mono text-[11px] text-faint">ID {draft?.meta?.look_id || '-'} · REV {draft?.meta?.revision ?? 1}</div>
            <div className="text-[11.5px] text-dim">
              {FORMAT_LABELS[draft?.source?.format] || draft?.source?.format} ·{' '}
              {draft?.source?.format === 'cube'
                ? (cfg?.input_domains?.find((d) => d.key === draft?.input_domain)?.label || '显示域 sRGB')
                : '相机 Edit 渲染（v17 口径）'}
            </div>
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className="btn px-2.5 py-1 text-[11.5px]" onClick={() => setStep(1)}>编辑信息</button>
            <button type="button" className="btn px-2.5 py-1 text-[11.5px]" onClick={() => setStep(2)}>预览微调</button>
          </div>
        </section>

        <section className="panel space-y-2 p-4">
          <div className="text-[13px] font-semibold text-ink">本地准备状态</div>
          <div className="flex items-center justify-between text-[12px]">
            <span className="text-dim">基础风格包</span>
            <Badge tone={readiness.base ? 'good' : 'warn'}>{readiness.base ? '就绪' : '未配置'}</Badge>
          </div>
          <div className="flex items-center justify-between text-[12px]">
            <span className="text-dim">精训管线</span>
            <Badge tone="warn">待优化 · 暂未开放</Badge>
          </div>
          {!readiness.base ? (
            <Notice tone="warn">
              快速拟合需要本地基础风格包（data/studio/base_pack/，不入公开仓库）。精训管线待优化，暂未开放。
            </Notice>
          ) : null}
        </section>

        {draft?.result ? (
          <section className="panel space-y-2 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[13px] font-semibold text-ink">上一次结果</span>
              <Badge tone={draft.result.replay_passed ? 'good' : 'bad'}>
                {draft.result.replay_passed ? '重放一致' : '重放异常'}
              </Badge>
            </div>
            <div className="text-[11.5px] leading-relaxed text-dim">
              {draft.result.mode_label || draft.result.mode} · ΔE00 均值 {fmtNum(draft.result.de00_mean)} · {draft.result.trained_at || ''}
            </div>
            <button type="button" className="btn w-full justify-center px-2.5 py-1.5 text-[12px]" onClick={() => setStep(4)}>
              查看对比验收
            </button>
          </section>
        ) : null}
      </div>
    </div>
  )

  // ======================= 第 4 步：对比验收 =======================
  const customReview = resultFrameKey === CUSTOM_REVIEW_KEY
    && reviewCustom && reviewCustom.draftId === activeId ? reviewCustom : null
  const reviewFrame = customReview
    ? {
      key: CUSTOM_REVIEW_KEY,
      filename: customReview.filename,
      width: customReview.width,
      height: customReview.height,
      urls: customReview.urls,
      metrics: customReview.metrics || {},
      custom: true,
      domain: customReview.domain,
    }
    : (result?.frames || []).find((f) => f.key === resultFrameKey) || (result?.frames || [])[0]
  const reviewRecipe = result?.recipe_summary || {}
  const reviewParams = result?.params_out || {}
  const reviewTargetCurve = reviewRecipe.target_curve || []
  const reviewModelCurve = reviewRecipe.model_curve || []
  const reviewMeta = result?.look_meta || draft?.meta || {}
  const reviewApproved = draft?.status === 'approved' || result?.draft_status === 'approved'
  const reviewPack = result?.pack || draft?.result?.pack || null
  const reviewGridStats = reviewRecipe.grid_stats || reviewParams.grid_stats
    || draft?.result?.recipe_summary?.grid_stats || null
  const reviewFit = reviewRecipe.fit || result?.fit_info || draft?.result?.recipe_summary?.fit || null
  const reviewAspect = reviewFrame ? `${reviewFrame.width} / ${reviewFrame.height}` : '3 / 2'
  const reviewAspectNum = reviewFrame
    ? (reviewFrame.width / Math.max(1, reviewFrame.height))
    : 1.5
  const splitOrder = ['all', 'train', 'dev', 'test'].filter((k) => result?.metrics?.[k])
  const allPost = result?.metrics?.all?.post || {}

  const step4View = resultLoading ? (
    <div className="panel flex items-center justify-center gap-2 py-20 text-[13px] text-dim">
      <Spinner className="h-4 w-4 text-accent" />
      正在读取训练结果…
    </div>
  ) : !result ? (
    <div className="panel">
      <EmptyState
        icon={IconWand}
        title="尚无训练结果"
        desc="请先完成快速拟合，再查看对比验收；精训管线待优化，暂未开放。"
        action={<button type="button" className="btn-primary" onClick={() => setStep(3)}>前往训练拟合</button>}
      />
    </div>
  ) : (
    <div className="space-y-3 sm:space-y-4">
      <div className="grid items-stretch gap-3 sm:gap-4 xl:grid-cols-[minmax(0,1fr)_380px]">
        <section className="panel flex min-w-0 flex-col overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13px] font-semibold text-ink">对比验收</span>
              <Badge tone={result.mode === 'quick' ? 'info' : 'accent'}>{result.mode_label || result.mode}</Badge>
              <Badge tone={result.replay?.passed ? 'good' : 'bad'}>
                {result.replay?.passed ? '重放一致' : '重放异常'}
              </Badge>
              {reviewPack ? <Badge tone="good">已入库</Badge> : null}
            </div>
            {(result.frames?.length || reviewFrame) ? (
              <div className="flex items-center gap-0.5 rounded-lg border border-line bg-bg/50 p-0.5">
                {RESULT_VIEWS.map((m) => (
                  <button
                    key={m.key}
                    type="button"
                    onClick={() => setResultView(m.key)}
                    className={cn(
                      'rounded-md px-2 py-1 text-[11px] font-medium transition-colors',
                      resultView === m.key ? 'bg-panel3 text-ink' : 'text-dim hover:text-ink',
                    )}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            ) : null}
          </div>

          <div className="flex flex-1 flex-col justify-center p-3 sm:p-4">
            <input
              ref={reviewFileRef}
              type="file"
              accept=".arw,.ARW,.jpg,.JPG,.jpeg,.JPEG,.png,.PNG,.webp,.WEBP"
              className="hidden"
              onChange={handleReviewFile}
            />
            {reviewCustomError ? (
              <Notice tone="bad" className="mb-2.5">本地样张渲染失败：{reviewCustomError}</Notice>
            ) : null}

            {reviewFrame ? (
              <>
                <div className="relative flex flex-1 items-center justify-center overflow-hidden rounded-lg border border-line bg-black/75">
                  <div
                    className="relative w-full"
                    style={{ maxWidth: `min(100%, max(320px, calc((100vh - 430px) * ${reviewAspectNum})))` }}
                  >
                    {resultView === 'split' ? (
                      <SplitCompare
                        key={`${reviewFrame.key}-split`}
                        beforeSrc={reviewFrame.urls.target}
                        afterSrc={reviewFrame.urls.fitted}
                        beforeLabel="目标参考"
                        afterLabel="机内模拟"
                        alt={`${reviewFrame.filename} 对比验收`}
                        aspectRatio={reviewAspect}
                        initial={50}
                      />
                    ) : (
                      <div className="relative w-full" style={{ aspectRatio: reviewAspect }}>
                        <img
                          src={resultView === 'before' ? reviewFrame.urls.before
                            : resultView === 'target' ? reviewFrame.urls.target
                              : resultView === 'fitted' ? reviewFrame.urls.fitted
                                : reviewFrame.urls.diff}
                          alt={RESULT_VIEWS.find((m) => m.key === resultView)?.label || '验收图'}
                          draggable={false}
                          className="absolute inset-0 h-full w-full object-contain"
                        />
                        <span className="pointer-events-none absolute top-2 left-2 rounded-md border border-line2 bg-bg/75 px-2 py-0.5 text-[11px] font-medium text-ink backdrop-blur-sm">
                          {RESULT_VIEWS.find((m) => m.key === resultView)?.label}
                        </span>
                        {resultView === 'diff' ? (
                          <span className="pointer-events-none absolute right-2 bottom-2 rounded-md border border-line bg-bg/75 px-2 py-0.5 text-[10.5px] text-dim">
                            差异 = |机内模拟 − 目标参考| × 4（白 = 差异大）
                          </span>
                        ) : null}
                      </div>
                    )}
                  </div>
                </div>

                <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-faint">
                  {customReview ? (
                    <>
                      <span>本地样张 {reviewFrame.filename}</span>
                      <span>·</span>
                      <span>
                        {reviewFrame.domain === 'arw'
                          ? 'RAW 精确管线'
                          : 'JPG / PNG 近似管线（inverse-ST，仅同机型 Standard JPEG 较准）'}
                      </span>
                      {reviewFrame.metrics?.de00_mean !== undefined ? (
                        <>
                          <span>·</span>
                          <span>
                            ΔE00 均值 {fmtNum(reviewFrame.metrics?.de00_mean)} · P95 {fmtNum(reviewFrame.metrics?.de00_p95)}
                          </span>
                        </>
                      ) : null}
                      <span>·</span>
                      <span>仅本地查看，不修改训练结果与入库配方</span>
                    </>
                  ) : (
                    <>
                      <span>样张 {reviewFrame.filename}</span>
                      <span>·</span>
                      <span>ΔE00 均值 {fmtNum(reviewFrame.metrics?.de00_mean)} · P95 {fmtNum(reviewFrame.metrics?.de00_p95)}</span>
                      <span>·</span>
                      <span>机内模拟由最终 v2 条目经重放 + render.py 前向生成</span>
                    </>
                  )}
                  <span className="ml-auto shrink-0 font-mono">
                    {result.trained_at}
                    {result.duration_ms ? ` · ${(result.duration_ms / 1000).toFixed(1)} s` : ''}
                  </span>
                </div>
              </>
            ) : (
              <Notice tone="warn">
                本次结果未生成对比图（缺少可用的 RAW 预览缓存）；可点击下方「本地样张」选择本地 RAW / JPG 查看当前 Look 效果。
              </Notice>
            )}
          </div>

          <div className="border-t border-line bg-bg/25 px-3.5 py-2.5">
            <div className="flex items-stretch gap-2 overflow-x-auto pb-0.5">
              {(result.frames || []).map((f) => {
                const thumb = f.urls?.fitted || f.urls?.target || f.urls?.before
                const active = reviewFrame?.key === f.key
                return (
                  <button
                    key={f.key}
                    type="button"
                    onClick={() => setResultFrameKey(f.key)}
                    title={f.filename}
                    className={cn(
                      'w-[92px] shrink-0 overflow-hidden rounded-lg border bg-bg/45 p-1 text-left transition-colors',
                      active ? 'border-accent/60 bg-accent/10' : 'border-line hover:border-line2',
                    )}
                  >
                    <div className="h-[52px] w-full overflow-hidden rounded-md bg-black/60">
                      {thumb ? (
                        <img src={thumb} alt="" draggable={false} className="h-full w-full object-cover" />
                      ) : (
                        <span className="flex h-full items-center justify-center text-[10px] text-faint">无预览</span>
                      )}
                    </div>
                    <div className={cn('mt-1 truncate px-0.5 text-[10.5px]', active ? 'text-accent' : 'text-dim')}>
                      {f.filename}
                    </div>
                  </button>
                )
              })}
              {reviewCustom ? (
                <button
                  type="button"
                  onClick={() => setResultFrameKey(CUSTOM_REVIEW_KEY)}
                  title={`本地 · ${reviewCustom.filename}`}
                  className={cn(
                    'w-[92px] shrink-0 overflow-hidden rounded-lg border bg-bg/45 p-1 text-left transition-colors',
                    reviewFrame?.key === CUSTOM_REVIEW_KEY
                      ? 'border-accent/60 bg-accent/10'
                      : 'border-line hover:border-line2',
                  )}
                >
                  <div className="h-[52px] w-full overflow-hidden rounded-md bg-black/60">
                    <img
                      src={reviewCustom.urls?.fitted || reviewCustom.urls?.target || reviewCustom.urls?.before}
                      alt=""
                      draggable={false}
                      className="h-full w-full object-cover"
                    />
                  </div>
                  <div className={cn(
                    'mt-1 truncate px-0.5 text-[10.5px]',
                    reviewFrame?.key === CUSTOM_REVIEW_KEY ? 'text-accent' : 'text-dim',
                  )}>
                    本地 · {reviewCustom.filename}
                  </div>
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => reviewFileRef.current?.click()}
                disabled={reviewCustomLoading}
                title="选择本地 RAW 或 JPG / PNG / WebP，查看当前 Look 效果（不会修改训练结果）"
                className="flex min-h-[78px] w-[92px] shrink-0 flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line2 bg-bg/30 px-1 text-[10.5px] text-dim transition-colors hover:border-accent/50 hover:text-ink disabled:opacity-60"
              >
                {reviewCustomLoading ? <Spinner className="h-3.5 w-3.5" /> : <IconUpload className="h-3.5 w-3.5" />}
                <span className="leading-tight">{reviewCustomLoading ? '渲染中…' : '本地样张'}</span>
              </button>
            </div>
          </div>
        </section>

        <div className="min-w-0 space-y-3">
        <section className="panel min-w-0 p-4">
          <div className="mb-3 space-y-2">
            <span className="block text-[13px] font-semibold text-ink">画面分析</span>
            <div className="flex flex-wrap items-center gap-0.5 rounded-lg border border-line bg-bg/50 p-0.5">
              {[
                ['gamma', 'Gamma 曲线'],
                ['rgb', 'RGB 曲线'],
                ['histogram', '直方图'],
                ['color', '色彩分布'],
                ['matrix', '矩阵分布'],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setAnalysisTab(key)}
                  className={cn(
                    'rounded-md px-2 py-1 text-[11px] font-medium transition-colors',
                    analysisTab === key ? 'bg-panel3 text-ink' : 'text-dim hover:text-ink',
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          {analysisTab === 'gamma' ? (
            <CurveChart
              curve={reviewTargetCurve}
              compareCurve={reviewModelCurve}
              title="目标响应与拟合模型响应"
              subtitle="Standard 渲染参考 0→1 · 96 点"
              primaryLabel="实际目标（含预调）"
              compareLabel="拟合模型（含 coef8/网格）"
              xLabel="输入参考：Standard 渲染 0 → 1"
              emptyText="暂无曲线数据"
              height={168}
            />
          ) : analysisTab === 'histogram' ? (
            reviewFrame ? (
              <ImageHistogramPanel
                sources={[
                  { key: 'target', label: '目标参考', url: reviewFrame.urls?.target },
                  { key: 'fitted', label: '机内模拟', url: reviewFrame.urls?.fitted },
                  { key: 'before', label: '原图', url: reviewFrame.urls?.before },
                ]}
              />
            ) : (
              <div className="py-10 text-center text-[11.5px] text-faint">当前没有可用的对比样张</div>
            )
          ) : analysisTab === 'rgb' ? (
            <RgbResponseCurves target={reviewRecipe.target_rgb} model={reviewRecipe.model_rgb} />
          ) : analysisTab === 'color' ? (
            reviewFrame ? (
              <ColorDistributionChart
                targetUrl={reviewFrame.urls?.target}
                fittedUrl={reviewFrame.urls?.fitted}
              />
            ) : (
              <div className="py-10 text-center text-[11.5px] text-faint">当前没有可用的对比样张</div>
            )
          ) : (
            <div className="space-y-3">
              <MatrixHeatmap matrix={reviewParams.matrix} />
              <div className="space-y-3 border-t border-line pt-3">
                <div>
                  <div className="mb-1.5 text-[11.5px] font-medium text-dim">coef8 色度系数</div>
                  <div className="flex flex-wrap gap-1">
                    {(reviewParams.coef8 || []).map((v, i) => (
                      <span key={i} className="rounded border border-line bg-bg/45 px-1.5 py-0.5 font-mono text-[10.5px] text-dim">
                        {v}
                      </span>
                    ))}
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-2 text-[11.5px]">
                  <div className="rounded border border-line bg-bg/45 px-2.5 py-1.5">
                    <div className="text-[10.5px] text-faint">405 网格</div>
                    <div className="mt-0.5 font-mono text-ink">
                      {reviewGridStats ? `${reviewGridStats.nonzero} 非零` : '—'}
                    </div>
                  </div>
                  <div className="rounded border border-line bg-bg/45 px-2.5 py-1.5">
                    <div className="text-[10.5px] text-faint">网格范围 / RMS</div>
                    <div className="mt-0.5 font-mono text-ink">
                      {reviewGridStats ? `${reviewGridStats.min}..${reviewGridStats.max} / ${reviewGridStats.rms}` : '—'}
                    </div>
                  </div>
                </div>
                {reviewFit ? (
                  <div className="space-y-1 text-[11px] leading-relaxed text-faint">
                    <div>
                      {reviewFit.best_lam !== undefined ? `平滑 λ=${reviewFit.best_lam} · 方案 ${reviewFit.chosen} · ` : ''}
                      {reviewFit.synthetic_de00_mean !== undefined
                        ? `合成格点 ΔE00 均值 ${fmtNum(reviewFit.synthetic_de00_mean)}`
                        : ''}
                    </div>
                    {reviewFit.v17 ? (
                      <div>
                        v17 精修：{reviewFit.v17.fit_matrix ? 'matrix' : ''}
                        {reviewFit.v17.fit_gamma ? `${reviewFit.v17.fit_matrix ? ' + ' : ''}gamma` : ''}
                        {' '}联合 polish（{reviewFit.v17.polish_rounds} 轮 · prior={reviewFit.v17.coef_prior}）
                        {reviewFit.v17.polish?.[0]
                          ? ` · matrix Δ${reviewFit.v17.polish[0].matrix_delta} · gamma Δ${reviewFit.v17.polish[0].gamma_max_abs}`
                          : ''}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            </div>
          )}

          {customReview && ['histogram', 'color'].includes(analysisTab) ? (
            <div className="mt-2 text-[10.5px] leading-relaxed text-faint">
              注：{analysisTab === 'histogram' ? '直方图' : '色彩分布'}来自当前本地样张
              {customReview.domain === 'arw' ? '（RAW 管线）' : '（JPG/PNG 为 inverse-ST 近似）'}。
            </div>
          ) : null}
        </section>

        <section className="panel min-w-0 p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <span className="text-[13px] font-semibold text-ink">拟合指标</span>
            <span className="text-[11px] text-faint">ΔE00 为主指标，按整帧划分 train / dev / test</span>
          </div>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2">
              {[
                ['中性暗部 ΔE00', allPost.neutral_dark?.de00_mean],
                ['肤色 ΔE00', allPost.skin?.de00_mean],
                ['高光裁切（拟合）', allPost.highlight_clip?.pred !== undefined ? `${(allPost.highlight_clip.pred * 100).toFixed(2)}%` : undefined],
                ['高光裁切（目标）', allPost.highlight_clip?.target !== undefined ? `${(allPost.highlight_clip.target * 100).toFixed(2)}%` : undefined],
              ].map(([label, value]) => (
                <div key={label} className="rounded-lg border border-line bg-bg/45 px-2.5 py-2">
                  <div className="text-[10.5px] text-faint">{label}</div>
                  <div className="mt-1 font-mono text-[12.5px] font-medium text-ink">
                    {typeof value === 'number' ? fmtNum(value, 3) : (value ?? '—')}
                  </div>
                </div>
              ))}
            </div>
            <div className="space-y-2">
              {splitOrder.map((key) => {
                const block = result.metrics[key] || {}
                const post = block.post || {}
                const pre = block.pre || {}
                return (
                  <div key={key} className="rounded-lg border border-line bg-bg/45 px-3 py-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11.5px] font-medium text-ink">{SPLIT_LABELS[key] || key}</span>
                      {block.qualify?.passed
                        ? <Badge tone="good">网格门禁通过</Badge>
                        : block.qualify ? <Badge tone="warn">网格门禁未通过</Badge> : null}
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-baseline gap-x-3 gap-y-1 font-mono text-[11px]">
                      <span className="text-ink">
                        <span className="text-faint">ΔE00 </span>
                        <span className="font-semibold text-accent">{fmtNum(post.de00_mean)}</span>
                        <span className="text-faint">（拟合前 {fmtNum(pre.de00_mean)}）</span>
                      </span>
                      <span className="text-dim">P95 {fmtNum(post.de00_p95)}</span>
                      <span className="text-dim">最大 {fmtNum(post.de00_max)}</span>
                      <span className="text-dim">ΔE76 {fmtNum(post.de76_mean)}</span>
                      <span className="text-faint">像素 {post.pixels ?? '—'}</span>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        </section>
        </div>
      </div>

      <section className="panel sticky bottom-3 z-20 flex flex-wrap items-center gap-2 bg-panel/95 px-3.5 py-2.5 shadow-lg shadow-black/20 backdrop-blur">
        <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={() => setStep(2)}>
          <IconChevronLeft className="h-3.5 w-3.5" />
          返回调整
        </button>
        <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={() => setStep(3)}>
          <IconRefresh className="h-3.5 w-3.5" />
          重新训练
        </button>
        <span className="hidden text-[11.5px] text-faint lg:inline">
          不满意可返回调整或重新训练；确认满意后填写 Look 信息并写入素材库
        </span>
        <button
          type="button"
          className="btn-primary ml-auto px-3 py-1.5 text-[12px]"
          onClick={() => setStep(5)}
        >
          {reviewApproved ? '查看入库与导出 →' : '下一步：填写 Look 信息并入库 →'}
        </button>
      </section>
    </div>
  )

  // ======================= 第 5 步：填写 Look 信息与入库 =======================
  const step5View = resultLoading ? (
    <div className="panel flex items-center justify-center gap-2 py-20 text-[13px] text-dim">
      <Spinner className="h-4 w-4 text-accent" />
      正在读取训练结果…
    </div>
  ) : !result ? (
    <div className="panel">
      <EmptyState
        icon={IconWand}
        title="尚无训练结果"
        desc="请先完成快速拟合，再进行入库。"
        action={<button type="button" className="btn-primary" onClick={() => setStep(3)}>前往训练拟合</button>}
      />
    </div>
  ) : (
    <div className="mx-auto w-full max-w-[760px]">
      <section className="panel p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[14px] font-semibold text-ink">入库 Look</span>
          <Badge tone={reviewApproved ? 'good' : 'warn'}>{reviewApproved ? '已入库' : '待入库'}</Badge>
        </div>

        <div className="mt-4 space-y-3">
          <label className="block space-y-1">
            <span className="flex items-center justify-between gap-2 text-[11.5px]">
              <span className="text-dim">机内显示名</span>
              <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.look_name) > 63 ? 'text-bad' : 'text-faint')}>
                {utf8Bytes(draft.meta?.look_name)} / 63 B
              </span>
            </span>
            <input
              className={cn('field py-1.5', metaErrors.look_name && 'border-bad/60')}
              value={draft.meta?.look_name ?? ''}
              maxLength={80}
              spellCheck={false}
              disabled={reviewApproved}
              onChange={(e) => handleMetaChange('look_name', e.target.value)}
            />
            {metaErrors.look_name ? <span className="block text-[11px] text-bad">{metaErrors.look_name}</span> : null}
          </label>
          <label className="block space-y-1">
            <span className="flex items-center justify-between gap-2 text-[11.5px]">
              <span className="text-dim">唯一 ID</span>
              <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.look_id) > 31 ? 'text-bad' : 'text-faint')}>
                {utf8Bytes(draft.meta?.look_id)} / 31 B
              </span>
            </span>
            <input
              className={cn('field py-1.5 font-mono text-[12px]', metaErrors.look_id && 'border-bad/60')}
              value={draft.meta?.look_id ?? ''}
              maxLength={40}
              spellCheck={false}
              disabled={reviewApproved}
              onChange={(e) => handleMetaChange('look_id', e.target.value)}
            />
            {metaErrors.look_id ? <span className="block text-[11px] text-bad">{metaErrors.look_id}</span> : null}
          </label>
          <div className="grid grid-cols-[minmax(0,1fr)_96px] gap-2">
            <label className="block space-y-1">
              <span className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="text-dim">短码</span>
                <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.short_code) > 16 ? 'text-bad' : 'text-faint')}>
                  {utf8Bytes(draft.meta?.short_code)} / 16 B
                </span>
              </span>
              <input
                className={cn('field py-1.5 font-mono text-[12px]', metaErrors.short_code && 'border-bad/60')}
                value={draft.meta?.short_code ?? ''}
                maxLength={20}
                spellCheck={false}
                disabled={reviewApproved}
                onChange={(e) => handleMetaChange('short_code', e.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-[11.5px] text-dim">修订号</span>
              <input
                type="number"
                min={1}
                max={4294967295}
                className={cn('field py-1.5 font-mono text-[12px]', metaErrors.revision && 'border-bad/60')}
                value={draft.meta?.revision ?? 1}
                disabled={reviewApproved}
                onChange={(e) => handleMetaChange('revision', e.target.value === '' ? '' : Number(e.target.value))}
              />
            </label>
          </div>
          {metaErrors.short_code ? <span className="block text-[11px] text-bad">{metaErrors.short_code}</span> : null}
          {metaErrors.revision ? <span className="block text-[11px] text-bad">{metaErrors.revision}</span> : null}
        </div>

        {reviewApproved && reviewPack ? (
          <div className="mt-4 space-y-3 border-t border-line pt-4">
            <Notice tone="good">
              已入库：Look「{draft.meta?.look_name || reviewMeta.look_name || '未命名'}」#{reviewPack.id}
            </Notice>
            <div className="flex flex-wrap gap-2">
              <a className="btn" href={`/api/library/packs/${reviewPack.id}/download`} download>
                <IconDownload className="h-3.5 w-3.5" />
                下载 v2 机内包
              </a>
              <a className="btn" href={`/api/library/packs/${reviewPack.id}/download?format=v1`} download>
                <IconDownload className="h-3.5 w-3.5" />
                下载 v1 兼容包
              </a>
              <a className="btn-primary" href="/library">
                前往素材库
              </a>
            </div>
          </div>
        ) : (
          <div className="mt-4 space-y-3 border-t border-line pt-4">
            {approveWarnings.map((w) => (
              <Notice key={`${w.key}-${w.severity}`} tone={w.severity === 'error' ? 'bad' : 'warn'}>
                <span className="font-medium">{w.severity === 'error' ? '阻断' : '提示'} · {w.label}</span>
                {w.detail ? <span className="block text-[11px] opacity-90">{w.detail}</span> : null}
              </Notice>
            ))}
            {Object.keys(metaErrors).length ? (
              <Notice tone="bad">请先修正 Look 信息。</Notice>
            ) : null}
            <div className="rounded-lg border border-line bg-panel2/50 p-3 text-[12px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-ink">AI 评价</span>
                {draft?.evaluation ? (
                  <>
                    <Badge tone={draft.evaluation.verdict === 'pass'
                      ? 'good'
                      : draft.evaluation.verdict === 'fail' ? 'bad' : 'warn'}>
                      {draft.evaluation.verdict || 'review_required'}
                    </Badge>
                    {draft.evaluation.overall_score != null ? (
                      <span className="font-mono text-dim">{draft.evaluation.overall_score} / 5</span>
                    ) : null}
                  </>
                ) : (
                  <Badge tone="warn">未评价</Badge>
                )}
                <button
                  type="button"
                  className="btn ml-auto px-2.5 py-1 text-[12px]"
                  disabled={evaluating || approving}
                  onClick={handleEvaluate}
                >
                  {evaluating ? <Spinner className="h-3.5 w-3.5" /> : null}
                  {evaluating ? '评价中…' : '运行 AI 评价'}
                </button>
              </div>
              {draft?.evaluation?.summary ? (
                <div className="mt-1.5 text-dim">{draft.evaluation.summary}</div>
              ) : null}
              <div className="mt-1.5 text-[11px] text-faint">
                规范键：{draft?.meta?.canonical_key || draft?.evaluation?.canonical_key || '入库时自动归一'}
                （评价仅警告，不阻断入库）
              </div>
            </div>
            <button
              type="button"
              className="btn-primary w-full justify-center py-2"
              disabled={approving || Object.keys(metaErrors).length > 0}
              onClick={handleApprove}
            >
              {approving ? <Spinner className="h-3.5 w-3.5" /> : <IconCircleCheck className="h-3.5 w-3.5" />}
              {approving ? '正在入库…' : '确认入库'}
            </button>
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-3">
          <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={() => setStep(4)}>
            <IconChevronLeft className="h-3.5 w-3.5" />
            返回对比验收
          </button>
          <button
            type="button"
            className="btn-ghost ml-auto px-2 py-1.5 text-[12px] text-faint hover:text-bad"
            onClick={() => draft && askDeleteDraft(draft)}
          >
            <IconTrash className="h-3.5 w-3.5" />
            放弃并删除
          </button>
        </div>
      </section>
    </div>
  )

  // ======================= 工作区视图 =======================
  if (activeId) {
    const previewBefore = preview?.urls?.before
    const previewAfter = preview?.urls?.after
    const previewDiff = preview?.urls?.diff
    const domainLabel = cfg?.input_domains?.find((d) => d.key === draft?.input_domain)?.label

    return (
      <div className="mx-auto max-w-[1500px] p-3 sm:p-5">
        <input
          ref={frameFileRef}
          type="file"
          accept=".arw,.ARW"
          multiple
          className="hidden"
          onChange={handleFrameFiles}
        />
        <div className="mb-2 flex flex-wrap items-center gap-1.5">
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
          <button type="button" className="btn-ghost -ml-1 shrink-0 px-1.5 py-1 text-[11.5px]" onClick={backToList}>
            <IconChevronLeft className="h-3.5 w-3.5" />
            草稿列表
          </button>
          {draft ? (
            <>
              <span className="min-w-0 truncate text-[12.5px] font-semibold text-ink" title={draft.source.filename}>
                {draft.meta?.look_name || draft.source.filename}
              </span>
              <Badge tone="info">{FORMAT_LABELS[draft.source.format] || draft.source.format}</Badge>
              <Badge tone="good">校验通过</Badge>
              <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge>
            </>
          ) : null}
          <div className="ml-auto flex shrink-0 items-center gap-1.5">
            {saveState === 'saving' ? (
              <span className="inline-flex items-center gap-1 text-[10.5px] text-dim">
                <Spinner className="h-3 w-3" />
                保存中
              </span>
            ) : saveState === 'saved' ? (
              <span className="text-[10.5px] text-good">已保存</span>
            ) : saveState === 'error' ? (
              <button type="button" className="inline-flex items-center gap-1 text-[10.5px] text-bad hover:underline" onClick={flushSave}>
                <IconAlert className="h-3 w-3" />
                保存失败
              </button>
            ) : null}
            {draft ? (
              <button
                type="button"
                className="btn px-2 py-1 text-[11px]"
                title="复制源文件与预调，生成新草稿（清空训练结果）"
                onClick={async () => {
                  if (pendingRef.current) await flushSave()
                  const copy = await handleCopyDraft(draft)
                  if (copy?.id) openDraft(copy.id)
                }}
              >
                <IconCopy className="h-3 w-3" />
                复制草稿
              </button>
            ) : null}
            {draft ? (
              <button type="button" className="btn-danger px-2 py-1 text-[11px]" title="删除草稿" onClick={() => askDeleteDraft(draft)}>
                <IconTrash className="h-3 w-3" />
                删除
              </button>
            ) : null}
          </div>
        </div>

        {draftLoading ? (
          <div className="panel flex items-center justify-center gap-2 py-20 text-[13px] text-dim">
            <Spinner className="h-4 w-4 text-accent" />
            正在读取草稿…
          </div>
        ) : !draft ? (
          <EmptyState
            icon={IconWand}
            title="草稿不存在"
            desc="可能已被删除，请返回草稿列表。"
            action={<button type="button" className="btn" onClick={backToList}>返回草稿列表</button>}
          />
        ) : (
          <>
            <div className="mb-3 shrink-0">
              <StudioSteps step={step} maxStep={maxStep} onJump={(n) => setStep(n)} />
            </div>

            {/* ============ 第 1 步：导入校验 ============ */}
            {step === 1 ? (
              <div className="space-y-3 sm:space-y-4">
                <section className="panel p-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex min-w-0 items-start gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-line2 bg-panel2 text-accent">
                        <IconCircleCheck className="h-5 w-5 text-good" />
                      </div>
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate font-mono text-[14px] font-semibold text-ink" title={draft.source.filename}>
                            {draft.source.filename}
                          </span>
                          <Badge tone="info">{FORMAT_LABELS[draft.source.format] || draft.source.format}</Badge>
                          <Badge tone="good">校验通过</Badge>
                          {warnCount > 0 ? <Badge tone="warn">{warnCount} 项警告</Badge> : null}
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] text-dim">
                          <span>{draft.meta?.look_name || '未命名'}</span>
                          <span className="font-mono text-faint">ID {draft.meta?.look_id || '-'}</span>
                          <span className="font-mono text-faint">SHA {draft.source.sha256?.slice(0, 12)}…</span>
                        </div>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      <button type="button" className="btn-primary" onClick={() => setStep(2)}>
                        <IconSliders className="h-3.5 w-3.5" />
                        进入预览微调
                        <span aria-hidden>→</span>
                      </button>
                    </div>
                  </div>

                  <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {[
                      ['文件大小', fmtSize(draft.source.size)],
                      ['校验结果', `${okCount} 项通过${warnCount ? ` · ${warnCount} 警告` : ''}`],
                      [
                        draft.source.format === 'cube' ? 'LUT 规格' : 'DCP 部件',
                        draft.source.format === 'cube'
                          ? `${draft.report?.summary?.size || '?'}³ · ${draft.report?.summary?.entries || 0} 条`
                          : (draft.report?.summary?.stages || []).length
                            ? `${draft.report.summary.stages.length} 个 look 部件`
                            : '—',
                      ],
                      [
                        '输入域',
                        draft.source.format === 'cube' ? (domainLabel || 'display') : '相机 Edit 渲染（v17）',
                      ],
                    ].map(([label, value]) => (
                      <div key={label} className="rounded-lg border border-line bg-bg/45 px-3 py-2">
                        <div className="text-[10.5px] text-faint">{label}</div>
                        <div className="mt-1 truncate text-[12px] font-medium text-ink" title={String(value)}>
                          {value}
                        </div>
                      </div>
                    ))}
                  </div>
                </section>

                <div className="grid items-start gap-3 sm:gap-4 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]">
                  <div className="space-y-3">
                    <section className="panel p-4">
                      <div className="mb-3 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <IconCircleCheck className="h-4 w-4 text-good" />
                          <span className="text-[13px] font-semibold text-ink">校验报告</span>
                        </div>
                        <span className="text-[11px] text-faint">{checks.length} 项检查</span>
                      </div>
                      <ValidationChecks checks={checks} />
                      <div className="mt-3 border-t border-line pt-3">
                        <SummaryRows report={draft.report} />
                      </div>
                      <div className="mt-2.5 break-all font-mono text-[10.5px] text-faint">
                        SHA-256 {draft.source.sha256}
                      </div>
                    </section>

                    <section className="panel p-4">
                      <CurveChart
                        curve={draft.report?.tone_curve}
                        title="滤镜自身中性曲线"
                        subtitle={draft.source.format === 'cube'
                          ? '滤镜输入域 · 96 点（不含基座与预调）'
                          : 'ProfileToneCurve · 96 点（不含基座与预调）'}
                        primaryLabel="源曲线响应"
                        xLabel="滤镜输入域 0 → 1"
                        emptyText="该文件未提供可显示的色调曲线"
                      />
                      <p className="mt-2 text-[11px] leading-relaxed text-faint">
                        这是滤镜文件自身在其输入域的响应；结果页会展示相机线性输入域上「实际目标（含预调）与拟合模型」的同域响应。
                      </p>
                    </section>
                  </div>

                  <div className="space-y-3">
                    <section className="panel space-y-3 p-4">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[13px] font-semibold text-ink">滤镜信息</span>
                        <span className="text-[10.5px] text-faint">字节上限按机内规则校验</span>
                      </div>

                      <label className="block space-y-1">
                        <span className="flex items-center justify-between gap-2 text-[11.5px]">
                          <span className="text-dim">机内显示名</span>
                          <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.look_name) > 63 ? 'text-bad' : 'text-faint')}>
                            {utf8Bytes(draft.meta?.look_name)} / 63 B
                          </span>
                        </span>
                        <input
                          className={cn('field py-1.5', metaErrors.look_name && 'border-bad/60')}
                          value={draft.meta?.look_name ?? ''}
                          maxLength={80}
                          spellCheck={false}
                          onChange={(e) => handleMetaChange('look_name', e.target.value)}
                        />
                        {metaErrors.look_name ? <span className="block text-[11px] text-bad">{metaErrors.look_name}</span> : null}
                      </label>

                      <label className="block space-y-1">
                        <span className="flex items-center justify-between gap-2 text-[11.5px]">
                          <span className="text-dim">唯一 ID</span>
                          <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.look_id) > 31 ? 'text-bad' : 'text-faint')}>
                            {utf8Bytes(draft.meta?.look_id)} / 31 B
                          </span>
                        </span>
                        <input
                          className={cn('field py-1.5 font-mono text-[12px]', metaErrors.look_id && 'border-bad/60')}
                          value={draft.meta?.look_id ?? ''}
                          maxLength={40}
                          spellCheck={false}
                          onChange={(e) => handleMetaChange('look_id', e.target.value)}
                        />
                        {metaErrors.look_id ? <span className="block text-[11px] text-bad">{metaErrors.look_id}</span> : null}
                      </label>

                      <div className="grid grid-cols-[minmax(0,1fr)_96px] gap-2">
                        <label className="block space-y-1">
                          <span className="flex items-center justify-between gap-2 text-[11.5px]">
                            <span className="text-dim">短码</span>
                            <span className={cn('font-mono text-[10.5px]', utf8Bytes(draft.meta?.short_code) > 16 ? 'text-bad' : 'text-faint')}>
                              {utf8Bytes(draft.meta?.short_code)} / 16 B
                            </span>
                          </span>
                          <input
                            className={cn('field py-1.5 font-mono text-[12px]', metaErrors.short_code && 'border-bad/60')}
                            value={draft.meta?.short_code ?? ''}
                            maxLength={20}
                            spellCheck={false}
                            onChange={(e) => handleMetaChange('short_code', e.target.value)}
                          />
                        </label>
                        <label className="block space-y-1">
                          <span className="text-[11.5px] text-dim">修订号</span>
                          <input
                            type="number"
                            min={1}
                            max={4294967295}
                            className={cn('field py-1.5 font-mono text-[12px]', metaErrors.revision && 'border-bad/60')}
                            value={draft.meta?.revision ?? 1}
                            onChange={(e) => handleMetaChange('revision', e.target.value === '' ? '' : Number(e.target.value))}
                          />
                        </label>
                      </div>
                      {metaErrors.short_code ? <span className="block text-[11px] text-bad">{metaErrors.short_code}</span> : null}
                      {metaErrors.revision ? <span className="block text-[11px] text-bad">{metaErrors.revision}</span> : null}
                    </section>

                    {draft.source.format === 'cube' ? (
                      <section className="panel space-y-2 p-4">
                        <div className="text-[13px] font-semibold text-ink">输入域</div>
                        <select
                          className="field py-1.5"
                          value={draft.input_domain || 'display'}
                          onChange={(e) => handleDomainChange(e.target.value)}
                        >
                          {(cfg?.input_domains || []).map((item) => (
                            <option key={item.key} value={item.key}>{item.label}</option>
                          ))}
                        </select>
                        {domainInfo?.desc ? (
                          <p className="text-[11.5px] leading-relaxed text-faint">{domainInfo.desc}</p>
                        ) : null}
                      </section>
                    ) : (
                      <section className="panel p-4">
                        <div className="mb-2 text-[13px] font-semibold text-ink">输入域</div>
                        <Notice tone="info">DCP 对齐 v17 管线：相机 Edit 渲染 → ProPhoto → color-only 便携 look → 饱和度 0.78，无需选择输入域；精训管线待优化，当前暂不支持训练。</Notice>
                      </section>
                    )}
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11.5px] text-faint">
                    重要校验信息已集中在顶部；确认无误后进入第 2 步预览与专业预调节。
                  </span>
                  <button type="button" className="btn-primary" onClick={() => setStep(2)}>
                    <IconSliders className="h-3.5 w-3.5" />
                    下一步：预览微调
                    <span aria-hidden>→</span>
                  </button>
                </div>
              </div>
            ) : step === 2 ? (
              /* ============ 第 2 步：预览微调（真实目标 + 专业调色） ============ */
              <div className="grid items-start gap-3 sm:gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
                <div className="min-w-0 space-y-3">
                  <section className="panel overflow-hidden">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="flex items-center gap-1.5">
                          <IconImage className="h-4 w-4 text-faint" />
                          <span className="text-[13px] font-semibold text-ink">效果预览</span>
                        </div>
                        <BuiltinPicker
                          items={previewItems}
                          currentId={builtinId}
                          loading={false}
                          importing={frameImporting}
                          onImport={openFramePicker}
                          onSelect={(item) => setBuiltinId(item.id)}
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
                            {preview ? '渲染中…' : '生成目标预览…'}
                          </span>
                        ) : previewError ? (
                          <span className="text-bad">预览失败</span>
                        ) : preview ? (
                          <span className="font-mono text-faint">{preview.elapsed_ms} ms · {preview.width}×{preview.height}</span>
                        ) : null}
                      </div>
                    </div>

                    <div className="p-3 sm:p-4">
                      {previewError ? (
                        <Notice tone="bad" action={
                          <button type="button" className="btn-ghost shrink-0 px-2 py-1 text-[12px]"
                            onClick={() => setPreviewNonce((n) => n + 1)}>
                            <IconRefresh className="h-3.5 w-3.5" />
                            重试
                          </button>
                        }>
                          预览渲染失败：{previewError}
                        </Notice>
                      ) : null}

                      <div className="relative overflow-hidden rounded-lg border border-line bg-black/75">
                        {!preview ? (
                          <div className="flex items-center justify-center" style={{ aspectRatio: '3 / 2' }}>
                            <div className="flex flex-col items-center gap-2 text-[12px] text-dim">
                              <Spinner className="h-5 w-5 text-accent" />
                              正在渲染目标效果与预调节…
                            </div>
                          </div>
                        ) : viewMode === 'split' ? (
                          <SplitCompare
                            beforeSrc={previewBefore}
                            afterSrc={previewAfter}
                            beforeLabel="原片"
                            afterLabel="目标效果 · 实时预调"
                            alt={`${draft.source.filename} 目标预览`}
                            initial={50}
                          />
                        ) : (
                          <div className="relative w-full" style={{ aspectRatio: '3 / 2' }}>
                            <img
                              src={viewMode === 'before' ? previewBefore : viewMode === 'after' ? previewAfter : previewDiff}
                              alt={VIEW_MODES.find((m) => m.key === viewMode)?.label || '预览'}
                              draggable={false}
                              className="absolute inset-0 h-full w-full object-contain"
                            />
                            <span className="pointer-events-none absolute top-2 left-2 rounded-md border border-line2 bg-bg/75 px-2 py-0.5 text-[11px] font-medium text-ink backdrop-blur-sm">
                              {VIEW_MODES.find((m) => m.key === viewMode)?.label}
                            </span>
                            {viewMode === 'diff' ? (
                              <span className="pointer-events-none absolute right-2 bottom-2 rounded-md border border-line bg-bg/75 px-2 py-0.5 text-[10.5px] text-dim">
                                亮度差 ×4（白 = 差异大）
                              </span>
                            ) : null}
                          </div>
                        )}
                        {preview && previewLoading ? (
                          <div className="pointer-events-none absolute top-2 right-2 inline-flex items-center gap-1.5 rounded-md border border-line2 bg-bg/80 px-2 py-1 text-[10.5px] text-accent backdrop-blur-sm">
                            <Spinner className="h-3 w-3" />
                            更新中
                          </div>
                        ) : null}
                      </div>

                      <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-faint">
                        <span>样张 {currentBuiltin?.filename || preview?.image_id || builtinId}</span>
                        <span>·</span>
                        <span>
                          {draft.source.format === 'cube'
                            ? `cube 输入域：${domainLabel || draft.input_domain || 'display'}`
                            : 'DCP：相机 Edit 渲染 → color-only 便携 look（饱和度 0.78）'}
                        </span>
                        {currentBuiltin?.custom ? (
                          <>
                            <span>·</span>
                            <span>自定义 RAW 样张</span>
                          </>
                        ) : null}
                        <span>·</span>
                        <span>右侧预调实时烘焙到目标效果，所有改动自动保存</span>
                      </div>
                    </div>
                  </section>

                  <section className="panel flex flex-wrap items-center gap-2 p-3.5">
                    <button type="button" className="btn" onClick={() => setStep(1)}>
                      <IconChevronLeft className="h-3.5 w-3.5" />
                      返回导入校验
                    </button>
                    {PRECISE_TRAINING_ENABLED ? (
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={starting || !preciseReady}
                        title={preciseReady ? '按 v17 流程联合精修 matrix/gamma/coef8，再拟合 405 网格' : '需要本地训练关键参数与基础风格包'}
                        onClick={() => handleStartTraining('precise')}
                      >
                        <IconWand className="h-3.5 w-3.5" />
                        开始精训
                      </button>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-[11.5px] text-faint">
                        <Badge tone="warn">精训</Badge>
                        管线待优化
                      </span>
                    )}
                    <button
                      type="button"
                      className={cn(PRECISE_TRAINING_ENABLED ? 'btn' : 'btn-primary')}
                      disabled={starting || !quickAllowed}
                      title={quickAllowed
                        ? '从 cube 格点秒级拟合'
                        : draft.source.format !== 'cube'
                          ? 'DCP 精训管线待优化，当前暂不支持训练'
                          : '快速拟合仅支持显示域 .cube'}
                      onClick={() => handleStartTraining('quick')}
                    >
                      <IconWand className="h-3.5 w-3.5" />
                      开始快速拟合
                    </button>
                    <button type="button" className="btn" onClick={() => setStep(3)}>
                      训练设置
                    </button>
                    <span className="text-[11.5px] text-faint">
                      精训管线待优化，当前仅开放快速拟合；预调会烘焙进训练目标，完成后进入对比验收，满意才入库。
                    </span>
                    {trainError ? <span className="text-[11.5px] text-bad">{trainError}</span> : null}
                  </section>
                </div>

                <div className="min-w-0">
                  <section className="panel p-3.5">
                    <div className="mb-3 flex items-start justify-between gap-2">
                      <div>
                        <div className="text-[13px] font-semibold text-ink">专业预调节</div>
                        <div className="mt-0.5 text-[11.5px] leading-relaxed text-dim">
                          作用于目标效果；数值可直接输入，双击名称重置单项
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-ghost shrink-0 px-2 py-1 text-[11.5px]"
                        onClick={handleResetPreAdjust}
                        disabled={!cfg?.pre_adjust_defs?.length}
                      >
                        <IconRefresh className="h-3 w-3" />
                        重置全部
                      </button>
                    </div>
                    <Histogram histogram={preview?.histogram} className="mb-3" />
                    {cfg?.pre_adjust_defs?.length ? (
                      <PreAdjustPanel
                        defs={cfg.pre_adjust_defs}
                        groups={cfg.pre_adjust_groups || []}
                        channels={cfg.hsl_channels || []}
                        curveChannels={cfg.curve_channels || []}
                        histogram={preview?.histogram}
                        value={draft.pre_adjust}
                        onChange={handlePreAdjust}
                      />
                    ) : (
                      <div className="flex items-center gap-2 py-4 text-[12px] text-dim">
                        <Spinner className="h-4 w-4 text-accent" />
                        正在加载预调配置…
                      </div>
                    )}
                  </section>
                  {cfgError ? <Notice tone="bad" className="mt-3">加载工坊配置失败：{cfgError}</Notice> : null}
                </div>
              </div>
            ) : step === 3 ? (
              step3View
            ) : step === 4 ? (
              step4View
            ) : (
              step5View
            )}
          </>
        )}
      </div>
    )
  }

  // ======================= 工坊首页 =======================
  return (
    <div className="mx-auto max-w-[1400px] p-3 sm:p-6">
      <PageHeader
        title="滤镜工坊"
        desc="把外部 .cube / .dcp 滤镜加工成 A7C 机内 Look（导入校验 → 预览微调 → 训练拟合 → 对比验收 → 入库）；也可从已有 Look 直接微调，不走训练拟合"
      />

      {cfgError ? (
        <Notice tone="bad" className="mb-4">加载工坊配置失败：{cfgError}</Notice>
      ) : null}

      <div className="mb-4 grid gap-3 sm:mb-5 lg:grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)]">
        <DropSurface onFiles={handleFiles} disabled={importing} className="rounded-xl">
          <div className="panel flex h-full flex-col justify-center gap-3 border-dashed p-5 sm:p-6">
            <div className="flex items-center gap-3">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-accent/30 bg-accent/10 text-accent">
                {importing ? <Spinner className="h-5 w-5" /> : <IconWand className="h-5 w-5" />}
              </div>
              <div className="min-w-0">
                <div className="text-[15px] font-semibold text-ink">
                  {importing ? '正在解析并校验文件…' : '导入滤镜文件'}
                </div>
                <div className="mt-1 text-[12.5px] leading-relaxed text-dim">
                  拖入或选择 <span className="font-mono text-ink">.cube</span> /{' '}
                  <span className="font-mono text-ink">.dcp</span> 文件，先校验再进入第 1 步草稿工作区。
                </div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className="btn-primary" onClick={openFilePicker} disabled={importing}>
                <IconUpload className="h-3.5 w-3.5" />
                选择 .cube / .dcp 文件
              </button>
              <Link to="/studio/look" className="btn">
                <IconSliders className="h-3.5 w-3.5" />
                从已有 Look 微调
              </Link>
              <span className="text-[11.5px] text-faint">
                3D .cube ≤ {fmtSize(cfg?.limits?.cube_bytes ?? 64 * 1024 * 1024)} · DCP ≤{' '}
                {fmtSize(cfg?.limits?.dcp_bytes ?? 16 * 1024 * 1024)}
              </span>
            </div>
            <input
              ref={fileRef}
              type="file"
              accept=".cube,.dcp"
              className="hidden"
              onChange={(e) => {
                const files = e.target.files ? Array.from(e.target.files) : []
                e.target.value = ''
                handleFiles(files)
              }}
            />
          </div>
        </DropSurface>

        <section className="panel p-4">
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] font-semibold text-ink">本地准备状态</span>
            <Badge tone="info">{cfg?.stage === 'M1' ? '训练已接入' : '预览已接入'}</Badge>
          </div>
          {cfg ? (
            <div className="space-y-2.5 text-[12px]">
              <div className="flex items-center justify-between gap-2">
                <span className="text-dim">基础风格包</span>
                <span className="flex items-center gap-1.5">
                  {cfg.base_pack?.ready ? (
                    <>
                      <Badge tone="good">就绪</Badge>
                      <span className="max-w-[150px] truncate font-mono text-[10.5px] text-faint">
                        {cfg.base_pack.filename}
                      </span>
                    </>
                  ) : (
                    <Badge tone="warn">未配置</Badge>
                  )}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-dim">训练帧池</span>
                <span className="text-ink">
                  内置 {cfg.training_frames?.builtin ?? 0} 张 · 本地 {cfg.training_frames?.local ?? 0} 张
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-dim">训练关键参数</span>
                <Badge tone={cfg.training_params?.ready ? 'good' : 'warn'}>
                  {cfg.training_params?.ready ? '本地已配置' : '未配置（训练前需配置）'}
                </Badge>
              </div>
              {!cfg.base_pack?.ready ? (
                <Notice tone="warn">
                  基础风格包未就绪：请将 coef8_wb_Standard.json 放到本地 data/studio/base_pack/（不入公开仓库）。
                </Notice>
              ) : null}
            </div>
          ) : (
            <div className="flex items-center gap-2 py-3 text-[12px] text-dim">
              <Spinner className="h-4 w-4 text-accent" />
              正在加载配置…
            </div>
          )}
          <div className="mt-3 border-t border-line pt-3 text-[11.5px] leading-relaxed text-faint">
            已接入：导入校验、真实目标预览与专业预调、快速拟合、对比验收、单 Look 入库与 v1 兼容导出；以及「从已有 Look 微调」路径（原生参数直改，不走训练拟合）。精训（v17）管线待优化，暂未开放。
          </div>
        </section>
      </div>

      {importError ? (
        <Notice tone="bad" className="mb-4" action={
          <button type="button" className="btn-ghost shrink-0 px-2 py-1 text-[12px]" onClick={() => setImportError('')}>
            <IconX className="h-3.5 w-3.5" />
          </button>
        }>
          导入失败：{importError}
        </Notice>
      ) : null}

      {invalidReport ? (
        <section className="panel anim-pop mb-4 p-4">
          <div className="mb-3 flex items-start justify-between gap-3">
            <div className="flex items-center gap-2">
              <IconAlert className="h-4 w-4 text-bad" />
              <div>
                <div className="text-[13px] font-semibold text-ink">校验未通过：{invalidName || invalidReport.filename}</div>
                <div className="mt-0.5 text-[11.5px] text-dim">
                  {invalidReport.error || '请根据下面的校验结果修正文件后重新导入'}
                </div>
              </div>
            </div>
            <button
              type="button"
              className="btn-ghost -mr-1 -mt-1 p-1.5"
              aria-label="关闭校验报告"
              onClick={() => setInvalidReport(null)}
            >
              <IconX className="h-4 w-4" />
            </button>
          </div>
          <ValidationChecks checks={invalidReport.checks || []} />
        </section>
      ) : null}

      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-[15px] font-semibold text-ink">草稿</h2>
          <Badge>{drafts.length}</Badge>
        </div>
        <button
          type="button"
          className="btn-ghost"
          onClick={refreshDraftList}
          disabled={draftsLoading}
        >
          <IconRefresh className="h-3.5 w-3.5" />
          刷新
        </button>
      </div>

      {draftsLoading ? (
        <div className="panel flex items-center justify-center gap-2 py-16 text-[13px] text-dim">
          <Spinner className="h-4 w-4 text-accent" />
          正在加载草稿…
        </div>
      ) : drafts.length === 0 ? (
        <div className="panel">
          <EmptyState
            icon={IconWand}
            title="还没有滤镜草稿"
            desc="拖入或选择一个 .cube / .dcp 文件，校验通过后会生成草稿。"
            action={
              <button type="button" className="btn-primary" onClick={openFilePicker} disabled={importing}>
                <IconUpload className="h-3.5 w-3.5" />
                导入第一个滤镜
              </button>
            }
          />
        </div>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {drafts.map((item) => {
            const st = STATUS_META[item.status] || STATUS_META.preview
            return (
              <div key={item.id} className="panel flex flex-col p-3.5 transition-colors hover:border-line2">
                <div className="flex items-start gap-2.5">
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-line2 bg-panel2 text-accent">
                    <IconWand className="h-4 w-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="truncate font-mono text-[12.5px] font-medium text-ink" title={item.filename}>
                        {item.filename}
                      </span>
                      <Badge tone="info">{FORMAT_LABELS[item.format] || item.format}</Badge>
                      {item.copied_from ? <Badge tone="default">副本</Badge> : null}
                      {item.warning_count > 0 ? <Badge tone="warn">{item.warning_count} 警告</Badge> : null}
                    </div>
                    <div className="mt-1 truncate text-[12px] text-dim">
                      {item.meta?.look_name || '未命名'} · ID {item.meta?.look_id || '-'}
                    </div>
                  </div>
                  <Badge tone={st.tone}>{st.label}</Badge>
                </div>
                <div className="mt-2.5 line-clamp-2 text-[11.5px] leading-relaxed text-faint">
                  {draftSummaryLine(item)}
                </div>
                <div className="mt-1 text-[11px] text-faint">
                  {fmtSize(item.size)} · 更新于 {item.updated_at}
                </div>
                <div className="mt-3 flex items-center justify-between gap-2 border-t border-line pt-2.5">
                  <button
                    type="button"
                    className="btn-primary px-3 py-1.5 text-[12px]"
                    onClick={() => (
                      item.format === 'look' ? navigate(`/studio/look/${item.id}`) : openDraft(item.id)
                    )}
                  >
                    {item.format === 'look' ? '打开微调' : '打开草稿'}
                  </button>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      className="btn-ghost px-2 py-1.5 text-[12px] text-faint hover:text-ink"
                      onClick={() => handleCopyDraft(item)}
                      title="复制源文件与预调，生成新草稿（清空训练结果）"
                    >
                      <IconCopy className="h-3.5 w-3.5" />
                      复制
                    </button>
                    <button
                      type="button"
                      className="btn-ghost px-2 py-1.5 text-[12px] text-faint hover:text-bad"
                      onClick={() => askDeleteDraft(item)}
                      title="删除草稿"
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

      <div className="mt-6 flex items-start gap-2 text-[11.5px] leading-relaxed text-faint">
        <IconInfo className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <span>
          草稿只保存在本机 data/drafts/，不会出现在素材库或相机；只有验收通过后才会生成 ZVLOOK01 v2 单 Look 包入库。
        </span>
      </div>
    </div>
  )
}

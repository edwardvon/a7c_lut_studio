import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  apiFetch,
  studioConfig,
  studioDeleteDraft,
  studioGetDraft,
  studioImportFile,
  studioListDrafts,
  studioPatchDraft,
  studioPreviewDraft,
} from '../api.js'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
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
import SplitCompare from '../components/SplitCompare.jsx'
import {
  IconAlert,
  IconChevronLeft,
  IconCircleCheck,
  IconImage,
  IconInfo,
  IconRefresh,
  IconSliders,
  IconTrash,
  IconUpload,
  IconWand,
  IconX,
} from '../components/Icons.jsx'
import { cn, fmtSize } from '../utils.js'

const FORMAT_LABELS = { cube: '3D .cube', dcp: 'DCP' }
const STATUS_META = {
  preview: { label: '待预览', tone: 'accent' },
  training: { label: '训练中', tone: 'info' },
  awaiting: { label: '待验收', tone: 'warn' },
  approved: { label: '已入库', tone: 'good' },
  failed: { label: '失败', tone: 'bad' },
}
const STUDIO_STEPS = ['导入校验', '预览微调', '训练拟合', '对比验收', '入库']
const MAX_ACTIVE_STEP = 2
const VIEW_MODES = [
  { key: 'before', label: '原片' },
  { key: 'split', label: '分屏对比' },
  { key: 'after', label: '效果' },
  { key: 'diff', label: '差异 ×4' },
]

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
  if (d.format === 'cube') {
    const title = s.title ? `${s.title} · ` : ''
    return `${title}${s.size || '?'}³ · ${s.entries || 0} 条`
  }
  if (d.format === 'dcp') {
    return `${s.profile_name || 'DCP'} · ${(s.stages || []).join(' / ') || '便携 look'}`
  }
  return d.filename || ''
}

function StudioSteps({ step, onJump }) {
  return (
    <div className="flex items-center gap-1 overflow-x-auto pb-0.5">
      {STUDIO_STEPS.map((label, idx) => {
        const n = idx + 1
        const active = n === step
        const done = n < step
        const clickable = n <= MAX_ACTIVE_STEP && onJump
        const locked = n > MAX_ACTIVE_STEP
        return (
          <div key={label} className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              disabled={!clickable}
              title={locked ? `${label}将在后续里程碑接入` : `切换到「${label}」`}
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
              {locked ? <span className="text-[9px] opacity-70">后续</span> : null}
            </button>
            {idx < STUDIO_STEPS.length - 1 ? <span className="h-px w-2.5 bg-line2" /> : null}
          </div>
        )
      })}
    </div>
  )
}

export default function StudioPage() {
  const toast = useToast()
  const confirm = useConfirm()

  const [cfg, setCfg] = useState(null)
  const [cfgError, setCfgError] = useState('')
  const [drafts, setDrafts] = useState([])
  const [draftsLoading, setDraftsLoading] = useState(true)
  const [activeId, setActiveId] = useState(null)
  const [draft, setDraft] = useState(null)
  const [draftLoading, setDraftLoading] = useState(false)
  const [step, setStep] = useState(1)
  const [importing, setImporting] = useState(false)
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

  const fileRef = useRef(null)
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
        image: { kind: 'builtin', id: params.builtinId },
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

  const openDraft = useCallback(async (id) => {
    if (pendingRef.current) await flushSave()
    resetPreviewState()
    setStep(1)
    setActiveId(id)
    setDraftLoading(true)
    try {
      const res = await studioGetDraft(id)
      setDraft(res.draft)
      draftRef.current = res.draft
      setSaveState('idle')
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
  }, [flushSave, refreshDraftList, toast])

  const backToList = async () => {
    if (pendingRef.current) await flushSave()
    resetPreviewState()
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

  const metaErrors = useMemo(() => (draft ? validateMetaClient(draft.meta || {}) : {}), [draft])
  const currentBuiltin = builtins.find((b) => b.id === builtinId) || builtins.find((b) => b.ready)
  const domainInfo = cfg?.input_domains?.find((d) => d.key === draft?.input_domain)
  const statusInfo = draft ? (STATUS_META[draft.status] || STATUS_META.preview) : STATUS_META.preview
  const checks = draft?.report?.checks || []
  const okCount = checks.filter((c) => c.status === 'ok').length
  const warnCount = checks.filter((c) => c.status === 'warn').length

  // ======================= 工作区视图 =======================
  if (activeId) {
    const previewBefore = preview?.urls?.before
    const previewAfter = preview?.urls?.after
    const previewDiff = preview?.urls?.diff
    const domainLabel = cfg?.input_domains?.find((d) => d.key === draft?.input_domain)?.label

    return (
      <div className="mx-auto max-w-[1500px] p-3 sm:p-5">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <button type="button" className="btn-ghost -ml-2" onClick={backToList}>
            <IconChevronLeft className="h-4 w-4" />
            草稿列表
          </button>
          {draft ? (
            <>
              <span className="truncate font-mono text-[12.5px] font-medium text-ink" title={draft.source.filename}>
                {draft.source.filename}
              </span>
              <Badge tone="info">{FORMAT_LABELS[draft.source.format] || draft.source.format}</Badge>
              <Badge tone="good">校验通过</Badge>
              <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge>
            </>
          ) : null}
          <div className="ml-auto flex items-center gap-2">
            {saveState === 'saving' ? (
              <span className="inline-flex items-center gap-1.5 text-[11.5px] text-dim">
                <Spinner className="h-3.5 w-3.5" />
                保存中…
              </span>
            ) : saveState === 'saved' ? (
              <span className="text-[11.5px] text-good">已保存</span>
            ) : saveState === 'error' ? (
              <button type="button" className="text-[11.5px] text-bad hover:underline" onClick={flushSave}>
                保存失败，点击重试
              </button>
            ) : null}
            {draft ? (
              <button type="button" className="btn-danger px-2.5 py-1.5 text-[12px]" onClick={() => askDeleteDraft(draft)}>
                <IconTrash className="h-3.5 w-3.5" />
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
            <div className="mb-3">
              <StudioSteps step={step} onJump={(n) => setStep(n)} />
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
                        draft.source.format === 'cube' ? (domainLabel || 'display') : '相机线性域（RAW）',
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
                        title="目标色调曲线"
                        subtitle={draft.source.format === 'cube' ? '中性对角线 · 96 点' : 'ProfileToneCurve · 96 点'}
                        primaryLabel="目标亮度"
                        emptyText="该文件未提供可显示的色调曲线"
                      />
                      <p className="mt-2 text-[11px] leading-relaxed text-faint">
                        矩阵与 405 网格摘要将在训练拟合后展示。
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
                        <Notice tone="info">DCP 固定走相机线性域（DNG 色彩矩阵 → ProPhoto → 便携 look），无需选择输入域。</Notice>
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
            ) : (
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
                          items={builtins}
                          currentId={builtinId}
                          loading={false}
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
                            : 'DCP：内置 RAW 相机线性域 → 便携 look'}
                        </span>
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
                    <button type="button" className="btn-primary" disabled title="训练拟合将在 M1/M2 接入">
                      <IconWand className="h-3.5 w-3.5" />
                      开始训练
                    </button>
                    <button type="button" className="btn" disabled title="快速拟合将在 M1 接入">
                      快速拟合
                    </button>
                    <span className="text-[11.5px] text-faint">
                      训练拟合与对比验收将在 M1 / M2 接入；当前已完成真实目标预览与专业预调节。
                    </span>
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
        desc="把外部 .cube / .dcp 滤镜加工成 A7C 机内 Look：导入校验 → 预览微调 → 训练拟合 → 对比验收 → 满意入库"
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
            <Badge tone="info">预览已接入</Badge>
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
                  {cfg.training_params?.ready ? '本地已配置' : '未配置（M1 起需要）'}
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
            已接入：导入校验、草稿管理、真实目标预览（cube / DCP）与专业预调节（影调、白平衡、HSL 颜色混合、分离色调）。训练拟合、对比验收与入库将在 M1 / M2 接入。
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
                  <button type="button" className="btn-primary px-3 py-1.5 text-[12px]" onClick={() => openDraft(item.id)}>
                    打开草稿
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

import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { apiFetch } from '../api.js'
import { useToast } from '../context/ToastContext.jsx'
import {
  ADJUST_DEFS,
  MAX_COMPARE,
  cn,
  fmtAdjustValue,
  fmtSize,
  isArwFile,
  isImageFile,
} from '../utils.js'
import LookPicker from '../components/LookPicker.jsx'
import BuiltinPicker from '../components/BuiltinPicker.jsx'
import Lightbox from '../components/Lightbox.jsx'
import {
  Badge,
  DropSurface,
  EmptyState,
  Notice,
  PageHeader,
  Slider,
  Spinner,
} from '../components/ui.jsx'
import {
  IconAlert,
  IconDownload,
  IconEye,
  IconEyeOff,
  IconImage,
  IconMaximize,
  IconRefresh,
  IconSliders,
  IconX,
} from '../components/Icons.jsx'

const ADJUST_DEFAULTS = {
  contrast: 0,
  highlights: 0,
  shadows: 0,
  saturation: 0,
  fade: 0,
  strength10: 10,
}

function clampNum(v) {
  const map = { strength10: [1, 10], contrast: [-9, 9], highlights: [-9, 9], shadows: [-9, 9], saturation: [-9, 9], fade: [0, 9] }
  const [lo, hi] = map[v.key] || [-9, 9]
  return Math.max(lo, Math.min(hi, Number(v.value)))
}

export default function PreviewPage() {
  const toast = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const [looks, setLooks] = useState([])
  const [looksLoading, setLooksLoading] = useState(true)
  const [looksError, setLooksError] = useState('')
  const [selectedIds, setSelectedIds] = useState([])
  const [image, setImage] = useState(null)
  const [overrides, setOverrides] = useState({})
  const [showDiff, setShowDiff] = useState(false)
  const [focusMode, setFocusMode] = useState(false)
  const [result, setResult] = useState(null)
  const [originalResult, setOriginalResult] = useState(null)
  const [originalLoading, setOriginalLoading] = useState(false)
  const [builtins, setBuiltins] = useState([])
  const [defaultLoading, setDefaultLoading] = useState(false)
  const [rendering, setRendering] = useState(false)
  const [hdRenderingId, setHdRenderingId] = useState(null)
  const [renderError, setRenderError] = useState('')
  const [lastRenderedKey, setLastRenderedKey] = useState('')
  const [lightbox, setLightbox] = useState(-1)

  const fileInputRef = useRef(null)
  const seqRef = useRef(0)
  const queryAppliedRef = useRef(false)
  const defaultInitRef = useRef(false)
  const uidRef = useRef(0)

  // ---- 读取素材库 Look ----
  useEffect(() => {
    let alive = true
    setLooksLoading(true)
    apiFetch('/api/library/looks')
      .then((d) => {
        if (!alive) return
        setLooks(d.looks || [])
        setLooksError('')
      })
      .catch((e) => {
        if (!alive) return
        setLooksError(e.message || '加载素材库失败')
      })
      .finally(() => {
        if (alive) setLooksLoading(false)
      })
    return () => {
      alive = false
    }
  }, [])

  // 从素材库跳转过来时，按 ?looks=1,2 预选
  useEffect(() => {
    if (looksLoading || queryAppliedRef.current) return
    queryAppliedRef.current = true
    const raw = searchParams.get('looks')
    if (!raw) return
    const ids = raw
      .split(',')
      .map((v) => Number(v.trim()))
      .filter((id) => Number.isInteger(id) && looks.some((l) => l.id === id))
    if (ids.length) setSelectedIds(Array.from(new Set(ids)).slice(0, MAX_COMPARE))
    const next = new URLSearchParams(searchParams)
    next.delete('looks')
    setSearchParams(next, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [looksLoading, looks])

  // 卸载时释放本地预览 URL
  useEffect(() => {
    return () => {
      if (image?.url) URL.revokeObjectURL(image.url)
    }
  }, [image])

  const selectedLooks = useMemo(
    () => selectedIds.map((id) => looks.find((l) => l.id === id)).filter(Boolean),
    [selectedIds, looks],
  )

  const firstLook = selectedLooks[0]

  // ---- 选图 ----
  const applyImage = (file, name, arw, isDefault = false) => {
    if (image?.url?.startsWith('blob:')) URL.revokeObjectURL(image.url)
    seqRef.current += 1
    setImage({
      uid: ++uidRef.current,
      file,
      name,
      size: file.size,
      url: URL.createObjectURL(file),
      isArw: arw,
      isDefault,
    })
    setResult(null)
    setOriginalResult(null)
    setOriginalLoading(false)
    setRendering(false)
    setHdRenderingId(null)
    setLastRenderedKey('')
    setRenderError('')
    setShowDiff(false)
    setLightbox(-1)
  }

  // 应用一张内置预览图（使用服务端预处理的解码结果，无需现场下载/解码 RAW）
  const applyBuiltin = (item) => {
    if (image?.url?.startsWith('blob:')) URL.revokeObjectURL(image.url)
    seqRef.current += 1
    setImage({
      uid: ++uidRef.current,
      file: null,
      name: item.filename,
      size: item.size || 0,
      url: item.urls.before,
      isArw: true,
      isBuiltin: true,
      builtinId: item.id,
      isDefault: Boolean(item.default),
    })
    setOriginalResult({
      domain: item.domain,
      orig_width: item.orig_width,
      orig_height: item.orig_height,
      urls: item.urls,
    })
    setOriginalLoading(false)
    setResult(null)
    setRendering(false)
    setHdRenderingId(null)
    setLastRenderedKey('')
    setRenderError('')
    setShowDiff(false)
    setLightbox(-1)
  }

  const loadBuiltins = async () => {
    try {
      const d = await apiFetch('/api/preview/builtin')
      const items = d.items || []
      setBuiltins(items)
      return items
    } catch (e) {
      toast.error(e.message || '加载内置预览图失败')
      return []
    }
  }

  // 切换内置图；不传参数时刷新列表并切回默认图
  const selectBuiltin = async (item) => {
    setDefaultLoading(true)
    try {
      let target = item
      if (!target) {
        const items = await loadBuiltins()
        target = items.find((it) => it.default) || items[0]
        if (!target) throw new Error('未找到内置预览图')
      }
      if (!target.ready) throw new Error(target.error || '该内置图尚未就绪')
      applyBuiltin(target)
    } catch (e) {
      toast.error(e.message || '加载内置预览图失败')
    } finally {
      setDefaultLoading(false)
    }
  }

  // 进入预览页时载入内置图列表并显示默认图
  useEffect(() => {
    if (defaultInitRef.current) return
    defaultInitRef.current = true
    ;(async () => {
      const items = await loadBuiltins()
      const target = items.find((it) => it.default) || items[0]
      if (target?.ready) applyBuiltin(target)
    })()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const acceptFiles = (files) => {
    const file = files?.[0]
    if (!file) return
    if (!isImageFile(file.name)) {
      toast.error('只支持 JPG / PNG / ARW 图片')
      return
    }
    const arw = isArwFile(file.name)
    const limit = arw ? 128 * 1024 * 1024 : 40 * 1024 * 1024
    if (file.size > limit) {
      toast.error(arw ? 'ARW 文件超过 128 MB 上限' : '图片超过 40 MB 上限')
      return
    }
    applyImage(file, file.name, arw, false)
  }

  const clearImage = () => {
    if (image?.url?.startsWith('blob:')) URL.revokeObjectURL(image.url)
    setImage(null)
    setResult(null)
    setOriginalResult(null)
    setOriginalLoading(false)
    setLastRenderedKey('')
    setRenderError('')
    setShowDiff(false)
    setLightbox(-1)
    setRendering(false)
    setHdRenderingId(null)
    seqRef.current += 1
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  // ---- 渲染（手动按键触发，避免选择 Look / 拖动参数时连续产生渲染任务） ----
  const renderKey = useMemo(() => {
    if (!image) return ''
    const ov = Object.keys(overrides)
      .sort()
      .map((k) => `${k}=${overrides[k]}`)
      .join(',')
    return `${image.uid}|${selectedIds.join(',')}|${ov}`
  }, [image, selectedIds, overrides])

  const dirty = Boolean(image && selectedIds.length > 0 && renderKey !== lastRenderedKey)

  const doRender = async () => {
    if (!image || selectedIds.length === 0 || rendering) return
    const seq = ++seqRef.current
    const keyAtStart = renderKey
    setRendering(true)
    setRenderError('')
    const qs = new URLSearchParams()
    qs.set('looks', selectedIds.join(','))
    qs.set('name', image.name)
    if (image.isBuiltin) {
      qs.set('source', 'builtin')
      qs.set('builtin', image.builtinId)
    }
    for (const [key, value] of Object.entries(overrides)) {
      if (value !== null && value !== undefined) qs.set(key, String(value))
    }
    try {
      const data = await apiFetch(`/api/render/preview?${qs.toString()}`, {
        method: 'POST',
        ...(image.isBuiltin
          ? {}
          : { headers: { 'Content-Type': 'application/octet-stream' }, body: image.file }),
      })
      if (seq !== seqRef.current) return
      setResult(data)
      setLastRenderedKey(keyAtStart)
    } catch (e) {
      if (seq !== seqRef.current) return
      setRenderError(e.message || '渲染失败')
      setResult(null)
      setLastRenderedKey('')
    } finally {
      if (seq === seqRef.current) setRendering(false)
    }
  }

  const doHdRender = async (look, adjust) => {
    if (!image || !look || hdRenderingId !== null) return
    const qs = new URLSearchParams()
    qs.set('look', String(look.id))
    qs.set('name', image.name)
    if (image.isBuiltin) {
      qs.set('source', 'builtin')
      qs.set('builtin', image.builtinId)
    }
    for (const key of ['contrast', 'highlights', 'shadows', 'saturation', 'fade', 'strength10']) {
      if (adjust?.[key] !== null && adjust?.[key] !== undefined) {
        qs.set(key, String(adjust[key]))
      }
    }
    setHdRenderingId(look.id)
    try {
      const resp = await fetch(`/api/render/hd?${qs.toString()}`, {
        method: 'POST',
        cache: 'no-store',
        ...(image.isBuiltin
          ? {}
          : { headers: { 'Content-Type': 'application/octet-stream' }, body: image.file }),
      })
      if (!resp.ok) {
        let message = `高清渲染失败 (${resp.status})`
        try {
          const data = await resp.json()
          if (data?.message) message = data.message
        } catch {
          // 保留状态码提示
        }
        throw new Error(message)
      }
      const blob = await resp.blob()
      const width = resp.headers.get('X-Image-Width') || ''
      const height = resp.headers.get('X-Image-Height') || ''
      const stem = (image.name || 'image').replace(/\.[^.]+$/, '') || 'image'
      const safeCode = String(look.code || 'look').replace(/[\\/:*?"<>|]/g, '_')
      const filename = `${stem}_${safeCode}_HD.png`
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 5000)
      toast.success(width && height ? `高清图已导出：${width}×${height}` : '高清图已导出')
    } catch (e) {
      toast.error(e.message || '高清渲染失败')
    } finally {
      setHdRenderingId((cur) => (cur === look.id ? null : cur))
    }
  }

  // 清空 Look 选择后丢弃旧的渲染结果
  useEffect(() => {
    if (selectedIds.length === 0) {
      seqRef.current += 1
      setResult(null)
      setRendering(false)
      setRenderError('')
      setLastRenderedKey('')
    }
  }, [selectedIds.length])

  // 未选 Look 且为 ARW 时先解码原图（浏览器无法直接显示 ARW）
  useEffect(() => {
    if (!image || !image.isArw || selectedIds.length > 0 || originalResult) return undefined
    let alive = true
    setOriginalLoading(true)
    apiFetch(`/api/render/original?name=${encodeURIComponent(image.name)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: image.file,
    })
      .then((d) => {
        if (alive) setOriginalResult(d)
      })
      .catch((e) => {
        if (alive) setRenderError(e.message || 'ARW 解码失败')
      })
      .finally(() => {
        if (alive) setOriginalLoading(false)
      })
    return () => {
      alive = false
    }
  }, [image, selectedIds.length, originalResult])

  const setOverride = (key, value) => {
    setOverrides((prev) => ({ ...prev, [key]: value }))
  }
  const clearOverride = (key) => {
    setOverrides((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })
  }

  const hasOverrides = Object.keys(overrides).length > 0

  // ---- 灯箱视图 ----
  const views = useMemo(() => {
    if (!image) return []
    const list = [
      {
        src: result?.urls?.before || originalResult?.urls?.before || image.url,
        tag: '原图',
        title: '原图',
        subtitle: result
          ? `${image.name} · ${result.orig_width}×${result.orig_height} · Standard`
          : image.name,
      },
    ]
    if (result) {
      result.items.forEach((it) => {
        list.push({
          src: it.urls.rendered,
          tag: it.look.code,
          title: it.look.name,
          subtitle: `${it.look.look_id} · ${it.look.pack_name}`,
        })
      })
      if (showDiff) {
        result.items.forEach((it) => {
          list.push({
            src: it.urls.diff,
            tag: 'DIFF',
            title: `${it.look.name} · 差异图`,
            subtitle: `${it.look.look_id} · 绝对差 ×4`,
          })
        })
      }
    }
    return list
  }, [image, result, originalResult, showDiff])

  const domainLabel =
    result?.domain === 'arw' ? 'ARW · 相机线性域' : 'JPG/PNG · inverse-ST 近似'

  const tiles = []
  if (image) {
    tiles.push({
      key: 'orig',
      src: result?.urls?.before || image.url,
      tag: '原图',
      tagTone: 'default',
      title: '原图 · Standard',
      subtitle: result
        ? `${result.orig_width}×${result.orig_height} · ${domainLabel}`
        : `${image.name} · ${fmtSize(image.size)}`,
      lightboxIndex: 0,
    })
    if (result) {
      result.items.forEach((it, i) => {
        tiles.push({
          key: `look-${it.look.id}`,
          src: it.urls.rendered,
          tag: it.look.code,
          tagTone: 'accent',
          title: it.look.name,
          subtitle: it.look.pack_name,
          lightboxIndex: 1 + i,
          onHd: () => doHdRender(it.look, it.adjust),
          hdBusy: hdRenderingId === it.look.id,
          hdLocked: hdRenderingId !== null && hdRenderingId !== it.look.id,
        })
      })
    }
  }

  const diffTiles = result
    ? result.items.map((it, i) => ({
        key: `diff-${it.look.id}`,
        src: it.urls.diff,
        tag: it.look.code,
        title: `${it.look.name} · 差异图`,
        subtitle: it.look.pack_name,
        lightboxIndex: 1 + result.items.length + i,
      }))
    : []

  const activeAdjustText = useMemo(() => {
    if (!result?.items?.length) return ''
    const adj = result.items[0].adjust
    return ADJUST_DEFS.map((d) => `${d.label} ${fmtAdjustValue(d.key, adj[d.key])}`).join(' · ')
  }, [result])

  return (
    <DropSurface onFiles={acceptFiles} className="min-h-full rounded-xl">
      <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
        <PageHeader
          title="预览工作台"
          desc="把同一个 Look 套到你的照片上对比效果；最多同时对比 6 个 Look。"
        />

        {looksError ? (
          <Notice tone="bad" className="mb-4">
            加载素材库失败：{looksError}
          </Notice>
        ) : null}
        {!looksLoading && !looksError && looks.length === 0 ? (
          <Notice
            tone="warn"
            className="mb-4"
            action={
              <Link to="/library" className="btn-primary shrink-0 px-3 py-1 text-[12px]">
                去素材库导入
              </Link>
            }
          >
            素材库还没有任何 Look。先到「素材库」导入一个 .bin 包，再回来对比渲染。
          </Notice>
        ) : null}

        {/* 工具栏 */}
        <div className="panel mb-3 space-y-2.5 px-3 py-2.5 sm:mb-4 sm:px-3.5 sm:py-3">
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              accept=".jpg,.jpeg,.png,.arw,image/jpeg,image/png"
              className="hidden"
              onChange={(e) => {
                acceptFiles(e.target.files)
                e.target.value = ''
              }}
            />
            <button type="button" className="btn-primary" onClick={() => fileInputRef.current?.click()}>
              <IconImage className="h-4 w-4" />
              选择照片
            </button>
            <BuiltinPicker
              items={builtins}
              currentId={image?.builtinId || ''}
              loading={defaultLoading}
              onSelect={(item) => selectBuiltin(item)}
            />
            <button
              type="button"
              className="btn"
              onClick={() => selectBuiltin(null)}
              disabled={defaultLoading || Boolean(image?.isDefault)}
              title="切换回默认预览图 iso100.arw"
            >
              {defaultLoading ? <Spinner className="h-3.5 w-3.5" /> : <IconRefresh className="h-3.5 w-3.5" />}
              恢复默认图
            </button>

            {image ? (
              <div className="flex min-w-0 max-w-full items-center gap-2 rounded-lg border border-line2 bg-bg/60 py-1 pr-1 pl-2.5">
                <IconImage className="h-3.5 w-3.5 shrink-0 text-dim" />
                <span className="max-w-[150px] truncate text-[12.5px] text-ink sm:max-w-[220px]" title={image.name}>
                  {image.name}
                </span>
                <span className="shrink-0 text-[11px] text-faint">{fmtSize(image.size)}</span>
                {image.isDefault ? (
                  <Badge tone="accent">默认</Badge>
                ) : image.isBuiltin ? (
                  <Badge tone="accent">内置</Badge>
                ) : null}
                {image.isArw ? <Badge tone="info">ARW</Badge> : null}
                <button
                  type="button"
                  className="rounded p-1 text-faint hover:bg-panel3 hover:text-ink"
                  onClick={clearImage}
                  aria-label="移除照片"
                >
                  <IconX className="h-3.5 w-3.5" />
                </button>
              </div>
            ) : (
              <span className="text-[12px] text-faint">支持 JPG / PNG / ARW，也可直接拖入窗口</span>
            )}

            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {rendering && result ? (
                <span className="mr-1 inline-flex items-center gap-1.5 text-[12px] text-accent">
                  <Spinner className="h-3.5 w-3.5" />
                  渲染中
                </span>
              ) : null}
              <button
                type="button"
                className={cn(
                  'btn',
                  showDiff && 'border-accent/50 bg-accent/12 text-accent hover:bg-accent/18',
                )}
                onClick={() => setShowDiff((v) => !v)}
                disabled={!result}
                title="显示逐通道差异图（默认隐藏）"
              >
                差异图{showDiff ? ' · 开' : ''}
              </button>
              <button
                type="button"
                className={cn(!result || dirty ? 'btn-primary' : 'btn')}
                onClick={doRender}
                disabled={!image || selectedIds.length === 0 || rendering}
                title="按当前图片、Look 与调整参数渲染（选择 Look 或调整参数后不会自动刷新）"
              >
                {rendering ? <Spinner className="h-3.5 w-3.5" /> : <IconRefresh className="h-3.5 w-3.5" />}
                {rendering ? '渲染中…' : '渲染预览'}
              </button>
              <button
                type="button"
                className={cn(
                  'btn',
                  focusMode && 'border-accent/50 bg-accent/12 text-accent hover:bg-accent/18',
                )}
                onClick={() => setFocusMode((v) => !v)}
                title="隐藏 / 显示右侧调整面板"
              >
                {focusMode ? <IconEye className="h-3.5 w-3.5" /> : <IconEyeOff className="h-3.5 w-3.5" />}
                {focusMode ? '显示面板' : '专注模式'}
              </button>
            </div>
          </div>

          <div className="flex items-center gap-2 overflow-x-auto border-t border-line pt-2.5 pb-0.5 sm:flex-wrap sm:overflow-visible sm:pb-0">
            <span className="flex shrink-0 items-center gap-1.5 text-[12px] font-medium text-dim">
              <IconSliders className="h-3.5 w-3.5 text-faint" />
              对比 Look
            </span>
            <span className="shrink-0">
              <LookPicker looks={looks} selectedIds={selectedIds} onChange={setSelectedIds} max={MAX_COMPARE} />
            </span>

            {selectedLooks.map((look, idx) => (
              <span
                key={look.id}
                className="inline-flex max-w-[200px] shrink-0 items-center gap-1.5 rounded-lg border border-accent/25 bg-accent/8 py-1 pr-1 pl-2 sm:max-w-[230px]"
              >
                <span className="font-mono text-[10.5px] text-accent">{idx + 1}</span>
                <span className="font-mono text-[10.5px] font-semibold text-accent2">{look.code}</span>
                <span className="truncate text-[12px] text-ink" title={`${look.name} · ${look.pack_name}`}>
                  {look.name}
                </span>
                <button
                  type="button"
                  className="rounded p-0.5 text-faint hover:bg-accent/15 hover:text-ink"
                  onClick={() => setSelectedIds(selectedIds.filter((id) => id !== look.id))}
                  aria-label={`移除 ${look.name}`}
                >
                  <IconX className="h-3 w-3" />
                </button>
              </span>
            ))}
            {selectedLooks.length === 0 ? (
              <span className="shrink-0 text-[12px] whitespace-nowrap text-faint sm:whitespace-normal">
                {looksLoading ? '正在加载素材库…' : '点「选择 Look」挑一个或多个开始对比'}
              </span>
            ) : null}
          </div>
        </div>

        {/* 主区：对比区 + 调整面板 */}
        <div className="flex flex-col gap-4 xl:flex-row xl:items-start">
          <div className="min-w-0 space-y-4 xl:flex-1">
            {!image ? (
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="panel group flex h-[320px] w-full flex-col items-center justify-center border-dashed border-line2 bg-panel/60 px-4 text-center transition-colors hover:border-accent/45 hover:bg-panel2/60 sm:h-[430px]"
              >
                <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl border border-line2 bg-panel2 text-dim transition-colors group-hover:border-accent/40 group-hover:text-accent sm:h-16 sm:w-16">
                  <IconImage className="h-7 w-7" />
                </div>
                <p className="text-[15px] font-medium text-ink">拖入照片，开始 Look 对比</p>
                <p className="mt-1.5 max-w-md text-[12.5px] leading-relaxed text-dim">
                  JPG / PNG 走 inverse-ST 近似入口；ARW 走项目内置的 rawpy 解码管线，结果更贴近机身。
                </p>
                <span className="btn-primary mt-5">
                  <IconImage className="h-4 w-4" />
                  选择照片
                </span>
                <div className="mt-6 flex flex-wrap items-center justify-center gap-1.5 text-[11px] text-faint">
                  <span className="chip">JPG</span>
                  <span className="chip">PNG</span>
                  <span className="chip">ARW</span>
                  <span className="ml-1">原图 + 各 Look 渲染统一放在同一张卡片中，等高排布</span>
                </div>
              </button>
            ) : selectedIds.length === 0 ? (
              <div className="panel overflow-hidden">
                <div className="relative flex aspect-[4/3] max-h-[560px] items-center justify-center bg-black/50 bg-checker sm:aspect-[16/9]">
                  {image.isArw && !originalResult ? (
                    <div className="flex flex-col items-center gap-2.5 px-6 py-16 text-center text-[12.5px] text-dim">
                      {renderError ? (
                        <>
                          <IconAlert className="h-5 w-5 text-bad" />
                          <span className="text-bad">{renderError}</span>
                        </>
                      ) : (
                        <>
                          <Spinner className="h-5 w-5 text-accent" />
                          <span>{originalLoading ? '正在解码 ARW 原图…（首次可能需要数秒）' : '准备解码 ARW 原图…'}</span>
                        </>
                      )}
                    </div>
                  ) : (
                    <img
                      src={originalResult?.urls?.before || image.url}
                      alt="原图"
                      className="max-h-full max-w-full object-contain"
                    />
                  )}
                  <span className="absolute top-3 left-3 rounded-md border border-line2 bg-black/60 px-2 py-0.5 text-[11px] text-ink backdrop-blur">
                    原图
                  </span>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate text-[13px] font-medium text-ink">{image.name}</span>
                      {image.isDefault ? (
                        <Badge tone="accent">默认图</Badge>
                      ) : image.isBuiltin ? (
                        <Badge tone="accent">内置图</Badge>
                      ) : null}
                    </div>
                    <div className="mt-0.5 text-[11.5px] text-faint">
                      {image.isArw
                        ? `ARW · 相机线性域${originalResult ? ` · ${originalResult.orig_width} × ${originalResult.orig_height}` : ''}`
                        : 'JPG/PNG'}
                      {' · '}
                      {fmtSize(image.size)}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 text-[12.5px] text-accent">
                    <IconSliders className="h-4 w-4" />
                    从上方「选择 Look」挑一个或多个开始对比
                  </div>
                </div>
              </div>
            ) : rendering && !result ? (
              <div className="panel flex h-[400px] flex-col items-center justify-center gap-3">
                <Spinner className="h-7 w-7 text-accent" />
                <div className="text-[13px] text-dim">
                  {image.isArw ? '正在解码 ARW 并渲染 Look…（首次可能需要数秒）' : '正在渲染 Look…'}
                </div>
              </div>
            ) : renderError ? (
              <div className="panel p-5">
                <Notice
                  tone="bad"
                  action={
                    <button
                      type="button"
                      className="btn shrink-0"
                      onClick={doRender}
                    >
                      重试
                    </button>
                  }
                >
                  <div className="font-medium">渲染失败</div>
                  <div className="mt-0.5">{renderError}</div>
                </Notice>
              </div>
            ) : (
              <>
                <div className="panel overflow-hidden">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2.5 sm:gap-3 sm:px-4 sm:py-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-[13.5px] font-medium text-ink">{image.name}</span>
                        {result ? (
                          <>
                            <Badge tone="default">
                              {result.orig_width} × {result.orig_height}
                            </Badge>
                            <Badge tone={result.domain === 'arw' ? 'info' : 'default'}>
                              {domainLabel}
                            </Badge>
                            <Badge tone="accent">{result.items.length} 个 Look</Badge>
                          </>
                        ) : null}
                        {rendering ? (
                          <span className="inline-flex items-center gap-1.5 text-[11.5px] text-accent">
                            <Spinner className="h-3 w-3" />
                            渲染中…
                          </span>
                        ) : null}
                        {dirty && !rendering ? (
                          <Badge tone="warn">有未应用的更改 · 点击「渲染预览」</Badge>
                        ) : null}
                      </div>
                      {result ? (
                        <div className="mt-1 truncate text-[11.5px] text-faint" title={activeAdjustText}>
                          {hasOverrides ? '统一调整（覆盖各 Look 默认值）：' : '参数（各 Look 默认值）：'}
                          {activeAdjustText}
                        </div>
                      ) : null}
                    </div>
                    <span className="hidden text-[11.5px] text-faint sm:inline">点击任意画面进入灯箱，← → 切换</span>
                  </div>

                  <div
                    className={cn(
                      'grid gap-2 p-2 transition-opacity sm:gap-3 sm:p-3',
                      rendering && 'opacity-65',
                    )}
                    style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 320px), 1fr))' }}
                  >
                    {tiles.map((t) => (
                      <Tile key={t.key} tile={t} onOpen={() => setLightbox(t.lightboxIndex)} />
                    ))}
                  </div>
                </div>

                {showDiff && diffTiles.length > 0 ? (
                  <div className="panel anim-pop overflow-hidden">
                    <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2.5 sm:px-4">
                      <div className="min-w-0">
                        <span className="text-[13px] font-medium text-ink">差异图</span>
                        <span className="ml-2 text-[11.5px] text-faint">
                          与原图逐通道绝对差 ×4，越亮差异越大
                        </span>
                      </div>
                      <Badge tone="default">{diffTiles.length} 张</Badge>
                    </div>
                    <div
                      className="grid gap-2 p-2 sm:gap-3 sm:p-3"
                      style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 320px), 1fr))' }}
                    >
                      {diffTiles.map((t) => (
                        <Tile key={t.key} tile={{ ...t, tagTone: 'warn' }} onOpen={() => setLightbox(t.lightboxIndex)} />
                      ))}
                    </div>
                  </div>
                ) : null}
              </>
            )}
          </div>

          {/* 右侧调整面板 */}
          {!focusMode ? (
            <aside className="w-full shrink-0 space-y-4 xl:w-[300px]">
              <div className="panel">
                <div className="flex items-center justify-between border-b border-line px-4 py-3">
                  <span className="text-[13px] font-semibold text-ink">调整参数</span>
                  <button
                    type="button"
                    className="text-[11.5px] text-dim transition-colors hover:text-accent disabled:cursor-not-allowed disabled:opacity-35"
                    onClick={() => setOverrides({})}
                    disabled={!hasOverrides}
                  >
                    恢复默认
                  </button>
                </div>
                <div className="space-y-4 px-4 py-3.5">
                  <p className="text-[11px] leading-relaxed text-faint">
                    灰字「自动」= 跟随各 Look 自带默认值；拖动后以统一参数覆盖全部对比项，点击数值可恢复自动。
                  </p>
                  {ADJUST_DEFS.map((def) => {
                    const manual = overrides[def.key] !== undefined && overrides[def.key] !== null
                    const autoVal =
                      firstLook?.[def.key] !== undefined
                        ? firstLook[def.key]
                        : ADJUST_DEFAULTS[def.key]
                    const value = manual ? overrides[def.key] : autoVal
                    return (
                      <div key={def.key}>
                        <div className="mb-1.5 flex items-center justify-between">
                          <span className="text-[12.5px] text-dim">{def.label}</span>
                          {manual ? (
                            <button
                              type="button"
                              className="rounded px-1.5 py-0.5 font-mono text-[11.5px] font-semibold text-accent transition-colors hover:bg-accent/12"
                              onClick={() => clearOverride(def.key)}
                              title="点击恢复自动（跟随 Look 默认值）"
                            >
                              {fmtAdjustValue(def.key, value)}
                            </button>
                          ) : (
                            <span className="font-mono text-[11.5px] text-faint">
                              自动 {fmtAdjustValue(def.key, value)}
                            </span>
                          )}
                        </div>
                        <Slider
                          value={value}
                          min={def.min}
                          max={def.max}
                          step={def.step}
                          disabled={selectedLooks.length === 0}
                          onChange={(v) => setOverride(def.key, clampNum({ key: def.key, value: v }))}
                        />
                      </div>
                    )
                  })}
                  {hasOverrides ? (
                    <div className="rounded-lg border border-accent/25 bg-accent/6 px-3 py-2 text-[11px] leading-relaxed text-accent/90">
                      当前使用统一覆盖参数，所有对比 Look 共享这些设置。
                    </div>
                  ) : null}
                </div>
              </div>

              <div className="panel">
                <div className="flex items-center justify-between border-b border-line px-4 py-3">
                  <span className="text-[13px] font-semibold text-ink">
                    已选 Look
                    <span className="ml-1.5 font-mono text-[11.5px] text-faint">
                      {selectedIds.length}/{MAX_COMPARE}
                    </span>
                  </span>
                  {selectedIds.length > 0 ? (
                    <button
                      type="button"
                      className="text-[11.5px] text-dim transition-colors hover:text-bad"
                      onClick={() => setSelectedIds([])}
                    >
                      清空
                    </button>
                  ) : null}
                </div>
                {selectedLooks.length === 0 ? (
                  <EmptyState
                    icon={IconSliders}
                    title="尚未选择 Look"
                    desc="从上方「选择 Look」添加，最多 6 个"
                    className="py-8"
                  />
                ) : (
                  <div className="divide-y divide-line/70">
                    {selectedLooks.map((look, idx) => (
                      <div key={look.id} className="flex items-center gap-2.5 px-4 py-2.5">
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-panel3 font-mono text-[10.5px] text-dim">
                          {idx + 1}
                        </span>
                        <span className="w-11 shrink-0 font-mono text-[11px] font-semibold text-accent">
                          {look.code}
                        </span>
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-[12.5px] text-ink">{look.name}</div>
                          <div className="truncate text-[10.5px] text-faint">{look.pack_name}</div>
                        </div>
                        <button
                          type="button"
                          className="rounded p-1 text-faint transition-colors hover:bg-panel3 hover:text-bad"
                          onClick={() => setSelectedIds(selectedIds.filter((id) => id !== look.id))}
                          aria-label={`移除 ${look.name}`}
                        >
                          <IconX className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {looksError ? <Notice tone="bad">{looksError}</Notice> : null}
              {renderError ? (
                <Notice tone="bad">
                  <IconAlert className="mr-1 inline h-3.5 w-3.5" />
                  {renderError}
                </Notice>
              ) : null}
            </aside>
          ) : null}
        </div>
      </div>

      <Lightbox views={views} index={lightbox} onIndex={setLightbox} onClose={() => setLightbox(-1)} />
    </DropSurface>
  )
}

function Tile({ tile, onOpen }) {
  return (
    <div className="group flex flex-col overflow-hidden rounded-lg border border-line bg-bg transition-all hover:border-accent/55 hover:shadow-lg hover:shadow-black/40">
      <button
        type="button"
        onClick={onOpen}
        className="relative flex aspect-[4/3] w-full items-center justify-center bg-black/55 bg-checker text-left"
      >
        <img
          src={tile.src}
          alt={tile.title}
          className="max-h-full max-w-full object-contain"
          draggable={false}
        />
        <span
          className={cn(
            'absolute top-2 left-2 rounded-md border px-1.5 py-0.5 font-mono text-[10.5px] font-semibold backdrop-blur',
            tile.tagTone === 'accent' && 'border-accent/45 bg-accent/20 text-accent2',
            tile.tagTone === 'warn' && 'border-warn/45 bg-warn/15 text-warn',
            (!tile.tagTone || tile.tagTone === 'default') && 'border-white/15 bg-black/55 text-ink',
          )}
        >
          {tile.tag}
        </span>
        <span className="absolute top-2 right-2 rounded-md border border-white/12 bg-black/55 p-1.5 text-ink opacity-0 backdrop-blur transition-opacity group-hover:opacity-100">
          <IconMaximize className="h-3.5 w-3.5" />
        </span>
      </button>
      <div className="flex h-[54px] shrink-0 items-center gap-2 border-t border-line px-3">
        <button
          type="button"
          onClick={onOpen}
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
        >
          <span
            className={cn(
              'shrink-0 rounded-md border px-1.5 py-0.5 font-mono text-[10.5px] font-semibold',
              tile.tagTone === 'accent'
                ? 'border-accent/35 bg-accent/12 text-accent'
                : 'border-line2 bg-panel2 text-dim',
            )}
          >
            {tile.tag}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[12.5px] font-medium text-ink" title={tile.title}>
              {tile.title}
            </span>
            <span className="block truncate text-[10.5px] text-faint" title={tile.subtitle}>
              {tile.subtitle}
            </span>
          </span>
        </button>
        {tile.onHd ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              tile.onHd()
            }}
            disabled={tile.hdBusy || tile.hdLocked}
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-line2 bg-panel2 px-2 py-1 text-[11px] font-medium text-dim transition-colors hover:border-accent/50 hover:bg-accent/12 hover:text-accent disabled:cursor-not-allowed disabled:opacity-55"
            title={
              tile.hdBusy
                ? '正在按原分辨率渲染…'
                : tile.hdLocked
                  ? '正在导出其他 Look，请稍候'
                  : '按当前卡片效果原分辨率导出 PNG（约 20–30 秒）'
            }
          >
            {tile.hdBusy ? <Spinner className="h-3 w-3" /> : <IconDownload className="h-3 w-3" />}
            {tile.hdBusy ? '渲染中' : '高清'}
          </button>
        ) : null}
      </div>
    </div>
  )
}

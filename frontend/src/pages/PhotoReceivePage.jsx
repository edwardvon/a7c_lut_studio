import { useEffect, useMemo, useRef, useState } from 'react'
import {
  photoConnect,
  photoDisconnect,
  photoDownloadJob,
  photoFileUrl,
  photoJobFileUrl,
  photoLibrary,
  photoStartDownload,
  photoThumbUrl,
} from '../api.js'
import { useToast } from '../context/ToastContext.jsx'
import { cn, fmtSize, loadJson, saveJson } from '../utils.js'
import {
  Badge,
  EmptyState,
  Notice,
  PageHeader,
  ProgressBar,
  SearchInput,
  Spinner,
} from '../components/ui.jsx'
import {
  IconAlert,
  IconCheck,
  IconDownload,
  IconImage,
  IconInfo,
  IconRefresh,
} from '../components/Icons.jsx'

const LS_CONN = 'lutstudio.photos.conn'
const DEFAULT_CONN = { host: '192.168.122.1', port: 64321 }

const FORMATS = [
  { key: 'jpg', label: 'JPG', title: '仅下载 JPEG（默认）' },
  { key: 'raw', label: 'RAW', title: '下载 ARW（需相机侧 DLNA RAW 补丁）' },
  { key: 'both', label: 'JPG + RAW', title: '每张照片同时下载 JPG 与 ARW' },
]

function dateKeyOf(photo) {
  return photo.date || '__unknown__'
}

function dateLabelOf(key) {
  return key === '__unknown__' || !key ? '未知日期' : key
}

export default function PhotoReceivePage() {
  const toast = useToast()
  const saved = useMemo(() => ({ ...DEFAULT_CONN, ...loadJson(LS_CONN, {}) }), [])
  const [library, setLibrary] = useState(null)
  const [checking, setChecking] = useState(true)
  const [connecting, setConnecting] = useState(false)
  const [error, setError] = useState('')
  const [host, setHost] = useState(String(saved.host || DEFAULT_CONN.host))
  const [port, setPort] = useState(String(saved.port || DEFAULT_CONN.port))
  const [dateFilter, setDateFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [format, setFormat] = useState('jpg')
  const [selected, setSelected] = useState(() => new Set())
  const [starting, setStarting] = useState(false)
  const [job, setJob] = useState(null)
  const [singleBusy, setSingleBusy] = useState('')
  const pollRef = useRef(null)
  const autoDownloadRef = useRef('')

  const stopPolling = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const res = await photoLibrary()
        if (!alive) return
        if (res.connected) setLibrary(res)
      } catch {
        /* 初始检查失败不打扰，留待用户手动连接 */
      } finally {
        if (alive) setChecking(false)
      }
    })()
    return () => {
      alive = false
      stopPolling()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const allPhotos = library?.photos || []
  const rawAvailable = library
    ? (library.raw_supported === undefined
        ? allPhotos.some((p) => p.has_raw)
        : Boolean(library.raw_supported))
    : false
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return allPhotos.filter((photo) => {
      if (dateFilter !== 'all' && dateKeyOf(photo) !== dateFilter) return false
      if (!q) return true
      const hay = `${photo.name} ${photo.title || ''} ${photo.date || ''} ${photo.datetime || ''}`.toLowerCase()
      return hay.includes(q)
    })
  }, [allPhotos, dateFilter, query])

  const busy = starting || job?.status === 'running'
  const selectedIds = useMemo(
    () => allPhotos.filter((p) => selected.has(p.id)).map((p) => p.id),
    [allPhotos, selected],
  )
  const allFilteredSelected = filtered.length > 0 && filtered.every((p) => selected.has(p.id))

  const connect = async (opts = {}) => {
    const useHost = String(opts.host ?? host).trim() || DEFAULT_CONN.host
    const usePort = Number(opts.port ?? port) || DEFAULT_CONN.port
    setConnecting(true)
    setError('')
    try {
      const res = await photoConnect({ host: useHost, port: usePort })
      setLibrary(res)
      setHost(String(res.host || useHost))
      setPort(String(res.port || usePort))
      saveJson(LS_CONN, { host: res.host || useHost, port: res.port || usePort })
      setDateFilter('all')
      setQuery('')
      setSelected(new Set())
      setFormat('jpg')
      setJob(null)
      stopPolling()
      toast.success(`已连接相机，发现 ${res.total} 张照片${res.raw_supported ? '（RAW 可用）' : '（仅 JPG）'}`)
    } catch (e) {
      setError(e.message || '连接相机失败')
    } finally {
      setConnecting(false)
    }
  }

  const handleConnectSubmit = (e) => {
    e.preventDefault()
    if (connecting) return
    connect()
  }

  const refreshLibrary = async () => {
    if (!library || connecting || busy) return
    setConnecting(true)
    setError('')
    try {
      const res = await photoConnect({ host: library.host, port: library.port })
      setLibrary(res)
      setSelected(new Set())
      if (!res.raw_supported) setFormat('jpg')
      setDateFilter((prev) => (prev === 'all' || (res.dates || []).some((d) => (d.date || '__unknown__') === prev) ? prev : 'all'))
      toast.success(`图库已刷新，共 ${res.total} 张照片${res.raw_supported ? '' : '（RAW 不可用）'}`)
    } catch (e) {
      setError(e.message || '刷新图库失败')
    } finally {
      setConnecting(false)
    }
  }

  const disconnect = async () => {
    if (busy) return
    stopPolling()
    try {
      await photoDisconnect()
    } catch {
      /* 即使后端断开失败也回到连接页 */
    }
    setLibrary(null)
    setSelected(new Set())
    setJob(null)
    setDateFilter('all')
    setQuery('')
    setError('')
    autoDownloadRef.current = ''
  }

  const changeDateFilter = (value) => {
    setDateFilter(value)
    setSelected(new Set())
  }

  const changeQuery = (value) => {
    setQuery(value)
    setSelected(new Set())
  }

  const toggleSelect = (id) => {
    if (busy) return
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleSelectAllFiltered = () => {
    if (busy) return
    setSelected((prev) => {
      const next = new Set(prev)
      if (allFilteredSelected) {
        for (const p of filtered) next.delete(p.id)
      } else {
        for (const p of filtered) next.add(p.id)
      }
      return next
    })
  }

  const triggerLinkDownload = (url, filename) => {
    const a = document.createElement('a')
    a.href = url
    if (filename) a.download = filename
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    a.remove()
  }

  const startPolling = (jobId) => {
    stopPolling()
    const tick = async () => {
      try {
        const res = await photoDownloadJob(jobId)
        const next = res.job
        setJob(next)
        if (next.status === 'running') return
        stopPolling()
        if (next.status === 'done') {
          if (next.failed_files > 0) {
            toast.warn(`打包完成：成功 ${next.completed_files} 个，失败 ${next.failed_files} 个`)
          } else {
            toast.success(`已打包 ${next.completed_files} 个文件`)
          }
          if (autoDownloadRef.current !== next.id && next.download_url) {
            autoDownloadRef.current = next.id
            triggerLinkDownload(photoJobFileUrl(next.id), next.filename)
          }
        } else if (next.status === 'error') {
          toast.error(next.error || '批量下载失败')
        }
      } catch (e) {
        stopPolling()
        toast.error(e.message || '查询下载进度失败')
      }
    }
    tick()
    pollRef.current = window.setInterval(tick, 600)
  }

  const startBatch = async () => {
    if (!selectedIds.length || busy) return
    if (format !== 'jpg' && !rawAvailable) {
      toast.warn(library?.raw_message || '当前相机未检测到可用的 RAW 下载，仅支持 JPG')
      setFormat('jpg')
      return
    }
    setStarting(true)
    setError('')
    autoDownloadRef.current = ''
    try {
      const res = await photoStartDownload(selectedIds, format)
      const next = res.job
      setJob(next)
      toast.info(`开始下载 ${next.total_files} 个文件…`)
      if (next.status === 'running') {
        startPolling(next.id)
      } else if (next.status === 'done') {
        if (next.failed_files > 0) {
          toast.warn(`打包完成：成功 ${next.completed_files} 个，失败 ${next.failed_files} 个`)
        } else {
          toast.success(`已打包 ${next.completed_files} 个文件`)
        }
        if (next.download_url) {
          autoDownloadRef.current = next.id
          triggerLinkDownload(photoJobFileUrl(next.id), next.filename)
        }
      } else if (next.status === 'error') {
        toast.error(next.error || '批量下载失败')
      }
    } catch (e) {
      toast.error(e.message || '启动下载失败')
    } finally {
      setStarting(false)
    }
  }

  const downloadSingle = async (photo, fmt) => {
    if (singleBusy || busy) return
    if (fmt === 'raw' && !rawAvailable) {
      toast.warn(library?.raw_message || '当前相机未检测到可用的 RAW 下载')
      return
    }
    const key = `${photo.id}:${fmt}`
    setSingleBusy(key)
    try {
      const resp = await fetch(photoFileUrl(photo.id, fmt), { cache: 'no-store' })
      const ctype = resp.headers.get('content-type') || ''
      if (!resp.ok) {
        let msg = `下载失败 (${resp.status})`
        if (ctype.includes('application/json')) {
          try {
            const data = await resp.json()
            if (data?.message) msg = data.message
          } catch {
            /* 使用默认错误 */
          }
        }
        throw new Error(msg)
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const filename = `${photo.name || 'photo'}.${fmt === 'raw' ? 'ARW' : 'JPG'}`
      triggerLinkDownload(url, filename)
      window.setTimeout(() => URL.revokeObjectURL(url), 6000)
      toast.success(`已下载 ${filename}`)
    } catch (e) {
      toast.error(e.message || '下载照片失败')
    } finally {
      setSingleBusy('')
    }
  }

  if (checking) {
    return (
      <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
        <PageHeader title="照片接收" desc="连接相机「发送到智能手机」Wi-Fi 热点，浏览 DLNA 图库并下载照片。" />
        <div className="panel flex items-center justify-center gap-2 px-4 py-16 text-[12.5px] text-dim">
          <Spinner className="h-4 w-4 text-accent" />
          正在检查相机图库会话…
        </div>
      </div>
    )
  }

  // ---------------- 未连接 ----------------
  if (!library?.connected) {
    return (
      <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
        <PageHeader
          title="照片接收"
          desc="通过相机「发送到智能手机」模式的 DLNA 图库，按日期筛选并批量下载 JPG / RAW 照片。"
        />
        <div className="mx-auto mt-4 grid max-w-[1040px] gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
          <div className="panel p-4 sm:p-6">
            <div className="mb-5 flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-accent/30 bg-accent/10 text-accent">
                <IconDownload className="h-5 w-5" />
              </div>
              <div>
                <div className="text-[15px] font-semibold text-ink">连接相机图库</div>
                <div className="mt-0.5 text-[12px] text-dim">连接相机的 Send to Smartphone DLNA 服务（默认 192.168.122.1:64321）</div>
              </div>
            </div>
            {error ? <Notice tone="bad" className="mb-4">{error}</Notice> : null}
            <form onSubmit={handleConnectSubmit} className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_130px]">
                <label className="block">
                  <span className="mb-1.5 block text-[11.5px] font-medium text-dim">相机地址</span>
                  <input
                    className="field font-mono"
                    value={host}
                    onChange={(e) => setHost(e.target.value)}
                    placeholder="192.168.122.1"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={connecting}
                  />
                </label>
                <label className="block">
                  <span className="mb-1.5 block text-[11.5px] font-medium text-dim">端口</span>
                  <input
                    className="field font-mono"
                    value={port}
                    onChange={(e) => setPort(e.target.value)}
                    placeholder="64321"
                    inputMode="numeric"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={connecting}
                  />
                </label>
              </div>
              <button type="submit" className="btn-primary w-full py-2" disabled={connecting}>
                {connecting ? <Spinner className="h-4 w-4" /> : <IconDownload className="h-4 w-4" />}
                {connecting ? '正在扫描相机图库…' : '连接相机'}
              </button>
              <div className="flex items-start gap-2 rounded-lg border border-line bg-bg/40 px-3 py-2 text-[11.5px] leading-relaxed text-faint">
                <IconInfo className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  相机固定热点地址通常为 192.168.122.1；连接相机热点时电脑会暂时无法访问互联网。图库较大时首次扫描需要几秒。
                </span>
              </div>
            </form>
          </div>

          <div className="panel p-4 sm:p-5">
            <div className="text-[13px] font-semibold text-ink">使用步骤</div>
            <ol className="mt-3 space-y-3 text-[12px] leading-relaxed text-dim">
              <li className="flex gap-2.5">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line2 bg-panel2 text-[10.5px] font-semibold text-accent">1</span>
                <span>相机菜单进入「发送到智能手机 / Send to Smartphone」模式，相机会开启 Wi-Fi 热点。</span>
              </li>
              <li className="flex gap-2.5">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line2 bg-panel2 text-[10.5px] font-semibold text-accent">2</span>
                <span>在电脑 Wi-Fi 中连接相机热点（SSID 与密码显示在相机屏幕）。</span>
              </li>
              <li className="flex gap-2.5">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line2 bg-panel2 text-[10.5px] font-semibold text-accent">3</span>
                <span>回到本页点击「连接相机」，扫描完成后可按日期筛选、批量下载。</span>
              </li>
              <li className="flex gap-2.5">
                <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line2 bg-panel2 text-[10.5px] font-semibold text-accent">4</span>
                <span>同一张照片默认只展示 JPG；如需原生 RAW，选择 RAW 或 JPG + RAW。</span>
              </li>
            </ol>
            <Notice tone="warn" className="mt-4">
              RAW（.ARW）下载依赖相机侧 DLNA RAW 补丁；未打补丁的相机只能下载 JPG，RAW 请求会失败。
            </Notice>
          </div>
        </div>
      </div>
    )
  }

  // ---------------- 已连接 ----------------
  const camera = library.camera || {}
  const cameraLabel = camera.friendly_name || camera.model_name || 'Sony 相机'
  const dates = library.dates || []
  const processed = job
    ? job.processed_files ?? ((job.completed_files || 0) + (job.failed_files || 0))
    : 0
  const jobProgress = (() => {
    if (!job) return 0
    if (job.status === 'done') return 100
    if (!job.total_files) return 0
    const base = processed / job.total_files
    const partial = job.status === 'running' && job.current ? 0.5 / job.total_files : 0
    return Math.max(0, Math.min(99, (base + partial) * 100))
  })()

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
      <PageHeader
        title="照片接收"
        desc={`${cameraLabel} · ${library.host}:${library.port} · 共 ${library.total} 张照片`}
      >
        <button type="button" className="btn" onClick={refreshLibrary} disabled={connecting || busy}>
          <IconRefresh className={cn('h-3.5 w-3.5', connecting && 'animate-spin')} />
          {connecting ? '正在刷新…' : '刷新图库'}
        </button>
        <button type="button" className="btn" onClick={disconnect} disabled={connecting || busy}>
          断开连接
        </button>
      </PageHeader>

      {error ? (
        <Notice
          tone="bad"
          className="mb-3"
          action={
            <button type="button" className="btn shrink-0 px-2.5 py-1 text-[12px]" onClick={refreshLibrary}>
              重试
            </button>
          }
        >
          {error}
        </Notice>
      ) : null}

      {!rawAvailable ? (
        <Notice tone="warn" className="mb-3">
          {library.raw_message || '相机枚举中未发现 RAW 链接，且 RAW 地址测试失败；RAW 下载已禁用，仅支持 JPG。请确认相机侧已启用 DLNA RAW 支持。'}
        </Notice>
      ) : null}

      {/* 工具条 */}
      <div className="panel mb-3 p-3 sm:p-4">
        <div className="flex flex-wrap items-end gap-2.5">
          <label className="block">
            <span className="mb-1 block text-[11px] font-medium text-faint">按日期筛选</span>
            <select
              className="field w-auto min-w-[164px] py-1.5"
              value={dateFilter}
              onChange={(e) => changeDateFilter(e.target.value)}
              disabled={busy}
            >
              <option value="all">全部日期（{library.total}）</option>
              {dates.map((d) => {
                const key = d.date || '__unknown__'
                return (
                  <option key={key} value={key}>
                    {dateLabelOf(key)}（{d.count}）
                  </option>
                )
              })}
            </select>
          </label>

          <label className="block min-w-[160px] flex-1 sm:max-w-[230px]">
            <span className="mb-1 block text-[11px] font-medium text-faint">搜索</span>
            <SearchInput value={query} onChange={changeQuery} placeholder="文件名 / 日期…" />
          </label>

          <div className="block">
            <span className="mb-1 block text-[11px] font-medium text-faint">下载格式</span>
            <div className="inline-flex rounded-lg border border-line bg-bg/60 p-0.5">
              {FORMATS.map((f) => {
                const needsRaw = f.key !== 'jpg'
                const formatDisabled = busy || (needsRaw && !rawAvailable)
                return (
                  <button
                    key={f.key}
                    type="button"
                    title={needsRaw && !rawAvailable ? '当前相机未检测到可用的 RAW 下载，RAW 已禁用' : f.title}
                    disabled={formatDisabled}
                    onClick={() => setFormat(f.key)}
                    className={cn(
                      'rounded-md px-2.5 py-1 text-[12px] font-medium transition-colors',
                      format === f.key
                        ? 'bg-accent/15 text-accent'
                        : 'text-dim hover:text-ink',
                      formatDisabled && 'cursor-not-allowed opacity-40 hover:text-dim',
                    )}
                  >
                    {f.label}
                  </button>
                )
              })}
            </div>
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={toggleSelectAllFiltered} disabled={busy || !filtered.length}>
              {allFilteredSelected ? '取消全选当前' : `全选当前（${filtered.length}）`}
            </button>
            {selected.size > 0 ? (
              <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={() => setSelected(new Set())} disabled={busy}>
                清空选择
              </button>
            ) : null}
            <button
              type="button"
              className="btn-primary px-3 py-1.5 text-[12px]"
              onClick={startBatch}
              disabled={busy || selectedIds.length === 0 || (format !== 'jpg' && !rawAvailable)}
              title={
                format !== 'jpg' && !rawAvailable
                  ? '当前相机未检测到可用的 RAW 下载'
                  : format === 'both'
                    ? '每张照片同时下载 JPG 与 RAW'
                    : undefined
              }
            >
              {starting || job?.status === 'running' ? <Spinner className="h-3.5 w-3.5" /> : <IconDownload className="h-3.5 w-3.5" />}
              {busy ? '下载中…' : `下载选中（${selectedIds.length}）`}
            </button>
          </div>
        </div>
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-faint">
          <span>
            当前筛选 {filtered.length} 张 · 已选 {selected.size} 张 · 同一张照片默认只显示 JPG（JPG / RAW 合并为一张卡片）
          </span>
          {rawAvailable ? (
            <span className="flex items-center gap-1 text-good/90">
              <IconCheck className="h-3.5 w-3.5" />
              RAW 可用{library.raw_source === 'enumerated' ? '（枚举链接）' : library.raw_source === 'probed' ? '（探测通过）' : ''}
            </span>
          ) : (
            <span className="flex items-center gap-1 text-warn/90">
              <IconAlert className="h-3.5 w-3.5" />
              RAW 已禁用，仅支持 JPG
            </span>
          )}
        </div>
      </div>

      {/* 批量下载进度 */}
      {job ? (
        <div className="panel mb-3 p-3 sm:p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-[13px] font-semibold text-ink">
              {job.status === 'running' ? (
                <Spinner className="h-4 w-4 text-accent" />
              ) : job.status === 'done' ? (
                <IconCheck className="h-4 w-4 text-good" />
              ) : (
                <IconAlert className="h-4 w-4 text-bad" />
              )}
              {job.status === 'running' ? '正在下载并打包…' : job.status === 'done' ? '下载包已生成' : '批量下载失败'}
              <Badge tone={job.status === 'done' ? 'good' : job.status === 'error' ? 'bad' : 'accent'}>
                {job.completed_files}/{job.total_files} 文件
              </Badge>
              {job.failed_files > 0 ? <Badge tone="warn">失败 {job.failed_files}</Badge> : null}
            </div>
            <div className="flex items-center gap-1.5">
              {job.status === 'done' ? (
                <a
                  className="btn-primary px-3 py-1.5 text-[12px]"
                  href={photoJobFileUrl(job.id)}
                  download={job.filename || ''}
                >
                  <IconDownload className="h-3.5 w-3.5" />
                  保存 ZIP
                </a>
              ) : null}
              {job.status !== 'running' ? (
                <button type="button" className="btn px-2.5 py-1.5 text-[12px]" onClick={() => setJob(null)}>
                  关闭
                </button>
              ) : null}
            </div>
          </div>
          {job.status === 'running' ? (
            <>
              <ProgressBar value={jobProgress} />
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-faint">
                <span className="min-w-0 truncate">当前：{job.current || '准备中…'}</span>
                <span>
                  已下载 {fmtSize(job.downloaded_bytes)}
                  {job.total_bytes ? ` / ${fmtSize(job.total_bytes)}` : ''}
                </span>
              </div>
            </>
          ) : null}
          {job.status === 'done' ? (
            <div className="text-[12px] leading-relaxed text-dim">
              已打包 {job.completed_files} 个文件
              {job.failed_files ? `，${job.failed_files} 个失败` : ''} · {job.filename}
              {job.failed_files ? '（部分失败，详见下方）' : ' · 已尝试自动下载，如浏览器未弹出请点「保存 ZIP」'}
            </div>
          ) : null}
          {job.status === 'error' ? (
            <Notice tone="bad" className="mt-2">{job.error || '全部文件下载失败'}</Notice>
          ) : null}
          {job.errors?.length ? (
            <div className="mt-2 rounded-lg border border-line bg-bg/40 px-3 py-2 text-[11.5px] text-dim">
              <div className="mb-1 font-medium text-warn">失败明细（{job.errors.length}）</div>
              <ul className="space-y-0.5">
                {job.errors.slice(0, 6).map((err, idx) => (
                  <li key={`${err.name}-${err.format}-${idx}`} className="truncate" title={`${err.name} · ${err.format}：${err.error}`}>
                    {err.name} · {String(err.format || '').toUpperCase()}：{err.error}
                  </li>
                ))}
                {job.errors.length > 6 ? (
                  <li className="text-faint">…还有 {job.errors.length - 6} 项</li>
                ) : null}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}

      {/* 图库 */}
      {filtered.length === 0 ? (
        <div className="panel">
          <EmptyState
            icon={IconImage}
            title={allPhotos.length === 0 ? '相机图库里没有照片' : '当前筛选没有匹配的照片'}
            desc={allPhotos.length === 0 ? '请确认相机 SD 卡中有照片，且处于「发送到智能手机」模式。' : '换一个日期或清空搜索关键词再试。'}
            action={
              allPhotos.length > 0 ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    changeDateFilter('all')
                    changeQuery('')
                  }}
                >
                  清除筛选
                </button>
              ) : null
            }
          />
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 sm:gap-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
          {filtered.map((photo) => (
            <PhotoCard
              key={photo.id}
              photo={photo}
              selected={selected.has(photo.id)}
              onToggle={toggleSelect}
              onDownload={downloadSingle}
              busyKey={singleBusy}
              locked={busy}
              rawAvailable={rawAvailable}
            />
          ))}
        </div>
      )}
    </div>
  )
}

function PhotoCard({ photo, selected, onToggle, onDownload, busyKey, locked, rawAvailable }) {
  const [thumbFailed, setThumbFailed] = useState(false)
  useEffect(() => {
    setThumbFailed(false)
  }, [photo.id])

  const dateLabel = photo.date || '未知日期'
  const timeLabel = photo.time ? photo.time.slice(0, 5) : ''
  const size = photo.size || photo.raw_size
  const singleBusy = Boolean(busyKey)
  const buttonsDisabled = locked || singleBusy
  const rawActionable = rawAvailable && photo.has_raw
  const rawDisabled = buttonsDisabled || !rawActionable
  const rawTitle = !rawAvailable
    ? '当前相机未检测到可用的 RAW 下载，RAW 已禁用'
    : !photo.has_raw
      ? '该照片没有可用的 RAW 链接'
      : '下载 RAW（需相机侧 DLNA RAW 补丁）'

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onToggle(photo.id)}
      onKeyDown={(e) => {
        if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault()
          onToggle(photo.id)
        }
      }}
      className={cn(
        'group panel overflow-hidden text-left transition-all',
        selected ? 'border-accent/70 ring-1 ring-accent/35' : 'hover:border-line2',
        locked && 'cursor-default opacity-80',
      )}
    >
      <div className="relative aspect-[3/2] overflow-hidden bg-bg">
        {!thumbFailed ? (
          <img
            src={photoThumbUrl(photo.id)}
            alt={photo.name}
            loading="lazy"
            draggable={false}
            className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.02]"
            onError={() => setThumbFailed(true)}
          />
        ) : (
          <div className="flex h-full w-full flex-col items-center justify-center gap-1 text-faint">
            <IconImage className="h-6 w-6" />
            <span className="text-[11px]">无缩略图</span>
          </div>
        )}
        <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-black/25" />

        <label
          className="absolute top-2 left-2 flex h-6 w-6 cursor-pointer items-center justify-center rounded-md border border-white/25 bg-black/45 backdrop-blur"
          onClick={(e) => e.stopPropagation()}
        >
          <input
            type="checkbox"
            className="h-3.5 w-3.5 accent-[#f0a35e]"
            checked={selected}
            disabled={locked}
            onChange={() => onToggle(photo.id)}
            aria-label={`选择 ${photo.name}`}
          />
        </label>

        <div className="absolute top-2 right-2 flex flex-wrap justify-end gap-1">
          {photo.has_jpg ? (
            <Badge className="border-white/15 bg-black/50 text-white/90">JPG</Badge>
          ) : null}
          {rawAvailable && photo.has_raw ? (
            <Badge tone="warn" className="border-warn/40 bg-black/55 text-warn">RAW</Badge>
          ) : null}
        </div>

        <div className="pointer-events-none absolute right-2 bottom-2 left-2">
          <div className="truncate font-mono text-[12px] font-medium text-white">{photo.name}</div>
          <div className="mt-0.5 truncate text-[10.5px] text-white/70">
            {dateLabel}
            {timeLabel ? ` ${timeLabel}` : ''}
          </div>
        </div>
      </div>

      <div className="flex items-center justify-between gap-1 px-2.5 py-2">
        <div className="min-w-0 truncate text-[10.5px] text-faint">
          {photo.width && photo.height ? `${photo.width}×${photo.height}` : '尺寸未知'}
          {size ? ` · ${fmtSize(size)}` : ''}
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          {photo.has_jpg ? (
            <button
              type="button"
              className="btn-ghost px-1.5 py-1 text-[11px]"
              title="下载 JPG"
              disabled={buttonsDisabled}
              onClick={(e) => {
                e.stopPropagation()
                onDownload(photo, 'jpg')
              }}
            >
              {busyKey === `${photo.id}:jpg` ? (
                <Spinner className="h-3 w-3" />
              ) : (
                <IconDownload className="h-3 w-3" />
              )}
              JPG
            </button>
          ) : null}
          <button
            type="button"
            className={cn('btn-ghost px-1.5 py-1 text-[11px]', !rawActionable && 'opacity-40')}
            title={rawTitle}
            disabled={rawDisabled}
            onClick={(e) => {
              e.stopPropagation()
              if (rawActionable) onDownload(photo, 'raw')
            }}
          >
            {busyKey === `${photo.id}:raw` ? (
              <Spinner className="h-3 w-3" />
            ) : (
              <IconDownload className="h-3 w-3" />
            )}
            RAW
          </button>
        </div>
      </div>
    </div>
  )
}

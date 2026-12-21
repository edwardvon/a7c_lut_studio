import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { apiFetch } from '../api.js'
import { useBuildCart } from '../context/BuildCartContext.jsx'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import { fmtAdjustSummary, fmtSize, cn } from '../utils.js'
import {
  Badge,
  DropSurface,
  EmptyState,
  Notice,
  PageHeader,
  ProgressBar,
  SearchInput,
  Spinner,
} from '../components/ui.jsx'
import {
  IconCheck,
  IconDownload,
  IconEye,
  IconLayers,
  IconLibrary,
  IconPlus,
  IconTrash,
  IconUpload,
} from '../components/Icons.jsx'

export default function LibraryPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const cart = useBuildCart()

  const [packs, setPacks] = useState([])
  const [loadingPacks, setLoadingPacks] = useState(true)
  const [packsError, setPacksError] = useState('')
  const [selectedId, setSelectedId] = useState(null)
  const [detail, setDetail] = useState(null)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [packQuery, setPackQuery] = useState('')
  const [lookQuery, setLookQuery] = useState('')
  const [importing, setImporting] = useState(null)
  const [deleting, setDeleting] = useState(false)

  const inputRef = useRef(null)
  const selectedRef = useRef(selectedId)
  selectedRef.current = selectedId

  const loadPacks = async (preferId) => {
    setLoadingPacks(true)
    try {
      const d = await apiFetch('/api/library/packs')
      const list = d.packs || []
      setPacks(list)
      setPacksError('')
      const cur = preferId ?? selectedRef.current
      if (cur && list.some((p) => p.id === cur)) {
        if (preferId) setSelectedId(preferId)
      } else {
        setSelectedId(list[0]?.id ?? null)
      }
      return list
    } catch (e) {
      setPacksError(e.message || '加载素材库失败')
      return []
    } finally {
      setLoadingPacks(false)
    }
  }

  useEffect(() => {
    loadPacks()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!selectedId) {
      setDetail(null)
      setDetailError('')
      return undefined
    }
    let alive = true
    setLoadingDetail(true)
    setDetailError('')
    setLookQuery('')
    apiFetch(`/api/library/packs/${selectedId}`)
      .then((d) => {
        if (!alive) return
        setDetail(d.pack)
      })
      .catch((e) => {
        if (!alive) return
        setDetail(null)
        setDetailError(e.message || '加载包详情失败')
      })
      .finally(() => {
        if (alive) setLoadingDetail(false)
      })
    return () => {
      alive = false
    }
  }, [selectedId])

  const filteredPacks = useMemo(() => {
    const q = packQuery.trim().toLowerCase()
    if (!q) return packs
    const sourceLabel = (s) => (s === 'built' ? '组包' : s === 'studio' ? '工坊训练' : '导入')
    return packs.filter((p) =>
      [p.name, p.filename, p.digest, sourceLabel(p.source), p.meta?.look_id, p.meta?.display_name].some((v) =>
        String(v || '').toLowerCase().includes(q),
      ),
    )
  }, [packs, packQuery])

  const visibleLooks = useMemo(() => {
    const rows = detail?.looks || []
    const q = lookQuery.trim().toLowerCase()
    if (!q) return rows
    return rows.filter((l) =>
      [l.name, l.look_id, l.code, l.slot].some((v) => String(v ?? '').toLowerCase().includes(q)),
    )
  }, [detail, lookQuery])

  const importFiles = async (files) => {
    const bins = (files || []).filter((f) => /\.bin$/i.test(f.name))
    if (!bins.length) {
      toast.error('请选择 .bin 包文件')
      return
    }
    const results = []
    for (let i = 0; i < bins.length; i += 1) {
      const file = bins[i]
      setImporting({ total: bins.length, done: i, name: file.name })
      if (file.size > 65536) {
        results.push({ file: file.name, ok: false, msg: '文件超过 64 KB 上限' })
        continue
      }
      try {
        const d = await apiFetch(`/api/library/import/${encodeURIComponent(file.name)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: file,
        })
        results.push({ file: file.name, ok: true, duplicate: d.duplicate, pack: d.pack })
      } catch (e) {
        results.push({ file: file.name, ok: false, msg: e.message || '导入失败' })
      }
    }
    setImporting(null)

    const okRes = results.filter((r) => r.ok)
    const failRes = results.filter((r) => !r.ok)
    if (okRes.length) {
      const dup = okRes.filter((r) => r.duplicate).length
      const fresh = okRes.length - dup
      toast.success(
        `导入完成：新增 ${fresh} 个${dup ? `，重复跳过 ${dup} 个` : ''}${failRes.length ? `，失败 ${failRes.length} 个` : ''}`,
      )
      failRes.slice(0, 3).forEach((r) => toast.error(`${r.file}：${r.msg}`))
      const newPacks = await loadPacks()
      const target = okRes[okRes.length - 1].pack
      if (target && newPacks.some((p) => p.id === target.id)) setSelectedId(target.id)
    } else {
      results.forEach((r) => toast.error(`${r.file}：${r.msg || '导入失败'}`))
    }
  }

  const deletePack = async (pack) => {
    const inCart = pack.looks?.filter((l) => cart.has(l.id)).length || 0
    const ok = await confirm({
      title: `删除素材库包「${pack.name}」？`,
      message: `包内 ${pack.look_count} 个 Look 会一并移除，此操作不可恢复。`,
      details: inCart ? `组包清单中仍有 ${inCart} 个来自该包的 Look，稍后生成时可能失败，请手动移除。` : null,
      confirmText: '删除包',
      danger: true,
    })
    if (!ok) return
    setDeleting(true)
    try {
      await apiFetch(`/api/library/packs/${pack.id}`, { method: 'DELETE' })
      toast.success(`已删除 ${pack.name}`)
      const rest = packs.filter((p) => p.id !== pack.id)
      setPacks(rest)
      if (selectedId === pack.id) {
        setDetail(null)
        setSelectedId(rest[0]?.id ?? null)
      }
    } catch (e) {
      toast.error(e.message || '删除失败')
    } finally {
      setDeleting(false)
    }
  }

  const previewLook = (look) => {
    navigate(`/preview?looks=${look.id}`)
  }

  const addLook = (look) => {
    const res = cart.add({ ...look, pack_name: detail.name, pack_version: detail.version })
    if (res === 'added') toast.success(`已加入组包：${look.name}`)
    else if (res === 'exists') toast.info('该 Look 已在组包清单中')
    else toast.warn('组包清单已满（18 个）')
  }

  const addAll = () => {
    if (!detail) return
    const looks = (detail.looks || []).map((l) => ({
      ...l,
      pack_name: detail.name,
      pack_version: detail.version,
    }))
    const res = cart.addMany(looks)
    if (res.added) {
      let msg = `已加入 ${res.added} 个 Look`
      if (res.skipped) msg += `，${res.skipped} 个已存在`
      if (res.full) msg += `，${res.full} 个因清单已满跳过`
      toast.success(msg)
    } else if (res.skipped) {
      toast.info('该包的全部 Look 已在组包清单中')
    } else if (res.full) {
      toast.warn('组包清单已满（18 个）')
    }
  }

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
      <PageHeader
        title="素材库"
        desc="本地 SQLite LUT 包库：导入 ZVLOOK01 v1/v2 包，查看每个 Look 的默认参数，或加入组包清单。"
      >
        <button type="button" className="btn-primary" onClick={() => inputRef.current?.click()}>
          <IconUpload className="h-4 w-4" />
          导入 .bin 包
        </button>
        <input
          ref={inputRef}
          type="file"
          accept=".bin"
          multiple
          className="hidden"
          onChange={(e) => {
            importFiles(Array.from(e.target.files || []))
            e.target.value = ''
          }}
        />
      </PageHeader>

      {packsError ? (
        <Notice
          tone="bad"
          className="mb-4"
          action={
            <button type="button" className="btn shrink-0 px-2.5 py-1 text-[12px]" onClick={() => loadPacks()}>
              重试
            </button>
          }
        >
          加载素材库失败：{packsError}
        </Notice>
      ) : null}

      <div className="flex flex-col gap-4 xl:flex-row xl:items-start">
        {/* 左：包列表 */}
        <section className="panel flex w-full shrink-0 flex-col overflow-hidden xl:w-[330px]">
          <div className="space-y-2.5 border-b border-line p-3">
            <SearchInput value={packQuery} onChange={setPackQuery} placeholder="搜索包名 / 摘要 / 来源" />
            <DropSurface onFiles={importFiles} disabled={Boolean(importing)}>
              <button
                type="button"
                onClick={() => inputRef.current?.click()}
                disabled={Boolean(importing)}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-line2 bg-bg/40 px-3 py-2.5 text-[12px] text-dim transition-colors hover:border-accent/45 hover:text-ink disabled:opacity-60"
              >
                {importing ? (
                  <>
                    <Spinner className="h-3.5 w-3.5 text-accent" />
                    导入中 {importing.done + 1}/{importing.total} · {importing.name}
                  </>
                ) : (
                  <>
                    <IconUpload className="h-3.5 w-3.5" />
                    拖入或点击导入 .bin（可多选）
                  </>
                )}
              </button>
            </DropSurface>
            {importing ? (
              <ProgressBar value={(importing.done / Math.max(1, importing.total)) * 100} />
            ) : null}
          </div>

          <div className="max-h-[360px] overflow-y-auto xl:max-h-[calc(100vh-290px)]">
            {loadingPacks && packs.length === 0 ? (
              <div className="flex items-center justify-center gap-2 px-4 py-10 text-[12.5px] text-dim">
                <Spinner className="h-4 w-4" />
                正在加载…
              </div>
            ) : filteredPacks.length === 0 ? (
              <EmptyState
                icon={IconLibrary}
                title={packs.length === 0 ? '素材库为空' : '没有匹配的包'}
                desc={packs.length === 0 ? '导入 .bin 包开始建立你的 Look 库' : '换个关键词试试'}
                className="py-10"
              />
            ) : (
              <div className="divide-y divide-line/60">
                {filteredPacks.map((p) => {
                  const active = p.id === selectedId
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => setSelectedId(p.id)}
                      className={cn(
                        'relative block w-full px-3.5 py-3 text-left transition-colors',
                        active ? 'bg-accent/8' : 'hover:bg-panel2/50',
                      )}
                    >
                      {active ? (
                        <span className="absolute top-1/2 left-0 h-7 w-[3px] -translate-y-1/2 rounded-r-full bg-accent" />
                      ) : null}
                      <div className="flex items-center justify-between gap-2">
                        <span
                          className={cn(
                            'min-w-0 truncate text-[13px] font-medium',
                            active ? 'text-ink' : 'text-ink/90',
                          )}
                          title={p.name}
                        >
                          {p.name}
                        </span>
                        <Badge tone={p.source === 'built' ? 'info' : p.source === 'studio' ? 'accent' : 'default'}>
                          {p.source === 'studio'
                            ? (p.meta?.mode === 'tune' ? 'Look 微调' : '工坊训练')
                            : p.source === 'built' ? '组包' : '导入'}
                        </Badge>
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11px] text-faint">
                        <span>{p.look_count} Looks</span>
                        <span>{fmtSize(p.size)}</span>
                        <span>v{p.version}</span>
                        <span className="font-mono">{p.created_at.slice(0, 10)}</span>
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </div>
        </section>

        {/* 右：包详情 */}
        <section className="panel min-w-0 flex-1 overflow-hidden">
          {!selectedId ? (
            <EmptyState
              icon={IconLibrary}
              title="选择或导入一个 LUT 包"
              desc="左侧列出本地素材库中的全部 ZVLOOK01 包；点击即可查看 Look 列表与参数。"
              className="py-20"
              action={
                <button type="button" className="btn-primary" onClick={() => inputRef.current?.click()}>
                  <IconUpload className="h-4 w-4" />
                  导入 .bin 包
                </button>
              }
            />
          ) : loadingDetail && !detail ? (
            <div className="flex items-center justify-center gap-2 px-6 py-24 text-[13px] text-dim">
              <Spinner className="h-4 w-4 text-accent" />
              正在读取包详情…
            </div>
          ) : detailError ? (
            <div className="p-5">
              <Notice tone="bad">读取包详情失败：{detailError}</Notice>
            </div>
          ) : detail ? (
            <>
              <div className="border-b border-line px-4 py-3.5 sm:px-5 sm:py-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-[16px] font-semibold break-all text-ink">{detail.name}</h2>
                      <Badge tone="default">v{detail.version}</Badge>
                      <Badge tone={detail.source === 'built' ? 'info' : detail.source === 'studio' ? 'accent' : 'default'}>
                        {detail.source === 'studio'
                          ? (detail.meta?.mode === 'tune' ? 'Look 微调' : '工坊训练')
                          : detail.source === 'built' ? '组包生成' : '导入'}
                      </Badge>
                      <Badge tone="accent">{detail.look_count} Looks</Badge>
                    </div>
                    <div className="mt-2.5 flex flex-wrap gap-x-4 gap-y-1.5 text-[11.5px] text-faint">
                      <span>
                        文件 <span className="font-mono text-dim">{detail.filename}</span>
                      </span>
                      <span>
                        大小 <span className="text-dim">{fmtSize(detail.size)}</span>
                      </span>
                      <span>
                        digest <span className="font-mono text-dim">{detail.digest}</span>
                      </span>
                      <span title={detail.md5}>
                        md5 <span className="font-mono text-dim">{detail.md5.slice(0, 12)}…</span>
                      </span>
                      <span>
                        入库 <span className="text-dim">{detail.created_at}</span>
                      </span>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {loadingDetail ? <Spinner className="mr-1 h-4 w-4 text-accent" /> : null}
                    <a className="btn" href={`/api/library/packs/${detail.id}/download`} download title="ZVLOOK01 v2 包（当前相机生态）">
                      <IconDownload className="h-3.5 w-3.5" />
                      下载 .bin（v2）
                    </a>
                    <a
                      className="btn"
                      href={`/api/library/packs/${detail.id}/download?format=v1`}
                      download
                      title="ZVLOOK01 v1 兼容包（2156 B/条，不含 coef24，社区/旧插件用）"
                    >
                      <IconDownload className="h-3.5 w-3.5" />
                      下载 v1 兼容
                    </a>
                    <button type="button" className="btn" onClick={addAll}>
                      <IconLayers className="h-3.5 w-3.5" />
                      全部加入组包
                    </button>
                    <button
                      type="button"
                      className="btn-danger"
                      onClick={() => deletePack(detail)}
                      disabled={deleting}
                    >
                      {deleting ? <Spinner className="h-3.5 w-3.5" /> : <IconTrash className="h-3.5 w-3.5" />}
                      删除
                    </button>
                  </div>
                </div>
              </div>

              {detail.meta?.schema === 'studio-look/1' ? (
                <div className="mx-4 mt-1 rounded-lg border border-accent/25 bg-accent/5 px-3.5 py-2.5 sm:mx-5">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[11.5px]">
                    <Badge tone="accent">{detail.meta.mode === 'tune' ? 'Look 微调' : '工坊训练'}</Badge>
                    <span className="text-dim">{detail.meta.mode_label || detail.meta.mode}</span>
                    {detail.meta.source?.format ? (
                      <span className="text-faint">
                        来源 {String(detail.meta.source.format).toUpperCase()} · {detail.meta.source.filename}
                      </span>
                    ) : null}
                    {detail.meta.trained_at ? <span className="text-faint">训练于 {detail.meta.trained_at}</span> : null}
                    {detail.meta.mode !== 'tune' && detail.meta.replay_passed !== undefined ? (
                      <Badge tone={detail.meta.replay_passed ? 'good' : 'bad'}>
                        {detail.meta.replay_passed ? '重放一致' : '重放异常'}
                      </Badge>
                    ) : null}
                    {detail.meta.mode === 'tune' && detail.meta.look_source?.source_look_id ? (
                      <span className="text-faint">
                        源 Look <span className="font-mono text-dim">{detail.meta.look_source.source_look_id}</span>
                        {detail.meta.look_source.pack_name ? ` · ${detail.meta.look_source.pack_name}` : ''}
                      </span>
                    ) : null}
                    {detail.meta.metrics?.all?.de00_mean !== undefined ? (
                      <span className="font-mono text-ink">
                        ΔE00 均值 {Number(detail.meta.metrics.all.de00_mean).toFixed(2)}
                      </span>
                    ) : null}
                  </div>
                </div>
              ) : null}

              <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 sm:px-5">
                <SearchInput
                  value={lookQuery}
                  onChange={setLookQuery}
                  placeholder="在包内搜索 Look 名称 / ID / 短码"
                  className="w-full sm:w-[280px]"
                />
                <span className="text-[11.5px] text-faint">
                  显示 {visibleLooks.length} / {detail.looks?.length || 0} 个 Look
                </span>
              </div>

              {visibleLooks.length === 0 ? (
                <EmptyState
                  icon={IconLibrary}
                  title={detail.looks?.length ? '没有匹配的 Look' : '该包没有 Look'}
                  desc={detail.looks?.length ? '换个关键词试试' : undefined}
                  className="py-14"
                />
              ) : (
                <>
                <div className="hidden max-h-[480px] min-h-[200px] overflow-auto border-t border-line md:block xl:max-h-[calc(100vh-390px)]">
                  <table className="w-full min-w-[720px] text-left text-[12.5px]">
                    <thead className="sticky top-0 z-10 bg-panel2 text-[11.5px] text-faint">
                      <tr>
                        <th className="w-12 px-4 py-2.5 font-medium">#</th>
                        <th className="w-16 px-2 py-2.5 font-medium">短码</th>
                        <th className="px-2 py-2.5 font-medium">Look</th>
                        <th className="px-2 py-2.5 font-medium">默认参数</th>
                        <th className="px-2 py-2.5 font-medium">特性</th>
                        <th className="px-4 py-2.5 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line/60">
                      {visibleLooks.map((l) => {
                        const inCart = cart.has(l.id)
                        return (
                          <tr key={l.id} className="align-middle transition-colors hover:bg-panel2/40">
                            <td className="px-4 py-2.5 font-mono text-[11px] text-faint">{l.slot}</td>
                            <td className="px-2 py-2.5">
                              <span className="rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-accent">
                                {l.code}
                              </span>
                            </td>
                            <td className="max-w-[220px] px-2 py-2.5">
                              <div className="truncate text-ink" title={l.name}>
                                {l.name}
                              </div>
                              <div className="truncate font-mono text-[10.5px] text-faint" title={l.look_id}>
                                {l.look_id}
                              </div>
                            </td>
                            <td className="max-w-[260px] px-2 py-2.5 text-[11.5px] leading-relaxed text-dim">
                              {fmtAdjustSummary(l)}
                            </td>
                            <td className="px-2 py-2.5">
                              <div className="flex flex-wrap gap-1">
                                {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1 旧版</Badge>}
                                {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                              </div>
                            </td>
                            <td className="px-4 py-2.5">
                              <div className="flex items-center justify-end gap-1.5">
                                <button
                                  type="button"
                                  className="btn px-2 py-1 text-[12px]"
                                  onClick={() => previewLook(l)}
                                  title="在预览工作台对比这个 Look"
                                >
                                  <IconEye className="h-3.5 w-3.5" />
                                  预览
                                </button>
                                <button
                                  type="button"
                                  className={cn('px-2 py-1 text-[12px]', inCart ? 'btn' : 'btn-primary')}
                                  onClick={() => addLook(l)}
                                  disabled={inCart}
                                  title={inCart ? '已在组包清单中' : '加入组包清单'}
                                >
                                  {inCart ? (
                                    <>
                                      <IconCheck className="h-3.5 w-3.5 text-good" />
                                      已加入
                                    </>
                                  ) : (
                                    <>
                                      <IconPlus className="h-3.5 w-3.5" />
                                      加入组包
                                    </>
                                  )}
                                </button>
                              </div>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>

                {/* 移动端：Look 卡片列表 */}
                <div className="max-h-[460px] divide-y divide-line/60 overflow-y-auto border-t border-line md:hidden">
                  {visibleLooks.map((l) => {
                    const inCart = cart.has(l.id)
                    return (
                      <div key={l.id} className="px-4 py-3">
                        <div className="flex items-start gap-2.5">
                          <span className="shrink-0 rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-accent">
                            {l.code}
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="truncate text-[13px] font-medium text-ink" title={l.name}>
                                {l.name}
                              </span>
                              {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1 旧版</Badge>}
                              {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                            </div>
                            <div className="truncate font-mono text-[10.5px] text-faint">{l.look_id}</div>
                            <div className="mt-1 text-[11px] leading-relaxed text-dim">{fmtAdjustSummary(l)}</div>
                          </div>
                        </div>
                        <div className="mt-2.5 flex items-center gap-1.5">
                          <button
                            type="button"
                            className="btn flex-1 px-2 py-1.5 text-[12px]"
                            onClick={() => previewLook(l)}
                          >
                            <IconEye className="h-3.5 w-3.5" />
                            预览
                          </button>
                          <button
                            type="button"
                            className={cn('flex-1 px-2 py-1.5 text-[12px]', inCart ? 'btn' : 'btn-primary')}
                            onClick={() => addLook(l)}
                            disabled={inCart}
                          >
                            {inCart ? (
                              <>
                                <IconCheck className="h-3.5 w-3.5 text-good" />
                                已加入
                              </>
                            ) : (
                              <>
                                <IconPlus className="h-3.5 w-3.5" />
                                加入组包
                              </>
                            )}
                          </button>
                        </div>
                      </div>
                    )
                  })}
                </div>
                </>
              )}
            </>
          ) : null}
        </section>
      </div>
    </div>
  )
}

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
  Modal,
  Notice,
  PageHeader,
  ProgressBar,
  SearchInput,
  Spinner,
} from '../components/ui.jsx'
import {
  IconCheck,
  IconDownload,
  IconEdit,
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
  const [lookQuery, setLookQuery] = useState('')
  const [importing, setImporting] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [globalQuery, setGlobalQuery] = useState('')
  const [globalResults, setGlobalResults] = useState([])
  const [globalLoading, setGlobalLoading] = useState(false)
  const [globalError, setGlobalError] = useState('')
  const [editPack, setEditPack] = useState(null)
  const [editLook, setEditLook] = useState(null)
  const [savingEdit, setSavingEdit] = useState(false)
  const [lookMeta, setLookMeta] = useState(null)
  const [lookMetaLoading, setLookMetaLoading] = useState(false)
  const [lookMetaError, setLookMetaError] = useState('')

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
    const q = globalQuery.trim()
    if (!q) {
      setGlobalResults([])
      setGlobalError('')
      setGlobalLoading(false)
      return undefined
    }
    let alive = true
    setGlobalLoading(true)
    const timer = setTimeout(async () => {
      try {
        const d = await apiFetch(`/api/library/looks?q=${encodeURIComponent(q)}`)
        if (!alive) return
        setGlobalResults(d.looks || [])
        setGlobalError('')
      } catch (e) {
        if (!alive) return
        setGlobalResults([])
        setGlobalError(e.message || '搜索失败')
      } finally {
        if (alive) setGlobalLoading(false)
      }
    }, 200)
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [globalQuery])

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

  const totalLooks = useMemo(
    () => packs.reduce((sum, p) => sum + Number(p.look_count || 0), 0),
    [packs],
  )

  const filteredPacks = useMemo(() => {
    const q = globalQuery.trim().toLowerCase()
    if (!q) return packs
    const sourceLabel = (s) => (s === 'built' ? '组包' : s === 'studio' ? '工坊训练' : '导入')
    return packs.filter((p) =>
      [p.name, p.filename, p.digest, sourceLabel(p.source), p.meta?.look_id, p.meta?.display_name].some((v) =>
        String(v || '').toLowerCase().includes(q),
      ),
    )
  }, [packs, globalQuery])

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

  const addGlobalLook = (look) => {
    const res = cart.add({ ...look, pack_name: look.pack_name, pack_version: look.pack_version })
    if (res === 'added') toast.success(`已加入组包：${look.name}`)
    else if (res === 'exists') toast.info('该 Look 已在组包清单中')
    else toast.warn('组包清单已满（18 个）')
  }

  const openPack = (packId) => {
    setGlobalQuery('')
    setSelectedId(packId)
  }

  const savePackEdit = async () => {
    if (!editPack || savingEdit) return
    setSavingEdit(true)
    try {
      const d = await apiFetch(`/api/library/packs/${editPack.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: editPack.name, filename: editPack.filename }),
      })
      setDetail(d.pack)
      setEditPack(null)
      await loadPacks()
      toast.success('已更新包信息')
    } catch (e) {
      toast.error(e.message || '保存包信息失败')
    } finally {
      setSavingEdit(false)
    }
  }

  const saveLookEdit = async () => {
    if (!editLook || savingEdit) return
    setSavingEdit(true)
    try {
      const d = await apiFetch(`/api/library/looks/${editLook.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: editLook.name, look_id: editLook.look_id }),
      })
      setEditLook(null)
      await loadPacks()
      if (d.pack && d.pack.id === selectedRef.current) setDetail(d.pack)
      toast.success(`已更新 Look：${d.look?.name || editLook.name}`)
    } catch (e) {
      toast.error(e.message || '保存 Look 信息失败')
    } finally {
      setSavingEdit(false)
    }
  }

  const openLookDetail = async (look) => {
    setLookMeta({ ...look, loading: true })
    setLookMetaLoading(true)
    setLookMetaError('')
    try {
      const d = await apiFetch(`/api/library/looks/${look.id}`)
      setLookMeta(d.look)
    } catch (e) {
      setLookMetaError(e.message || '读取溯源与评价失败')
    } finally {
      setLookMetaLoading(false)
    }
  }

  const evalBadgeTone = (status) => (
    status === 'pass' ? 'good'
      : status === 'fail' ? 'bad'
        : status === 'missing' || status === 'stale' ? 'default' : 'warn')

  const evalStatusText = (status) => (
    status === 'missing' ? '待AI评价'
      : status === 'stale' ? '评价过期'
        : status ? `AI ${status}` : '待AI评价')

  const dimensionEntries = (ev) => {
    const dims = ev?.dimensions || {}
    const labels = {
      identity_fidelity: '滤镜风格符合度',
      effect_strength: '效果强度与方向',
      skin_tone: '肤色',
      highlight_rolloff: '高光过渡',
      shadow_detail: '暗部层次',
      hue_saturation: '色相与饱和',
      neutral_consistency: '中性灰一致性',
      artifacts: '伪影',
    }
    return Object.entries(labels).map(([key, label]) => ({
      key, label, ...(dims[key] || {}),
    }))
  }

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
      <PageHeader
        title="素材库"
        desc={`本地素材库：${packs.length} 个包 · ${totalLooks} 个 Look，支持跨包搜索、编辑信息与加入组包`}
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
        <section className="panel flex w-full shrink-0 flex-col overflow-hidden xl:w-[320px]">
          <div className="space-y-2 border-b border-line p-3">
            <div className="flex items-center justify-between gap-2 px-0.5">
              <div className="flex items-center gap-1.5 text-[11.5px] text-dim">
                <IconLibrary className="h-3.5 w-3.5 text-accent" />
                <span>{packs.length} 个包</span>
                <span className="text-faint">·</span>
                <span>{totalLooks} 个 Look</span>
              </div>
              {globalQuery.trim() ? (
                <button
                  type="button"
                  className="text-[11px] text-faint transition-colors hover:text-ink"
                  onClick={() => setGlobalQuery('')}
                >
                  清除搜索
                </button>
              ) : null}
            </div>
            <SearchInput
              value={globalQuery}
              onChange={setGlobalQuery}
              placeholder="搜索全部 Look / 包名 / ID / 短码"
            />
            <DropSurface onFiles={importFiles} disabled={Boolean(importing)}>
              <button
                type="button"
                onClick={() => inputRef.current?.click()}
                disabled={Boolean(importing)}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-line2 bg-bg/40 px-3 py-2 text-[11.5px] text-dim transition-colors hover:border-accent/45 hover:text-ink disabled:opacity-60"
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

          <div className="max-h-[360px] min-h-0 flex-1 overflow-y-auto xl:max-h-[calc(100vh-235px)]">
            {loadingPacks && packs.length === 0 ? (
              <div className="flex items-center justify-center gap-2 px-4 py-10 text-[12.5px] text-dim">
                <Spinner className="h-4 w-4" />
                正在加载…
              </div>
            ) : filteredPacks.length === 0 ? (
              <EmptyState
                icon={IconLibrary}
                title={packs.length === 0 ? '素材库为空' : '没有匹配的包'}
                desc={packs.length === 0 ? '导入 .bin 包开始建立你的 Look 库' : '可查看右侧跨包 Look 搜索结果'}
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
                      onClick={() => {
                        setSelectedId(p.id)
                        if (globalQuery.trim()) setGlobalQuery('')
                      }}
                      className={cn(
                        'relative block w-full px-3.5 py-2.5 text-left transition-colors',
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
                      {p.filename && p.filename !== `${p.name}.bin` ? (
                        <div className="mt-1 truncate font-mono text-[10.5px] text-faint" title={p.filename}>
                          {p.filename}
                        </div>
                      ) : null}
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

        {/* 右：包详情 / 跨包搜索结果 */}
        <section className="panel min-w-0 flex-1 overflow-hidden">
          {globalQuery.trim() ? (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-3.5 sm:px-5 sm:py-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-[16px] font-semibold text-ink">跨包 Look 搜索</h2>
                    <Badge tone="default">{globalLoading ? '搜索中' : `${globalResults.length} 个结果`}</Badge>
                  </div>
                  <div className="mt-1 truncate text-[11.5px] text-faint">
                    关键词：<span className="font-mono text-dim">{globalQuery.trim()}</span>
                  </div>
                </div>
                <button type="button" className="btn-ghost px-2 py-1 text-[11.5px]" onClick={() => setGlobalQuery('')}>
                  清除搜索
                </button>
              </div>
              {globalError ? (
                <div className="p-5">
                  <Notice tone="bad">搜索失败：{globalError}</Notice>
                </div>
              ) : globalLoading && globalResults.length === 0 ? (
                <div className="flex items-center justify-center gap-2 px-4 py-16 text-[12.5px] text-dim">
                  <Spinner className="h-4 w-4 text-accent" />
                  正在搜索全部 Look…
                </div>
              ) : globalResults.length === 0 ? (
                <EmptyState
                  icon={IconLibrary}
                  title="没有匹配的 Look"
                  desc="可尝试 Look 名称、Look ID、短码或包名"
                  className="py-16"
                />
              ) : (
                <div className="max-h-[calc(100vh-220px)] divide-y divide-line/60 overflow-y-auto">
                  {globalResults.map((l) => {
                    const inCart = cart.has(l.id)
                    return (
                      <div key={l.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3.5 transition-colors hover:bg-panel2/40 sm:px-5">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="shrink-0 rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-accent">
                              {l.code}
                            </span>
                            <span className="truncate text-[13px] font-medium text-ink" title={l.name}>
                              {l.name}
                            </span>
                            <span className="max-w-[180px] truncate font-mono text-[10.5px] text-faint" title={l.look_id}>
                              {l.look_id}
                            </span>
                            {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1 旧版</Badge>}
                            {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                            {l.eval_status ? (
                              <Badge tone={evalBadgeTone(l.eval_status)}>
                                {evalStatusText(l.eval_status)}
                                {l.eval_score != null ? ` · ${l.eval_score}` : ''}
                              </Badge>
                            ) : null}
                          </div>
                          {l.canonical_key ? (
                            <div className="mt-1 truncate font-mono text-[10.5px] text-faint/80">
                              {l.canonical_key}
                              {l.family_label_zh ? ` · ${l.family_label_zh}` : ''}
                            </div>
                          ) : null}
                          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-faint">
                            <button
                              type="button"
                              className="inline-flex items-center gap-1 rounded-md border border-line px-1.5 py-0.5 text-accent transition-colors hover:border-accent/45"
                              onClick={() => openPack(l.pack_id)}
                              title="打开所在包"
                            >
                              <IconLibrary className="h-3 w-3" />
                              {l.pack_name}
                            </button>
                            <span>v{l.pack_version}</span>
                            <span>槽 {l.slot}</span>
                            <span className="text-dim">{fmtAdjustSummary(l)}</span>
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <button type="button" className="btn px-2 py-1 text-[12px]" onClick={() => openLookDetail(l)}>
                            <IconLayers className="h-3.5 w-3.5" />
                            溯源
                          </button>
                          <button type="button" className="btn px-2 py-1 text-[12px]" onClick={() => previewLook(l)}>
                            <IconEye className="h-3.5 w-3.5" />
                            预览
                          </button>
                          <button
                            type="button"
                            className={cn('px-2 py-1 text-[12px]', inCart ? 'btn' : 'btn-primary')}
                            onClick={() => addGlobalLook(l)}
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
              )}
            </>
          ) : !selectedId ? (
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
                  <div className="min-w-0 flex-1">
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
                  </div>
                  <div className="flex flex-wrap items-center justify-end gap-1.5">
                    {loadingDetail ? <Spinner className="mr-1 h-4 w-4 text-accent" /> : null}
                    <button type="button" className="btn-primary" onClick={addAll}>
                      <IconLayers className="h-3.5 w-3.5" />
                      全部加入组包
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setEditPack({ id: detail.id, name: detail.name, filename: detail.filename })}
                    >
                      <IconEdit className="h-3.5 w-3.5" />
                      编辑信息
                    </button>
                    <a className="btn" href={`/api/library/packs/${detail.id}/download`} download title="ZVLOOK01 v2 包（当前相机生态）">
                      <IconDownload className="h-3.5 w-3.5" />
                      v2 .bin
                    </a>
                    <a
                      className="btn"
                      href={`/api/library/packs/${detail.id}/download?format=v1`}
                      download
                      title="ZVLOOK01 v1 兼容包（2156 B/条，不含 coef24，社区/旧插件用）"
                    >
                      <IconDownload className="h-3.5 w-3.5" />
                      v1 兼容
                    </a>
                    <button
                      type="button"
                      className="btn-danger px-2.5"
                      onClick={() => deletePack(detail)}
                      disabled={deleting}
                      title="删除包"
                    >
                      {deleting ? <Spinner className="h-3.5 w-3.5" /> : <IconTrash className="h-3.5 w-3.5" />}
                      删除
                    </button>
                  </div>
                </div>
                <div className="mt-3 grid grid-cols-1 gap-x-5 gap-y-1.5 border-t border-line/60 pt-3 text-[11.5px] text-faint sm:grid-cols-2 xl:grid-cols-3">
                  <span className="min-w-0 truncate" title={detail.filename}>
                    文件 <span className="font-mono text-dim">{detail.filename}</span>
                  </span>
                  <span>
                    大小 <span className="text-dim">{fmtSize(detail.size)}</span>
                  </span>
                  <span>
                    入库 <span className="text-dim">{detail.created_at}</span>
                  </span>
                  <span className="min-w-0 truncate">
                    digest <span className="font-mono text-dim">{detail.digest}</span>
                  </span>
                  <span className="min-w-0 truncate" title={detail.md5}>
                    md5 <span className="font-mono text-dim">{detail.md5.slice(0, 12)}…</span>
                  </span>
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

              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-semibold text-ink">Look 列表</span>
                  <Badge tone="default">
                    {visibleLooks.length} / {detail.looks?.length || 0}
                  </Badge>
                </div>
                <SearchInput
                  value={lookQuery}
                  onChange={setLookQuery}
                  placeholder="在包内搜索 Look 名称 / ID / 短码"
                  className="w-full sm:w-[280px]"
                />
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
                <div className="hidden max-h-[560px] min-h-[220px] overflow-auto md:block xl:max-h-[calc(100vh-390px)]">
                  <table className="w-full min-w-[660px] text-left text-[12.5px]">
                    <thead className="sticky top-0 z-10 bg-panel2 text-[11.5px] text-faint">
                      <tr>
                        <th className="w-12 px-4 py-2.5 font-medium">槽</th>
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
                            <td className="px-4 py-2.5 font-mono text-[11px] text-faint">#{l.slot}</td>
                            <td className="max-w-[250px] px-2 py-2.5">
                              <div className="flex items-start gap-2">
                                <span className="mt-0.5 shrink-0 rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-accent">
                                  {l.code}
                                </span>
                                <div className="min-w-0">
                                  <div className="truncate text-[13px] text-ink" title={l.name}>
                                    {l.name}
                                  </div>
                                  <div className="truncate font-mono text-[10.5px] text-faint" title={l.look_id}>
                                    {l.look_id}
                                  </div>
                                  {l.canonical_key ? (
                                    <div className="truncate font-mono text-[10px] text-faint/80" title={l.canonical_key}>
                                      {l.canonical_key}
                                    </div>
                                  ) : null}
                                  <div className="truncate text-[10px] text-faint/80">
                                    {[l.family_label_zh, l.family_label].filter(Boolean).join(' · ')}
                                  </div>
                                </div>
                              </div>
                            </td>
                            <td className="max-w-[320px] px-2 py-2.5 text-[11px] leading-relaxed text-dim">
                              {fmtAdjustSummary(l)}
                            </td>
                            <td className="px-2 py-2.5">
                              <div className="flex flex-wrap gap-1">
                                {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1 旧版</Badge>}
                                {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                                {l.eval_status ? (
                                  <Badge tone={l.eval_status === 'pass'
                                    ? 'good'
                                    : l.eval_status === 'fail' ? 'bad'
                                      : l.eval_status === 'missing' || l.eval_status === 'stale' ? 'default' : 'warn'}>
                                    {l.eval_status === 'missing' ? '待AI评价'
                                      : l.eval_status === 'stale' ? '评价过期'
                                        : `AI ${l.eval_status}`}
                                  </Badge>
                                ) : null}
                                {l.eval_score != null ? (
                                  <span className="font-mono text-[10.5px] text-dim">{l.eval_score}</span>
                                ) : null}
                              </div>
                              {(l.tags || []).length ? (
                                <div className="mt-1 flex flex-wrap gap-1">
                                  {(l.tags || []).filter((t) => !['brand', 'family', 'look_type'].includes(t.facet))
                                    .slice(0, 3).map((t) => (
                                      <span key={t.id || t.term}
                                            className="rounded border border-line px-1 py-0.5 text-[10px] text-faint">
                                        {t.label_zh || t.term}
                                      </span>
                                    ))}
                                </div>
                              ) : null}
                            </td>
                            <td className="px-4 py-2.5">
                              <div className="flex items-center justify-end gap-1.5">
                                <button
                                  type="button"
                                  className="btn px-2 py-1 text-[12px]"
                                  onClick={() => setEditLook({
                                    id: l.id, name: l.name, look_id: l.look_id, code: l.code, slot: l.slot,
                                  })}
                                  title="编辑 Look 名称 / ID"
                                >
                                  <IconEdit className="h-3.5 w-3.5" />
                                </button>
                                <button
                                  type="button"
                                  className="btn px-2 py-1 text-[12px]"
                                  onClick={() => openLookDetail(l)}
                                  title="查看溯源、标签与 AI 评价详情"
                                >
                                  <IconLayers className="h-3.5 w-3.5" />
                                  溯源
                                </button>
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
                <div className="max-h-[460px] divide-y divide-line/60 overflow-y-auto md:hidden">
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
                            {l.canonical_key ? (
                              <div className="truncate font-mono text-[10px] text-faint/80">{l.canonical_key}</div>
                            ) : null}
                            <div className="mt-1 flex flex-wrap gap-1">
                              {l.eval_status ? (
                                <Badge tone={evalBadgeTone(l.eval_status)}>
                                  {evalStatusText(l.eval_status)}
                                </Badge>
                              ) : null}
                              {l.eval_score != null ? (
                                <span className="font-mono text-[10.5px] text-dim">{l.eval_score}</span>
                              ) : null}
                            </div>
                            <div className="mt-1 text-[11px] leading-relaxed text-dim">{fmtAdjustSummary(l)}</div>
                          </div>
                        </div>
                        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            className="btn px-2 py-1.5 text-[12px]"
                            onClick={() => openLookDetail(l)}
                          >
                            <IconLayers className="h-3.5 w-3.5" />
                            溯源
                          </button>
                          <button
                            type="button"
                            className="btn px-2 py-1.5 text-[12px]"
                            onClick={() => setEditLook({
                              id: l.id, name: l.name, look_id: l.look_id, code: l.code, slot: l.slot,
                            })}
                            title="编辑 Look 信息"
                          >
                            <IconEdit className="h-3.5 w-3.5" />
                            编辑
                          </button>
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

      <Modal
        open={Boolean(editPack)}
        onClose={() => !savingEdit && setEditPack(null)}
        busy={savingEdit}
        title="编辑包信息"
        subtitle="修改素材库中的显示名与文件名，不改变包内 Look 内容"
        size="md"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setEditPack(null)} disabled={savingEdit}>
              取消
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={savePackEdit}
              disabled={savingEdit || !editPack?.name?.trim() || !editPack?.filename?.trim()}
            >
              {savingEdit ? <Spinner className="h-3.5 w-3.5" /> : null}
              保存
            </button>
          </>
        }
      >
        {editPack ? (
          <div className="space-y-3">
            <div>
              <label className="mb-1 block text-[11.5px] text-faint" htmlFor="edit-pack-name">
                素材库显示名
              </label>
              <input
                id="edit-pack-name"
                className="field w-full"
                value={editPack.name}
                onChange={(e) => setEditPack((s) => ({ ...s, name: e.target.value }))}
                placeholder="例如 我的胶片风格"
              />
            </div>
            <div>
              <label className="mb-1 block text-[11.5px] text-faint" htmlFor="edit-pack-filename">
                文件名（必须以 .bin 结尾）
              </label>
              <input
                id="edit-pack-filename"
                className="field w-full font-mono"
                value={editPack.filename}
                onChange={(e) => setEditPack((s) => ({ ...s, filename: e.target.value }))}
              />
              <div className="mt-1.5 text-[11px] leading-relaxed text-faint">
                支持中文；推送到相机时若包含中文，会提示为本次推送另取英文名，不会修改这里的名称。
              </div>
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(editLook)}
        onClose={() => !savingEdit && setEditLook(null)}
        busy={savingEdit}
        title="编辑 Look 信息"
        subtitle="修改后会自动重建所在包，使下载与推送内容同步更新"
        size="md"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setEditLook(null)} disabled={savingEdit}>
              取消
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={saveLookEdit}
              disabled={savingEdit || !editLook?.name?.trim() || !editLook?.look_id?.trim()}
            >
              {savingEdit ? <Spinner className="h-3.5 w-3.5" /> : null}
              保存
            </button>
          </>
        }
      >
        {editLook ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-faint">
              <span>槽位 #{editLook.slot}</span>
              <span>当前短码</span>
              <span className="rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-accent">
                {editLook.code}
              </span>
              <span>（保存后按 Look ID 自动重算）</span>
            </div>
            <div>
              <label className="mb-1 block text-[11.5px] text-faint" htmlFor="edit-look-name">
                显示名称（最多 63 UTF-8 字节，支持中文）
              </label>
              <input
                id="edit-look-name"
                className="field w-full"
                value={editLook.name}
                onChange={(e) => setEditLook((s) => ({ ...s, name: e.target.value }))}
              />
            </div>
            <div>
              <label className="mb-1 block text-[11.5px] text-faint" htmlFor="edit-look-id">
                Look ID（最多 31 UTF-8 字节，包内不可重复）
              </label>
              <input
                id="edit-look-id"
                className="field w-full font-mono"
                value={editLook.look_id}
                onChange={(e) => setEditLook((s) => ({ ...s, look_id: e.target.value }))}
              />
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(lookMeta)}
        onClose={() => setLookMeta(null)}
        title={`溯源与 AI 评价${lookMeta?.name ? ` · ${lookMeta.name}` : ''}`}
        subtitle={lookMeta?.canonical_key
          ? `规范键 ${lookMeta.canonical_key}${lookMeta.family_label_zh ? `（${lookMeta.family_label_zh}）` : ''}`
          : '规范化词表、来源信息与视觉模型评价记录'}
        size="xl"
        footer={
          <button type="button" className="btn" onClick={() => setLookMeta(null)}>
            关闭
          </button>
        }
      >
        {lookMetaError ? (
          <Notice tone="bad" className="mb-3">读取溯源与评价失败：{lookMetaError}</Notice>
        ) : null}
        {lookMetaLoading && !lookMeta?.provenance ? (
          <div className="flex items-center justify-center gap-2 py-10 text-[12.5px] text-dim">
            <Spinner className="h-4 w-4 text-accent" />
            正在读取溯源与评价…
          </div>
        ) : lookMeta ? (
          <div className="space-y-4 text-[12px]">
            {/* 溯源信息 */}
            <section className="rounded-lg border border-line bg-panel2/40 p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <span className="font-semibold text-ink">溯源信息</span>
                {lookMeta.provenance?.source_form ? (
                  <Badge tone="info">{lookMeta.provenance.source_form}</Badge>
                ) : null}
                {lookMeta.provenance?.look_type ? (
                  <Badge tone="default">{lookMeta.provenance.look_type}</Badge>
                ) : null}
              </div>
              <div className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
                <div><span className="text-faint">规范键：</span><span className="font-mono text-dim">{lookMeta.provenance?.canonical_key || '-'}</span></div>
                <div><span className="text-faint">变体：</span><span className="font-mono text-dim">{lookMeta.provenance?.variant || '-'}</span></div>
                <div><span className="text-faint">品牌：</span><span className="text-dim">{lookMeta.provenance?.brand_label || lookMeta.provenance?.brand || '-'}</span></div>
                <div><span className="text-faint">族：</span><span className="text-dim">{lookMeta.provenance?.family_label || lookMeta.provenance?.family || '-'}{lookMeta.provenance?.family_label_zh ? ` · ${lookMeta.provenance.family_label_zh}` : ''}</span></div>
                <div className="sm:col-span-2"><span className="text-faint">描述：</span><span className="text-dim">{lookMeta.provenance?.description || '-'}</span></div>
                <div><span className="text-faint">源文件：</span><span className="font-mono text-dim">{lookMeta.provenance?.source_filename || '-'}</span></div>
                <div><span className="text-faint">授权：</span><span className="text-dim">{lookMeta.provenance?.license || '-'}</span></div>
                {lookMeta.provenance?.source_sha256 ? (
                  <div className="sm:col-span-2"><span className="text-faint">源 SHA-256：</span><span className="break-all font-mono text-[11px] text-dim">{lookMeta.provenance.source_sha256}</span></div>
                ) : null}
                {lookMeta.provenance?.source_url ? (
                  <div className="sm:col-span-2"><span className="text-faint">来源：</span><a className="break-all text-accent underline" href={lookMeta.provenance.source_url} target="_blank" rel="noreferrer">{lookMeta.provenance.source_url}</a></div>
                ) : null}
                {lookMeta.provenance?.input_chain ? (
                  <div className="sm:col-span-2">
                    <span className="text-faint">输入链：</span>
                    <span className="font-mono text-[11px] text-dim">
                      {[
                        lookMeta.provenance.input_chain.kind,
                        lookMeta.provenance.input_chain.input_type,
                        lookMeta.provenance.input_chain.cube_input
                          ? `cube_input=${lookMeta.provenance.input_chain.cube_input}` : null,
                        lookMeta.provenance.input_chain.dcp_base
                          ? `dcp_base=${lookMeta.provenance.input_chain.dcp_base}` : null,
                        lookMeta.provenance.input_chain.dcp_tone
                          ? `dcp_tone=${lookMeta.provenance.input_chain.dcp_tone}` : null,
                        lookMeta.provenance.input_chain.white_point != null
                          ? `white=${lookMeta.provenance.input_chain.white_point}` : null,
                        lookMeta.provenance.input_chain.port_matrix ? 'dynamic_port' : null,
                      ].filter(Boolean).join(' · ') || '-'}
                    </span>
                  </div>
                ) : null}
                {lookMeta.provenance?.pipeline || lookMeta.provenance?.fit_summary ? (
                  <div className="sm:col-span-2">
                    <span className="text-faint">拟合：</span>
                    <span className="font-mono text-[11px] text-dim">
                      {[
                        lookMeta.provenance.pipeline?.tool,
                        lookMeta.provenance.pipeline?.mode,
                        lookMeta.provenance.pipeline?.kind,
                        lookMeta.provenance.pipeline?.target_sat != null
                          ? `sat=${lookMeta.provenance.pipeline.target_sat}` : null,
                        lookMeta.provenance.pipeline?.exposure_ev != null
                          ? `ev=${lookMeta.provenance.pipeline.exposure_ev}` : null,
                        lookMeta.provenance.fit_summary?.metrics?.all?.post?.de00_mean != null
                          ? `ΔE00=${Number(lookMeta.provenance.fit_summary.metrics.all.post.de00_mean).toFixed(3)}` : null,
                        lookMeta.provenance.fit_summary?.holdout?.aggregate?.grid_de00_mean != null
                          ? `holdout=${Number(lookMeta.provenance.fit_summary.holdout.aggregate.grid_de00_mean).toFixed(3)}` : null,
                      ].filter(Boolean).join(' · ') || '-'}
                    </span>
                  </div>
                ) : null}
              </div>
              {(lookMeta.tags || []).length ? (
                <div className="mt-2.5 flex flex-wrap gap-1">
                  {lookMeta.tags.map((t) => (
                    <span key={t.id || t.term}
                          className="rounded-md border border-line px-1.5 py-0.5 text-[10.5px] text-dim"
                          title={`${t.facet} · ${t.term}`}>
                      {t.label_zh || t.term}
                    </span>
                  ))}
                </div>
              ) : null}
              
            </section>

            {/* AI 评价 */}
            <section className="rounded-lg border border-line bg-panel2/40 p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <span className="font-semibold text-ink">AI 评价</span>
                {lookMeta.latest_evaluation ? (
                  <>
                    <Badge tone={evalBadgeTone(lookMeta.latest_evaluation.verdict)}>
                      {lookMeta.latest_evaluation.verdict || 'review_required'}
                    </Badge>
                    {lookMeta.latest_evaluation.overall_score != null ? (
                      <span className="font-mono text-dim">{lookMeta.latest_evaluation.overall_score} / 5</span>
                    ) : null}
                    {lookMeta.latest_evaluation.quality_score != null ? (
                      <span className="text-[11px] text-faint">成片质量 <span className="font-mono text-dim">{lookMeta.latest_evaluation.quality_score}</span></span>
                    ) : null}
                    {lookMeta.latest_evaluation.style_score != null ? (
                      <span className="text-[11px] text-faint">风格还原 <span className="font-mono text-dim">{lookMeta.latest_evaluation.style_score}</span></span>
                    ) : null}
                  </>
                ) : (
                  <Badge tone="warn">未评价</Badge>
                )}
                {lookMeta.evaluations?.length > 1 ? (
                  <span className="text-[11px] text-faint">共 {lookMeta.evaluations.length} 次评价，显示最新</span>
                ) : null}
              </div>
              {lookMeta.latest_evaluation ? (
                <>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-faint">
                    <span>模型：<span className="font-mono text-dim">{lookMeta.latest_evaluation.model || '-'}</span></span>
                    <span>评价集：<span className="font-mono text-dim">{lookMeta.latest_evaluation.eval_set_version || '-'}</span></span>
                    <span>提示词：<span className="font-mono text-dim">{lookMeta.latest_evaluation.prompt_version || '-'}</span></span>
                    <span>时间：<span className="text-dim">{lookMeta.latest_evaluation.created_at || '-'}</span></span>
                  </div>
                  {lookMeta.latest_evaluation.summary ? (
                    <div className="mt-2 rounded-md border border-line bg-bg/30 p-2 text-dim">
                      {lookMeta.latest_evaluation.summary}
                    </div>
                  ) : null}
                  {Array.isArray(lookMeta.latest_evaluation.flags) && lookMeta.latest_evaluation.flags.length ? (
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <span className="text-[11px] text-faint">flags：</span>
                      {lookMeta.latest_evaluation.flags.map((f) => (
                        <span key={String(f)}
                              className="rounded-md border border-warn/40 bg-warn/10 px-1.5 py-0.5 font-mono text-[10.5px] text-warn">
                          {String(f)}
                        </span>
                      ))}
                    </div>
                  ) : null}
                  <div className="mt-3 grid gap-1.5 sm:grid-cols-2">
                    {dimensionEntries(lookMeta.latest_evaluation).map((d) => (
                      <div key={d.key} className="rounded-md border border-line bg-bg/30 p-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11.5px] font-medium text-ink">{d.label}</span>
                          <span className="font-mono text-[11px] text-dim">
                            {d.score != null ? `${d.score}/5` : '-'}
                            {d.confidence != null ? ` · 置信 ${d.confidence}` : ''}
                          </span>
                        </div>
                        {d.reason ? <div className="mt-1 text-[11px] leading-relaxed text-faint">{d.reason}</div> : null}
                      </div>
                    ))}
                  </div>
                  {Array.isArray(lookMeta.latest_evaluation.expected_traits)
                    && lookMeta.latest_evaluation.expected_traits.length ? (
                    <div className="mt-3">
                      <div className="mb-1 text-[11px] text-faint">特征匹配</div>
                      <div className="space-y-1">
                        {lookMeta.latest_evaluation.expected_traits.map((tr, i) => (
                          <div key={`${tr?.trait || 'trait'}-${i}`} className="text-[11px] text-dim">
                            <span className="font-mono text-ink">{tr?.trait}</span>
                            {tr?.match != null ? <span className="ml-1.5 font-mono text-faint">match {tr.match}/5</span> : null}
                            {tr?.observed ? <span className="ml-1.5 text-faint">{tr.observed}</span> : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}
                  {lookMeta.latest_evaluation.id && lookMeta.latest_evaluation.assets ? (
                    <div className="mt-3 grid gap-2 sm:grid-cols-2">
                      {['contact_sheet', 'crop_sheet'].map((key) => {
                        const rel = lookMeta.latest_evaluation.assets?.[key]
                        if (!rel) return null
                        const url = `/api/library/evaluations/${lookMeta.latest_evaluation.id}/asset/${String(rel).split('/').map(encodeURIComponent).join('/')}`
                        return (
                          <a key={key} href={url} target="_blank" rel="noreferrer"
                             className="block overflow-hidden rounded-md border border-line bg-bg/30">
                            <img src={url} alt={key} className="h-auto w-full object-contain" loading="lazy" />
                          </a>
                        )
                      })}
                    </div>
                  ) : null}
                </>
              ) : (
                <div className="text-[11.5px] text-faint">暂无 AI 评价记录，可在入库页运行评价或通过批处理脚本生成。</div>
              )}
            </section>
          </div>
        ) : null}
      </Modal>
    </div>
  )
}

import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiFetch, camErrText, pushPackToCamera } from '../api.js'
import { useBuildCart } from '../context/BuildCartContext.jsx'
import { useCamera } from '../context/CameraContext.jsx'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import {
  MAX_LOOKS,
  cn,
  fmtAdjustSummary,
  fmtSize,
  packNameError,
} from '../utils.js'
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
  IconArrowDown,
  IconArrowUp,
  IconCamera,
  IconCheck,
  IconDownload,
  IconGrip,
  IconLayers,
  IconPlus,
  IconX,
} from '../components/Icons.jsx'

export default function BuildPage() {
  const cart = useBuildCart()
  const cam = useCamera()
  const confirm = useConfirm()
  const toast = useToast()

  const [looks, setLooks] = useState([])
  const [loadingLooks, setLoadingLooks] = useState(true)
  const [looksError, setLooksError] = useState('')
  const [query, setQuery] = useState('')
  const [packFilter, setPackFilter] = useState('')
  const [name, setName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)
  const [outputVersion, setOutputVersion] = useState(2)
  const [building, setBuilding] = useState(false)
  const [buildError, setBuildError] = useState('')
  const [result, setResult] = useState(null)
  const [pushing, setPushing] = useState(null)
  const [dragIndex, setDragIndex] = useState(null)
  const [overIndex, setOverIndex] = useState(null)

  useEffect(() => {
    let alive = true
    setLoadingLooks(true)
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
        if (alive) setLoadingLooks(false)
      })
    return () => {
      alive = false
    }
  }, [])

  // 清单或包名变化后，旧的生成结果失效
  useEffect(() => {
    setResult(null)
    setPushing(null)
    setBuildError('')
  }, [cart.items, name, outputVersion])

  const packNames = useMemo(
    () => Array.from(new Set(looks.map((l) => l.pack_name).filter(Boolean))),
    [looks],
  )

  const filteredLooks = useMemo(() => {
    const q = query.trim().toLowerCase()
    return looks.filter((l) => {
      if (packFilter && l.pack_name !== packFilter) return false
      if (!q) return true
      return [l.name, l.look_id, l.code, l.pack_name].some((v) =>
        String(v || '').toLowerCase().includes(q),
      )
    })
  }, [looks, query, packFilter])

  const count = cart.items.length
  const full = count >= MAX_LOOKS
  const trimmedName = name.trim()
  const nameErr = packNameError(trimmedName)
  const showNameErr = nameTouched && Boolean(nameErr)
  const canBuild = count > 0 && !full && !nameErr && !building

  const addLook = (look) => {
    const res = cart.add(look)
    if (res === 'added') toast.success(`已加入：${look.name}`)
    else if (res === 'exists') toast.info('该 Look 已在组包清单中')
    else toast.warn('已选满 18 个，无法继续添加')
  }

  const build = async () => {
    setNameTouched(true)
    if (!count) {
      toast.warn('请先选择至少一个 Look')
      return
    }
    if (nameErr) {
      toast.error(nameErr)
      return
    }
    setBuilding(true)
    setBuildError('')
    try {
      const ids = cart.items.map((it) => it.id)
      const d = await apiFetch('/api/library/build', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmedName, look_ids: ids, version: outputVersion }),
      })
      const ver = Number(d.bundle?.version ?? outputVersion)
      setResult({ ...d, builtIds: ids, builtName: trimmedName })
      setPushing(null)
      toast.success(
        d.duplicate
          ? `内容相同的 v${ver} 包已存在：${d.pack.name}`
          : `已生成 ${d.pack.name}.bin（v${ver}，${d.bundle.count} 个 Look）`,
      )
    } catch (e) {
      const msg = e.message || '生成失败'
      setBuildError(msg)
      toast.error(msg)
    } finally {
      setBuilding(false)
    }
  }

  const pushToCamera = async () => {
    if (!result) return
    if (cam.status !== 'connected') {
      toast.warn('请先连接相机')
      cam.setConnectOpen(true)
      return
    }
    const packName = result.pack.name
    if (Number(result.bundle?.version ?? 2) === 1) {
      const ok = await confirm({
        title: '确认推送 v1 兼容包到相机？',
        message: '当前相机生态使用 ZVLOOK01 v2；v1 包仅用于社区旧插件与兼容工具，推送后相机可能无法识别。仍要继续吗？',
        confirmText: '仍然推送 v1',
        danger: true,
      })
      if (!ok) return
    }
    setPushing({ progress: 0, message: '正在读取生成包…', tone: 'info' })
    try {
      const resp = await fetch(result.download_url)
      if (!resp.ok) throw new Error(`读取生成包失败 (${resp.status})`)
      const blob = await resp.blob()
      const upload = (overwrite) =>
        pushPackToCamera({
          base: cam.base,
          token: cam.config.token,
          name: packName,
          blob,
          overwrite,
          onProgress: (f) => {
            const pct = Math.round(f * 100)
            setPushing((s) =>
              s ? { ...s, progress: pct, message: `正在推送到相机 ${pct}%` } : s,
            )
          },
        })
      let data
      try {
        data = await upload(false)
      } catch (e) {
        if (e.code !== 'exists') throw e
        const ok = await confirm({
          title: `覆盖相机上的同名包「${packName}」？`,
          message: '相机 SD 卡上已存在同名包，确认覆盖为这次生成的版本？',
          confirmText: '覆盖推送',
          danger: true,
        })
        if (!ok) {
          setPushing((s) => (s ? { ...s, message: '已取消推送', tone: 'muted', progress: 0 } : s))
          return
        }
        data = await upload(true)
      }
      const pack = data.pack || {}
      setPushing({
        progress: 100,
        tone: 'good',
        message: `${data.overwritten ? '已覆盖' : '推送成功'} ${pack.name || packName}（v${pack.version ?? 2}，${pack.count ?? result.bundle.count} looks）`,
      })
      toast.success(`已推送到相机：${pack.name || packName}`)
      cam.refreshPacks()
    } catch (e) {
      const msg = camErrText(e)
      setPushing((s) => (s ? { ...s, message: msg, tone: 'bad' } : s))
      toast.error(msg)
    }
  }

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
      <PageHeader
        title="组包"
        desc="从素材库挑选 1–18 个 Look，按顺序生成相机可直接加载的 ZVLOOK01 包（默认 v2，可选 v1 兼容输出）。"
      />

      {looksError ? <Notice tone="bad" className="mb-4">加载素材库失败：{looksError}</Notice> : null}
      {!loadingLooks && !looksError && looks.length === 0 ? (
        <Notice
          tone="warn"
          className="mb-4"
          action={
            <Link to="/library" className="btn-primary shrink-0 px-3 py-1 text-[12px]">
              去素材库导入
            </Link>
          }
        >
          素材库还没有 Look。先导入 .bin 包，才能挑选 Look 组成新包。
        </Notice>
      ) : null}

      <div className="flex flex-col gap-4 xl:flex-row xl:items-start">
        {/* 左：可选 Look */}
        <section className="panel w-full min-w-0 overflow-hidden xl:flex-1">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-3 sm:px-4">
            <div className="flex items-center gap-2">
              <span className="text-[13.5px] font-semibold text-ink">可选 Look</span>
              <Badge tone="default">{filteredLooks.length}</Badge>
            </div>
            <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
              <select
                className="field w-[150px] flex-1 py-1.5 sm:w-[170px] sm:flex-none"
                value={packFilter}
                onChange={(e) => setPackFilter(e.target.value)}
              >
                <option value="">全部来源包</option>
                {packNames.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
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

          {loadingLooks ? (
            <div className="flex items-center justify-center gap-2 px-6 py-16 text-[12.5px] text-dim">
              <Spinner className="h-4 w-4 text-accent" />
              正在加载素材库…
            </div>
          ) : filteredLooks.length === 0 ? (
            <EmptyState
              icon={IconLayers}
              title={looks.length === 0 ? '素材库为空' : '没有匹配的 Look'}
              desc={looks.length === 0 ? '导入 .bin 包后即可在这里挑选 Look' : '调整搜索词或来源包筛选试试'}
              className="py-16"
              action={
                looks.length === 0 ? (
                  <Link to="/library" className="btn-primary">
                    前往素材库
                  </Link>
                ) : undefined
              }
            />
          ) : (
            <>
            <div className="hidden max-h-[420px] overflow-auto md:block xl:max-h-[calc(100vh-270px)]">
              <table className="w-full min-w-[560px] text-left text-[12.5px]">
                <thead className="sticky top-0 z-10 bg-panel2 text-[11.5px] text-faint">
                  <tr>
                    <th className="w-16 px-4 py-2.5 font-medium">短码</th>
                    <th className="px-2 py-2.5 font-medium">Look</th>
                    <th className="px-2 py-2.5 font-medium">来源包</th>
                    <th className="px-2 py-2.5 font-medium">默认参数</th>
                    <th className="px-4 py-2.5 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line/60">
                  {filteredLooks.map((l) => {
                    const picked = cart.has(l.id)
                    const blocked = !picked && full
                    return (
                      <tr
                        key={l.id}
                        className={cn(
                          'transition-colors',
                          picked ? 'bg-accent/6' : 'hover:bg-panel2/40',
                          blocked && 'opacity-50',
                        )}
                      >
                        <td className="px-4 py-2.5">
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
                        <td className="max-w-[170px] px-2 py-2.5">
                          <div className="truncate text-dim" title={l.pack_name}>
                            {l.pack_name}
                          </div>
                          <div className="mt-0.5 flex gap-1">
                            {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1</Badge>}
                            {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                          </div>
                        </td>
                        <td className="max-w-[250px] px-2 py-2.5 text-[11.5px] leading-relaxed text-dim">
                          {fmtAdjustSummary(l)}
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <button
                            type="button"
                            className={cn('px-2.5 py-1 text-[12px]', picked ? 'btn' : 'btn-primary')}
                            disabled={picked || blocked}
                            onClick={() => addLook(l)}
                            title={picked ? '已在右侧清单中' : blocked ? '清单已满 18 个' : '加入组包清单'}
                          >
                            {picked ? (
                              <>
                                <IconCheck className="h-3.5 w-3.5 text-good" />
                                已选
                              </>
                            ) : (
                              <>
                                <IconPlus className="h-3.5 w-3.5" />
                                加入
                              </>
                            )}
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            {/* 移动端：可选 Look 卡片列表 */}
            <div className="max-h-[420px] divide-y divide-line/60 overflow-y-auto md:hidden">
              {filteredLooks.map((l) => {
                const picked = cart.has(l.id)
                const blocked = !picked && full
                return (
                  <div
                    key={l.id}
                    className={cn('px-4 py-3', picked && 'bg-accent/6', blocked && 'opacity-50')}
                  >
                    <div className="flex items-start gap-2.5">
                      <span className="shrink-0 rounded-md border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-accent">
                        {l.code}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[13px] font-medium text-ink" title={l.name}>
                          {l.name}
                        </div>
                        <div className="truncate font-mono text-[10.5px] text-faint">{l.look_id}</div>
                        <div className="mt-1 flex flex-wrap items-center gap-1">
                          <span className="truncate text-[11px] text-dim">{l.pack_name}</span>
                          {l.is_v2 ? <Badge tone="info">v2</Badge> : <Badge tone="warn">v1</Badge>}
                          {l.grid_enabled ? <Badge tone="good">网格</Badge> : null}
                        </div>
                        <div className="mt-1 text-[11px] leading-relaxed text-dim">{fmtAdjustSummary(l)}</div>
                      </div>
                      <button
                        type="button"
                        className={cn('shrink-0 px-2.5 py-1.5 text-[12px]', picked ? 'btn' : 'btn-primary')}
                        disabled={picked || blocked}
                        onClick={() => addLook(l)}
                      >
                        {picked ? (
                          <>
                            <IconCheck className="h-3.5 w-3.5 text-good" />
                            已选
                          </>
                        ) : (
                          <>
                            <IconPlus className="h-3.5 w-3.5" />
                            加入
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
        </section>

        {/* 右：已选清单 + 包名 */}
        <aside className="w-full shrink-0 space-y-4 xl:w-[380px]">
          <div className="panel overflow-hidden">
            <div className="flex items-center justify-between border-b border-line px-4 py-3">
              <span className="text-[13.5px] font-semibold text-ink">
                已选 Look
                <span className="ml-1.5 font-mono text-[11.5px] text-faint">
                  {count}/{MAX_LOOKS}
                </span>
              </span>
              <button
                type="button"
                className="text-[11.5px] text-dim transition-colors hover:text-bad disabled:cursor-not-allowed disabled:opacity-35"
                onClick={() => cart.clear()}
                disabled={count === 0}
              >
                清空清单
              </button>
            </div>

            <div className="border-b border-line px-4 py-3">
              <div className="mb-2 flex items-center justify-between text-[11.5px]">
                <span className="text-dim">包容量（槽位顺序 = 相机内顺序）</span>
                <span className={cn('font-mono font-semibold', full ? 'text-good' : 'text-accent')}>
                  {count} / {MAX_LOOKS}
                </span>
              </div>
              <ProgressBar value={(count / MAX_LOOKS) * 100} tone={full ? 'good' : 'accent'} />
            </div>

            {count === 0 ? (
              <EmptyState
                icon={IconLayers}
                title="还没有选择 Look"
                desc="从左侧列表点击「加入」，可拖动或上下移动调整顺序"
                className="py-10"
              />
            ) : (
              <div className="max-h-[300px] overflow-auto p-2 sm:max-h-[360px]">
                <div className="space-y-1.5">
                  {cart.items.map((it, idx) => (
                    <div
                      key={it.id}
                      draggable
                      onDragStart={(e) => {
                        setDragIndex(idx)
                        e.dataTransfer.effectAllowed = 'move'
                      }}
                      onDragOver={(e) => {
                        e.preventDefault()
                        if (overIndex !== idx) setOverIndex(idx)
                      }}
                      onDrop={(e) => {
                        e.preventDefault()
                        if (dragIndex !== null && dragIndex !== idx) cart.moveTo(dragIndex, idx)
                        setDragIndex(null)
                        setOverIndex(null)
                      }}
                      onDragEnd={() => {
                        setDragIndex(null)
                        setOverIndex(null)
                      }}
                      className={cn(
                        'group flex items-center gap-2 rounded-lg border border-line bg-panel2/60 px-2 py-2 transition-all',
                        dragIndex === idx && 'opacity-40',
                        overIndex === idx && dragIndex !== null && dragIndex !== idx && 'border-accent/70 bg-accent/8',
                      )}
                    >
                      <span className="cursor-grab text-faint transition-colors group-hover:text-dim active:cursor-grabbing" title="拖动排序">
                        <IconGrip className="h-4 w-4" />
                      </span>
                      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-panel3 font-mono text-[10.5px] text-dim">
                        {idx + 1}
                      </span>
                      <span className="w-10 shrink-0 font-mono text-[11px] font-semibold text-accent">
                        {it.code}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[12.5px] text-ink" title={it.name}>
                          {it.name}
                        </div>
                        <div className="truncate text-[10.5px] text-faint" title={it.pack_name}>
                          {it.pack_name}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-0.5">
                        <button
                          type="button"
                          className="rounded p-1 text-faint transition-colors hover:bg-panel3 hover:text-ink disabled:opacity-25"
                          onClick={() => cart.move(idx, -1)}
                          disabled={idx === 0}
                          aria-label="上移"
                        >
                          <IconArrowUp className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          className="rounded p-1 text-faint transition-colors hover:bg-panel3 hover:text-ink disabled:opacity-25"
                          onClick={() => cart.move(idx, 1)}
                          disabled={idx === count - 1}
                          aria-label="下移"
                        >
                          <IconArrowDown className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          className="rounded p-1 text-faint transition-colors hover:bg-panel3 hover:text-bad"
                          onClick={() => cart.remove(it.id)}
                          aria-label={`移除 ${it.name}`}
                        >
                          <IconX className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="panel p-4">
            <label className="block">
              <span className="mb-1.5 block text-[12.5px] font-medium text-dim">输出包名</span>
              <div className="relative">
                <input
                  className={cn('field pr-12 font-mono', showNameErr && 'border-bad/70 focus:border-bad focus:ring-bad/15')}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  onBlur={() => setNameTouched(true)}
                  placeholder="my_look_pack"
                  spellCheck={false}
                  autoComplete="off"
                />
                <span className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 font-mono text-[12px] text-faint">
                  .bin
                </span>
              </div>
            </label>
            {showNameErr ? (
              <p className="mt-1.5 flex items-start gap-1 text-[11.5px] text-bad">
                <IconAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                {nameErr}
              </p>
            ) : (
              <p className="mt-1.5 text-[11px] leading-relaxed text-faint">
                1–56 位，仅字母、数字、点、下划线、连字符。
              </p>
            )}

            <div className="mt-3">
              <span className="mb-1.5 block text-[12.5px] font-medium text-dim">输出格式</span>
              <div className="grid grid-cols-2 gap-2">
                {[
                  { v: 2, label: 'v2（默认）', desc: '含 coef24 动态色度，当前相机生态' },
                  { v: 1, label: 'v1 兼容', desc: '2156 B/条，社区旧版壳与工具' },
                ].map((opt) => (
                  <button
                    key={opt.v}
                    type="button"
                    className={cn(
                      'rounded-lg border px-2.5 py-2 text-left transition-colors',
                      outputVersion === opt.v
                        ? 'border-accent/60 bg-accent/10'
                        : 'border-line bg-bg/40 hover:border-line2',
                    )}
                    onClick={() => setOutputVersion(opt.v)}
                  >
                    <span className={cn('block text-[12px] font-medium', outputVersion === opt.v ? 'text-accent' : 'text-ink')}>
                      {opt.label}
                    </span>
                    <span className="mt-0.5 block text-[10.5px] leading-snug text-faint">{opt.desc}</span>
                  </button>
                ))}
              </div>
              {outputVersion === 1 ? (
                <p className="mt-1.5 text-[10.5px] leading-relaxed text-warn">
                  v1 兼容包会丢弃 coef24 动态色度，仅建议用于旧插件或社区工具。
                </p>
              ) : null}
            </div>

            {buildError ? (
              <Notice tone="bad" className="mt-3">
                {buildError}
              </Notice>
            ) : null}

            <button
              type="button"
              className="btn-primary mt-4 w-full py-2.5"
              onClick={build}
              disabled={!canBuild}
            >
              {building ? <Spinner className="h-4 w-4" /> : <IconLayers className="h-4 w-4" />}
              {building ? '正在生成…' : `生成 v${outputVersion} 包${count ? `（${count} 个 Look）` : ''}`}
            </button>
            {!count ? (
              <p className="mt-2 text-center text-[11px] text-faint">至少添加 1 个 Look 后可生成</p>
            ) : null}
          </div>
        </aside>
      </div>

      {/* 生成结果 */}
      {result ? (
        <div className="panel anim-pop mt-4 overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line bg-good/5 px-4 py-3.5">
            <div className="flex min-w-0 items-center gap-3">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-good/35 bg-good/12 text-good">
                <IconCheck className="h-4.5 w-4.5" />
              </div>
              <div className="min-w-0">
                <div className="truncate text-[13.5px] font-semibold text-ink">
                  已生成 {result.pack.name}.bin（v{result.bundle.version}）
                  {result.duplicate ? (
                    <span className="ml-2 font-normal text-warn">内容与已有包相同，已复用现有条目</span>
                  ) : null}
                </div>
                <div className="mt-0.5 text-[11.5px] text-dim">
                  已自动存入素材库（来源：组包生成），可直接下载或推送到相机
                </div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <a
                className="btn-primary"
                href={result.download_url}
                download={`${result.pack.name}.bin`}
              >
                <IconDownload className="h-4 w-4" />
                下载 .bin
              </a>
              <button
                type="button"
                className="btn"
                onClick={pushToCamera}
                disabled={Boolean(pushing && pushing.tone === 'info')}
              >
                {pushing && pushing.tone === 'info' ? (
                  <Spinner className="h-3.5 w-3.5" />
                ) : (
                  <IconCamera className="h-3.5 w-3.5" />
                )}
                推送到相机
              </button>
            </div>
          </div>

          <div className="space-y-3 p-4">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
              <MetaCell label="格式版本" value={`v${result.bundle.version}`} />
              <MetaCell label="Look 数" value={`${result.bundle.count} / ${MAX_LOOKS}`} />
              <MetaCell label="文件大小" value={fmtSize(result.bundle.size)} />
              <MetaCell label="digest" value={result.bundle.digest} mono />
              <MetaCell label="md5" value={`${result.bundle.md5.slice(0, 16)}…`} mono title={result.bundle.md5} />
            </div>

            <div>
              <div className="mb-1.5 text-[11.5px] font-medium text-faint">槽位顺序</div>
              <div className="flex flex-wrap gap-1.5">
                {result.bundle.looks.map((l) => (
                  <span
                    key={l.slot}
                    className="inline-flex items-center gap-1.5 rounded-md border border-line2 bg-panel2 px-2 py-1 text-[11.5px] text-dim"
                  >
                    <span className="font-mono text-faint">{l.slot}.</span>
                    <span className="font-mono font-semibold text-accent">{l.code}</span>
                    <span className="text-ink">{l.name}</span>
                  </span>
                ))}
              </div>
            </div>

            {pushing ? (
              <div className="rounded-lg border border-line bg-bg/40 px-3.5 py-3">
                <ProgressBar
                  value={pushing.progress}
                  tone={pushing.tone === 'bad' ? 'bad' : pushing.tone === 'good' ? 'good' : 'accent'}
                />
                <div
                  className={cn(
                    'mt-2 text-[12px]',
                    pushing.tone === 'good' && 'text-good',
                    pushing.tone === 'bad' && 'text-bad',
                    pushing.tone === 'info' && 'text-dim',
                    pushing.tone === 'muted' && 'text-faint',
                  )}
                >
                  {pushing.message}
                </div>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  )
}

function MetaCell({ label, value, mono = false, title }) {
  return (
    <div className="rounded-lg border border-line bg-bg/40 px-3 py-2.5">
      <div className="text-[10.5px] font-medium tracking-wide text-faint">{label}</div>
      <div
        className={cn('mt-1 truncate text-[13px] font-medium text-ink', mono && 'font-mono text-[12px]')}
        title={title || String(value)}
      >
        {value}
      </div>
    </div>
  )
}

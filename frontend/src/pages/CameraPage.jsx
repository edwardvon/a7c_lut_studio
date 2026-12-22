import { useRef, useState } from 'react'
import { apiFetch, camApi, camErrText, pushPackToCamera } from '../api.js'
import { useCamera } from '../context/CameraContext.jsx'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import {
  fmtAdjustValue,
  fmtSize,
  packNameError,
  cn,
  hasNonAsciiPackName,
  suggestAsciiPackName,
} from '../utils.js'
import CameraConnectForm from '../components/CameraConnectForm.jsx'
import PackPushRenameModal from '../components/PackPushRenameModal.jsx'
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
  IconCamera,
  IconEye,
  IconInfo,
  IconLibrary,
  IconRefresh,
  IconTrash,
  IconUpload,
} from '../components/Icons.jsx'

export default function CameraPage() {
  const cam = useCamera()
  const confirm = useConfirm()
  const toast = useToast()
  const [refreshing, setRefreshing] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState('')
  const [upload, setUpload] = useState(null)
  const [deleting, setDeleting] = useState('')
  const [libPickerOpen, setLibPickerOpen] = useState(false)
  const [libPacks, setLibPacks] = useState([])
  const [libLoading, setLibLoading] = useState(false)
  const [libError, setLibError] = useState('')
  const [libQuery, setLibQuery] = useState('')
  const [renamePush, setRenamePush] = useState(null)
  const fileRef = useRef(null)

  const doRefresh = async () => {
    setRefreshing(true)
    const res = await cam.refresh()
    setRefreshing(false)
    if (res.ok) toast.success('已刷新相机状态与包列表')
    else toast.error(res.error || '刷新失败')
  }

  const openDetail = async (pack) => {
    setDetailLoading(pack.name)
    try {
      const d = await camApi(cam.base, cam.config.token, 'GET', `/api/v1/packs/${encodeURIComponent(pack.name)}`)
      setDetail(d.pack)
    } catch (e) {
      toast.error(camErrText(e))
    } finally {
      setDetailLoading('')
    }
  }

  const deletePack = async (pack) => {
    const activeWarn = pack.active
      ? '注意：这是当前正在使用的包，删除后会按规则回落到其它包（写 look.conf）。'
      : ''
    const ok = await confirm({
      title: `删除相机包「${pack.name}」？`,
      message: '将从相机 SD 卡删除该包，连同机身同名缓存一并删除。',
      details: activeWarn || null,
      confirmText: '从相机删除',
      danger: true,
    })
    if (!ok) return
    setDeleting(pack.name)
    try {
      const d = await camApi(cam.base, cam.config.token, 'DELETE', `/api/v1/packs/${encodeURIComponent(pack.name)}`)
      let msg = `已删除 ${d.deleted}`
      if (d.was_active) {
        msg += d.fallback ? `；活动包已回落到 ${d.fallback}` : '；已无剩余包，已写空 look.conf'
        if (!d.fallback_ok) msg += '（回落失败，请在相机端检查）'
      }
      toast.success(msg)
      if (detail?.name === pack.name) setDetail(null)
      await cam.refresh()
    } catch (e) {
      toast.error(camErrText(e))
    } finally {
      setDeleting('')
    }
  }

  const uploadPayload = async ({ name, blob, size, renamedFrom = '', skipRenamePrompt = false }) => {
    if (!/\.bin$/i.test(name)) {
      toast.error('只接受 .bin 文件')
      return
    }
    const stem = name.slice(0, -4)
    const nameErr = packNameError(stem)
    if (nameErr) {
      if (!skipRenamePrompt && hasNonAsciiPackName(stem)) {
        setRenamePush({
          original: stem,
          suggested: suggestAsciiPackName(stem),
          payload: { name, blob, size },
        })
        return
      }
      toast.error(`包名不合法：${nameErr}`)
      return
    }
    if (size > 65536) {
      toast.error('文件超过 64 KB 上限')
      return
    }
    setUpload({
      fileName: renamedFrom ? `${renamedFrom} → ${stem}.bin` : name,
      size,
      progress: 0,
      message: '准备上传…',
      tone: 'info',
    })
    const onProgress = (frac) => {
      const pct = Math.round(frac * 100)
      setUpload((s) => (s ? { ...s, progress: pct, message: `上传中 ${pct}%` } : s))
    }
    try {
      let data
      try {
        data = await pushPackToCamera({
          base: cam.base,
          token: cam.config.token,
          name: stem,
          blob,
          onProgress,
        })
      } catch (e) {
        if (e.code !== 'exists') throw e
        const ok = await confirm({
          title: `覆盖同名包「${stem}」？`,
          message: '相机 SD 卡上已存在同名包，确认覆盖为这份文件？',
          confirmText: '覆盖上传',
          danger: true,
        })
        if (!ok) {
          setUpload((s) => (s ? { ...s, message: '已取消覆盖', tone: 'muted', progress: 0 } : s))
          return
        }
        data = await pushPackToCamera({
          base: cam.base,
          token: cam.config.token,
          name: stem,
          blob,
          overwrite: true,
          onProgress,
        })
      }
      const pack = data.pack || {}
      const label = pack.name || stem
      const renameNote = renamedFrom ? '；仅改推送名，素材库原名称未变' : ''
      setUpload((s) => ({
        ...s,
        fileName: renamedFrom ? `${renamedFrom} → ${name}` : name,
        progress: 100,
        tone: 'good',
        message: `${data.overwritten ? '已覆盖' : '上传成功'} ${label}（v${pack.version ?? '?'}，${pack.count ?? '?'} looks${renameNote}）`,
      }))
      toast.success(`已上传 ${label} 到相机${renameNote}`)
      await cam.refresh()
    } catch (e) {
      const msg = camErrText(e)
      setUpload((s) => (s ? { ...s, message: msg, tone: 'bad' } : s))
      toast.error(msg)
    }
  }

  const uploadFile = (file) => {
    if (!file) return
    return uploadPayload({ name: file.name, blob: file, size: file.size })
  }

  const openLibraryPicker = async () => {
    setLibPickerOpen(true)
    setLibQuery('')
    setLibError('')
    setLibLoading(true)
    try {
      const d = await apiFetch('/api/library/packs')
      setLibPacks(d.packs || [])
    } catch (e) {
      setLibError(e.message || '加载素材库失败')
    } finally {
      setLibLoading(false)
    }
  }

  const uploadFromLibrary = async (pack) => {
    setLibPickerOpen(false)
    const fname = pack.filename && /\.bin$/i.test(pack.filename) ? pack.filename : `${pack.name}.bin`
    if (pack.size > 65536) {
      toast.error('包超过 64 KB 上限')
      return
    }
    setUpload({ fileName: fname, size: pack.size, progress: 0, message: '正在从素材库读取包…', tone: 'info' })
    try {
      const resp = await fetch(`/api/library/packs/${pack.id}/download`, { cache: 'no-store' })
      if (!resp.ok) throw new Error(`读取素材库包失败 (${resp.status})`)
      const blob = await resp.blob()
      await uploadPayload({ name: fname, blob, size: blob.size })
    } catch (e) {
      const msg = e.message || '读取素材库包失败'
      setUpload((s) => ({
        ...(s || { fileName: fname, size: pack.size }),
        progress: 0,
        message: msg,
        tone: 'bad',
      }))
      toast.error(msg)
    }
  }

  // 未连接：展示连接卡片
  if (cam.status !== 'connected') {
    return (
      <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
        <PageHeader title="相机" desc="通过 7790 端口连接相机，管理 SD 卡上的 LUT 包。" />
        <div className="mx-auto mt-6 w-full max-w-[460px]">
          <div className="panel p-4 sm:p-6">
            <div className="mb-5 flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-accent/30 bg-accent/10 text-accent">
                <IconCamera className="h-5 w-5" />
              </div>
              <div>
                <div className="text-[15px] font-semibold text-ink">连接相机</div>
                <div className="mt-0.5 text-[12px] text-dim">填写相机地址与网页口令后即可读写 SD 卡上的包</div>
              </div>
            </div>
            {cam.status === 'error' && cam.error ? (
              <Notice tone="bad" className="mb-4">
                {cam.error}
              </Notice>
            ) : null}
            <CameraConnectForm autoFocus onConnected={() => toast.success('相机已连接')} />
          </div>
          <div className="mt-4 flex items-start gap-2 rounded-xl border border-line bg-panel/50 px-4 py-3 text-[12px] leading-relaxed text-faint">
            <IconInfo className="mt-0.5 h-4 w-4 shrink-0" />
            <span>
              口令显示在相机屏「LUT 管理 → 网页」页面。平台只在连接与读写包时访问相机，不会修改相机固件或设置。
            </span>
          </div>
        </div>
      </div>
    )
  }

  const info = cam.info || {}

  return (
    <div className="mx-auto max-w-[1600px] p-3 sm:p-6">
      <PageHeader
        title="相机"
        desc="通过 7790 端口管理 SD 卡上的 LUT 包；仅在此页执行上传或删除时才会改动相机。"
      >
        <button type="button" className="btn" onClick={doRefresh} disabled={refreshing}>
          <IconRefresh className={cn('h-3.5 w-3.5', refreshing && 'animate-spin')} />
          刷新
        </button>
        <button type="button" className="btn" onClick={() => cam.disconnect()}>
          断开连接
        </button>
      </PageHeader>

      {/* 状态卡片 */}
      <div className="mb-3 grid grid-cols-2 gap-2 sm:mb-4 sm:gap-3 xl:grid-cols-4">
        <StatusCard
          label="连接地址"
          value={`${cam.config.ip}:${cam.config.port}`}
          sub={info.dir ? `目录 ${info.dir}` : '已通过口令校验'}
          tone="good"
        />
        <StatusCard
          label="SD 卡"
          value={info.sd_mounted ? '已挂载' : '未挂载'}
          sub={info.sd_mounted ? '可读写 LUT 包' : '请检查相机 SD 卡'}
          tone={info.sd_mounted ? 'good' : 'bad'}
        />
        <StatusCard
          label="当前使用"
          value={cam.active || '未指定'}
          sub={cam.active ? '相机正在加载该包' : '可在相机端或上传后启用'}
          tone={cam.active ? 'accent' : 'default'}
        />
        <StatusCard
          label="网页资源"
          value={info.web_assets ? '完整' : '缺失'}
          sub={info.web_assets ? '相机端网页资源齐全' : '不影响本平台使用'}
          tone={info.web_assets ? 'good' : 'warn'}
        />
      </div>

      {!info.sd_mounted ? (
        <Notice tone="warn" className="mb-4">
          SD 卡未挂载，暂时无法读写 LUT 包。请检查相机 SD 卡后点击「刷新」。
        </Notice>
      ) : null}
      {!info.web_assets ? (
        <Notice tone="info" className="mb-4">
          SD 卡 B:/7CM/WEB/ 缺少 INDEX.HTM / APP.JS / STYLE.CSS（仅影响相机端网页，不影响本平台）。
        </Notice>
      ) : null}

      {/* 上传 */}
      <div className="panel mb-3 p-3 sm:mb-4 sm:p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-[13.5px] font-semibold text-ink">上传包到相机</div>
            <div className="mt-0.5 text-[12px] text-dim">
              支持 .bin 包（≤ 64 KB），可直接从素材库选已有包；同名包会先确认再覆盖。
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              className="btn-primary"
              onClick={openLibraryPicker}
              disabled={Boolean(upload && upload.tone === 'info')}
              title="从本机素材库选择已有包并直接上传到相机"
            >
              <IconLibrary className="h-3.5 w-3.5" />
              从素材库选择
            </button>
            <button type="button" className="btn" onClick={() => fileRef.current?.click()}>
              <IconUpload className="h-3.5 w-3.5" />
              选择 .bin 文件
            </button>
          </div>
          <input
            ref={fileRef}
            type="file"
            accept=".bin"
            className="hidden"
            onChange={(e) => {
              uploadFile(e.target.files?.[0])
              e.target.value = ''
            }}
          />
        </div>

        <DropSurface onFiles={(files) => uploadFile(files[0])}>
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="flex w-full flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed border-line2 bg-bg/40 px-4 py-5 text-center transition-colors hover:border-accent/45 hover:bg-panel2/50"
          >
            <IconUpload className="h-5 w-5 text-faint" />
            <span className="text-[12.5px] text-dim">拖入 .bin 包到此处，或点击选择文件</span>
          </button>
        </DropSurface>

        {upload ? (
          <div className="mt-3 rounded-lg border border-line bg-bg/40 px-3.5 py-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <span className="truncate text-[12.5px] text-ink" title={upload.fileName}>
                {upload.fileName}
                {upload.size ? <span className="ml-1.5 text-[11px] text-faint">{fmtSize(upload.size)}</span> : null}
              </span>
              <button
                type="button"
                className="text-[11.5px] text-faint hover:text-ink"
                onClick={() => setUpload(null)}
              >
                关闭
              </button>
            </div>
            <ProgressBar
              value={upload.progress}
              tone={upload.tone === 'bad' ? 'bad' : upload.tone === 'good' ? 'good' : 'accent'}
            />
            <div
              className={cn(
                'mt-2 text-[12px]',
                upload.tone === 'good' && 'text-good',
                upload.tone === 'bad' && 'text-bad',
                upload.tone === 'info' && 'text-dim',
                upload.tone === 'muted' && 'text-faint',
              )}
            >
              {upload.message}
            </div>
          </div>
        ) : null}
      </div>

      {/* 包列表 */}
      <div className="panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <div className="flex items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink">SD 卡上的包</span>
            <Badge tone="default">{cam.packs.length}</Badge>
            {cam.active ? <Badge tone="accent">当前：{cam.active}</Badge> : null}
          </div>
          <span className="text-[11.5px] text-faint">仅显示 / 管理包，启用或切换由相机端决定</span>
        </div>

        {cam.packs.length === 0 ? (
          <EmptyState
            icon={IconCamera}
            title="SD 卡上还没有 LUT 包"
            desc="可以在上方上传 .bin 包，或到「组包」生成后直接推送到相机。"
          />
        ) : (
          <>
          <div className="hidden overflow-x-auto sm:block">
            <table className="w-full text-left text-[12.5px]">
              <thead className="bg-panel2/60 text-[11.5px] text-faint">
                <tr>
                  <th className="px-4 py-2.5 font-medium">包名</th>
                  <th className="px-3 py-2.5 font-medium">大小</th>
                  <th className="px-3 py-2.5 font-medium">版本</th>
                  <th className="px-3 py-2.5 font-medium">Look 数</th>
                  <th className="px-3 py-2.5 font-medium">状态</th>
                  <th className="px-4 py-2.5 text-right font-medium">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {cam.packs.map((p) => (
                  <tr key={p.name} className={cn('transition-colors hover:bg-panel2/40', !p.valid && 'opacity-75')}>
                    <td className="px-4 py-2.5">
                      <span className="font-mono text-[12px] text-ink">{p.name}</span>
                    </td>
                    <td className="px-3 py-2.5 text-dim">{fmtSize(p.size)}</td>
                    <td className="px-3 py-2.5 text-dim">{p.valid ? `v${p.version}` : '-'}</td>
                    <td className="px-3 py-2.5 text-dim">{p.valid ? p.count : '-'}</td>
                    <td className="px-3 py-2.5">
                      <div className="flex flex-wrap items-center gap-1">
                        {p.valid ? (
                          <Badge tone="good">有效</Badge>
                        ) : (
                          <Badge tone="bad">无效：{p.error || 'bad_pack'}</Badge>
                        )}
                        {p.active ? <Badge tone="accent">当前使用</Badge> : null}
                        {p.valid && p.version === 1 ? <Badge tone="warn">旧版 v1</Badge> : null}
                      </div>
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex items-center justify-end gap-1.5">
                        <button
                          type="button"
                          className="btn px-2 py-1 text-[12px]"
                          onClick={() => openDetail(p)}
                          disabled={detailLoading === p.name}
                        >
                          {detailLoading === p.name ? <Spinner className="h-3 w-3" /> : <IconEye className="h-3.5 w-3.5" />}
                          详情
                        </button>
                        <button
                          type="button"
                          className="btn-danger px-2 py-1 text-[12px]"
                          onClick={() => deletePack(p)}
                          disabled={deleting === p.name}
                        >
                          {deleting === p.name ? <Spinner className="h-3 w-3" /> : <IconTrash className="h-3.5 w-3.5" />}
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* 移动端：包卡片列表 */}
          <div className="divide-y divide-line/70 sm:hidden">
            {cam.packs.map((p) => (
              <div key={p.name} className={cn('px-4 py-3', !p.valid && 'opacity-75')}>
                <span className="block break-all font-mono text-[12px] text-ink">{p.name}</span>
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                  {p.valid ? (
                    <Badge tone="good">有效</Badge>
                  ) : (
                    <Badge tone="bad">无效：{p.error || 'bad_pack'}</Badge>
                  )}
                  {p.active ? <Badge tone="accent">当前使用</Badge> : null}
                  {p.valid && p.version === 1 ? <Badge tone="warn">旧版 v1</Badge> : null}
                </div>
                <div className="mt-1.5 text-[11.5px] text-faint">
                  {fmtSize(p.size)}
                  {p.valid ? ` · v${p.version} · ${p.count} looks` : ''}
                </div>
                <div className="mt-2.5 flex items-center gap-1.5">
                  <button
                    type="button"
                    className="btn flex-1 px-2 py-1.5 text-[12px]"
                    onClick={() => openDetail(p)}
                    disabled={detailLoading === p.name}
                  >
                    {detailLoading === p.name ? <Spinner className="h-3 w-3" /> : <IconEye className="h-3.5 w-3.5" />}
                    详情
                  </button>
                  <button
                    type="button"
                    className="btn-danger flex-1 px-2 py-1.5 text-[12px]"
                    onClick={() => deletePack(p)}
                    disabled={deleting === p.name}
                  >
                    {deleting === p.name ? <Spinner className="h-3 w-3" /> : <IconTrash className="h-3.5 w-3.5" />}
                    删除
                  </button>
                </div>
              </div>
            ))}
          </div>
          </>
        )}
      </div>

      <PackPushRenameModal
        open={Boolean(renamePush)}
        originalName={renamePush?.original || ''}
        initialName={renamePush?.suggested || ''}
        onCancel={() => {
          setRenamePush(null)
          setUpload((s) => (s ? { ...s, progress: 0, message: '已取消上传（素材库名称未修改）', tone: 'muted' } : s))
        }}
        onConfirm={(pushName) => {
          const pending = renamePush
          setRenamePush(null)
          if (!pending) return
          uploadPayload({
            ...pending.payload,
            name: `${pushName}.bin`,
            renamedFrom: pending.original,
            skipRenamePrompt: true,
          })
        }}
      />

      {/* 从素材库选择包 */}
      <Modal
        open={libPickerOpen}
        onClose={() => setLibPickerOpen(false)}
        title="从素材库选择包"
        subtitle="选择本机素材库中已有的包，直接上传到相机（无需先下载到本地）"
        size="lg"
        footer={
          <button type="button" className="btn" onClick={() => setLibPickerOpen(false)}>
            关闭
          </button>
        }
      >
        <div className="space-y-3">
          <SearchInput value={libQuery} onChange={setLibQuery} placeholder="搜索包名 / 文件名" />

          {libLoading ? (
            <div className="flex items-center justify-center gap-2 px-4 py-10 text-[12.5px] text-dim">
              <Spinner className="h-4 w-4 text-accent" />
              正在加载素材库…
            </div>
          ) : libError ? (
            <Notice
              tone="bad"
              action={
                <button type="button" className="btn shrink-0 px-2.5 py-1 text-[12px]" onClick={openLibraryPicker}>
                  重试
                </button>
              }
            >
              加载素材库失败：{libError}
            </Notice>
          ) : (
            (() => {
              const q = libQuery.trim().toLowerCase()
              const rows = (q
                ? libPacks.filter((p) =>
                    [p.name, p.filename, p.digest].some((v) => String(v || '').toLowerCase().includes(q)),
                  )
                : libPacks)
              if (rows.length === 0) {
                return (
                  <EmptyState
                    icon={IconLibrary}
                    title={libPacks.length === 0 ? '素材库为空' : '没有匹配的包'}
                    desc={libPacks.length === 0 ? '先在「素材库」导入或组包生成 LUT 包' : '换个关键词试试'}
                    className="py-10"
                  />
                )
              }
              const uploading = Boolean(upload && upload.tone === 'info')
              return (
                <div className="max-h-[420px] space-y-1.5 overflow-y-auto pr-1">
                  {rows.map((p) => {
                    const inCam = cam.packs.some((cp) => cp.name === p.name)
                    return (
                      <div
                        key={p.id}
                        className="flex items-center gap-3 rounded-lg border border-line bg-panel2/40 px-3 py-2.5 transition-colors hover:border-accent/40"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate font-mono text-[12.5px] text-ink" title={p.filename || p.name}>
                              {p.filename || `${p.name}.bin`}
                            </span>
                            <Badge tone={p.source === 'built' ? 'info' : 'default'}>
                              {p.source === 'built' ? '组包生成' : '导入'}
                            </Badge>
                            <Badge tone="default">v{p.version}</Badge>
                            <Badge tone="accent">{p.look_count} Looks</Badge>
                            {inCam ? <Badge tone="warn">相机已有同名包</Badge> : null}
                          </div>
                          <div className="mt-1 text-[11px] text-faint">
                            {fmtSize(p.size)} · {p.created_at}
                          </div>
                        </div>
                        <button
                          type="button"
                          className="btn-primary shrink-0 px-2.5 py-1.5 text-[12px]"
                          onClick={() => uploadFromLibrary(p)}
                        >
                          <IconUpload className="h-3.5 w-3.5" />
                          上传到相机
                        </button>
                      </div>
                    )
                  })}
                </div>
              )
            })()
          )}
          <p className="text-[11px] leading-relaxed text-faint">
            上传时会先读取素材库中的包并校验文件名；若相机 SD 卡已有同名包，会先弹窗确认再覆盖。
          </p>
        </div>
      </Modal>

      {/* 包详情弹窗 */}
      <Modal
        open={Boolean(detail)}
        onClose={() => setDetail(null)}
        title={detail ? `相机包详情 · ${detail.name}` : ''}
        subtitle="来自相机 SD 卡的实时解析结果"
        size="xl"
      >
        {detail ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge tone={detail.valid ? 'good' : 'bad'}>
                {detail.valid ? '校验通过' : `校验失败：${detail.error || 'bad_pack'}`}
              </Badge>
              <Badge tone="default">大小 {fmtSize(detail.size)}</Badge>
              {detail.valid ? <Badge tone="default">版本 v{detail.version}</Badge> : null}
              {detail.valid ? <Badge tone="default">Look {detail.count}</Badge> : null}
              {detail.active ? <Badge tone="accent">当前使用</Badge> : null}
            </div>

            {detail.valid ? (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="w-full text-left text-[12px]">
                  <thead className="bg-panel2/70 text-[11px] text-faint">
                    <tr>
                      <th className="px-2.5 py-2 font-medium">#</th>
                      <th className="px-2.5 py-2 font-medium">短码</th>
                      <th className="px-2.5 py-2 font-medium">名称</th>
                      <th className="px-2.5 py-2 font-medium">ID</th>
                      <th className="px-2.5 py-2 font-medium">反差 / 饱和 / 高光 / 阴影</th>
                      <th className="px-2.5 py-2 font-medium">淡化</th>
                      <th className="px-2.5 py-2 font-medium">强度</th>
                      <th className="px-2.5 py-2 font-medium">网格</th>
                      <th className="px-2.5 py-2 font-medium">coef24</th>
                      <th className="px-2.5 py-2 font-medium">v2</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line/70">
                    {(detail.looks || []).map((l, idx) => {
                      const a = l.adjust || {}
                      return (
                        <tr key={`${l.id}-${idx}`} className="hover:bg-panel2/40">
                          <td className="px-2.5 py-2 text-faint">{idx + 1}</td>
                          <td className="px-2.5 py-2 font-mono text-accent">{l.code || '-'}</td>
                          <td className="px-2.5 py-2 text-ink">{l.name || '-'}</td>
                          <td className="px-2.5 py-2 font-mono text-[11px] text-dim">{l.id || '-'}</td>
                          <td className="px-2.5 py-2 font-mono text-[11px] text-dim">
                            {[a.contrast, a.saturation, a.highlights, a.shadows]
                              .map((v) => (v > 0 ? `+${v}` : v))
                              .join(' / ')}
                          </td>
                          <td className="px-2.5 py-2 text-dim">{a.fade}</td>
                          <td className="px-2.5 py-2 text-dim">{fmtAdjustValue('strength10', a.strength10)}</td>
                          <td className="px-2.5 py-2 text-dim">{l.grid ? '是' : '否'}</td>
                          <td className="px-2.5 py-2 text-dim">{l.coef24 ? '有' : '无'}</td>
                          <td className="px-2.5 py-2 text-dim">{l.v2 ? '是' : '否'}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <Notice tone="bad">该包未通过校验，无法展示 Look 列表。</Notice>
            )}
          </div>
        ) : null}
      </Modal>
    </div>
  )
}

function StatusCard({ label, value, sub, tone = 'default' }) {
  const dot = {
    good: 'bg-good',
    bad: 'bg-bad',
    warn: 'bg-warn',
    accent: 'bg-accent',
    default: 'bg-faint',
  }[tone]
  return (
    <div className="panel px-3 py-3 sm:px-4 sm:py-3.5">
      <div className="text-[11px] font-medium tracking-wide text-faint">{label}</div>
      <div className="mt-1.5 flex items-center gap-2">
        <span className={cn('h-2 w-2 shrink-0 rounded-full', dot)} />
        <span className="truncate text-[13.5px] font-semibold text-ink sm:text-[15px]" title={value}>
          {value}
        </span>
      </div>
      <div className="mt-1 truncate text-[11.5px] text-faint" title={sub}>
        {sub}
      </div>
    </div>
  )
}

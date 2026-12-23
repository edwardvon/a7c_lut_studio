import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  studioApproveDraft,
  studioCopyDraft,
  studioEvaluateDraft,
  studioGetDraft,
  studioPatchDraft,
} from '../api.js'
import { useConfirm } from '../context/ConfirmContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import { Badge, Notice, Spinner } from '../components/ui.jsx'
import {
  IconChevronLeft,
  IconCircleCheck,
  IconCopy,
  IconDownload,
  IconMenu,
} from '../components/Icons.jsx'
import { cn } from '../utils.js'

function byteLen(text) {
  return new TextEncoder().encode(String(text || '')).length
}

function validateMeta(meta) {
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

export default function LookApprovePage({ onOpenNav } = {}) {
  const { draftId } = useParams()
  const navigate = useNavigate()
  const toast = useToast()
  const confirm = useConfirm()
  const [draft, setDraft] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [meta, setMeta] = useState({ look_name: '', look_id: '', revision: 1 })
  const [metaError, setMetaError] = useState('')
  const [approving, setApproving] = useState(false)
  const [evaluating, setEvaluating] = useState(false)
  const [copying, setCopying] = useState(false)

  useEffect(() => {
    let alive = true
    setLoading(true)
    setLoadError('')
    ;(async () => {
      try {
        const res = await studioGetDraft(draftId)
        if (!alive) return
        const d = res.draft
        if (!d || d?.source?.format !== 'look') {
          setLoadError('该草稿不是 Look 微调草稿')
          return
        }
        setDraft(d)
        const m = {
          look_name: d.meta?.look_name || '',
          look_id: d.meta?.look_id || '',
          revision: d.meta?.revision ?? 1,
        }
        setMeta(m)
        setMetaError(d.status === 'approved' ? '' : validateMeta(m))
      } catch (e) {
        if (alive) setLoadError(e.message || '读取草稿失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => { alive = false }
  }, [draftId])

  const locked = draft?.status === 'approved'
  const pack = draft?.result?.pack

  const handleMetaChange = (key, value) => {
    if (locked) return
    const next = { ...meta, [key]: value }
    setMeta(next)
    setMetaError(validateMeta(next))
  }

  const saveMeta = async () => {
    const nextMeta = {
      look_name: meta.look_name,
      look_id: meta.look_id,
      revision: Number(meta.revision),
    }
    const res = await studioPatchDraft(draftId, { meta: nextMeta })
    setDraft(res.draft)
    return res.draft
  }

  const handleApprove = async () => {
    if (!draft || locked) return
    const err = validateMeta(meta)
    if (err) {
      setMetaError(err)
      toast.error(err)
      return
    }
    setApproving(true)
    try {
      await saveMeta()
      let res
      try {
        res = await studioApproveDraft(draftId, {})
      } catch (e) {
        if (e.code !== 'quality_gate') throw e
        const ok = await confirm({
          title: '烘焙质量门禁未通过',
          message: `${e.message || '烘焙精度未通过'}。仍要强制入库吗？记录中会保留该信息。`,
          confirmText: '强制入库',
          danger: true,
        })
        if (!ok) return
        res = await studioApproveDraft(draftId, { force: true })
      }
      setDraft(res.draft)
      toast.success(res.duplicate ? '已关联素材库中的同名包' : '已入库到素材库')
    } catch (e) {
      toast.error(e.message || '入库失败')
    } finally {
      setApproving(false)
    }
  }

  const handleEvaluate = async () => {
    if (!draft) return
    setEvaluating(true)
    try {
      const res = await studioEvaluateDraft(draftId, {})
      setDraft(res.draft)
      const ev = res.evaluation || {}
      toast.success(`AI 评价完成：${ev.verdict || '已生成'}${ev.overall_score ? ` · ${ev.overall_score}` : ''}`)
    } catch (e) {
      toast.error(e.message || 'AI 评价失败')
    } finally {
      setEvaluating(false)
    }
  }

  const handleCopy = async () => {
    if (!draft) return
    setCopying(true)
    try {
      if (!locked) {
        const err = validateMeta(meta)
        if (err) throw new Error(err)
        await saveMeta()
      }
      const res = await studioCopyDraft(draftId)
      toast.success('已复制为新的微调草稿')
      if (res?.draft?.id) navigate(`/studio/look/${res.draft.id}`)
    } catch (e) {
      toast.error(e.message || '复制失败')
    } finally {
      setCopying(false)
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

  if (loadError || !draft) {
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

  return (
    <div className="mx-auto max-w-[1500px] p-3 sm:p-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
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
        <Link to={`/studio/look/${draftId}`} className="btn-ghost -ml-2 shrink-0 px-2 py-1 text-[12px]">
          <IconChevronLeft className="h-4 w-4" />
          返回微调
        </Link>
        <span className="min-w-0 truncate font-mono text-[12.5px] font-medium text-ink" title={draft.source?.filename}>
          {meta.look_name || draft.source?.filename || draftId}
        </span>
        <Badge tone={locked ? 'good' : 'warn'}>{locked ? '已入库' : '待入库'}</Badge>
        <button
          type="button"
          className="btn ml-auto px-2.5 py-1.5 text-[12px]"
          onClick={handleCopy}
          disabled={copying || approving}
        >
          {copying ? <Spinner className="h-3.5 w-3.5" /> : <IconCopy className="h-3.5 w-3.5" />}
          复制草稿
        </button>
      </div>

      <div className="mx-auto w-full max-w-[760px]">
        <section className="panel p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[14px] font-semibold text-ink">入库 Look</span>
            <Badge tone={locked ? 'good' : 'warn'}>{locked ? '已入库' : '待入库'}</Badge>
          </div>

          <div className="mt-4 space-y-3">
            <label className="block space-y-1">
              <span className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="text-dim">机内显示名</span>
                <span className={cn('font-mono text-[10.5px]', byteLen(meta.look_name) > 63 ? 'text-bad' : 'text-faint')}>
                  {byteLen(meta.look_name)} / 63 B
                </span>
              </span>
              <input
                className={cn('field py-1.5', metaError && !meta.look_name?.trim() && 'border-bad/60')}
                value={meta.look_name ?? ''}
                maxLength={80}
                spellCheck={false}
                disabled={locked}
                onChange={(e) => handleMetaChange('look_name', e.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="flex items-center justify-between gap-2 text-[11.5px]">
                <span className="text-dim">唯一 ID</span>
                <span className={cn('font-mono text-[10.5px]', byteLen(meta.look_id) > 31 ? 'text-bad' : 'text-faint')}>
                  {byteLen(meta.look_id)} / 31 B
                </span>
              </span>
              <input
                className="field py-1.5 font-mono text-[12px]"
                value={meta.look_id ?? ''}
                maxLength={40}
                spellCheck={false}
                disabled={locked}
                onChange={(e) => handleMetaChange('look_id', e.target.value)}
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
                onChange={(e) => handleMetaChange('revision', e.target.value === '' ? '' : Number(e.target.value))}
              />
            </label>
          </div>

          {locked && pack ? (
            <div className="mt-4 space-y-3 border-t border-line pt-4">
              <Notice tone="good">
                已入库：Look「{draft.meta?.look_name || meta.look_name || '未命名'}」#{pack.id}
              </Notice>
              <div className="flex flex-wrap gap-2">
                <a className="btn" href={`/api/library/packs/${pack.id}/download`} download>
                  <IconDownload className="h-3.5 w-3.5" />
                  下载 v2 机内包
                </a>
                <a className="btn" href={`/api/library/packs/${pack.id}/download?format=v1`} download>
                  <IconDownload className="h-3.5 w-3.5" />
                  下载 v1 兼容包
                </a>
                <Link to="/library" className="btn-primary">
                  前往素材库
                </Link>
              </div>
            </div>
          ) : (
            <div className="mt-4 space-y-3 border-t border-line pt-4">
              {metaError ? <Notice tone="bad">{metaError}</Notice> : null}
              <div className="rounded-lg border border-line bg-panel2/50 p-3 text-[12px]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-ink">AI 评价</span>
                  {draft.evaluation ? (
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
                {draft.evaluation?.summary ? (
                  <div className="mt-1.5 text-dim">{draft.evaluation.summary}</div>
                ) : null}
                <div className="mt-1.5 text-[11px] text-faint">
                  规范键：{draft.meta?.canonical_key || draft.evaluation?.canonical_key || '入库时自动归一'}
                  （评价仅警告，不阻断入库）
                </div>
              </div>
              <button
                type="button"
                className="btn-primary w-full justify-center py-2"
                disabled={approving || Boolean(metaError)}
                onClick={handleApprove}
              >
                {approving ? <Spinner className="h-3.5 w-3.5" /> : <IconCircleCheck className="h-3.5 w-3.5" />}
                {approving ? '正在入库…' : '确认入库'}
              </button>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}

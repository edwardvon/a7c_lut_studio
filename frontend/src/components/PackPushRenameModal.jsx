import { useEffect, useState } from 'react'
import { Notice, Modal } from './ui.jsx'
import { packNameError } from '../utils.js'

export default function PackPushRenameModal({
  open,
  originalName,
  initialName,
  busy = false,
  onCancel,
  onConfirm,
}) {
  const [name, setName] = useState(initialName || '')
  useEffect(() => {
    if (open) setName(initialName || '')
  }, [open, initialName])

  const trimmed = name.trim()
  const err = packNameError(trimmed)

  return (
    <Modal
      open={open}
      onClose={onCancel}
      busy={busy}
      title="相机暂不支持中文包名"
      subtitle="只需为本次推送改名，不会修改素材库或源文件名称"
      size="sm"
      footer={
        <>
          <button type="button" className="btn" onClick={onCancel} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => onConfirm(trimmed)}
            disabled={busy || Boolean(err)}
          >
            {busy ? '准备上传…' : '使用此推送名'}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <Notice tone="warn">
          检测到包名包含中文或非 ASCII 字符，相机侧暂时只接受字母、数字、点、下划线和连字符。
          改名只作用于本次上传到相机的包名，素材库中的原名称保持不变。
        </Notice>
        <div>
          <div className="mb-1 text-[11.5px] text-faint">原名称</div>
          <div className="rounded-lg border border-line bg-bg/40 px-3 py-2 font-mono text-[12.5px] break-all text-dim">
            {originalName}
          </div>
        </div>
        <div>
          <label className="mb-1 block text-[11.5px] text-faint" htmlFor="push-pack-rename">
            本次推送名（不含 .bin 后缀）
          </label>
          <input
            id="push-pack-rename"
            className="field w-full font-mono"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如 my_style_pack"
            autoFocus
          />
          {err ? (
            <div className="mt-1.5 text-[11.5px] text-bad">{err}</div>
          ) : (
            <div className="mt-1.5 text-[11px] text-faint">
              相机上会显示为 <span className="font-mono text-dim">{trimmed}.bin</span>，原名称不会被改动。
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}

import { useState } from 'react'
import { useCamera } from '../context/CameraContext.jsx'
import { Notice, Spinner } from './ui.jsx'
import { IconEye, IconEyeOff, IconPlug } from './Icons.jsx'

export default function CameraConnectForm({ onConnected, autoFocus = false }) {
  const cam = useCamera()
  const [draft, setDraft] = useState({
    ip: cam.config.ip || '',
    port: cam.config.port || '7790',
    token: cam.config.token || '',
  })
  const [showToken, setShowToken] = useState(false)
  const [error, setError] = useState('')
  const busy = cam.status === 'connecting'

  const setField = (key) => (e) => setDraft((d) => ({ ...d, [key]: e.target.value }))

  const submit = async (e) => {
    e?.preventDefault()
    setError('')
    const res = await cam.connect(draft)
    if (res.ok) {
      onConnected?.()
    } else {
      setError(res.error || '连接失败')
    }
  }

  return (
    <form onSubmit={submit} className="space-y-3.5">
      <div className="grid grid-cols-[1fr_96px] gap-2.5 sm:grid-cols-[1fr_110px]">
        <label className="block">
          <span className="mb-1.5 block text-[12px] font-medium text-dim">相机地址</span>
          <input
            className="field"
            value={draft.ip}
            onChange={setField('ip')}
            placeholder="192.168.1.100"
            autoFocus={autoFocus}
            spellCheck={false}
            autoComplete="off"
          />
        </label>
        <label className="block">
          <span className="mb-1.5 block text-[12px] font-medium text-dim">端口</span>
          <input
            className="field"
            value={draft.port}
            onChange={setField('port')}
            placeholder="7790"
            inputMode="numeric"
            spellCheck={false}
            autoComplete="off"
          />
        </label>
      </div>

      <label className="block">
        <span className="mb-1.5 block text-[12px] font-medium text-dim">访问口令</span>
        <div className="relative">
          <input
            className="field pr-10"
            type={showToken ? 'text' : 'password'}
            value={draft.token}
            onChange={setField('token')}
            placeholder="相机屏「LUT管理 → 网页」页显示的口令"
            spellCheck={false}
            autoComplete="off"
          />
          <button
            type="button"
            className="absolute top-1/2 right-2 -translate-y-1/2 rounded p-1 text-faint hover:text-ink"
            onClick={() => setShowToken((v) => !v)}
            aria-label={showToken ? '隐藏口令' : '显示口令'}
          >
            {showToken ? <IconEyeOff className="h-4 w-4" /> : <IconEye className="h-4 w-4" />}
          </button>
        </div>
      </label>

      {error ? <Notice tone="bad">{error}</Notice> : null}

      <button type="submit" className="btn-primary w-full py-2" disabled={busy}>
        {busy ? <Spinner className="h-4 w-4" /> : <IconPlug className="h-4 w-4" />}
        {busy ? '正在连接…' : '连接相机'}
      </button>

      <p className="text-[11.5px] leading-relaxed text-faint">
        通过相机 7790 端口管理 SD 卡上的 LUT 包。连接信息仅保存在本机浏览器中。
      </p>
    </form>
  )
}

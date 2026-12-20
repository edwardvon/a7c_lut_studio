import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { camApi, camErrText } from '../api.js'

const CameraCtx = createContext(null)

const LS_IP = 'lutpc.cam.ip'
const LS_PORT = 'lutpc.cam.port'
const LS_TOKEN = 'lutpc.cam.token'

function readStorage(key) {
  try {
    return localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function writeStorage(key, value) {
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    /* 忽略 */
  }
}

export function validateCamConfig({ ip, port }) {
  if (!ip || /[\s/\\]/.test(ip)) return '请输入相机 IP（如 192.168.1.100）或主机名'
  if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    return '端口需为 1–65535 的数字（默认 7790）'
  }
  return null
}

export function CameraProvider({ children }) {
  const [config, setConfig] = useState(() => ({
    ip: readStorage(LS_IP),
    port: readStorage(LS_PORT) || '7790',
    token: readStorage(LS_TOKEN),
  }))
  const [status, setStatus] = useState('disconnected')
  const [info, setInfo] = useState(null)
  const [packs, setPacks] = useState([])
  const [active, setActive] = useState('')
  const [error, setError] = useState('')
  const [connectOpen, setConnectOpen] = useState(false)
  const cfgRef = useRef(config)
  cfgRef.current = config
  const statusRef = useRef(status)
  statusRef.current = status

  const saveConfig = useCallback((next) => {
    cfgRef.current = next
    setConfig(next)
    writeStorage(LS_IP, next.ip)
    writeStorage(LS_PORT, next.port)
    writeStorage(LS_TOKEN, next.token)
  }, [])

  const connect = useCallback(
    async (draft) => {
      const raw = draft || cfgRef.current
      const next = {
        ip: String(raw.ip || '').trim(),
        port: String(raw.port || '7790').trim() || '7790',
        token: String(raw.token || '').trim(),
      }
      const invalid = validateCamConfig(next)
      if (invalid) return { ok: false, error: invalid }
      saveConfig(next)
      setStatus('connecting')
      setError('')
      const base = `http://${next.ip}:${next.port}`
      try {
        const infoRes = await camApi(base, next.token, 'GET', '/api/v1/info')
        const packsRes = await camApi(base, next.token, 'GET', '/api/v1/packs')
        setInfo(infoRes)
        setPacks(packsRes.packs || [])
        setActive(packsRes.active || '')
        setStatus('connected')
        return { ok: true }
      } catch (e) {
        const text = camErrText(e)
        setInfo(null)
        setPacks([])
        setActive('')
        setError(text)
        setStatus('error')
        return { ok: false, error: text, code: e.code }
      }
    },
    [saveConfig],
  )

  const refresh = useCallback(async () => {
    const c = cfgRef.current
    if (!c.ip) return { ok: false, error: '未配置相机地址' }
    const base = `http://${c.ip}:${c.port}`
    try {
      const infoRes = await camApi(base, c.token, 'GET', '/api/v1/info')
      const packsRes = await camApi(base, c.token, 'GET', '/api/v1/packs')
      setInfo(infoRes)
      setPacks(packsRes.packs || [])
      setActive(packsRes.active || '')
      setStatus('connected')
      setError('')
      return { ok: true }
    } catch (e) {
      const text = camErrText(e)
      setError(text)
      setStatus('error')
      return { ok: false, error: text, code: e.code }
    }
  }, [])

  const refreshPacks = useCallback(async () => {
    const c = cfgRef.current
    if (!c.ip) return { ok: false }
    const base = `http://${c.ip}:${c.port}`
    try {
      const p = await camApi(base, c.token, 'GET', '/api/v1/packs')
      setPacks(p.packs || [])
      setActive(p.active || '')
      return { ok: true }
    } catch (e) {
      // 连接状态由下次显式刷新/连接处理
      return { ok: false, error: camErrText(e), code: e.code }
    }
  }, [])

  const disconnect = useCallback(() => {
    setStatus('disconnected')
    setInfo(null)
    setPacks([])
    setActive('')
    setError('')
  }, [])

  // 启动时若已保存地址则静默尝试重连
  useEffect(() => {
    const savedIp = readStorage(LS_IP)
    if (savedIp) connect()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const value = useMemo(
    () => ({
      config,
      status,
      info,
      packs,
      active,
      error,
      connectOpen,
      setConnectOpen,
      base: `http://${config.ip}:${config.port}`,
      connect,
      refresh,
      refreshPacks,
      disconnect,
      setPacks,
      setActive,
    }),
    [config, status, info, packs, active, error, connectOpen, connect, refresh, refreshPacks, disconnect],
  )

  return <CameraCtx.Provider value={value}>{children}</CameraCtx.Provider>
}

export function useCamera() {
  const ctx = useContext(CameraCtx)
  if (!ctx) throw new Error('useCamera 必须在 CameraProvider 内使用')
  return ctx
}

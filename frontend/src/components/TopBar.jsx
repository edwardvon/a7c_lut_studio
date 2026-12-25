import { Link, useLocation, useNavigate } from 'react-router-dom'
import { cn, MAX_LOOKS } from '../utils.js'
import { useCamera } from '../context/CameraContext.jsx'
import { useBuildCart } from '../context/BuildCartContext.jsx'
import { IconCamera, IconLayers, IconMenu } from './Icons.jsx'
import { Spinner } from './ui.jsx'

const TITLES = {
  '/preview': '预览工作台',
  '/studio': '滤镜工坊',
  '/camera': '相机',
  '/photos': '照片接收',
  '/library': '素材库',
  '/build': '组包',
}

export default function TopBar({ onOpenNav }) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const cam = useCamera()
  const cart = useBuildCart()

  const camChip = (() => {
    if (cam.status === 'connected') {
      return {
        tone: 'border-good/35 bg-good/8 text-good',
        dot: 'bg-good',
        text: `相机已连接 · ${cam.config.ip}`,
        short: `已连接 · ${cam.config.ip}`,
        pulse: false,
      }
    }
    if (cam.status === 'connecting') {
      return {
        tone: 'border-info/35 bg-info/8 text-info',
        dot: 'bg-info',
        text: '正在连接相机…',
        short: '连接中…',
        pulse: true,
      }
    }
    if (cam.status === 'error') {
      return {
        tone: 'border-bad/40 bg-bad/8 text-bad',
        dot: 'bg-bad',
        text: '相机连接失败',
        short: '连接失败',
        pulse: false,
      }
    }
    return {
      tone: 'border-line2 bg-panel2 text-dim',
      dot: 'bg-faint',
      text: '相机未连接',
      short: '未连接',
      pulse: false,
    }
  })()

  const onCamClick = () => {
    if (cam.status === 'connected') navigate('/camera')
    else cam.setConnectOpen(true)
  }

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-2 overflow-hidden border-b border-line bg-bg/70 px-3 backdrop-blur sm:h-16 sm:gap-3 sm:px-6">
      <div className="flex min-w-0 items-center gap-1 sm:gap-2">
        <button
          type="button"
          onClick={onOpenNav}
          aria-label="打开导航菜单"
          className="btn-ghost -ml-1 p-2 lg:hidden"
        >
          <IconMenu className="h-5 w-5" />
        </button>
        <div className="hidden min-w-0 items-center gap-2 text-[13px] sm:flex">
          <span className="shrink-0 text-faint">A7C LUT Studio</span>
          <span className="shrink-0 text-faint">/</span>
          <span className="truncate font-medium text-ink">{TITLES[pathname] || '预览工作台'}</span>
        </div>
        <span className="truncate text-[14px] font-medium text-ink sm:hidden">
          {TITLES[pathname] || '预览工作台'}
        </span>
      </div>

      <div className="flex min-w-0 shrink-0 items-center gap-1.5 sm:gap-2">
        <Link
          to="/build"
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[12px] font-medium transition-colors sm:px-3',
            cart.items.length
              ? 'border-accent/40 bg-accent/10 text-accent hover:bg-accent/15'
              : 'border-line2 bg-panel2 text-dim hover:bg-panel3 hover:text-ink',
          )}
        >
          <IconLayers className="hidden h-3.5 w-3.5 sm:block" />
          <span className="whitespace-nowrap">组包 {cart.items.length}/{MAX_LOOKS}</span>
        </Link>

        <button
          type="button"
          onClick={onCamClick}
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-[12px] font-medium transition-colors hover:brightness-110 sm:gap-2 sm:px-3',
            camChip.tone,
          )}
          title={cam.status === 'connected' ? '查看相机管理' : '点击配置并连接相机'}
        >
          {cam.status === 'connecting' ? (
            <Spinner className="h-3.5 w-3.5" />
          ) : (
            <span className="relative flex h-2 w-2 shrink-0">
              {camChip.pulse ? (
                <span className={cn('absolute inline-flex h-full w-full animate-ping rounded-full opacity-60', camChip.dot)} />
              ) : null}
              <span className={cn('relative inline-flex h-2 w-2 rounded-full', camChip.dot)} />
            </span>
          )}
          <IconCamera className="hidden h-3.5 w-3.5 shrink-0 opacity-70 sm:block" />
          <span className="hidden max-w-[190px] truncate sm:inline">{camChip.text}</span>
          <span className="max-w-[120px] truncate sm:hidden">{camChip.short}</span>
        </button>
      </div>
    </header>
  )
}

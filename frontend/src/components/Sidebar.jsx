import { useState } from 'react'
import { NavLink } from 'react-router-dom'
import { cn, MAX_LOOKS } from '../utils.js'
import { useBuildCart } from '../context/BuildCartContext.jsx'
import {
  IconCamera,
  IconChevronLeft,
  IconChevronRight,
  IconInfo,
  IconDownload,
  IconLayers,
  IconLibrary,
  IconSliders,
  IconSpark,
  IconWand,
  IconX,
} from './Icons.jsx'

const NAV = [
  { to: '/preview', label: '预览工作台', hint: '渲染与对比', Icon: IconSliders },
  { to: '/studio', label: '滤镜工坊', hint: 'LUT 制作', Icon: IconWand },
  { to: '/camera', label: '相机', hint: '7790 包管理', Icon: IconCamera },
  { to: '/photos', label: '照片接收', hint: 'DLNA 图库下载', Icon: IconDownload },
  { to: '/library', label: '素材库', hint: '包与 Look', Icon: IconLibrary },
  { to: '/build', label: '组包', hint: '生成 v2 包', Icon: IconLayers },
]

const LS_COLLAPSED = 'lutstudio.sidebar.collapsed'

/**
 * 响应式侧边栏：
 * - 桌面（lg+）：可在 212px 展开与 68px 图标栏之间收起/展开，状态持久化
 * - 移动端（<lg）：作为抽屉从左侧滑出，由顶栏汉堡按钮打开、遮罩/关闭按钮/路由切换关闭
 */
export default function Sidebar({ navOpen = false, onCloseMobile }) {
  const cart = useBuildCart()
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(LS_COLLAPSED) === '1'
    } catch {
      return false
    }
  })

  const toggle = () => {
    setCollapsed((prev) => {
      const next = !prev
      try {
        localStorage.setItem(LS_COLLAPSED, next ? '1' : '0')
      } catch {
        /* 忽略 localStorage 不可用 */
      }
      return next
    })
  }

  return (
    <aside
      className={cn(
        'fixed inset-y-0 left-0 z-40 flex w-[248px] max-w-[82vw] shrink-0 flex-col border-r border-line bg-panel shadow-2xl shadow-black/60 transition-transform duration-200 lg:static lg:z-auto lg:h-auto lg:translate-x-0 lg:shadow-none lg:transition-[width]',
        collapsed ? 'lg:w-[68px]' : 'lg:w-[212px]',
        navOpen ? 'translate-x-0' : '-translate-x-full',
      )}
    >
      {/* 桌面折叠按钮：仅在 lg+ 显示 */}
      <button
        type="button"
        onClick={toggle}
        title={collapsed ? '展开侧边栏' : '收起侧边栏'}
        aria-label={collapsed ? '展开侧边栏' : '收起侧边栏'}
        className="absolute top-[22px] -right-3 z-30 hidden h-6 w-6 items-center justify-center rounded-full border border-line2 bg-panel2 text-faint shadow-md shadow-black/50 transition-colors hover:border-accent/55 hover:text-accent lg:flex"
      >
        {collapsed ? <IconChevronRight className="h-3.5 w-3.5" /> : <IconChevronLeft className="h-3.5 w-3.5" />}
      </button>

      <div
        className={cn(
          'flex h-16 shrink-0 items-center gap-3 border-b border-line px-4',
          collapsed && 'lg:justify-center lg:gap-0 lg:px-0',
        )}
      >
        <div
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-accent2 via-accent to-[#c06a2f] text-[#1a1208] shadow-lg shadow-accent/20"
          title={collapsed ? 'A7C LUT Studio' : undefined}
        >
          <IconSpark className="h-[18px] w-[18px]" />
        </div>
        <div className={cn('min-w-0 leading-tight', collapsed && 'lg:hidden')}>
          <div className="truncate text-[14px] font-semibold tracking-wide text-ink">LUT Studio</div>
          <div className="mt-0.5 text-[9.5px] font-medium tracking-[0.17em] text-faint">A7C WORKSTATION</div>
        </div>
        <button
          type="button"
          onClick={onCloseMobile}
          aria-label="关闭导航"
          className="ml-auto rounded-lg p-2 text-faint transition-colors hover:bg-panel2 hover:text-ink lg:hidden"
        >
          <IconX className="h-4 w-4" />
        </button>
      </div>

      <nav className={cn('flex flex-1 flex-col gap-1 p-3', collapsed && 'lg:p-2')}>
        <div
          className={cn(
            'px-2 pb-1.5 text-[10.5px] font-semibold tracking-[0.14em] text-faint',
            collapsed && 'lg:hidden',
          )}
        >
          工作区
        </div>
        {collapsed ? <div className="hidden lg:mx-auto lg:mb-1 lg:block lg:h-px lg:w-6 lg:bg-line" /> : null}
        {NAV.map(({ to, label, hint, Icon }) => (
          <NavLink
            key={to}
            to={to}
            title={collapsed ? `${label} · ${hint}` : undefined}
            className={({ isActive }) =>
              cn(
                'group relative flex items-center gap-3 rounded-lg px-3 py-2.5 transition-colors',
                collapsed && 'lg:justify-center lg:gap-0 lg:px-0 lg:py-3',
                isActive
                  ? 'bg-panel2 text-ink shadow-sm shadow-black/30'
                  : 'text-dim hover:bg-panel2/60 hover:text-ink',
              )
            }
          >
            {({ isActive }) => (
              <>
                <span
                  className={cn(
                    'absolute top-1/2 left-0 h-5 w-[3px] -translate-y-1/2 rounded-r-full bg-accent transition-opacity',
                    isActive ? 'opacity-100' : 'opacity-0',
                  )}
                />
                <span className="relative shrink-0">
                  <Icon
                    className={cn(
                      'h-[18px] w-[18px] transition-colors',
                      isActive ? 'text-accent' : 'text-faint group-hover:text-dim',
                    )}
                  />
                  {to === '/build' && collapsed && cart.items.length > 0 ? (
                    <span className="absolute -top-2 -right-2.5 hidden rounded-full bg-accent px-1 py-px text-[9px] leading-none font-bold text-[#1a1208] lg:block">
                      {cart.items.length}
                    </span>
                  ) : null}
                </span>
                <span className={cn('min-w-0 flex-1', collapsed && 'lg:hidden')}>
                  <span className="block text-[13px] font-medium leading-tight">{label}</span>
                  <span className="mt-0.5 block text-[10.5px] leading-tight text-faint">{hint}</span>
                </span>
                {to === '/build' && cart.items.length > 0 ? (
                  <span
                    className={cn(
                      'rounded-md border border-accent/35 bg-accent/12 px-1.5 py-0.5 text-[10.5px] font-semibold text-accent',
                      collapsed && 'lg:hidden',
                    )}
                  >
                    {cart.items.length}/{MAX_LOOKS}
                  </span>
                ) : null}
              </>
            )}
          </NavLink>
        ))}
      </nav>

      <div className={cn('border-t border-line p-4', collapsed && 'lg:flex lg:justify-center lg:p-3')}>
        <div className={cn('rounded-lg border border-line bg-bg/40 px-3 py-2.5', collapsed && 'lg:hidden')}>
          <div className="text-[11px] font-medium text-dim">本地工作台</div>
          <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
            数据保存在本机；仅在你确认推送时才会写入相机。
          </div>
        </div>
        {collapsed ? (
          <span
            title="本地工作台：数据保存在本机；仅在你确认推送时才会写入相机。"
            className="hidden h-8 w-8 items-center justify-center rounded-lg border border-line bg-bg/40 text-faint lg:flex"
          >
            <IconInfo className="h-4 w-4" />
          </span>
        ) : null}
      </div>
    </aside>
  )
}

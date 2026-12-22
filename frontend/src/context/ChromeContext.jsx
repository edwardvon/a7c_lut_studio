import { createContext, useContext, useEffect } from 'react'

const ChromeContext = createContext({ setBare: () => {} })

export const ChromeProvider = ChromeContext.Provider

/** 进入工作区时隐藏全局 TopBar，使工坊与微调页共享同一套顶部栏。 */
export function useBareLayout(active) {
  const { setBare } = useContext(ChromeContext)
  useEffect(() => {
    setBare(Boolean(active))
    return () => setBare(false)
  }, [active, setBare])
}

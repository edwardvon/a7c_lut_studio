import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react'
import { MAX_LOOKS, loadJson, saveJson } from '../utils.js'

const CartCtx = createContext(null)
const LS_KEY = 'lutstudio.build.cart'

function normalizeLook(look) {
  return {
    id: look.id,
    name: look.name,
    code: look.code,
    look_id: look.look_id,
    pack_id: look.pack_id,
    pack_name: look.pack_name,
    pack_version: look.pack_version,
    slot: look.slot,
  }
}

export function BuildCartProvider({ children }) {
  const initial = loadJson(LS_KEY, [])
  const [items, setItems] = useState(Array.isArray(initial) ? initial.slice(0, MAX_LOOKS) : [])
  const itemsRef = useRef(items)
  itemsRef.current = items

  const update = useCallback((next) => {
    itemsRef.current = next
    setItems(next)
    saveJson(LS_KEY, next)
  }, [])

  const add = useCallback(
    (look) => {
      const cur = itemsRef.current
      if (cur.some((it) => it.id === look.id)) return 'exists'
      if (cur.length >= MAX_LOOKS) return 'full'
      update([...cur, normalizeLook(look)])
      return 'added'
    },
    [update],
  )

  const addMany = useCallback(
    (looks) => {
      const cur = [...itemsRef.current]
      let added = 0
      let skipped = 0
      let full = 0
      for (const look of looks) {
        if (cur.some((it) => it.id === look.id)) {
          skipped += 1
          continue
        }
        if (cur.length >= MAX_LOOKS) {
          full += 1
          continue
        }
        cur.push(normalizeLook(look))
        added += 1
      }
      if (added) update(cur)
      return { added, skipped, full }
    },
    [update],
  )

  const remove = useCallback(
    (id) => {
      update(itemsRef.current.filter((it) => it.id !== id))
    },
    [update],
  )

  const move = useCallback(
    (index, delta) => {
      const cur = itemsRef.current
      const target = index + delta
      if (target < 0 || target >= cur.length) return
      const next = [...cur]
      ;[next[index], next[target]] = [next[target], next[index]]
      update(next)
    },
    [update],
  )

  const moveTo = useCallback(
    (from, to) => {
      const cur = itemsRef.current
      if (from === to || from < 0 || to < 0 || from >= cur.length || to >= cur.length) return
      const next = [...cur]
      const [picked] = next.splice(from, 1)
      next.splice(to, 0, picked)
      update(next)
    },
    [update],
  )

  const clear = useCallback(() => update([]), [update])

  const value = useMemo(
    () => ({
      items,
      add,
      addMany,
      remove,
      move,
      moveTo,
      clear,
      has: (id) => items.some((it) => it.id === id),
    }),
    [items, add, addMany, remove, move, moveTo, clear],
  )

  return <CartCtx.Provider value={value}>{children}</CartCtx.Provider>
}

export function useBuildCart() {
  const ctx = useContext(CartCtx)
  if (!ctx) throw new Error('useBuildCart 必须在 BuildCartProvider 内使用')
  return ctx
}

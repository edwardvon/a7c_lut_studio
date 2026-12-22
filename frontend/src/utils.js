export const MAX_LOOKS = 18
export const MAX_COMPARE = 6

export const ADJUST_DEFS = [
  { key: 'strength10', label: '强度', min: 1, max: 10, step: 1, display: 'ratio' },
  { key: 'contrast', label: '反差', min: -9, max: 9, step: 1, display: 'signed' },
  { key: 'highlights', label: '高光', min: -9, max: 9, step: 1, display: 'signed' },
  { key: 'shadows', label: '阴影', min: -9, max: 9, step: 1, display: 'signed' },
  { key: 'saturation', label: '饱和', min: -9, max: 9, step: 1, display: 'signed' },
  { key: 'fade', label: '褪色', min: 0, max: 9, step: 1, display: 'plain' },
]

export function fmtSize(n) {
  if (typeof n !== 'number' || Number.isNaN(n)) return '-'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

export function fmtAdjustValue(key, value) {
  if (value === null || value === undefined) return '-'
  if (key === 'strength10') return (Number(value) / 10).toFixed(1)
  if (value > 0) return `+${value}`
  return String(value)
}

export function fmtAdjustSummary(adjust) {
  if (!adjust) return '-'
  return ADJUST_DEFS.map((d) => `${d.label} ${fmtAdjustValue(d.key, adjust[d.key])}`).join(' · ')
}

export function packNameError(name) {
  if (!name) return '包名不能为空'
  if (name.length > 56) return '包名长度需为 1..56 字符'
  if (!/^[A-Za-z0-9._-]+$/.test(name)) return '包名只能包含字母、数字、点、下划线和连字符'
  if (name.startsWith('.') || name.endsWith('.')) return '包名不能以点开头或结尾'
  return null
}

export function hasNonAsciiPackName(name) {
  return /[^\x00-\x7F]/.test(String(name || ''))
}

export function suggestAsciiPackName(name) {
  let s = String(name || '')
    .normalize('NFKD')
    .replace(/[^\x00-\x7F]/g, '')
    .replace(/[^A-Za-z0-9._-]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^[._-]+|[._-]+$/g, '')
  if (!s) s = 'lut_pack'
  if (s.length > 56) s = s.slice(0, 56).replace(/[._-]+$/g, '')
  if (!s) s = 'lut_pack'
  let candidate = s
  let n = 1
  while (packNameError(candidate)) {
    candidate = `${s.slice(0, 50)}_${n}`
    n += 1
  }
  return candidate
}

export function cn(...parts) {
  return parts.filter(Boolean).join(' ')
}

export function isImageFile(name) {
  return /\.(jpe?g|png|arw)$/i.test(name || '')
}

export function isArwFile(name) {
  return /\.arw$/i.test(name || '')
}

export function loadJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : fallback
  } catch {
    return fallback
  }
}

export function saveJson(key, value) {
  try {
    if (value === null || value === undefined) localStorage.removeItem(key)
    else localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* 忽略 localStorage 不可用 */
  }
}

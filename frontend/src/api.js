/** 本地服务与相机 7790 接口封装 */

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message || '请求失败')
    this.status = status
    this.code = code
  }
}

export async function apiFetch(path, opts = {}) {
  let resp
  try {
    resp = await fetch(path, opts)
  } catch (e) {
    if (e?.name === 'AbortError') throw e
    throw new ApiError(0, 'network', '无法连接本地服务，请确认后端已启动')
  }
  return parseResponse(resp)
}

async function parseResponse(resp) {
  const text = await resp.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!resp.ok || !data || data.ok === false) {
    throw new ApiError(
      resp.status,
      data?.error || `http_${resp.status}`,
      data?.message || `请求失败 (${resp.status})`,
    )
  }
  return data
}

export function camErrText(e) {
  if (!e) return '未知错误'
  switch (e.code) {
    case 'bad_token':
      return '口令错误或已失效：请查看相机屏「LUT管理 → 网页」页显示的口令（多次失败会短暂锁定）'
    case 'sd_not_mounted':
      return 'SD 卡未挂载：请检查相机 SD 卡'
    case 'not_found':
      return '未找到：' + (e.message || '资源不存在')
    case 'exists':
      return 'SD 上已存在同名包，需要确认覆盖'
    case 'too_many':
      return 'SD 包数量已达上限（18）'
    case 'bad_pack':
      return '包校验失败：' + (e.message || 'invalid')
    case 'too_large':
      return '文件超过 64 KB 上限'
    case 'sd_io':
      return 'SD 读写错误：' + (e.message || 'I/O error')
    case 'unsupported':
      return '相机不支持该请求：' + (e.message || '')
    case 'bad_name':
      return '包名不合法：' + (e.message || '')
    case 'network':
      return '网络错误：无法连接相机，请检查地址与网络'
    default:
      return e.message || '请求失败'
  }
}

/** 相机 API：自动带 X-Cam-Token，统一错误格式 */
export async function camApi(base, token, method, path, opts = {}) {
  const headers = { ...(opts.headers || {}) }
  if (token) headers['X-Cam-Token'] = token
  let resp
  try {
    resp = await fetch(base + path, {
      method,
      headers,
      body: opts.body,
      cache: 'no-store',
    })
  } catch {
    throw new ApiError(0, 'network', '无法连接相机')
  }
  const text = await resp.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (resp.status === 401) {
    throw new ApiError(401, 'bad_token', data?.message || '口令错误或已失效')
  }
  if (!resp.ok || !data || data.ok === false) {
    throw new ApiError(
      resp.status,
      data?.error || `http_${resp.status}`,
      data?.message || `请求失败 (${resp.status})`,
    )
  }
  return data
}

/** 带上传进度的 PUT（用于 .bin 包上传到相机） */
export function xhrPut(url, token, body, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', url, true)
    if (token) xhr.setRequestHeader('X-Cam-Token', token)
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && onProgress) onProgress(ev.loaded / ev.total)
    }
    xhr.onload = () => {
      let data = null
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : null
      } catch {
        data = null
      }
      if (xhr.status === 401) {
        reject(new ApiError(401, 'bad_token', data?.message || '口令错误'))
      } else if (xhr.status >= 200 && xhr.status < 300 && data && data.ok) {
        resolve(data)
      } else {
        reject(
          new ApiError(
            xhr.status,
            data?.error || `http_${xhr.status}`,
            data?.message || `上传失败 (${xhr.status})`,
          ),
        )
      }
    }
    xhr.onerror = () => reject(new ApiError(0, 'network', '网络错误或连接被断开'))
    xhr.send(body)
  })
}

/** 上传包到相机（自动处理同名覆盖确认） */
export async function pushPackToCamera({ base, token, name, blob, overwrite = false, onProgress }) {
  const url = `${base}/api/v1/packs/${encodeURIComponent(name)}${overwrite ? '?overwrite=1' : ''}`
  return xhrPut(url, token, blob, onProgress)
}

/** 滤镜工坊接口 */
export function studioConfig() {
  return apiFetch('/api/studio/config')
}

export function studioListDrafts() {
  return apiFetch('/api/studio/drafts')
}

export function studioGetDraft(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}`)
}

export async function studioImportFile(file) {
  const buf = await file.arrayBuffer()
  return apiFetch(`/api/studio/import?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: buf,
  })
}

export async function studioImportFrame(file) {
  const buf = await file.arrayBuffer()
  return apiFetch(`/api/studio/frames/import?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: buf,
  })
}

export function studioDeleteFrame(id) {
  return apiFetch(`/api/studio/frames/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export function studioPatchDraft(id, patch) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  })
}

export function studioCopyDraft(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/copy`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })
}

export function studioDeleteDraft(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export function studioPreviewDraft(id, body, opts = {}) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: opts.signal,
  })
}

export function studioStartTraining(id, body) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/train`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function studioCancelTraining(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/cancel`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })
}

export function studioDraftJob(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/job`)
}

export function studioDraftResult(id) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/result`)
}

export async function studioReviewImage(id, file) {
  const buf = await file.arrayBuffer()
  return apiFetch(
    `/api/studio/drafts/${encodeURIComponent(id)}/review-image?filename=${encodeURIComponent(file.name || 'review.jpg')}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: buf,
    },
  )
}

export function studioApproveDraft(id, body) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  })
}

export function studioEvaluateDraft(id, body) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/evaluate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  })
}

/** 已有 Look 微调接口 */
export function studioLookFromLibrary(lookId) {
  return apiFetch('/api/studio/looks/from-library', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ look_id: lookId }),
  })
}

export async function studioInspectLookBundle(file) {
  const buf = await file.arrayBuffer()
  return apiFetch(`/api/studio/looks/inspect?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: buf,
  })
}

export async function studioImportLookBundle(file, slot = null) {
  const buf = await file.arrayBuffer()
  const query = `filename=${encodeURIComponent(file.name)}${slot ? `&slot=${encodeURIComponent(slot)}` : ''}`
  return apiFetch(`/api/studio/looks/import?${query}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: buf,
  })
}

export function studioLookPreview(id, body, opts = {}) {
  return apiFetch(`/api/studio/drafts/${encodeURIComponent(id)}/look-preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: opts.signal,
  })
}

export async function studioStyleSimulate(draftId, file) {
  const buf = await file.arrayBuffer()
  return apiFetch(`/api/studio/style/simulate?draft_id=${encodeURIComponent(draftId)}&filename=${encodeURIComponent(file.name || 'reference.png')}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: buf,
  })
}

export function studioStyleParse(draftId, text) {
  return apiFetch('/api/studio/style/parse', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ draft_id: draftId, text }),
  })
}

/** 照片接收（相机 Send to Smartphone DLNA 图库） */
export function photoLibrary() {
  return apiFetch('/api/photos/library')
}

export function photoConnect({ host, port }) {
  return apiFetch('/api/photos/connect', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ host, port }),
  })
}

export function photoDisconnect() {
  return apiFetch('/api/photos/disconnect', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })
}

export function photoStartDownload(ids, format = 'jpg') {
  return apiFetch('/api/photos/download', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids, format }),
  })
}

export function photoDownloadJob(jobId) {
  return apiFetch(`/api/photos/download/${encodeURIComponent(jobId)}`)
}

export function photoThumbUrl(photoId) {
  return `/api/photos/${encodeURIComponent(photoId)}/thumb`
}

export function photoFileUrl(photoId, format = 'jpg') {
  return `/api/photos/${encodeURIComponent(photoId)}/download?format=${encodeURIComponent(format)}`
}

export function photoJobFileUrl(jobId) {
  return `/api/photos/download/${encodeURIComponent(jobId)}/file`
}

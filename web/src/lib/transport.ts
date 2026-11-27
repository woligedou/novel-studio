export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details: unknown = {}) {
    super(message)
    this.name = 'ApiError'
  }
}

export async function fetchResponse(url: string, init?: RequestInit): Promise<Response> {
  let response: Response
  try {
    response = await fetch(url, init)
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', '无法连接后端服务。请确认后端已在 127.0.0.1:8765 启动，或检查 --port 配置。')
  }
  if (!response.ok) {
    let code = `HTTP_${response.status}`
    let message = `请求失败（HTTP ${response.status}）。`
    let details: unknown = {}
    try {
      const payload = await response.json()
      if (typeof payload?.error?.code === 'string' && payload.error.code) code = payload.error.code
      if (typeof payload?.error?.message === 'string' && payload.error.message) message = payload.error.message
      details = payload?.error?.details ?? {}
    } catch {
      // 代理错误页没有 JSON；保留真实 HTTP 状态，不泄露响应页内容。
    }
    throw new ApiError(response.status, code, message, details)
  }
  return response
}

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (init?.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetchResponse(url, { ...init, headers })
  if (response.status === 204) return undefined as T
  try {
    // 成功状态不保证是业务 JSON，HTML/空体/损坏 JSON 都不能进入 normalize。
    return await response.json() as T
  } catch {
    throw new ApiError(response.status, 'INVALID_JSON', '后端返回了无效 JSON，请检查服务或代理响应。')
  }
}

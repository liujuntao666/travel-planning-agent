// 管理后台的 HTTP 封装：统一 baseURL、Bearer 注入、幂等键与错误归一化。
// 这里用 fetch 而非 Axios，没有拦截器概念，所有横切逻辑都集中在 request 内完成。
// 关键约束：401 只清 token 并通知 auth store，不在此处跳转；分页统一用 page/page_size。
// 默认走同源相对路径，由 Nginx 反代到后端；本地开发用 Vite 代理（见 vite.config.ts）。
// 不在代码里写死 http://host:port，https 部署下才不会产生混合内容。
const RAW_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || '/api/v1'

// 去掉尾部斜杠，避免与 path 拼出双斜杠或被反向代理规则判为不同路径。
export const API_BASE = RAW_BASE.replace(/\/+$/, '')

const TOKEN_KEY = 'admin.access_token'
// 只有写操作需要幂等键；GET/HEAD 本身可安全重试。
const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

/**
 * 统一的请求错误类型。
 * status 为 0 表示网络层失败（后端未启动、断网、DNS 失败），不是真实的 HTTP 状态码。
 */
export class ApiError extends Error {
  status: number
  code: string

  constructor(message: string, status: number, code = 'ERROR') {
    super(message)
    this.status = status
    this.code = code
  }
}

let unauthorizedHandler: (() => void) | null = null

/**
 * 注册 401 回调，由 stores/auth 在模块初始化时注入。
 * http 层不直接依赖 store 或页面，避免形成循环引用。
 */
export function setUnauthorizedHandler(handler: () => void) {
  unauthorizedHandler = handler
}

// 令牌保存在 sessionStorage：关闭标签页即失效，降低 XSS 持久化窃取风险
export function getToken(): string {
  return sessionStorage.getItem(TOKEN_KEY) || ''
}

/** 写入或清除访问令牌；传空值时删除，保证本地不会残留过期 token。 */
export function setToken(token: string | null | undefined) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token)
  else sessionStorage.removeItem(TOKEN_KEY)
}

/** 清除本地访问令牌，不触发任何跳转；界面切换由 auth store 的 401 回调负责。 */
export function clearToken() {
  sessionStorage.removeItem(TOKEN_KEY)
}

/**
 * 生成请求幂等键。
 * 优先使用 crypto.randomUUID，它只在 secure context 可用，因此保留时间戳加随机数降级。
 */
export function newRequestId(): string {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && 'randomUUID' in cryptoObj) return cryptoObj.randomUUID()
  return `req-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

type QueryValue = string | number | boolean | null | undefined

/**
 * 请求参数。
 * params 中的 undefined、null、空串会被剔除；分页接口约定 page 从 1 开始、
 * page_size 由调用方显式传入，响应结构统一为 { items, total, page, page_size }。
 */
export interface RequestOptions {
  method?: string
  data?: unknown
  params?: Record<string, QueryValue>
  headers?: Record<string, string>
}

/**
 * 统一请求入口：拼 query、注入鉴权与幂等键、归一化错误。
 *
 * 约束：
 * - 所有非 2xx 响应都抛 ApiError，调用方只需处理这一种错误类型。
 * - 401 会清 token 并触发 unauthorizedHandler，界面据此回到登录页。
 * - 204 没有响应体，直接返回 undefined，不能按 JSON 解析。
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const query = new URLSearchParams()
  Object.entries(options.params || {}).forEach(([key, value]) => {
    // 空串不传：后端若把空串当有效过滤条件，会筛出空结果而不是忽略该条件。
    if (value !== undefined && value !== null && value !== '') query.append(key, String(value))
  })
  const url = `${API_BASE}${path}${query.toString() ? `?${query}` : ''}`
  const method = (options.method || 'GET').toUpperCase()
  const headers: Record<string, string> = { Accept: 'application/json', ...(options.headers || {}) }
  // 鉴权头只在这里注入，业务代码不要自行拼接 Authorization。
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (options.data !== undefined) headers['Content-Type'] = 'application/json'
  // 写操作自动补幂等键；调用方显式传入时以调用方为准。
  if (MUTATING.has(method) && !headers['Idempotency-Key']) {
    headers['Idempotency-Key'] = newRequestId()
  }

  let response: Response
  try {
    response = await fetch(url, {
      method,
      headers,
      body: options.data !== undefined ? JSON.stringify(options.data) : undefined,
    })
  } catch {
    // fetch 只在网络层失败时抛异常；HTTP 4xx/5xx 会走下面的 !ok 分支。
    throw new ApiError('网络异常，请检查后端服务是否已启动', 0, 'NETWORK_ERROR')
  }

  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`
    let code = 'ERROR'
    try {
      const data = (await response.json()) as {
        message?: string
        code?: string
        errors?: Array<{ message?: string }>
      }
      if (data.message) message = data.message
      if (data.code) code = data.code
      // 字段级校验错误比泛化的"参数校验失败"更有用，优先展示。
      const fieldError = data.errors?.[0]?.message
      if (fieldError && (!data.message || data.message === '参数校验失败')) message = fieldError
    } catch {
      // 非 JSON 错误响应
    }
    if (response.status === 401) {
      // 只清理与通知，不在这里跳转，避免 http 模块依赖路由或页面。
      clearToken()
      unauthorizedHandler?.()
    }
    throw new ApiError(message, response.status, code)
  }

  // 204 无响应体，直接解析 JSON 会抛异常。
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

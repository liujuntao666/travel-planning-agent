// C 端接口聚合层：把后端 REST 资源整理成页面可直接调用的方法，统一复用 ./http 的
// baseURL、token 注入、401 清理与错误文案；本文件不直接操作存储或路由。
// 列表接口一律显式传 page/page_size，并只向上返回 items，避免分页细节泄漏到组件。
// 流式对话是唯一例外：它用原生 fetch 读取 SSE，不经过 Axios 拦截器。
import type {
  ChatResult,
  ConversationDetail,
  ConversationSummary,
  Dictionaries,
  ExportRecord,
  HotelItem,
  PoiItem,
  PoiOption,
  SearchItem,
  SearchResult,
  SearchStatus,
  StreamHandler,
  StyleOption,
  TipsItem,
  Trip,
  TripSummary,
  UploadMeta,
  User,
  VersionCompare,
  VersionInfo,
} from './types'
import {
  API_BASE,
  API_ORIGIN,
  getToken,
  http,
  newRequestId,
  request,
  resolveFileUrl,
  setToken,
} from './http'

export { API_BASE, API_ORIGIN, resolveFileUrl }

// 后端统一分页结构：page 从 1 开始，page_size 由调用方显式指定。
interface PageResult<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

interface LoginResult extends User {
  access_token: string
  token_type: string
  expires_in: number
  role?: string
}

export interface CaptchaResult {
  captcha_id: string
  image: string
  expires_in: number
  debug_code?: string
}

export interface AuthSession {
  user: User
  access_token: string
  token_type: string
  expires_in: number
  roles: string[]
  permissions: string[]
  menus: unknown[]
  is_admin: boolean
  session?: { count: number; backend: string }
}

export interface PasswordLoginPayload {
  username: string
  password: string
  captcha_id: string
  captcha_code: string
}

export interface RegisterPayload extends PasswordLoginPayload {
  nickname?: string | null
  email?: string | null
  phone?: string | null
}

export interface UserTagItem {
  tag_code: string
  tag_name: string
  category: string
  description: string | null
  score: number
  confidence: number
  source: string
  updated_at: string | null
}

/**
 * 面向业务页面的接口集合。
 * 约定：写操作的 Bearer token 与 Idempotency-Key 由 ./http 的 Axios 拦截器统一注入，
 * 401 也在拦截器里统一清理，这里只关心路径、参数与返回类型。
 */
export const api = {
  // 以下登录/注册入口带副作用：成功后立即把 access_token 写入 sessionStorage，
  // 调用方拿到返回值后只需保存用户信息，不需要再手动 setToken。
  login: async (openId: string, nickname?: string) => {
    const data = await request<LoginResult>('/users/login', {
      method: 'POST',
      data: { open_id: openId, nickname: nickname || null, source: 'APP' },
    })
    setToken(data.access_token)
    return data
  },

  captcha: () => request<CaptchaResult>('/auth/captcha'),

  passwordLogin: async (payload: PasswordLoginPayload) => {
    // channel=c 声明这是 C 端登录，后端会拒绝管理员/运营账号，避免两套前端串用
    const data = await request<AuthSession>('/auth/login', {
      method: 'POST',
      data: { ...payload, channel: 'c' },
    })
    setToken(data.access_token)
    return data
  },

  register: async (payload: RegisterPayload) => {
    // 注册只在 C 端开放，channel=c 让后端明确这条链路属于 C 端
    const data = await request<AuthSession>('/auth/register', {
      method: 'POST',
      data: { ...payload, channel: 'c' },
    })
    setToken(data.access_token)
    return data
  },

  me: () => request<AuthSession>('/auth/me'),

  updateProfile: (payload: { nickname: string; email: string; phone: string }) =>
    request<{ message: string; user: User }>('/auth/profile', {
      method: 'PATCH',
      data: payload,
    }),

  changePassword: (oldPassword: string, newPassword: string) =>
    request<{ message: string; revoked_sessions: number }>('/auth/password/change', {
      method: 'POST',
      data: { old_password: oldPassword, new_password: newPassword },
    }),

  // 找回密码只下发验证码，不再返回重置令牌；debug_code 仅联调环境存在
  forgotPassword: (account: string, captchaId: string, captchaCode: string) =>
    request<{ message: string; expires_in: number; debug_code?: string }>(
      '/auth/password/forgot',
      { method: 'POST', data: { account, captcha_id: captchaId, captcha_code: captchaCode } },
    ),

  resetPassword: (account: string, code: string, newPassword: string) =>
    request<{ message: string }>('/auth/password/reset', {
      method: 'POST',
      data: { account, code, new_password: newPassword },
    }),

  myTags: () => request<{ items: UserTagItem[]; total: number }>('/profile/tags'),

  refreshTags: () =>
    request<{ message: string; items: UserTagItem[]; total: number }>('/profile/tags/refresh', {
      method: 'POST',
    }),

  clearTags: () =>
    request<{ message: string; removed: number }>('/profile/tags', { method: 'DELETE' }),

  logout: () => request<{ message: string }>('/auth/logout', { method: 'POST' }),

  createConversation: (userId: number, title?: string) =>
    request<{ id: number; user_id: number; title: string | null }>('/conversations', {
      method: 'POST',
      data: { user_id: userId, title: title || null },
    }),

  // 会话列表分页加载：默认每页 20 条，返回完整分页结构以便「加载更多」。
  listConversations: (userId: number, pageNo = 1, size = 20) =>
    request<PageResult<ConversationSummary>>('/conversations', {
      params: { user_id: userId, page: pageNo, page_size: size, sort: 'id:desc' },
    }),

  conversationDetail: (conversationId: number) =>
    request<ConversationDetail>(`/conversations/${conversationId}`),

  deleteConversation: (conversationId: number) =>
    request<{ ok: boolean; id: number }>(`/conversations/${conversationId}`, { method: 'DELETE' }),

  sendMessage: (conversationId: number, content: string, startDate?: string | null) =>
    request<ChatResult>(`/conversations/${conversationId}/messages`, {
      method: 'POST',
      data: { content, start_date: startDate || null },
    }),

  // 我的行程：一次取第一页 50 条，按更新时间倒序；条目多了再引入翻页
  listTrips: async () => {
    const page = await request<PageResult<TripSummary>>('/trips', {
      params: { page: 1, page_size: 50 },
    })
    return page.items
  },
  getTrip: (tripId: number) => request<Trip>(`/trips/${tripId}`),

  archiveTrip: (tripId: number, archived: boolean) =>
    request<{ id: number; status: number; archived_flag: number }>(`/trips/${tripId}`, {
      method: 'PATCH',
      data: { archived },
    }),

  deleteTrip: (tripId: number) =>
    request<{ id: number; deleted: boolean }>(`/trips/${tripId}`, { method: 'DELETE' }),

  // 独立行程续聊：新建会话并绑定该行程，返回新会话 id
  resumeTrip: (tripId: number) =>
    request<{ conversation_id: number; trip_id: number; title: string | null }>(
      `/trips/${tripId}/resume`,
      { method: 'POST' },
    ),

  // 公开分享：生成令牌后可免登录只读查看，撤销后链接立即失效
  shareTrip: (tripId: number) =>
    request<{ trip_id: number; share_token: string; share_path: string }>(
      `/trips/${tripId}/share`,
      { method: 'POST' },
    ),

  revokeShare: (tripId: number) =>
    request<{ trip_id: number; revoked: boolean }>(`/trips/${tripId}/share`, {
      method: 'DELETE',
    }),

  getSharedTrip: (token: string) => request<Trip>(`/public/trips/${encodeURIComponent(token)}`),

  // 文件分片上传：init 返回缺失分片，complete 校验 sha256 后落盘
  initUpload: (payload: {
    filename: string
    total_size: number
    chunk_size: number
    content_type?: string
    sha256?: string
  }) => request<UploadMeta>('/files', { method: 'POST', data: payload }),

  getUpload: (fileId: string) => request<UploadMeta>(`/files/${fileId}`),

  uploadChunk: (fileId: string, index: number, chunk: Blob) =>
    request<{ index: number; uploaded_chunks: number[]; total_chunks: number }>(
      `/files/${fileId}/chunks/${index}`,
      {
        method: 'PUT',
        data: chunk,
        headers: { 'Content-Type': 'application/octet-stream' },
        timeout: 60000,
      },
    ),

  completeUpload: (fileId: string, sha256?: string) =>
    request<UploadMeta>(`/files/${fileId}/complete`, {
      method: 'POST',
      data: { sha256: sha256 || undefined },
    }),

  downloadFile: async (fileId: string) => {
    const response = await http.get(`/files/${fileId}/download`, { responseType: 'blob' })
    return response.data as Blob
  },

  // 版本列表一次取 100 条并按版本号倒序，最新版本在最前，前端不做分页。
  versions: async (tripId: number) => {
    const page = await request<PageResult<VersionInfo>>(`/trips/${tripId}/versions`, {
      params: { page: 1, page_size: 100, sort: 'version_no:desc' },
    })
    return page.items
  },

  versionDetail: (tripId: number, versionId: number) =>
    request<Trip>(`/trips/${tripId}/versions/${versionId}`),

  compareVersions: (tripId: number, base: number, target: number) =>
    request<VersionCompare>(`/trips/${tripId}/versions/compare`, {
      params: { base, target },
    }),

  activateVersion: (tripId: number, versionId: number) =>
    request<Trip>(`/trips/${tripId}/versions/${versionId}/activate`, { method: 'POST' }),

  updateItem: (
    tripId: number,
    itemId: number,
    payload: { start_time?: string; end_time?: string; period?: string; note?: string },
  ) =>
    request<Trip>(`/trips/${tripId}/items/${itemId}`, {
      method: 'PATCH',
      data: payload,
    }),

  deleteItem: (tripId: number, itemId: number) =>
    request<Trip>(`/trips/${tripId}/items/${itemId}`, { method: 'DELETE' }),

  moveItem: (tripId: number, itemId: number, direction: 'up' | 'down') =>
    request<Trip>(`/trips/${tripId}/items/${itemId}/move`, {
      method: 'POST',
      data: { direction },
    }),

  addItem: (
    tripId: number,
    payload: {
      day_index: number
      item_type?: string
      ref_id?: number | null
      ref_name?: string | null
      start_time?: string
      end_time?: string
      duration_min?: number
      period?: string
      note?: string
    },
  ) =>
    request<Trip>(`/trips/${tripId}/items`, {
      method: 'POST',
      data: payload,
    }),

  replaceHotel: (tripId: number, lodgingId: number, hotelId: number) =>
    request<Trip>(`/trips/${tripId}/lodgings/${lodgingId}/replace`, {
      method: 'POST',
      data: { hotel_id: hotelId },
    }),

  replan: (tripId: number) =>
    request<Trip>(`/trips/${tripId}/replan`, { method: 'POST' }),

  createExport: (tripId: number, format: 'PDF' | 'LONG_IMAGE' | 'WECHAT_ARTICLE') =>
    request<ExportRecord>(`/trips/${tripId}/exports`, {
      method: 'POST',
      data: { format },
    }),

  // 导出记录一次取 100 条并按 id 倒序，最新导出在最前。
  listExports: async (tripId: number) => {
    const page = await request<PageResult<ExportRecord>>(`/trips/${tripId}/exports`, {
      params: { page: 1, page_size: 100, sort: 'id:desc' },
    })
    return page.items
  },

  styles: () => request<StyleOption[]>('/meta/styles'),

  cities: () => request<string[]>('/resources/cities'),

  dictionaries: () => request<Dictionaries>('/meta/dictionaries'),

  tips: async (city?: string, category?: string, keyword?: string) => {
    const page = await request<PageResult<TipsItem>>('/tips', {
      params: {
        city: city || undefined,
        category: category || undefined,
        keyword: keyword || undefined,
        page: 1,
        page_size: 50,
      },
    })
    return page.items
  },

  browsePois: (params: { city?: string; keyword?: string; page?: number; pageSize?: number }) =>
    request<PageResult<PoiItem>>('/resources/pois', {
      params: {
        city: params.city || undefined,
        keyword: params.keyword || undefined,
        page: params.page || 1,
        page_size: params.pageSize || 20,
      },
    }),

  browseHotels: (params: { city?: string; keyword?: string; page?: number; pageSize?: number }) =>
    request<PageResult<HotelItem>>('/resources/hotels', {
      params: {
        city: params.city || undefined,
        keyword: params.keyword || undefined,
        page: params.page || 1,
        page_size: params.pageSize || 20,
      },
    }),

  // 前端统一走 /search 和 /search/status；
  // 全文搜索：ES 不可用时后端自动降级为数据库 LIKE，degraded 标记当前数据源。
  search: (keyword: string, type?: SearchItem['type']) =>
    request<SearchResult>('/search', {
      params: { keyword, type: type || undefined, page: 1, page_size: 20 },
    }),

  searchStatus: () => request<SearchStatus>('/search/status'),

  // POI 搜索取前 100 条；空字符串转成 undefined，让 http 层把该参数从 query 中剔除。
  pois: async (city?: string, keyword?: string) => {
    const page = await request<PageResult<PoiOption>>('/resources/pois', {
      params: { city: city || undefined, keyword: keyword || undefined, page: 1, page_size: 100 },
    })
    return page.items
  },
}

/**
 * 发送一条规划消息，并以 SSE 流式接收后端事件（增量文本、工具调用、行程结果等）。
 *
 * 关键约束：
 * - 使用原生 fetch 而非 Axios：需要拿到 ReadableStream 逐块读取，XHR 适配器做不到；
 *   代价是绕过 Axios 拦截器，401 不会自动清 token，错误由调用方自行处理。
 * - 每次请求生成新的 Idempotency-Key，网络层重试时后端不会重复生成行程。
 * - 按空行（\n\n）切分事件帧；跨 chunk 的半帧留在 buffer，等下一块到达再解析。
 * - 传入 AbortSignal 可中断生成，中断时 fetch 会抛 AbortError，调用方应识别并忽略。
 */
export async function streamMessage(
  conversationId: number,
  content: string,
  startDate: string | null,
  onEvent: StreamHandler,
  signal?: AbortSignal,
): Promise<void> {
  const token = getToken()
  const res = await fetch(`${API_BASE}/conversations/${conversationId}/messages/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      // 流式接口同样走鉴权中间件，不能省略 Authorization。
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      'Idempotency-Key': newRequestId(),
    },
    body: JSON.stringify({ content, start_date: startDate || null }),
    signal,
  })
  if (!res.ok || !res.body) {
    // 错误响应通常是 JSON，先尝试取后端 message，取不到再用 HTTP 状态兜底。
    let message = `流式请求失败（HTTP ${res.status}）`
    try {
      const data = (await res.json()) as { message?: string }
      message = data.message || message
    } catch {
      // ignore
    }
    throw new Error(message)
  }

  const reader = res.body.getReader()
  // stream: true 让 TextDecoder 保留跨 chunk 的多字节字符，避免中文被截断成乱码。
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    // 只消费完整帧；末尾不完整的半帧继续留在 buffer 里等下一次 read。
    let sep = buffer.indexOf('\n\n')
    while (sep >= 0) {
      const raw = buffer.slice(0, sep)
      buffer = buffer.slice(sep + 2)
      let event = 'message'
      const dataLines: string[] = []
      for (const line of raw.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
      }
      if (dataLines.length) {
        try {
          // SSE 规范允许多行 data，按换行拼接后再整体解析为 JSON。
          onEvent(event, JSON.parse(dataLines.join('\n')) as Record<string, unknown>)
        } catch {
          // 忽略无法解析的事件
        }
      }
      sep = buffer.indexOf('\n\n')
    }
  }
}

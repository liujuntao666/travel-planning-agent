// 管理后台的会话状态唯一来源：token 存在 sessionStorage，用户身份、角色、权限与菜单
// 全部以 /auth/me 的返回为准，登录接口只负责下发 token，不在这里拼装权限。
// 刷新页面后由 restoreSession 重建快照；401 时只清空 me，由 App.vue 的 v-if 切回登录页。
import { reactive } from 'vue'

import { clearToken, getToken, request, setToken, setUnauthorizedHandler } from '../api/http'
import type { Captcha, LoginResult, MePayload } from '../api/types'

interface AuthState {
  me: MePayload | null
  loading: boolean
  booting: boolean
}

// booting 表示首次会话校验尚未结束，用于避免刷新时登录页闪一下；
// loading 表示用户主动刷新权限快照中，两者不要混用。
export const auth = reactive<AuthState>({ me: null, loading: false, booting: true })

// 把 http 层的 401 回调接到这里：只清空快照，不在此处跳转，
// 避免 http 模块反过来依赖页面或路由；界面由 App.vue 根据 me 是否为空切换。
setUnauthorizedHandler(() => {
  auth.me = null
})

/**
 * 刷新页面后恢复会话：有 token 就拉一次 /auth/me 重建权限快照。
 * 无论成功失败都必须结束 booting，否则首屏会一直停在"校验登录凭证"。
 * 失败时按未登录处理但不主动清 token：若失败是 401，http 层已经清理并触发上面的回调。
 */
export async function restoreSession(): Promise<void> {
  if (!getToken()) {
    auth.booting = false
    return
  }
  auth.loading = true
  try {
    auth.me = await request<MePayload>('/auth/me')
  } catch {
    auth.me = null
  } finally {
    auth.loading = false
    auth.booting = false
  }
}

/**
 * 手动刷新权限快照，用于后台调整角色/菜单后立即生效。
 * 与 restoreSession 不同，这里的错误会向上抛，交给调用方提示。
 */
export async function refreshMe(): Promise<void> {
  auth.me = await request<MePayload>('/auth/me')
}

/**
 * 账号密码登录。
 * 必须先 setToken 再 refreshMe：后者依赖 http 拦截器注入 Bearer，
 * 且登录响应里的权限/菜单可能不完整，最终以 /auth/me 为准。
 */
export async function loginAccount(payload: {
  username: string
  password: string
  captcha_id: string
  captcha_code: string
}): Promise<LoginResult> {
  // channel=b 声明这是 B 端管理后台登录，后端会拒绝普通用户账号，避免两套前端串用
  const data = await request<LoginResult>('/auth/login', {
    method: 'POST',
    data: { ...payload, channel: 'b' },
  })
  setToken(data.access_token)
  await refreshMe()
  return data
}

/**
 * 注册并自动登录，流程与 loginAccount 一致：先落 token，再用 /auth/me 建立会话快照。
 */
export async function registerAccount(payload: {
  username: string
  password: string
  nickname?: string | null
  email?: string | null
  phone?: string | null
  captcha_id: string
  captcha_code: string
}): Promise<void> {
  // 管理后台不开放自助注册，channel=b 会让后端直接拒绝；保留该调用仅为提示明确原因
  const data = await request<LoginResult>('/auth/register', {
    method: 'POST',
    data: { ...payload, channel: 'b' },
  })
  setToken(data.access_token)
  await refreshMe()
}

/**
 * 退出登录。
 * 即使后端登出接口失败也要清本地状态，避免用户卡在已登录界面；finally 保证一定清理。
 */
export async function logoutAccount(): Promise<void> {
  try {
    await request('/auth/logout', { method: 'POST' })
  } catch {
    // 会话已失效时直接清理本地状态
  } finally {
    clearToken()
    auth.me = null
  }
}

/**
 * 权限判定：is_admin 直接短路放行，否则按 perm_code 精确匹配。
 * 只用于前端菜单/按钮的展示控制，真正的资源校验仍在后端接口层，不能当作安全边界。
 */
export function hasPermission(code: string): boolean {
  const me = auth.me
  if (!me) return false
  return me.is_admin || me.permissions.includes(code)
}

/**
 * 获取图形验证码。登录与注册都必须先取，captcha_id 与用户输入的验证码一起提交，
 * 后端按 id 校验并做过期与次数限制。
 */
export function fetchCaptcha(): Promise<Captcha> {
  return request<Captcha>('/auth/captcha')
}

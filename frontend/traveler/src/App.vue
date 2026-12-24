<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import ChatPanel from './components/ChatPanel.vue'
import ChatWidget from './components/ChatWidget.vue'
import ExplorePanel from './components/ExplorePanel.vue'
import FileUploadPanel from './components/FileUploadPanel.vue'
import ProfilePanel from './components/ProfilePanel.vue'
import SearchPanel from './components/SearchPanel.vue'
import SharedTripView from './components/SharedTripView.vue'
import TipsPanel from './components/TipsPanel.vue'
import TripListPanel from './components/TripListPanel.vue'
import TripPanel from './components/TripPanel.vue'
import {
  api,
  API_BASE,
  resolveFileUrl,
  streamMessage,
  type AuthSession,
  type CaptchaResult,
} from './api/client'
import { clearToken, getToken } from './api/http'
import { debounce } from './utils/debounce'
import type {
  ConversationDetail,
  ConversationSummary,
  ExportRecord,
  Message,
  SlotInfo,
  ToolCallInfo,
  Trip,
  TripSummary,
  User,
  VersionCompare,
  VersionInfo,
} from './api/types'
import { formatDateTime } from './utils/format'

const STORAGE_KEY = 'traveler.open_id'
const NICKNAME_KEY = 'traveler.nickname'
// 公开分享链接形如 /?share=xxx，命中后直接渲染只读页，不进入登录与对话流程
const sharedToken = new URLSearchParams(window.location.search).get('share') || ''

const booting = ref(true)
const loggingIn = ref(false)
const openIdInput = ref('demo-traveler-001')
const nicknameInput = ref('旅行者')

type AuthTab = 'login' | 'register' | 'forgot'
const authTab = ref<AuthTab>('login')
const captcha = ref<CaptchaResult | null>(null)
const captchaLoading = ref(false)
const loginForm = reactive({ username: 'traveler', password: '', code: '' })
const registerForm = reactive({ username: '', password: '', nickname: '', email: '', phone: '', code: '' })
// 找回密码分两步：先取图形验证码换邮箱验证码，再凭验证码设置新密码
const forgotForm = reactive({ account: '', code: '', verifyCode: '', newPassword: '', stage: 'request' as 'request' | 'confirm' })
const forgotDebugCode = ref('')

const user = ref<User | null>(null)
const profileOpen = ref(false)

function openProfile() {
  if (!user.value) return
  profileOpen.value = true
}

function closeProfile() {
  profileOpen.value = false
}

function handleProfileUpdated(next: User) {
  user.value = next
  if (next.nickname) localStorage.setItem(NICKNAME_KEY, next.nickname)
  else localStorage.removeItem(NICKNAME_KEY)
  showToast('资料已更新')
}

function handleProfileLogout() {
  profileOpen.value = false
  void logout()
}

const conversations = ref<ConversationSummary[]>([])
const activeId = ref<number | null>(null)
const tripListOpen = ref(false)
const tipsOpen = ref(false)
const exploreOpen = ref(false)
const searchOpen = ref(false)
const filesOpen = ref(false)
const trips = ref<TripSummary[]>([])
const tripsLoading = ref(false)
const convPage = ref(1)
const convTotal = ref(0)
const convPageSize = 20
const loadingMore = ref(false)
const hasMoreConversations = computed(() => conversations.value.length < convTotal.value)

const messages = ref<Message[]>([])
const slots = ref<Record<string, SlotInfo>>({})
const missingSlots = ref<string[]>([])

const trip = ref<Trip | null>(null)
const versions = ref<VersionInfo[]>([])
const exportRecords = ref<ExportRecord[]>([])
const compareResult = ref<VersionCompare | null>(null)

const streaming = ref(false)
const busy = ref(false)
const draft = ref('')
const errorMsg = ref('')
const toast = ref('')
const toolCalls = ref<ToolCallInfo[]>([])
const degraded = ref<string[]>([])

const loggedIn = computed(() => Boolean(user.value))
const conversationTitle = computed(() => {
  if (activeId.value) {
    return conversations.value.find((item) => item.id === activeId.value)?.title || '新的旅行规划'
  }
  // 独立行程（会话已删除或原始会话不可用）直接用行程标题
  if (trip.value) return trip.value.trip?.title || trip.value.trip?.dest_cities || '我的行程'
  return '新的旅行规划'
})

const intentLabels: Record<string, string> = {
  NEW_PLAN: '新行程',
  ADJUST: '调整行程',
  CONSULT: '旅行咨询',
  BLOCKED: '已拦截',
}

function showToast(message: string) {
  toast.value = message
  window.setTimeout(() => {
    if (toast.value === message) toast.value = ''
  }, 3600)
}

async function afterLogin(nextUser: User) {
  user.value = nextUser
  localStorage.setItem(STORAGE_KEY, nextUser.open_id)
  if (nextUser.nickname) localStorage.setItem(NICKNAME_KEY, nextUser.nickname)
  await loadConversations()
  if (conversations.value.length) {
    await openConversation(conversations.value[0].id)
  }
}

async function refreshCaptcha() {
  if (captchaLoading.value) return
  captchaLoading.value = true
  try {
    captcha.value = await api.captcha()
  } catch (err) {
    showToast(err instanceof Error ? err.message : '验证码加载失败')
  } finally {
    captchaLoading.value = false
  }
}

function switchTab(tab: AuthTab) {
  authTab.value = tab
  if (tab === 'forgot') {
    forgotForm.stage = 'request'
    forgotForm.verifyCode = ''
    forgotForm.newPassword = ''
    forgotDebugCode.value = ''
  }
  if (!captcha.value) void refreshCaptcha()
}

async function submitPasswordLogin() {
  const cap = captcha.value
  if (!loginForm.username.trim() || !loginForm.password) {
    showToast('请输入账号与密码')
    return
  }
  if (!cap || !loginForm.code.trim()) {
    showToast('请输入图形验证码')
    return
  }
  loggingIn.value = true
  try {
    const session: AuthSession = await api.passwordLogin({
      username: loginForm.username.trim(),
      password: loginForm.password,
      captcha_id: cap.captcha_id,
      captcha_code: loginForm.code.trim(),
    })
    await afterLogin(session.user)
    showToast(`欢迎回来，${session.user.nickname || session.user.username}`)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '登录失败')
    loginForm.code = ''
    await refreshCaptcha()
  } finally {
    loggingIn.value = false
  }
}

async function submitRegister() {
  const cap = captcha.value
  if (!registerForm.username.trim() || !registerForm.password) {
    showToast('请填写用户名与密码')
    return
  }
  if (!cap || !registerForm.code.trim()) {
    showToast('请输入图形验证码')
    return
  }
  loggingIn.value = true
  try {
    const session: AuthSession = await api.register({
      username: registerForm.username.trim(),
      password: registerForm.password,
      nickname: registerForm.nickname.trim() || null,
      email: registerForm.email.trim() || null,
      phone: registerForm.phone.trim() || null,
      captcha_id: cap.captcha_id,
      captcha_code: registerForm.code.trim(),
    })
    await afterLogin(session.user)
    showToast('注册成功，已自动登录')
  } catch (err) {
    showToast(err instanceof Error ? err.message : '注册失败')
    registerForm.code = ''
    await refreshCaptcha()
  } finally {
    loggingIn.value = false
  }
}

async function submitForgot() {
  const cap = captcha.value
  if (!forgotForm.account.trim()) {
    showToast('请输入用户名或邮箱')
    return
  }
  if (!cap || !forgotForm.code.trim()) {
    showToast('请输入图形验证码')
    return
  }
  loggingIn.value = true
  try {
    const result = await api.forgotPassword(
      forgotForm.account.trim(),
      cap.captcha_id,
      forgotForm.code.trim(),
    )
    // 无论账号是否存在都进入下一步，避免通过界面差异探测账号
    forgotForm.stage = 'confirm'
    forgotForm.code = ''
    forgotDebugCode.value = result.debug_code || ''
    showToast(result.message)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '找回密码失败')
    forgotForm.code = ''
    await refreshCaptcha()
  } finally {
    loggingIn.value = false
  }
}

async function submitReset() {
  if (!/^\d{6}$/.test(forgotForm.verifyCode.trim())) {
    showToast('请输入 6 位数字验证码')
    return
  }
  if (!forgotForm.newPassword) {
    showToast('请输入新密码')
    return
  }
  loggingIn.value = true
  try {
    const result = await api.resetPassword(
      forgotForm.account.trim(),
      forgotForm.verifyCode.trim(),
      forgotForm.newPassword,
    )
    showToast(result.message)
    forgotForm.stage = 'request'
    forgotForm.verifyCode = ''
    forgotForm.newPassword = ''
    forgotForm.code = ''
    forgotDebugCode.value = ''
    authTab.value = 'login'
    loginForm.password = ''
    await refreshCaptcha()
  } catch (err) {
    showToast(err instanceof Error ? err.message : '重置失败')
  } finally {
    loggingIn.value = false
  }
}

async function doLogin() {
  const openId = openIdInput.value.trim()
  if (!openId || loggingIn.value) return
  loggingIn.value = true
  try {
    const logged = await api.login(openId, nicknameInput.value.trim() || undefined)
    await afterLogin(logged)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '登录失败')
  } finally {
    loggingIn.value = false
  }
}

const debouncedLogin = debounce(() => {
  void doLogin()
}, 400)

function submitLogin() {
  debouncedLogin()
}

async function logout() {
  try {
    await api.logout()
  } catch {
    // 会话可能已过期，本地清理仍需执行
  }
  localStorage.removeItem(STORAGE_KEY)
  localStorage.removeItem(NICKNAME_KEY)
  clearToken()
  user.value = null
  conversations.value = []
  activeId.value = null
  messages.value = []
  slots.value = {}
  missingSlots.value = []
  trip.value = null
  versions.value = []
  exportRecords.value = []
  compareResult.value = null
  errorMsg.value = ''
  profileOpen.value = false
  tripListOpen.value = false
  tipsOpen.value = false
  exploreOpen.value = false
  filesOpen.value = false
  trips.value = []
  convPage.value = 1
  convTotal.value = 0
}

async function loadConversations(reset = true) {
  if (!user.value) return
  try {
    const pageNo = reset ? 1 : convPage.value + 1
    const data = await api.listConversations(user.value.id, pageNo, convPageSize)
    convPage.value = data.page
    convTotal.value = data.total
    conversations.value = reset ? data.items : [...conversations.value, ...data.items]
  } catch (err) {
    showToast(err instanceof Error ? err.message : '会话列表加载失败')
  }
}

async function loadMoreConversations() {
  if (loadingMore.value || !hasMoreConversations.value) return
  loadingMore.value = true
  try {
    await loadConversations(false)
  } finally {
    loadingMore.value = false
  }
}

async function newConversation() {
  if (!user.value || streaming.value) return
  try {
    const created = await api.createConversation(user.value.id)
    await loadConversations()
    activeId.value = created.id
    messages.value = []
    slots.value = {}
    missingSlots.value = []
    trip.value = null
    versions.value = []
    exportRecords.value = []
    compareResult.value = null
    errorMsg.value = ''
  } catch (err) {
    showToast(err instanceof Error ? err.message : '新建会话失败')
  }
}

const pendingDelete = ref<ConversationSummary | null>(null)
const deleting = ref(false)

function askDelete(item: ConversationSummary) {
  if (streaming.value) return
  pendingDelete.value = item
}

async function confirmDelete() {
  const target = pendingDelete.value
  if (!target || deleting.value) return
  deleting.value = true
  try {
    await api.deleteConversation(target.id)
    pendingDelete.value = null
    conversations.value = conversations.value.filter((item) => item.id !== target.id)
    convTotal.value = Math.max(0, convTotal.value - 1)
    if (activeId.value === target.id) {
      activeId.value = null
      messages.value = []
      slots.value = {}
      missingSlots.value = []
      trip.value = null
      versions.value = []
      exportRecords.value = []
      compareResult.value = null
      errorMsg.value = ''
      if (conversations.value.length) await openConversation(conversations.value[0].id)
    }
    showToast('对话已删除，行程已保留在「我的行程」')
  } catch (err) {
    showToast(err instanceof Error ? err.message : '删除失败')
  } finally {
    deleting.value = false
  }
}

async function openConversation(conversationId: number) {
  if (streaming.value) return
  activeId.value = conversationId
  errorMsg.value = ''
  compareResult.value = null
  try {
    const detail: ConversationDetail = await api.conversationDetail(conversationId)
    applyDetail(detail)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '会话加载失败')
  }
}

function applyDetail(detail: ConversationDetail) {
  messages.value = detail.messages
  slots.value = detail.slots
  missingSlots.value = detail.missing_slots
  trip.value = detail.trip
  if (detail.trip) {
    void loadTripAux(detail.trip.id)
  } else {
    versions.value = []
    exportRecords.value = []
  }
}

async function loadTripAux(tripId: number) {
  try {
    const [versionRows, exportRows] = await Promise.all([
      api.versions(tripId),
      api.listExports(tripId),
    ])
    versions.value = versionRows
    exportRecords.value = exportRows
  } catch (err) {
    showToast(err instanceof Error ? err.message : '版本信息加载失败')
  }
}

async function openTripList() {
  if (!user.value || streaming.value) return
  tripListOpen.value = true
  await loadTrips()
}

async function loadTrips() {
  tripsLoading.value = true
  try {
    trips.value = await api.listTrips()
  } catch (err) {
    showToast(err instanceof Error ? err.message : '行程列表加载失败')
  } finally {
    tripsLoading.value = false
  }
}

function closeTripList() {
  tripListOpen.value = false
}

function openTips() {
  if (streaming.value) return
  tipsOpen.value = true
}

function openExplore() {
  if (streaming.value) return
  exploreOpen.value = true
}

function openFiles() {
  if (streaming.value) return
  filesOpen.value = true
}

async function shareTrip() {
  if (!trip.value || busy.value) return
  try {
    const data = await api.shareTrip(trip.value.id)
    const url = `${window.location.origin}${data.share_path}`
    try {
      await navigator.clipboard.writeText(url)
      showToast('分享链接已复制，可直接发给同行人')
    } catch {
      window.prompt('复制分享链接', url)
    }
  } catch (err) {
    showToast(err instanceof Error ? err.message : '分享失败')
  }
}

async function archiveTrip(tripId: number, archived: boolean) {
  try {
    await api.archiveTrip(tripId, archived)
    const flag = archived ? 1 : 0
    trips.value = trips.value.map((item) =>
      item.id === tripId ? { ...item, archived_flag: flag, archived_at: null } : item,
    )
    if (trip.value && trip.value.id === tripId) {
      trip.value = { ...trip.value, archived_flag: flag }
    }
    showToast(archived ? '行程已归档' : '行程已恢复')
  } catch (err) {
    showToast(err instanceof Error ? err.message : '操作失败')
  }
}

async function removeTrip(tripId: number) {
  if (!window.confirm('确认删除该行程？删除后不可恢复。')) return
  try {
    await api.deleteTrip(tripId)
    trips.value = trips.value.filter((item) => item.id !== tripId)
    if (trip.value && trip.value.id === tripId) {
      trip.value = null
      versions.value = []
      exportRecords.value = []
      compareResult.value = null
    }
    showToast('行程已删除')
  } catch (err) {
    showToast(err instanceof Error ? err.message : '删除失败')
  }
}

async function selectTrip(tripId: number) {
  const target = trips.value.find((item) => item.id === tripId)
  tripListOpen.value = false
  if (!target) return
  // 仍有关联会话时回到对话，保留多轮上下文；否则作为独立行程打开
  if (target.conversation_id) {
    await openConversation(target.conversation_id)
    return
  }
  await openStandaloneTrip(tripId)
}

async function openStandaloneTrip(tripId: number) {
  if (streaming.value) return
  activeId.value = null
  messages.value = []
  slots.value = {}
  missingSlots.value = []
  compareResult.value = null
  errorMsg.value = ''
  try {
    trip.value = await api.getTrip(tripId)
    await loadTripAux(tripId)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '行程加载失败')
  }
}

async function refreshConversation() {
  if (!activeId.value) return
  try {
    const detail = await api.conversationDetail(activeId.value)
    applyDetail(detail)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '会话刷新失败')
  }
}

async function sendMessage(text: string) {
  const content = text.trim()
  if (!content || streaming.value || !user.value) return
  errorMsg.value = ''
  draft.value = ''
  toolCalls.value = []
  degraded.value = []

  let conversationId = activeId.value
  if (!conversationId) {
    try {
      // 独立行程首次发言时自动续开会话，把行程绑定为当前上下文
      if (trip.value) {
        const resumed = await api.resumeTrip(trip.value.id)
        conversationId = resumed.conversation_id
        activeId.value = conversationId
      } else {
        const created = await api.createConversation(user.value.id)
        conversationId = created.id
        activeId.value = created.id
      }
      await loadConversations()
    } catch (err) {
      showToast(err instanceof Error ? err.message : '新建会话失败')
      return
    }
  }

  messages.value.push({
    id: -Date.now(),
    seq: messages.value.length + 1,
    role: 'USER',
    content,
    content_type: 'TEXT',
    intent: null,
    stream_flag: 0,
    created_at: new Date().toISOString(),
  })

  streaming.value = true
  try {
    await streamMessage(conversationId, content, null, (event, data) => {
      if (event === 'slots') {
        missingSlots.value = (data.missing_slots as string[]) || []
      } else if (event === 'tool') {
        toolCalls.value.push(data as unknown as ToolCallInfo)
      } else if (event === 'degrade') {
        degraded.value = (data.tools as string[]) || []
      } else if (event === 'chunk') {
        draft.value += (data.content as string) || ''
      } else if (event === 'done') {
        const nextTrip = data.trip as Trip | null
        if (nextTrip) trip.value = nextTrip
      } else if (event === 'error') {
        errorMsg.value = (data.message as string) || '行程生成失败'
      }
    })
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '流式请求失败'
  } finally {
    streaming.value = false
    draft.value = ''
    await refreshConversation()
    await loadConversations()
  }
}

function applyTrip(next: Trip) {
  trip.value = next
  void loadTripAux(next.id)
}

async function runTripAction(action: () => Promise<Trip>, successMessage?: string) {
  if (busy.value || !trip.value) return
  busy.value = true
  try {
    const next = await action()
    applyTrip(next)
    if (successMessage) showToast(successMessage)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '操作失败')
  } finally {
    busy.value = false
  }
}

function updateItem(
  itemId: number,
  payload: { start_time: string; end_time: string; note?: string },
) {
  if (!trip.value) return
  void runTripAction(() => api.updateItem(trip.value!.id, itemId, payload), '时段已更新')
}

// 换酒店：由 DayCard 选出候选酒店后回调，服务层会按新酒店价重算当晚住宿成本
function replaceLodging(lodgingId: number, hotelId: number) {
  if (!trip.value) return
  void runTripAction(
    () => api.replaceHotel(trip.value!.id, lodgingId, hotelId),
    '住宿已替换',
  )
}

function deleteItem(itemId: number) {
  if (!trip.value) return
  void runTripAction(() => api.deleteItem(trip.value!.id, itemId), '条目已删除')
}

function moveItem(itemId: number, direction: 'up' | 'down') {
  if (!trip.value) return
  void runTripAction(() => api.moveItem(trip.value!.id, itemId, direction))
}

function addItem(payload: {
  day_index: number
  ref_name: string
  start_time: string
  end_time: string
}) {
  if (!trip.value) return
  void runTripAction(
    () =>
      api.addItem(trip.value!.id, {
        day_index: payload.day_index,
        item_type: 'FREE',
        ref_name: payload.ref_name,
        start_time: payload.start_time,
        end_time: payload.end_time,
      }),
    '已添加条目',
  )
}

function replan() {
  if (!trip.value) return
  void runTripAction(() => api.replan(trip.value!.id), 'AI 已重新排布')
}

async function compareVersions(base: number, target: number) {
  if (!trip.value) return
  try {
    compareResult.value = await api.compareVersions(trip.value.id, base, target)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '版本对比失败')
  }
}

function activateVersion(versionId: number) {
  if (!trip.value) return
  void runTripAction(() => api.activateVersion(trip.value!.id, versionId), '已切换版本')
}

async function exportTrip(format: 'PDF' | 'LONG_IMAGE' | 'WECHAT_ARTICLE') {
  if (!trip.value || busy.value) return
  busy.value = true
  try {
    const record = await api.createExport(trip.value.id, format)
    const target = record.download_url || record.file_url
    if (record.status === 2 && target) {
      // 优先用带签名令牌的下载地址，避免公开静态目录被直接枚举
      window.open(resolveFileUrl(target), '_blank')
      showToast('导出完成')
    } else {
      showToast(record.fail_reason || '导出失败')
    }
    await loadTripAux(trip.value.id)
  } catch (err) {
    showToast(err instanceof Error ? err.message : '导出失败')
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  if (sharedToken) {
    booting.value = false
    return
  }
  const savedOpenId = localStorage.getItem(STORAGE_KEY)
  if (savedOpenId) {
    openIdInput.value = savedOpenId
    nicknameInput.value = localStorage.getItem(NICKNAME_KEY) || '旅行者'
  }
  // 有令牌则向服务端校验会话（Redis 中的凭证可能已被登出或过期）
  if (getToken()) {
    try {
      const session = await api.me()
      await afterLogin(session.user)
    } catch {
      clearToken()
    }
  }
  booting.value = false
  if (!user.value) await refreshCaptcha()
})
</script>

<template>
  <div class="app-shell">
    <a class="skip-link" href="#main-content">跳到主要内容</a>

    <SharedTripView v-if="sharedToken" :token="sharedToken" />

    <div v-else-if="booting" class="splash">
      <div class="splash-logo" />
      <p class="muted">正在进入旅行规划空间…</p>
    </div>

    <template v-else-if="!loggedIn">
      <div class="login-page">
        <div class="login-shell">
          <aside class="login-aside">
            <div class="aside-brand">
              <div class="splash-logo" />
              <span>旅行规划智能体</span>
            </div>
            <div class="aside-copy">
              <p class="aside-eyebrow">AI 行程规划</p>
              <h2>把一句话，<br />变成一份能出发的行程</h2>
              <p class="aside-sub">实时查天气、交通与住宿，自动核算预算，行程随时可改。</p>
            </div>
            <ul class="aside-points">
              <li>实时天气 / 交通 / 酒店数据</li>
              <li>预算自动核算与行程导出</li>
              <li>多版本对比与一键回滚</li>
            </ul>
            <div class="aside-route" aria-hidden="true">
              <span class="route-dot" />
              <span class="route-line" />
              <span class="route-dot" />
              <span class="route-line" />
              <span class="route-dot end" />
            </div>
          </aside>

          <div class="login-card">
            <div class="brand-block">
              <div class="splash-logo" />
              <h1>旅行规划智能体</h1>
              <p class="muted">一句话生成完整行程 · 实时查 · 自动算 · 随时改</p>
            </div>

          <div class="auth-tabs">
            <button
              type="button"
              class="auth-tab"
              :class="{ active: authTab === 'login' }"
              @click="switchTab('login')"
            >
              账号登录
            </button>
            <button
              type="button"
              class="auth-tab"
              :class="{ active: authTab === 'register' }"
              @click="switchTab('register')"
            >
              注册账号
            </button>
            <button
              type="button"
              class="auth-tab"
              :class="{ active: authTab === 'forgot' }"
              @click="switchTab('forgot')"
            >
              找回密码
            </button>
          </div>

          <form v-if="authTab === 'login'" class="login-form" @submit.prevent="submitPasswordLogin">
            <label>
              账号
              <input v-model="loginForm.username" name="username" type="text" autocomplete="username" spellcheck="false" placeholder="用户名，如 traveler" />
            </label>
            <label>
              密码
              <input v-model="loginForm.password" name="password" type="password" autocomplete="current-password" placeholder="请输入密码" />
            </label>
            <label>
              图形验证码
              <div class="captcha-row">
                <input v-model="loginForm.code" name="captcha_code" type="text" maxlength="8" autocomplete="off" spellcheck="false" placeholder="输入右侧字符" />
                <button type="button" class="captcha-img" aria-label="刷新图形验证码" title="点击刷新" @click="refreshCaptcha">
                  <img v-if="captcha" :src="captcha.image" alt="图形验证码" width="120" height="42" />
                  <span v-else class="captcha-loading">{{ captchaLoading ? '加载中…' : '点击获取' }}</span>
                </button>
              </div>
            </label>
            <button type="submit" class="login-btn" :disabled="loggingIn">
              {{ loggingIn ? '登录中…' : '登录并进入规划空间' }}
            </button>
          </form>

          <form v-else-if="authTab === 'register'" class="login-form" @submit.prevent="submitRegister">
            <label>
              用户名
              <input v-model="registerForm.username" name="username" type="text" autocomplete="username" spellcheck="false" placeholder="3-32 位字母、数字或下划线" />
            </label>
            <label>
              密码
              <input v-model="registerForm.password" name="password" type="password" autocomplete="new-password" placeholder="至少 8 位，需含字母与数字" />
            </label>
            <div class="form-grid">
              <label>
                昵称（可选）
                <input v-model="registerForm.nickname" name="nickname" type="text" autocomplete="nickname" placeholder="旅行者" />
              </label>
              <label>
                手机号（可选）
                <input v-model="registerForm.phone" name="phone" type="tel" inputmode="tel" autocomplete="tel" placeholder="用于找回密码" />
              </label>
            </div>
            <label>
              邮箱（可选）
              <input v-model="registerForm.email" name="email" type="email" autocomplete="email" spellcheck="false" placeholder="用于找回密码" />
            </label>
            <label>
              图形验证码
              <div class="captcha-row">
                <input v-model="registerForm.code" name="captcha_code" type="text" maxlength="8" autocomplete="off" spellcheck="false" placeholder="输入右侧字符" />
                <button type="button" class="captcha-img" aria-label="刷新图形验证码" title="点击刷新" @click="refreshCaptcha">
                  <img v-if="captcha" :src="captcha.image" alt="图形验证码" width="120" height="42" />
                  <span v-else class="captcha-loading">{{ captchaLoading ? '加载中…' : '点击获取' }}</span>
                </button>
              </div>
            </label>
            <button type="submit" class="login-btn" :disabled="loggingIn">
              {{ loggingIn ? '注册中…' : '注册并登录' }}
            </button>
          </form>

          <form v-else class="login-form" @submit.prevent="forgotForm.stage === 'confirm' ? submitReset() : submitForgot()">
            <template v-if="forgotForm.stage === 'request'">
              <label>
                用户名或邮箱
                <input v-model="forgotForm.account" name="account" type="text" autocomplete="username" spellcheck="false" placeholder="注册时使用的用户名或邮箱" />
              </label>
              <label>
                图形验证码
                <div class="captcha-row">
                  <input v-model="forgotForm.code" name="captcha_code" type="text" maxlength="8" autocomplete="off" spellcheck="false" placeholder="输入右侧字符" />
                  <button type="button" class="captcha-img" aria-label="刷新图形验证码" title="点击刷新" @click="refreshCaptcha">
                    <img v-if="captcha" :src="captcha.image" alt="图形验证码" width="120" height="42" />
                    <span v-else class="captcha-loading">{{ captchaLoading ? '加载中…' : '点击获取' }}</span>
                  </button>
                </div>
              </label>
              <button type="submit" class="login-btn" :disabled="loggingIn">
                {{ loggingIn ? '发送中…' : '发送邮箱验证码' }}
              </button>
              <p class="auth-note muted">验证码会发送到账号绑定的邮箱；未绑定邮箱请联系管理员。</p>
            </template>
            <template v-else>
              <label>
                邮箱验证码
                <input v-model="forgotForm.verifyCode" name="verify_code" type="text" inputmode="numeric" maxlength="6" autocomplete="one-time-code" spellcheck="false" placeholder="6 位数字验证码" />
              </label>
              <label>
                新密码
                <input v-model="forgotForm.newPassword" name="new_password" type="password" autocomplete="new-password" placeholder="至少 8 位，需含字母与数字" />
              </label>
              <button type="submit" class="login-btn" :disabled="loggingIn">
                {{ loggingIn ? '提交中…' : '确认重置密码' }}
              </button>
              <p class="auth-note muted">验证码 10 分钟内有效，最多输错 5 次。</p>
              <p v-if="forgotDebugCode" class="auth-note muted">联调验证码：{{ forgotDebugCode }}</p>
              <button type="button" class="link-btn" @click="switchTab('forgot'); refreshCaptcha()">未收到验证码？重新获取</button>
            </template>
          </form>

          <details class="demo-login">
            <summary>其他登录方式：OpenID 演示登录</summary>
            <form class="login-form" @submit.prevent="submitLogin">
              <label>
                账号标识
                <input v-model="openIdInput" name="open_id" type="text" spellcheck="false" placeholder="任意唯一标识，如 demo-traveler-001" />
              </label>
              <label>
                昵称（可选）
                <input v-model="nicknameInput" name="nickname" type="text" autocomplete="nickname" placeholder="旅行者" />
              </label>
              <button type="submit" class="login-btn ghost" :disabled="loggingIn || !openIdInput.trim()">
                {{ loggingIn ? '登录中…' : '以 OpenID 进入' }}
              </button>
            </form>
          </details>

          <p class="login-hint muted">
            登录凭证保存在当前标签页会话中，关闭即失效；接口地址
            <code>{{ API_BASE }}</code>
          </p>
          </div>
        </div>
      </div>
    </template>

    <template v-else>
      <aside class="sidebar">
        <div class="sidebar-brand">
          <div class="brand-dot" />
          <div class="brand-text">
            <span class="brand-name">旅行规划智能体</span>
            <span class="brand-sub">AI TRAVEL PLANNER</span>
          </div>
        </div>

        <button type="button" class="new-chat-btn" :disabled="streaming" @click="newConversation">
          + 新的规划
        </button>
        <button type="button" class="new-chat-btn new-chat-btn--ghost" :disabled="streaming" @click="openTripList">
          我的行程
        </button>
        <button type="button" class="new-chat-btn new-chat-btn--ghost" :disabled="streaming" @click="openTips">
          出行锦囊
        </button>
        <button type="button" class="new-chat-btn new-chat-btn--ghost" :disabled="streaming" @click="openExplore">
          景点酒店
        </button>
        <!-- 侧栏搜索入口，打开 SearchPanel 弹窗 -->
        <button type="button" class="new-chat-btn new-chat-btn--ghost" :disabled="streaming" @click="searchOpen = true">
          搜索资源
        </button>
        <button type="button" class="new-chat-btn new-chat-btn--ghost" :disabled="streaming" @click="openFiles">
          文件上传
        </button>

        <nav class="conversation-list">
          <div v-for="item in conversations" :key="item.id" class="conversation-row">
            <button
              type="button"
              class="conversation-item"
              :class="{ active: item.id === activeId }"
              @click="openConversation(item.id)"
            >
              <span class="conversation-title">{{ item.title || '未命名会话' }}</span>
              <span class="conversation-meta">
                <span>{{ intentLabels[item.last_intent || ''] || '规划中' }}</span>
                <span class="conversation-count">{{ item.message_count || 0 }} 条</span>
              </span>
              <span v-if="item.last_message_at" class="conversation-time">
                {{ formatDateTime(item.last_message_at) }}
              </span>
            </button>
            <button
              type="button"
              class="conversation-delete"
              :disabled="streaming"
              :aria-label="`删除规划：${item.title || '未命名会话'}`"
              title="删除规划"
              @click.stop="askDelete(item)"
            >
              <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
                <path d="M6 2h4a1 1 0 0 1 1 1v1h2.2a.6.6 0 1 1 0 1.2h-.5l-.6 8.1A1.6 1.6 0 0 1 10.5 15h-5a1.6 1.6 0 0 1-1.6-1.5L3.3 5.2h-.5a.6.6 0 0 1 0-1.2H5V3a1 1 0 0 1 1-1Zm1.2 1.2v.8h1.6V3.2H7.2Zm-1.9 1.9.6 8.2a.4.4 0 0 0 .4.4h5a.4.4 0 0 0 .4-.4l.6-8.2H5.3Z" fill="currentColor" />
              </svg>
            </button>
          </div>
          <p v-if="!conversations.length" class="sidebar-empty muted">
            还没有会话，直接输入旅行需求即可开始。
          </p>
          <button
            v-if="hasMoreConversations"
            type="button"
            class="load-more-btn"
            :disabled="loadingMore"
            @click="loadMoreConversations"
          >
            {{ loadingMore ? '加载中…' : '加载更多会话' }}
          </button>
        </nav>

        <div class="sidebar-footer">
          <button type="button" class="user-chip" title="查看个人信息" @click="openProfile">
            <span class="user-avatar">{{ (user?.nickname || '旅').slice(0, 1) }}</span>
            <span class="user-name">{{ user?.nickname || '旅行者' }}</span>
            <span class="user-chip-hint">资料</span>
          </button>
          <button type="button" class="logout-btn" @click="logout">退出</button>
        </div>
      </aside>

      <main id="main-content" class="workspace">
        <div class="workspace-head">
          <span class="workspace-title">{{ conversationTitle }}</span>
          <span class="workspace-sub muted">
            {{ activeId ? `会话 #${activeId}` : trip ? '独立行程：直接输入即可继续调整' : '新会话将在首次提问时创建' }}
          </span>
        </div>
        <div class="workspace-body">
          <ChatPanel
            :messages="messages"
            :draft="draft"
            :streaming="streaming"
            :slots="slots"
            :missing-slots="missingSlots"
            :tool-calls="toolCalls"
            :degraded="degraded"
            :error="errorMsg"
            :disabled="busy"
            @send="sendMessage"
          />
          <TripPanel
            :trip="trip"
            :versions="versions"
            :exports="exportRecords"
            :compare="compareResult"
            :busy="busy || streaming"
            @replan="replan"
            @export="exportTrip"
            @activate="activateVersion"
            @compare="compareVersions"
            @update-item="updateItem"
            @delete-item="deleteItem"
            @move-item="moveItem"
            @replace-lodging="replaceLodging"
            @share="shareTrip"
            @add-item="addItem"
          />
        </div>
      </main>

      <ProfilePanel
        v-if="profileOpen && user"
        :user="user"
        @close="closeProfile"
        @updated="handleProfileUpdated"
        @logout="handleProfileLogout"
      />

      <TripListPanel
        v-if="tripListOpen"
        :items="trips"
        :loading="tripsLoading"
        @close="closeTripList"
        @select="selectTrip"
        @archive="archiveTrip"
        @remove="removeTrip"
      />

      <TipsPanel v-if="tipsOpen" @close="tipsOpen = false" />

      <ExplorePanel v-if="exploreOpen" @close="exploreOpen = false" />

      <!-- 搜索弹窗，组件在 components/SearchPanel.vue -->
      <SearchPanel v-if="searchOpen" @close="searchOpen = false" />

      <FileUploadPanel v-if="filesOpen" @close="filesOpen = false" />

      <ChatWidget v-if="user" :user="user" />

      <transition name="fade">
        <div
          v-if="pendingDelete"
          class="confirm-mask"
          role="dialog"
          aria-modal="true"
          aria-labelledby="confirm-title"
        >
          <div class="confirm-box">
            <h3 id="confirm-title">删除这个规划？</h3>
            <p class="confirm-text">
              「{{ pendingDelete.title || '未命名会话' }}」的对话记录会移除，行程会保留在「我的行程」中，对话删除后不可恢复。
            </p>
            <div class="confirm-actions">
              <button type="button" class="confirm-btn ghost" :disabled="deleting" @click="pendingDelete = null">
                取消
              </button>
              <button type="button" class="confirm-btn danger" :disabled="deleting" @click="confirmDelete">
                {{ deleting ? '删除中…' : '确认删除' }}
              </button>
            </div>
          </div>
        </div>
      </transition>
    </template>

    <transition name="toast">
      <div v-if="toast" class="toast" role="status" aria-live="polite">{{ toast }}</div>
    </transition>
  </div>
</template>

<style scoped>
.app-shell {
  height: 100vh;
  display: flex;
  overflow: hidden;
  background: var(--bg);
}

.skip-link {
  position: absolute;
  left: 12px;
  top: -48px;
  z-index: 100;
  padding: 8px 14px;
  border-radius: 8px;
  background: var(--ink);
  color: #fff;
  font-size: 13px;
  text-decoration: none;
  transition: top 0.15s ease;
}

.skip-link:focus-visible {
  top: 12px;
}

.splash {
  margin: auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}

.splash-logo {
  position: relative;
  width: 56px;
  height: 56px;
  border-radius: 16px;
  background: var(--accent);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.18),
    0 10px 24px rgba(15, 118, 110, 0.24);
}

/* 罗盘缺口环：以出行方向为意象的品牌记号，替代装饰性渐变色块 */
.splash-logo::after {
  content: '';
  position: absolute;
  inset: 13px;
  border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, 0.82);
  border-right-color: transparent;
  transform: rotate(-45deg);
}

.login-page {
  width: 100%;
  height: 100%;
  display: grid;
  place-items: center;
  padding: 28px;
  overflow: auto;
}

.login-shell {
  width: min(980px, 100%);
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 24px;
  box-shadow: 0 30px 70px -42px rgba(15, 23, 42, 0.5);
  overflow: hidden;
}

.login-aside {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 26px;
  padding: 36px 34px 30px;
  background: linear-gradient(168deg, #0b4a44, #08312d 62%, #072522);
  color: #e8f6f3;
}

.aside-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 14px;
  font-weight: 600;
}

.aside-brand .splash-logo {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.12);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.24);
}

.aside-brand .splash-logo::after {
  inset: 9px;
  border-width: 1.5px;
  border-color: rgba(255, 255, 255, 0.9);
  border-right-color: transparent;
}

.aside-copy {
  margin-top: auto;
}

.aside-eyebrow {
  margin: 0 0 10px;
  font-size: 11.5px;
  letter-spacing: 0.18em;
  text-transform: uppercase;
  color: #7fd8cd;
}

.aside-copy h2 {
  margin: 0;
  font-size: 29px;
  line-height: 1.34;
  font-weight: 650;
  letter-spacing: -0.01em;
  color: #fff;
}

.aside-sub {
  margin: 14px 0 0;
  max-width: 34ch;
  font-size: 13px;
  line-height: 1.7;
  color: rgba(232, 246, 243, 0.72);
}

.aside-points {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 9px;
  font-size: 12.5px;
  color: rgba(232, 246, 243, 0.82);
}

.aside-points li {
  display: flex;
  align-items: center;
  gap: 8px;
}

.aside-points li::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #5eead4;
  flex-shrink: 0;
}

.aside-route {
  display: flex;
  align-items: center;
  margin-top: 4px;
}

.route-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.42);
}

.route-dot.end {
  background: #5eead4;
  box-shadow: 0 0 0 4px rgba(94, 234, 212, 0.16);
}

.route-line {
  width: 34px;
  height: 1px;
  margin: 0 6px;
  background: rgba(255, 255, 255, 0.22);
}

.login-card {
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 34px 36px;
}

.brand-block {
  display: none;
  text-align: center;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

@media (max-width: 900px) {
  .login-shell {
    grid-template-columns: 1fr;
  }

  .login-aside {
    display: none;
  }

  .login-card {
    padding: 30px 26px;
  }

  .brand-block {
    display: flex;
  }
}

.brand-block .splash-logo {
  width: 48px;
  height: 48px;
  border-radius: 15px;
  margin-bottom: 4px;
}

.brand-block h1 {
  margin: 0;
  font-size: 22px;
  color: var(--ink);
}

.brand-block p {
  margin: 0;
  font-size: 13px;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 26px;
}

.login-form label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.login-form input {
  font: inherit;
  font-size: 14px;
  color: var(--ink);
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line-strong);
  background: #fff;
}

.login-form input:focus {
  outline: 2px solid var(--accent-ring);
  border-color: var(--accent);
}

.login-btn {
  margin-top: 6px;
  padding: 11px 16px;
  border: none;
  border-radius: 10px;
  background: var(--accent);
  color: #fff;
  font: inherit;
  font-size: 14px;
  cursor: pointer;
}

.login-btn:hover:not(:disabled) {
  background: var(--accent-strong);
}

.login-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.login-hint {
  margin: 18px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  text-align: center;
}

.login-hint code {
  background: var(--panel-alt);
  padding: 1px 5px;
  border-radius: 4px;
}

.auth-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  margin-top: 22px;
  padding: 4px;
  background: var(--panel-alt);
  border-radius: 12px;
}

.auth-tab {
  padding: 8px 6px;
  border: none;
  border-radius: 9px;
  background: transparent;
  font: inherit;
  font-size: 12.5px;
  color: var(--text-muted);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.auth-tab:hover {
  color: var(--ink);
}

.auth-tab.active {
  background: #fff;
  color: var(--accent-strong);
  font-weight: 600;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
}

.captcha-row {
  display: flex;
  align-items: stretch;
  gap: 8px;
}

.captcha-row input {
  flex: 1;
  min-width: 0;
}

.captcha-img {
  width: 120px;
  height: 42px;
  flex-shrink: 0;
  padding: 0;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: #fff;
  overflow: hidden;
  cursor: pointer;
}

.captcha-img img {
  width: 100%;
  height: 100%;
  display: block;
  object-fit: cover;
}

.captcha-loading {
  font-size: 11.5px;
  color: var(--text-muted);
}

.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.auth-note {
  margin: 2px 0 0;
  font-size: 11.5px;
  text-align: center;
}

.link-btn {
  align-self: center;
  margin: 0;
  padding: 2px 4px;
  border: none;
  background: none;
  color: var(--accent-strong);
  font-size: 12px;
  cursor: pointer;
}

.link-btn:hover {
  text-decoration: underline;
}

.login-btn.ghost {
  background: #fff;
  color: var(--accent-strong);
  border: 1px solid var(--line-strong);
}

.login-btn.ghost:hover:not(:disabled) {
  background: var(--accent-soft);
}

.demo-login {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px dashed var(--line);
}

.demo-login summary {
  font-size: 12px;
  color: var(--text-muted);
  cursor: pointer;
  list-style: none;
  text-align: center;
}

.demo-login summary::-webkit-details-marker {
  display: none;
}

.demo-login summary:hover {
  color: var(--accent-strong);
}

.demo-login .login-form {
  margin-top: 14px;
}

@media (max-width: 520px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
}

.sidebar {
  width: 264px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border-right: 1px solid var(--line);
  padding: 18px 14px 14px;
  gap: 14px;
}

.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 6px 4px;
}

.brand-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.brand-name {
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
  line-height: 1.2;
}

.brand-sub {
  font-size: 9.5px;
  letter-spacing: 0.14em;
  color: var(--text-muted);
}

.brand-dot {
  position: relative;
  width: 30px;
  height: 30px;
  border-radius: 9px;
  background: var(--accent);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.16);
  flex-shrink: 0;
}

.brand-dot::after {
  content: '';
  position: absolute;
  inset: 7px;
  border-radius: 50%;
  border: 1.5px solid rgba(255, 255, 255, 0.82);
  border-right-color: transparent;
  transform: rotate(-45deg);
}

.new-chat-btn {
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  padding: 10px 12px;
  border-radius: 12px;
  border: none;
  background: var(--accent);
  color: #fff;
  cursor: pointer;
  transition: background 0.15s, transform 0.15s;
}

.new-chat-btn:hover:not(:disabled) {
  background: var(--accent-strong);
  transform: translateY(-1px);
}

.new-chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.new-chat-btn--ghost {
  margin-top: 8px;
  background: transparent;
  color: var(--ink);
  border: 1px solid var(--line-strong);
}

.new-chat-btn--ghost:hover:not(:disabled) {
  background: var(--accent-soft);
  color: var(--accent-strong);
}

.conversation-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.conversation-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid transparent;
  background: transparent;
  cursor: pointer;
  font: inherit;
  color: var(--text);
  transition: background 0.15s;
}

.conversation-item:hover {
  background: var(--panel-alt);
}

.conversation-item.active {
  background: var(--accent-soft);
  border-color: transparent;
  box-shadow: inset 3px 0 0 var(--accent);
}

.conversation-row {
  position: relative;
}

.conversation-row .conversation-item {
  padding-right: 36px;
  width: 100%;
}

.conversation-delete {
  position: absolute;
  top: 50%;
  right: 8px;
  transform: translateY(-50%);
  width: 24px;
  height: 24px;
  padding: 0;
  display: grid;
  place-items: center;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.15s, background 0.15s, color 0.15s;
}

.conversation-row:hover .conversation-delete,
.conversation-row:focus-within .conversation-delete {
  opacity: 1;
}

.conversation-delete:hover:not(:disabled) {
  background: #fdecec;
  color: #b42318;
}

.conversation-delete:disabled {
  opacity: 0;
  cursor: not-allowed;
}

@media (hover: none) {
  .conversation-delete {
    opacity: 1;
  }
}

.confirm-mask {
  position: fixed;
  inset: 0;
  z-index: 90;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(15, 23, 42, 0.32);
  backdrop-filter: blur(2px);
}

.confirm-box {
  width: min(360px, 100%);
  padding: 20px;
  border-radius: 16px;
  border: 1px solid var(--line);
  background: var(--panel);
  box-shadow: var(--shadow);
}

.confirm-box h3 {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
}

.confirm-text {
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-muted);
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 18px;
}

.confirm-btn {
  padding: 8px 14px;
  border-radius: 10px;
  border: 1px solid transparent;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.confirm-btn.ghost {
  border-color: var(--line-strong);
  background: transparent;
  color: var(--ink);
}

.confirm-btn.ghost:hover:not(:disabled) {
  background: var(--panel-alt);
}

.confirm-btn.danger {
  background: #d92d20;
  color: #fff;
}

.confirm-btn.danger:hover:not(:disabled) {
  background: #b42318;
}

.confirm-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.16s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

.conversation-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-meta {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-muted);
}

.conversation-count {
  color: var(--text-muted);
}

.conversation-time {
  font-size: 10.5px;
  color: #9aa3ad;
}

.sidebar-empty {
  font-size: 12px;
  padding: 10px;
  line-height: 1.6;
}

.load-more-btn {
  margin-top: 6px;
  padding: 7px 10px;
  border-radius: 9px;
  border: 1px dashed var(--line-strong);
  background: transparent;
  font: inherit;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}

.load-more-btn:hover:not(:disabled) {
  color: var(--accent-strong);
  border-color: var(--accent);
}

.load-more-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.sidebar-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-top: 1px solid var(--line);
  padding-top: 10px;
}

.user-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 4px 8px;
  margin-left: -4px;
  border: none;
  border-radius: 10px;
  background: none;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s;
}

.user-chip:hover {
  background: var(--panel-alt);
}

.user-chip:focus-visible {
  outline: 2px solid var(--accent-ring);
  outline-offset: 1px;
}

.user-chip-hint {
  font-size: 10.5px;
  color: var(--text-muted);
  padding: 2px 6px;
  border-radius: 999px;
  border: 1px solid var(--line);
  flex-shrink: 0;
}

.user-avatar {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--accent-strong);
  display: grid;
  place-items: center;
  font-size: 12px;
  flex-shrink: 0;
}

.user-name {
  font-size: 12.5px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logout-btn {
  border: none;
  background: none;
  font: inherit;
  font-size: 11.5px;
  color: var(--text-muted);
  cursor: pointer;
  padding: 2px 4px;
}

.logout-btn:hover {
  color: #b91c1c;
}

.workspace {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.workspace-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 16px 26px;
  border-bottom: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.86);
  backdrop-filter: blur(8px);
  position: sticky;
  top: 0;
  z-index: 5;
}

.workspace-title {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace-sub {
  font-size: 11px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--panel-alt);
  border: 1px solid var(--line);
  color: var(--text-muted);
  white-space: nowrap;
}

.workspace-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(360px, 0.9fr) minmax(420px, 1.1fr);
}

.toast {
  position: fixed;
  left: 50%;
  bottom: 28px;
  transform: translateX(-50%);
  background: rgba(15, 23, 42, 0.9);
  color: #fff;
  font-size: 13px;
  padding: 9px 16px;
  border-radius: 999px;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.28);
  z-index: 50;
}

.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.2s, transform 0.2s;
}

.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(6px);
}

@media (max-width: 1024px) {
  .sidebar {
    width: 200px;
  }

  .workspace-body {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(280px, 42%) 1fr;
  }

  .workspace-head {
    padding: 10px 16px;
  }
}
</style>

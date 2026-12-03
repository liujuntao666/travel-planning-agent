<script setup lang="ts">
// 旅行顾问聊天浮窗：负责会话初始化、乐观发送、未读计数与断线提示。
// 连接、心跳、重发与补拉全部由 ChatClient 承担，本组件只维护渲染所需的本地状态。
// 生命周期约束：挂载时先拉会话再建连，卸载时必须 close，避免离开页面后仍占用长连接。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { request } from '../api/http'
import {
  ChatClient,
  newClientId,
  type ChatMessage,
  type ChatStatus,
  type ChatThreadInfo,
} from '../api/chat'
import { timeText } from '../utils/format'
import type { User } from '../api/types'

const props = defineProps<{ user: User }>()

const open = ref(false)
const ready = ref(false)
const threadId = ref(0)
const messages = ref<ChatMessage[]>([])
const status = ref<ChatStatus>('offline')
const unread = ref(0)
const input = ref('')
const errorMsg = ref('')
const scroller = ref<HTMLElement | null>(null)
const inputEl = ref<HTMLTextAreaElement | null>(null)

let client: ChatClient | null = null
let errorTimer = 0

// 空状态下的引导问题，点击即直接发送，降低首次使用门槛。
const quickQuestions = [
  '预算怎么分配更合理？',
  '帮我推荐离景区近的酒店',
  '行程节奏能再慢一点吗？',
]

const statusLabel = computed(() => {
  if (!ready.value) return '连接中'
  if (status.value === 'online') return '在线'
  if (status.value === 'connecting') return '连接中'
  return '已断开，重连中'
})

const connected = computed(() => status.value === 'online')

// 优先用 client_id 作为身份：本地消息在 ACK 前只有它，ACK 后服务端 id 才回填，
// 用 client_id 做 key 可以让同一条消息在两次渲染之间保持同一个 DOM 节点。
function keyOf(message: ChatMessage): string {
  return message.client_id ? `c:${message.client_id}` : `i:${message.id}`
}

// seq 为 0 的是尚未被服务端确认的本地消息，排在最后；同 seq 时用时间兜底保持稳定顺序。
function sortMessages(list: ChatMessage[]): ChatMessage[] {
  return [...list].sort((a, b) => {
    const sa = a.seq || Number.MAX_SAFE_INTEGER
    const sb = b.seq || Number.MAX_SAFE_INTEGER
    if (sa !== sb) return sa - sb
    return (a.created_at || '').localeCompare(b.created_at || '')
  })
}

// 幂等合并：以 key 去重，服务端版本覆盖本地乐观版本；
// 断线补拉与实时推送两条路径都会调用它，重复数据不会产生重复气泡。
function merge(incoming: ChatMessage[]) {
  const map = new Map<string, ChatMessage>()
  for (const message of messages.value) map.set(keyOf(message), message)
  for (const message of incoming) {
    const key = keyOf(message)
    const existing = map.get(key)
    if (existing) {
      existing.id = message.id
      existing.seq = message.seq
      existing.read_flag = message.read_flag
      existing.status = 'sent'
    } else {
      map.set(key, { ...message, status: 'sent' })
    }
  }
  messages.value = sortMessages([...map.values()])
  void scrollToBottom()
}

// 必须等 nextTick：DOM 更新后再读 scrollHeight，否则新气泡的高度还没计入。
async function scrollToBottom() {
  await nextTick()
  const el = scroller.value
  if (el) el.scrollTop = el.scrollHeight
}

// 4 秒后自动消失；只有内容仍是同一条错误时才清除，避免旧计时器把新错误提前抹掉。
function showError(message: string) {
  errorMsg.value = message
  window.clearTimeout(errorTimer)
  errorTimer = window.setTimeout(() => {
    if (errorMsg.value === message) errorMsg.value = ''
  }, 4000)
}

// 已读游标只统计顾问消息的最大 seq；WS 负责实时广播给顾问端，
// HTTP 接口作为连接不可用时的兜底，两边语义一致，重复调用无副作用。
function markRead() {
  if (!client || !threadId.value) return
  const maxSeq = messages.value
    .filter((message) => message.sender_role === 'ADVISOR' && message.seq > 0)
    .reduce((max, message) => Math.max(max, message.seq), 0)
  unread.value = 0
  if (!maxSeq) return
  client.read(maxSeq)
  void request(`/chat/threads/${threadId.value}/read`, {
    method: 'POST',
    data: { seq: maxSeq },
  }).catch(() => undefined)
}

// 面板关闭时只累加未读，不打断用户当前操作；面板打开时立即推进已读游标。
function handleIncoming(message: ChatMessage) {
  merge([message])
  if (message.sender_role !== 'ADVISOR') return
  if (open.value) markRead()
  else unread.value += 1
}

// 乐观更新：先用负数 id 与 client_id 占位插入，收到 ACK 后由 onAck 回填真实 id/seq，
// 超过重试上限则由 onFailed 标记为失败，避免界面一直停在"发送中"。
function submit(text?: string) {
  const content = (text ?? input.value).trim()
  if (!content || !client) return
  const local: ChatMessage = {
    id: -Date.now(),
    seq: 0,
    sender_id: props.user.id,
    sender_role: 'USER',
    content,
    client_id: newClientId(),
    read_flag: 0,
    created_at: new Date().toISOString(),
    status: 'sending',
  }
  messages.value = sortMessages([...messages.value, local])
  client.send(local)
  input.value = ''
  errorMsg.value = ''
  void scrollToBottom()
  void nextTick(() => inputEl.value?.focus())
}

// Enter 发送、Shift+Enter 换行；isComposing 用于跳过中文输入法的候选词确认，
// 否则用户按回车选词时会把半成品内容直接发出去。
function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submit()
  }
}

// 手动重连复用同一实例，pending 队列仍然保留，连上后会自动重发未确认消息。
function reconnect() {
  errorMsg.value = ''
  client?.connect()
}

// 先通过 HTTP 拿到（或创建）会话，再建立 WebSocket：threadId 是握手参数，顺序不能反。
// finally 里置 ready，保证初始化失败时 UI 也不会一直停在"连接中"。
async function init() {
  try {
    const info = await request<ChatThreadInfo>('/chat/thread')
    threadId.value = info.thread_id
    unread.value = info.unread
    client = new ChatClient({
      threadId: info.thread_id,
      onMessage: handleIncoming,
      onAck: (clientId, seq, id) => {
        const target = messages.value.find((message) => message.client_id === clientId)
        if (!target) return
        // 原地回填字段而不是替换对象，避免 Vue 重建节点导致气泡闪动。
        target.seq = seq
        target.id = id
        target.status = 'sent'
        messages.value = sortMessages(messages.value)
      },
      onFailed: (clientId) => {
        const target = messages.value.find((message) => message.client_id === clientId)
        if (target) target.status = 'failed'
      },
      onSync: (list) => merge(list),
      onRead: (seq) => {
        // 顾问端的已读游标：己方（USER）且 seq 不超过游标的消息即为已读。
        for (const message of messages.value) {
          if (message.sender_role === 'USER' && message.seq > 0 && message.seq <= seq) {
            message.read_flag = 1
          }
        }
      },
      onStatus: (next) => {
        status.value = next
      },
      onError: showError,
    })
    client.connect()
  } catch (err) {
    showError(err instanceof Error ? err.message : '聊天服务初始化失败')
  } finally {
    ready.value = true
  }
}

// 打开时清未读、补一次已读、滚到底并聚焦输入框，让用户可以直接输入。
function toggle() {
  open.value = !open.value
  if (open.value) {
    unread.value = 0
    markRead()
    void scrollToBottom()
    void nextTick(() => inputEl.value?.focus())
  }
}

function close() {
  open.value = false
}

// Esc 只收起面板，不销毁连接，下次打开仍是同一个会话。
function onWindowKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) close()
}

// watch 作为兜底：除 toggle 外，任何把 open 置为 true 的路径都应触发同样的打开行为。
watch(open, (value) => {
  if (value) {
    unread.value = 0
    markRead()
    void scrollToBottom()
  }
})

// 挂载即初始化，同时注册全局 Esc 监听（面板不一定持有焦点）。
onMounted(() => {
  void init()
  window.addEventListener('keydown', onWindowKeydown)
})

// 卸载时必须清理错误计时器、全局监听与长连接，否则组件销毁后仍可能触发状态更新。
onBeforeUnmount(() => {
  window.clearTimeout(errorTimer)
  window.removeEventListener('keydown', onWindowKeydown)
  client?.close()
})
</script>

<template>
  <div class="chat-widget">
    <transition name="panel">
      <section v-if="open" class="chat-box" role="dialog" aria-label="旅行顾问实时聊天">
        <header class="chat-box-head">
          <div class="advisor-avatar">顾</div>
          <div class="advisor-meta">
            <strong>旅行顾问</strong>
            <span class="conn" :class="status">
              <i class="dot" />{{ statusLabel }}
            </span>
          </div>
          <button type="button" class="icon-btn" aria-label="收起聊天" @click="close">×</button>
        </header>

        <!-- 消息 key 取 keyOf：本地 client_id 在 ACK 回填 id 后仍不变，避免气泡节点被重建 -->
        <div ref="scroller" class="chat-box-body">
          <div class="notice">会话已加密传输，消息按序号可靠投递；断线后会自动补齐。</div>
          <div v-if="!messages.length" class="chat-empty">
            <p>你好，我是你的旅行顾问。行程、预算、住宿、交通都可以问我。</p>
            <div class="quick-list">
              <button
                v-for="question in quickQuestions"
                :key="question"
                type="button"
                class="quick-btn"
                @click="submit(question)"
              >
                {{ question }}
              </button>
            </div>
          </div>

          <div
            v-for="message in messages"
            :key="keyOf(message)"
            class="row"
            :class="message.sender_role === 'USER' ? 'mine' : 'theirs'"
          >
            <div class="bubble">
              <p class="content">{{ message.content }}</p>
              <span class="meta">
                {{ timeText(message.created_at?.slice(11)) }}
                <template v-if="message.sender_role === 'USER'">
                  · {{ message.status === 'failed' ? '发送失败' : message.status === 'sending' ? '发送中' : message.read_flag ? '已读' : '已送达' }}
                </template>
              </span>
            </div>
          </div>
        </div>

        <p v-if="errorMsg" class="chat-error">{{ errorMsg }}</p>

        <footer class="chat-box-foot">
          <div v-if="!connected" class="offline-bar">
            连接已断开
            <button type="button" class="retry-btn" @click="reconnect">重新连接</button>
          </div>
          <div class="composer">
            <textarea
              ref="inputEl"
              v-model="input"
              rows="1"
              placeholder="输入你想咨询的问题…"
              @keydown="onKeydown"
            />
            <button type="button" class="send" :disabled="!input.trim() || !connected" @click="submit()">
              发送
            </button>
          </div>
        </footer>
      </section>
    </transition>

    <!-- 窄屏由 CSS 隐藏文案、只留圆形图标；未读数超过 99 统一显示为 99+ -->
    <button
      type="button"
      class="launcher"
      :class="{ active: open }"
      :aria-label="open ? '收起旅行顾问聊天' : '打开旅行顾问聊天'"
      @click="toggle"
    >
      <span class="launcher-avatar">
        <span class="launcher-icon">💬</span>
        <i class="presence" :class="status" />
      </span>
      <span class="launcher-text">
        <strong>旅行顾问</strong>
        <small>{{ statusLabel }}</small>
      </span>
      <span v-if="unread" class="badge">{{ unread > 99 ? '99+' : unread }}</span>
    </button>
  </div>
</template>

<style scoped>
.chat-widget {
  position: fixed;
  right: 24px;
  bottom: 24px;
  z-index: 60;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 12px;
}

.launcher {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 10px;
  height: 58px;
  padding: 0 20px 0 9px;
  border-radius: 999px;
  border: 1px solid var(--accent-strong);
  background: var(--accent);
  color: #fff;
  cursor: pointer;
  box-shadow: 0 14px 30px -12px var(--accent-ring), 0 4px 10px -6px rgba(15, 23, 42, 0.4);
  transition: transform 0.16s ease, box-shadow 0.16s ease, background 0.16s ease;
}

/* 首次出现时脉冲三次，吸引注意后自动停止，避免长期动效干扰阅读 */
.launcher::after {
  content: "";
  position: absolute;
  inset: -1px;
  border-radius: inherit;
  pointer-events: none;
  animation: launcher-pulse 2.6s ease-out 3;
}

.launcher:hover {
  transform: translateY(-2px);
  background: var(--accent-strong);
  box-shadow: 0 20px 38px -14px var(--accent-ring), 0 8px 16px -10px rgba(15, 23, 42, 0.45);
}

.launcher:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
}

.launcher.active {
  background: var(--accent-strong);
}

.launcher-avatar {
  position: relative;
  width: 40px;
  height: 40px;
  flex: none;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.16);
  display: grid;
  place-items: center;
}

.launcher-icon {
  font-size: 19px;
  line-height: 1;
}

.launcher-text {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
  text-align: left;
}

.launcher-text strong {
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.01em;
}

.launcher-text small {
  font-size: 11px;
  opacity: 0.78;
}

.badge {
  position: absolute;
  top: -7px;
  right: -6px;
  min-width: 19px;
  height: 19px;
  padding: 0 5px;
  border-radius: 999px;
  border: 2px solid var(--panel);
  background: #d92d20;
  color: #fff;
  font-size: 11px;
  line-height: 15px;
  text-align: center;
  box-sizing: border-box;
}

.presence {
  position: absolute;
  right: -1px;
  bottom: -1px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 2px solid var(--accent);
  background: #9aa0a6;
}

.launcher.active .presence {
  border-color: var(--accent-strong);
}

.presence.online {
  background: #12b76a;
}

.presence.connecting {
  background: #f79009;
}

@keyframes launcher-pulse {
  0% {
    box-shadow: 0 0 0 0 rgba(15, 118, 110, 0.38);
  }
  70% {
    box-shadow: 0 0 0 16px rgba(15, 118, 110, 0);
  }
  100% {
    box-shadow: 0 0 0 0 rgba(15, 118, 110, 0);
  }
}

@media (prefers-reduced-motion: reduce) {
  .launcher::after {
    animation: none;
  }

  .launcher:hover {
    transform: none;
  }
}

.chat-box {
  width: 360px;
  height: 540px;
  max-height: calc(100vh - 140px);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: var(--shadow);
  overflow: hidden;
}

.chat-box-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--line);
}

.advisor-avatar {
  width: 34px;
  height: 34px;
  border-radius: 11px;
  background: var(--accent);
  color: #fff;
  display: grid;
  place-items: center;
  font-weight: 600;
}

.advisor-meta {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
  flex: 1;
}

.advisor-meta strong {
  font-size: 14px;
  color: var(--ink);
}

.conn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.conn .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #9aa0a6;
}

.conn.online .dot {
  background: #12b76a;
}

.conn.connecting .dot {
  background: #f79009;
}

.icon-btn {
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--text-muted);
  font-size: 18px;
  cursor: pointer;
}

.icon-btn:hover {
  background: var(--panel-alt);
  color: var(--ink);
}

.chat-box-body {
  flex: 1;
  overflow-y: auto;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: var(--panel-alt);
}

.notice {
  font-size: 11px;
  color: var(--text-muted);
  text-align: center;
  padding: 4px 8px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.7);
}

.chat-empty {
  margin: auto 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  color: var(--text);
  font-size: 13px;
}

.quick-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quick-btn {
  text-align: left;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px dashed var(--line-strong);
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  cursor: pointer;
}

.quick-btn:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.row {
  display: flex;
}

.row.mine {
  justify-content: flex-end;
}

.bubble {
  max-width: 82%;
  padding: 9px 12px;
  border-radius: 4px 12px 12px 12px;
  background: #fff;
  border: 1px solid var(--line);
  font-size: 13.5px;
  line-height: 1.6;
  word-break: break-word;
}

.row.mine .bubble {
  background: var(--accent);
  border-color: transparent;
  color: #fff;
  border-radius: 12px 4px 12px 12px;
}

.content {
  margin: 0;
  white-space: pre-wrap;
}

.meta {
  display: block;
  margin-top: 3px;
  font-size: 10.5px;
  opacity: 0.6;
}

.chat-error {
  padding: 6px 16px;
  font-size: 12px;
  color: #b42318;
  background: #fdecec;
}

.chat-box-foot {
  border-top: 1px solid var(--line);
  padding: 10px 12px 12px;
}

.offline-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: #b25a1c;
  background: #fff6e5;
  border-radius: 8px;
  padding: 6px 10px;
  margin-bottom: 8px;
}

.retry-btn {
  border: none;
  background: transparent;
  color: var(--accent-strong);
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
}

.composer {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  border: 1px solid var(--line-strong);
  border-radius: 14px;
  padding: 6px 6px 6px 12px;
  background: #fff;
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-ring);
}

.composer textarea {
  flex: 1;
  border: none;
  resize: none;
  font: inherit;
  font-size: 13.5px;
  line-height: 1.5;
  padding: 6px 0;
  max-height: 96px;
  background: transparent;
  color: var(--ink);
}

.composer textarea:focus {
  outline: none;
}

.send {
  padding: 8px 14px;
  border: none;
  border-radius: 10px;
  background: var(--accent);
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.send:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.panel-enter-active,
.panel-leave-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}

.panel-enter-from,
.panel-leave-to {
  opacity: 0;
  transform: translateY(8px) scale(0.98);
}

@media (max-width: 520px) {
  .chat-widget {
    right: 12px;
    bottom: 12px;
  }

  .launcher {
    height: 54px;
    padding: 0 7px;
    gap: 0;
  }

  .launcher-text {
    display: none;
  }

  .launcher-avatar {
    width: 40px;
    height: 40px;
    background: transparent;
  }

  .chat-box {
    width: calc(100vw - 24px);
    height: calc(100vh - 120px);
  }
}
</style>

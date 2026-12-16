// 实时聊天通道：与后端 /chat/ws 维持长连接，并承载消息可靠投递的全部状态机。
// 仅被 ChatWidget.vue 使用；本模块不持有任何 UI 状态，所有事件通过 options 回调向上抛。
// 关键不变量：同一会话内 seq 单调递增；client_id 是发送幂等键，重发必须复用同一个值；
// lastSeq 是增量同步游标，除握手基线外只增不减，重连后以它向服务端补拉缺失消息。
import { API_BASE, getToken } from './http'

// ══════════════════════════════════════════════════════════════════
// 【答辩讲解 · 实时聊天与 WebSocket（前端）】
// 前端和后端保持一条长连接，断线会自动重连：
// - 心跳：每 30 秒发一次 ping，10 秒没收到 pong 就断开重连；
// - 重发：消息发出 3 秒没收到 ACK，就带着同一个 client_id 重发；
// - 重连：指数退避 1s → 2s → 4s … 最多 30 秒，加一点随机抖动，
//   避免后端重启后所有客户端同时重连；
// - 补消息：重连后先补拉断线期间的消息（sync），再重发未确认消息，
//   顺序反了会让本地消息插到历史消息前面。
// 后端负责鉴权和消息存储，前端负责连接状态和重连节奏。
// ══════════════════════════════════════════════════════════════════
// ── 讲稿对应关系（答辩时按"讲稿第几页"找代码）─────────────────────
//   第 2 页 · WebSocket 是什么            → connect、startHeartbeat、scheduleReconnect
//   第 3 页 第4点 · ACK 超时重发           → pushPending
//   第 3 页 第5点 · 断线后增量补消息        → requestSync、dispatch
//   握手鉴权本身在后端（chat.py 的 _load_user）
// ────────────────────────────────────────────────────────────────

export type ChatRole = 'USER' | 'ADVISOR' | 'SYSTEM'
export type ChatStatus = 'connecting' | 'online' | 'offline'

export interface ChatMessage {
  id: number
  // 服务端在会话内分配的递增序号，也是增量同步与已读游标的依据；本地未确认消息固定为 0。
  seq: number
  sender_id: number | null
  sender_role: ChatRole
  content: string
  // 客户端生成的幂等键：服务端据此去重，ACK 之前也用它把服务端消息对回本地临时消息。
  client_id?: string | null
  read_flag: number
  created_at: string | null
  // 仅前端使用：sending 为本地乐观态，sent 表示已收到 ACK 或来自服务端。
  status?: 'sending' | 'sent' | 'failed'
}

// 聊天会话摘要，用于初始化时确定 threadId 与未读数。
export interface ChatThreadInfo {
  thread_id: number
  title: string | null
  last_seq: number
  last_message_at: string | null
  unread: number
  online: boolean
}

// 回调即输出：上层只关心"发生了什么"，连接内部的重试与队列由 ChatClient 自行消化。
interface ChatClientOptions {
  threadId: number
  onMessage: (message: ChatMessage) => void
  onAck: (clientId: string, seq: number, id: number) => void
  onFailed: (clientId: string) => void
  onSync: (messages: ChatMessage[]) => void
  onRead: (seq: number) => void
  onStatus: (status: ChatStatus) => void
  onError: (message: string) => void
}

// 服务端与反向代理一般在 60s 左右清理空闲连接，30s 心跳留出一倍余量。
const HEARTBEAT_MS = 30_000
// 发出 ping 后 10s 内没有 pong 即判定为半开连接：浏览器不会主动通知网络中断，
// 必须靠主动 close 走重连，否则会出现"显示在线但收不到消息"。
const PONG_TIMEOUT_MS = 10_000
// 服务端先落库再回 ACK；超时未收到就按同一 client_id 重发，服务端会去重。
const ACK_TIMEOUT_MS = 3_000
// 指数退避的上限，长时间断网时重连间隔不会无限膨胀。
const MAX_RETRY_DELAY_MS = 30_000

/**
 * 拼接 WebSocket 地址。
 * 浏览器原生 WebSocket 不支持自定义请求头，token 只能放在 query 上，
 * 后端在握手阶段校验（JWT + Redis 会话 + 用户状态），不通过会直接拒绝升级。
 */
function wsUrl(threadId: number, token: string): string {
  // 同源部署时 API_BASE 是相对路径（/api/v1），浏览器原生 WebSocket 不接受相对地址，
  // 必须按页面协议拼成 ws/wss 绝对地址：https 页面下直接用 http 拼 ws 会被判为混合内容。
  const base = /^https?:\/\//i.test(API_BASE)
    ? API_BASE.replace(/^http/i, 'ws')
    : `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}${API_BASE.startsWith('/') ? API_BASE : `/${API_BASE}`}`
  return `${base}/chat/ws?token=${encodeURIComponent(token)}&thread_id=${threadId}`
}

/**
 * 生成发送幂等键。
 * crypto.randomUUID 只在 secure context（https 或 localhost）可用，
 * 因此保留时间戳加随机数的降级实现，保证内网 http 部署也能正常工作。
 */
export function newClientId(): string {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && 'randomUUID' in cryptoObj) return cryptoObj.randomUUID()
  return `c-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

/**
 * 单会话 WebSocket 客户端。
 * 一个实例只服务一个 thread，切换会话必须重建实例；组件卸载时调用方负责 close()。
 * 内部处理握手鉴权、心跳探活、ACK 超时重发、增量同步与指数退避重连，
 * 对外只暴露 connect / close / send / read 四个动作。
 */
export class ChatClient {
  private ws: WebSocket | null = null
  private options: ChatClientOptions
  private retry = 0
  private closedByUser = false
  private heartbeatTimer = 0
  private pongTimer = 0
  private awaitingPong = false
  private reconnectTimer = 0
  // 待确认消息队列，key 为 client_id；attempts 是已发送次数，timer 是本次 ACK 的超时计时器。
  private pending = new Map<string, { message: ChatMessage; attempts: number; timer: number }>()
  // 本连接已确认的最大 seq，只增不减；重连后作为增量同步的游标。
  private lastSeq = 0

  constructor(options: ChatClientOptions) {
    this.options = options
  }

  /**
   * 建立连接并启动心跳。
   * 没有 token 时直接置为 offline，不发起握手，避免被后端以 4401 拒绝。
   * 这里不会主动关闭旧连接，调用方应在确认断开后（如手动重连）再调用。
   */
  connect(): void {
    this.closedByUser = false
    const token = getToken()
    if (!token) {
      this.options.onStatus('offline')
      return
    }
    this.options.onStatus('connecting')
    let socket: WebSocket
    try {
      socket = new WebSocket(wsUrl(this.options.threadId, token))
    } catch {
      // 地址非法或浏览器限制时不会抛 onclose，必须在这里手动进入重连流程。
      this.scheduleReconnect()
      return
    }
    this.ws = socket

    socket.onopen = () => {
      // 只有握手成功才清零，否则退避间隔会一直停在较大值。
      this.retry = 0
      this.options.onStatus('online')
      this.startHeartbeat()
      // 先补拉断线期间的消息，再重发未确认消息；顺序反了会让本地消息插到历史消息前面。
      this.requestSync()
      this.flushPending()
    }

    socket.onmessage = (event) => {
      // 兼容纯文本 pong：部分网关会直接回 "pong" 而不是 JSON 帧。
      if (event.data === 'pong') {
        this.awaitingPong = false
        return
      }
      let payload: Record<string, unknown>
      try {
        payload = JSON.parse(event.data) as Record<string, unknown>
      } catch {
        // 非 JSON 帧（探活、代理注入内容等）直接忽略，不能打断连接。
        return
      }
      this.dispatch(payload)
    }

    socket.onclose = () => {
      this.stopHeartbeat()
      this.ws = null
      this.options.onStatus('offline')
      // 用户主动 close() 时 closedByUser 已置 true，不再自动重连。
      if (!this.closedByUser) this.scheduleReconnect()
    }

    socket.onerror = () => {
      // onerror 之后浏览器必定再触发 onclose，重连统一交给 onclose，避免重复调度。
      this.options.onError('聊天连接异常，正在重试')
    }
  }

  /**
   * 主动断开并清空待发队列。
   * 关闭后不会自动重连；尚未确认的消息会被丢弃，调用方如需保留应在关闭前处理。
   * 使用 1000 正常关闭码，避免后端把它记成异常断线。
   */
  close(): void {
    this.closedByUser = true
    this.stopHeartbeat()
    window.clearTimeout(this.reconnectTimer)
    for (const entry of this.pending.values()) window.clearTimeout(entry.timer)
    this.pending.clear()
    this.ws?.close(1000)
    this.ws = null
    this.options.onStatus('offline')
  }

  /**
   * 提交一条待发送消息。
   * 必须先有 client_id：它是重发时的幂等键，缺失则直接丢弃。
   * 消息先进入 pending 再尝试发送，因此断线期间调用也不会丢，连上后统一 flush。
   */
  send(message: ChatMessage): void {
    if (!message.client_id) return
    this.pending.set(message.client_id, { message, attempts: 0, timer: 0 })
    this.pushPending(message.client_id)
  }

  /**
   * 上报已读游标。seq 为 0 时忽略，避免把"没有消息"误报成已读。
   * 后端按 seq <= 游标批量置位，并广播给会话内对端，重复上报是幂等的。
   */
  read(seq: number): void {
    if (!seq) return
    this.transmit({ type: 'read', seq })
  }

  /**
   * 分发服务端帧。除握手基线外，游标推进都用 max，保证 lastSeq 不会因乱序帧回退；
   * 发现 seq 跳号立即补拉，避免一条丢失导致后续消息全部对不上。
   */
  // 讲稿：第3页 第5点（seq 跳号说明中间丢消息，立刻 sync 补拉）
  private dispatch(payload: Record<string, unknown>): void {
    const type = payload.type as string
    if (type === 'pong') {
      this.awaitingPong = false
      return
    }
    if (type === 'ready') {
      // 握手确认帧：服务端给出会话当前最大 seq 作为基线，随后主动补拉断线期间的消息。
      this.lastSeq = Number(payload.last_seq || 0)
      this.requestSync()
      return
    }
    if (type === 'ack') {
      // ACK 表示消息已落库并分配了 id/seq；清除待发项与超时计时器，防止被重复重发。
      const clientId = String(payload.client_id || '')
      const entry = this.pending.get(clientId)
      if (entry) {
        window.clearTimeout(entry.timer)
        this.pending.delete(clientId)
      }
      this.lastSeq = Math.max(this.lastSeq, Number(payload.seq || 0))
      this.options.onAck(clientId, Number(payload.seq || 0), Number(payload.id || 0))
      return
    }
    if (type === 'message') {
      const message = payload.message as ChatMessage
      if (!message) return
      // seq 跳号说明中间有丢失（代理截断、漏帧等），先补拉再交给上层渲染。
      if (message.seq > this.lastSeq + 1) this.requestSync()
      this.lastSeq = Math.max(this.lastSeq, message.seq)
      this.options.onMessage(message)
      return
    }
    if (type === 'sync') {
      // 服务端单次最多回 500 条；这里只推进游标，去重与排序由上层 merge 负责。
      const messages = (payload.messages as ChatMessage[]) || []
      for (const message of messages) {
        this.lastSeq = Math.max(this.lastSeq, message.seq)
      }
      this.options.onSync(messages)
      return
    }
    if (type === 'read') {
      // 对端已读回执，上层据此把己方消息标记为已读。
      this.options.onRead(Number(payload.seq || 0))
      return
    }
    if (type === 'error') {
      // 业务错误（空内容、超长等）只提示，不重连，连接本身仍然可用。
      this.options.onError(String(payload.message || '消息发送失败'))
    }
  }

  /**
   * 底层发送。连接不可用时不排队（可靠性由 send 的 pending 队列保证），
   * 只负责把状态置为 offline 并触发重连，避免心跳/已读等非关键帧堆积。
   */
  private transmit(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload))
      return
    }
    this.options.onStatus('offline')
    this.scheduleReconnect()
  }

  /**
   * 请求增量同步。last_seq 是本连接已确认的最大序号，
   * 服务端只返回它之后的消息，因此不会重复拉取整段历史。
   */
  // 讲稿：第3页 第5点（断线重连后按 last_seq 增量补消息）
  private requestSync(): void {
    this.transmit({ type: 'sync', last_seq: this.lastSeq })
  }

  /**
   * 重连成功后重发所有未确认消息。
   * 重复投递由服务端的 client_id 唯一约束兜底，这里可以无条件重发。
   */
  private flushPending(): void {
    for (const clientId of this.pending.keys()) this.pushPending(clientId)
  }

  /**
   * 发送单条待确认消息并挂起 ACK 计时器。
   * attempts 记录已发送次数，达到 3 次仍未 ACK 就判失败并移出队列；
   * 每次重发都要先清掉旧计时器，否则旧计时器会提前触发下一轮。
   */
  // 讲稿：第3页 第4点（3 秒没 ACK 就用同一个 client_id 重发）
  private pushPending(clientId: string): void {
    const entry = this.pending.get(clientId)
    if (!entry) return
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return
    this.ws.send(
      JSON.stringify({
        type: 'send',
        client_id: clientId,
        content: entry.message.content,
      }),
    )
    entry.attempts += 1
    window.clearTimeout(entry.timer)
    entry.timer = window.setTimeout(() => {
      const current = this.pending.get(clientId)
      if (!current) return
      if (current.attempts >= 3) {
        this.pending.delete(clientId)
        this.options.onFailed(clientId)
        return
      }
      this.pushPending(clientId)
    }, ACK_TIMEOUT_MS)
  }

  /**
   * 启动心跳。每 30s 发一次 ping 并用 awaitingPong 标记是否已收到响应；
   * 超时后主动 close，让 onclose 统一走重连，避免在这里重复调度重连。
   */
  // 讲稿：第2页（心跳 30s 一次，10s 没 pong 就主动断开重连）
  private startHeartbeat(): void {
    this.stopHeartbeat()
    this.heartbeatTimer = window.setInterval(() => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return
      this.awaitingPong = true
      this.ws.send(JSON.stringify({ type: 'ping' }))
      window.clearTimeout(this.pongTimer)
      this.pongTimer = window.setTimeout(() => {
        if (this.awaitingPong) {
          this.options.onError('心跳超时，正在重连')
          this.ws?.close()
        }
      }, PONG_TIMEOUT_MS)
    }, HEARTBEAT_MS)
  }

  /**
   * 停止心跳并清除等待标记。重连与主动关闭前都必须调用，防止计时器泄漏。
   */
  private stopHeartbeat(): void {
    window.clearInterval(this.heartbeatTimer)
    window.clearTimeout(this.pongTimer)
    this.awaitingPong = false
  }

  /**
   * 指数退避重连：1s、2s、4s… 封顶 30s，再叠加 0-300ms 随机抖动，
   * 避免后端重启后大量客户端在同一时刻集中重连。
   * closedByUser 为 true 时直接返回，保证 close() 之后连接不会"复活"。
   */
  // 讲稿：第2页（指数退避 1s→2s→4s…最多 30s，避免所有客户端同时重连）
  private scheduleReconnect(): void {
    if (this.closedByUser) return
    this.options.onStatus('offline')
    const delay = Math.min(1000 * 2 ** this.retry, MAX_RETRY_DELAY_MS) + Math.random() * 300
    this.retry += 1
    window.clearTimeout(this.reconnectTimer)
    this.reconnectTimer = window.setTimeout(() => this.connect(), delay)
  }
}

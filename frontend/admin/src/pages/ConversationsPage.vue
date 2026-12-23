<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import ModalDialog from '../components/ModalDialog.vue'
import { request } from '../api/http'
import type { PageResult } from '../api/types'

interface ConversationRow {
  id: number
  user_id: number
  username: string | null
  title: string | null
  last_intent: string | null
  message_count: number | null
  current_trip_id: number | null
  last_message_at: string | null
  created_at: string | null
}

interface ConversationMessage {
  id: number
  seq: number
  role: string
  content: string | null
  intent: string | null
  latency_ms: number | null
  created_at: string | null
}

const rows = ref<ConversationRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const filters = reactive({ keyword: '' })
const messages = ref<ConversationMessage[]>([])
const active = ref<ConversationRow | null>(null)
const messageLoading = ref(false)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<ConversationRow>>('/admin/conversations', {
      params: {
        keyword: filters.keyword.trim() || undefined,
        page: page.value,
        page_size: pageSize.value,
        sort: 'id:desc',
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '会话加载失败'
  } finally {
    loading.value = false
  }
}

async function openMessages(row: ConversationRow) {
  active.value = row
  messageLoading.value = true
  messages.value = []
  try {
    const data = await request<PageResult<ConversationMessage>>(
      `/admin/conversations/${row.id}/messages`,
      { params: { page: 1, page_size: 100, sort: 'seq:asc' } },
    )
    messages.value = data.items
  } catch (err) {
    error.value = err instanceof Error ? err.message : '消息加载失败'
  } finally {
    messageLoading.value = false
  }
}

function search() {
  page.value = 1
  void load()
}

function turnPage(delta: number) {
  const next = page.value + delta
  if (next < 1 || next > totalPages.value) return
  page.value = next
  void load()
}

onMounted(load)
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>会话管理</h2>
        <p>规划会话只读视图：看用户问了什么、最后意图与消息明细，便于复盘生成质量。</p>
      </div>
      <span class="status-pill">共 {{ total }} 条</span>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="filters.keyword" class="input" placeholder="会话标题" @keyup.enter="search" />
      <button class="btn" @click="search">查询</button>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>用户</th>
            <th>标题</th>
            <th>最后意图</th>
            <th>消息数</th>
            <th>关联行程</th>
            <th>最后消息</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="8" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="8" class="empty">暂无会话</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td class="mono">{{ row.id }}</td>
            <td class="muted small">{{ row.username || `#${row.user_id}` }}</td>
            <td>{{ row.title || '(未命名)' }}</td>
            <td><code class="chip mono">{{ row.last_intent || '-' }}</code></td>
            <td class="muted">{{ row.message_count ?? 0 }}</td>
            <td class="muted small">{{ row.current_trip_id ? `#${row.current_trip_id}` : '-' }}</td>
            <td class="muted small">{{ row.last_message_at?.replace('T', ' ').slice(0, 16) || '-' }}</td>
            <td><button class="btn ghost" type="button" @click="openMessages(row)">明细</button></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="pager">
      <span class="muted small">第 {{ page }} / {{ totalPages }} 页</span>
      <div class="pager-actions">
        <button class="btn ghost" :disabled="page <= 1" @click="turnPage(-1)">上一页</button>
        <button class="btn ghost" :disabled="page >= totalPages" @click="turnPage(1)">下一页</button>
      </div>
    </div>

    <ModalDialog
      v-if="active"
      wide
      :title="`会话 #${active.id}`"
      :subtitle="`${active.username || '未知用户'} · ${active.message_count ?? 0} 条消息`"
      @close="active = null"
    >
      <p v-if="messageLoading" class="muted small">加载中…</p>
      <p v-else-if="!messages.length" class="muted small">暂无消息</p>
      <div v-for="message in messages" :key="message.id" class="msg-row">
        <div class="msg-head">
          <code class="chip mono">{{ message.role }}</code>
          <span class="muted small">#{{ message.seq }} · {{ message.created_at?.replace('T', ' ').slice(0, 19) }}</span>
        </div>
        <p class="msg-body">{{ message.content || '（空）' }}</p>
      </div>
    </ModalDialog>
  </section>
</template>

<style scoped>
.msg-row {
  border-bottom: 1px dashed var(--line);
  padding: 8px 0;
}
.msg-head {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 4px;
}
.msg-body {
  margin: 0;
  font-size: 12.5px;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>

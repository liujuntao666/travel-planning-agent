<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { PageResult, ToolCallLog } from '../api/types'

const rows = ref<ToolCallLog[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const filters = reactive({ trace_id: '', conversation_id: '', trip_id: '', status: '', tool_type: '' })

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<ToolCallLog>>('/tool-logs', {
      params: {
        trace_id: filters.trace_id.trim(),
        conversation_id: filters.conversation_id || undefined,
        trip_id: filters.trip_id || undefined,
        status: filters.status,
        tool_type: filters.tool_type.trim(),
        page: page.value,
        page_size: pageSize.value,
        sort: 'id:desc',
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '日志加载失败'
  } finally {
    loading.value = false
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
        <h2>工具日志</h2>
        <p>外部工具调用与降级记录，可按链路 ID、会话、行程与状态排障。</p>
      </div>
      <span class="status-pill">共 {{ total }} 条</span>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="filters.trace_id" class="input" placeholder="Trace ID" @keyup.enter="search" />
      <input v-model="filters.conversation_id" class="input" placeholder="会话 ID" @keyup.enter="search" />
      <input v-model="filters.trip_id" class="input" placeholder="行程 ID" @keyup.enter="search" />
      <input v-model="filters.tool_type" class="input" placeholder="工具类型" @keyup.enter="search" />
      <select v-model="filters.status" class="input select" @change="search">
        <option value="">全部状态</option>
        <option value="SUCCESS">成功</option>
        <option value="FAIL">失败</option>
        <option value="TIMEOUT">超时</option>
      </select>
      <button class="btn" @click="search">查询</button>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>工具类型</th>
            <th>状态</th>
            <th>降级</th>
            <th>耗时</th>
            <th>结果数</th>
            <th>链路</th>
            <th>调用时间</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="8" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="8" class="empty">暂无日志</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td class="mono">{{ row.id }}</td>
            <td><code class="chip mono">{{ row.tool_type }}</code></td>
            <td>
              <span class="status-dot" :class="{ on: row.status === 'SUCCESS' }">{{ row.status }}</span>
            </td>
            <td>
              <span v-if="row.degrade_flag" class="chip strong">已降级</span>
              <span v-else class="muted">-</span>
            </td>
            <td class="muted">{{ row.cost_ms ?? '-' }} ms</td>
            <td class="muted">{{ row.result_count ?? '-' }}</td>
            <td class="mono small">{{ row.trace_id || '-' }}</td>
            <td class="muted small">{{ row.called_at?.replace('T', ' ') || '-' }}</td>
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
  </section>
</template>

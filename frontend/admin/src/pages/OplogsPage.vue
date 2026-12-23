<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { OperationLog, PageResult } from '../api/types'

// 操作日志：只读列表，点击行展开 before/after 快照对比，便于审计与排障。
// 菜单与接口权限由后端 system:oplog:read 控制，这里不再提供任何写操作。
const rows = ref<OperationLog[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const expandedId = ref<number | null>(null)
const filters = reactive({ operator: '', module: '', action: '', start: '', end: '' })

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
// 模块下拉的候选值；输入框允许手输，后端出现新模块时无需改前端
const MODULE_OPTIONS = ['rbac', 'ops', 'dict', 'file', 'auth', 'trip', 'export']

async function load() {
  loading.value = true
  error.value = ''
  expandedId.value = null
  try {
    const data = await request<PageResult<OperationLog>>('/admin/operations', {
      params: {
        operator: filters.operator.trim(),
        module: filters.module.trim(),
        action: filters.action.trim(),
        start: filters.start,
        end: filters.end,
        page: page.value,
        page_size: pageSize.value,
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '操作日志加载失败'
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

function toggleRow(row: OperationLog) {
  expandedId.value = expandedId.value === row.id ? null : row.id
}

// 后端存的是 JSON 字符串，格式化后更易读；解析失败时原样展示，避免吞掉脏数据
function pretty(raw: string | null): string {
  if (!raw) return '（无）'
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}

function targetText(row: OperationLog): string {
  if (!row.target_type && !row.target_id) return '-'
  const id = row.target_id === null || row.target_id === undefined ? '' : `#${row.target_id}`
  return `${row.target_type || '-'}${id}`
}

onMounted(load)
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>操作日志</h2>
        <p>管理端写操作的审计记录，点击任意行可展开变更前后快照。</p>
      </div>
      <span class="status-pill">共 {{ total }} 条</span>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="filters.operator" class="input" placeholder="操作人" @keyup.enter="search" />
      <input
        v-model="filters.module"
        class="input"
        list="oplog-modules"
        placeholder="模块，如 rbac"
        @keyup.enter="search"
      />
      <datalist id="oplog-modules">
        <option v-for="item in MODULE_OPTIONS" :key="item" :value="item" />
      </datalist>
      <input v-model="filters.action" class="input" placeholder="动作，如 update" @keyup.enter="search" />
      <label class="range-field">
        开始
        <input v-model="filters.start" class="input" type="datetime-local" />
      </label>
      <label class="range-field">
        结束
        <input v-model="filters.end" class="input" type="datetime-local" />
      </label>
      <button class="btn" @click="search">查询</button>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>时间</th>
            <th>操作人</th>
            <th>模块</th>
            <th>动作</th>
            <th>对象</th>
            <th>结果</th>
            <th>IP</th>
            <th>Trace</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="8" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="8" class="empty">暂无操作日志</td>
          </tr>
          <template v-for="row in rows" :key="row.id">
            <tr class="row-clickable" :class="{ expanded: expandedId === row.id }" @click="toggleRow(row)">
              <td class="muted small">{{ row.created_at?.replace('T', ' ') || '-' }}</td>
              <td>{{ row.operator_name || row.operator_id || '-' }}</td>
              <td><code class="chip mono">{{ row.module }}</code></td>
              <td class="muted">{{ row.action }}</td>
              <td class="mono small">{{ targetText(row) }}</td>
              <td>
                <span class="status-dot" :class="{ on: row.result === 'SUCCESS' }">
                  {{ row.result || '-' }}
                </span>
              </td>
              <td class="mono small">{{ row.ip || '-' }}</td>
              <td class="mono small">{{ row.trace_id || '-' }}</td>
            </tr>
            <tr v-if="expandedId === row.id" class="detail-row">
              <td colspan="8">
                <p v-if="row.summary" class="detail-summary">{{ row.summary }}</p>
                <div class="detail-grid">
                  <div class="detail-pane">
                    <span class="detail-title">变更前</span>
                    <pre class="json-block">{{ pretty(row.before_json) }}</pre>
                  </div>
                  <div class="detail-pane">
                    <span class="detail-title">变更后</span>
                    <pre class="json-block">{{ pretty(row.after_json) }}</pre>
                  </div>
                </div>
              </td>
            </tr>
          </template>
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

<style scoped>
.range-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}

.row-clickable {
  cursor: pointer;
}

.row-clickable.expanded {
  background: var(--accent-soft);
}

.detail-row td {
  background: var(--panel-alt);
  padding: 14px;
}

.detail-summary {
  margin: 0 0 10px;
  font-size: 12.5px;
  color: var(--text);
}

.detail-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

@media (max-width: 960px) {
  .detail-grid {
    grid-template-columns: 1fr;
  }
}

.detail-pane {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.detail-title {
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.4px;
  color: var(--muted);
}

/* 快照可能很长：等宽字体 + 固定最大高度，超出部分内部滚动，避免撑破表格 */
.json-block {
  margin: 0;
  max-height: 260px;
  overflow: auto;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--panel);
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-all;
}
</style>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { PageResult } from '../api/types'

interface ExportRow {
  id: number
  export_no: string
  trip_id: number
  trip_title: string | null
  username: string | null
  format: string
  status: number
  file_size: number | null
  page_count: number | null
  degrade_notice_count: number | null
  fail_reason: string | null
  expired: boolean
  download_url: string | null
  created_at: string | null
}

const rows = ref<ExportRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const filters = reactive({ format: '', status: '' })

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
const FORMAT_LABEL: Record<string, string> = {
  PDF: 'PDF',
  LONG_IMAGE: '长图',
  WECHAT_ARTICLE: '公众号长文',
}
const STATUS_LABEL: Record<number, string> = { 1: '处理中', 2: '成功', 3: '失败' }

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<ExportRow>>('/admin/exports', {
      params: {
        format: filters.format || undefined,
        status: filters.status || undefined,
        page: page.value,
        page_size: pageSize.value,
        sort: 'id:desc',
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '导出记录加载失败'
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

function sizeText(value: number | null) {
  if (!value) return '-'
  return value > 1024 * 1024 ? `${(value / 1024 / 1024).toFixed(1)} MB` : `${Math.ceil(value / 1024)} KB`
}

onMounted(load)
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>导出记录</h2>
        <p>导出流水只读视图：格式、成功与否、降级提示数量；成功记录提供短时签名下载链接。</p>
      </div>
      <span class="status-pill">共 {{ total }} 条</span>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <select v-model="filters.format" class="input select" @change="search">
        <option value="">全部格式</option>
        <option value="PDF">PDF</option>
        <option value="LONG_IMAGE">长图</option>
        <option value="WECHAT_ARTICLE">公众号长文</option>
      </select>
      <select v-model="filters.status" class="input select" @change="search">
        <option value="">全部状态</option>
        <option value="1">处理中</option>
        <option value="2">成功</option>
        <option value="3">失败</option>
      </select>
      <button class="btn" @click="search">查询</button>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>导出号</th>
            <th>行程</th>
            <th>用户</th>
            <th>格式</th>
            <th>状态</th>
            <th>大小</th>
            <th>降级提示</th>
            <th>时间</th>
            <th>文件</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="10" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="10" class="empty">暂无导出记录</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td class="mono">{{ row.id }}</td>
            <td class="mono small">{{ row.export_no }}</td>
            <td class="small">{{ row.trip_title || `#${row.trip_id}` }}</td>
            <td class="muted small">{{ row.username || '-' }}</td>
            <td><code class="chip mono">{{ FORMAT_LABEL[row.format] || row.format }}</code></td>
            <td>
              <span class="status-dot" :class="{ on: row.status === 2 }">
                {{ STATUS_LABEL[row.status] || row.status }}
              </span>
            </td>
            <td class="muted small">{{ sizeText(row.file_size) }}</td>
            <td class="muted small">{{ row.degrade_notice_count ?? 0 }}</td>
            <td class="muted small">{{ row.created_at?.replace('T', ' ').slice(0, 16) || '-' }}</td>
            <td>
              <a v-if="row.download_url && !row.expired" :href="row.download_url" target="_blank" rel="noopener">
                下载
              </a>
              <span v-else class="muted small">{{ row.expired ? '已过期' : row.fail_reason || '-' }}</span>
            </td>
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

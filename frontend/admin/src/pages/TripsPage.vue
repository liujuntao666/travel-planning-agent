<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import ModalDialog from '../components/ModalDialog.vue'
import { request } from '../api/http'
import type { PageResult } from '../api/types'

interface TripRow {
  id: number
  trip_no: string
  title: string | null
  user_id: number
  username: string | null
  origin_city: string | null
  dest_cities: string | null
  day_count: number
  people_count: number | null
  budget_total: number | null
  budget_level: string | null
  status: number | null
  degrade_flag: number | null
  archived_flag: number
  current_version_no: number | null
  shared: boolean
  created_at: string | null
}

interface TripDetail {
  trip: {
    id: number
    trip_no: string
    title: string | null
    username: string | null
    status: number | null
    degrade_flag: number | null
    current_version_no: number | null
    share_path: string | null
    created_at: string | null
  }
  plan: {
    days?: { day_index: number; city: string; theme?: string; items?: { ref_name?: string; start_time?: string }[] }[]
    budget?: { total?: number }
    degrade_notes?: string[]
  }
  versions: { id: number; version_no: number; change_type: string; change_summary: string | null; total_cost: number | null; current_flag: number; created_at: string | null }[]
}

const rows = ref<TripRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')
const filters = reactive({ keyword: '', status: '', archived: '' })
const detail = ref<TripDetail | null>(null)
const detailLoading = ref(false)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<TripRow>>('/admin/trips', {
      params: {
        keyword: filters.keyword.trim() || undefined,
        status: filters.status || undefined,
        archived: filters.archived || undefined,
        page: page.value,
        page_size: pageSize.value,
        sort: 'id:desc',
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '行程加载失败'
  } finally {
    loading.value = false
  }
}

async function openDetail(row: TripRow) {
  detailLoading.value = true
  detail.value = null
  try {
    detail.value = await request<TripDetail>(`/admin/trips/${row.id}`)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '详情加载失败'
  } finally {
    detailLoading.value = false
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

function money(value: number | null | undefined) {
  return value == null ? '-' : `¥${value.toFixed(0)}`
}

onMounted(load)
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>行程管理</h2>
        <p>全量行程只读视图：查目的地、版本、降级与预算，点开可看当前版本完整方案。</p>
      </div>
      <span class="status-pill">共 {{ total }} 条</span>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="filters.keyword" class="input" placeholder="标题 / 目的地 / 编号" @keyup.enter="search" />
      <select v-model="filters.status" class="input select" @change="search">
        <option value="">全部状态</option>
        <option value="1">草稿</option>
        <option value="2">已生成</option>
        <option value="3">编辑中</option>
        <option value="4">已导出</option>
      </select>
      <select v-model="filters.archived" class="input select" @change="search">
        <option value="">全部</option>
        <option value="0">未归档</option>
        <option value="1">已归档</option>
      </select>
      <button class="btn" @click="search">查询</button>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>标题</th>
            <th>用户</th>
            <th>目的地</th>
            <th>天数</th>
            <th>版本</th>
            <th>预算</th>
            <th>降级</th>
            <th>创建时间</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="10" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="10" class="empty">暂无行程</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td class="mono">{{ row.id }}</td>
            <td>{{ row.title || '(未命名)' }}</td>
            <td class="muted small">{{ row.username || `#${row.user_id}` }}</td>
            <td class="muted small">{{ row.origin_city }} → {{ row.dest_cities }}</td>
            <td class="muted">{{ row.day_count }} 天</td>
            <td class="muted">v{{ row.current_version_no ?? 1 }}</td>
            <td class="muted">{{ money(row.budget_total) }}</td>
            <td>
              <span v-if="row.degrade_flag" class="chip strong">有降级</span>
              <span v-else class="muted">-</span>
            </td>
            <td class="muted small">{{ row.created_at?.replace('T', ' ').slice(0, 16) || '-' }}</td>
            <td><button class="btn ghost" type="button" @click="openDetail(row)">查看</button></td>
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
      v-if="detail || detailLoading"
      wide
      :title="detail?.trip?.title || '行程详情'"
      :subtitle="detail ? `#${detail.trip.id} · ${detail.trip.username || '未知用户'} · v${detail.trip.current_version_no ?? 1}` : '加载中…'"
      @close="detail = null"
    >
      <template v-if="detail">
        <p v-if="detail.trip.share_path" class="muted small">已分享：{{ detail.trip.share_path }}</p>
        <p v-if="detail.plan.degrade_notes?.length" class="muted small">
          待确认 {{ detail.plan.degrade_notes.length }} 项：{{ detail.plan.degrade_notes.join('；') }}
        </p>
        <div v-for="day in detail.plan.days || []" :key="day.day_index" class="day-block">
          <h4>Day {{ day.day_index }} · {{ day.city }} · {{ day.theme || '' }}</h4>
          <p v-if="!day.items?.length" class="muted small">当天暂无条目</p>
          <p v-for="(item, index) in day.items || []" :key="index" class="small">
            <code class="chip mono">{{ (item.start_time || '').slice(0, 5) || '--:--' }}</code>
            {{ item.ref_name || '待确认' }}
          </p>
        </div>
        <h4>版本记录</h4>
        <p v-for="version in detail.versions" :key="version.id" class="small">
          v{{ version.version_no }} · {{ version.change_type }} · {{ version.change_summary || '-' }}
          <span v-if="version.current_flag" class="chip accent">当前</span>
        </p>
      </template>
    </ModalDialog>
  </section>
</template>

<style scoped>
.day-block {
  border-bottom: 1px dashed var(--line);
  padding: 8px 0;
}
.day-block h4 {
  margin: 0 0 4px;
  font-size: 13px;
}
</style>

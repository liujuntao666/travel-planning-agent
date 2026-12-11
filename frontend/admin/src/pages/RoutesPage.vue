<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { PageResult, RouteTemplate } from '../api/types'
import ModalDialog from '../components/ModalDialog.vue'
import { hasPermission } from '../stores/auth'

const rows = ref<RouteTemplate[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const keyword = ref('')
const status = ref('')
const loading = ref(false)
const error = ref('')
const formError = ref('')
const formOpen = ref(false)
const editing = ref<RouteTemplate | null>(null)
const form = reactive({
  route_code: '',
  title: '',
  city: '',
  day_count: 3,
  tags: '',
  summary: '',
  content: '',
  status: 1,
  sort_no: 0,
})

const canWrite = computed(() => hasPermission('ops:route:write'))
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<RouteTemplate>>('/ops/routes', {
      params: {
        keyword: keyword.value.trim(),
        status: status.value,
        page: page.value,
        page_size: pageSize.value,
        sort: 'sort_no:asc',
      },
    })
    rows.value = data.items
    total.value = data.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : '线路库加载失败'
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

function openCreate() {
  editing.value = null
  Object.assign(form, {
    route_code: '', title: '', city: '', day_count: 3, tags: '',
    summary: '', content: '', status: 1, sort_no: 0,
  })
  formError.value = ''
  formOpen.value = true
}

function openEdit(row: RouteTemplate) {
  editing.value = row
  Object.assign(form, {
    route_code: row.route_code,
    title: row.title,
    city: row.city || '',
    day_count: row.day_count || 3,
    tags: row.tags || '',
    summary: row.summary || '',
    content: row.content || '',
    status: row.status,
    sort_no: row.sort_no,
  })
  formError.value = ''
  formOpen.value = true
}

async function save() {
  if (!form.route_code.trim() || !form.title.trim()) {
    formError.value = '请填写线路编码与标题'
    return
  }
  const payload = {
    title: form.title.trim(),
    city: form.city.trim() || null,
    day_count: Number(form.day_count),
    tags: form.tags.trim() || null,
    summary: form.summary.trim() || null,
    content: form.content.trim() || null,
    status: form.status,
    sort_no: Number(form.sort_no),
  }
  try {
    if (editing.value) {
      await request(`/ops/routes/${editing.value.id}`, { method: 'PATCH', data: payload })
    } else {
      await request('/ops/routes', {
        method: 'POST',
        data: { ...payload, route_code: form.route_code.trim() },
      })
    }
    formOpen.value = false
    await load()
  } catch (err) {
    formError.value = err instanceof Error ? err.message : '保存失败'
  }
}

async function remove(row: RouteTemplate) {
  if (!window.confirm(`确认删除线路「${row.title}」？`)) return
  try {
    await request(`/ops/routes/${row.id}`, { method: 'DELETE' })
    await load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '删除失败'
  }
}

onMounted(load)
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>线路库</h2>
        <p>沉淀可复用的线路模板，供运营参考与对外推荐。</p>
      </div>
      <button v-if="canWrite" class="btn primary" @click="openCreate">新增线路</button>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="keyword" class="input" placeholder="搜索标题/编码/标签" @keyup.enter="search" />
      <select v-model="status" class="input select" @change="search">
        <option value="">全部状态</option>
        <option value="1">启用</option>
        <option value="0">停用</option>
      </select>
      <button class="btn" @click="search">查询</button>
      <span class="toolbar-meta">共 {{ total }} 条</span>
    </div>

    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>编码</th>
            <th>标题</th>
            <th>城市</th>
            <th>天数</th>
            <th>标签</th>
            <th>状态</th>
            <th class="right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="7" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="7" class="empty">暂无线路</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td><code class="chip mono">{{ row.route_code }}</code></td>
            <td>{{ row.title }}</td>
            <td class="muted">{{ row.city || '-' }}</td>
            <td class="muted">{{ row.day_count ?? '-' }}</td>
            <td class="muted small">{{ row.tags || '-' }}</td>
            <td>
              <span class="status-dot" :class="{ on: row.status === 1 }">
                {{ row.status === 1 ? '启用' : '停用' }}
              </span>
            </td>
            <td class="right actions">
              <button v-if="canWrite" class="link-btn" @click="openEdit(row)">编辑</button>
              <button v-if="canWrite" class="link-btn danger" @click="remove(row)">删除</button>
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

    <ModalDialog
      v-if="formOpen"
      :title="editing ? '编辑线路' : '新增线路'"
      subtitle="线路编码创建后不可修改"
      wide
      @close="formOpen = false"
    >
      <div v-if="formError" class="alert error">{{ formError }}</div>
      <div class="form-stack">
        <label>
          线路编码
          <input v-model="form.route_code" class="input" :disabled="Boolean(editing)" placeholder="如 DL-LJ-5D" />
        </label>
        <label>
          标题
          <input v-model="form.title" class="input" placeholder="如 大理丽江经典 5 日" />
        </label>
        <div class="form-grid">
          <label>
            城市
            <input v-model="form.city" class="input" placeholder="如 大理" />
          </label>
          <label>
            天数
            <input v-model.number="form.day_count" class="input" type="number" min="1" max="30" />
          </label>
        </div>
        <label>
          标签
          <input v-model="form.tags" class="input" placeholder="逗号分隔，如 云南,古城,雪山" />
        </label>
        <label>
          摘要
          <textarea v-model="form.summary" class="input textarea" rows="2" />
        </label>
        <label>
          行程要点
          <textarea v-model="form.content" class="input textarea" rows="4" />
        </label>
        <div class="form-grid">
          <label>
            状态
            <select v-model.number="form.status" class="input select">
              <option :value="1">启用</option>
              <option :value="0">停用</option>
            </select>
          </label>
          <label>
            排序
            <input v-model.number="form.sort_no" class="input" type="number" min="0" max="9999" />
          </label>
        </div>
      </div>
      <template #footer>
        <button class="btn ghost" @click="formOpen = false">取消</button>
        <button class="btn primary" @click="save">保存</button>
      </template>
    </ModalDialog>
  </section>
</template>

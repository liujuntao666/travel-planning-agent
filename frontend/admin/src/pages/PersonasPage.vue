<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { AgentPersona, PageResult } from '../api/types'
import ModalDialog from '../components/ModalDialog.vue'
import { hasPermission } from '../stores/auth'

const rows = ref<AgentPersona[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const keyword = ref('')
const status = ref('')
const loading = ref(false)
const error = ref('')
const formError = ref('')
const formOpen = ref(false)
const editing = ref<AgentPersona | null>(null)
const form = reactive({
  persona_code: '',
  persona_name: '',
  tone: '',
  greeting: '',
  system_prompt: '',
  status: 1,
  sort_no: 0,
})

const canWrite = computed(() => hasPermission('ops:persona:write'))
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await request<PageResult<AgentPersona>>('/ops/personas', {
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
    error.value = err instanceof Error ? err.message : '话术风格加载失败'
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
    persona_code: '', persona_name: '', tone: '', greeting: '',
    system_prompt: '', status: 1, sort_no: 0,
  })
  formError.value = ''
  formOpen.value = true
}

function openEdit(row: AgentPersona) {
  editing.value = row
  Object.assign(form, {
    persona_code: row.persona_code,
    persona_name: row.persona_name,
    tone: row.tone || '',
    greeting: row.greeting || '',
    system_prompt: row.system_prompt || '',
    status: row.status,
    sort_no: row.sort_no,
  })
  formError.value = ''
  formOpen.value = true
}

async function save() {
  if (!form.persona_code.trim() || !form.persona_name.trim()) {
    formError.value = '请填写风格编码与名称'
    return
  }
  const payload = {
    persona_name: form.persona_name.trim(),
    tone: form.tone.trim() || null,
    greeting: form.greeting.trim() || null,
    system_prompt: form.system_prompt.trim() || null,
    status: form.status,
    sort_no: Number(form.sort_no),
  }
  try {
    if (editing.value) {
      await request(`/ops/personas/${editing.value.id}`, { method: 'PATCH', data: payload })
    } else {
      await request('/ops/personas', {
        method: 'POST',
        data: { ...payload, persona_code: form.persona_code.trim() },
      })
    }
    formOpen.value = false
    await load()
  } catch (err) {
    formError.value = err instanceof Error ? err.message : '保存失败'
  }
}

async function remove(row: AgentPersona) {
  if (!window.confirm(`确认删除话术风格「${row.persona_name}」？`)) return
  try {
    await request(`/ops/personas/${row.id}`, { method: 'DELETE' })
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
        <h2>话术风格</h2>
        <p>配置智能体的语气、开场白与系统提示词，供后续模型接入使用。</p>
      </div>
      <button v-if="canWrite" class="btn primary" @click="openCreate">新增风格</button>
    </header>

    <div v-if="error" class="alert error">{{ error }}</div>

    <div class="toolbar">
      <input v-model="keyword" class="input" placeholder="搜索名称/编码/语气" @keyup.enter="search" />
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
            <th>名称</th>
            <th>语气</th>
            <th>开场白</th>
            <th>状态</th>
            <th class="right">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td colspan="6" class="empty">加载中…</td>
          </tr>
          <tr v-else-if="!rows.length">
            <td colspan="6" class="empty">暂无话术风格</td>
          </tr>
          <tr v-for="row in rows" :key="row.id">
            <td><code class="chip mono">{{ row.persona_code }}</code></td>
            <td>{{ row.persona_name }}</td>
            <td class="muted">{{ row.tone || '-' }}</td>
            <td class="muted small">{{ row.greeting || '-' }}</td>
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
      :title="editing ? '编辑话术风格' : '新增话术风格'"
      subtitle="风格编码创建后不可修改"
      wide
      @close="formOpen = false"
    >
      <div v-if="formError" class="alert error">{{ formError }}</div>
      <div class="form-stack">
        <label>
          风格编码
          <input v-model="form.persona_code" class="input" :disabled="Boolean(editing)" placeholder="如 CONSULTANT" />
        </label>
        <label>
          名称
          <input v-model="form.persona_name" class="input" placeholder="如 专业顾问" />
        </label>
        <label>
          语气
          <input v-model="form.tone" class="input" placeholder="如 专业 / 亲切 / 幽默" />
        </label>
        <label>
          开场白
          <input v-model="form.greeting" class="input" placeholder="首次对话展示的欢迎语" />
        </label>
        <label>
          系统提示词
          <textarea v-model="form.system_prompt" class="input textarea" rows="4" />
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

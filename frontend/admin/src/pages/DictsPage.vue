<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { request } from '../api/http'
import type { DictTag, PageResult, TravelStyle } from '../api/types'
import ModalDialog from '../components/ModalDialog.vue'
import { hasPermission } from '../stores/auth'

// 字典管理：行程风格与标签两个分区放在同一页面，用顶部 Tab 切换。
// 两个分区各自维护查询条件、分页与弹窗状态，互不影响，避免切换 Tab 时串数据。
const tab = ref<'style' | 'tag'>('style')
const canWrite = computed(() => hasPermission('system:dict:write'))

/* ---------------- 行程风格 ---------------- */

const styleRows = ref<TravelStyle[]>([])
const styleTotal = ref(0)
const stylePage = ref(1)
const stylePageSize = ref(10)
const styleKeyword = ref('')
const styleStatus = ref('')
const styleLoading = ref(false)
const styleError = ref('')
const styleFormError = ref('')
const styleFormOpen = ref(false)
const styleEditing = ref<TravelStyle | null>(null)
// 数字字段统一按字符串收集，提交时再转数字，避免 v-model.number 把空值变成 0
const styleForm = reactive({
  style_code: '',
  style_name: '',
  min_poi_per_day: '1',
  max_poi_per_day: '4',
  pace: '',
  poi_weight: '1',
  drive_limit_km: '',
  nap_required: 1,
  description: '',
  status: 1,
})

const styleTotalPages = computed(() => Math.max(1, Math.ceil(styleTotal.value / stylePageSize.value)))

async function loadStyles() {
  styleLoading.value = true
  styleError.value = ''
  try {
    const data = await request<PageResult<TravelStyle>>('/admin/styles', {
      params: {
        keyword: styleKeyword.value.trim(),
        status: styleStatus.value,
        page: stylePage.value,
        page_size: stylePageSize.value,
      },
    })
    styleRows.value = data.items
    styleTotal.value = data.total
  } catch (err) {
    styleError.value = err instanceof Error ? err.message : '行程风格加载失败'
  } finally {
    styleLoading.value = false
  }
}

function searchStyles() {
  stylePage.value = 1
  void loadStyles()
}

function turnStylePage(delta: number) {
  const next = stylePage.value + delta
  if (next < 1 || next > styleTotalPages.value) return
  stylePage.value = next
  void loadStyles()
}

function openStyleCreate() {
  styleEditing.value = null
  Object.assign(styleForm, {
    style_code: '', style_name: '', min_poi_per_day: '1', max_poi_per_day: '4',
    pace: '', poi_weight: '1', drive_limit_km: '', nap_required: 1,
    description: '', status: 1,
  })
  styleFormError.value = ''
  styleFormOpen.value = true
}

function openStyleEdit(row: TravelStyle) {
  styleEditing.value = row
  Object.assign(styleForm, {
    style_code: row.style_code,
    style_name: row.style_name,
    min_poi_per_day: row.min_poi_per_day === null ? '' : String(row.min_poi_per_day),
    max_poi_per_day: row.max_poi_per_day === null ? '' : String(row.max_poi_per_day),
    pace: row.pace || '',
    poi_weight: row.poi_weight === null ? '' : String(row.poi_weight),
    drive_limit_km: row.drive_limit_km === null ? '' : String(row.drive_limit_km),
    nap_required: row.nap_required,
    description: row.description || '',
    status: row.status,
  })
  styleFormError.value = ''
  styleFormOpen.value = true
}

// 空串转 null：车程上限等字段允许留空，传 0 会被当成真实限制
function toNumberOrNull(value: string): number | null {
  const text = value.trim()
  if (!text) return null
  const num = Number(text)
  return Number.isNaN(num) ? null : num
}

async function saveStyle() {
  if (!styleForm.style_code.trim() || !styleForm.style_name.trim()) {
    styleFormError.value = '请填写风格编码与名称'
    return
  }
  const payload = {
    style_name: styleForm.style_name.trim(),
    min_poi_per_day: toNumberOrNull(styleForm.min_poi_per_day),
    max_poi_per_day: toNumberOrNull(styleForm.max_poi_per_day),
    pace: styleForm.pace.trim() || null,
    poi_weight: toNumberOrNull(styleForm.poi_weight),
    drive_limit_km: toNumberOrNull(styleForm.drive_limit_km),
    nap_required: styleForm.nap_required,
    description: styleForm.description.trim() || null,
    status: styleForm.status,
  }
  try {
    if (styleEditing.value) {
      await request(`/admin/styles/${styleEditing.value.id}`, { method: 'PATCH', data: payload })
    } else {
      await request('/admin/styles', {
        method: 'POST',
        data: { ...payload, style_code: styleForm.style_code.trim() },
      })
    }
    styleFormOpen.value = false
    await loadStyles()
  } catch (err) {
    styleFormError.value = err instanceof Error ? err.message : '保存失败'
  }
}

async function removeStyle(row: TravelStyle) {
  if (!window.confirm(`确认删除行程风格「${row.style_name}」？`)) return
  try {
    await request(`/admin/styles/${row.id}`, { method: 'DELETE' })
    await loadStyles()
  } catch (err) {
    styleError.value = err instanceof Error ? err.message : '删除失败'
  }
}

/* ---------------- 标签字典 ---------------- */

const tagRows = ref<DictTag[]>([])
const tagTotal = ref(0)
const tagPage = ref(1)
const tagPageSize = ref(10)
const tagKeyword = ref('')
const tagCategory = ref('')
const tagStatus = ref('')
const tagLoading = ref(false)
const tagError = ref('')
const tagFormError = ref('')
const tagFormOpen = ref(false)
const tagEditing = ref<DictTag | null>(null)
const tagForm = reactive({
  tag_code: '',
  tag_name: '',
  category: '',
  description: '',
  status: 1,
  sort_no: 0,
})

const tagTotalPages = computed(() => Math.max(1, Math.ceil(tagTotal.value / tagPageSize.value)))

async function loadTags() {
  tagLoading.value = true
  tagError.value = ''
  try {
    const data = await request<PageResult<DictTag>>('/admin/tags', {
      params: {
        keyword: tagKeyword.value.trim(),
        category: tagCategory.value.trim(),
        status: tagStatus.value,
        page: tagPage.value,
        page_size: tagPageSize.value,
      },
    })
    tagRows.value = data.items
    tagTotal.value = data.total
  } catch (err) {
    tagError.value = err instanceof Error ? err.message : '标签字典加载失败'
  } finally {
    tagLoading.value = false
  }
}

function searchTags() {
  tagPage.value = 1
  void loadTags()
}

function turnTagPage(delta: number) {
  const next = tagPage.value + delta
  if (next < 1 || next > tagTotalPages.value) return
  tagPage.value = next
  void loadTags()
}

function openTagCreate() {
  tagEditing.value = null
  Object.assign(tagForm, {
    tag_code: '', tag_name: '', category: '', description: '', status: 1, sort_no: 0,
  })
  tagFormError.value = ''
  tagFormOpen.value = true
}

function openTagEdit(row: DictTag) {
  tagEditing.value = row
  Object.assign(tagForm, {
    tag_code: row.tag_code,
    tag_name: row.tag_name,
    category: row.category || '',
    description: row.description || '',
    status: row.status,
    sort_no: row.sort_no,
  })
  tagFormError.value = ''
  tagFormOpen.value = true
}

async function saveTag() {
  if (!tagForm.tag_code.trim() || !tagForm.tag_name.trim()) {
    tagFormError.value = '请填写标签编码与名称'
    return
  }
  const payload = {
    tag_name: tagForm.tag_name.trim(),
    category: tagForm.category.trim() || null,
    description: tagForm.description.trim() || null,
    status: tagForm.status,
    sort_no: Number(tagForm.sort_no),
  }
  try {
    if (tagEditing.value) {
      await request(`/admin/tags/${tagEditing.value.id}`, { method: 'PATCH', data: payload })
    } else {
      await request('/admin/tags', {
        method: 'POST',
        data: { ...payload, tag_code: tagForm.tag_code.trim() },
      })
    }
    tagFormOpen.value = false
    await loadTags()
  } catch (err) {
    tagFormError.value = err instanceof Error ? err.message : '保存失败'
  }
}

async function removeTag(row: DictTag) {
  if (!window.confirm(`确认删除标签「${row.tag_name}」？`)) return
  try {
    await request(`/admin/tags/${row.id}`, { method: 'DELETE' })
    await loadTags()
  } catch (err) {
    tagError.value = err instanceof Error ? err.message : '删除失败'
  }
}

onMounted(() => {
  void loadStyles()
  void loadTags()
})
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>字典管理</h2>
        <p>维护行程风格阈值与标签字典，供行程生成与标签体系共同使用。</p>
      </div>
      <button v-if="canWrite && tab === 'style'" class="btn primary" @click="openStyleCreate">
        新增风格
      </button>
      <button v-else-if="canWrite && tab === 'tag'" class="btn primary" @click="openTagCreate">
        新增标签
      </button>
    </header>

    <div class="tabs">
      <button type="button" class="tab" :class="{ active: tab === 'style' }" @click="tab = 'style'">
        行程风格字典
      </button>
      <button type="button" class="tab" :class="{ active: tab === 'tag' }" @click="tab = 'tag'">
        标签字典
      </button>
    </div>

    <!-- 行程风格字典 -->
    <template v-if="tab === 'style'">
      <div v-if="styleError" class="alert error">{{ styleError }}</div>

      <div class="toolbar">
        <input v-model="styleKeyword" class="input" placeholder="搜索名称/编码" @keyup.enter="searchStyles" />
        <select v-model="styleStatus" class="input select" @change="searchStyles">
          <option value="">全部状态</option>
          <option value="1">启用</option>
          <option value="0">停用</option>
        </select>
        <button class="btn" @click="searchStyles">查询</button>
        <span class="toolbar-meta">共 {{ styleTotal }} 条</span>
      </div>

      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>编码</th>
              <th>名称</th>
              <th>每日景点</th>
              <th>节奏</th>
              <th>权重</th>
              <th>车程上限</th>
              <th>午休</th>
              <th>状态</th>
              <th class="right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="styleLoading">
              <td colspan="9" class="empty">加载中…</td>
            </tr>
            <tr v-else-if="!styleRows.length">
              <td colspan="9" class="empty">暂无行程风格</td>
            </tr>
            <tr v-for="row in styleRows" :key="row.id">
              <td><code class="chip mono">{{ row.style_code }}</code></td>
              <td>{{ row.style_name }}</td>
              <td class="muted">
                {{ row.min_poi_per_day ?? '-' }} ~ {{ row.max_poi_per_day ?? '-' }}
              </td>
              <td class="muted">{{ row.pace || '-' }}</td>
              <td class="muted">{{ row.poi_weight ?? '-' }}</td>
              <td class="muted">
                {{ row.drive_limit_km === null || row.drive_limit_km === undefined ? '不限' : `${row.drive_limit_km} km` }}
              </td>
              <td>
                <span v-if="row.nap_required === 1" class="chip accent">强制午休</span>
                <span v-else class="muted small">不强制</span>
              </td>
              <td>
                <span class="status-dot" :class="{ on: row.status === 1 }">
                  {{ row.status === 1 ? '启用' : '停用' }}
                </span>
              </td>
              <td class="right actions">
                <button v-if="canWrite" class="link-btn" @click="openStyleEdit(row)">编辑</button>
                <button v-if="canWrite" class="link-btn danger" @click="removeStyle(row)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="pager">
        <span class="muted small">第 {{ stylePage }} / {{ styleTotalPages }} 页</span>
        <div class="pager-actions">
          <button class="btn ghost" :disabled="stylePage <= 1" @click="turnStylePage(-1)">上一页</button>
          <button class="btn ghost" :disabled="stylePage >= styleTotalPages" @click="turnStylePage(1)">下一页</button>
        </div>
      </div>
    </template>

    <!-- 标签字典 -->
    <template v-else>
      <div v-if="tagError" class="alert error">{{ tagError }}</div>

      <div class="toolbar">
        <input v-model="tagKeyword" class="input" placeholder="搜索名称/编码" @keyup.enter="searchTags" />
        <input v-model="tagCategory" class="input" placeholder="分类，如 interest" @keyup.enter="searchTags" />
        <select v-model="tagStatus" class="input select" @change="searchTags">
          <option value="">全部状态</option>
          <option value="1">启用</option>
          <option value="0">停用</option>
        </select>
        <button class="btn" @click="searchTags">查询</button>
        <span class="toolbar-meta">共 {{ tagTotal }} 条</span>
      </div>

      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>编码</th>
              <th>名称</th>
              <th>分类</th>
              <th>描述</th>
              <th>排序</th>
              <th>状态</th>
              <th class="right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="tagLoading">
              <td colspan="7" class="empty">加载中…</td>
            </tr>
            <tr v-else-if="!tagRows.length">
              <td colspan="7" class="empty">暂无标签</td>
            </tr>
            <tr v-for="row in tagRows" :key="row.id">
              <td><code class="chip mono">{{ row.tag_code }}</code></td>
              <td>{{ row.tag_name }}</td>
              <td class="muted">{{ row.category || '-' }}</td>
              <td class="muted small">{{ row.description || '-' }}</td>
              <td class="muted">{{ row.sort_no }}</td>
              <td>
                <span class="status-dot" :class="{ on: row.status === 1 }">
                  {{ row.status === 1 ? '启用' : '停用' }}
                </span>
              </td>
              <td class="right actions">
                <button v-if="canWrite" class="link-btn" @click="openTagEdit(row)">编辑</button>
                <button v-if="canWrite" class="link-btn danger" @click="removeTag(row)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="pager">
        <span class="muted small">第 {{ tagPage }} / {{ tagTotalPages }} 页</span>
        <div class="pager-actions">
          <button class="btn ghost" :disabled="tagPage <= 1" @click="turnTagPage(-1)">上一页</button>
          <button class="btn ghost" :disabled="tagPage >= tagTotalPages" @click="turnTagPage(1)">下一页</button>
        </div>
      </div>
    </template>

    <ModalDialog
      v-if="styleFormOpen"
      :title="styleEditing ? '编辑行程风格' : '新增行程风格'"
      subtitle="风格编码创建后不可修改"
      wide
      @close="styleFormOpen = false"
    >
      <div v-if="styleFormError" class="alert error">{{ styleFormError }}</div>
      <div class="form-stack">
        <div class="form-row">
          <label>
            风格编码
            <input
              v-model="styleForm.style_code"
              class="input"
              :disabled="Boolean(styleEditing)"
              placeholder="如 RELAXED"
            />
          </label>
          <label>
            名称
            <input v-model="styleForm.style_name" class="input" placeholder="如 休闲慢游" />
          </label>
        </div>
        <div class="form-row">
          <label>
            每日最少景点数
            <input v-model="styleForm.min_poi_per_day" class="input" type="number" min="0" max="20" />
          </label>
          <label>
            每日最多景点数
            <input v-model="styleForm.max_poi_per_day" class="input" type="number" min="0" max="20" />
          </label>
        </div>
        <div class="form-row">
          <label>
            节奏
            <input v-model="styleForm.pace" class="input" placeholder="如 relaxed / normal / compact" />
          </label>
          <label>
            景点权重
            <input v-model="styleForm.poi_weight" class="input" type="number" step="0.1" min="0" />
          </label>
        </div>
        <div class="form-row">
          <label>
            车程上限（km，可空）
            <input v-model="styleForm.drive_limit_km" class="input" type="number" step="1" min="0" placeholder="留空表示不限" />
          </label>
          <label>
            午休
            <select v-model.number="styleForm.nap_required" class="input select">
              <option :value="1">强制午休</option>
              <option :value="0">不强制</option>
            </select>
          </label>
        </div>
        <label>
          描述
          <textarea v-model="styleForm.description" class="input textarea" rows="3" />
        </label>
        <label>
          状态
          <select v-model.number="styleForm.status" class="input select">
            <option :value="1">启用</option>
            <option :value="0">停用</option>
          </select>
        </label>
      </div>
      <template #footer>
        <button class="btn ghost" @click="styleFormOpen = false">取消</button>
        <button class="btn primary" @click="saveStyle">保存</button>
      </template>
    </ModalDialog>

    <ModalDialog
      v-if="tagFormOpen"
      :title="tagEditing ? '编辑标签' : '新增标签'"
      subtitle="标签编码创建后不可修改"
      @close="tagFormOpen = false"
    >
      <div v-if="tagFormError" class="alert error">{{ tagFormError }}</div>
      <div class="form-stack">
        <label>
          标签编码
          <input v-model="tagForm.tag_code" class="input" :disabled="Boolean(tagEditing)" placeholder="如 FOOD_LOCAL" />
        </label>
        <label>
          名称
          <input v-model="tagForm.tag_name" class="input" placeholder="如 本地美食" />
        </label>
        <label>
          分类
          <input v-model="tagForm.category" class="input" placeholder="如 interest / crowd / transport" />
        </label>
        <label>
          描述
          <textarea v-model="tagForm.description" class="input textarea" rows="3" />
        </label>
        <div class="form-row">
          <label>
            状态
            <select v-model.number="tagForm.status" class="input select">
              <option :value="1">启用</option>
              <option :value="0">停用</option>
            </select>
          </label>
          <label>
            排序
            <input v-model.number="tagForm.sort_no" class="input" type="number" min="0" max="9999" />
          </label>
        </div>
      </div>
      <template #footer>
        <button class="btn ghost" @click="tagFormOpen = false">取消</button>
        <button class="btn primary" @click="saveTag">保存</button>
      </template>
    </ModalDialog>
  </section>
</template>

<style scoped>
.tabs {
  display: flex;
  gap: 4px;
  align-self: flex-start;
  padding: 4px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--panel);
}

.tab {
  padding: 7px 16px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  font: inherit;
  font-size: 13px;
  color: var(--muted);
  cursor: pointer;
}

.tab:hover {
  color: var(--accent-strong);
}

.tab.active {
  background: var(--accent-soft);
  color: var(--accent-strong);
  font-weight: 600;
}
</style>

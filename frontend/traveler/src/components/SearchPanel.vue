<script setup lang="ts">
// ══════════════════════════════════════════════════════════════════
// 全文检索前端
// 搜索框 300ms 防抖；seq 请求序号防止旧响应覆盖新结果；
// 打开弹窗先查 /search/status；顶部徽标显示当前是 Elasticsearch 还是数据库兜底。
// ══════════════════════════════════════════════════════════════════
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { SearchItem, SearchStatus } from '../api/types'
import { debounce } from '../utils/debounce'

const emit = defineEmits<{ (e: 'close'): void }>()

const TYPES: { value: '' | SearchItem['type']; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'poi', label: '景点' },
  { value: 'hotel', label: '酒店' },
  { value: 'restaurant', label: '餐饮' },
  { value: 'tips', label: '锦囊' },
]

const keyword = ref('')
const activeType = ref<'' | SearchItem['type']>('')
const items = ref<SearchItem[]>([])
const total = ref(0)
const backend = ref<'es' | 'db' | string>('db')
const degraded = ref(false)
const tookMs = ref(0)
const loading = ref(false)
const error = ref('')
const searched = ref(false)
const inputEl = ref<HTMLInputElement | null>(null)
const status = ref<SearchStatus | null>(null)

// 请求序号：快速输入时只接受最后一次响应，避免旧结果覆盖新结果
let seq = 0

async function doSearch() {
  const text = keyword.value.trim()
  if (!text) {
    items.value = []
    total.value = 0
    searched.value = false
    error.value = ''
    return
  }
  const current = ++seq
  // 只有 current === seq 的最后一次请求才更新界面，解决输入竞态
  loading.value = true
  error.value = ''
  try {
    const result = await api.search(text, activeType.value || undefined)
    if (current !== seq) return
    items.value = result.items
    total.value = result.total
    backend.value = result.backend
    degraded.value = result.degraded
    tookMs.value = result.took_ms
    searched.value = true
  } catch (err) {
    if (current !== seq) return
    error.value = err instanceof Error ? err.message : '搜索失败'
    items.value = []
    total.value = 0
  } finally {
    if (current === seq) loading.value = false
  }
}

// 输入防抖 300ms，避免每敲一个字都打一次 ES；切换分类立即查
// 输入防抖：停顿 300ms 才发请求；切换分类时立即查询
const debouncedSearch = debounce(doSearch, 300)

function pickType(type: '' | SearchItem['type']) {
  if (activeType.value === type) return
  activeType.value = type
  if (keyword.value.trim()) void doSearch()
}

function close() {
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close()
}

function metricLabel(item: SearchItem): string {
  if (item.price && item.price > 0) return `¥${Math.round(item.price)}`
  if (item.rating && item.rating > 0) return `${item.rating.toFixed(1)} 分`
  return item.category || ''
}

onMounted(async () => {
  // 打开面板时查询后端状态，显示 Elasticsearch / 数据库兜底
  window.addEventListener('keydown', onKeydown)
  await nextTick()
  inputEl.value?.focus()
  try {
    status.value = await api.searchStatus()
    backend.value = status.value.backend
  } catch {
    // 状态接口失败不影响搜索本身
  }
})

onBeforeUnmount(() => {
  debouncedSearch.cancel()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="search-mask" @click.self="close">
      <section class="search-dialog" role="dialog" aria-modal="true" aria-labelledby="search-title">
        <header class="search-head">
          <div>
            <h2 id="search-title">资源搜索</h2>
            <p class="search-sub">
              <span class="backend-badge" :class="{ es: backend === 'es' }">
                {{ backend === 'es' ? 'Elasticsearch' : '数据库兜底' }}
              </span>
              <span v-if="status?.available" class="muted">索引 {{ status.docs }} 条</span>
              <span v-else-if="backend === 'db'" class="muted">ES 不可用时自动降级</span>
            </p>
          </div>
          <button type="button" class="close-btn" aria-label="关闭搜索" @click="close">×</button>
        </header>

        <div class="search-input-row">
          <span class="search-icon" aria-hidden="true">⌕</span>
          <input
            ref="inputEl"
            v-model="keyword"
            type="search"
            class="search-input"
            placeholder="搜索景点、酒店、餐饮、旅行锦囊…"
            aria-label="搜索资源关键词"
            @input="debouncedSearch()"
          />
        </div>

        <div class="type-tabs" role="tablist" aria-label="资源类型">
          <button
            v-for="item in TYPES"
            :key="item.value || 'all'"
            type="button"
            role="tab"
            class="type-tab"
            :class="{ active: activeType === item.value }"
            :aria-selected="activeType === item.value"
            @click="pickType(item.value)"
          >
            {{ item.label }}
          </button>
        </div>

        <p v-if="searched && !loading && !error" class="result-meta muted">
          共 {{ total }} 条结果
          <template v-if="tookMs">· {{ tookMs }}ms</template>
          <template v-if="degraded">· ES 暂不可用，已使用数据库兜底</template>
        </p>

        <div class="search-body">
          <div v-if="loading" class="search-state muted">正在搜索…</div>
          <div v-else-if="error" class="search-state error">{{ error }}</div>
          <div v-else-if="!keyword.trim()" class="search-state muted">
            输入关键词开始搜索，例如「古城」「烧烤」「预约」。
          </div>
          <div v-else-if="searched && !items.length" class="search-state muted">
            没有找到匹配结果，换个关键词试试。
          </div>

          <ul v-else class="result-list">
            <li v-for="item in items" :key="`${item.type}:${item.id}`" class="result-item">
              <span class="type-badge" :class="item.type">{{ item.type_label }}</span>
              <div class="result-main">
                <div class="result-title">
                  <strong>{{ item.name }}</strong>
                  <span v-if="metricLabel(item)" class="result-metric">{{ metricLabel(item) }}</span>
                </div>
                <p class="result-summary">{{ item.summary || item.category || '—' }}</p>
              </div>
            </li>
          </ul>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.search-mask {
  position: fixed;
  inset: 0;
  z-index: 80;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 8vh 20px 20px;
  background: rgba(15, 23, 42, 0.38);
  backdrop-filter: blur(3px);
}

.search-dialog {
  width: min(680px, 100%);
  max-height: 78vh;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 24px 80px -24px rgba(15, 23, 42, 0.55);
  overflow: hidden;
}

.search-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px 10px;
}

.search-head h2 {
  margin: 0;
  font-size: 17px;
}

.search-sub {
  margin: 6px 0 0;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
}

.backend-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: #fff6e5;
  color: #a9681a;
  border: 1px solid #f5d9a8;
  font-size: 10.5px;
}

.backend-badge.es {
  background: var(--accent-soft);
  color: var(--accent-strong);
  border-color: transparent;
}

.close-btn {
  border: none;
  background: transparent;
  font-size: 22px;
  line-height: 1;
  color: var(--text-muted);
  cursor: pointer;
  padding: 2px 6px;
}

.close-btn:hover {
  color: var(--ink);
}

.search-input-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 20px;
  padding: 9px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 12px;
  background: #fff;
}

.search-input-row:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-ring);
}

.search-icon {
  font-size: 18px;
  color: var(--text-muted);
}

.search-input {
  flex: 1;
  border: none;
  outline: none;
  font: inherit;
  font-size: 14px;
  background: transparent;
  color: var(--ink);
}

.type-tabs {
  display: flex;
  gap: 6px;
  padding: 12px 20px 0;
  flex-wrap: wrap;
}

.type-tab {
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-muted);
  border-radius: 999px;
  padding: 5px 12px;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.type-tab.active {
  background: var(--accent-soft);
  border-color: transparent;
  color: var(--accent-strong);
  font-weight: 600;
}

.result-meta {
  margin: 10px 20px 0;
  font-size: 11.5px;
}

.search-body {
  flex: 1;
  min-height: 180px;
  overflow-y: auto;
  padding: 10px 12px 16px;
}

.search-state {
  padding: 34px 20px;
  text-align: center;
  font-size: 13px;
}

.search-state.error {
  color: #b42318;
}

.result-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.result-item {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid transparent;
}

.result-item:hover {
  background: var(--panel-alt);
  border-color: var(--line);
}

.type-badge {
  flex: 0 0 auto;
  margin-top: 1px;
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 10.5px;
  background: var(--accent-soft);
  color: var(--accent-strong);
}

.type-badge.hotel {
  background: #eef4ff;
  color: #1d4ed8;
}

.type-badge.restaurant {
  background: #fff1e6;
  color: #b25a1c;
}

.type-badge.tips {
  background: #f3e8ff;
  color: #7e22ce;
}

.result-main {
  min-width: 0;
  flex: 1;
}

.result-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.result-title strong {
  font-size: 13.5px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.result-metric {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--accent-strong);
}

.result-summary {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>

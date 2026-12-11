<script setup lang="ts">
// 出行锦囊面板：按城市与类别浏览启用中的攻略，数据来自 /meta/dictionaries 与 /tips。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { api } from '../api/client'
import type { TipsItem } from '../api/types'

const emit = defineEmits<{ close: [] }>()

const items = ref<TipsItem[]>([])
const cities = ref<string[]>([])
const categories = ref<string[]>([])
const city = ref('')
const category = ref('')
const keyword = ref('')
const loading = ref(false)
const error = ref('')

const isEmpty = computed(() => !loading.value && items.value.length === 0)

async function load() {
  loading.value = true
  error.value = ''
  try {
    items.value = await api.tips(city.value || undefined, category.value || undefined, keyword.value.trim() || undefined)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '锦囊加载失败'
  } finally {
    loading.value = false
  }
}

async function loadDicts() {
  try {
    const dict = await api.dictionaries()
    cities.value = dict.cities
    categories.value = dict.tips_categories
  } catch {
    // 字典失败不阻塞锦囊列表，筛选器留空即可
  }
}

function reset() {
  city.value = ''
  category.value = ''
  keyword.value = ''
  void load()
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  void loadDicts()
  void load()
})

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="tp-mask" @click.self="emit('close')">
    <section class="tp-panel" role="dialog" aria-modal="true" aria-labelledby="tp-title">
      <header class="tp-head">
        <div>
          <h2 id="tp-title">出行锦囊</h2>
          <p class="tp-sub">预约、天气、交通与避坑建议，规划前先看一眼。</p>
        </div>
        <button type="button" class="tp-close" aria-label="关闭锦囊" @click="emit('close')">关闭</button>
      </header>

      <div class="tp-filters">
        <select v-model="city" class="tp-input" @change="load">
          <option value="">全部城市</option>
          <option v-for="item in cities" :key="item" :value="item">{{ item }}</option>
        </select>
        <select v-model="category" class="tp-input" @change="load">
          <option value="">全部类别</option>
          <option v-for="item in categories" :key="item" :value="item">{{ item }}</option>
        </select>
        <input v-model="keyword" class="tp-input" placeholder="搜索标题或内容" @keyup.enter="load" />
        <button type="button" class="tp-reset" @click="reset">重置</button>
      </div>

      <div class="tp-body">
        <p v-if="error" class="tp-error">{{ error }}</p>
        <p v-if="loading" class="tp-state">加载中…</p>
        <p v-else-if="isEmpty" class="tp-state">没有匹配的锦囊，换个城市或关键词试试。</p>
        <ul v-else class="tp-list">
          <li v-for="item in items" :key="item.id" class="tp-item">
            <div class="tp-item-head">
              <strong>{{ item.title }}</strong>
              <span v-if="item.city" class="tp-badge">{{ item.city }}</span>
              <span v-if="item.category" class="tp-badge tp-badge--plain">{{ item.category }}</span>
            </div>
            <p class="tp-content">{{ item.content }}</p>
            <p v-if="item.tags" class="tp-tags">{{ item.tags }}</p>
          </li>
        </ul>
      </div>
    </section>
  </div>
</template>

<style scoped>
.tp-mask {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.38);
  backdrop-filter: blur(2px);
}

.tp-panel {
  width: min(620px, 100%);
  max-height: min(86vh, 760px);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 28px 60px -32px rgba(15, 23, 42, 0.45);
}

.tp-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 22px 14px;
  border-bottom: 1px solid var(--line);
}

.tp-head h2 {
  margin: 0;
  font-size: 16px;
  color: var(--ink);
}

.tp-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.tp-close {
  flex: none;
  font: inherit;
  font-size: 12.5px;
  color: var(--muted);
  background: none;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  padding: 4px 10px;
  cursor: pointer;
}

.tp-close:hover {
  color: var(--ink);
  background: var(--accent-soft);
}

.tp-filters {
  display: grid;
  grid-template-columns: 1fr 1fr 1.4fr auto;
  gap: 8px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--line);
}

.tp-input {
  font: inherit;
  font-size: 12.5px;
  padding: 7px 9px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: #fff;
  color: var(--ink);
}

.tp-reset {
  font: inherit;
  font-size: 12.5px;
  padding: 7px 10px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tp-body {
  flex: 1;
  overflow-y: auto;
  padding: 12px 16px 18px;
}

.tp-state,
.tp-error {
  margin: 16px 8px;
  font-size: 13px;
  color: var(--muted);
}

.tp-error {
  color: #b42318;
}

.tp-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.tp-item {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-alt);
}

.tp-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.tp-item-head strong {
  font-size: 13.5px;
  color: var(--ink);
}

.tp-badge {
  flex: none;
  font-size: 11px;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  padding: 1px 8px;
}

.tp-badge--plain {
  color: var(--muted);
  background: transparent;
}

.tp-content {
  margin: 7px 0 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--text);
}

.tp-tags {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--muted);
}

@media (max-width: 620px) {
  .tp-filters {
    grid-template-columns: 1fr 1fr;
  }
}
</style>

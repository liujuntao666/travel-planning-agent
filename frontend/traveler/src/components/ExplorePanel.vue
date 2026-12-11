<script setup lang="ts">
// 景点 / 酒店浏览面板：复用 /resources/pois 与 /resources/hotels 的分页查询。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { api } from '../api/client'
import type { HotelItem, PoiItem } from '../api/types'

const emit = defineEmits<{ close: [] }>()

const tab = ref<'POI' | 'HOTEL'>('POI')
const city = ref('')
const keyword = ref('')
const cities = ref<string[]>([])
const pois = ref<PoiItem[]>([])
const hotels = ref<HotelItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')

const loadedCount = computed(() => (tab.value === 'POI' ? pois.value.length : hotels.value.length))
const hasMore = computed(() => loadedCount.value < total.value)

async function load(reset = true) {
  loading.value = true
  error.value = ''
  const pageNo = reset ? 1 : page.value + 1
  try {
    if (tab.value === 'POI') {
      const data = await api.browsePois({
        city: city.value || undefined,
        keyword: keyword.value.trim() || undefined,
        page: pageNo,
        pageSize,
      })
      pois.value = reset ? data.items : [...pois.value, ...data.items]
      total.value = data.total
    } else {
      const data = await api.browseHotels({
        city: city.value || undefined,
        keyword: keyword.value.trim() || undefined,
        page: pageNo,
        pageSize,
      })
      hotels.value = reset ? data.items : [...hotels.value, ...data.items]
      total.value = data.total
    }
    page.value = pageNo
  } catch (err) {
    error.value = err instanceof Error ? err.message : '资源加载失败'
  } finally {
    loading.value = false
  }
}

async function loadDicts() {
  try {
    const dict = await api.dictionaries()
    cities.value = dict.cities
  } catch {
    // 字典失败不影响列表查询
  }
}

function switchTab(next: 'POI' | 'HOTEL') {
  if (tab.value === next) return
  tab.value = next
  total.value = 0
  page.value = 1
  void load()
}

function reset() {
  city.value = ''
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
  <div class="ex-mask" @click.self="emit('close')">
    <section class="ex-panel" role="dialog" aria-modal="true" aria-labelledby="ex-title">
      <header class="ex-head">
        <div>
          <h2 id="ex-title">景点与酒店</h2>
          <p class="ex-sub">浏览城市里的可玩景点与可选酒店，为你的行程提供参考。</p>
        </div>
        <button type="button" class="ex-close" aria-label="关闭" @click="emit('close')">关闭</button>
      </header>

      <div class="ex-tabs">
        <button type="button" :class="{ active: tab === 'POI' }" @click="switchTab('POI')">景点</button>
        <button type="button" :class="{ active: tab === 'HOTEL' }" @click="switchTab('HOTEL')">酒店</button>
        <span class="ex-total">共 {{ total }} 条</span>
      </div>

      <div class="ex-filters">
        <select v-model="city" class="ex-input" @change="load()">
          <option value="">全部城市</option>
          <option v-for="item in cities" :key="item" :value="item">{{ item }}</option>
        </select>
        <input v-model="keyword" class="ex-input" :placeholder="tab === 'POI' ? '搜索景点或类别' : '搜索酒店或房型'" @keyup.enter="load()" />
        <button type="button" class="ex-reset" @click="reset">重置</button>
      </div>

      <div class="ex-body">
        <p v-if="error" class="ex-error">{{ error }}</p>
        <p v-if="loading && !loadedCount" class="ex-state">加载中…</p>
        <p v-else-if="!loading && !loadedCount" class="ex-state">没有匹配结果，换个城市或关键词试试。</p>

        <ul v-if="tab === 'POI' && pois.length" class="ex-list">
          <li v-for="item in pois" :key="item.id" class="ex-item">
            <div class="ex-item-head">
              <strong>{{ item.name }}</strong>
              <span v-if="item.city" class="ex-badge">{{ item.city }}</span>
              <span v-if="item.category" class="ex-badge plain">{{ item.category }}</span>
            </div>
            <p class="ex-meta">
              <span v-if="item.rating">评分 {{ item.rating }}</span>
              <span>门票 {{ item.ticket_price > 0 ? `¥${item.ticket_price}` : '免费' }}</span>
              <span v-if="item.suggest_duration_min">建议 {{ item.suggest_duration_min }} 分钟</span>
              <span v-if="item.booking_required" class="ex-warn">需提前预约</span>
            </p>
            <p v-if="item.address" class="ex-addr">{{ item.address }}</p>
            <p v-if="item.open_time_desc" class="ex-addr">{{ item.open_time_desc }}</p>
          </li>
        </ul>

        <ul v-else-if="tab === 'HOTEL' && hotels.length" class="ex-list">
          <li v-for="item in hotels" :key="item.id" class="ex-item">
            <div class="ex-item-head">
              <strong>{{ item.name }}</strong>
              <span v-if="item.city" class="ex-badge">{{ item.city }}</span>
              <span v-if="item.hotel_type" class="ex-badge plain">{{ item.hotel_type }}</span>
            </div>
            <p class="ex-meta">
              <span v-if="item.star">{{ item.star }} 星</span>
              <span v-if="item.score">评分 {{ item.score }}</span>
              <span>¥{{ item.price_min }} - ¥{{ item.price_max }}</span>
              <span v-if="item.room_type">{{ item.room_type }}</span>
            </p>
            <p v-if="item.address" class="ex-addr">{{ item.address }}</p>
          </li>
        </ul>

        <button v-if="hasMore" type="button" class="ex-more" :disabled="loading" @click="load(false)">
          {{ loading ? '加载中…' : '加载更多' }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ex-mask {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.38);
  backdrop-filter: blur(2px);
}

.ex-panel {
  width: min(660px, 100%);
  max-height: min(86vh, 780px);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 28px 60px -32px rgba(15, 23, 42, 0.45);
}

.ex-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 22px 14px;
  border-bottom: 1px solid var(--line);
}

.ex-head h2 {
  margin: 0;
  font-size: 16px;
  color: var(--ink);
}

.ex-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.ex-close {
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

.ex-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 18px 0;
}

.ex-tabs button {
  font: inherit;
  font-size: 12.5px;
  padding: 5px 14px;
  border-radius: 999px;
  border: 1px solid var(--line-strong);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ex-tabs button.active {
  color: var(--accent-strong);
  background: var(--accent-soft);
  border-color: var(--accent);
}

.ex-total {
  margin-left: auto;
  font-size: 11.5px;
  color: var(--muted);
}

.ex-filters {
  display: grid;
  grid-template-columns: 1fr 1.6fr auto;
  gap: 8px;
  padding: 10px 18px 12px;
  border-bottom: 1px solid var(--line);
}

.ex-input {
  font: inherit;
  font-size: 12.5px;
  padding: 7px 9px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: #fff;
  color: var(--ink);
}

.ex-reset {
  font: inherit;
  font-size: 12.5px;
  padding: 7px 10px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ex-body {
  flex: 1;
  overflow-y: auto;
  padding: 12px 16px 18px;
}

.ex-state,
.ex-error {
  margin: 16px 8px;
  font-size: 13px;
  color: var(--muted);
}

.ex-error {
  color: #b42318;
}

.ex-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ex-item {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-alt);
}

.ex-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ex-item-head strong {
  font-size: 13.5px;
  color: var(--ink);
}

.ex-badge {
  font-size: 11px;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  padding: 1px 8px;
}

.ex-badge.plain {
  color: var(--muted);
  background: transparent;
}

.ex-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin: 7px 0 0;
  font-size: 12px;
  color: var(--text);
}

.ex-warn {
  color: #b45309;
}

.ex-addr {
  margin: 5px 0 0;
  font-size: 11.5px;
  color: var(--muted);
}

.ex-more {
  display: block;
  width: 100%;
  margin-top: 12px;
  padding: 8px;
  border-radius: 10px;
  border: 1px dashed var(--line-strong);
  background: transparent;
  font: inherit;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}

.ex-more:hover:not(:disabled) {
  color: var(--accent-strong);
  border-color: var(--accent);
}
</style>

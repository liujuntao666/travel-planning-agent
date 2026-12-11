<script setup lang="ts">
// 我的行程面板：按更新时间列出本人行程，点击后回到关联会话或作为独立行程打开。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import type { TripSummary } from '../api/types'
import { formatDateTime } from '../utils/format'

const props = defineProps<{
  items: TripSummary[]
  loading: boolean
}>()

const emit = defineEmits<{
  close: []
  select: [tripId: number]
  archive: [tripId: number, archived: boolean]
  remove: [tripId: number]
}>()

const panelEl = ref<HTMLElement | null>(null)

const isEmpty = computed(() => !props.loading && props.items.length === 0)

function titleOf(item: TripSummary): string {
  if (item.title) return item.title
  const dest = item.dest_cities || ''
  return dest ? `${item.origin_city || '出发地'} → ${dest}` : '未命名行程'
}

function formatDay(value: string | null): string {
  if (!value) return '日期待定'
  return value.slice(0, 10)
}

function formatBudget(value: number | null): string {
  if (value === null || value === undefined) return '预算待核算'
  return `¥${Math.round(value).toLocaleString('zh-CN')}`
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  panelEl.value?.focus()
})

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="tl-mask" @click.self="emit('close')">
    <section
      ref="panelEl"
      class="tl-panel"
      role="dialog"
      aria-modal="true"
      aria-labelledby="tl-title"
      tabindex="-1"
    >
      <header class="tl-head">
        <div>
          <h2 id="tl-title">我的行程</h2>
          <p class="tl-sub">删除对话后行程仍会保留在这里，可直接编辑或导出。</p>
        </div>
        <button type="button" class="tl-close" aria-label="关闭行程列表" @click="emit('close')">关闭</button>
      </header>

      <div class="tl-body">
        <p v-if="loading" class="tl-state">加载中…</p>
        <p v-else-if="isEmpty" class="tl-state">
          还没有行程，先在左侧对话里描述你的旅行需求吧。
        </p>
        <ul v-else class="tl-list">
          <li v-for="item in items" :key="item.id">
            <div
              class="tl-item"
              role="button"
              tabindex="0"
              @click="emit('select', item.id)"
              @keydown.enter="emit('select', item.id)"
            >
              <div class="tl-item-head">
                <strong class="tl-item-title">{{ titleOf(item) }}</strong>
                <span v-if="item.budget_level" class="tl-badge">{{ item.budget_level }}</span>
                <span v-if="item.archived_flag === 1" class="tl-badge tl-badge--muted">已归档</span>
              </div>
              <p class="tl-item-meta">
                {{ item.day_count }} 天
                <template v-if="item.night_count">· {{ item.night_count }} 晚</template>
                <template v-if="item.people_count">· {{ item.people_count }} 人</template>
                <template v-if="item.start_date">· {{ formatDay(item.start_date) }} 出发</template>
              </p>
              <div class="tl-item-foot">
                <span>{{ formatBudget(item.budget_total) }}</span>
                <span v-if="item.version_no">V{{ item.version_no }}</span>
                <span v-if="item.degrade_flag" class="tl-warn">含待确认信息</span>
                <span class="tl-updated">{{ formatDateTime(item.updated_at) || '' }}</span>
              </div>
              <div class="tl-actions">
                <button
                  type="button"
                  class="tl-action"
                  @click.stop="emit('archive', item.id, item.archived_flag !== 1)"
                >
                  {{ item.archived_flag === 1 ? '恢复' : '归档' }}
                </button>
                <button type="button" class="tl-action danger" @click.stop="emit('remove', item.id)">
                  删除
                </button>
              </div>
            </div>
          </li>
        </ul>
      </div>
    </section>
  </div>
</template>

<style scoped>
.tl-mask {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.38);
  backdrop-filter: blur(2px);
}

.tl-panel {
  width: min(560px, 100%);
  max-height: min(86vh, 720px);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 28px 60px -32px rgba(15, 23, 42, 0.45);
  outline: none;
}

.tl-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 22px 14px;
  border-bottom: 1px solid var(--line);
}

.tl-head h2 {
  margin: 0;
  font-size: 16px;
  line-height: 1.4;
  color: var(--ink);
}

.tl-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.tl-close {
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

.tl-close:hover {
  color: var(--ink);
  background: var(--accent-soft);
}

.tl-body {
  flex: 1;
  overflow-y: auto;
  padding: 10px 12px 16px;
}

.tl-state {
  margin: 18px 12px;
  font-size: 13px;
  color: var(--muted);
}

.tl-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tl-item {
  width: 100%;
  display: block;
  text-align: left;
  font: inherit;
  padding: 12px 14px;
  border: 1px solid transparent;
  border-radius: 12px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}

.tl-item:focus-visible {
  outline: 2px solid var(--accent-ring);
  outline-offset: 1px;
}

.tl-actions {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
  margin-top: 8px;
}

.tl-action {
  font: inherit;
  font-size: 11.5px;
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--line-strong);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tl-action:hover {
  color: var(--accent-strong);
  background: var(--accent-soft);
}

.tl-action.danger:hover {
  color: #b42318;
  background: #fef2f2;
  border-color: #fecaca;
}

.tl-item:hover {
  background: var(--panel-alt);
  border-color: var(--line);
}

.tl-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.tl-item-title {
  font-size: 14px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl-badge {
  flex: none;
  font-size: 11px;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  padding: 1px 8px;
}

.tl-badge--muted {
  color: var(--muted);
  background: transparent;
}

.tl-item-meta {
  margin: 5px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.tl-item-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--muted);
}

.tl-warn {
  color: var(--warning, #b45309);
}

.tl-updated {
  margin-left: auto;
}
</style>

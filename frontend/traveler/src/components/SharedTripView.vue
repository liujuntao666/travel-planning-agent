<script setup lang="ts">
// 公开分享只读页：凭 URL 中的 token 拉取行程，不依赖登录态，也不提供编辑操作。
import { onMounted, ref } from 'vue'

import { api } from '../api/client'
import type { Trip } from '../api/types'
import { money, periodLabel, timeText, transportLabel, weekday } from '../utils/format'

const props = defineProps<{ token: string }>()

const trip = ref<Trip | null>(null)
const loading = ref(true)
const error = ref('')

async function load() {
  loading.value = true
  error.value = ''
  try {
    trip.value = await api.getSharedTrip(props.token)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '分享链接已失效'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="shared-page">
    <header class="shared-top">
      <strong>旅行规划分享</strong>
      <span class="shared-readonly">只读</span>
    </header>

    <main class="shared-main">
      <p v-if="loading" class="shared-state">正在加载行程…</p>
      <div v-else-if="error" class="shared-state error">
        <p>{{ error }}</p>
        <p class="shared-hint">链接可能已被撤销，或行程已归档。</p>
      </div>

      <template v-else-if="trip">
        <section class="shared-head">
          <h1>{{ trip.trip.title }}</h1>
          <p class="shared-meta">
            {{ trip.trip.origin_city }} 出发 · {{ trip.trip.dest_cities }} ·
            {{ trip.trip.day_count }} 天 {{ trip.trip.night_count }} 晚 ·
            {{ trip.trip.people_count }} 人 · {{ trip.trip.style_name }}
          </p>
          <p class="shared-meta subtle">{{ trip.trip_no }} · 当前 v{{ trip.version.version_no }}</p>
        </section>

        <section class="shared-budget">
          <div>
            <span class="shared-label">预算合计</span>
            <strong>{{ money(trip.budget.total) }}</strong>
          </div>
          <div>
            <span class="shared-label">人均</span>
            <strong>{{ money(trip.budget.per_person) }}</strong>
          </div>
          <div>
            <span class="shared-label">交通 / 住宿</span>
            <strong>{{ money(trip.budget.transport) }} / {{ money(trip.budget.lodging) }}</strong>
          </div>
        </section>

        <section v-if="trip.transports.length" class="shared-block">
          <h2>城际交通</h2>
          <div v-for="leg in trip.transports" :key="leg.leg_index" class="shared-transport">
            <span class="shared-badge">{{ transportLabel(leg.transport_type) }}</span>
            <span>{{ leg.from_city }} → {{ leg.to_city }}</span>
            <span v-if="leg.carrier || leg.trip_no" class="subtle">
              {{ leg.carrier || '' }} {{ leg.trip_no || '' }}
            </span>
            <span v-if="leg.dep_time" class="subtle">{{ timeText(leg.dep_time) }}</span>
          </div>
        </section>

        <section class="shared-days">
          <article v-for="day in trip.days" :key="day.day_index" class="shared-day">
            <header class="shared-day-head">
              <strong>D{{ day.day_index }} · {{ day.theme || day.city }}</strong>
              <span class="subtle">{{ day.day_date }} {{ weekday(day.day_date) }}</span>
            </header>
            <ul class="shared-items">
              <li v-for="item in day.items" :key="item.seq" class="shared-item">
                <span class="shared-period">{{ periodLabel(item.period) }}</span>
                <span class="shared-time">{{ timeText(item.start_time) }} - {{ timeText(item.end_time) }}</span>
                <span class="shared-name">{{ item.ref_name }}</span>
                <span v-if="item.ticket_price" class="subtle">{{ money(item.ticket_price) }}</span>
                <span v-if="item.booking_required" class="shared-warn">需预约</span>
              </li>
            </ul>
            <p v-if="day.lodging?.hotel_name" class="shared-lodging">
              住宿：{{ day.lodging.hotel_name }}
              <span v-if="day.lodging.room_type">· {{ day.lodging.room_type }}</span>
              <span v-if="day.lodging.price_per_night"> · {{ money(day.lodging.price_per_night) }}/晚</span>
            </p>
            <p v-if="day.remark" class="shared-remark">{{ day.remark }}</p>
          </article>
        </section>

        <p v-if="trip.degrade_notes?.length" class="shared-degrade">
          部分信息待确认：{{ trip.degrade_notes.join('；') }}
        </p>

        <footer class="shared-foot">该页面由行程所有者公开分享，仅供查看，无法编辑。</footer>
      </template>
    </main>
  </div>
</template>

<style scoped>
.shared-page {
  min-height: 100vh;
  background: var(--bg);
  color: var(--text);
}

.shared-top {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 20px;
  border-bottom: 1px solid var(--line);
  background: var(--panel);
  position: sticky;
  top: 0;
  z-index: 2;
}

.shared-readonly {
  font-size: 11px;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border-radius: 999px;
  padding: 1px 8px;
}

.shared-main {
  width: min(760px, 100%);
  margin: 0 auto;
  padding: 24px 20px 48px;
}

.shared-state {
  padding: 40px 0;
  text-align: center;
  color: var(--muted);
  font-size: 14px;
}

.shared-state.error {
  color: #b42318;
}

.shared-hint {
  font-size: 12px;
  color: var(--muted);
}

.shared-head h1 {
  margin: 0;
  font-size: 24px;
}

.shared-meta {
  margin: 8px 0 0;
  font-size: 13px;
  color: var(--text);
}

.shared-meta.subtle,
.subtle {
  color: var(--muted);
  font-size: 12px;
}

.shared-budget {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  margin: 18px 0;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: linear-gradient(135deg, #f0fdfa, #ffffff 60%);
}

.shared-budget > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.shared-budget strong {
  font-size: 18px;
  color: var(--accent-strong);
}

.shared-label {
  font-size: 11.5px;
  color: var(--muted);
}

.shared-block,
.shared-day {
  border: 1px solid var(--line);
  border-radius: 14px;
  background: #fff;
  padding: 14px 16px;
  margin-top: 14px;
}

.shared-block h2 {
  margin: 0 0 10px;
  font-size: 14px;
}

.shared-transport {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  padding: 5px 0;
}

.shared-badge {
  font-size: 10px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-strong);
}

.shared-days {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 14px;
}

.shared-day {
  margin-top: 0;
}

.shared-day-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px dashed var(--line);
}

.shared-day-head strong {
  font-size: 14px;
}

.shared-items {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.shared-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
}

.shared-period {
  font-size: 11px;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border-radius: 6px;
  padding: 1px 6px;
}

.shared-time {
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.shared-name {
  font-weight: 600;
}

.shared-warn {
  font-size: 11px;
  color: #b45309;
}

.shared-lodging,
.shared-remark {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.shared-degrade {
  margin-top: 14px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #9a3412;
  font-size: 12px;
}

.shared-foot {
  margin-top: 24px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}
</style>

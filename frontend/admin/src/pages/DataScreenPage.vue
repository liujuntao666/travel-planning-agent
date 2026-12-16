<script setup lang="ts">
// 运营数据大屏：指标卡 / 七日趋势 / 行为事件量 / 标签分布。
// 四个工程点的落点：
//   1. 布局：.screen 占满视口内剩余高度，grid 用 minmax(0, 1fr) 分配，16:9 下不出滚动条；
//   2. ECharts 实例：charts 池按 key 复用，只在首次 init，卸载时统一 dispose；
//   3. 刷新动画：复用实例走 setOption 增量更新并显式 animation:false，不重播入场动画；
//   4. 断流：任意接口失败即 online=false，顶部红色「连接已断开」，保留最后一帧但置灰；
//   5. 静默定格：超过 STALE_MS 没有成功刷新即「数据已停止更新」并展示最后更新时间。
import * as echarts from 'echarts'
import type { BarSeriesOption, EChartsOption, LineSeriesOption, PieSeriesOption } from 'echarts'
import type { Ref } from 'vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { request } from '../api/http'
import type { EventStats, Overview, TagDistribution, TrendResponse } from '../api/types'

// 自动刷新周期与「停止更新」判定阈值：连续两轮没成功刷新就降级提示
const REFRESH_MS = 15000
const STALE_MS = 30000

const PALETTE = ['#0f766e', '#c08a2e', '#4b6cb7', '#9b5c8f', '#3f8f6d', '#b4553f', '#5f7fa8']

// 事件类型编码由后端 record_event 写入，这里只做展示用的中文映射，未知编码原样显示
const EVENT_LABELS: Record<string, string> = {
  new_conversation: '新建会话',
  replan: 'AI 重排',
  adjust_item: '调整行程项',
  export: '导出行程',
  rollback_version: '版本回滚',
  resume_trip: '恢复行程',
  share_trip: '分享行程',
  delete_trip: '删除行程',
  delete_conversation: '删除会话',
}

type ChartKey = 'trend' | 'events' | 'tags'

const overview = ref<Overview | null>(null)
const trend = ref<TrendResponse | null>(null)
const events = ref<EventStats | null>(null)
const tags = ref<TagDistribution | null>(null)

const online = ref(true)
const errorText = ref('')
const refreshing = ref(false)
const lastSuccessAt = ref<number | null>(null)
const now = ref(Date.now())
const isFullscreen = ref(false)

const trendEl = ref<HTMLDivElement | null>(null)
const eventsEl = ref<HTMLDivElement | null>(null)
const tagsEl = ref<HTMLDivElement | null>(null)
const els: Record<ChartKey, Ref<HTMLDivElement | null>> = {
  trend: trendEl,
  events: eventsEl,
  tags: tagsEl,
}

// 图表实例池：一个 key 对应一个实例，反复刷新不重建，组件卸载时逐个 dispose
const charts: Partial<Record<ChartKey, echarts.ECharts>> = {}
// 记录每个图表的系列结构签名，结构没变才允许增量合并，变了才整体替换
const shapes: Partial<Record<ChartKey, string>> = {}

let refreshTimer: number | undefined
let clockTimer: number | undefined
let unmounted = false

const stale = computed(() => {
  if (!lastSuccessAt.value) return false
  return now.value - lastSuccessAt.value > STALE_MS
})

const lastUpdatedText = computed(() =>
  lastSuccessAt.value ? formatTime(lastSuccessAt.value) : '—',
)

const staleSeconds = computed(() =>
  lastSuccessAt.value ? Math.max(0, Math.round((now.value - lastSuccessAt.value) / 1000)) : 0,
)

const statusText = computed(() => {
  if (!online.value) return '连接已断开'
  if (stale.value) return '数据已停止更新'
  if (!lastSuccessAt.value) return '正在连接…'
  return '数据正常'
})

const statusClass = computed(() => {
  if (!online.value) return 'down'
  if (stale.value) return 'stale'
  return lastSuccessAt.value ? 'ok' : 'pending'
})

const metrics = computed(() => {
  const ov = overview.value
  const ev = events.value
  const tg = tags.value
  return [
    {
      label: '行程总数',
      value: num(ov?.trips),
      hint: ov ? `其中归档 ${ov.archived_trips}` : '等待数据',
    },
    {
      label: '累计会话',
      value: num(ov?.conversations),
      hint: '智能体规划会话',
    },
    {
      label: '成功导出',
      value: num(ov?.exports),
      hint: 'PDF / 长图 / 长文',
    },
    {
      label: '注册用户',
      value: num(ov?.users),
      hint: ov ? `近 30 天活跃 ${ov.active_users_30d}` : '等待数据',
    },
    {
      label: '近 7 日行为事件',
      value: num(ev?.total),
      hint: ev ? `${ev.types.length} 种事件类型` : '等待数据',
    },
    {
      label: '已打标用户',
      value: num(tg?.tagged_users),
      hint: tg ? `覆盖率 ${tg.tagged_ratio}%` : '等待数据',
    },
  ]
})

const tagRows = computed(() => tags.value?.dimensions ?? [])
const tagHits = computed(() =>
  (tags.value?.dimensions ?? []).reduce((sum, item) => sum + item.users, 0),
)

function num(value: number | undefined) {
  return value === undefined ? '—' : value.toLocaleString('zh-CN')
}

function formatTime(timestamp: number) {
  return new Date(timestamp).toLocaleTimeString('zh-CN', { hour12: false })
}

function labelOf(eventType: string) {
  return EVENT_LABELS[eventType] || eventType
}

async function loadAll() {
  // 上一轮还没回来就跳过本轮，避免后端挂起时请求堆积
  if (refreshing.value) return
  refreshing.value = true
  try {
    const [ov, tr, ev, tg] = await Promise.all([
      request<Overview>('/admin/overview'),
      request<TrendResponse>('/admin/trend?days=7'),
      request<EventStats>('/admin/events?days=7'),
      request<TagDistribution>('/admin/tags'),
    ])
    if (unmounted) return
    overview.value = ov
    trend.value = tr
    events.value = ev
    tags.value = tg
    online.value = true
    errorText.value = ''
    lastSuccessAt.value = Date.now()
    now.value = lastSuccessAt.value
    await nextTick()
    renderAll()
  } catch (err) {
    if (unmounted) return
    // 后端不可达或接口非 2xx：保留上一次画面，但状态必须显式降级
    online.value = false
    errorText.value = err instanceof Error ? err.message : '数据接口请求失败'
  } finally {
    refreshing.value = false
  }
}

function renderAll() {
  if (trend.value) drawChart('trend', trendOption(trend.value), 'fixed-4-series')
  if (events.value) {
    const types = events.value.types.map((item) => item.event_type)
    drawChart('events', eventsOption(events.value), types.join('|'))
  }
  if (tags.value) {
    const dims = tags.value.dimensions.map((item) => item.dimension)
    drawChart('tags', tagsOption(tags.value), dims.join('|'))
  }
}

function drawChart(key: ChartKey, option: EChartsOption, shape: string) {
  const el = els[key].value
  if (!el) return
  const existing = charts[key]
  if (!existing || existing.isDisposed()) {
    // 首次进入：只 init 一次，并保留一次入场动画
    const instance = echarts.init(el, undefined, { renderer: 'canvas' })
    charts[key] = instance
    shapes[key] = shape
    instance.setOption(option)
    return
  }
  // 刷新：复用实例做增量更新，animation:false 让数据直接跳到新值而不是整块重播；
  // 只有系列结构（事件类型 / 维度数量）变了才整体替换，避免合并出脏系列。
  const sameShape = shapes[key] === shape
  existing.setOption(
    { ...option, animation: false },
    { notMerge: !sameShape, lazyUpdate: true },
  )
  shapes[key] = shape
}

function trendOption(data: TrendResponse): EChartsOption {
  const items = data.items
  const series: (LineSeriesOption | BarSeriesOption)[] = [
    { name: '行程', type: 'line', smooth: true, showSymbol: false, data: items.map((i) => i.trips) },
    { name: '会话', type: 'line', smooth: true, showSymbol: false, data: items.map((i) => i.conversations) },
    { name: '成功导出', type: 'bar', barMaxWidth: 20, data: items.map((i) => i.exports) },
    { name: '工具调用', type: 'line', smooth: true, showSymbol: false, data: items.map((i) => i.tool_calls) },
  ]
  return {
    color: PALETTE,
    tooltip: { trigger: 'axis' },
    legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
    grid: { left: 8, right: 14, top: 34, bottom: 4, containLabel: true },
    xAxis: {
      type: 'category',
      data: items.map((item) => item.date.slice(5)),
      axisLine: { lineStyle: { color: '#d8ddd6' } },
      axisTick: { show: false },
      axisLabel: { fontSize: 11, color: '#7b8987' },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#eef1ec' } },
      axisLabel: { fontSize: 11, color: '#7b8987' },
    },
    series,
  }
}

function eventsOption(data: EventStats): EChartsOption {
  const series: BarSeriesOption[] = data.types.map((item) => ({
    name: labelOf(item.event_type),
    type: 'bar',
    stack: 'events',
    barMaxWidth: 26,
    data: data.items.map((point) => point.counts[item.event_type] ?? 0),
  }))
  return {
    color: PALETTE,
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    legend: { top: 0, itemWidth: 10, itemHeight: 8, textStyle: { fontSize: 11 } },
    grid: { left: 8, right: 14, top: 40, bottom: 4, containLabel: true },
    xAxis: {
      type: 'category',
      data: data.items.map((item) => item.date.slice(5)),
      axisTick: { show: false },
      axisLine: { lineStyle: { color: '#d8ddd6' } },
      axisLabel: { fontSize: 11, color: '#7b8987' },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#eef1ec' } },
      axisLabel: { fontSize: 11, color: '#7b8987' },
    },
    series,
  }
}

function tagsOption(data: TagDistribution): EChartsOption {
  const series: PieSeriesOption[] = [
    {
      type: 'pie',
      radius: ['44%', '74%'],
      center: ['50%', '54%'],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: '#fff', borderWidth: 2 },
      label: { formatter: '{b}\n{c} 人', fontSize: 11, color: '#33413f' },
      labelLine: { length: 8, length2: 8 },
      data: data.dimensions.map((item) => ({ name: item.dimension, value: item.users })),
    },
  ]
  return {
    color: PALETTE,
    tooltip: { trigger: 'item', formatter: '{b}：{c} 人（{d}%）' },
    series,
  }
}

function handleResize() {
  Object.values(charts).forEach((instance) => instance?.resize())
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await document.documentElement.requestFullscreen()
  } catch {
    // 浏览器拒绝全屏（非用户手势等）时保持原样，不影响大屏本身
  }
}

function handleFullscreenChange() {
  isFullscreen.value = Boolean(document.fullscreenElement)
  handleResize()
}

// 状态条出现/消失会改变图表可用高度，需要主动 resize 一次
watch([online, stale], async () => {
  await nextTick()
  handleResize()
})

onMounted(async () => {
  window.addEventListener('resize', handleResize)
  document.addEventListener('fullscreenchange', handleFullscreenChange)
  clockTimer = window.setInterval(() => {
    now.value = Date.now()
  }, 1000)
  await loadAll()
  if (unmounted) return
  refreshTimer = window.setInterval(loadAll, REFRESH_MS)
})

onBeforeUnmount(() => {
  unmounted = true
  // 监听器必须与挂载成对解绑，否则反复进出页面会累积 resize 回调
  window.removeEventListener('resize', handleResize)
  document.removeEventListener('fullscreenchange', handleFullscreenChange)
  if (refreshTimer) window.clearInterval(refreshTimer)
  if (clockTimer) window.clearInterval(clockTimer)
  // 卸载时释放图表实例，避免 canvas 与内部事件监听残留
  ;(Object.keys(charts) as ChartKey[]).forEach((key) => {
    charts[key]?.dispose()
    delete charts[key]
    delete shapes[key]
  })
})
</script>

<template>
  <section class="screen" :class="{ degraded: !online }">
    <header class="screen-head">
      <div class="head-main">
        <h2>运营数据大屏</h2>
        <p>七日趋势、行为事件量与用户标签分布 · 每 {{ REFRESH_MS / 1000 }} 秒自动刷新</p>
      </div>
      <div class="head-side">
        <span class="conn" :class="statusClass">{{ statusText }}</span>
        <span class="updated">最后更新 {{ lastUpdatedText }}</span>
        <button type="button" class="screen-btn" :disabled="refreshing" @click="loadAll">
          {{ refreshing ? '刷新中…' : '立即刷新' }}
        </button>
        <button type="button" class="screen-btn" @click="toggleFullscreen">
          {{ isFullscreen ? '退出全屏' : '全屏投屏' }}
        </button>
      </div>
    </header>

    <p v-if="!online" class="banner down" role="alert" aria-live="assertive">
      连接已断开：{{ errorText }}。画面停留在 {{ lastUpdatedText }} 的数据，正在每秒重试。
    </p>
    <p
      v-else-if="stale"
      class="banner stale"
      role="alert"
      aria-live="polite"
    >
      数据已停止更新：已有 {{ staleSeconds }} 秒没有拿到新数据（阈值
      {{ STALE_MS / 1000 }} 秒），最后更新时间 {{ lastUpdatedText }}。
    </p>

    <div class="screen-grid">
      <article class="panel metrics">
        <div v-for="item in metrics" :key="item.label" class="metric">
          <span class="metric-label">{{ item.label }}</span>
          <strong class="metric-value">{{ item.value }}</strong>
          <span class="metric-hint">{{ item.hint }}</span>
        </div>
      </article>

      <article class="panel trend">
        <header class="panel-head">
          <h3>近 7 日趋势</h3>
          <span class="panel-hint">行程 / 会话 / 成功导出 / 工具调用</span>
        </header>
        <div class="chart-wrap">
          <div ref="trendEl" class="chart"></div>
          <p v-if="!trend" class="chart-empty">等待数据…</p>
        </div>
      </article>

      <article class="panel events">
        <header class="panel-head">
          <h3>行为事件量</h3>
          <span class="panel-hint">按天 × 事件类型（t_user_event）</span>
        </header>
        <div class="chart-wrap">
          <div ref="eventsEl" class="chart"></div>
          <p v-if="!events" class="chart-empty">等待数据…</p>
          <p v-else-if="events && events.total === 0" class="chart-empty">区间内暂无行为事件</p>
        </div>
      </article>

      <article class="panel tags">
        <header class="panel-head">
          <h3>标签分布</h3>
          <span class="panel-hint">
            打标用户 {{ tags?.tagged_users ?? '—' }} / {{ tags?.total_users ?? '—' }}
          </span>
        </header>
        <div class="chart-wrap">
          <div ref="tagsEl" class="chart"></div>
          <p v-if="!tags" class="chart-empty">等待数据…</p>
          <p v-else-if="!tagHits" class="chart-empty">暂无标签命中</p>
        </div>
        <ul v-if="tagRows.length" class="tag-list">
          <li v-for="row in tagRows" :key="row.dimension">
            <span class="tag-name">{{ row.dimension }}</span>
            <span class="tag-bar">
              <i :style="{ width: `${Math.min(row.ratio, 100)}%` }"></i>
            </span>
            <span class="tag-value">{{ row.users }} 人 · {{ row.ratio }}%</span>
          </li>
        </ul>
      </article>
    </div>
  </section>
</template>

<style scoped>
/* 大屏根容器：占满 console-body 的内容高度，内部滚动全部关掉 */
.screen {
  position: relative;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow: hidden;
}

.screen-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.head-main h2 {
  margin: 0;
  font-size: clamp(16px, 1.4vw, 22px);
  color: var(--ink);
}

.head-main p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.head-side {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.conn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid var(--line);
  background: var(--panel-alt);
  color: var(--muted);
}

.conn::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}

.conn.ok {
  color: #047857;
  background: #ecfdf5;
  border-color: #a7f3d0;
}

.conn.stale {
  color: #b45309;
  background: #fffbeb;
  border-color: #fde68a;
}

.conn.down {
  color: #b91c1c;
  background: #fef2f2;
  border-color: #fecaca;
}

.updated {
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.screen-btn {
  padding: 6px 12px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: #fff;
  font: inherit;
  font-size: 12px;
  color: var(--accent-strong);
  cursor: pointer;
}

.screen-btn:hover:not(:disabled) {
  background: var(--accent-soft);
}

.screen-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

/* 断流提示排在标题与网格之间，占固定高度，绝不覆盖图表内容 */
.banner {
  flex-shrink: 0;
  margin: 0;
  padding: 7px 14px;
  border-radius: 10px;
  font-size: 12.5px;
  line-height: 1.6;
}

.banner.down {
  color: #fff;
  background: rgba(185, 28, 28, 0.94);
}

.banner.stale {
  color: #7c2d12;
  background: rgba(254, 243, 199, 0.96);
  border: 1px solid #fcd34d;
}

.screen-grid {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr);
  grid-template-rows: auto minmax(0, 1.2fr) minmax(0, 1fr);
  grid-template-areas:
    "metrics metrics"
    "trend trend"
    "events tags";
  gap: 10px;
}

/* 断流时整块画面降透明，明确表示这是旧数据 */
.screen.degraded .screen-grid {
  opacity: 0.55;
}

.panel {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 12px 14px;
  border-radius: 14px;
  border: 1px solid var(--line);
  background: var(--panel);
  box-shadow: var(--shadow-soft);
  overflow: hidden;
}

.panel.metrics {
  grid-area: metrics;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
  padding: 12px;
}

.panel.trend {
  grid-area: trend;
}

.panel.events {
  grid-area: events;
}

.panel.tags {
  grid-area: tags;
}

.metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 4px 10px;
  border-radius: 10px;
  background: var(--panel-alt);
  min-width: 0;
}

.metric-label {
  font-size: 11.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.metric-value {
  font-size: clamp(18px, 1.8vw, 26px);
  line-height: 1.15;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}

.metric-hint {
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  flex-shrink: 0;
}

.panel-head h3 {
  margin: 0;
  font-size: 13.5px;
  color: var(--ink);
}

.panel-hint {
  font-size: 11px;
  color: var(--muted);
}

.chart-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  margin-top: 6px;
}

.chart {
  width: 100%;
  height: 100%;
}

.chart-empty {
  position: absolute;
  inset: 0;
  margin: 0;
  display: grid;
  place-items: center;
  font-size: 12px;
  color: var(--muted);
  background: var(--panel);
}

.tag-list {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex-shrink: 0;
}

.tag-list li {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr) 92px;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--text);
}

.tag-name {
  color: var(--muted);
  white-space: nowrap;
}

.tag-bar {
  height: 6px;
  border-radius: 999px;
  background: var(--panel-alt);
  overflow: hidden;
}

.tag-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
}

.tag-value {
  text-align: right;
  font-variant-numeric: tabular-nums;
  color: var(--ink);
}

/* 窄视口或竖屏时退化为单列，允许纵向滚动，保证内容不被裁切 */
@media (max-width: 1180px), (max-aspect-ratio: 4/3) {
  .screen {
    height: auto;
  }

  .screen-grid {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto 260px 260px 300px;
    grid-template-areas:
      "metrics"
      "trend"
      "events"
      "tags";
  }
}
</style>

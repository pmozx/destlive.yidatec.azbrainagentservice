<template>
  <div class="home">
    <!-- 页头：左标题 + 右时间范围与数据口径 -->
    <header class="home__head">
      <div>
        <p class="eyebrow">KNOWLEDGE PLATFORM OVERVIEW</p>
        <h1 class="home__title">知识平台数据总览</h1>
        <p class="home__desc">
          汇总发布单元、解析任务、重复治理与问答四类业务数据；趋势与解析耗时按所选范围实时聚合，指标条为当前状态。
        </p>
      </div>
      <div class="home__head-right">
        <div class="home__ranges">
          <button
            v-for="item in ranges"
            :key="item"
            class="home__range"
            :class="{ 'is-active': range === item }"
            type="button"
            @click="selectRange(item)"
          >
            近 {{ item }} 天
          </button>
        </div>
        <p class="home__updated">更新于 {{ state.updatedAt }}</p>
      </div>
    </header>

    <!-- 指标条：6 等分，靠分隔线切分而不是卡片 -->
    <section class="home__kpis">
      <div v-for="item in kpis" :key="item.key" class="home__kpi">
        <span class="home__kpi-label">{{ item.label }}</span>
        <div class="home__kpi-value">
          {{ item.value }}<small>{{ item.unit }}</small>
        </div>
        <span class="home__kpi-note">{{ item.note }}</span>
      </div>
    </section>

    <!-- 图表网格 -->
    <section class="home__grid">
      <article class="card card--span8">
        <header class="card__head">
          <h2 class="card__title">知识写入与切片产出</h2>
          <span class="card__hint">近 {{ range }} 天 · 左轴条数 / 右轴切片</span>
        </header>
        <EChart :option="trendOption" height="268px" />
      </article>

      <article class="card card--span4">
        <header class="card__head">
          <h2 class="card__title">发布单元状态</h2>
          <span class="card__hint">共 {{ formatNumber(publicationSum) }} 条</span>
        </header>
        <EChart :option="publicationOption" height="268px" />
      </article>

      <article class="card card--span4">
        <header class="card__head">
          <h2 class="card__title">知识分类分布</h2>
          <span class="card__hint">Top 6</span>
        </header>
        <EChart :option="categoryOption" height="248px" />
      </article>

      <article class="card card--span4">
        <header class="card__head">
          <h2 class="card__title">解析步骤平均耗时</h2>
          <span class="card__hint">近 {{ range }} 天</span>
        </header>
        <EChart :option="parseStepOption" height="248px" />
      </article>

      <article class="card card--span4">
        <header class="card__head">
          <h2 class="card__title">待处理</h2>
          <span class="card__hint">点条目直达</span>
        </header>
        <ul class="todo">
          <li v-for="item in todos" :key="item.label">
            <button class="todo__item" type="button" @click="router.push(item.path)">
              <span class="todo__label">{{ item.label }}</span>
              <span class="todo__count" :class="`is-${item.tone}`">{{ item.value }}</span>
            </button>
          </li>
        </ul>
      </article>

      <article class="card card--span8">
        <header class="card__head">
          <h2 class="card__title">最近发布单元</h2>
          <el-button link type="primary" size="small" @click="router.push('/kb/publication')">
            全部发布单元
          </el-button>
        </header>
        <table class="mini-table">
          <thead>
            <tr>
              <th>标题</th>
              <th class="is-narrow">类型</th>
              <th class="is-narrow">状态</th>
              <th class="is-narrow">时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in state.recentPublications" :key="`${row.title}-${row.time}`">
              <td>{{ row.title }}</td>
              <td class="is-narrow">{{ row.type }}</td>
              <td class="is-narrow">
                <el-tag :type="row.status === 'active' ? 'success' : 'info'" size="small" effect="light">
                  {{ row.status === 'active' ? '生效' : '停用' }}
                </el-tag>
              </td>
              <td class="is-narrow text-secondary">{{ row.time }}</td>
            </tr>
          </tbody>
        </table>
      </article>

      <article class="card card--span4">
        <header class="card__head">
          <h2 class="card__title">最近问答</h2>
          <el-button link type="primary" size="small" @click="router.push('/kb/chat-record')">
            会话记录
          </el-button>
        </header>
        <ul class="feed">
          <li v-for="item in state.recentChats" :key="`${item.title}-${item.time}`" class="feed__item">
            <p class="feed__title">{{ item.title }}</p>
            <p class="feed__meta">{{ item.turns }} 轮 · 引用 {{ item.evidence }} 条 · {{ item.time }}</p>
          </li>
        </ul>
      </article>
    </section>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import EChart from '@/components/common/EChart.vue'
import { useSettingStore } from '@/store/modules/setting'
import { chartTooltip, readChartTheme } from '@/utils/chartTheme'
import { formatMs, formatNumber } from '@/utils/format'

import { useHomeStats } from './useHomeStats'

defineOptions({ name: 'DashboardView' })

const router = useRouter()
const settingStore = useSettingStore()
const { state, reload } = useHomeStats()

const ranges = [7, 14, 30]
const range = ref(7)

/** 范围切换只影响趋势与解析耗时，KPI 是当前状态，所以不复位指标值 */
function selectRange(days) {
  if (range.value === days) return
  range.value = days
  reload(days)
}

/** 图表配色随主题模式与主题色变化：两者都是依赖，选项重算后 EChart 会重新应用 */
const theme = computed(() => {
  // 显式读一下，让 computed 依赖 theme 切换与主题色修改
  void settingStore.isDark
  void settingStore.primaryColor
  return readChartTheme()
})

const activeRate = computed(() => {
  const total = Number(state.metrics.knowledgeTotal) || 1
  return ((Number(state.metrics.publicationActive) / total) * 100).toFixed(1)
})

/** 环形图三段合计（含已删除）：卡片上方的「共 N 条」与图例自己对齐，不借用 KPI 的分母 */
const publicationSum = computed(() => state.publicationPie.reduce((sum, item) => sum + item.value, 0))

/** 平均每条知识的切片数；一条知识都没有时不显示一个假均值 */
const chunkAvg = computed(() => {
  const total = Number(state.metrics.knowledgeTotal)
  return total > 0 ? (Number(state.metrics.chunks) / total).toFixed(1) : '0'
})

const kpis = computed(() => [
  {
    key: 'knowledgeTotal',
    label: '知识总量',
    value: formatNumber(state.metrics.knowledgeTotal),
    unit: '条',
    note: '发布单元累计',
  },
  {
    key: 'publicationActive',
    label: '生效知识',
    value: formatNumber(state.metrics.publicationActive),
    unit: '条',
    note: `占总量 ${activeRate.value}%`,
  },
  {
    key: 'chunks',
    label: '知识切片',
    value: formatNumber(state.metrics.chunks),
    unit: '片',
    note: `平均 ${chunkAvg.value} 片 / 条`,
  },
  {
    key: 'parseJobs',
    label: '解析任务',
    value: formatNumber(state.metrics.parseJobs),
    unit: '次',
    note: `成功 ${state.parseStatus.succeeded} · 失败 ${state.parseStatus.failed}`,
  },
  {
    key: 'turns',
    label: '问答轮数',
    value: formatNumber(state.metrics.turns),
    unit: '轮',
    note: `${formatNumber(state.metrics.sessions)} 个会话`,
  },
  {
    key: 'refuseRate',
    label: '拒答率',
    value: state.metrics.refuseRate,
    unit: '%',
    note: `${state.refuseTurns} 轮证据不足`,
  },
])

const todos = computed(() => [
  { label: '待治理重复组', value: state.dupPending, tone: 'warn', path: '/kb/dup-group' },
  { label: '待发布产物', value: state.pendingPublications, tone: 'warn', path: '/kb/publication' },
  { label: '解析失败待重跑', value: state.parseStatus.failed, tone: 'danger', path: '/kb/parse-job' },
  { label: '证据不足轮次', value: state.refuseTurns, tone: 'plain', path: '/kb/chat-record' },
  { label: '生成失败轮次', value: state.failTurns, tone: 'danger', path: '/kb/chat-record' },
])

const trendOption = computed(() => {
  const data = state.trend
  const palette = theme.value
  return {
    grid: { top: 36, right: 12, bottom: 4, left: 4, containLabel: true },
    tooltip: { trigger: 'axis', ...chartTooltip(palette) },
    legend: {
      top: 0,
      right: 0,
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 10,
      textStyle: { color: palette.textSecondary, fontSize: 12 },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: data.dates,
      axisLine: { lineStyle: { color: palette.axisLine } },
      axisTick: { show: false },
      axisLabel: { color: palette.axisLabel, fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value',
        splitLine: { lineStyle: { color: palette.axisLine } },
        axisLabel: { color: palette.axisLabel, fontSize: 11 },
      },
      {
        type: 'value',
        splitLine: { show: false },
        axisLabel: { color: palette.axisLabel, fontSize: 11 },
      },
    ],
    series: [
      {
        name: '知识写入',
        type: 'line',
        smooth: true,
        symbol: 'none',
        data: data.publications,
        lineStyle: { width: 2 },
        itemStyle: { color: palette.primary },
        areaStyle: { color: palette.primary, opacity: 0.1 },
      },
      {
        name: '切片产出',
        type: 'line',
        smooth: true,
        symbol: 'none',
        yAxisIndex: 1,
        data: data.chunks,
        lineStyle: { width: 2, type: 'dashed' },
        itemStyle: { color: palette.accent },
      },
    ],
  }
})

const publicationOption = computed(() => {
  const palette = theme.value
  const colors = [palette.primary, palette.accent, palette.neutral]
  return {
    tooltip: { trigger: 'item', formatter: '{b}：{c} 条（{d}%）', ...chartTooltip(palette) },
    legend: {
      bottom: 0,
      icon: 'circle',
      itemWidth: 8,
      itemHeight: 8,
      textStyle: { color: palette.textSecondary, fontSize: 12 },
    },
    series: [
      {
        type: 'pie',
        radius: ['50%', '72%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        label: { show: false },
        itemStyle: { borderColor: palette.surface, borderWidth: 2 },
        // 颜色显式指定：默认色板不跟主题色走
        data: state.publicationPie.map((item, index) => ({
          ...item,
          itemStyle: { color: colors[index] },
        })),
      },
    ],
  }
})

const categoryOption = computed(() => {
  const palette = theme.value
  return {
    grid: { top: 8, right: 20, bottom: 4, left: 4, containLabel: true },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, ...chartTooltip(palette) },
    xAxis: {
      type: 'value',
      splitLine: { lineStyle: { color: palette.axisLine } },
      axisLabel: { color: palette.axisLabel, fontSize: 11 },
    },
    yAxis: {
      type: 'category',
      inverse: true,
      data: state.categories.map((item) => item.name),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: palette.textSecondary, fontSize: 12 },
    },
    series: [
      {
        type: 'bar',
        barWidth: 12,
        data: state.categories.map((item) => item.value),
        itemStyle: { color: palette.primaryLight, borderRadius: [0, 6, 6, 0] },
        label: { show: true, position: 'right', color: palette.axisLabel, fontSize: 11 },
      },
    ],
  }
})

const parseStepOption = computed(() => {
  const palette = theme.value
  return {
    grid: { top: 24, right: 8, bottom: 4, left: 4, containLabel: true },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      valueFormatter: (value) => formatMs(value),
      ...chartTooltip(palette),
    },
    xAxis: {
      type: 'category',
      data: state.parseSteps.map((item) => item.step),
      axisLine: { lineStyle: { color: palette.axisLine } },
      axisTick: { show: false },
      axisLabel: { color: palette.axisLabel, fontSize: 11, interval: 0, rotate: 28 },
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { color: palette.axisLine } },
      axisLabel: { color: palette.axisLabel, fontSize: 11 },
    },
    series: [
      {
        type: 'bar',
        barWidth: 18,
        data: state.parseSteps.map((item) => item.ms),
        itemStyle: { color: palette.primary, borderRadius: [6, 6, 0, 0] },
      },
    ],
  }
})
</script>

<style scoped lang="scss">
.home {
  @include flex($direction: column, $gap: 16px);

  > * {
    width: 100%;
    min-width: 0;
  }

  &__head {
    @include flex($justify: space-between, $align: flex-end, $gap: 24px);
    flex-wrap: wrap;
    padding: 4px 4px 0;
  }

  &__title {
    margin-top: 10px;
    font-size: 26px;
    font-weight: 700;
    letter-spacing: -0.3px;
    color: var(--app-text-primary);
  }

  &__desc {
    max-width: 720px;
    margin-top: 8px;
    font-size: 13px;
    line-height: 1.75;
    color: var(--app-text-secondary);
  }

  &__head-right {
    @include flex($direction: column, $align: flex-end, $gap: 8px);
  }

  &__ranges {
    @include flex($gap: 4px);
    padding: 4px;
    border-radius: 999px;
    background-color: var(--app-card-bg);
    box-shadow: var(--app-shadow-soft);
  }

  &__range {
    padding: 5px 14px;
    border-radius: 999px;
    font-size: 12px;
    color: var(--app-text-secondary);
    transition:
      background-color 0.16s ease,
      color 0.16s ease;

    &.is-active {
      background-image: var(--app-brand-gradient);
      color: #ffffff;
      font-weight: 600;
    }
  }

  &__updated {
    font-size: 12px;
    color: var(--app-text-muted);
  }

  /* 指标条：靠分隔线切分，不用卡片 */
  &__kpis {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    @include panel;
    padding: 18px 8px;
  }

  &__kpi {
    @include flex($direction: column, $gap: 4px);
    padding: 2px 18px;
    border-left: 1px solid var(--app-border-color);

    &:first-child {
      border-left: none;
    }
  }

  &__kpi-label {
    @include flex($gap: 6px);
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__kpi-value {
    @include flex($align: baseline, $gap: 3px);
    font-size: 27px;
    font-weight: 700;
    letter-spacing: -0.6px;
    color: var(--app-text-primary);

    small {
      font-size: 12px;
      font-weight: 500;
      letter-spacing: 0;
      color: var(--app-text-secondary);
    }
  }

  &__kpi-note {
    @include ellipsis;
    font-size: 11px;
    color: var(--app-text-muted);
  }

  &__grid {
    display: grid;
    grid-template-columns: repeat(12, minmax(0, 1fr));
    gap: 16px;
  }
}

.card {
  @include panel;
  @include flex($direction: column);
  padding: 16px 18px 18px;

  &--span4 {
    grid-column: span 4;
  }

  &--span8 {
    grid-column: span 8;
  }

  &__head {
    @include flex($justify: space-between, $align: center, $gap: 12px);
    margin-bottom: 8px;
  }

  &__title {
    font-size: 14px;
    font-weight: 600;
    color: var(--app-text-primary);
  }

  &__hint {
    font-size: 11px;
    color: var(--app-text-muted);
  }
}

.todo {
  &__item {
    @include flex($justify: space-between, $gap: 12px);
    width: 100%;
    padding: 9px 0;
    border-bottom: 1px dashed var(--app-border-color);
    font-size: 13px;
    color: var(--app-text-regular);
    text-align: left;
    transition: color 0.16s ease;

    &:hover {
      color: var(--el-color-primary);
    }
  }

  li:last-child &__item {
    border-bottom: none;
  }

  &__count {
    font-size: 17px;
    font-weight: 700;
    letter-spacing: -0.3px;
    color: var(--app-text-primary);

    &.is-warn {
      color: #b8891b;
    }

    &.is-danger {
      color: #c2503a;
    }
  }
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;

  th {
    padding: 8px 10px;
    border-bottom: 1px solid var(--app-border-color);
    font-weight: 600;
    color: var(--app-text-secondary);
    text-align: left;
  }

  td {
    padding: 9px 10px;
    border-bottom: 1px solid var(--app-border-color);
    color: var(--app-text-regular);
  }

  tbody tr:last-child td {
    border-bottom: none;
  }

  tbody tr:hover td {
    background-color: color-mix(in srgb, var(--el-color-primary) 4%, transparent);
  }

  .is-narrow {
    width: 90px;
    white-space: nowrap;
  }
}

.feed {
  @include flex($direction: column, $gap: 2px);

  &__item {
    padding: 9px 0;
    border-bottom: 1px dashed var(--app-border-color);

    &:last-child {
      border-bottom: none;
    }
  }

  &__title {
    @include ellipsis;
    font-size: 13px;
    color: var(--app-text-primary);
  }

  &__meta {
    margin-top: 3px;
    font-size: 11px;
    color: var(--app-text-muted);
  }
}

@media (max-width: 1280px) {
  .home__kpis {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    row-gap: 16px;
  }

  .home__kpi:nth-child(4) {
    border-left: none;
  }

  .home__kpi {
    padding: 2px 14px;
  }
}

@media (max-width: 1100px) {
  .card--span4,
  .card--span8 {
    grid-column: span 12;
  }
}

@media (max-width: 768px) {
  .home__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .home__kpi,
  .home__kpi:nth-child(4) {
    border-left: 1px solid var(--app-border-color);
  }

  .home__kpi:nth-child(odd) {
    border-left: none;
  }
}
</style>

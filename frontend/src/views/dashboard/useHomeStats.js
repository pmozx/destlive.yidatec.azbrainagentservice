/**
 * 首页数据装配
 *
 * 数据只来自 `GET /kb/home-stats?days=N`：指标条、趋势、分布与最近记录一次返回，
 * 各段来自同一事务快照，页面不再拿多个列表接口的 `total` 拼数字。
 *
 * 口径分工：
 * - KPI 是**当前状态**（总量 / 生效量 / 切片 / 任务 / 会话 / 拒答率），不随范围切换；
 * - 范围切换只改 `days`，影响趋势与解析步骤耗时的回溯窗口。
 *
 * 后端已把时间换算到业务时区并格式化成 `YYYY-MM-DD HH:mm:ss`，这里只负责
 * 「今天 / 昨天 / MM-DD」的展示层包装，不再做时区运算。
 */
import { onMounted, reactive } from 'vue'

import { getHomeStats } from '@/api/module_kb/homeStats'

/** 解析步骤口径 → 页面文案；后端只给步骤 key，中文与顺序由前端决定 */
const STEP_LABELS = {
  preprocess: '文档预处理',
  extract: '正文解析',
  artifacts: '产物归档',
  faq: 'FAQ 切片',
  chunk: '正文切片',
  pages: '页面渲染',
  suggest: '建议元数据',
  persist: '产物落库',
}

/** `YYYY-MM-DD HH:mm:ss` → `今天 / 昨天 / MM-DD` + `HH:mm` */
function formatWhen(value) {
  if (!value) return '-'
  const [datePart, timePart = ''] = value.split(' ')
  const key = (date) =>
    `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`

  const today = new Date()
  const yesterday = new Date(today)
  yesterday.setDate(today.getDate() - 1)

  let day = datePart.slice(5)
  if (datePart === key(today)) day = '今天'
  else if (datePart === key(yesterday)) day = '昨天'
  return `${day} ${timePart.slice(0, 5)}`
}

export function useHomeStats() {
  const state = reactive({
    loading: true,
    updatedAt: '-',
    days: 7,

    metrics: {
      knowledgeTotal: 0,
      publicationActive: 0,
      chunks: 0,
      parseJobs: 0,
      sessions: 0,
      turns: 0,
      refuseRate: 0,
      avgTotalMs: 0,
    },

    trend: {
      dates: [],
      publications: [],
      chunks: [],
      turns: [],
    },

    publicationPie: [
      { name: '已生效', value: 0 },
      { name: '已停用', value: 0 },
      { name: '已删除', value: 0 },
    ],
    parseStatus: { queued: 0, running: 0, succeeded: 0, failed: 0 },
    parseSteps: [],
    categories: [],
    recentPublications: [],
    recentChats: [],

    dupPending: 0,
    pendingPublications: 0,
    refuseTurns: 0,
    failTurns: 0,
  })

  function apply(data) {
    state.metrics.knowledgeTotal = data.publication_total
    state.metrics.publicationActive = data.publication_active
    state.metrics.chunks = data.chunk_total
    state.metrics.parseJobs = data.parse_job_total
    state.metrics.sessions = data.session_total
    state.metrics.turns = data.turn_total
    state.metrics.refuseRate = Number((data.no_evidence_rate * 100).toFixed(1))
    state.metrics.avgTotalMs = data.avg_total_ms ?? 0

    state.publicationPie = [
      { name: '已生效', value: data.publication_active },
      { name: '已停用', value: data.publication_inactive },
      { name: '已删除', value: data.publication_deleted },
    ]

    state.parseStatus = {
      queued: data.parse_queued,
      running: data.parse_running,
      succeeded: data.parse_succeeded,
      failed: data.parse_failed,
    }

    state.trend = {
      // 横轴只放 MM-DD：完整日期在 tooltip 里没有额外信息
      dates: data.trend.dates.map((item) => item.slice(5).replace('-', '/')),
      publications: data.trend.publications,
      chunks: data.trend.chunks,
      turns: data.trend.turns,
    }

    state.parseSteps = data.parse_steps.map((item) => ({
      step: STEP_LABELS[item.step] || item.step,
      ms: item.avg_ms,
    }))

    state.categories = data.categories

    state.recentPublications = data.recent_publications.map((row) => ({
      title: row.title || '未命名条目',
      type: row.resource_type === 'faq' ? 'FAQ' : '文档',
      status: row.status,
      time: formatWhen(row.created_time),
    }))

    state.recentChats = data.recent_chats.map((row) => ({
      title: row.title || '未命名会话',
      turns: row.turns,
      evidence: row.evidence,
      time: formatWhen(row.last_active_at),
    }))

    state.dupPending = data.dup_pending
    state.pendingPublications = data.pending_publications
    state.refuseTurns = data.no_evidence_turns
    state.failTurns = data.failed_turns
  }

  async function load(days = state.days) {
    state.loading = true
    state.days = days
    try {
      apply(await getHomeStats({ days }))
      state.updatedAt = new Date().toLocaleTimeString('zh-CN', { hour12: false })
    } catch {
      // 错误提示由请求层统一弹出；这里只避免页面停留在「更新于 -」
      state.updatedAt = '加载失败'
    } finally {
      state.loading = false
    }
  }

  onMounted(() => load())

  return { state, reload: load }
}

/**
 * 解析任务页面的纯计算口径：选项/标签映射、查询参数裁剪、步骤与页图分组的纯 reducer。
 *
 * 不依赖 Vue、不依赖 `@/` 别名，也不读 `import.meta.env`——可直接被 Node 内置测试
 * （`node --test`）导入覆盖。状态与数据加载在 `useParseJob.js`，这里只放入参出参都是
 * 普通值的口径，避免页面派生逻辑散在 computed 与模板之间。
 */

export const RESOURCE_TYPE_OPTIONS = [
  { value: 'document', label: '文档' },
  { value: 'faq', label: 'FAQ' },
]

export const STATUS_OPTIONS = [
  { value: 'queued', label: '排队中' },
  { value: 'running', label: '解析中' },
  { value: 'succeeded', label: '成功' },
  { value: 'failed', label: '失败' },
]

const STATUS_TAG = { queued: 'info', running: 'warning', succeeded: 'success', failed: 'danger' }
const PROGRESS_STATUS = { succeeded: 'success', failed: 'exception' }

export function statusLabel(status) {
  return STATUS_OPTIONS.find((item) => item.value === status)?.label ?? (status || '-')
}

export function statusTagType(status) {
  return STATUS_TAG[status] || 'info'
}

export function resourceTypeLabel(type) {
  return RESOURCE_TYPE_OPTIONS.find((item) => item.value === type)?.label ?? (type || '-')
}

export function progressStatus(row) {
  return PROGRESS_STATUS[row.status]
}

/** 空值不下发：后端将空串视为「不筛选」 */
export function buildQueryParams(params) {
  const result = { page_no: params.page_no, page_size: params.page_size }
  ;[
    'uuid',
    'resource_type',
    'status',
    'error_code',
    'file_name',
    'doc_id',
    'version_id',
    'tenant_id',
    'file_id',
    'metadata_key',
    'metadata_value',
  ].forEach((key) => {
    if (params[key]) result[key] = params[key]
  })
  return result
}

/** 文件大小：1 KB 以下按字节，其余按 KB / MB 保留一位小数；缺失给横线 */
export function formatFileSize(bytes) {
  if (bytes === null || bytes === undefined || bytes === '') return '-'
  const value = Number(bytes)
  if (!Number.isFinite(value) || value < 0) return '-'
  if (value < 1024) return `${Math.round(value)} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

/** 步骤口径与后端 pipeline 一致：faq 与 chunk 按资源类型互斥，不会同时出现 */
export const STEP_LABELS = {
  preprocess: '文档预处理（LibreOffice → PDF）',
  extract: '解析（MinerU → 文本）',
  artifacts: '产物归档（对象存储）',
  faq: 'FAQ 抽取',
  chunk: '正文切片',
  pages: '页图渲染',
  suggest: '建议元数据',
  persist: '产物落库',
}

const STEP_STATUS = {
  running: { label: '运行中', tag: 'warning' },
  succeeded: { label: '成功', tag: 'success' },
  failed: { label: '失败', tag: 'danger' },
  skipped: { label: '跳过', tag: 'info' },
}

export function stepLabel(step) {
  return STEP_LABELS[step] || step || '-'
}

export function stepStatusLabel(status) {
  return STEP_STATUS[status]?.label || status || '-'
}

export function stepTagType(status) {
  return STEP_STATUS[status]?.tag || 'info'
}

/** 后端返回的是相对 API 前缀的预览路径，这里补成同源地址交给 pdf.js */
export function resolvePreviewUrl(path, apiBase) {
  if (!path) return ''
  if (/^https?:\/\//i.test(path)) return path
  return `${apiBase}${path.startsWith('/') ? path : `/${path}`}`
}

/** 耗时：毫秒原样、过一秒换成秒，避免长步骤写成「183000 ms」 */
export function formatDuration(ms) {
  const value = Number(ms)
  if (ms === null || ms === undefined || !Number.isFinite(value)) return '-'
  return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`
}

/** 一步的说明：失败/跳过看原因，成功看轻量元数据（解析器/页数/条数） */
export function stepSummary(row) {
  if (row.error_message) return row.error_message
  const detail = row.detail || {}
  const parts = []
  if (detail.kind) parts.push(detail.converted ? `已转 PDF（${detail.kind}）` : String(detail.kind))
  if (detail.normalized_bytes) parts.push('PDF 已归档')
  if (detail.parser) parts.push(detail.parser)
  if (detail.page_map_source === 'pdf-text') parts.push('页码按 PDF 回填')
  if (detail.pages) parts.push(`${detail.pages} 页`)
  if (detail.chars) parts.push(`${detail.chars} 字`)
  if (detail.images !== undefined) parts.push(`${detail.images} 张图`)
  if (detail.section_chunks !== undefined) parts.push(`${detail.section_chunks} 个段落`)
  if (detail.chunks !== undefined) parts.push(`${detail.chunks} 条切片`)
  if (detail.title) parts.push(detail.title)
  if (detail.markdown) parts.push('已归档')
  return parts.length ? parts.join(' · ') : '-'
}

/** 按执行轮次分组：最新一轮在前（重跑后先看这一轮），组内保持后端执行顺序 */
export function groupStepAttempts(steps) {
  const groups = new Map()
  ;(steps || []).forEach((row) => {
    const attempt = row.attempt ?? 1
    let group = groups.get(attempt)
    if (!group) {
      group = { attempt, steps: [], failed: 0 }
      groups.set(attempt, group)
    }
    group.steps.push(row)
    if (row.status === 'failed') group.failed += 1
  })
  return [...groups.values()].sort((a, b) => b.attempt - a.attempt)
}

/** 当前轮次里失败的那一步：抽屉顶部的「重跑」直接以它作起点 */
export function failedStepIn(steps, attempt) {
  return (steps || []).find((row) => (row.attempt ?? 1) === attempt && row.status === 'failed') || null
}

/** 预处理 PDF 预览地址来源行：优先当前轮次，历史轮次兜底取最近一条 */
export function pickNormalizedPreviewRow(steps, attempt) {
  const rows = (steps || []).filter((row) => row.step === 'preprocess' && row.preview_url)
  return rows.find((item) => (item.attempt ?? 1) === attempt) || rows[rows.length - 1] || null
}

/** 页码文案：解析产物只在定位到页时回填 page_from/page_to，两者相等即单页 */
export function chunkPageText(chunk) {
  if (chunk?.page_from === undefined || chunk?.page_from === null) return '未标注页码'
  const from = chunk.page_from
  const to = chunk.page_to
  return to === undefined || to === null || to === from ? `第 ${from} 页` : `第 ${from}-${to} 页`
}

/** 无 heading 时的兜底标题：压平空白并去掉 Markdown 标记后截断，避免目录里出现 `##` */
export function chunkExcerpt(chunk, max = 24) {
  const text = String(chunk?.content || '')
    .replace(/^\s*#{1,6}\s*/gm, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (!text) return '（空切片）'
  return text.length > max ? `${text.slice(0, max)}…` : text
}

/**
 * 目录按起始页去重：同一页的多条切片并成一条目录项（一页一条）。
 * 页码缺失的切片单独归为「未标注页码」一组，不伪造归属。
 */
export function groupChunksByPage(chunks) {
  const groups = []
  const index = new Map()
  ;(chunks || []).forEach((chunk) => {
    const pageNo = chunk.page_from ?? null
    const key = pageNo === null ? 'unpaged' : `page-${pageNo}`
    let group = index.get(key)
    if (!group) {
      group = { key, pageNo, pageText: chunkPageText(chunk), chunks: [] }
      index.set(key, group)
      groups.push(group)
    }
    group.chunks.push(chunk)
  })
  return groups.map((group) => ({
    ...group,
    // 目录第二行：条数 + 首条标题，兼顾「这页切了几块」与「这页讲什么」
    summary: `${group.chunks.length} 条${group.chunks[0]?.heading ? ` · ${group.chunks[0].heading}` : ''}`,
  }))
}

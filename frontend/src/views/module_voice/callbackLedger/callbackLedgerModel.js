/**
 * 回调台账页面的纯计算口径：查询参数裁剪、回调类型/状态标签元数据与时间线节点类型映射。
 *
 * 不依赖 Vue，导入路径用相对路径而非 `@/` 别名，可直接被 Node 内置测试（`node --test`）导入覆盖。
 * 状态与数据加载在页面组件中，这里只放入参出参都是普通值的口径。
 */

import { VoiceCallbackKindMeta, VoiceCallbackStatusMeta } from '../../../enums/voice.js'

/**
 * 去掉空值再下发筛选条件；时间范围按 BaseQueryParam.started_time 二元数组传参
 * @param {object} params 表格查询对象（含分页与筛选字段）
 * @param {string[]} [startedRange] 时间范围 [开始, 结束]
 * @returns {object} 下发给后端的查询参数
 */
export function buildCallbackLedgerParams(params, startedRange) {
  const merged = { page_no: params.page_no, page_size: params.page_size }
  const jobId = String(params.job_id ?? '').trim()
  if (jobId) merged.job_id = jobId
  const callbackKind = String(params.callback_kind ?? '').trim()
  if (callbackKind) merged.callback_kind = callbackKind
  const status = String(params.status ?? '').trim()
  if (status) merged.status = status
  const targetUrl = String(params.target_url ?? '').trim()
  if (targetUrl) merged.target_url = targetUrl
  if (Array.isArray(startedRange) && startedRange.length === 2) {
    merged.started_time = startedRange
  }
  return merged
}

/** 取枚举展示元数据，未知值降级为原文 + info，空值给 — */
function resolveMeta(metaMap, value) {
  if (value === null || value === undefined || value === '') return { label: '—', type: 'info' }
  return metaMap[value] || { label: String(value), type: 'info' }
}

/**
 * 回调类型展示元数据
 * @param {string|null|undefined} value callback_kind
 * @returns {{ label: string, type: string }} 展示元数据
 */
export function callbackKindMeta(value) {
  return resolveMeta(VoiceCallbackKindMeta, value)
}

/**
 * 台账状态展示元数据
 * @param {string|null|undefined} value status
 * @returns {{ label: string, type: string }} 展示元数据
 */
export function callbackStatusMeta(value) {
  return resolveMeta(VoiceCallbackStatusMeta, value)
}

/**
 * 同 job attempt 时间线节点颜色类型
 * @param {string|null|undefined} status status
 * @returns {'success'|'danger'|'warning'|'info'} el-timeline-item 的 type
 */
export function callbackTimelineType(status) {
  if (status === 'succeeded') return 'success'
  if (status === 'failed' || status === 'exhausted') return 'danger'
  if (status === 'running') return 'warning'
  return 'info'
}

/**
 * 语音质检（管理台）共用工具
 * - 墙钟时间字面展示：接口输出北京墙钟字符串（无偏移），不再经浏览器时区换算
 * - 业务 ID 自动生成：finding- / review- 前缀
 * - JSON 对象文本框校验：证据以外的 scope_ref / corrected_value 等字段提交前使用
 * - 当前操作人本地记忆：无登录态阶段供 reviewer_id / decided_by 默认值回填
 */

import { VoiceStorageKey } from '@/enums/voice'

/** 补零 */
function pad(value) {
  return String(value).padStart(2, '0')
}

/**
 * 按字面展示接口返回的北京墙钟时间
 * @param {string|null|undefined} value 接口时间字符串（YYYY-MM-DD HH:mm:ss）
 * @returns {string} 可展示文本；空值显示 —
 */
export function formatWallClock(value) {
  if (value === null || value === undefined || value === '') return '—'
  const text = String(value).trim()
  const matched = text.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})/)
  if (matched) return `${matched[1]} ${matched[2]}`
  return text
}

/**
 * 生成语音质检业务 ID
 * @param {'finding'|'review'} prefix 业务前缀
 * @returns {string} 形如 finding-YYYYMMDDHHMMSS-<4位随机十六进制>
 */
export function generateVoiceBusinessId(prefix) {
  const now = new Date()
  const stamp = [
    now.getFullYear(),
    pad(now.getMonth() + 1),
    pad(now.getDate()),
    pad(now.getHours()),
    pad(now.getMinutes()),
    pad(now.getSeconds()),
  ].join('')
  const suffix = Math.floor(Math.random() * 0x10000).toString(16).padStart(4, '0')
  return `${prefix}-${stamp}-${suffix}`
}

/** 生成管理发现 ID */
export function generateFindingId() {
  return generateVoiceBusinessId('finding')
}

/** 生成复核 ID */
export function generateReviewId() {
  return generateVoiceBusinessId('review')
}

/**
 * 解析 JSON 对象文本框
 * 空文本在非必填时返回 null，提交时按字段是否可选决定是否省略；数组与标量一律拒绝。
 * @param {string} text 文本框内容
 * @param {{ fieldLabel?: string, required?: boolean }} [options] 校验选项
 * @returns {{ ok: boolean, value: object|null, error: string }} 校验结果
 */
export function parseJsonObjectText(text, { fieldLabel = 'JSON', required = false } = {}) {
  const raw = typeof text === 'string' ? text.trim() : ''
  if (!raw) {
    if (required) return { ok: false, value: null, error: `${fieldLabel}不能为空` }
    return { ok: true, value: null, error: '' }
  }

  let parsed
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { ok: false, value: null, error: `${fieldLabel}不是合法的 JSON` }
  }

  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, value: null, error: `${fieldLabel}必须是 JSON 对象` }
  }

  return { ok: true, value: parsed, error: '' }
}

/**
 * 取枚举展示元数据，未知值降级为原文 + info 标签
 * @param {Record<string, {label: string, type?: string, effect?: string}>} metaMap 元数据映射
 * @param {string|null|undefined} value 枚举值
 * @returns {{ label: string, type: string, effect?: string }} 展示元数据
 */
export function resolveVoiceTagMeta(metaMap, value) {
  if (value === null || value === undefined || value === '') return { label: '—', type: 'info' }
  return metaMap?.[value] || { label: String(value), type: 'info' }
}

/** 读取本地记忆的当前操作人 */
export function getRememberedVoiceOperator() {
  try {
    return localStorage.getItem(VoiceStorageKey.OPERATOR) || ''
  } catch {
    return ''
  }
}

/**
 * 写入本地记忆的当前操作人（空值忽略，存储不可用时静默失败）
 * @param {string} name 操作人姓名或账号
 */
export function rememberVoiceOperator(name) {
  const value = (name || '').trim()
  if (!value) return
  try {
    localStorage.setItem(VoiceStorageKey.OPERATOR, value)
  } catch {
    // 隐私模式或存储不可用时忽略，不影响表单提交
  }
}

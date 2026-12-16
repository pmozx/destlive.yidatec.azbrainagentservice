import request from '@/utils/request'

/**
 * 语音质检管理端接口：管理发现（表 sbp_ai_voice_finding）
 * 后端：backend/app/modules/voice/finding/controller.py，前缀 /api/v1/voice/findings
 */

/**
 * 分页查询管理发现（GET /api/v1/voice/findings/list）
 * params: finding_id / scope / type / severity / status / title / owner / 分页
 */
export function getVoiceFindingList(params) {
  return request.get('/voice/findings/list', { params })
}

/** 查询管理发现详情（GET /api/v1/voice/findings/detail/{finding_id}） */
export function getVoiceFindingDetail(findingId) {
  return request.get(`/voice/findings/detail/${findingId}`)
}

/**
 * 登记管理发现（POST /api/v1/voice/findings/create）
 * data: { finding_id, scope, scope_ref, type, severity, title, description?, evidence?, suggestion?, owner? }
 * 证据引用按 report_ids / job_ids / result_ids / rule_ids 分组，须回查得到真实行
 */
export function createVoiceFinding(data) {
  return request.post('/voice/findings/create', data)
}

/**
 * 更新管理发现（PUT /api/v1/voice/findings/update/{finding_id}）
 * data: { severity?, title?, description?, evidence?, suggestion?, status?, owner?, resolved_time? }
 * 不含 scope / scope_ref / type；切终态自动补 resolved_time，切回开放态自动清空
 */
export function updateVoiceFinding(findingId, data) {
  return request.put(`/voice/findings/update/${findingId}`, data)
}

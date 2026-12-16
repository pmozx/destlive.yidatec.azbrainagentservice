import request from '@/utils/request'

/**
 * 语音质检管理端接口：单通报告（表 sbp_ai_voice_qc_report 的展示形状）
 * 后端：backend/app/modules/voice/qc_report/controller.py，前缀 /api/v1/voice/qc-reports
 * 与契约面 /v1/voice/* 分层，管理面走 /api/v1 基座。
 */

/**
 * 分页查询单通报告（GET /api/v1/voice/qc-reports/list）
 * params: bus_team_id / final_grade / interaction_id / job_id / result_id / created_time 范围 / 分页
 */
export function getVoiceQcReportList(params) {
  return request.get('/voice/qc-reports/list', { params })
}

/** 查询单通报告详情（GET /api/v1/voice/qc-reports/detail/{report_id}） */
export function getVoiceQcReportDetail(reportId) {
  return request.get(`/voice/qc-reports/detail/${reportId}`)
}

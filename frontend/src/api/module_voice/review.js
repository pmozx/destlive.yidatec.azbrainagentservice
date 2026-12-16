import request from '@/utils/request'

/**
 * 语音质检管理端接口：复核申诉（表 sbp_ai_voice_review）
 * 后端：backend/app/modules/voice/review/controller.py，前缀 /api/v1/voice/reviews
 */

/**
 * 分页查询复核记录（GET /api/v1/voice/reviews/list）
 * params: job_id / result_id / rule_id / review_type / reviewer_id / status / 分页
 */
export function getVoiceReviewList(params) {
  return request.get('/voice/reviews/list', { params })
}

/** 查询复核记录详情（GET /api/v1/voice/reviews/detail/{review_id}） */
export function getVoiceReviewDetail(reviewId) {
  return request.get(`/voice/reviews/detail/${reviewId}`)
}

/**
 * 发起申诉 / 修正（POST /api/v1/voice/reviews/create）
 * data: { review_id, job_id, result_id, rule_id?, review_type, reviewer_id, reviewer_role?, corrected_value?, reason? }
 * original_value 由服务端从 qc_result 快照，前端不提交该字段
 */
export function createVoiceReview(data) {
  return request.post('/voice/reviews/create', data)
}

/**
 * 更新复核记录（PUT /api/v1/voice/reviews/update/{review_id}）
 * data: { status?, corrected_value?, reason?, decided_by?, decided_time? }
 * 仅 pending 可改；终态后不可再改；决定人须与发起人不同
 */
export function updateVoiceReview(reviewId, data) {
  return request.put(`/voice/reviews/update/${reviewId}`, data)
}

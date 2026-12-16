import request from '@/utils/request'

/**
 * 语音质检管理端接口：出站回调台账（表 sbp_ai_voice_qc_callback_ledger）
 * 后端：backend/app/modules/voice/qc_callback_ledger/controller.py，前缀 /api/v1/voice/callback-ledgers
 * 只读接口：台账由出站回调流水线写入，管理端不提供重推、删除等写操作。
 */

/**
 * 分页查询回调台账（GET /api/v1/voice/callback-ledgers/list）
 * params: job_id / callback_kind / status / target_url / started_time 范围 / 分页
 */
export function getVoiceCallbackLedgerList(params) {
  return request.get('/voice/callback-ledgers/list', { params })
}

/** 查询回调台账详情（GET /api/v1/voice/callback-ledgers/detail/{ledger_id}），含同 job 全部 attempt 序列 */
export function getVoiceCallbackLedgerDetail(ledgerId) {
  return request.get(`/voice/callback-ledgers/detail/${ledgerId}`)
}

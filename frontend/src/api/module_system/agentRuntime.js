import request from '@/utils/request'

/** 当前装配快照（GET /api/v1/system/agent-runtime，只读内存、不触发重建） */
export function getAgentRuntime() {
  return request.get('/system/agent-runtime')
}

/**
 * 重建装配并回同一形状（POST /api/v1/system/agent-runtime/reload）
 * 保存配置 / 发布模板之后必须调它：写接口只把快照打标过期，真正重建在这里
 */
export function reloadAgentRuntime() {
  return request.post('/system/agent-runtime/reload', null, { timeout: 60000 })
}

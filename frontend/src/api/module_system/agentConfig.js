import request from '@/utils/request'

/** 分页查询智能体配置（GET /api/v1/system/agent-configs/list，按排序号升序） */
export function getAgentConfigList(params) {
  return request.get('/system/agent-configs/list', { params })
}

/** 智能体配置详情（GET /api/v1/system/agent-configs/detail/{id}） */
export function getAgentConfigDetail(id) {
  return request.get(`/system/agent-configs/detail/${id}`)
}

/** 新增智能体配置（POST .../create；调用键唯一，模型与模板引用当场校验） */
export function createAgentConfig(data) {
  return request.post('/system/agent-configs/create', data)
}

/** 更新智能体配置（PUT .../update/{id}；停用默认行需同时传 is_default=false） */
export function updateAgentConfig(id, data) {
  return request.put(`/system/agent-configs/update/${id}`, data)
}

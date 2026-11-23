import request from '@/utils/request'

/** 分页查询模板版本（GET /api/v1/system/prompt-templates/list，同 name 下版本大的在前） */
export function getPromptTemplateList(params) {
  return request.get('/system/prompt-templates/list', { params })
}

/** 模板版本详情（GET /api/v1/system/prompt-templates/detail/{id}） */
export function getPromptTemplateDetail(id) {
  return request.get(`/system/prompt-templates/detail/${id}`)
}

/** 新增模板版本（POST .../create；版本号由后端 max+1 分配，落库即 draft） */
export function createPromptTemplate(data) {
  return request.post('/system/prompt-templates/create', data)
}

/** 发布版本（POST .../publish/{id}；同名其余 active 版本自动降为 retired） */
export function publishPromptTemplate(id) {
  return request.post(`/system/prompt-templates/publish/${id}`)
}

/** 下线版本（POST .../retire/{id}；被钉住或断掉跟随者可被后端拒绝） */
export function retirePromptTemplate(id) {
  return request.post(`/system/prompt-templates/retire/${id}`)
}

/** 预览渲染结果（POST .../preview，不落库）：正文 + 三类问题清单 */
export function previewPromptTemplate(data) {
  return request.post('/system/prompt-templates/preview', data)
}

/** 引用该模板名的智能体（GET .../references?name=，含停用行） */
export function getPromptTemplateReferences(name) {
  return request.get('/system/prompt-templates/references', { params: { name } })
}

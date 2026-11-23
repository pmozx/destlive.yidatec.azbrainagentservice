import request from '@/utils/request'

/**
 * 首页统计。
 *
 * 一次请求取回指标条、趋势、分类与步骤分布、待处理与最近记录——后端在同一事务里聚合，
 * 页面拿到的是同一时刻的快照。`days` 只影响趋势与解析耗时的回溯窗口，KPI 是当前状态，
 * 不随时间窗变化。
 */
export function getHomeStats(params = {}) {
  return request.get('/kb/home-stats', { params })
}

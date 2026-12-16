/**
 * 语音质检（管理台）枚举与展示元数据
 * 与后端 app/modules/voice/{finding,review}/service.py 的枚举元组、
 * 单通报告计分口径（00-document/11-服务大脑-语音质检相关资料 03-数据字典与报告计分约定）保持一致。
 */

/** 规则判定三态（rule_results[].status / category_results[].status） */
export const VoiceRuleStatus = Object.freeze({
  SCORED: 'scored',
  MISSING: 'missing',
  NOT_APPLICABLE: 'not_applicable',
})

/** 规则三态的展示文案与标签类型；missing 按缺失计 0 分并入分母，not_applicable 数值恒为 — */
export const VoiceRuleStatusMeta = Object.freeze({
  [VoiceRuleStatus.SCORED]: { label: '已判定', type: 'success' },
  [VoiceRuleStatus.MISSING]: { label: '缺失（计 0 分入分母）', type: 'warning' },
  [VoiceRuleStatus.NOT_APPLICABLE]: { label: '不适用', type: 'info' },
})

/** 计分状态（qc_report.scoring_status / scoring.status） */
export const VoiceScoringStatus = Object.freeze({
  SCORED: 'scored',
  NOT_SCORED: 'not_scored',
})

/** 最终等级（payload.summary.final_grade）；无有效评分不等于 0 分 */
export const VoiceGrade = Object.freeze({
  EXCELLENT: '优秀',
  AVERAGE: '一般',
  POOR: '较差',
  NOT_SCORED: '无有效评分',
})

/** 最终等级筛选项 */
export const VoiceGradeOptions = Object.freeze([
  VoiceGrade.EXCELLENT,
  VoiceGrade.AVERAGE,
  VoiceGrade.POOR,
  VoiceGrade.NOT_SCORED,
])

/** 最终等级的展示文案与标签类型 */
export const VoiceGradeMeta = Object.freeze({
  [VoiceGrade.EXCELLENT]: { label: VoiceGrade.EXCELLENT, type: 'success' },
  [VoiceGrade.AVERAGE]: { label: VoiceGrade.AVERAGE, type: 'warning' },
  [VoiceGrade.POOR]: { label: VoiceGrade.POOR, type: 'danger' },
  [VoiceGrade.NOT_SCORED]: { label: VoiceGrade.NOT_SCORED, type: 'info' },
})

/** 绩效口径标签（接口已返回 performance_label，这里只保留标准文案常量） */
export const VoicePerformanceLabel = Object.freeze({
  COUNTED: '计入绩效',
  EXCLUDED: '不计绩效',
})

/** 一致性状态（scoring.knowledge_consistency.status / scoring.ticket_consistency.status） */
export const VoiceConsistencyStatusMeta = Object.freeze({
  consistent: { label: '一致', type: 'success' },
  inconsistent: { label: '不一致', type: 'danger' },
  insufficient: { label: '依据不足', type: 'info' },
})

/** 风险等级（scoring.risks[].level） */
export const VoiceRiskLevelMeta = Object.freeze({
  high: { label: '高', type: 'danger' },
  medium: { label: '中', type: 'warning' },
  low: { label: '低', type: 'info' },
})

/** 管理发现作用范围（后端 FINDING_SCOPES） */
export const VoiceFindingScope = Object.freeze({
  INTERACTION: 'interaction',
  TEAM: 'team',
  PERIOD: 'period',
  GLOBAL: 'global',
})

export const VoiceFindingScopeMeta = Object.freeze({
  [VoiceFindingScope.INTERACTION]: { label: '单通', type: 'info' },
  [VoiceFindingScope.TEAM]: { label: '团队', type: 'primary' },
  [VoiceFindingScope.PERIOD]: { label: '周期', type: 'warning' },
  [VoiceFindingScope.GLOBAL]: { label: '全局', type: 'danger' },
})

/** 管理发现严重程度（后端 FINDING_SEVERITIES） */
export const VoiceFindingSeverity = Object.freeze({
  HIGH: 'high',
  MEDIUM: 'medium',
  LOW: 'low',
})

export const VoiceFindingSeverityMeta = Object.freeze({
  [VoiceFindingSeverity.HIGH]: { label: '高', type: 'danger' },
  [VoiceFindingSeverity.MEDIUM]: { label: '中', type: 'warning' },
  [VoiceFindingSeverity.LOW]: { label: '低', type: 'info' },
})

/** 管理发现处理状态（后端 FINDING_STATUSES） */
export const VoiceFindingStatus = Object.freeze({
  OPEN: 'open',
  IN_PROGRESS: 'in_progress',
  RESOLVED: 'resolved',
  WONTFIX: 'wontfix',
})

export const VoiceFindingStatusMeta = Object.freeze({
  [VoiceFindingStatus.OPEN]: { label: '待处理', type: 'info' },
  [VoiceFindingStatus.IN_PROGRESS]: { label: '处理中', type: 'primary' },
  [VoiceFindingStatus.RESOLVED]: { label: '已解决', type: 'success' },
  [VoiceFindingStatus.WONTFIX]: { label: '不处理', type: 'info', effect: 'plain' },
})

/**
 * 管理发现类型的预置建议值（仅作录入下拉建议，不翻译展示）
 * finding.type 是自由字符串，接口按原样值展示与筛选。
 */
export const VoiceFindingTypePresets = Object.freeze([
  'violation_cluster',
  'quality_trend',
  'coaching_gap',
])

/** 复核类型（后端 REVIEW_TYPES）；发起复核时只提供 appeal / correction */
export const VoiceReviewType = Object.freeze({
  APPEAL: 'appeal',
  CORRECTION: 'correction',
  APPROVE: 'approve',
  REJECT: 'reject',
})

export const VoiceReviewTypeMeta = Object.freeze({
  [VoiceReviewType.APPEAL]: { label: '申诉', type: 'warning' },
  [VoiceReviewType.CORRECTION]: { label: '修正', type: 'primary' },
  [VoiceReviewType.APPROVE]: { label: '批准', type: 'success' },
  [VoiceReviewType.REJECT]: { label: '拒绝', type: 'danger' },
})

/** 发起复核可选的类型（approve / reject 仅作为历史记录类型存在） */
export const VoiceReviewCreateTypeOptions = Object.freeze([
  VoiceReviewType.APPEAL,
  VoiceReviewType.CORRECTION,
])

/** 复核决定态（后端 REVIEW_STATUSES） */
export const VoiceReviewStatus = Object.freeze({
  PENDING: 'pending',
  APPROVED: 'approved',
  REJECTED: 'rejected',
})

export const VoiceReviewStatusMeta = Object.freeze({
  [VoiceReviewStatus.PENDING]: { label: '待决定', type: 'warning' },
  [VoiceReviewStatus.APPROVED]: { label: '已批准', type: 'success' },
  [VoiceReviewStatus.REJECTED]: { label: '已拒绝', type: 'danger' },
})

/** 复核发起人角色（后端 REVIEWER_ROLES） */
export const VoiceReviewerRole = Object.freeze({
  AGENT: 'agent',
  SUPERVISOR: 'supervisor',
  ADMIN: 'admin',
})

export const VoiceReviewerRoleMeta = Object.freeze({
  [VoiceReviewerRole.AGENT]: { label: '座席', type: 'info' },
  [VoiceReviewerRole.SUPERVISOR]: { label: '主管', type: 'primary' },
  [VoiceReviewerRole.ADMIN]: { label: '管理员', type: 'warning' },
})

/** 回调台账回调类型（后端 VOICE_QC_CALLBACK_KINDS，对应回调时的任务态） */
export const VoiceCallbackKind = Object.freeze({
  ACCEPTED: 'accepted',
  RUNNING: 'running',
  SUCCEEDED: 'succeeded',
  FAILED: 'failed',
  PARTIAL: 'partial',
})

export const VoiceCallbackKindMeta = Object.freeze({
  [VoiceCallbackKind.ACCEPTED]: { label: '已受理', type: 'info' },
  [VoiceCallbackKind.RUNNING]: { label: '处理中', type: 'warning' },
  [VoiceCallbackKind.SUCCEEDED]: { label: '成功', type: 'success' },
  [VoiceCallbackKind.FAILED]: { label: '失败', type: 'danger' },
  [VoiceCallbackKind.PARTIAL]: { label: '部分成功', type: 'warning' },
})

/** 回调类型筛选项 */
export const VoiceCallbackKindOptions = Object.freeze([
  VoiceCallbackKind.ACCEPTED,
  VoiceCallbackKind.RUNNING,
  VoiceCallbackKind.SUCCEEDED,
  VoiceCallbackKind.FAILED,
  VoiceCallbackKind.PARTIAL,
])

/** 回调台账状态（后端 VOICE_QC_CALLBACK_STATUSES） */
export const VoiceCallbackStatus = Object.freeze({
  RUNNING: 'running',
  SUCCEEDED: 'succeeded',
  FAILED: 'failed',
  EXHAUSTED: 'exhausted',
})

export const VoiceCallbackStatusMeta = Object.freeze({
  [VoiceCallbackStatus.RUNNING]: { label: '进行中', type: 'warning' },
  [VoiceCallbackStatus.SUCCEEDED]: { label: '成功', type: 'success' },
  [VoiceCallbackStatus.FAILED]: { label: '失败', type: 'danger' },
  [VoiceCallbackStatus.EXHAUSTED]: { label: '重试耗尽', type: 'danger' },
})

/** 回调台账状态筛选项 */
export const VoiceCallbackStatusOptions = Object.freeze([
  VoiceCallbackStatus.RUNNING,
  VoiceCallbackStatus.SUCCEEDED,
  VoiceCallbackStatus.FAILED,
  VoiceCallbackStatus.EXHAUSTED,
])

/** 语音质检管理台本地存储键名 */
export const VoiceStorageKey = Object.freeze({
  OPERATOR: 'agent_voice_operator',
})

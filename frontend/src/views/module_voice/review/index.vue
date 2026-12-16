<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">复核申诉</h2>
        <p class="page-header__desc">
          发起申诉或修正并完成复核决定：原始 AI 判断由服务端快照保留，决定人须与发起人不同
        </p>
      </div>
      <div class="page-header__actions">
        <el-button type="primary" size="small" @click="openCreate">
          <el-icon><Plus /></el-icon>
          <span>发起复核</span>
        </el-button>
        <el-button size="small" :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          <span>刷新</span>
        </el-button>
      </div>
    </div>

    <SectionCard flush>
      <div class="voice-toolbar">
        <el-form :inline="true" :model="query" size="small" @submit.prevent>
          <el-form-item label="状态">
            <el-select v-model="query.status" placeholder="全部" clearable style="width: 110px">
              <el-option
                v-for="(item, key) in VoiceReviewStatusMeta"
                :key="key"
                :label="item.label"
                :value="key"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="复核类型">
            <el-select v-model="query.review_type" placeholder="全部" clearable style="width: 110px">
              <el-option
                v-for="(item, key) in VoiceReviewTypeMeta"
                :key="key"
                :label="item.label"
                :value="key"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="发起人">
            <el-input
              v-model="query.reviewer_id"
              placeholder="精确匹配"
              clearable
              style="width: 140px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item label="任务 ID">
            <el-input
              v-model="query.job_id"
              placeholder="精确匹配"
              clearable
              style="width: 170px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="loading" @click="search">查询</el-button>
            <el-button @click="reset">重置</el-button>
          </el-form-item>
        </el-form>
      </div>

      <el-table v-loading="loading" :data="list" size="small" style="width: 100%">
        <el-table-column label="复核 ID" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.review_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="任务 ID" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.job_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="判定结果 ID" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.result_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="规则 ID" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.rule_id" class="text-mono">{{ row.rule_id }}</span>
            <el-tag v-else size="small" type="info" effect="plain">整单</el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="复核类型" width="96">
          <template #default="{ row }">
            <el-tag :type="typeMeta(row.review_type).type" size="small" effect="light">
              {{ typeMeta(row.review_type).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="发起人" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.reviewer_id || '—' }}</span>
            <span v-if="row.reviewer_role" class="text-secondary">
              （{{ roleMeta(row.reviewer_role).label }}）
            </span>
          </template>
        </el-table-column>
        <el-table-column align="center" label="状态" width="92">
          <template #default="{ row }">
            <el-tag :type="statusMeta(row.status).type" size="small" effect="light">
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="决定人" width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.decided_by || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="决定时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.decided_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="创建时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.created_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="操作" width="112" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="row.status === VoiceReviewStatus.PENDING"
              link
              type="warning"
              size="small"
              @click="openDecision(row)"
            >
              决定
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无复核记录" :image-size="80" />
        </template>
      </el-table>

      <div class="voice-pagination">
        <el-pagination
          :current-page="pagination.page_no"
          :page-size="pagination.page_size"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          background
          size="small"
          @current-change="handlePageChange"
          @size-change="handleSizeChange"
        />
      </div>
    </SectionCard>

    <el-drawer v-model="detailVisible" title="复核记录详情" size="980px" destroy-on-close>
      <div v-loading="detailLoading" class="review-detail">
        <template v-if="detail">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="复核 ID">
              <span class="text-mono">{{ detail.review_id || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag :type="statusMeta(detail.status).type" size="small" effect="light">
                {{ statusMeta(detail.status).label }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="任务 ID">
              <span class="text-mono">{{ detail.job_id || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="判定结果 ID">
              <span class="text-mono">{{ detail.result_id || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="规则 ID">
              <span v-if="detail.rule_id" class="text-mono">{{ detail.rule_id }}</span>
              <span v-else>整单</span>
            </el-descriptions-item>
            <el-descriptions-item label="复核类型">
              <el-tag :type="typeMeta(detail.review_type).type" size="small" effect="light">
                {{ typeMeta(detail.review_type).label }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="发起人">{{ detail.reviewer_id || '—' }}</el-descriptions-item>
            <el-descriptions-item label="发起人角色">
              {{ detail.reviewer_role ? roleMeta(detail.reviewer_role).label : '—' }}
            </el-descriptions-item>
            <el-descriptions-item label="决定人">{{ detail.decided_by || '—' }}</el-descriptions-item>
            <el-descriptions-item label="决定时间">
              {{ formatWallClock(detail.decided_time) }}
            </el-descriptions-item>
            <el-descriptions-item label="创建时间">
              {{ formatWallClock(detail.created_time) }}
            </el-descriptions-item>
            <el-descriptions-item label="更新时间">
              {{ formatWallClock(detail.updated_time) }}
            </el-descriptions-item>
            <el-descriptions-item label="复核说明" :span="2">
              <span class="review-detail__text">{{ detail.reason || '—' }}</span>
            </el-descriptions-item>
          </el-descriptions>

          <div v-if="isPending" class="review-detail__actions">
            <el-button size="small" type="primary" plain @click="openModify">
              <el-icon><EditPen /></el-icon>
              <span>修改修正值 / 说明</span>
            </el-button>
            <el-button size="small" type="success" @click="openDecision(detail, VoiceReviewStatus.APPROVED)">
              <el-icon><CircleCheck /></el-icon>
              <span>批准</span>
            </el-button>
            <el-button size="small" type="danger" @click="openDecision(detail, VoiceReviewStatus.REJECTED)">
              <el-icon><CircleClose /></el-icon>
              <span>拒绝</span>
            </el-button>
            <span class="review-detail__hint">决定人须与发起人不同，决定时间由服务端生成</span>
          </div>
          <p v-else class="review-detail__readonly">
            复核已终态（{{ statusMeta(detail.status).label }}），记录只读，不再提供修改与决定操作。
          </p>

          <div class="review-section-title">原始值与修正值对照</div>
          <div class="review-compare">
            <div class="review-compare__col">
              <div class="review-compare__head">
                <span>原始值（AI 原判快照）</span>
                <span class="text-secondary">服务端写入，只读</span>
              </div>
              <el-descriptions :column="1" border size="small" class="review-summary">
                <el-descriptions-item
                  v-for="field in originalSummary"
                  :key="field.label"
                  :label="field.label"
                >
                  {{ field.value }}
                </el-descriptions-item>
              </el-descriptions>
              <JsonViewer
                :data="detail.original_value"
                title="original_value"
                placeholder="无原始值"
                max-height="360px"
              />
            </div>
            <div class="review-compare__col">
              <div class="review-compare__head">
                <span>修正值</span>
                <span class="text-secondary">服务端采信后写入</span>
              </div>
              <el-descriptions :column="1" border size="small" class="review-summary">
                <el-descriptions-item
                  v-for="field in correctedSummary"
                  :key="field.label"
                  :label="field.label"
                >
                  {{ field.value }}
                </el-descriptions-item>
              </el-descriptions>
              <JsonViewer
                :data="detail.corrected_value"
                title="corrected_value"
                placeholder="未填写修正值"
                max-height="360px"
              />
            </div>
          </div>

          <el-collapse v-model="rawPanels" class="review-raw">
            <el-collapse-item title="原始记录（JSON）" name="raw">
              <JsonViewer
                :data="detail"
                title="复核记录"
                placeholder="无原始记录"
                max-height="360px"
              />
            </el-collapse-item>
          </el-collapse>
        </template>

        <template v-else-if="!detailLoading">
          <el-alert v-if="detailError" type="error" :closable="false" show-icon :title="detailError" />
          <el-empty :description="detailError ? '复核详情加载失败' : '未获取到复核详情'" :image-size="90" />
        </template>
      </div>
    </el-drawer>

    <el-dialog v-model="modifyVisible" title="修改修正值与说明" width="720px" destroy-on-close>
      <el-form
        ref="modifyFormRef"
        :model="modifyForm"
        :rules="modifyRules"
        label-width="110px"
        size="small"
      >
        <el-form-item label="修正值" prop="corrected_value_text">
          <el-input
            v-model="modifyForm.corrected_value_text"
            type="textarea"
            :rows="5"
            class="review-json-input"
            placeholder="JSON 对象，可选；留空表示不修改修正值"
          />
          <p class="review-form__hint">
            仅提交 corrected_value 与 reason，不会改动原始值、状态或决定人；非空时必须是 JSON 对象
          </p>
        </el-form-item>
        <el-form-item label="复核说明">
          <el-input
            v-model="modifyForm.reason"
            type="textarea"
            :rows="3"
            placeholder="可选：补充说明"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="modifyVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="modifySubmitting" @click="submitModify">
          保存
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="decisionVisible" :title="decisionTitle" width="680px" destroy-on-close>
      <el-alert
        v-if="decisionTarget"
        class="review-decision__alert"
        :type="isApproveDecision ? 'success' : 'error'"
        :closable="false"
        show-icon
        :title="`确认${isApproveDecision ? '批准' : '拒绝'}该复核？`"
        :description="`复核 ${decisionTarget.review_id || '—'} · 发起人 ${decisionTarget.reviewer_id || '—'}；决定时间由服务端生成，决定人不能与发起人相同`"
      />
      <el-form
        ref="decisionFormRef"
        :model="decisionForm"
        :rules="decisionRules"
        label-width="110px"
        size="small"
      >
        <el-form-item label="决定结果" prop="status">
          <el-select v-model="decisionForm.status" style="width: 100%">
            <el-option label="批准" :value="VoiceReviewStatus.APPROVED" />
            <el-option label="拒绝" :value="VoiceReviewStatus.REJECTED" />
          </el-select>
        </el-form-item>
        <el-form-item label="决定人" prop="decided_by">
          <el-input
            v-model="decisionForm.decided_by"
            maxlength="64"
            clearable
            placeholder="输入决定人姓名或账号"
            @blur="rememberDecider"
            @change="rememberDecider"
          />
          <p v-if="decisionBlocker && decisionForm.decided_by.trim()" class="review-form__error">
            {{ decisionBlocker }}
          </p>
          <p v-else class="review-form__hint">默认带出本机记住的操作人，改动后自动回写</p>
        </el-form-item>
        <el-form-item label="说明">
          <el-input
            v-model="decisionForm.reason"
            type="textarea"
            :rows="3"
            placeholder="可选：批准 / 拒绝说明"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="decisionVisible = false">取消</el-button>
        <el-button
          size="small"
          :type="isApproveDecision ? 'success' : 'danger'"
          :loading="decisionSubmitting"
          :disabled="Boolean(decisionBlocker)"
          @click="submitDecision"
        >
          {{ isApproveDecision ? '确认批准' : '确认拒绝' }}
        </el-button>
      </template>
    </el-dialog>

    <ReviewCreateDialog v-model="createVisible" @created="handleReviewCreated" />
  </div>
</template>

<script setup>
import { computed, nextTick, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  getVoiceReviewDetail,
  getVoiceReviewList,
  updateVoiceReview,
} from '@/api/module_voice/review'
import JsonViewer from '@/components/common/JsonViewer.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import {
  VoiceReviewStatus,
  VoiceReviewStatusMeta,
  VoiceReviewTypeMeta,
  VoiceReviewerRoleMeta,
} from '@/enums/voice'
import { useTable } from '@/hooks/useTable'
import {
  formatWallClock,
  getRememberedVoiceOperator,
  parseJsonObjectText,
  rememberVoiceOperator,
  resolveVoiceTagMeta,
} from '@/utils/voice'

import ReviewCreateDialog from '../components/ReviewCreateDialog.vue'

defineOptions({ name: 'VoiceReviewView' })

// ── 列表筛选 ────────────────────────────────────────────────────────────
const defaultQuery = { status: '', review_type: '', reviewer_id: '', job_id: '' }

/** 去掉空值再下发 */
function buildReviewParams(params) {
  const merged = { page_no: params.page_no, page_size: params.page_size }
  for (const key of ['status', 'review_type', 'reviewer_id', 'job_id']) {
    const value = String(params[key] ?? '').trim()
    if (value) merged[key] = value
  }
  return merged
}

const { loading, list, total, pagination, query, load, search, reset, handlePageChange, handleSizeChange } =
  useTable((params) => getVoiceReviewList(buildReviewParams(params)), {
    defaultQuery: { ...defaultQuery },
  })

function typeMeta(value) {
  return resolveVoiceTagMeta(VoiceReviewTypeMeta, value)
}

function statusMeta(value) {
  return resolveVoiceTagMeta(VoiceReviewStatusMeta, value)
}

function roleMeta(value) {
  return resolveVoiceTagMeta(VoiceReviewerRoleMeta, value)
}

// ── 详情抽屉 ────────────────────────────────────────────────────────────
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const detailError = ref('')
const rawPanels = ref([])
let detailRequestSeq = 0

const isPending = computed(() => detail.value?.status === VoiceReviewStatus.PENDING)

function formatSummaryValue(value) {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

/** 单条规则四项 / 整单三项 */
const summaryKeys = computed(() => {
  if (detail.value?.rule_id) {
    return [
      { label: '规则 ID', key: 'rule_id' },
      { label: '判定状态', key: 'status' },
      { label: '实际得分', key: 'awarded_score' },
      { label: '通过', key: 'passed' },
    ]
  }
  return [
    { label: '总分', key: 'total_score' },
    { label: '最终等级', key: 'final_grade' },
    { label: '计分状态', key: 'scoring_status' },
  ]
})

function buildSummary(source) {
  return summaryKeys.value.map((item) => ({
    label: item.label,
    value: formatSummaryValue(source && typeof source === 'object' ? source[item.key] : null),
  }))
}

const originalSummary = computed(() => buildSummary(detail.value?.original_value))
const correctedSummary = computed(() => buildSummary(detail.value?.corrected_value))

async function fetchDetail(reviewId) {
  const seq = ++detailRequestSeq
  detailLoading.value = true
  try {
    const data = await getVoiceReviewDetail(reviewId)
    if (seq !== detailRequestSeq) return
    detailError.value = ''
    detail.value = data
  } catch (error) {
    if (seq !== detailRequestSeq) return
    detailError.value = error?.message || '获取复核详情失败'
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
}

function openDetail(row) {
  detailVisible.value = true
  detail.value = null
  detailError.value = ''
  rawPanels.value = []
  fetchDetail(row.review_id)
}

// ── 修改修正值 / 说明 ───────────────────────────────────────────────────
const modifyVisible = ref(false)
const modifyFormRef = ref(null)
const modifySubmitting = ref(false)
const modifyForm = reactive({ corrected_value_text: '', reason: '' })

function validateModifyCorrectedValue(rule, value, callback) {
  const result = parseJsonObjectText(value || '', { fieldLabel: '修正值', required: false })
  if (!result.ok) {
    callback(new Error(result.error))
    return
  }
  callback()
}

const modifyRules = {
  corrected_value_text: [{ validator: validateModifyCorrectedValue, trigger: 'blur' }],
}

function openModify() {
  if (!detail.value) return
  modifyForm.corrected_value_text = detail.value.corrected_value
    ? JSON.stringify(detail.value.corrected_value, null, 2)
    : ''
  modifyForm.reason = detail.value.reason || ''
  modifyVisible.value = true
  nextTick(() => modifyFormRef.value?.clearValidate())
}

async function submitModify() {
  if (!detail.value || !modifyFormRef.value) return
  try {
    await modifyFormRef.value.validate()
  } catch {
    return
  }

  const correctedResult = parseJsonObjectText(modifyForm.corrected_value_text || '', {
    fieldLabel: '修正值',
    required: false,
  })
  if (!correctedResult.ok) {
    ElMessage.warning(correctedResult.error)
    return
  }

  // 只提交修正值与说明：不带 status / 决定人 / 决定时间
  const payload = { reason: modifyForm.reason.trim() }
  if (correctedResult.value) payload.corrected_value = correctedResult.value

  const reviewId = detail.value.review_id
  modifySubmitting.value = true
  try {
    await updateVoiceReview(reviewId, payload)
    ElMessage.success('复核修正值与说明已更新')
    modifyVisible.value = false
    load()
    if (detailVisible.value && detail.value?.review_id === reviewId) {
      fetchDetail(reviewId)
    }
  } catch {
    // 提交失败保留对话框与输入；请求拦截器已按后端原始文案提示
  } finally {
    modifySubmitting.value = false
  }
}

// ── 批准 / 拒绝决定 ─────────────────────────────────────────────────────
const decisionVisible = ref(false)
const decisionFormRef = ref(null)
const decisionTarget = ref(null)
const decisionSubmitting = ref(false)
const decisionForm = reactive({
  status: VoiceReviewStatus.APPROVED,
  decided_by: '',
  reason: '',
})

const isApproveDecision = computed(() => decisionForm.status === VoiceReviewStatus.APPROVED)
const decisionTitle = computed(() => (isApproveDecision.value ? '批准复核' : '拒绝复核'))

const decisionBlocker = computed(() => {
  const name = String(decisionForm.decided_by ?? '').trim()
  if (!name) return '请填写决定人'
  const reviewer = String(decisionTarget.value?.reviewer_id ?? '').trim()
  if (reviewer && name === reviewer) return '复核决定人不能与发起人相同'
  return ''
})

function validateDecidedBy(rule, value, callback) {
  const name = String(value ?? '').trim()
  if (!name) {
    callback(new Error('请填写决定人'))
    return
  }
  const reviewer = String(decisionTarget.value?.reviewer_id ?? '').trim()
  if (reviewer && name === reviewer) {
    callback(new Error('复核决定人不能与发起人相同'))
    return
  }
  callback()
}

const decisionRules = {
  decided_by: [{ validator: validateDecidedBy, trigger: ['blur', 'change'] }],
}

function rememberDecider() {
  rememberVoiceOperator(decisionForm.decided_by)
}

function openDecision(target, initialStatus = VoiceReviewStatus.APPROVED) {
  decisionTarget.value = target
  Object.assign(decisionForm, {
    status: initialStatus,
    decided_by: getRememberedVoiceOperator(),
    reason: target?.reason || '',
  })
  decisionVisible.value = true
  nextTick(() => decisionFormRef.value?.clearValidate())
}

async function submitDecision() {
  if (!decisionTarget.value || !decisionFormRef.value) return
  try {
    await decisionFormRef.value.validate()
  } catch {
    return
  }
  const blocker = decisionBlocker.value
  if (blocker) {
    ElMessage.warning(blocker)
    return
  }

  const isApprove = isApproveDecision.value
  const target = decisionTarget.value
  try {
    await ElMessageBox.confirm(
      `确认${isApprove ? '批准' : '拒绝'}复核记录 ${target.review_id || ''}？提交后记录进入终态且不可再修改。`,
      isApprove ? '确认批准' : '确认拒绝',
      {
        type: 'warning',
        confirmButtonText: isApprove ? '确认批准' : '确认拒绝',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }

  // decided_time 不传，由服务端生成
  const payload = {
    status: decisionForm.status,
    decided_by: decisionForm.decided_by.trim(),
    reason: decisionForm.reason.trim(),
  }

  decisionSubmitting.value = true
  try {
    await updateVoiceReview(target.review_id, payload)
    rememberVoiceOperator(payload.decided_by)
    ElMessage.success(isApprove ? '复核已批准' : '复核已拒绝')
    decisionVisible.value = false
    load()
    if (detailVisible.value && detail.value?.review_id === target.review_id) {
      fetchDetail(target.review_id)
    }
  } catch {
    // 提交失败保留对话框与输入；请求拦截器已按后端原始文案提示
  } finally {
    decisionSubmitting.value = false
  }
}

// ── 发起复核（共用对话框） ──────────────────────────────────────────────
const createVisible = ref(false)

function openCreate() {
  createVisible.value = true
}

function handleReviewCreated() {
  load()
}
</script>

<style scoped lang="scss">
.voice-toolbar {
  padding: 20px 26px 4px;
}

.voice-pagination {
  @include flex($justify: flex-end);
  padding: 12px 26px 20px;
}

.review-detail {
  min-height: 200px;

  &__text {
    line-height: 1.7;
    white-space: pre-wrap;
    word-break: break-word;
  }

  &__actions {
    @include flex($align: center, $gap: 10px);
    flex-wrap: wrap;
    margin-top: 14px;
  }

  &__hint {
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__readonly {
    margin: 14px 0 0;
    font-size: 12px;
    color: var(--app-text-secondary);
  }
}

.review-section-title {
  margin: 18px 0 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text-primary);
}

.review-compare {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;

  &__col {
    @include flex($direction: column, $align: stretch, $gap: 10px);
    min-width: 0;
  }

  &__head {
    @include flex($justify: space-between, $align: baseline, $gap: 8px);
    font-size: 13px;
    font-weight: 600;
    color: var(--app-text-primary);
  }
}

.review-summary {
  flex-shrink: 0;
}

.review-raw {
  margin-top: 14px;
}

.review-form__hint {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--app-text-secondary);
}

.review-form__error {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-color-danger);
}

.review-json-input {
  :deep(textarea) {
    font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
    font-size: 12px;
  }
}

.review-decision__alert {
  margin-bottom: 14px;
}
</style>

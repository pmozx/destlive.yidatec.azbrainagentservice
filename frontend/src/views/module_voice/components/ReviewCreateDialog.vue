<template>
  <el-dialog v-model="visible" title="发起复核" width="760px" destroy-on-close>
    <div v-if="contextSummary" class="review-create__context">
      <div class="review-create__context-title">
        {{ contextSummary.title || '当前判定上下文（只读预览）' }}
      </div>
      <el-descriptions v-if="contextFields.length" :column="2" border size="small">
        <el-descriptions-item v-for="field in contextFields" :key="field.label" :label="field.label">
          {{ field.value }}
        </el-descriptions-item>
      </el-descriptions>
      <el-collapse v-if="hasContextRaw" v-model="contextRawPanels" class="review-create__raw">
        <el-collapse-item title="上下文原始数据（只读）" name="context-raw">
          <JsonViewer
            :data="contextSummary.raw"
            title="判定上下文原始数据"
            placeholder="无上下文数据"
            max-height="240px"
          />
        </el-collapse-item>
      </el-collapse>
      <p class="review-create__hint">
        仅作发起前核对；原始 AI 判断由服务端在提交时从判定结果快照为 original_value，无需也不能在此填写。
      </p>
    </div>

    <el-form ref="formRef" :model="form" :rules="formRules" label-width="120px" size="small">
      <el-form-item label="复核 ID" prop="review_id">
        <el-input v-model="form.review_id" maxlength="64" show-word-limit placeholder="自动生成，可修改" />
      </el-form-item>
      <el-form-item label="任务 ID" prop="job_id">
        <el-input v-model="form.job_id" maxlength="128" clearable placeholder="关联 qc_job.job_id" />
      </el-form-item>
      <el-form-item label="判定结果 ID" prop="result_id">
        <el-input v-model="form.result_id" maxlength="128" clearable placeholder="关联 qc_result.result_id" />
      </el-form-item>
      <el-form-item label="规则 ID">
        <el-input
          v-model="form.rule_id"
          maxlength="128"
          clearable
          placeholder="留空 = 整单申诉"
        />
        <p class="review-create__hint">留空表示整单申诉；填写则针对该规则判定行</p>
      </el-form-item>
      <el-form-item label="复核类型" prop="review_type">
        <el-select
          v-model="form.review_type"
          placeholder="请选择复核类型"
          style="width: 100%"
          @change="handleReviewTypeChange"
        >
          <el-option
            v-for="item in VoiceReviewCreateTypeOptions"
            :key="item"
            :label="typeMeta(item).label"
            :value="item"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="发起人" prop="reviewer_id">
        <el-input
          v-model="form.reviewer_id"
          maxlength="64"
          clearable
          placeholder="输入发起人姓名或账号"
          @blur="rememberReviewer"
          @change="rememberReviewer"
        />
      </el-form-item>
      <el-form-item label="发起人角色">
        <el-select v-model="form.reviewer_role" placeholder="可选" clearable style="width: 100%">
          <el-option
            v-for="(item, key) in VoiceReviewerRoleMeta"
            :key="key"
            :label="item.label"
            :value="key"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="修正值" prop="corrected_value_text">
        <el-input
          v-model="form.corrected_value_text"
          type="textarea"
          :rows="4"
          class="review-json-input"
          :placeholder="correctedPlaceholder"
        />
        <p class="review-create__hint">
          {{
            form.review_type === VoiceReviewType.CORRECTION
              ? '修正类型必填，必须是 JSON 对象（数组与标量会被拒绝）'
              : '申诉类型可选；填写时必须是 JSON 对象'
          }}
        </p>
      </el-form-item>
      <el-form-item label="复核说明">
        <el-input
          v-model="form.reason"
          type="textarea"
          :rows="3"
          placeholder="可选：申诉 / 修正原因"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button size="small" @click="visible = false">取消</el-button>
      <el-button size="small" type="primary" :loading="submitting" @click="submitForm">提交复核</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { createVoiceReview } from '@/api/module_voice/review'
import JsonViewer from '@/components/common/JsonViewer.vue'
import {
  VoiceReviewCreateTypeOptions,
  VoiceReviewType,
  VoiceReviewTypeMeta,
  VoiceReviewerRoleMeta,
} from '@/enums/voice'
import {
  generateReviewId,
  getRememberedVoiceOperator,
  parseJsonObjectText,
  rememberVoiceOperator,
  resolveVoiceTagMeta,
} from '@/utils/voice'

defineOptions({ name: 'VoiceReviewCreateDialog' })

const props = defineProps({
  prefillJobId: { type: String, default: '' },
  prefillResultId: { type: String, default: '' },
  prefillRuleId: { type: String, default: '' },
  prefillReviewType: { type: String, default: '' },
  /** 只读上下文摘要：{ title?, fields?: [{ label, value }], raw?: object } */
  contextSummary: { type: Object, default: null },
})

const emit = defineEmits(['created'])

const visible = defineModel({ type: Boolean, default: false })

const formRef = ref(null)
const submitting = ref(false)
const contextRawPanels = ref([])

function emptyForm() {
  return {
    review_id: generateReviewId(),
    job_id: '',
    result_id: '',
    rule_id: '',
    review_type: '',
    reviewer_id: getRememberedVoiceOperator(),
    reviewer_role: '',
    corrected_value_text: '',
    reason: '',
  }
}

const form = reactive(emptyForm())

const contextFields = computed(() => {
  const fields = props.contextSummary?.fields
  if (!Array.isArray(fields)) return []
  return fields.map((field) => {
    const value = field?.value
    const text = value === null || value === undefined || value === '' ? '—' : String(value)
    return { label: field?.label || '—', value: text }
  })
})

const hasContextRaw = computed(() => {
  const raw = props.contextSummary?.raw
  if (raw === null || raw === undefined) return false
  if (typeof raw === 'object') return Object.keys(raw).length > 0
  return Boolean(raw)
})

const correctedPlaceholder = computed(() =>
  form.review_type === VoiceReviewType.CORRECTION
    ? 'JSON 对象，例如 {"awarded_score": 0, "passed": false}'
    : '可选；JSON 对象，留空则不提交修正值',
)

function typeMeta(value) {
  return resolveVoiceTagMeta(VoiceReviewTypeMeta, value)
}

function requiredTextValidator(message) {
  return (rule, value, callback) => {
    if (!String(value ?? '').trim()) {
      callback(new Error(message))
      return
    }
    callback()
  }
}

function validateCorrectedValue(rule, value, callback) {
  const required = form.review_type === VoiceReviewType.CORRECTION
  const result = parseJsonObjectText(value || '', { fieldLabel: '修正值', required })
  if (!result.ok) {
    callback(new Error(result.error))
    return
  }
  callback()
}

const formRules = {
  review_id: [{ validator: requiredTextValidator('请填写复核 ID'), trigger: 'blur' }],
  job_id: [{ validator: requiredTextValidator('请填写任务 ID'), trigger: 'blur' }],
  result_id: [{ validator: requiredTextValidator('请填写判定结果 ID'), trigger: 'blur' }],
  review_type: [{ required: true, message: '请选择复核类型', trigger: 'change' }],
  reviewer_id: [{ validator: requiredTextValidator('请填写发起人'), trigger: 'blur' }],
  corrected_value_text: [{ validator: validateCorrectedValue, trigger: 'blur' }],
}

function handleReviewTypeChange() {
  formRef.value?.clearValidate('corrected_value_text')
}

function rememberReviewer() {
  rememberVoiceOperator(form.reviewer_id)
}

watch(visible, (open) => {
  if (!open) return
  Object.assign(form, emptyForm(), {
    job_id: props.prefillJobId || '',
    result_id: props.prefillResultId || '',
    rule_id: props.prefillRuleId || '',
    review_type: props.prefillReviewType || '',
  })
  contextRawPanels.value = []
  nextTick(() => formRef.value?.clearValidate())
})

/** 只提交发起所需字段；original_value 由服务端快照，绝不出现在提交体 */
function buildCreatePayload(correctedValue) {
  const payload = {
    review_id: form.review_id.trim(),
    job_id: form.job_id.trim(),
    result_id: form.result_id.trim(),
    review_type: form.review_type,
    reviewer_id: form.reviewer_id.trim(),
  }
  const ruleId = form.rule_id.trim()
  if (ruleId) payload.rule_id = ruleId
  if (form.reviewer_role) payload.reviewer_role = form.reviewer_role
  if (correctedValue) payload.corrected_value = correctedValue
  const reason = form.reason.trim()
  if (reason) payload.reason = reason
  return payload
}

async function submitForm() {
  if (!formRef.value) return
  try {
    await formRef.value.validate()
  } catch {
    return
  }

  const correctedResult = parseJsonObjectText(form.corrected_value_text || '', {
    fieldLabel: '修正值',
    required: form.review_type === VoiceReviewType.CORRECTION,
  })
  if (!correctedResult.ok) {
    ElMessage.warning(correctedResult.error)
    return
  }

  const payload = buildCreatePayload(correctedResult.value)
  submitting.value = true
  try {
    const created = await createVoiceReview(payload)
    rememberVoiceOperator(form.reviewer_id)
    ElMessage.success('发起复核成功')
    visible.value = false
    emit('created', created)
  } catch {
    // 提交失败保留对话框与已填内容；请求拦截器已按后端原始文案提示
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped lang="scss">
.review-create {
  &__context {
    margin-bottom: 16px;
    padding: 12px 14px;
    border: 1px solid var(--app-border-color);
    border-radius: 10px;
    background: var(--app-bg);
  }

  &__context-title {
    margin-bottom: 8px;
    font-size: 13px;
    font-weight: 600;
    color: var(--app-text-primary);
  }

  &__raw {
    margin-top: 10px;
  }

  &__hint {
    margin: 4px 0 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--app-text-secondary);
  }
}

.review-json-input {
  :deep(textarea) {
    font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
    font-size: 12px;
  }
}
</style>

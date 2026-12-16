<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">管理发现</h2>
        <p class="page-header__desc">
          浏览、登记与跟踪跨通话的管理发现：按作用范围、类型、严重度与处理状态筛选，查看证据引用并推进状态；
          审计记录不提供删除入口
        </p>
      </div>
      <div class="page-header__actions">
        <el-button type="primary" size="small" @click="openCreate">
          <el-icon><Plus /></el-icon>
          <span>新建发现</span>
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
          <el-form-item label="作用范围">
            <el-select v-model="query.scope" placeholder="全部" clearable style="width: 120px">
              <el-option
                v-for="(item, key) in VoiceFindingScopeMeta"
                :key="key"
                :label="item.label"
                :value="key"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="类型">
            <el-input
              v-model="query.type"
              placeholder="精确匹配"
              clearable
              style="width: 150px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item label="严重度">
            <el-select v-model="query.severity" placeholder="全部" clearable style="width: 100px">
              <el-option
                v-for="(item, key) in VoiceFindingSeverityMeta"
                :key="key"
                :label="item.label"
                :value="key"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="处理状态">
            <el-select v-model="query.status" placeholder="全部" clearable style="width: 110px">
              <el-option
                v-for="(item, key) in VoiceFindingStatusMeta"
                :key="key"
                :label="item.label"
                :value="key"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="标题">
            <el-input
              v-model="query.title"
              placeholder="模糊匹配"
              clearable
              style="width: 180px"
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
        <el-table-column label="发现 ID" min-width="210" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.finding_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="标题" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.title || '—' }}</template>
        </el-table-column>
        <el-table-column label="类型" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.type || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column align="center" label="范围" width="86">
          <template #default="{ row }">
            <el-tag :type="scopeMeta(row.scope).type" size="small" effect="light">
              {{ scopeMeta(row.scope).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="严重度" width="86">
          <template #default="{ row }">
            <el-tag :type="severityMeta(row.severity).type" size="small" effect="light">
              {{ severityMeta(row.severity).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="状态" width="96">
          <template #default="{ row }">
            <el-tag
              :type="statusMeta(row.status).type"
              :effect="statusMeta(row.status).effect || 'light'"
              size="small"
            >
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="责任人" width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.owner || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="完成时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.resolved_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="创建时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.created_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="操作" width="112" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无管理发现" :image-size="80" />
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

    <el-drawer v-model="detailVisible" title="管理发现详情" size="900px" destroy-on-close>
      <div v-loading="detailLoading" class="voice-detail">
        <template v-if="detail">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="发现 ID">
              <span class="text-mono">{{ detail.finding_id || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="处理状态">
              <el-tag
                :type="statusMeta(detail.status).type"
                :effect="statusMeta(detail.status).effect || 'light'"
                size="small"
              >
                {{ statusMeta(detail.status).label }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="标题" :span="2">{{ detail.title || '—' }}</el-descriptions-item>
            <el-descriptions-item label="作用范围">
              <el-tag :type="scopeMeta(detail.scope).type" size="small" effect="light">
                {{ scopeMeta(detail.scope).label }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="严重度">
              <el-tag :type="severityMeta(detail.severity).type" size="small" effect="light">
                {{ severityMeta(detail.severity).label }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="类型">
              <span class="text-mono">{{ detail.type || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="责任人">{{ detail.owner || '—' }}</el-descriptions-item>
            <el-descriptions-item label="描述" :span="2">
              <div class="voice-detail__text">{{ detail.description || '—' }}</div>
            </el-descriptions-item>
            <el-descriptions-item label="建议动作" :span="2">
              <div class="voice-detail__text">{{ detail.suggestion || '—' }}</div>
            </el-descriptions-item>
            <el-descriptions-item label="创建时间">
              {{ formatWallClock(detail.created_time) }}
            </el-descriptions-item>
            <el-descriptions-item label="更新时间">
              {{ formatWallClock(detail.updated_time) }}
            </el-descriptions-item>
            <el-descriptions-item label="完成时间" :span="2">
              {{ formatWallClock(detail.resolved_time) }}
            </el-descriptions-item>
          </el-descriptions>

          <div class="voice-detail-block">
            <div class="voice-section-title">范围具体化 scope_ref</div>
            <JsonViewer
              :data="detail.scope_ref"
              title="scope_ref"
              placeholder="未填写范围具体化"
              max-height="240px"
            />
          </div>

          <div class="voice-detail-block">
            <div class="voice-section-title">证据引用 evidence</div>
            <JsonViewer
              :data="detail.evidence"
              title="evidence"
              placeholder="未填写证据引用"
              max-height="280px"
            />
          </div>

          <div class="voice-detail-block">
            <div class="voice-section-title">原始记录（JSON）</div>
            <JsonViewer :data="detail" title="管理发现原始记录" max-height="360px" />
          </div>
        </template>

        <template v-else-if="!detailLoading">
          <el-alert v-if="detailError" type="error" :closable="false" show-icon :title="detailError" />
          <el-empty :description="detailError ? '发现详情加载失败' : '未获取到发现详情'" :image-size="90" />
        </template>
      </div>
    </el-drawer>

    <el-dialog v-model="formVisible" :title="dialogTitle" width="720px" destroy-on-close>
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="110px" size="small" @submit.prevent>
        <el-form-item label="发现 ID" prop="finding_id">
          <el-input
            v-model="form.finding_id"
            maxlength="64"
            :disabled="isEdit"
            placeholder="自动生成，可修改"
          />
        </el-form-item>
        <el-form-item label="作用范围" prop="scope">
          <el-select v-model="form.scope" :disabled="isEdit" placeholder="选择作用范围" style="width: 100%">
            <el-option
              v-for="(item, key) in VoiceFindingScopeMeta"
              :key="key"
              :label="item.label"
              :value="key"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="类型" prop="type">
          <el-select
            v-model="form.type"
            :disabled="isEdit"
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="选择预置类型或输入自定义类型"
            style="width: 100%"
          >
            <el-option v-for="item in typeOptions" :key="item" :label="item" :value="item" />
          </el-select>
          <p class="voice-form__hint">预置建议值仅作提示，可直接输入自定义类型</p>
        </el-form-item>
        <el-form-item label="严重度" prop="severity">
          <el-select v-model="form.severity" placeholder="选择严重度" style="width: 100%">
            <el-option
              v-for="(item, key) in VoiceFindingSeverityMeta"
              :key="key"
              :label="item.label"
              :value="key"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="标题" prop="title">
          <el-input v-model="form.title" maxlength="256" show-word-limit placeholder="一句话摘要" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            placeholder="可选：详细说明发现的现象与影响"
          />
        </el-form-item>
        <el-form-item label="建议动作">
          <el-input
            v-model="form.suggestion"
            type="textarea"
            :rows="2"
            placeholder="可选：建议的处理动作"
          />
        </el-form-item>
        <el-form-item label="责任人">
          <el-input v-model="form.owner" maxlength="64" clearable placeholder="可选" />
        </el-form-item>
        <el-form-item v-if="isEdit" label="处理状态" prop="status">
          <el-select v-model="form.status" style="width: 100%">
            <el-option
              v-for="(item, key) in VoiceFindingStatusMeta"
              :key="key"
              :label="item.label"
              :value="key"
            />
          </el-select>
          <p class="voice-form__hint">
            切到「已解决 / 不处理」由服务端补完成时间；重新打开会清空完成时间
          </p>
        </el-form-item>
        <el-form-item label="范围具体化" prop="scope_ref_text">
          <el-input
            v-model="form.scope_ref_text"
            type="textarea"
            :rows="3"
            class="voice-json-input"
            :disabled="isEdit"
            placeholder='JSON 对象，例如 {"team_id": 5}'
          />
          <p class="voice-form__hint">
            {{ isEdit ? '编辑时范围具体化不可修改' : '可选，留空或 {} 表示无额外范围限定；必须是 JSON 对象' }}
          </p>
        </el-form-item>
        <el-form-item label="证据引用">
          <div class="voice-evidence-form">
            <div v-for="group in EVIDENCE_GROUPS" :key="group.key" class="voice-evidence-form__row">
              <span class="voice-evidence-form__label">{{ group.label }}</span>
              <el-select
                v-model="form[group.key]"
                multiple
                filterable
                allow-create
                default-first-option
                clearable
                :reserve-keyword="false"
                :placeholder="group.placeholder"
                style="flex: 1; min-width: 0"
                @change="evidenceError = ''"
              >
                <el-option v-for="item in form[group.key]" :key="item" :label="item" :value="item" />
              </el-select>
            </div>
            <p v-if="evidenceError" class="voice-form__error">{{ evidenceError }}</p>
            <p class="voice-form__hint">
              可选；四组均为 ID 字符串数组，填写 rule_ids 须同时填写 report_ids / job_ids / result_ids
              至少一组，且规则 ID 须命中被引用判定结果的规则行
            </p>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="formVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="submitting" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createVoiceFinding,
  getVoiceFindingDetail,
  getVoiceFindingList,
  updateVoiceFinding,
} from '@/api/module_voice/finding'
import JsonViewer from '@/components/common/JsonViewer.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import {
  VoiceFindingScopeMeta,
  VoiceFindingSeverityMeta,
  VoiceFindingStatus,
  VoiceFindingStatusMeta,
  VoiceFindingTypePresets,
} from '@/enums/voice'
import { useTable } from '@/hooks/useTable'
import { formatWallClock, generateFindingId, parseJsonObjectText, resolveVoiceTagMeta } from '@/utils/voice'

defineOptions({ name: 'VoiceFindingView' })

// ── 列表筛选 ────────────────────────────────────────────────────────────
const defaultQuery = { scope: '', type: '', severity: '', status: '', title: '' }

/** 去掉空值再下发：空串会被后端当成精确/模糊条件 */
function buildFindingParams(params) {
  const merged = { page_no: params.page_no, page_size: params.page_size }
  for (const key of ['scope', 'type', 'severity', 'status', 'title']) {
    const value = String(params[key] ?? '').trim()
    if (value) merged[key] = value
  }
  return merged
}

const { loading, list, total, pagination, query, load, search, reset, handlePageChange, handleSizeChange } =
  useTable((params) => getVoiceFindingList(buildFindingParams(params)), {
    defaultQuery: { ...defaultQuery },
  })

function scopeMeta(value) {
  return resolveVoiceTagMeta(VoiceFindingScopeMeta, value)
}

function severityMeta(value) {
  return resolveVoiceTagMeta(VoiceFindingSeverityMeta, value)
}

function statusMeta(value) {
  return resolveVoiceTagMeta(VoiceFindingStatusMeta, value)
}

// ── 详情抽屉 ────────────────────────────────────────────────────────────
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const detailError = ref('')
let detailRequestSeq = 0

async function fetchDetail(findingId) {
  const seq = ++detailRequestSeq
  detailLoading.value = true
  try {
    const data = await getVoiceFindingDetail(findingId)
    if (seq !== detailRequestSeq) return
    detailError.value = ''
    detail.value = data
  } catch (error) {
    if (seq !== detailRequestSeq) return
    detailError.value = error?.message || '获取发现详情失败'
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
}

function openDetail(row) {
  detailVisible.value = true
  detail.value = null
  detailError.value = ''
  fetchDetail(row.finding_id)
}

// ── 新建 / 编辑对话框 ───────────────────────────────────────────────────
const EVIDENCE_GROUPS = [
  { key: 'report_ids', label: '单通报告 report_ids', placeholder: '输入报告 ID，回车添加' },
  { key: 'job_ids', label: '质检任务 job_ids', placeholder: '输入任务 ID，回车添加' },
  { key: 'result_ids', label: '判定结果 result_ids', placeholder: '输入判定结果 ID，回车添加' },
  { key: 'rule_ids', label: '规则判定 rule_ids', placeholder: '输入规则 ID，回车添加' },
]

function emptyForm() {
  return {
    finding_id: generateFindingId(),
    scope: '',
    type: '',
    severity: '',
    title: '',
    description: '',
    suggestion: '',
    owner: '',
    status: VoiceFindingStatus.OPEN,
    scope_ref_text: '{}',
    report_ids: [],
    job_ids: [],
    result_ids: [],
    rule_ids: [],
  }
}

const formVisible = ref(false)
const formRef = ref(null)
const form = reactive(emptyForm())
const dialogMode = ref('create')
const editingFindingId = ref('')
const editingOriginalStatus = ref('')
const editingHadEvidence = ref(false)
const submitting = ref(false)
const evidenceError = ref('')

const isEdit = computed(() => dialogMode.value === 'edit')
const dialogTitle = computed(() => (isEdit.value ? '编辑管理发现' : '新建管理发现'))
const typeOptions = computed(() => {
  const options = [...VoiceFindingTypePresets]
  const current = String(form.type || '').trim()
  if (current && !options.includes(current)) options.push(current)
  return options
})

function requiredTextValidator(message) {
  return (rule, value, callback) => {
    if (!String(value ?? '').trim()) {
      callback(new Error(message))
      return
    }
    callback()
  }
}

function validateScopeRefText(rule, value, callback) {
  const result = parseJsonObjectText(value || '', { fieldLabel: '范围具体化', required: false })
  if (!result.ok) {
    callback(new Error(result.error))
    return
  }
  callback()
}

const formRules = {
  finding_id: [{ validator: requiredTextValidator('请填写发现 ID'), trigger: 'blur' }],
  scope: [{ required: true, message: '请选择作用范围', trigger: 'change' }],
  type: [{ validator: requiredTextValidator('请填写或选择发现类型'), trigger: 'change' }],
  severity: [{ required: true, message: '请选择严重度', trigger: 'change' }],
  title: [{ validator: requiredTextValidator('请填写标题'), trigger: 'blur' }],
  scope_ref_text: [{ validator: validateScopeRefText, trigger: 'blur' }],
}

function resetFormState(values = {}) {
  Object.assign(form, emptyForm(), values)
  evidenceError.value = ''
}

function openCreate() {
  dialogMode.value = 'create'
  editingFindingId.value = ''
  editingOriginalStatus.value = ''
  editingHadEvidence.value = false
  resetFormState()
  formVisible.value = true
  nextTick(() => formRef.value?.clearValidate())
}

/** 把记录里的证据引用拆回四组字符串数组 */
function evidenceToGroupValues(evidence) {
  const result = { report_ids: [], job_ids: [], result_ids: [], rule_ids: [] }
  if (!evidence || typeof evidence !== 'object') return result
  EVIDENCE_GROUPS.forEach((group) => {
    const rawValue = evidence[group.key]
    if (!Array.isArray(rawValue)) return
    result[group.key] = rawValue
      .filter((item) => item !== null && item !== undefined)
      .map((item) => String(item))
  })
  return result
}

function openEdit(row) {
  dialogMode.value = 'edit'
  editingFindingId.value = row.finding_id || ''
  editingOriginalStatus.value = row.status || ''
  editingHadEvidence.value = Boolean(row.evidence && Object.keys(row.evidence).length)
  resetFormState({
    finding_id: row.finding_id || '',
    scope: row.scope || '',
    type: row.type || '',
    severity: row.severity || '',
    title: row.title || '',
    description: row.description || '',
    suggestion: row.suggestion || '',
    owner: row.owner || '',
    status: row.status || VoiceFindingStatus.OPEN,
    scope_ref_text: JSON.stringify(row.scope_ref || {}, null, 2),
    ...evidenceToGroupValues(row.evidence),
  })
  formVisible.value = true
  nextTick(() => formRef.value?.clearValidate())
}

/** 收集四组证据引用并做结构校验 */
function collectEvidence() {
  const evidence = {}
  for (const group of EVIDENCE_GROUPS) {
    const rawValue = form[group.key]
    if (rawValue === null || rawValue === undefined) continue
    if (!Array.isArray(rawValue)) {
      return { ok: false, error: `证据引用 ${group.key} 必须是字符串数组` }
    }
    const cleaned = []
    for (const item of rawValue) {
      if (typeof item !== 'string' || !item.trim()) {
        return { ok: false, error: `证据引用 ${group.key} 包含空值或非字符串项` }
      }
      cleaned.push(item.trim())
    }
    if (cleaned.length) evidence[group.key] = [...new Set(cleaned)]
  }
  if (evidence.rule_ids && !(evidence.report_ids || evidence.job_ids || evidence.result_ids)) {
    return {
      ok: false,
      error: '证据引用 rule_ids 需同时填写 report_ids / job_ids / result_ids 中至少一组',
    }
  }
  return { ok: true, value: evidence }
}

async function submitForm() {
  if (!formRef.value) return
  evidenceError.value = ''
  try {
    await formRef.value.validate()
  } catch {
    return
  }

  const scopeRefResult = parseJsonObjectText(form.scope_ref_text || '', {
    fieldLabel: '范围具体化',
    required: false,
  })
  if (!scopeRefResult.ok) {
    ElMessage.warning(scopeRefResult.error)
    return
  }

  const evidenceResult = collectEvidence()
  if (!evidenceResult.ok) {
    evidenceError.value = evidenceResult.error
    return
  }

  const isEditing = isEdit.value
  if (isEditing) {
    const targetStatus = form.status
    const isTerminal =
      targetStatus === VoiceFindingStatus.RESOLVED || targetStatus === VoiceFindingStatus.WONTFIX
    if (isTerminal && targetStatus !== editingOriginalStatus.value) {
      try {
        await ElMessageBox.confirm(
          `确认将状态切换为「${statusMeta(targetStatus).label}」？服务端会自动记录完成时间。`,
          '确认状态流转',
          { type: 'warning', confirmButtonText: '确认切换', cancelButtonText: '取消' },
        )
      } catch {
        return
      }
    }
  }

  const title = form.title.trim()
  const description = form.description.trim()
  const suggestion = form.suggestion.trim()
  const owner = form.owner.trim()
  const evidence = evidenceResult.value

  const payload = isEditing
    ? buildUpdatePayload({
        title,
        description,
        suggestion,
        owner,
        evidence,
      })
    : buildCreatePayload({
        title,
        description,
        suggestion,
        owner,
        evidence,
        scopeRef: scopeRefResult.value || {},
      })

  submitting.value = true
  try {
    if (isEditing) {
      await updateVoiceFinding(editingFindingId.value, payload)
      ElMessage.success('管理发现已更新')
    } else {
      await createVoiceFinding(payload)
      ElMessage.success('登记管理发现成功')
    }
    formVisible.value = false
    load()
    if (isEditing && detailVisible.value && detail.value?.finding_id === editingFindingId.value) {
      fetchDetail(editingFindingId.value)
    }
  } catch {
    // 提交失败保留对话框与已填内容；请求拦截器已按后端原始文案提示
  } finally {
    submitting.value = false
  }
}

function buildCreatePayload({ title, description, suggestion, owner, evidence, scopeRef }) {
  const payload = {
    finding_id: form.finding_id.trim(),
    scope: form.scope,
    scope_ref: scopeRef,
    type: form.type.trim(),
    severity: form.severity,
    title,
    description: description || null,
    suggestion: suggestion || null,
    owner: owner || null,
  }
  if (Object.keys(evidence).length) payload.evidence = evidence
  return payload
}

function buildUpdatePayload({ title, description, suggestion, owner, evidence }) {
  const payload = {
    severity: form.severity,
    title,
    description,
    suggestion,
    owner,
    status: form.status,
  }
  // 证据四组都为空：原记录本来没有证据就不传，原本有则传空对象清空
  if (Object.keys(evidence).length) payload.evidence = evidence
  else if (editingHadEvidence.value) payload.evidence = {}
  return payload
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

.voice-detail {
  min-height: 200px;

  &__text {
    line-height: 1.7;
    white-space: pre-wrap;
    word-break: break-word;
  }
}

.voice-detail-block {
  margin-top: 16px;
}

.voice-section-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text-primary);
}

.voice-form__hint {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--app-text-secondary);
}

.voice-form__error {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-color-danger);
}

.voice-json-input {
  :deep(textarea) {
    font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
    font-size: 12px;
  }
}

.voice-evidence-form {
  @include flex($direction: column, $align: stretch, $gap: 8px);
  width: 100%;

  &__row {
    @include flex($align: center, $gap: 10px);
  }

  &__label {
    flex-shrink: 0;
    width: 140px;
    font-size: 12px;
    color: var(--app-text-regular);
    text-align: right;
  }
}
</style>

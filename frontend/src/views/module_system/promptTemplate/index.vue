<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">提示词模板</h2>
        <p class="page-header__desc">
          对接后端 /api/v1/system/prompt-templates 接口：模板按「名字 + 版本」追加，正文一旦落库不再原地修改；
          新建即草稿，发布后同名旧版本自动下线，被智能体钉住或断掉跟随者退路的版本会被拒绝下线
        </p>
      </div>
      <div class="page-header__actions">
        <el-button size="small" type="primary" @click="openCreate()">
          <el-icon><Plus /></el-icon>
          <span>新建版本</span>
        </el-button>
      </div>
    </div>

    <AgentRuntimePanel ref="runtimeRef" />

    <SectionCard flush>
      <div class="tpl-toolbar">
        <el-form :inline="true" :model="query" size="small" @submit.prevent>
          <el-form-item label="模板名">
            <el-input v-model="query.name" placeholder="模糊匹配" clearable style="width: 170px" @keyup.enter="search" />
          </el-form-item>
          <el-form-item label="模块">
            <el-select v-model="query.module" placeholder="全部" clearable style="width: 120px">
              <el-option v-for="item in MODULE_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="query.status" placeholder="全部" clearable style="width: 120px">
              <el-option v-for="item in STATUS_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="loading" @click="search">查询</el-button>
            <el-button @click="reset">重置</el-button>
          </el-form-item>
        </el-form>
      </div>

      <el-table v-loading="loading" :data="list" size="small" style="width: 100%">
        <el-table-column label="模板名" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="tpl-name">{{ row.name }}</span>
            <el-tag class="tpl-module" size="small" effect="plain" type="info">{{ moduleLabel(row.module) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="80">
          <template #default="{ row }">
            <span class="tpl-version">v{{ row.version }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="96">
          <template #default="{ row }">
            <el-tag :type="STATUS_TAGS[row.status] || 'info'" size="small" effect="light">
              {{ statusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="变量" width="86">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" type="info">{{ variableCount(row) }} 个</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="变更说明" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.remark">{{ row.remark }}</span>
            <span v-else class="tpl-muted">未填写</span>
          </template>
        </el-table-column>
        <el-table-column prop="updated_time" label="更新时间" width="160" />
        <el-table-column label="操作" width="290" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">查看</el-button>
            <el-button link type="primary" size="small" @click="runPreview(row.template, row.variables)">预览</el-button>
            <el-button link type="primary" size="small" @click="openReferences(row)">引用</el-button>
            <el-button
              link
              type="success"
              size="small"
              :disabled="row.status !== 'draft'"
              @click="publishRow(row)"
            >
              发布
            </el-button>
            <el-button
              link
              type="danger"
              size="small"
              :disabled="row.status !== 'active'"
              @click="retireRow(row)"
            >
              下线
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="还没有模板版本：点右上角「新建版本」，正文里用双花括号写占位符" :image-size="80" />
        </template>
      </el-table>

      <div class="tpl-pagination">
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

    <!-- 查看版本：正文、变量、引用者与渲染结果 -->
    <el-drawer v-model="detailVisible" :title="detailTitle" size="640px" destroy-on-close>
      <div v-if="detail" class="tpl-detail">
        <div class="tpl-detail__meta">
          <el-tag :type="STATUS_TAGS[detail.status] || 'info'" size="small" effect="light">
            {{ statusLabel(detail.status) }}
          </el-tag>
          <span class="tpl-muted">{{ moduleLabel(detail.module) }} · 更新于 {{ detail.updated_time || '-' }}</span>
        </div>
        <div class="tpl-detail__block">
          <p class="tpl-detail__label">模板正文</p>
          <pre class="tpl-code">{{ detail.template }}</pre>
        </div>
        <div class="tpl-detail__block">
          <p class="tpl-detail__label">变量默认值</p>
          <el-table :data="variableList" size="small" empty-text="未声明变量">
            <el-table-column prop="key" label="变量" min-width="120" />
            <el-table-column label="默认值" min-width="160">
              <template #default="{ row }">{{ row.value }}</template>
            </el-table-column>
          </el-table>
        </div>
        <div class="tpl-detail__block">
          <p class="tpl-detail__label">
            渲染结果
            <el-button link type="primary" size="small" @click="openPreview(detail)">按默认值预览</el-button>
          </p>
          <pre class="tpl-code tpl-code--result">{{ detailRendered || '（点「按默认值预览」查看渲染正文）' }}</pre>
        </div>
        <div class="tpl-detail__block">
          <p class="tpl-detail__label">引用该模板名的智能体</p>
          <div v-loading="refsLoading">
            <el-table :data="detailRefs" size="small" empty-text="暂无智能体引用">
              <el-table-column prop="agent_key" label="调用键" min-width="140" />
              <el-table-column prop="agent_name" label="名称" min-width="120" />
              <el-table-column label="版本" width="100">
                <template #default="{ row }">{{ row.prompt_template_version ? `钉 v${row.prompt_template_version}` : '跟随发布版' }}</template>
              </el-table-column>
              <el-table-column label="状态" width="80">
                <template #default="{ row }">
                  <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="light">
                    {{ row.enabled ? '启用' : '停用' }}
                  </el-tag>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>
        <div v-if="detail.remark" class="tpl-detail__block">
          <p class="tpl-detail__label">变更说明</p>
          <p class="tpl-detail__text">{{ detail.remark }}</p>
        </div>
      </div>
      <template #footer>
        <el-button size="small" @click="openCreate(detail)">基于此版本新建</el-button>
        <el-button
          v-if="detail?.status !== 'active'"
          size="small"
          type="success"
          :disabled="detail?.status === 'retired'"
          @click="publishRow(detail)"
        >
          发布
        </el-button>
        <el-button v-if="detail?.status === 'active'" size="small" type="danger" plain @click="retireRow(detail)">
          下线
        </el-button>
      </template>
    </el-drawer>

    <!-- 新建版本 -->
    <el-drawer v-model="createVisible" title="新建模板版本" size="680px" destroy-on-close>
      <el-form ref="formRef" :model="form" :rules="rules" label-width="92px" size="small" @submit.prevent>
        <el-form-item label="模板名" prop="name">
          <el-input v-model="form.name" placeholder="同名即同一组版本，如 kb-answer-system" maxlength="100" />
          <p class="tpl-form__tip">版本号由后端分配（同名的最大值 + 1）；想改话术就新建一版，历史版本保留作回滚凭据</p>
        </el-form-item>
        <el-form-item label="所属模块" prop="module">
          <el-select v-model="form.module" style="width: 100%">
            <el-option v-for="item in MODULE_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="模板正文" prop="template">
          <el-input
            v-model="form.template"
            type="textarea"
            :rows="9"
            class="tpl-form__code"
            :placeholder="'你是服务台的智能助手…\n\n参考资料：{{context}}'"
          />
          <p class="tpl-form__tip">
            占位符写作 <code v-pre>{{name}}</code>：出现在正文里的每个占位符都必须在下方声明，否则保存会被拦下
          </p>
        </el-form-item>
        <el-form-item label="变量">
          <div class="tpl-vars">
            <div v-for="(item, index) in variableRows" :key="index" class="tpl-vars__row">
              <el-input v-model="item.key" placeholder="变量名" maxlength="64" style="width: 180px" />
              <el-input v-model="item.value" placeholder="默认值（留空即空串）" style="flex: 1" />
              <el-checkbox v-model="item.required">必填</el-checkbox>
              <el-button link type="danger" size="small" @click="variableRows.splice(index, 1)">删除</el-button>
            </div>
            <el-button link type="primary" size="small" @click="variableRows.push({ key: '', value: '', required: false })">
              添加变量
            </el-button>
            <p class="tpl-form__tip">
              「必填」表示声明为 null：渲染时必须由调用方给值，装配期没给就会失败；默认值写 0 / true 会按数字 / 布尔传入
            </p>
          </div>
        </el-form-item>
        <el-form-item label="变更说明">
          <el-input v-model="form.remark" placeholder="这版改了什么（含改动人）" maxlength="500" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="createVisible = false">取消</el-button>
        <el-button size="small" :loading="previewing" @click="previewForm">预览</el-button>
        <el-button size="small" type="primary" :loading="submitting" @click="submitForm">保存为草稿</el-button>
      </template>
    </el-drawer>

    <!-- 预览结果 -->
    <el-dialog v-model="previewVisible" title="模板预览（不落库）" width="720px">
      <div v-if="previewResult" class="tpl-preview">
        <div v-if="warnings.length" class="tpl-preview__warnings">
          <p v-for="item in warnings" :key="item" class="tpl-preview__warning">· {{ item }}</p>
        </div>
        <p class="tpl-detail__label">渲染正文</p>
        <pre class="tpl-code tpl-code--result">{{ previewResult.rendered || '（有硬错误，未能渲染）' }}</pre>
        <p class="tpl-form__tip">
          未声明占位符与「必填但无默认值」会拦下保存；「声明但未使用」只是提示，多半是删占位符时忘了同步
        </p>
      </div>
      <template #footer>
        <el-button size="small" @click="previewVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 引用者 -->
    <el-dialog v-model="refVisible" :title="`引用「${refName}」的智能体`" width="640px">
      <div v-loading="refsLoading">
        <el-table :data="refList" size="small" empty-text="暂无智能体引用">
          <el-table-column prop="agent_key" label="调用键" min-width="150" />
          <el-table-column prop="agent_name" label="名称" min-width="120" />
          <el-table-column label="版本" width="110">
            <template #default="{ row }">{{ row.prompt_template_version ? `钉 v${row.prompt_template_version}` : '跟随发布版' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="light">
                {{ row.enabled ? '启用' : '停用' }}
              </el-tag>
            </template>
          </el-table-column>
        </el-table>
      </div>
      <template #footer>
        <el-button size="small" @click="refVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createPromptTemplate,
  getPromptTemplateList,
  getPromptTemplateReferences,
  previewPromptTemplate,
  publishPromptTemplate,
  retirePromptTemplate,
} from '@/api/module_system/promptTemplate'
import AgentRuntimePanel from '@/components/common/AgentRuntimePanel.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import { useTable } from '@/hooks/useTable'

defineOptions({ name: 'SystemPromptTemplateView' })

/** 归属模块与服务端 schema.TEMPLATE_MODULES 对齐 */
const MODULE_OPTIONS = [
  { value: 'system', label: '系统' },
  { value: 'kb', label: '知识库' },
  { value: 'voice', label: '语音' },
]
const STATUS_OPTIONS = [
  { value: 'draft', label: '草稿' },
  { value: 'active', label: '已发布' },
  { value: 'retired', label: '已下线' },
]
const STATUS_TAGS = { draft: 'info', active: 'success', retired: 'danger' }

function moduleLabel(value) {
  return MODULE_OPTIONS.find((item) => item.value === value)?.label || value || '-'
}

function statusLabel(value) {
  return STATUS_OPTIONS.find((item) => item.value === value)?.label || value || '-'
}

/** 空筛选不下发：module / status 是精确匹配，传空串会查出 0 行 */
function buildQueryParams(params) {
  const result = { page_no: params.page_no, page_size: params.page_size }
  if (params.name) result.name = params.name
  if (params.module) result.module = params.module
  if (params.status) result.status = params.status
  return result
}

const runtimeRef = ref(null)

const { loading, list, total, pagination, query, load, search, reset, handlePageChange, handleSizeChange } = useTable(
  (params) => getPromptTemplateList(buildQueryParams(params)),
  { defaultQuery: { name: '', module: '', status: '' } },
)

function variableCount(row) {
  return Object.keys(row.variables || {}).length
}

// ── 查看详情 ──────────────────────────────────────────────────────────

const detailVisible = ref(false)
const detail = ref(null)
const detailRefs = ref([])
const detailRendered = ref('')

const detailTitle = computed(() => (detail.value ? `${detail.value.name} @ v${detail.value.version}` : '模板版本'))

/** 正文里用到的变量按声明顺序列出；null 表示必填 */
const variableList = computed(() => {
  const variables = detail.value?.variables || {}
  return Object.entries(variables).map(([key, value]) => ({
    key,
    value: value === null ? '必填（无默认值）' : JSON.stringify(value),
  }))
})

async function openDetail(row) {
  detail.value = row
  detailRendered.value = ''
  detailRefs.value = []
  detailVisible.value = true
  loadReferences(row.name, detailRefs)
  try {
    const result = await previewPromptTemplate({ template: row.template, variables: row.variables })
    detailRendered.value = result?.rendered || ''
  } catch {
    // 渲染失败时留空，页面可点「按默认值预览」看具体告警
  }
}

// ── 预览 ──────────────────────────────────────────────────────────────

const previewVisible = ref(false)
const previewing = ref(false)
const previewResult = ref(null)

/** 三类问题按严重度拼成一行一条：前两类拦保存，第三类只提示 */
const warnings = computed(() => {
  const result = previewResult.value
  if (!result) return []
  const items = []
  if (result.undeclared?.length) items.push(`正文里有未声明的占位符：${result.undeclared.join('、')}（保存会被拦下）`)
  if (result.missing_values?.length) {
    items.push(`声明为必填但没有默认值：${result.missing_values.join('、')}（装配期必须由调用方给值）`)
  }
  if (result.unused?.length) items.push(`声明了但正文没用到：${result.unused.join('、')}`)
  return items
})

async function runPreview(template, variables) {
  previewing.value = true
  try {
    previewResult.value = await previewPromptTemplate({ template, variables: variables || {} })
    previewVisible.value = true
  } catch {
    // 请求拦截器已统一提示
  } finally {
    previewing.value = false
  }
}

function openPreview(row) {
  runPreview(row.template, row.variables)
}

// ── 新建版本 ──────────────────────────────────────────────────────────

const createVisible = ref(false)
const submitting = ref(false)
const formRef = ref(null)
const form = reactive({ name: '', module: 'kb', template: '', remark: '' })
/** 变量编辑器：required 表示存 null（必填），否则按默认值渲染 */
const variableRows = ref([])

const rules = {
  name: [{ required: true, message: '请填写模板名', trigger: 'blur' }],
  module: [{ required: true, message: '请选择所属模块', trigger: 'change' }],
  template: [{ required: true, message: '请填写模板正文', trigger: 'blur' }],
}

/** 基于某一版新建：正文、变量、模块沿用，方便「改一版再发布」 */
function openCreate(source = null) {
  form.name = source?.name || ''
  form.module = source?.module || 'kb'
  form.template = source?.template || ''
  form.remark = ''
  variableRows.value = Object.entries(source?.variables || {}).map(([key, value]) => ({
    key,
    value: value === null ? '' : String(value),
    required: value === null,
  }))
  if (!variableRows.value.length) variableRows.value = [{ key: '', value: '', required: false }]
  detailVisible.value = false
  createVisible.value = true
}

/** 默认值按 JSON 解析：0 / true / {"a":1} 保持原类型，解析失败就当字符串 */
function parseValue(text) {
  const trimmed = (text ?? '').trim()
  if (!trimmed) return ''
  try {
    return JSON.parse(trimmed)
  } catch {
    return text
  }
}

function collectVariables() {
  const result = {}
  variableRows.value.forEach((item) => {
    const key = (item.key || '').trim()
    if (!key) return
    if (Object.prototype.hasOwnProperty.call(result, key)) {
      throw new Error(`变量「${key}」重复声明`)
    }
    result[key] = item.required ? null : parseValue(item.value)
  })
  return result
}

function previewForm() {
  if (!form.template.trim()) {
    ElMessage.warning('先填写模板正文再预览')
    return
  }
  let variables
  try {
    variables = collectVariables()
  } catch (error) {
    ElMessage.error(error.message)
    return
  }
  runPreview(form.template, variables)
}

async function submitForm() {
  try {
    await formRef.value?.validate()
  } catch {
    return
  }

  let variables
  try {
    variables = collectVariables()
  } catch (error) {
    ElMessage.error(error.message)
    return
  }

  submitting.value = true
  try {
    const created = await createPromptTemplate({
      name: form.name.trim(),
      module: form.module,
      template: form.template.trim(),
      variables,
      remark: form.remark.trim() || null,
    })
    ElMessage.success(`已保存 ${created.name} @ v${created.version}（草稿，发布后生效）`)
    createVisible.value = false
    load()
  } catch {
    // 请求拦截器已统一提示（未声明占位符等 400 都在这里）
  } finally {
    submitting.value = false
  }
}

// ── 发布 / 下线 ───────────────────────────────────────────────────────

async function publishRow(row) {
  if (!row) return
  try {
    await ElMessageBox.confirm(
      `发布 ${row.name} @ v${row.version}？同名的其它已发布版本会自动降为已下线，运行时随后重建。`,
      '发布确认',
      { type: 'warning', confirmButtonText: '发布', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await publishPromptTemplate(row.id)
    ElMessage.success('已发布，正在重建运行时')
    detailVisible.value = false
    load()
    runtimeRef.value?.reload()
  } catch {
    // 请求拦截器已统一提示
  }
}

async function retireRow(row) {
  if (!row) return
  try {
    await ElMessageBox.confirm(
      `下线 ${row.name} @ v${row.version}？被启用中的智能体钉住、或它是最后一个发布版且仍有跟随者时会被拒绝。`,
      '下线确认',
      { type: 'warning', confirmButtonText: '下线', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await retirePromptTemplate(row.id)
    ElMessage.success('已下线，正在重建运行时')
    detailVisible.value = false
    load()
    runtimeRef.value?.reload()
  } catch {
    // 请求拦截器已统一提示
  }
}

// ── 引用者 ────────────────────────────────────────────────────────────

const refVisible = ref(false)
const refLoading = ref(false)
const refName = ref('')
const refList = ref([])
const refsLoading = ref(false)

async function loadReferences(name, target) {
  refsLoading.value = true
  try {
    target.value = (await getPromptTemplateReferences(name)) || []
  } catch {
    target.value = []
  } finally {
    refsLoading.value = false
  }
}

async function openReferences(row) {
  refName.value = row.name
  refList.value = []
  refVisible.value = true
  refLoading.value = true
  try {
    refList.value = (await getPromptTemplateReferences(row.name)) || []
  } catch {
    refList.value = []
  } finally {
    refLoading.value = false
  }
}
</script>

<style scoped lang="scss">
.tpl-toolbar {
  padding: 20px 26px 4px;
}

.tpl-pagination {
  @include flex($justify: flex-end);
  padding: 12px 26px 20px;
}

.tpl-name {
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 12px;
  color: var(--el-color-primary);
}

.tpl-module {
  margin-left: 8px;
}

.tpl-version {
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 12px;
}

.tpl-muted {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.tpl-detail {
  @include flex($direction: column, $gap: 18px);

  &__meta {
    @include flex($align: center, $gap: 10px);
  }

  &__label {
    @include flex($align: center, $gap: 8px);
    margin: 0 0 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--app-text-secondary);
  }

  &__text {
    margin: 0;
    font-size: 13px;
    line-height: 1.7;
    word-break: break-word;
  }
}

.tpl-code {
  margin: 0;
  padding: 12px 14px;
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 12px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--el-fill-color-lighter);
  border-radius: 6px;

  &--result {
    max-height: 320px;
    overflow: auto;
  }
}

.tpl-form__tip {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text-secondary);

  code {
    padding: 0 3px;
    font-family: 'JetBrains Mono', Consolas, monospace;
    background: var(--el-fill-color-light);
    border-radius: 3px;
  }
}

.tpl-form__code {
  :deep(.el-textarea__inner) {
    font-family: 'JetBrains Mono', Consolas, monospace;
    font-size: 12px;
  }
}

.tpl-vars {
  width: 100%;

  &__row {
    @include flex($align: center, $gap: 10px);
    margin-bottom: 8px;
  }
}

.tpl-preview {
  &__warnings {
    margin-bottom: 12px;
    padding: 10px 12px;
    background: var(--el-color-warning-light-9);
    border-radius: 6px;
  }

  &__warning {
    margin: 0;
    font-size: 12px;
    line-height: 1.8;
    color: var(--el-color-warning-dark-2);
  }
}
</style>

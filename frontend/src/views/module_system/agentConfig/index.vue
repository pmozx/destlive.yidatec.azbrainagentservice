<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">智能体配置</h2>
        <p class="page-header__desc">
          对接后端 /api/v1/system/agent-configs 接口：一行配置 = 一套「对话模型 + 提示词模板」，装配时按调用键取图；
          没有硬删除，停用即下线；默认智能体同域唯一，停用默认行前要先把默认切给别的智能体
        </p>
      </div>
      <div class="page-header__actions">
        <el-button size="small" type="primary" @click="openCreate">
          <el-icon><Plus /></el-icon>
          <span>新增智能体</span>
        </el-button>
      </div>
    </div>

    <AgentRuntimePanel ref="runtimeRef" />

    <SectionCard flush>
      <div class="agent-toolbar">
        <el-form :inline="true" :model="query" size="small" @submit.prevent>
          <el-form-item label="调用键">
            <el-input v-model="query.agent_key" placeholder="模糊匹配" clearable style="width: 160px" @keyup.enter="search" />
          </el-form-item>
          <el-form-item label="名称">
            <el-input v-model="query.agent_name" placeholder="模糊匹配" clearable style="width: 150px" @keyup.enter="search" />
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="query.enabled" placeholder="全部" clearable style="width: 110px">
              <el-option label="启用" :value="true" />
              <el-option label="停用" :value="false" />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="loading" @click="search">查询</el-button>
            <el-button @click="reset">重置</el-button>
          </el-form-item>
        </el-form>
      </div>

      <el-table v-loading="loading" :data="list" size="small" style="width: 100%">
        <el-table-column prop="sort" label="排序" width="70" />
        <el-table-column label="调用键" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="agent-key">{{ row.agent_key }}</span>
          </template>
        </el-table-column>
        <el-table-column label="名称" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">{{ row.agent_name || '—' }}</template>
        </el-table-column>
        <el-table-column label="对话模型" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="agent-mono">{{ row.model_config_key }}</span>
          </template>
        </el-table-column>
        <el-table-column label="提示词模板" min-width="190" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="agent-mono">{{ row.prompt_template_name }}</span>
            <el-tag class="agent-pin" size="small" effect="plain" type="info">
              {{ row.prompt_template_version ? `v${row.prompt_template_version}` : '跟随发布版' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="86">
          <template #default="{ row }">
            <el-tag :type="row.enabled ? 'success' : 'info'" size="small" effect="light">
              {{ row.enabled ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="默认" width="80">
          <template #default="{ row }">
            <el-tag v-if="row.is_default" type="warning" size="small" effect="light">默认</el-tag>
            <span v-else class="agent-muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="200" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            <el-button
              link
              type="primary"
              size="small"
              :disabled="row.is_default || !row.enabled"
              @click="setDefault(row)"
            >
              设默认
            </el-button>
            <el-button link :type="row.enabled ? 'danger' : 'success'" size="small" @click="toggleEnabled(row)">
              {{ row.enabled ? '停用' : '启用' }}
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="还没有智能体配置：先配好对话模型与已发布的提示词模板，再新增一行" :image-size="80" />
        </template>
      </el-table>

      <div class="agent-pagination">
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

    <!-- 新增 / 编辑 -->
    <el-drawer v-model="formVisible" :title="formTitle" size="640px" destroy-on-close>
      <el-form ref="formRef" :model="form" :rules="rules" label-width="110px" size="small" @submit.prevent>
        <el-form-item label="调用键" prop="agent_key">
          <el-input
            v-model="form.agent_key"
            :disabled="Boolean(form.id)"
            placeholder="业务引用它取图，如 kb-answer；创建后不建议再改"
            maxlength="128"
          />
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="form.agent_name" placeholder="给人看的名字，如「知识问答」" maxlength="128" />
        </el-form-item>
        <el-form-item label="对话模型" prop="model_config_key">
          <el-select v-model="form.model_config_key" filterable placeholder="只列启用的对话模型" style="width: 100%">
            <el-option
              v-for="item in modelOptions"
              :key="item.model_config_key"
              :label="`${item.model_config_name}（${item.model_config_key}）`"
              :value="item.model_config_key"
            />
          </el-select>
          <p class="agent-form__tip">取自「模型配置」里启用中的对话模型；没有可选项时先去那边新增并启用</p>
        </el-form-item>
        <el-form-item label="提示词模板" prop="prompt_template_name">
          <el-select
            v-model="form.prompt_template_name"
            filterable
            placeholder="只列至少有一个已发布版本的模板"
            style="width: 100%"
            @change="handleTemplateChange"
          >
            <el-option
              v-for="item in templateGroups"
              :key="item.name"
              :label="item.name"
              :value="item.name"
              :disabled="!item.activeVersions.length"
            >
              <span>{{ item.name }}</span>
              <span class="agent-option__hint">
                {{ item.activeVersions.length ? `已发布 v${item.activeVersions[0].version}` : '无发布版' }}
              </span>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item label="模板版本">
          <el-select v-model="form.prompt_template_version" style="width: 100%">
            <el-option
              v-for="item in versionOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
              :disabled="item.disabled"
            />
          </el-select>
          <p class="agent-form__tip">跟随发布版：模板一发布就换到最新版；钉住某版：模板那边改动不影响这个智能体</p>
        </el-form-item>
        <el-form-item label="适用场景">
          <el-input v-model="form.description" type="textarea" :rows="2" placeholder="这个智能体负责什么" maxlength="512" />
        </el-form-item>
        <el-form-item label="排序">
          <el-input-number v-model="form.sort" :min="0" :max="9999" controls-position="right" />
          <span class="agent-form__tip agent-form__tip--inline">数字小的排在前面，也是装配取数顺序</span>
        </el-form-item>
        <el-form-item label="状态">
          <el-switch
            v-model="form.enabled"
            :disabled="editingDefault"
            active-text="启用"
            inactive-text="停用"
          />
          <span class="agent-form__tip agent-form__tip--inline">
            {{ editingDefault ? '这是默认智能体：请先在列表把默认切给别的智能体，再停用它' : '停用后不参与装配，记录保留' }}
          </span>
        </el-form-item>
        <el-form-item label="默认智能体">
          <el-switch v-model="form.is_default" :disabled="!form.enabled" />
          <span class="agent-form__tip agent-form__tip--inline">该域只有一条默认；切换会自动清掉其它行的标记</span>
        </el-form-item>
        <template v-if="form.id">
          <el-form-item label="工具">
            <div v-if="form.tools_json.length" class="agent-tags">
              <el-tag v-for="item in form.tools_json" :key="item" size="small" effect="plain">{{ item }}</el-tag>
            </div>
            <span v-else class="agent-muted">未配置（工具注册表当前为空，只读展示）</span>
          </el-form-item>
          <el-form-item label="中间件">
            <div v-if="form.middleware_json.length" class="agent-tags">
              <el-tag v-for="item in form.middleware_json" :key="item" size="small" effect="plain">{{ item }}</el-tag>
            </div>
            <span v-else class="agent-muted">未配置（只读展示）</span>
          </el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button size="small" @click="formVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="submitting" @click="submitForm">保存并重载</el-button>
      </template>
    </el-drawer>

    <!-- 停用默认智能体：先指定新默认 -->
    <el-dialog v-model="disableVisible" title="停用默认智能体" width="520px">
      <p class="agent-dialog__lead">
        {{ disableTarget?.agent_key }} 是当前默认智能体。停用它之前必须先把默认切给另一个启用中的智能体，
        这个页面不会替你自动接管。
      </p>
      <el-form label-width="110px" size="small">
        <el-form-item label="新默认智能体">
          <el-select v-model="newDefaultId" filterable placeholder="选择一个启用中的智能体" style="width: 100%">
            <el-option
              v-for="item in disableCandidates"
              :key="item.id"
              :label="`${item.agent_name || item.agent_key}（${item.agent_key}）`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <p v-if="!disableCandidates.length" class="agent-dialog__warn">
        没有其它启用中的智能体可接手默认：先新增或启用一个，再回来停用这一行。
      </p>
      <template #footer>
        <el-button size="small" @click="disableVisible = false">取消</el-button>
        <el-button
          size="small"
          type="primary"
          :loading="disabling"
          :disabled="!newDefaultId"
          @click="confirmDisableDefault"
        >
          切换默认并停用
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { createAgentConfig, getAgentConfigList, updateAgentConfig } from '@/api/module_system/agentConfig'
import { getModelConfigList } from '@/api/module_system/modelConfig'
import { getPromptTemplateList } from '@/api/module_system/promptTemplate'
import AgentRuntimePanel from '@/components/common/AgentRuntimePanel.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import { useTable } from '@/hooks/useTable'

defineOptions({ name: 'SystemAgentConfigView' })

const runtimeRef = ref(null)

/** 空筛选不下发：enabled 为空表示不按状态过滤 */
function buildQueryParams(params) {
  const result = { page_no: params.page_no, page_size: params.page_size }
  if (params.agent_key) result.agent_key = params.agent_key
  if (params.agent_name) result.agent_name = params.agent_name
  if (params.enabled === true || params.enabled === false) result.enabled = params.enabled
  return result
}

const { loading, list, total, pagination, query, load, search, reset, handlePageChange, handleSizeChange } = useTable(
  (params) => getAgentConfigList(buildQueryParams(params)),
  { defaultQuery: { agent_key: '', agent_name: '', enabled: '' } },
)

// ── 下拉数据：启用的对话模型 + 有发布版的模板名 ──────────────────────

const modelOptions = ref([])
/** 模板按 name 分组：跟随发布版要用 active 中版本最大者，钉住只能钉 active 版本 */
const templateGroups = ref([])

async function loadOptions() {
  try {
    const [models, templates] = await Promise.all([
      getModelConfigList({ page_no: 1, page_size: 100, model_type: 'chat', enabled: true }),
      getPromptTemplateList({ page_no: 1, page_size: 100 }),
    ])
    modelOptions.value = models?.items || []
    templateGroups.value = groupTemplates(templates?.items || [])
  } catch {
    // 请求拦截器已统一提示；下拉为空时表单会给出提示文案
  }
}

function groupTemplates(rows) {
  const grouped = new Map()
  rows.forEach((row) => {
    if (!grouped.has(row.name)) grouped.set(row.name, { name: row.name, versions: [] })
    grouped.get(row.name).versions.push(row)
  })
  return [...grouped.values()]
    .map((item) => {
      const versions = [...item.versions].sort((a, b) => b.version - a.version)
      return { ...item, versions, activeVersions: versions.filter((row) => row.status === 'active') }
    })
    .sort((a, b) => a.name.localeCompare(b.name))
}

onMounted(loadOptions)

// ── 表单 ──────────────────────────────────────────────────────────────

const formVisible = ref(false)
const submitting = ref(false)
const formRef = ref(null)
const form = reactive(emptyForm())
/** 编辑的是否是库里的默认行：默认行不能在抽屉里直接停用，得先去列表切默认 */
const editingDefault = ref(false)

const formTitle = computed(() => (form.id ? `编辑智能体 · ${form.agent_key}` : '新增智能体'))

const rules = {
  agent_key: [{ required: true, message: '请填写调用键', trigger: 'blur' }],
  model_config_key: [{ required: true, message: '请选择对话模型', trigger: 'change' }],
  prompt_template_name: [{ required: true, message: '请选择提示词模板', trigger: 'change' }],
}

function emptyForm() {
  return {
    id: null,
    agent_key: '',
    agent_name: '',
    model_config_key: '',
    prompt_template_name: '',
    prompt_template_version: 0,
    description: '',
    enabled: true,
    is_default: false,
    sort: 0,
    tools_json: [],
    middleware_json: [],
  }
}

/** 版本候选：跟随发布版 + 该模板名下所有可钉的 active 版本 */
const versionOptions = computed(() => {
  const group = templateGroups.value.find((item) => item.name === form.prompt_template_name)
  const options = [{ value: 0, label: '跟随发布版（active 中版本最大者）' }]
  ;(group?.activeVersions || []).forEach((item) => {
    options.push({ value: item.version, label: `钉 v${item.version}` })
  })
  // 行里钉的是已下线 / 草稿版本（历史数据）：占位展示，避免下拉显示成裸数字
  if (form.prompt_template_version > 0 && !options.some((item) => item.value === form.prompt_template_version)) {
    const pinned = group?.versions.find((item) => item.version === form.prompt_template_version)
    options.push({
      value: form.prompt_template_version,
      label: `v${form.prompt_template_version}（${pinned ? statusText(pinned.status) : '不存在'}，不可用）`,
      disabled: true,
    })
  }
  return options
})

function statusText(status) {
  if (status === 'active') return '已发布'
  if (status === 'retired') return '已下线'
  return '草稿'
}

function handleTemplateChange() {
  const group = templateGroups.value.find((item) => item.name === form.prompt_template_name)
  const stillPinnable = (group?.activeVersions || []).some((item) => item.version === form.prompt_template_version)
  if (!stillPinnable) form.prompt_template_version = 0
}

function openCreate() {
  Object.assign(form, emptyForm())
  editingDefault.value = false
  formVisible.value = true
}

function openEdit(row) {
  Object.assign(form, emptyForm(), {
    id: row.id,
    agent_key: row.agent_key,
    agent_name: row.agent_name || '',
    model_config_key: row.model_config_key,
    prompt_template_name: row.prompt_template_name,
    prompt_template_version: row.prompt_template_version || 0,
    description: row.description || '',
    enabled: Boolean(row.enabled),
    is_default: Boolean(row.is_default),
    sort: row.sort ?? 0,
    tools_json: row.tools_json || [],
    middleware_json: row.middleware_json || [],
  })
  editingDefault.value = Boolean(row.is_default)
  formVisible.value = true
}

async function submitForm() {
  try {
    await formRef.value?.validate()
  } catch {
    return
  }

  const payload = {
    agent_key: form.agent_key.trim(),
    agent_name: form.agent_name.trim(),
    model_config_key: form.model_config_key,
    prompt_template_name: form.prompt_template_name,
    prompt_template_version: Number(form.prompt_template_version) || 0,
    description: form.description.trim(),
    enabled: form.enabled,
    is_default: form.is_default,
    sort: Number(form.sort) || 0,
  }

  submitting.value = true
  try {
    if (form.id) {
      await updateAgentConfig(form.id, payload)
      ElMessage.success('配置已更新')
    } else {
      await createAgentConfig(payload)
      ElMessage.success('配置已创建')
    }
    formVisible.value = false
    load()
    // 写接口只把快照打标过期，真正重建在这一步（独立请求、新事务）
    runtimeRef.value?.reload()
  } catch {
    // 请求拦截器已统一提示（键重复、引用校验等 400 都在这里）
  } finally {
    submitting.value = false
  }
}

// ── 行内动作：设默认 / 启停 ───────────────────────────────────────────

async function setDefault(row) {
  try {
    await ElMessageBox.confirm(
      `把 ${row.agent_key} 设为默认智能体？原默认行的标记会被清掉，随后重建运行时。`,
      '切换默认',
      { type: 'warning', confirmButtonText: '设为默认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await updateAgentConfig(row.id, { is_default: true })
    ElMessage.success('默认智能体已切换')
    load()
    runtimeRef.value?.reload()
  } catch {
    // 请求拦截器已统一提示
  }
}

async function toggleEnabled(row) {
  if (row.enabled && row.is_default) {
    openDisableDefault(row)
    return
  }
  const action = row.enabled ? '停用' : '启用'
  try {
    await ElMessageBox.confirm(
      row.enabled
        ? `停用 ${row.agent_key}？停用后不参与装配，记录保留，可随时重新启用。`
        : `启用 ${row.agent_key}？启用后会被重新装配，模型与模板引用必须仍然有效。`,
      `${action}确认`,
      { type: 'warning', confirmButtonText: action, cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await updateAgentConfig(row.id, { enabled: !row.enabled })
    ElMessage.success(`已${action}`)
    load()
    runtimeRef.value?.reload()
  } catch {
    // 请求拦截器已统一提示
  }
}

// ── 停用默认行：先指定新默认 ─────────────────────────────────────────

const disableVisible = ref(false)
const disabling = ref(false)
const disableTarget = ref(null)
const disableCandidates = ref([])
const newDefaultId = ref(null)

async function openDisableDefault(row) {
  disableTarget.value = row
  newDefaultId.value = null
  disableCandidates.value = []
  try {
    const result = await getAgentConfigList({ page_no: 1, page_size: 100, enabled: true })
    disableCandidates.value = (result?.items || []).filter((item) => item.id !== row.id)
    disableVisible.value = true
  } catch {
    // 请求拦截器已统一提示
  }
}

async function confirmDisableDefault() {
  if (!newDefaultId.value) return
  disabling.value = true
  try {
    await updateAgentConfig(newDefaultId.value, { is_default: true })
    await updateAgentConfig(disableTarget.value.id, { enabled: false, is_default: false })
    ElMessage.success('默认已切换，原默认智能体已停用')
    disableVisible.value = false
    load()
    runtimeRef.value?.reload()
  } catch {
    // 第一步成功、第二步失败时，默认已切走但原行仍启用：按提示再点一次即可
  } finally {
    disabling.value = false
  }
}
</script>

<style scoped lang="scss">
.agent-toolbar {
  padding: 20px 26px 4px;
}

.agent-pagination {
  @include flex($justify: flex-end);
  padding: 12px 26px 20px;
}

.agent-key {
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 12px;
  color: var(--el-color-primary);
}

.agent-mono {
  font-family: 'JetBrains Mono', Consolas, monospace;
  font-size: 12px;
}

.agent-pin {
  margin-left: 6px;
}

.agent-muted {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.agent-tags {
  @include flex($gap: 6px);
  flex-wrap: wrap;
}

.agent-option__hint {
  float: right;
  margin-left: 16px;
  font-size: 12px;
  color: var(--app-text-secondary);
}

.agent-form__tip {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text-secondary);

  &--inline {
    margin: 0 0 0 10px;
  }
}

.agent-dialog__lead {
  margin: 0 0 16px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--app-text-secondary);
}

.agent-dialog__warn {
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--el-color-danger);
}
</style>

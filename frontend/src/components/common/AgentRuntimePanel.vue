<template>
  <SectionCard flush>
    <div class="runtime-panel">
      <div class="runtime-panel__head">
        <div class="runtime-panel__title">
          <span class="runtime-panel__label">运行时装配快照</span>
          <el-tag :type="status.type" size="small" effect="light">{{ status.text }}</el-tag>
          <span class="runtime-panel__meta">{{ metaText }}</span>
        </div>
        <div class="runtime-panel__actions">
          <el-button size="small" :loading="loading" @click="load">刷新</el-button>
          <el-button size="small" type="primary" :loading="reloading" @click="reload">重载运行时</el-button>
        </div>
      </div>

      <div v-if="snapshot" class="runtime-panel__body">
        <div class="runtime-panel__row">
          <span class="runtime-panel__key">运行时可用</span>
          <div v-if="snapshot.agent_keys.length" class="runtime-panel__tags">
            <el-tag
              v-for="key in snapshot.agent_keys"
              :key="key"
              size="small"
              effect="plain"
              :type="key === snapshot.default_key ? 'warning' : 'info'"
            >
              {{ key }}{{ key === snapshot.default_key ? '（默认）' : '' }}
            </el-tag>
          </div>
          <span v-else class="runtime-panel__muted">运行时里还没有装配任何智能体</span>
        </div>

        <div v-if="problems.length" class="runtime-panel__row">
          <span class="runtime-panel__key">差异</span>
          <ul class="runtime-panel__list">
            <li v-for="item in problems" :key="item">{{ item }}</li>
          </ul>
        </div>
        <div v-else class="runtime-panel__row">
          <span class="runtime-panel__key">核对结果</span>
          <span class="runtime-panel__muted">运行时 = 库里启用行，没有装配失败</span>
        </div>
      </div>
      <div v-else class="runtime-panel__body">
        <span class="runtime-panel__muted">{{ loading ? '正在读取装配快照…' : '还没有读到装配快照' }}</span>
      </div>
    </div>
  </SectionCard>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { getAgentRuntime, reloadAgentRuntime } from '@/api/module_system/agentRuntime'
import SectionCard from '@/components/common/SectionCard.vue'

defineOptions({ name: 'AgentRuntimePanel' })

const loading = ref(false)
const reloading = ref(false)
const snapshot = ref(null)

const status = computed(() => {
  if (!snapshot.value?.loaded_at) return { type: 'info', text: '尚未装配' }
  if (snapshot.value.pending_reload) return { type: 'warning', text: '待重载' }
  if (!snapshot.value.consistent) return { type: 'danger', text: '与库不一致' }
  return { type: 'success', text: '运行时 = 库里配置' }
})

const metaText = computed(() => {
  const data = snapshot.value
  if (!data) return ''
  const enabledCount = (data.rows || []).filter((row) => row.enabled).length
  return `装配时间 ${data.loaded_at || '从未装配'} · 默认 ${data.default_key || '未指定'} · 库内启用 ${enabledCount} 条`
})

/**
 * 差异清单：pending_reload 管「键集合看不出」的滞后，键集合差异管装配失败与残留
 * 与后端两个标记的分工一致（见 agent_runtime/service.py 的模块 docstring）
 */
const problems = computed(() => {
  const data = snapshot.value
  if (!data) return []
  const list = []
  if (data.pending_reload) list.push('配置或模板改动后还没重建，当前运行时仍是旧快照')

  const runtimeKeys = new Set(data.agent_keys || [])
  const enabledRows = (data.rows || []).filter((row) => row.enabled)
  const enabledKeys = new Set(enabledRows.map((row) => row.agent_key))

  enabledRows.forEach((row) => {
    if (runtimeKeys.has(row.agent_key)) return
    list.push(row.failure ? `装配失败 ${row.agent_key}：${row.failure}` : `启用中的 ${row.agent_key} 不在运行时里`)
  })
  ;(data.agent_keys || []).forEach((key) => {
    if (!enabledKeys.has(key)) list.push(`运行时多出 ${key}：库里已停用或已不存在`)
  })
  return list
})

async function load() {
  loading.value = true
  try {
    snapshot.value = await getAgentRuntime()
  } catch {
    // 请求拦截器已统一提示；保留上一次快照，不把面板清空
  } finally {
    loading.value = false
  }
}

async function reload() {
  reloading.value = true
  try {
    snapshot.value = await reloadAgentRuntime()
    const failed = Object.keys(snapshot.value.failures || {}).length
    if (failed) {
      ElMessage.warning(`重载完成，但有 ${failed} 个智能体装配失败，见下方差异`)
    } else {
      ElMessage.success('运行时已按当前配置重建')
    }
    return snapshot.value
  } catch {
    return null
  } finally {
    reloading.value = false
  }
}

onMounted(load)

defineExpose({ load, reload })
</script>

<style scoped lang="scss">
.runtime-panel {
  padding: 18px 26px 20px;

  &__head {
    @include flex($justify: space-between, $gap: 12px);
    flex-wrap: wrap;
  }

  &__title {
    @include flex($align: center, $gap: 10px);
    flex-wrap: wrap;
    min-width: 0;
  }

  &__label {
    font-size: 14px;
    font-weight: 600;
    color: var(--app-text-primary);
  }

  &__meta {
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__actions {
    @include flex($gap: 8px);
    flex-shrink: 0;
  }

  &__body {
    margin-top: 12px;
    @include flex($direction: column, $gap: 8px);
  }

  &__row {
    @include flex($align: flex-start, $gap: 10px);
  }

  &__key {
    width: 84px;
    flex-shrink: 0;
    font-size: 12px;
    line-height: 24px;
    color: var(--app-text-secondary);
  }

  &__tags {
    @include flex($gap: 6px);
    flex-wrap: wrap;
  }

  &__list {
    margin: 0;
    padding-left: 16px;
    font-size: 12px;
    line-height: 1.9;
    color: var(--el-color-warning);
  }

  &__muted {
    font-size: 12px;
    line-height: 24px;
    color: var(--app-text-secondary);
  }
}
</style>

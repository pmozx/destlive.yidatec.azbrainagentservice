<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">回调台账</h2>
        <p class="page-header__desc">
          查看 AI 向 GSI 回推语音质检结果的每一次尝试：按任务、回调类型、状态、目标 URL 与开始时间筛选，打开详情抽屉查看请求体、响应体与同任务 attempt 时间线；本页只读
        </p>
      </div>
    </div>

    <SectionCard flush>
      <div class="voice-toolbar">
        <el-form :inline="true" :model="query" size="small" @submit.prevent>
          <el-form-item label="任务 ID">
            <el-input
              v-model="query.job_id"
              placeholder="精确匹配"
              clearable
              style="width: 190px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item label="回调类型">
            <el-select v-model="query.callback_kind" placeholder="全部" clearable style="width: 130px">
              <el-option
                v-for="item in VoiceCallbackKindOptions"
                :key="item"
                :label="callbackKindMeta(item).label"
                :value="item"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="query.status" placeholder="全部" clearable style="width: 130px">
              <el-option
                v-for="item in VoiceCallbackStatusOptions"
                :key="item"
                :label="callbackStatusMeta(item).label"
                :value="item"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="目标 URL">
            <el-input
              v-model="query.target_url"
              placeholder="模糊匹配"
              clearable
              style="width: 200px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item label="开始时间">
            <el-date-picker
              v-model="startedRange"
              type="datetimerange"
              value-format="YYYY-MM-DD HH:mm:ss"
              start-placeholder="开始"
              end-placeholder="结束"
              style="width: 330px"
            />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="loading" @click="search">查询</el-button>
            <el-button @click="handleReset">重置</el-button>
          </el-form-item>
        </el-form>
      </div>

      <el-table v-loading="loading" :data="list" size="small" style="width: 100%">
        <el-table-column prop="id" label="行 ID" width="80" />
        <el-table-column label="任务 ID" min-width="190" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-mono">{{ row.job_id || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column align="center" label="尝试" width="70">
          <template #default="{ row }">#{{ row.attempt }}</template>
        </el-table-column>
        <el-table-column align="center" label="回调类型" width="110">
          <template #default="{ row }">
            <el-tag :type="callbackKindMeta(row.callback_kind).type" size="small" effect="light">
              {{ callbackKindMeta(row.callback_kind).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="callbackStatusMeta(row.status).type" size="small" effect="light">
              {{ callbackStatusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="目标 URL" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">{{ row.target_url || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="HTTP 状态码" width="110">
          <template #default="{ row }">{{ formatNullable(row.response_code) }}</template>
        </el-table-column>
        <el-table-column label="错误信息" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error_message || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="开始时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.started_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="结束时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.finished_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无回调台账记录" :image-size="80" />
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

    <el-drawer v-model="detailVisible" title="回调明细" size="1000px" destroy-on-close>
      <div v-loading="detailLoading" class="voice-detail">
        <template v-if="detail">
          <div class="voice-section">
            <div class="voice-section-title">本次尝试</div>
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="行 ID">{{ detail.id }}</el-descriptions-item>
              <el-descriptions-item label="任务 ID">
                <span class="text-mono">{{ detail.job_id || '—' }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="尝试序号">#{{ detail.attempt }}</el-descriptions-item>
              <el-descriptions-item label="回调类型">
                <el-tag :type="callbackKindMeta(detail.callback_kind).type" size="small" effect="light">
                  {{ callbackKindMeta(detail.callback_kind).label }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="状态">
                <el-tag :type="callbackStatusMeta(detail.status).type" size="small" effect="light">
                  {{ callbackStatusMeta(detail.status).label }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="HTTP 状态码">
                {{ formatNullable(detail.response_code) }}
              </el-descriptions-item>
              <el-descriptions-item label="目标 URL" :span="2">
                <span class="text-mono">{{ detail.target_url || '—' }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="错误信息" :span="2">
                {{ detail.error_message || '—' }}
              </el-descriptions-item>
              <el-descriptions-item label="开始时间">
                {{ formatWallClock(detail.started_time) }}
              </el-descriptions-item>
              <el-descriptions-item label="结束时间">
                {{ formatWallClock(detail.finished_time) }}
              </el-descriptions-item>
              <el-descriptions-item label="创建时间">
                {{ formatWallClock(detail.created_time) }}
              </el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="voice-section">
            <div class="voice-section-title">请求体</div>
            <JsonViewer
              :data="detail.request_payload"
              title="request_payload（实际发送的 body）"
              placeholder="无请求体"
              max-height="360px"
            />
          </div>

          <div class="voice-section">
            <div class="voice-section-title">响应体</div>
            <JsonViewer
              v-if="detail.response_body !== null && detail.response_body !== undefined"
              :data="detail.response_body"
              title="GSI 响应体（JSON）"
              placeholder="无响应体"
              max-height="360px"
            />
            <pre v-else-if="detail.response_text" class="voice-code">{{ detail.response_text }}</pre>
            <p v-else class="text-secondary">无响应内容（可能尚未收到响应或请求未发出）</p>
          </div>

          <div class="voice-section">
            <div class="voice-section-title">同任务尝试时间线（{{ attempts.length }}）</div>
            <el-timeline v-if="attempts.length">
              <el-timeline-item
                v-for="item in attempts"
                :key="item.id"
                :type="callbackTimelineType(item.status)"
                :timestamp="formatWallClock(item.started_time)"
                placement="top"
              >
                <div class="voice-attempt" :class="{ 'voice-attempt--active': item.id === detail.id }">
                  <div class="voice-attempt__head">
                    <span class="voice-attempt__no">#{{ item.attempt }}</span>
                    <el-tag :type="callbackKindMeta(item.callback_kind).type" size="small" effect="light">
                      {{ callbackKindMeta(item.callback_kind).label }}
                    </el-tag>
                    <el-tag :type="callbackStatusMeta(item.status).type" size="small" effect="light">
                      {{ callbackStatusMeta(item.status).label }}
                    </el-tag>
                    <el-tag v-if="item.id === detail.id" size="small" effect="plain">当前查看</el-tag>
                    <span class="voice-attempt__meta">HTTP {{ formatNullable(item.response_code) }}</span>
                  </div>
                  <div class="voice-attempt__line">
                    <span class="text-secondary">目标 URL</span>
                    <span class="text-mono">{{ item.target_url || '—' }}</span>
                  </div>
                  <div v-if="item.error_message" class="voice-attempt__line">
                    <span class="text-secondary">错误信息</span>
                    <span>{{ item.error_message }}</span>
                  </div>
                  <div class="voice-attempt__line">
                    <span class="text-secondary">结束时间</span>
                    <span>{{ formatWallClock(item.finished_time) }}</span>
                  </div>
                </div>
              </el-timeline-item>
            </el-timeline>
            <p v-else class="text-secondary">暂无同任务尝试记录</p>
          </div>
        </template>

        <template v-else-if="!detailLoading">
          <el-alert v-if="detailError" type="error" :closable="false" show-icon :title="detailError" />
          <el-empty
            :description="detailError ? '回调台账详情加载失败' : '未获取到回调台账详情'"
            :image-size="90"
          />
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

import { getVoiceCallbackLedgerDetail, getVoiceCallbackLedgerList } from '@/api/module_voice/callbackLedger'
import JsonViewer from '@/components/common/JsonViewer.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import { VoiceCallbackKindOptions, VoiceCallbackStatusOptions } from '@/enums/voice'
import { useTable } from '@/hooks/useTable'
import { formatWallClock } from '@/utils/voice'

import {
  buildCallbackLedgerParams,
  callbackKindMeta,
  callbackStatusMeta,
  callbackTimelineType,
} from './callbackLedgerModel'

defineOptions({ name: 'VoiceCallbackLedgerView' })

// ── 列表筛选 ────────────────────────────────────────────────────────────
const defaultQuery = { job_id: '', callback_kind: '', status: '', target_url: '' }
const startedRange = ref([])

const { loading, list, total, pagination, query, search, reset, handlePageChange, handleSizeChange } = useTable(
  (params) => getVoiceCallbackLedgerList(buildCallbackLedgerParams(params, startedRange.value)),
  { defaultQuery: { ...defaultQuery } },
)

function handleReset() {
  startedRange.value = []
  reset()
}

function formatNullable(value) {
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

// ── 台账详情抽屉 ────────────────────────────────────────────────────────
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const detailError = ref('')
let detailRequestSeq = 0

const attempts = computed(() => detail.value?.attempts || [])

async function openDetail(row) {
  const seq = ++detailRequestSeq
  detailVisible.value = true
  detail.value = null
  detailError.value = ''
  detailLoading.value = true
  try {
    const data = await getVoiceCallbackLedgerDetail(row.id)
    if (seq !== detailRequestSeq) return
    detail.value = data
  } catch (error) {
    if (seq !== detailRequestSeq) return
    detailError.value = error?.message || '获取回调台账详情失败'
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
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
}

.voice-section {
  margin-bottom: 18px;
}

.voice-section-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text-primary);
}

.voice-code {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--app-border-color);
  border-radius: 10px;
  background-color: rgba(120, 140, 175, 0.04);
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text-regular);
  white-space: pre-wrap;
  word-break: break-all;
}

.voice-attempt {
  padding: 10px 12px;
  border: 1px solid var(--app-border-color);
  border-radius: 8px;
  background: var(--app-bg);

  &--active {
    border-color: var(--el-color-primary);
  }

  &__head {
    @include flex($align: center, $gap: 8px);
    flex-wrap: wrap;
    margin-bottom: 6px;
  }

  &__no {
    font-size: 13px;
    font-weight: 600;
    color: var(--app-text-primary);
  }

  &__meta {
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__line {
    @include flex($align: flex-start, $gap: 8px);
    font-size: 12px;
    line-height: 1.6;
    color: var(--app-text-regular);
    word-break: break-word;
  }
}
</style>

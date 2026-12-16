<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h2 class="page-header__title">单通报告</h2>
        <p class="page-header__desc">
          查看单通语音质检报告：按业务团队、创建时间与最终等级筛选，打开详情抽屉查看概览、分类与规则判定、关联工单与通话转写
        </p>
      </div>
    </div>

    <SectionCard flush>
      <div class="voice-toolbar">
        <el-form :inline="true" :model="query" size="small" @submit.prevent>
          <el-form-item label="业务团队">
            <el-input
              v-model="query.bus_team_id"
              placeholder="团队 ID（数字）"
              clearable
              style="width: 130px"
              @input="handleTeamIdInput"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item label="创建时间">
            <el-date-picker
              v-model="createdRange"
              type="datetimerange"
              value-format="YYYY-MM-DD HH:mm:ss"
              start-placeholder="开始"
              end-placeholder="结束"
              style="width: 330px"
            />
          </el-form-item>
          <el-form-item label="最终等级">
            <el-select v-model="query.final_grade" placeholder="全部" clearable style="width: 130px">
              <el-option v-for="item in VoiceGradeOptions" :key="item" :label="item" :value="item" />
            </el-select>
          </el-form-item>
          <el-form-item label="Interaction ID">
            <el-input
              v-model="query.interaction_id"
              placeholder="精确匹配"
              clearable
              style="width: 180px"
              @keyup.enter="search"
            />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="loading" @click="search">查询</el-button>
            <el-button @click="handleReset">重置</el-button>
          </el-form-item>
        </el-form>
      </div>

      <el-table v-loading="loading" :data="list" size="small" style="width: 100%">
        <el-table-column prop="report_id" label="报告 ID" min-width="190" show-overflow-tooltip />
        <el-table-column prop="interaction_id" label="Interaction ID" min-width="160" show-overflow-tooltip />
        <el-table-column label="主工单号" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">{{ row.work_order_ticket || '—' }}</template>
        </el-table-column>
        <el-table-column label="座席" width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.agent_name || '—' }}</template>
        </el-table-column>
        <el-table-column label="团队" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">{{ row.team_name || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="总分" width="80">
          <template #default="{ row }">{{ rowScoreText(row) }}</template>
        </el-table-column>
        <el-table-column align="center" label="等级" width="110">
          <template #default="{ row }">
            <el-tag :type="rowGradeMeta(row).type" size="small" effect="light">{{ rowGradeMeta(row).label }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="绩效" width="100">
          <template #default="{ row }">
            <el-tag :type="rowPerformanceType(row)" size="small" effect="light">{{ rowPerformanceText(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column align="center" label="创建时间" width="165">
          <template #default="{ row }">{{ formatWallClock(row.created_time) }}</template>
        </el-table-column>
        <el-table-column align="center" label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无单通报告" :image-size="80" />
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

    <el-drawer v-model="detailVisible" title="单通报告详情" size="1200px" destroy-on-close>
      <div v-loading="detailLoading" class="voice-detail">
        <template v-if="detail">
          <el-tabs v-model="activeTab">
            <el-tab-pane label="概览" name="overview">
              <div class="voice-metrics">
                <div class="voice-metric">
                  <span class="voice-metric__label">总分</span>
                  <strong class="voice-metric__value">{{ totalScoreText }}</strong>
                </div>
                <div class="voice-metric">
                  <span class="voice-metric__label">AI 得分</span>
                  <strong class="voice-metric__value">{{ aiScoreText }}</strong>
                </div>
                <div class="voice-metric">
                  <span class="voice-metric__label">最终等级</span>
                  <el-tag :type="gradeMeta.type" size="small" effect="light">{{ gradeMeta.label }}</el-tag>
                </div>
                <div class="voice-metric">
                  <span class="voice-metric__label">绩效口径</span>
                  <el-tag :type="performanceTagType" size="small" effect="light">{{ performanceText }}</el-tag>
                </div>
              </div>

              <el-alert
                v-if="isNotScored"
                class="voice-tab-alert"
                type="info"
                :closable="false"
                show-icon
                title="无有效评分：整单规则均不适用，总分不展示且不计入绩效"
              />

              <div class="voice-section">
                <div class="voice-section-title">整单摘要</div>
                <p class="voice-paragraph">{{ summary.ai_summary || '—' }}</p>
              </div>

              <div class="voice-section">
                <div class="voice-section-title">基础字段</div>
                <el-descriptions :column="2" border size="small">
                  <el-descriptions-item label="报告 ID">
                    <span class="text-mono">{{ detail.report_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="Interaction ID">
                    <span class="text-mono">{{ detail.interaction_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="任务 ID">
                    <span class="text-mono">{{ detail.job_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="判定结果 ID">
                    <span class="text-mono">{{ detail.result_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item v-if="hasPrimaryTicket" label="主工单号">
                    <span class="text-mono">{{ detail.work_order_ticket || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="座席">
                    {{ detail.agent_name || summary.agent_name || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="团队">
                    {{ detail.team_name || summary.team_name || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="渠道">
                    {{ summary.channel || workOrder.channel || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="工单类型">
                    {{ summary.ticket_type || workOrder.ticket_type || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="问题简述" :span="2">
                    {{ summary.short_description || workOrder.short_description || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="规则发布标识">
                    <span class="text-mono">{{ payload.rule_release_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="计分模型">{{ payload.scoring_model || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="创建时间">
                    {{ formatWallClock(detail.created_time) }}
                  </el-descriptions-item>
                  <el-descriptions-item label="更新时间">
                    {{ formatWallClock(detail.updated_time) }}
                  </el-descriptions-item>
                </el-descriptions>
              </div>

              <div class="voice-section">
                <div class="voice-section-title">改进建议</div>
                <p class="voice-paragraph">{{ payload.improvement_advice || '—' }}</p>
              </div>

              <div class="voice-section">
                <div class="voice-section-title">一致性检查</div>
                <div class="voice-consistency">
                  <div class="voice-consistency__item">
                    <span class="voice-consistency__label">知识一致性</span>
                    <template v-if="knowledgeConsistency">
                      <el-tag
                        :type="consistencyMeta(knowledgeConsistency.status).type"
                        size="small"
                        effect="light"
                      >
                        {{ consistencyMeta(knowledgeConsistency.status).label }}
                      </el-tag>
                      <span class="text-secondary">{{ knowledgeConsistency.summary || '—' }}</span>
                    </template>
                    <span v-else class="text-secondary">—</span>
                  </div>
                  <div class="voice-consistency__item">
                    <span class="voice-consistency__label">工单一致性</span>
                    <template v-if="ticketConsistency">
                      <el-tag
                        :type="consistencyMeta(ticketConsistency.status).type"
                        size="small"
                        effect="light"
                      >
                        {{ consistencyMeta(ticketConsistency.status).label }}
                      </el-tag>
                      <span class="text-secondary">{{ ticketConsistency.summary || '—' }}</span>
                    </template>
                    <span v-else class="text-secondary">—</span>
                  </div>
                </div>
                <el-table
                  v-if="consistencyChecks.length"
                  :data="consistencyChecks"
                  size="small"
                  style="width: 100%; margin-top: 10px"
                >
                  <el-table-column label="检查项" min-width="140" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.name || row.id || '—' }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="范围" width="80">
                    <template #default="{ row }">{{ consistencyScopeLabel(row.scope) }}</template>
                  </el-table-column>
                  <el-table-column label="结果" min-width="100" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.result || '—' }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="分数" width="80">
                    <template #default="{ row }">{{ formatNullable(row.score) }}</template>
                  </el-table-column>
                  <el-table-column label="备注" min-width="200" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.remark || '—' }}</template>
                  </el-table-column>
                </el-table>
                <el-empty v-else description="无一致性检查明细" :image-size="60" />
              </div>

              <div class="voice-section">
                <div class="voice-section-title">风险标签</div>
                <div v-if="risks.length" class="voice-risks">
                  <div v-for="(item, index) in risks" :key="`${item.name || 'risk'}-${index}`" class="voice-risk">
                    <el-tag :type="riskLevelMeta(item.level).type" size="small" effect="light">
                      {{ riskLevelMeta(item.level).label }}
                    </el-tag>
                    <span class="voice-risk__name">{{ item.name || '—' }}</span>
                    <span v-if="item.type" class="text-secondary">（{{ item.type }}）</span>
                  </div>
                </div>
                <p v-else class="text-secondary">无风险</p>
              </div>

              <div class="voice-detail__actions">
                <el-button size="small" type="warning" plain :disabled="!detail" @click="openWholeAppeal">
                  <el-icon><EditPen /></el-icon>
                  <span>整单申诉</span>
                </el-button>
                <span class="voice-detail__action-hint">
                  发起复核会新增复核记录，原始 AI 判断由服务端快照保留，不改动本报告
                </span>
              </div>
            </el-tab-pane>

            <el-tab-pane label="分类与规则判定" name="rules">
              <p class="voice-tab-hint">
                规则三态：「已判定」计入分母；「缺失」按 0 分计入分母；「不适用」不计入分母，数值与通过状态显示 —。
                规则行「申诉」「修正」将发起复核记录，原始判定由服务端快照保存。
              </p>

              <div class="voice-section">
                <div class="voice-section-title">分类判定（{{ categoryResults.length }}）</div>
                <div v-if="categoryResults.length" class="voice-category-grid">
                  <div
                    v-for="(item, index) in categoryResults"
                    :key="item.category_id || index"
                    class="voice-category-card"
                  >
                    <div class="voice-category-card__head">
                      <span class="voice-category-card__id text-mono">{{ item.category_id || '—' }}</span>
                      <el-tag :type="ruleStatusMeta(item.status).type" size="small" effect="light">
                        {{ ruleStatusMeta(item.status).label }}
                      </el-tag>
                    </div>
                    <div class="voice-category-card__meta">
                      <span>分类得分：<strong>{{ formatNullable(item.score) }}</strong></span>
                      <span class="voice-category-card__passed">
                        通过：
                        <template v-if="item.passed === null || item.passed === undefined">—</template>
                        <el-tag v-else :type="item.passed ? 'success' : 'danger'" size="small" effect="light">
                          {{ item.passed ? '通过' : '未通过' }}
                        </el-tag>
                      </span>
                    </div>
                    <p class="voice-category-card__reason">{{ item.reason || '—' }}</p>
                  </div>
                </div>
                <el-empty v-else description="暂无分类判定结果" :image-size="70" />
              </div>

              <div class="voice-section">
                <div class="voice-section-title">规则判定（{{ ruleResults.length }}）</div>
                <el-table v-if="ruleResults.length" :data="ruleResults" size="small" style="width: 100%">
                  <el-table-column type="expand" width="42">
                    <template #default="{ row }">
                      <div class="voice-rule-expand">
                        <div class="voice-section-title">判定依据</div>
                        <p class="voice-rule-expand__reason">{{ row.reason || '—' }}</p>
                        <div class="voice-section-title">证据（{{ (row.evidence || []).length }}）</div>
                        <template v-if="(row.evidence || []).length">
                          <div v-for="(ev, index) in row.evidence" :key="index" class="voice-evidence">
                            <div class="voice-evidence__head">
                              <el-tag size="small" effect="plain">{{ evidenceSourceLabel(ev.source_type) }}</el-tag>
                              <span v-if="ev.time_label" class="voice-evidence__time">{{ ev.time_label }}</span>
                            </div>
                            <div v-if="ev.source_type === 'audio'" class="voice-evidence__body">
                              <p class="voice-evidence__text">{{ ev.text || '—' }}</p>
                              <pre v-if="ev.transcript_text" class="voice-evidence__transcript">{{ ev.transcript_text }}</pre>
                              <el-link
                                v-if="ev.audio_url"
                                type="primary"
                                :href="ev.audio_url"
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                打开录音（新窗口）
                              </el-link>
                            </div>
                            <div v-else-if="ev.source_type === 'ticket_field'" class="voice-evidence__body">
                              <p class="voice-evidence__text">{{ ev.text || '—' }}</p>
                              <div class="voice-evidence__kv">
                                <span class="text-secondary">字段</span>
                                <span class="text-mono">{{ ev.field_name || '—' }}</span>
                              </div>
                              <div class="voice-evidence__kv">
                                <span class="text-secondary">字段值</span>
                                <span>{{ ev.field_value ?? '—' }}</span>
                              </div>
                            </div>
                            <div v-else-if="ev.source_type === 'knowledge'" class="voice-evidence__body">
                              <p class="voice-evidence__text">{{ ev.text || '—' }}</p>
                              <div class="voice-evidence__kv">
                                <span class="text-secondary">知识标题</span>
                                <span>{{ ev.knowledge_title || '—' }}</span>
                              </div>
                              <div class="voice-evidence__kv">
                                <span class="text-secondary">知识摘要</span>
                                <span>{{ ev.knowledge_summary || '—' }}</span>
                              </div>
                            </div>
                            <pre v-else class="voice-evidence__json">{{ prettyJson(ev) }}</pre>
                          </div>
                        </template>
                        <p v-else class="text-secondary">无证据</p>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column prop="rule_id" label="规则 ID" min-width="140" show-overflow-tooltip />
                  <el-table-column label="版本" width="76" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.version_no || '—' }}</template>
                  </el-table-column>
                  <el-table-column prop="category_id" label="分类 ID" min-width="110" show-overflow-tooltip />
                  <el-table-column align="center" label="判定状态" width="160">
                    <template #default="{ row }">
                      <el-tag :type="ruleStatusMeta(row.status).type" size="small" effect="light">
                        {{ ruleStatusMeta(row.status).label }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column align="center" label="标准分" width="80">
                    <template #default="{ row }">{{ formatNullable(row.raw_score) }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="实际得分" width="90">
                    <template #default="{ row }">{{ formatNullable(row.awarded_score) }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="扣分" width="76">
                    <template #default="{ row }">{{ formatNullable(row.deduction) }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="通过" width="86">
                    <template #default="{ row }">
                      <template v-if="row.passed === null || row.passed === undefined">—</template>
                      <el-tag v-else :type="row.passed ? 'success' : 'danger'" size="small" effect="light">
                        {{ row.passed ? '通过' : '未通过' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="判定说明" min-width="180" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.reason || '—' }}</template>
                  </el-table-column>
                  <el-table-column align="center" label="操作" width="116" fixed="right">
                    <template #default="{ row }">
                      <el-button
                        link
                        type="warning"
                        size="small"
                        :disabled="!detail"
                        @click="openRuleReview(row, VoiceReviewType.APPEAL)"
                      >
                        申诉
                      </el-button>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        :disabled="!detail"
                        @click="openRuleReview(row, VoiceReviewType.CORRECTION)"
                      >
                        修正
                      </el-button>
                    </template>
                  </el-table-column>
                </el-table>
                <el-empty v-else description="暂无规则判定结果" :image-size="70" />
              </div>
            </el-tab-pane>

            <el-tab-pane label="关联工单" name="workOrder">
              <el-alert
                v-if="noSubticket"
                class="voice-tab-alert"
                type="info"
                :closable="false"
                show-icon
                title="无子单，按 Interaction 构造工单"
                description="该通话没有关联子单：work_order 按 Interaction 构造，以下仅展示 Interaction 资料"
              />

              <div v-if="hasPrimaryTicket" class="voice-section">
                <div class="voice-section-title">关联工单（{{ relatedTickets.length }}）</div>
                <el-table :data="relatedTickets" size="small" style="width: 100%">
                  <el-table-column type="expand" width="42">
                    <template #default="{ row }">
                      <div class="voice-expand-json">
                        <JsonViewer
                          :data="row.detail || {}"
                          title="工单明细 detail"
                          placeholder="无工单明细"
                          max-height="300px"
                        />
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column align="center" label="工单号" width="150">
                    <template #default="{ row }">{{ row.number || '—' }}</template>
                  </el-table-column>
                  <el-table-column label="问题简述" min-width="180" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.short_description || '—' }}</template>
                  </el-table-column>
                  <el-table-column label="AI 概括" min-width="220" show-overflow-tooltip>
                    <template #default="{ row }">{{ row.ai_summary || '—' }}</template>
                  </el-table-column>
                  <template #empty>
                    <el-empty description="暂无关联工单" :image-size="70" />
                  </template>
                </el-table>
              </div>

              <div class="voice-section">
                <div class="voice-section-title">Interaction 资料</div>
                <el-descriptions :column="2" border size="small">
                  <el-descriptions-item label="Interaction ID">
                    <span class="text-mono">{{ interaction.ticket_id || detail.interaction_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="业务团队 ID">
                    {{ formatNullable(interaction.bus_team_id ?? detail.bus_team_id) }}
                  </el-descriptions-item>
                  <el-descriptions-item label="状态">{{ interaction.state || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="联系类型">{{ interaction.contact_type || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="问题简述" :span="2">
                    {{ interaction.short_description || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="申请人">{{ interaction.requestor_id || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="处理人">{{ interaction.assigned_id || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="创建人">
                    {{ interaction.creator_name || interaction.creator_id || '—' }}
                  </el-descriptions-item>
                  <el-descriptions-item label="位置">{{ interaction.location || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="归属组">{{ interaction.owned_by || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="创建时间">
                    {{ formatWallClock(interaction.create_time) }}
                  </el-descriptions-item>
                  <el-descriptions-item label="关单时间">
                    {{ formatWallClock(interaction.close_time) }}
                  </el-descriptions-item>
                  <el-descriptions-item label="解决方案" :span="2">
                    {{ interaction.solution || '—' }}
                  </el-descriptions-item>
                </el-descriptions>
              </div>

              <template v-if="hasPrimaryTicket">
                <div class="voice-section">
                  <div class="voice-section-title">主工单 primary_ticket</div>
                  <el-descriptions :column="2" border size="small">
                    <el-descriptions-item label="工单号">
                      <span class="text-mono">{{ primaryTicket.ticket_id || '—' }}</span>
                    </el-descriptions-item>
                    <el-descriptions-item label="工单类型">{{ primaryTicket.ticket_type || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="问题简述" :span="2">
                      {{ primaryTicket.short_description || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="状态">{{ primaryTicket.state || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="优先级">{{ primaryTicket.priority || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="联系类型">{{ primaryTicket.contact_type || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="业务团队 ID">
                      {{ formatNullable(primaryTicket.bus_team_id) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="分类">{{ categoryPath(primaryTicket) }}</el-descriptions-item>
                    <el-descriptions-item label="分配组">
                      {{ primaryTicket.assignment_group || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="受理人">
                      {{ primaryTicket.assigned_to || primaryTicket.assigned_id || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="申请人">
                      {{ primaryTicket.requestor_name || primaryTicket.requestor_id || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="解决人">{{ primaryTicket.resolved_by || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="创建时间">
                      {{ formatWallClock(primaryTicket.create_time) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="关单时间">
                      {{ formatWallClock(primaryTicket.close_time) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="解决时间">
                      {{ formatWallClock(primaryTicket.resolved_time) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="更新时间">
                      {{ formatWallClock(primaryTicket.updated_time) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="是否主工单">
                      {{ booleanText(primaryTicket.is_primary) }}
                    </el-descriptions-item>
                    <el-descriptions-item label="关联来源">{{ primaryTicket.link_source || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="通话 ID">
                      <span class="text-mono">{{ primaryTicket.call_id || '—' }}</span>
                    </el-descriptions-item>
                  </el-descriptions>
                </div>

                <div v-if="primaryTicket.detail" class="voice-section">
                  <div class="voice-section-title">主工单明细 detail</div>
                  <el-descriptions :column="1" border size="small">
                    <el-descriptions-item label="描述">
                      {{ primaryTicket.detail.description || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="工作记录">
                      {{ primaryTicket.detail.work_notes || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="解决方案">
                      {{ primaryTicket.detail.solution || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="知识 ID">
                      {{ primaryTicket.detail.solution_kb_id || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="会话记录">
                      {{ primaryTicket.detail.conversation || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="扩展属性">
                      <pre class="voice-code">{{ primaryTicket.detail.ext_prop || '—' }}</pre>
                    </el-descriptions-item>
                  </el-descriptions>
                </div>
              </template>
            </el-tab-pane>

            <el-tab-pane label="通话与转写" name="call">
              <div class="voice-section">
                <div class="voice-section-title">录音元数据</div>
                <el-descriptions v-if="hasRecording" :column="2" border size="small">
                  <el-descriptions-item label="录音 ID">
                    <span class="text-mono">{{ recording.id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="Call ID">
                    <span class="text-mono">{{ recording.call_id || payload.call_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="时长">
                    {{ durationText(recording.duration_seconds) }}
                  </el-descriptions-item>
                  <el-descriptions-item label="录音地址">
                    <el-link
                      v-if="recording.url"
                      type="primary"
                      :href="recording.url"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {{ recording.url }}
                    </el-link>
                    <span v-else>—</span>
                  </el-descriptions-item>
                </el-descriptions>
                <el-empty v-else description="无录音" :image-size="70" />
              </div>

              <div class="voice-section">
                <div class="voice-section-title">通话记录</div>
                <el-descriptions v-if="hasCallRecord" :column="2" border size="small">
                  <el-descriptions-item label="外部通话 ID">
                    <span class="text-mono">{{ callRecord.external_call_id || '—' }}</span>
                  </el-descriptions-item>
                  <el-descriptions-item label="座席">{{ callRecord.agent_name || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="渠道">{{ callRecord.channel || '—' }}</el-descriptions-item>
                  <el-descriptions-item label="时长">
                    {{ durationText(callRecord.duration_seconds) }}
                  </el-descriptions-item>
                </el-descriptions>
                <el-empty v-else description="无通话记录" :image-size="70" />
              </div>

              <div class="voice-section">
                <div class="voice-section-title">转写片段（{{ transcriptSegments.length }}）</div>
                <div v-if="transcriptSegments.length" class="voice-transcript">
                  <div
                    v-for="(seg, index) in transcriptSegments"
                    :key="seg.id || index"
                    class="voice-transcript__item"
                  >
                    <div class="voice-transcript__head">
                      <el-tag size="small" effect="light" :type="seg.speaker === '座席' ? 'primary' : 'info'">
                        {{ seg.speaker || '未知说话人' }}
                      </el-tag>
                      <span class="voice-transcript__time">{{ seg.time_label || '—' }}</span>
                      <span v-if="segmentTimeRange(seg)" class="text-secondary">{{ segmentTimeRange(seg) }}</span>
                    </div>
                    <p class="voice-transcript__text">{{ seg.text || '—' }}</p>
                  </div>
                </div>
                <el-empty v-else description="无转写片段" :image-size="70" />
              </div>
            </el-tab-pane>
          </el-tabs>

          <el-collapse v-model="rawPanels" class="voice-raw">
            <el-collapse-item title="原始 Report（JSON）" name="raw">
              <JsonViewer
                :data="detail.payload"
                title="payload（完整 Report）"
                placeholder="无原始 Report"
                max-height="420px"
              />
            </el-collapse-item>
          </el-collapse>
        </template>

        <template v-else-if="!detailLoading">
          <el-alert v-if="detailError" type="error" :closable="false" show-icon :title="detailError" />
          <el-empty :description="detailError ? '报告详情加载失败' : '未获取到报告详情'" :image-size="90" />
        </template>
      </div>
    </el-drawer>

    <ReviewCreateDialog
      v-model="reviewDialogVisible"
      :prefill-job-id="reviewPrefill.jobId"
      :prefill-result-id="reviewPrefill.resultId"
      :prefill-rule-id="reviewPrefill.ruleId"
      :prefill-review-type="reviewPrefill.reviewType"
      :context-summary="reviewPrefill.context"
    />
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

import { getVoiceQcReportDetail, getVoiceQcReportList } from '@/api/module_voice/qcReport'
import JsonViewer from '@/components/common/JsonViewer.vue'
import SectionCard from '@/components/common/SectionCard.vue'
import {
  VoiceConsistencyStatusMeta,
  VoiceGradeMeta,
  VoiceGradeOptions,
  VoicePerformanceLabel,
  VoiceReviewType,
  VoiceRiskLevelMeta,
  VoiceRuleStatusMeta,
  VoiceScoringStatus,
} from '@/enums/voice'
import { useTable } from '@/hooks/useTable'
import { prettyJson } from '@/utils/format'
import { formatWallClock, resolveVoiceTagMeta } from '@/utils/voice'

import ReviewCreateDialog from '../components/ReviewCreateDialog.vue'

defineOptions({ name: 'VoiceQcReportView' })

const EVIDENCE_SOURCE_LABELS = {
  audio: '录音证据',
  ticket_field: '工单字段',
  knowledge: '知识证据',
}

// ── 列表筛选 ────────────────────────────────────────────────────────────
const defaultQuery = { bus_team_id: '', final_grade: '', interaction_id: '' }
const createdRange = ref([])

/** 去掉空值再下发；时间范围按 BaseQueryParam.created_time 数组传参 */
function buildReportParams(params) {
  const merged = { page_no: params.page_no, page_size: params.page_size }
  const teamId = String(params.bus_team_id ?? '').trim()
  if (teamId) merged.bus_team_id = Number(teamId)
  const finalGrade = String(params.final_grade ?? '').trim()
  if (finalGrade) merged.final_grade = finalGrade
  const interactionId = String(params.interaction_id ?? '').trim()
  if (interactionId) merged.interaction_id = interactionId
  if (Array.isArray(createdRange.value) && createdRange.value.length === 2) {
    merged.created_time = createdRange.value
  }
  return merged
}

const { loading, list, total, pagination, query, search, reset, handlePageChange, handleSizeChange } = useTable(
  (params) => getVoiceQcReportList(buildReportParams(params)),
  { defaultQuery: { ...defaultQuery } },
)

/** 业务团队只允许数字输入 */
function handleTeamIdInput(value) {
  query.bus_team_id = String(value ?? '').replace(/\D/g, '')
}

function handleReset() {
  createdRange.value = []
  reset()
}

function rowScoreText(row) {
  if (row.scoring_status === VoiceScoringStatus.NOT_SCORED) return '—'
  return formatNullable(row.total_score)
}

function rowGradeMeta(row) {
  return resolveVoiceTagMeta(VoiceGradeMeta, row.final_grade)
}

function rowPerformanceText(row) {
  if (row.performance_label) return row.performance_label
  return row.counts_for_performance ? VoicePerformanceLabel.COUNTED : VoicePerformanceLabel.EXCLUDED
}

function rowPerformanceType(row) {
  return row.counts_for_performance ? 'success' : 'info'
}

// ── 报告详情抽屉 ────────────────────────────────────────────────────────
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const detailError = ref('')
const activeTab = ref('overview')
const rawPanels = ref([])
let detailRequestSeq = 0

const payload = computed(() => detail.value?.payload || {})
const summary = computed(() => detail.value?.summary || {})
const scoring = computed(() => detail.value?.scoring || {})
const workOrder = computed(() => detail.value?.work_order || {})
const workOrderDetail = computed(() => detail.value?.work_order_detail || {})
const relatedTickets = computed(() => detail.value?.related_tickets || [])
const primaryTicket = computed(() => workOrderDetail.value.primary_ticket || null)
const interaction = computed(() => workOrderDetail.value.interaction || {})
const hasPrimaryTicket = computed(() => Boolean(primaryTicket.value))
const noSubticket = computed(() => !hasPrimaryTicket.value)
const ruleResults = computed(() => payload.value.rule_results || [])
const categoryResults = computed(() => payload.value.category_results || [])
const consistencyChecks = computed(() => payload.value.consistency_checks || [])
const transcriptSegments = computed(() => payload.value.transcript_segments || [])
const recording = computed(() => payload.value.recording || {})
const callRecord = computed(() => payload.value.call_record || {})
const hasRecording = computed(() => Object.keys(recording.value).length > 0)
const hasCallRecord = computed(() => Object.keys(callRecord.value).length > 0)
const knowledgeConsistency = computed(() => scoring.value.knowledge_consistency || null)
const ticketConsistency = computed(() => scoring.value.ticket_consistency || null)
const risks = computed(() => scoring.value.risks || [])
const isNotScored = computed(
  () =>
    detail.value?.scoring_status === VoiceScoringStatus.NOT_SCORED ||
    scoring.value.status === VoiceScoringStatus.NOT_SCORED,
)
const totalScoreText = computed(() => {
  if (!detail.value || isNotScored.value) return '—'
  const value = detail.value.total_score ?? scoring.value.total_score
  return formatNullable(value)
})
const aiScoreText = computed(() => {
  if (!detail.value || isNotScored.value) return '—'
  return formatNullable(scoring.value.ai_score)
})
const gradeMeta = computed(() => resolveVoiceTagMeta(VoiceGradeMeta, detail.value?.final_grade))
const performanceText = computed(() => {
  if (detail.value?.performance_label) return detail.value.performance_label
  return detail.value?.counts_for_performance ? VoicePerformanceLabel.COUNTED : VoicePerformanceLabel.EXCLUDED
})
const performanceTagType = computed(() => (detail.value?.counts_for_performance ? 'success' : 'info'))

function formatNullable(value) {
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

function booleanText(value) {
  if (value === null || value === undefined) return '—'
  return value ? '是' : '否'
}

function ruleStatusMeta(value) {
  return resolveVoiceTagMeta(VoiceRuleStatusMeta, value)
}

function consistencyMeta(value) {
  return resolveVoiceTagMeta(VoiceConsistencyStatusMeta, value)
}

function riskLevelMeta(value) {
  return resolveVoiceTagMeta(VoiceRiskLevelMeta, value)
}

function evidenceSourceLabel(sourceType) {
  if (!sourceType) return '未知证据'
  return EVIDENCE_SOURCE_LABELS[sourceType] || String(sourceType)
}

function consistencyScopeLabel(scope) {
  if (scope === 'knowledge') return '知识'
  if (scope === 'ticket') return '工单'
  return scope || '—'
}

function categoryPath(ticket) {
  const parts = [ticket.category1, ticket.category2, ticket.category3, ticket.category4].filter(
    (item) => item !== null && item !== undefined && item !== '',
  )
  return parts.length ? parts.join(' / ') : '—'
}

function durationText(seconds) {
  if (seconds === null || seconds === undefined || seconds === '') return '—'
  return `${seconds} 秒`
}

function segmentTimeRange(seg) {
  if (seg.started_at_seconds === null || seg.started_at_seconds === undefined) return ''
  if (seg.ended_at_seconds === null || seg.ended_at_seconds === undefined) {
    return `${seg.started_at_seconds}s`
  }
  return `${seg.started_at_seconds}s – ${seg.ended_at_seconds}s`
}

async function openDetail(row) {
  const seq = ++detailRequestSeq
  detailVisible.value = true
  detail.value = null
  detailError.value = ''
  activeTab.value = 'overview'
  rawPanels.value = []
  detailLoading.value = true
  try {
    const data = await getVoiceQcReportDetail(row.report_id)
    if (seq !== detailRequestSeq) return
    detail.value = data
  } catch (error) {
    if (seq !== detailRequestSeq) return
    detailError.value = error?.message || '获取报告详情失败'
  } finally {
    if (seq === detailRequestSeq) detailLoading.value = false
  }
}

// ── 发起复核（整单 / 规则行共用对话框） ────────────────────────────────
const reviewDialogVisible = ref(false)
const reviewPrefill = ref({
  jobId: '',
  resultId: '',
  ruleId: '',
  reviewType: '',
  context: null,
})

function passedText(value) {
  if (value === null || value === undefined) return '—'
  return value ? '通过' : '未通过'
}

function openWholeAppeal() {
  if (!detail.value) return
  const report = detail.value
  reviewPrefill.value = {
    jobId: report.job_id || '',
    resultId: report.result_id || '',
    ruleId: '',
    reviewType: VoiceReviewType.APPEAL,
    context: {
      title: '整单摘要（只读预览）',
      fields: [
        { label: '报告 ID', value: report.report_id || '—' },
        { label: '任务 ID', value: report.job_id || '—' },
        { label: '判定结果 ID', value: report.result_id || '—' },
        { label: 'Interaction ID', value: report.interaction_id || '—' },
        { label: '总分', value: totalScoreText.value },
        { label: '最终等级', value: gradeMeta.value.label },
        { label: '绩效口径', value: performanceText.value },
      ],
      raw: { summary: report.summary, scoring: report.scoring },
    },
  }
  reviewDialogVisible.value = true
}

function openRuleReview(row, reviewType) {
  if (!detail.value) return
  const report = detail.value
  const isCorrection = reviewType === VoiceReviewType.CORRECTION
  reviewPrefill.value = {
    jobId: report.job_id || '',
    resultId: report.result_id || '',
    ruleId: row.rule_id || '',
    reviewType,
    context: {
      title: isCorrection ? '规则判定上下文（修正，只读预览）' : '规则判定上下文（申诉，只读预览）',
      fields: [
        { label: '规则 ID', value: row.rule_id || '—' },
        { label: '分类 ID', value: row.category_id || '—' },
        { label: '判定状态', value: ruleStatusMeta(row.status).label },
        { label: '实际得分', value: formatNullable(row.awarded_score) },
        { label: '通过', value: passedText(row.passed) },
        { label: '判定说明', value: row.reason || '—' },
      ],
      raw: row,
    },
  }
  reviewDialogVisible.value = true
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

.voice-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.voice-metric {
  @include flex($justify: space-between, $align: center);
  padding: 12px 14px;
  border: 1px solid var(--app-border-color);
  border-radius: 10px;
  background: var(--app-bg);

  &__label {
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__value {
    font-size: 20px;
    font-weight: 600;
    color: var(--app-text-primary);
  }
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

.voice-paragraph {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--app-text-regular);
  white-space: pre-wrap;
  word-break: break-word;
}

.voice-tab-alert {
  margin-bottom: 12px;
}

.voice-tab-hint {
  margin: 0 0 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text-secondary);
}

.voice-consistency {
  @include flex($direction: column, $align: stretch, $gap: 8px);

  &__item {
    @include flex($align: center, $gap: 8px);
    flex-wrap: wrap;
    font-size: 13px;
  }

  &__label {
    font-weight: 600;
    color: var(--app-text-regular);
  }
}

.voice-risks {
  @include flex($align: center, $gap: 10px);
  flex-wrap: wrap;
}

.voice-risk {
  @include flex($inline: true, $align: center, $gap: 6px);
  padding: 4px 10px;
  border: 1px solid var(--app-border-color);
  border-radius: 999px;
  font-size: 12px;

  &__name {
    color: var(--app-text-primary);
  }
}

.voice-detail__actions {
  @include flex($align: center, $gap: 10px);
  margin-top: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--app-border-color);
}

.voice-detail__action-hint {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.voice-category-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}

.voice-category-card {
  padding: 12px 14px;
  border: 1px solid var(--app-border-color);
  border-radius: 10px;
  background: var(--app-bg);

  &__head {
    @include flex($justify: space-between, $align: center, $gap: 8px);
  }

  &__id {
    font-weight: 600;
    color: var(--app-text-primary);
    word-break: break-all;
  }

  &__meta {
    @include flex($align: center, $gap: 14px);
    flex-wrap: wrap;
    margin-top: 8px;
    font-size: 12px;
    color: var(--app-text-regular);
  }

  &__reason {
    margin: 8px 0 0;
    font-size: 12px;
    line-height: 1.6;
    color: var(--app-text-secondary);
    word-break: break-word;
  }
}

.voice-rule-expand {
  padding: 4px 12px 8px;

  &__reason {
    margin: 0 0 10px;
    font-size: 13px;
    line-height: 1.7;
    color: var(--app-text-regular);
    white-space: pre-wrap;
    word-break: break-word;
  }
}

.voice-evidence {
  padding: 10px 12px;
  border: 1px solid var(--app-border-color);
  border-radius: 8px;
  background: var(--app-bg);

  & + & {
    margin-top: 8px;
  }

  &__head {
    @include flex($align: center, $gap: 8px);
    margin-bottom: 6px;
  }

  &__time {
    font-size: 12px;
    color: var(--app-text-secondary);
  }

  &__body {
    @include flex($direction: column, $align: stretch, $gap: 6px);
    font-size: 13px;
  }

  &__text {
    margin: 0;
    line-height: 1.7;
    color: var(--app-text-regular);
    white-space: pre-wrap;
    word-break: break-word;
  }

  &__transcript {
    margin: 0;
    padding: 8px 10px;
    border-radius: 6px;
    background: rgba(120, 140, 175, 0.08);
    font-size: 12px;
    line-height: 1.7;
    white-space: pre-wrap;
    word-break: break-word;
  }

  &__json {
    margin: 0;
    font-size: 12px;
    line-height: 1.6;
    white-space: pre-wrap;
    word-break: break-all;
  }

  &__kv {
    @include flex($align: flex-start, $gap: 8px);
    font-size: 12px;
    color: var(--app-text-regular);
    word-break: break-word;
  }
}

.voice-expand-json {
  padding: 4px 12px 8px;
}

.voice-transcript {
  @include flex($direction: column, $align: stretch, $gap: 8px);

  &__item {
    padding: 10px 12px;
    border: 1px solid var(--app-border-color);
    border-radius: 8px;
    background: var(--app-bg);
  }

  &__head {
    @include flex($align: center, $gap: 8px);
    flex-wrap: wrap;
    margin-bottom: 6px;
  }

  &__time {
    font-size: 12px;
    font-weight: 600;
    color: var(--app-text-secondary);
  }

  &__text {
    margin: 0;
    font-size: 13px;
    line-height: 1.7;
    color: var(--app-text-regular);
    white-space: pre-wrap;
    word-break: break-word;
  }
}

.voice-code {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}

.voice-raw {
  margin-top: 8px;
}
</style>

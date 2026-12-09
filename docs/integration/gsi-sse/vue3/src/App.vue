<script setup lang="ts">
import { computed, ref } from 'vue'
import { useChatStream, type CitationEntry } from './composables/useChatStream'
import AnswerBody from './components/AnswerBody.vue'
import CitationList from './components/CitationList.vue'

const question = ref('')
const { phase, hits, answer, citations, error, operationId, streaming, ask, recover, stop } =
  useChatStream()

const stageText = computed(() => {
  switch (phase.value) {
    case 'retrieving':
      return '正在检索资料…'
    case 'retrieved':
      return `检索完成：命中 ${hits.value ?? 0} 条候选，正在组织回答…`
    case 'generating':
      return '正在生成回答…'
    case 'done':
      return '回答完成'
    case 'error':
      return '本次回答失败'
    default:
      return ''
  }
})

function submit() {
  if (!question.value.trim() || streaming.value) return
  void ask(question.value)
}

function openPreview(citation: CitationEntry) {
  // preview_url 是 AI 侧相对路径 /kb/...；BFF 挂载在 /api/kb/... 下
  window.open(`/api${citation.preview_url}`, '_blank', 'noopener')
}
</script>

<template>
  <main class="page">
    <h1>GSI 流式问答样例</h1>
    <p class="hint">前端 → GSI BFF（SSE 转发）→ 服务大脑 AI。浏览器不持签名密钥。</p>

    <form class="ask" @submit.prevent="submit">
      <input v-model="question" placeholder="输入问题，例如：年休假怎么计算？" :disabled="streaming" />
      <button type="submit" :disabled="streaming || !question.trim()">提问</button>
      <button v-if="streaming" type="button" class="secondary" @click="stop">停止</button>
    </form>

    <div v-if="stageText" class="stage" :class="phase">{{ stageText }}</div>

    <div v-if="error" class="error">
      <strong>{{ error.code }}</strong>
      <span>{{ error.message }}</span>
      <button v-if="operationId && !streaming" type="button" class="secondary" @click="recover">
        恢复上次回答
      </button>
    </div>

    <AnswerBody v-if="answer" :answer="answer" :citations="citations" @preview="openPreview" />
    <CitationList :citations="citations" @preview="openPreview" />
  </main>
</template>

<style scoped>
.page {
  max-width: 760px;
  margin: 40px auto;
  padding: 0 16px;
}

h1 {
  font-size: 20px;
  margin: 0 0 6px;
}

.hint {
  margin: 0 0 20px;
  color: #6b7280;
  font-size: 13px;
}

.ask {
  display: flex;
  gap: 8px;
}

.ask input {
  flex: 1;
  padding: 10px 12px;
  border: 1px solid #d1d5db;
  border-radius: 8px;
  font-size: 14px;
}

button {
  padding: 10px 18px;
  border: none;
  border-radius: 8px;
  background: #4f46e5;
  color: #fff;
  font-size: 14px;
  cursor: pointer;
}

button:disabled {
  background: #c7d2fe;
  cursor: not-allowed;
}

button.secondary {
  background: #e5e7eb;
  color: #374151;
}

.stage {
  margin-top: 16px;
  font-size: 13px;
  color: #4b5563;
}

.stage.retrieving,
.stage.retrieved,
.stage.generating {
  color: #1d4ed8;
}

.stage.done {
  color: #15803d;
}

.stage.error {
  color: #b91c1c;
}

.error {
  margin-top: 16px;
  padding: 12px;
  border: 1px solid #fecaca;
  background: #fef2f2;
  border-radius: 8px;
  display: flex;
  gap: 10px;
  align-items: center;
  font-size: 13px;
  color: #991b1b;
}

.error button {
  margin-left: auto;
  padding: 6px 12px;
  font-size: 12px;
}
</style>

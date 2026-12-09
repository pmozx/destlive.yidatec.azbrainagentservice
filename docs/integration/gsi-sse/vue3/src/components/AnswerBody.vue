<script setup lang="ts">
import { computed } from 'vue'
import type { CitationEntry } from '../composables/useChatStream'

const props = defineProps<{ answer: string; citations: CitationEntry[] }>()
const emit = defineEmits<{ (e: 'preview', citation: CitationEntry): void }>()

const byIndex = computed(() => new Map(props.citations.map((item) => [item.index, item])))

/** 只按 `[n]` 切分文本，命中引用列表才变成锚点；不用 v-html。 */
const segments = computed(() =>
  props.answer.split(/(\[\d+\])/g).map((text) => {
    const matched = /^\[(\d+)\]$/.exec(text)
    return {
      text,
      citation: matched ? (byIndex.value.get(Number(matched[1])) ?? null) : null,
    }
  }),
)
</script>

<template>
  <div class="answer">
    <template v-for="(segment, i) in segments" :key="i">
      <button
        v-if="segment.citation"
        class="cite-anchor"
        :title="segment.citation.title"
        @click="emit('preview', segment.citation)"
      >
        {{ segment.text }}
      </button>
      <span v-else>{{ segment.text }}</span>
    </template>
  </div>
</template>

<style scoped>
.answer {
  white-space: pre-wrap;
  line-height: 1.75;
  font-size: 15px;
}

.cite-anchor {
  border: none;
  background: #eef2ff;
  color: #4338ca;
  border-radius: 4px;
  padding: 0 3px;
  margin: 0 1px;
  font-size: 12px;
  vertical-align: super;
  cursor: pointer;
}

.cite-anchor:hover {
  background: #e0e7ff;
}
</style>

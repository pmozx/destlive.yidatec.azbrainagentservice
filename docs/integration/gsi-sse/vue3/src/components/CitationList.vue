<script setup lang="ts">
import type { CitationEntry } from '../composables/useChatStream'

defineProps<{ citations: CitationEntry[] }>()
const emit = defineEmits<{ (e: 'preview', citation: CitationEntry): void }>()
</script>

<template>
  <section v-if="citations.length" class="citations">
    <h3>引用（{{ citations.length }} 条）</h3>
    <ol>
      <li v-for="item in citations" :key="item.index">
        <a href="javascript:void 0" @click="emit('preview', item)">
          <strong>{{ item.title || `引用 ${item.index}` }}</strong>
        </a>
        <span class="page">第 {{ item.page }} 页</span>
        <p v-if="item.summary" class="summary">{{ item.summary }}</p>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.citations {
  margin-top: 20px;
  border-top: 1px solid #e5e7eb;
  padding-top: 12px;
}

h3 {
  font-size: 14px;
  margin: 0 0 8px;
  color: #374151;
}

ol {
  margin: 0;
  padding-left: 20px;
}

li {
  margin-bottom: 10px;
  font-size: 14px;
}

a {
  color: #1d4ed8;
  text-decoration: none;
}

a:hover {
  text-decoration: underline;
}

.page {
  margin-left: 8px;
  color: #6b7280;
  font-size: 12px;
}

.summary {
  margin: 4px 0 0;
  color: #4b5563;
  font-size: 13px;
  line-height: 1.5;
}
</style>

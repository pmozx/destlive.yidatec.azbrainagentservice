<template>
  <div class="pdf-preview">
    <div class="pdf-preview__toolbar">
      <el-button-group size="small">
        <el-button :disabled="!ready || pageNo <= 1" @click="go(-1)">上一页</el-button>
        <el-button :disabled="!ready || pageNo >= pageCount" @click="go(1)">下一页</el-button>
      </el-button-group>
      <span class="pdf-preview__pager">{{ pageCount ? `${pageNo} / ${pageCount}` : '- / -' }}</span>
      <el-button-group size="small">
        <el-button :disabled="!ready || zoom <= 0.5" @click="changeZoom(-0.2)">缩小</el-button>
        <el-button :disabled="!ready || zoom >= 3" @click="changeZoom(0.2)">放大</el-button>
        <el-button :disabled="!ready" @click="resetZoom">适应宽度</el-button>
      </el-button-group>
      <span class="pdf-preview__spacer" />
      <el-button link type="primary" size="small" :disabled="!src" @click="openExternal">在新窗口打开</el-button>
    </div>

    <div ref="viewportRef" v-loading="loading" class="pdf-preview__viewport">
      <canvas v-show="!error" ref="canvasRef" class="pdf-preview__canvas" />
      <div v-if="error" class="pdf-preview__error">
        <el-empty :description="error" :image-size="70">
          <el-button size="small" @click="openExternal">在新窗口打开</el-button>
          <el-button size="small" type="primary" @click="reload">重试</el-button>
        </el-empty>
      </div>
    </div>
  </div>
</template>

<script setup>
import * as pdfjsLib from 'pdfjs-dist'
import workerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

defineOptions({ name: 'PdfPreview' })

pdfjsLib.GlobalWorkerOptions.workerSrc = workerSrc

const props = defineProps({
  /** PDF 预签名地址（对象存储直连；桶需允许 GET 跨域，否则用「在新窗口打开」兜底） */
  src: { type: String, default: '' },
  /** 打开时要定位到的页码（1 起） */
  initialPage: { type: Number, default: 1 },
})

const viewportRef = ref()
const canvasRef = ref()
const loading = ref(false)
const ready = ref(false)
const error = ref('')
const pageNo = ref(1)
const pageCount = ref(0)
const zoom = ref(1)

let loadingTask = null
let pdf = null
let renderTask = null
let loadToken = 0
let renderToken = 0

function clampPage(value) {
  return Math.min(Math.max(1, Number(value) || 1), Math.max(1, pageCount.value))
}

/** 当前页按容器宽度自适应，再乘以手动缩放倍率：大页不会横向溢出，缩小时仍能看全 */
async function renderPage() {
  if (!pdf || !canvasRef.value) return
  const token = ++renderToken
  const page = await pdf.getPage(clampPage(pageNo.value))
  if (token !== renderToken) return

  const base = page.getViewport({ scale: 1 })
  const available = Math.max(320, (viewportRef.value?.clientWidth || 900) - 28)
  const fit = Math.min(1.8, Math.max(0.2, available / base.width))
  const viewport = page.getViewport({ scale: fit * zoom.value })

  const dpr = window.devicePixelRatio || 1
  const canvas = canvasRef.value
  canvas.width = Math.floor(viewport.width * dpr)
  canvas.height = Math.floor(viewport.height * dpr)
  canvas.style.width = `${Math.floor(viewport.width)}px`
  canvas.style.height = `${Math.floor(viewport.height)}px`

  renderTask?.cancel()
  renderTask = page.render({
    canvasContext: canvas.getContext('2d'),
    viewport,
    transform: dpr === 1 ? undefined : [dpr, 0, 0, dpr, 0, 0],
  })
  try {
    await renderTask.promise
  } catch (err) {
    // 翻页/改缩放会主动 cancel 上一帧，属于预期中断，不当作错误
    if (err?.name !== 'RenderingCancelledException') throw err
  }
}

async function loadPdf() {
  await cleanup()
  error.value = ''
  ready.value = false
  pageCount.value = 0
  pageNo.value = 1
  if (!props.src) {
    error.value = '没有可预览的 PDF 地址'
    return
  }

  loading.value = true
  const token = ++loadToken
  try {
    loadingTask = pdfjsLib.getDocument({ url: props.src })
    pdf = await loadingTask.promise
    if (token !== loadToken) return
    pageCount.value = pdf.numPages
    pageNo.value = clampPage(props.initialPage)
    ready.value = true
    await nextTick()
    await renderPage()
  } catch (err) {
    if (token !== loadToken) return
    error.value = `PDF 加载失败：${err?.message || err}`
  } finally {
    if (token === loadToken) loading.value = false
  }
}

async function cleanup() {
  loadToken += 1
  renderToken += 1
  renderTask?.cancel()
  renderTask = null
  try {
    await loadingTask?.destroy()
  } catch {
    // 已销毁的 loadingTask 再 destroy 会抛错，忽略即可
  }
  loadingTask = null
  pdf?.destroy()
  pdf = null
  ready.value = false
}

function go(step) {
  const target = clampPage(pageNo.value + step)
  if (target === pageNo.value) return
  pageNo.value = target
}

function changeZoom(delta) {
  zoom.value = Math.min(3, Math.max(0.5, Number((zoom.value + delta).toFixed(1))))
}

function resetZoom() {
  zoom.value = 1
}

function openExternal() {
  if (props.src) window.open(props.src, '_blank', 'noopener')
}

function reload() {
  loadPdf()
}

watch(
  () => props.src,
  () => loadPdf(),
  { immediate: true },
)

watch([pageNo, zoom], async () => {
  if (!ready.value || error.value) return
  try {
    await renderPage()
  } catch (err) {
    error.value = `页面渲染失败：${err?.message || err}`
  }
})

onBeforeUnmount(() => {
  cleanup()
})
</script>

<style scoped lang="scss">
.pdf-preview {
  @include flex($direction: column, $align: stretch);
  height: 100%;
  min-height: 0;

  &__toolbar {
    @include flex($gap: 10px);
    flex: none;
    padding-bottom: 10px;
    border-bottom: 1px solid var(--app-border-color);
  }

  &__pager {
    font-size: 12px;
    color: var(--app-text-secondary);
    white-space: nowrap;
  }

  &__spacer {
    flex: 1;
  }

  &__viewport {
    @include flex(center, flex-start, 0);
    flex: 1;
    min-height: 0;
    margin-top: 10px;
    overflow: auto;
    border: 1px solid var(--app-border-color);
    border-radius: var(--app-radius-sm);
    background-color: var(--app-tint-bg);
  }

  &__canvas {
    display: block;
    margin: 0 auto;
    box-shadow: 0 2px 12px rgba(20, 30, 60, 0.16);
    background-color: #fff;
  }

  &__error {
    @include flex(center, center);
    width: 100%;
    min-height: 320px;
  }
}
</style>

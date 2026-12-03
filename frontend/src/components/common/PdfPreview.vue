<template>
  <div class="pdf-preview">
    <div class="pdf-preview__toolbar">
      <span class="pdf-preview__pager">{{ pageCount ? `${pageNo} / ${pageCount}` : '- / -' }}</span>
      <span class="pdf-preview__spacer" />
      <el-button link type="primary" size="small" :disabled="!src" @click="openExternal">在新窗口打开</el-button>
    </div>

    <div v-if="error" class="pdf-preview__error">
      <el-empty :description="error" :image-size="70">
        <el-button size="small" @click="openExternal">在新窗口打开</el-button>
        <el-button size="small" type="primary" @click="reload">重试</el-button>
      </el-empty>
    </div>

    <!-- PDFViewer 只认「绝对定位的 DIV 容器 + 其内的 DIV 画布层」，页面由它自己插入 -->
    <div v-else ref="containerRef" v-loading="loading" class="pdf-preview__container">
      <div ref="viewerRef" class="pdfViewer" />
    </div>
  </div>
</template>

<script setup>
import * as pdfjsLib from 'pdfjs-dist'
import workerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { EventBus, PDFFindController, PDFLinkService, PDFViewer } from 'pdfjs-dist/web/pdf_viewer.mjs'
import 'pdfjs-dist/web/pdf_viewer.css'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

defineOptions({ name: 'PdfPreview' })

pdfjsLib.GlobalWorkerOptions.workerSrc = workerSrc

const props = defineProps({
  /** PDF 地址：后端同源代理路径（pdf.js 直读对象存储会被桶的 CORS 拦下） */
  src: { type: String, default: '' },
  /** 打开时要定位到的页码（1 起） */
  initialPage: { type: Number, default: 1 },
})

// Ctrl/⌘ + 滚轮（含触控板捏合）的缩放区间：与常见 PDF 阅读器同量级，够看清也够看全貌
const MIN_SCALE = 0.2
const MAX_SCALE = 5

const containerRef = ref()
const viewerRef = ref()
const loading = ref(false)
const error = ref('')
const pageNo = ref(1)
const pageCount = ref(0)

let loadingTask = null
let pdf = null
let viewer = null
let eventBus = null
let linkService = null
let findController = null
let loadToken = 0
let abort = null

function clampPage(value) {
  return Math.min(Math.max(1, Number(value) || 1), Math.max(1, pageCount.value || 1))
}

/**
 * 滚轮缩放。
 * pdf.js 的组件包不含官方演示页的工具栏，缩放按钮本次按计划不再自绘；
 * 但「Ctrl + 滚轮 / 触控板捏合」是浏览器通用手势，绑在容器上即可，不算新增控件。
 */
function onWheel(event) {
  if ((!event.ctrlKey && !event.metaKey) || !viewer) return
  event.preventDefault()
  const factor = event.deltaY < 0 ? 1.1 : 1 / 1.1
  const next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, viewer.currentScale * factor))
  viewer.currentScale = next
}

/** 卸掉上一份文档：预览器与链接服务都要清空引用，否则 worker 与页面位图留在内存里 */
async function teardown() {
  loadToken += 1
  abort?.abort()
  abort = null
  containerRef.value?.removeEventListener('wheel', onWheel)
  viewer?.setDocument(null)
  linkService?.setDocument(null)
  try {
    await loadingTask?.destroy()
  } catch {
    // 已销毁的 loadingTask 再 destroy 会抛错，忽略即可
  }
  loadingTask = null
  pdf = null
  viewer = null
  linkService = null
  findController = null
  eventBus = null
}

async function loadPdf() {
  await teardown()
  const token = ++loadToken
  error.value = ''
  pageCount.value = 0
  pageNo.value = 1
  if (!props.src) {
    error.value = '没有可预览的 PDF 地址'
    return
  }

  loading.value = true
  // 上一次失败时容器被 v-if 摘掉，等它重新挂上再建预览器
  await nextTick()
  try {
    eventBus = new EventBus()
    linkService = new PDFLinkService({ eventBus })
    findController = new PDFFindController({ linkService, eventBus })
    viewer = new PDFViewer({
      container: containerRef.value,
      viewer: viewerRef.value,
      eventBus,
      linkService,
      findController,
    })
    linkService.setViewer(viewer)
    abort = new AbortController()
    // 页码回显跟随 pdf.js 的当前页；翻页由滚动驱动，不再由本组件记账
    eventBus.on(
      'pagechange',
      (evt) => {
        if (token === loadToken) pageNo.value = evt.pageNumber
      },
      { signal: abort.signal },
    )
    // 定位到传入页要等页面建好：setDocument 之后立刻设会被 pdf.js 忽略
    eventBus.on(
      'pagesloaded',
      (evt) => {
        if (token !== loadToken) return
        pageCount.value = evt.pagesCount
        viewer.currentPageNumber = clampPage(props.initialPage)
      },
      { signal: abort.signal },
    )
    containerRef.value.addEventListener('wheel', onWheel, { passive: false })

    loadingTask = pdfjsLib.getDocument({ url: props.src })
    pdf = await loadingTask.promise
    if (token !== loadToken) return
    viewer.setDocument(pdf)
    linkService.setDocument(pdf, null)
    // 首页按容器宽度铺开：A4 竖页在 1080px 弹窗里不会溢出，也不会小到看不清
    viewer.currentScaleValue = 'page-width'
    loading.value = false
  } catch (err) {
    if (token !== loadToken) return
    error.value = `PDF 加载失败：${err?.message || err}`
    loading.value = false
  }
}

function openExternal() {
  if (props.src) window.open(props.src, '_blank', 'noopener')
}

function reload() {
  loadPdf()
}

onMounted(() => {
  // 调用方一般用 v-if 控制挂载，src 在挂载时就已就绪；后面的切换由 watch 负责
  loadPdf()
})

onBeforeUnmount(() => {
  teardown()
})

watch(
  () => props.src,
  () => loadPdf(),
)
</script>

<style scoped lang="scss">
.pdf-preview {
  @include flex($direction: column, $align: stretch);
  position: relative;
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

  // pdf.js 要求滚动容器绝对定位（见 PDFViewer 构造校验），故外层负责排版、这里负责滚动
  &__container {
    position: absolute;
    inset: 10px 0 0;
    overflow: auto;
    border: 1px solid var(--app-border-color);
    border-radius: var(--app-radius-sm);
    background-color: var(--app-tint-bg);
  }

  &__error {
    @include flex(center, center);
    width: 100%;
    min-height: 320px;
  }
}
</style>

<style lang="scss">
/* 非 scoped：需与 pdf_viewer.css 的全局声明正面对靶。
 * 它在 :root 上写了 color-scheme: light dark，会让整个控制台的滑动条与页面底色
 * 跟随系统深色偏好；本项目的深色主题由 html.dark 自己管，这里把全局声明收回，
 * 只让预览容器自己用 pdf.js 的那套 light/dark。选择器多一层 html 是为了压过后者的 :root。 */
html:root {
  color-scheme: normal;
}

.pdf-preview__container {
  color-scheme: light dark;
}
</style>

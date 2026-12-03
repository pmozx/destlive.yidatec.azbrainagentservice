<template>
  <div class="pdf-preview">
    <!-- 轻量工具条：只放读文档最常用的几项，不做完整工具栏 -->
    <div class="pdf-toolbar">
      <button
        type="button"
        class="pdf-tool"
        :class="{ 'is-active': sidebarOpen }"
        :title="sidebarOpen ? '隐藏侧栏' : '显示侧栏'"
        @click="toggleSidebar"
      >
        <el-icon><Menu /></el-icon>
      </button>

      <span class="pdf-toolbar__divider" />

      <button type="button" class="pdf-tool" title="上一页" :disabled="!ready || pageNo <= 1" @click="goToPage(pageNo - 1)">
        <el-icon><ArrowLeft /></el-icon>
      </button>
      <input
        v-model="pageInput"
        class="pdf-toolbar__page"
        inputmode="numeric"
        title="页码"
        :disabled="!ready"
        @keydown.enter.prevent="commitPage"
        @blur="commitPage"
      />
      <span class="pdf-toolbar__text">/ {{ pageCount || '-' }}</span>
      <button
        type="button"
        class="pdf-tool"
        title="下一页"
        :disabled="!ready || pageNo >= pageCount"
        @click="goToPage(pageNo + 1)"
      >
        <el-icon><ArrowRight /></el-icon>
      </button>

      <span class="pdf-toolbar__divider" />

      <button type="button" class="pdf-tool" title="缩小" :disabled="!ready" @click="zoomBy(1 / 1.1)">
        <el-icon><ZoomOut /></el-icon>
      </button>
      <span class="pdf-toolbar__percent">{{ scalePercent }}%</span>
      <button type="button" class="pdf-tool" title="放大" :disabled="!ready" @click="zoomBy(1.1)">
        <el-icon><ZoomIn /></el-icon>
      </button>
      <button type="button" class="pdf-tool" title="适合宽度" :disabled="!ready" @click="fitWidth">
        <el-icon><ScaleToOriginal /></el-icon>
      </button>
      <button type="button" class="pdf-tool" title="顺时针旋转" :disabled="!ready" @click="rotateBy(90)">
        <el-icon><RefreshRight /></el-icon>
      </button>

      <span class="pdf-toolbar__spacer" />

      <button type="button" class="pdf-tool" title="文档属性" :disabled="!ready" @click="openProperties">
        <el-icon><InfoFilled /></el-icon>
      </button>
      <button type="button" class="pdf-tool" title="下载" :disabled="!src" @click="downloadPdf">
        <el-icon><Download /></el-icon>
      </button>
      <button type="button" class="pdf-tool" title="打印" :disabled="!ready" @click="printPdf">
        <el-icon><Printer /></el-icon>
      </button>
      <button type="button" class="pdf-tool" title="在新窗口打开" :disabled="!src" @click="openExternal">
        <el-icon><TopRight /></el-icon>
      </button>
    </div>

    <div class="pdf-body">
      <!-- 左侧栏：缩略图定位页码，大纲看层级；两者都用原生滚动，不做虚拟列表 -->
      <aside v-show="sidebarOpen && !error" class="pdf-sidebar">
        <div class="pdf-sidebar__tabs">
          <button
            type="button"
            class="pdf-tool"
            :class="{ 'is-active': railTab === 'thumbnail' }"
            title="页面缩略图"
            @click="switchRail('thumbnail')"
          >
            <el-icon><Grid /></el-icon>
          </button>
          <button
            type="button"
            class="pdf-tool"
            :class="{ 'is-active': railTab === 'outline' }"
            title="文档大纲"
            @click="switchRail('outline')"
          >
            <el-icon><Tickets /></el-icon>
          </button>
        </div>

        <div v-show="railTab === 'thumbnail'" ref="thumbListRef" class="pdf-thumbs">
          <div
            v-for="page in pageItems"
            :key="page"
            class="pdf-thumb"
            :class="{ 'is-selected': page === pageNo }"
            :data-page="page"
            @click="goToPage(page)"
          >
            <div class="pdf-thumb__ring">
              <canvas :ref="(el) => setThumbCanvas(page, el)" class="pdf-thumb__canvas" />
            </div>
            <span class="pdf-thumb__label">{{ page }}</span>
          </div>
        </div>

        <div v-show="railTab === 'outline'" class="pdf-outline">
          <p v-if="!outline.length" class="pdf-outline__empty">本文档没有大纲</p>
          <button
            v-for="(item, index) in outline"
            :key="index"
            type="button"
            class="pdf-outline__item"
            :style="{ paddingLeft: `${8 + item.level * 12}px` }"
            :title="item.title"
            @click="goToOutline(item)"
          >
            {{ item.title }}
          </button>
        </div>
      </aside>

      <div class="pdf-stage">
        <div v-if="error" class="pdf-preview__error">
          <el-empty :description="error" :image-size="70">
            <el-button size="small" @click="openExternal">在新窗口打开</el-button>
            <el-button size="small" type="primary" @click="loadPdf">重试</el-button>
          </el-empty>
        </div>
        <!-- 官方 viewer 的最小结构：绝对定位的滚动容器 + 其内的 pdfViewer 画布层 -->
        <div
          v-else
          ref="containerRef"
          v-loading="loading"
          element-loading-background="rgba(56, 56, 61, 0.65)"
          class="pdf-container"
        >
          <div ref="viewerRef" class="pdfViewer" />
        </div>
      </div>
    </div>

    <el-dialog v-model="propertiesVisible" title="文档属性" width="460px" append-to-body>
      <el-descriptions :column="1" size="small" border>
        <el-descriptions-item label="标题">{{ properties.title || '-' }}</el-descriptions-item>
        <el-descriptions-item label="作者">{{ properties.author || '-' }}</el-descriptions-item>
        <el-descriptions-item label="主题">{{ properties.subject || '-' }}</el-descriptions-item>
        <el-descriptions-item label="关键词">{{ properties.keywords || '-' }}</el-descriptions-item>
        <el-descriptions-item label="页数">{{ pageCount || '-' }}</el-descriptions-item>
        <el-descriptions-item label="文件大小">{{ fileSizeLabel }}</el-descriptions-item>
        <el-descriptions-item label="创建时间">{{ properties.created || '-' }}</el-descriptions-item>
        <el-descriptions-item label="生成器">{{ properties.producer || '-' }}</el-descriptions-item>
        <el-descriptions-item label="文档地址">
          <span class="pdf-properties__url">{{ src }}</span>
        </el-descriptions-item>
      </el-descriptions>
    </el-dialog>
  </div>
</template>

<script setup>
import {
  ArrowLeft,
  ArrowRight,
  Download,
  Grid,
  InfoFilled,
  Menu,
  Printer,
  RefreshRight,
  ScaleToOriginal,
  Tickets,
  TopRight,
  ZoomIn,
  ZoomOut,
} from '@element-plus/icons-vue'
import * as pdfjsLib from 'pdfjs-dist'
import workerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { EventBus, PDFLinkService, PDFViewer } from 'pdfjs-dist/web/pdf_viewer.mjs'
import 'pdfjs-dist/web/pdf_viewer.css'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

defineOptions({ name: 'PdfPreview' })

pdfjsLib.GlobalWorkerOptions.workerSrc = workerSrc

const props = defineProps({
  /** PDF 地址：后端同源代理路径（pdf.js 直读对象存储会被桶的 CORS 拦下） */
  src: { type: String, default: '' },
  /** 打开时要定位到的页码（1 起） */
  initialPage: { type: Number, default: 1 },
})

const MIN_SCALE = 0.2
const MAX_SCALE = 5
// 缩略图按固定宽度出图，高度随页面比例走
const THUMB_WIDTH = 108

const containerRef = ref()
const viewerRef = ref()
const thumbListRef = ref()
const loading = ref(false)
const error = ref('')
const pageNo = ref(1)
const pageCount = ref(0)
const pageInput = ref('1')
const scalePercent = ref(100)
const sidebarOpen = ref(true)
const railTab = ref('thumbnail')
const outline = ref([])
const fileSize = ref(0)
const propertiesVisible = ref(false)
const properties = reactive({ title: '', author: '', subject: '', keywords: '', created: '', producer: '' })

const ready = computed(() => !error.value && pageCount.value > 0)
const pageItems = computed(() => Array.from({ length: pageCount.value }, (_, index) => index + 1))
const fileSizeLabel = computed(() => formatBytes(fileSize.value))

let loadingTask = null
let pdf = null
let viewer = null
let eventBus = null
let linkService = null
let loadToken = 0
let abort = null

// 缩略图：只渲染滚进侧栏可视区的页，避免几百页一次性全画一遍
const thumbCanvases = {}
const thumbRendered = new Set()
const thumbTasks = new Map()
const thumbQueue = []
let thumbRunning = false
let thumbObserver = null

function formatBytes(size) {
  if (!size) return '-'
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

function clampPage(value) {
  return Math.min(Math.max(1, Number(value) || 1), Math.max(1, pageCount.value || 1))
}

/** Ctrl/⌘ + 滚轮（含触控板捏合）缩放：浏览器通用手势，绑在滚动容器上不影响页面其余部分 */
function onWheel(event) {
  if ((!event.ctrlKey && !event.metaKey) || !viewer?.pdfDocument) return
  event.preventDefault()
  zoomBy(event.deltaY < 0 ? 1.1 : 1 / 1.1)
}

function zoomBy(factor) {
  if (!viewer?.pdfDocument) return
  viewer.currentScale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, viewer.currentScale * factor))
}

function fitWidth() {
  if (!viewer?.pdfDocument) return
  viewer.currentScaleValue = 'page-width'
}

function rotateBy(degree) {
  if (!viewer?.pdfDocument) return
  viewer.pagesRotation = (viewer.pagesRotation + degree + 360) % 360
}

function goToPage(page) {
  if (!viewer?.pdfDocument) return
  viewer.currentPageNumber = clampPage(page)
}

function commitPage() {
  if (!viewer?.pdfDocument) {
    pageInput.value = String(pageNo.value)
    return
  }
  const target = clampPage(parseInt(pageInput.value, 10))
  viewer.currentPageNumber = target
  pageInput.value = String(target)
}

function toggleSidebar() {
  sidebarOpen.value = !sidebarOpen.value
  if (sidebarOpen.value) nextTick(observeThumbs)
}

function switchRail(tab) {
  railTab.value = tab
  if (tab === 'thumbnail') nextTick(observeThumbs)
}

function goToOutline(item) {
  if (item.url) {
    window.open(item.url, '_blank', 'noopener')
    return
  }
  if (!item.dest || !linkService) return
  try {
    linkService.goToDestination(item.dest)
  } catch {
    // 目标页被裁掉或 dest 失效时静默忽略，不打断预览
  }
}

function openExternal() {
  if (props.src) window.open(props.src, '_blank', 'noopener')
}

function downloadPdf() {
  if (!props.src) return
  const link = document.createElement('a')
  link.href = props.src
  link.download = 'document.pdf'
  document.body.appendChild(link)
  link.click()
  link.remove()
}

/**
 * 打印交给浏览器自己的 PDF 播放器：隐藏 iframe 载入同一地址后调 print()，
 * 既不依赖 pdf.js 的打印管线，也不会把控制台整页打进去。
 */
function printPdf() {
  if (!props.src) return
  const frame = document.createElement('iframe')
  frame.style.cssText = 'position:fixed;right:0;bottom:0;width:1px;height:1px;border:0;opacity:0'
  frame.src = props.src
  frame.onload = () => {
    try {
      frame.contentWindow.focus()
      frame.contentWindow.print()
    } catch {
      // 个别浏览器拒绝对插件文档调 print，退化成新窗口由用户自己打印
      openExternal()
    }
  }
  document.body.appendChild(frame)
  // 打印对话框是模态的，回不到这里清理，交给定时器兜底
  setTimeout(() => frame.remove(), 60000)
}

/** PDF 的 D:YYYYMMDDHHmmSS 时间串转成人读格式，解析不了就原样显示 */
function formatPdfDate(value) {
  if (typeof value !== 'string' || !value.startsWith('D:')) return value || ''
  const raw = value.slice(2, 16)
  if (raw.length < 14) return value
  return [
    `${raw.slice(0, 4)}-${raw.slice(4, 6)}-${raw.slice(6, 8)}`,
    `${raw.slice(8, 10)}:${raw.slice(10, 12)}:${raw.slice(12, 14)}`,
  ].join(' ')
}

async function openProperties() {
  if (!pdf) return
  try {
    const meta = await pdf.getMetadata()
    const info = meta?.info || {}
    properties.title = info.Title || ''
    properties.author = info.Author || ''
    properties.subject = info.Subject || ''
    properties.keywords = info.Keywords || ''
    properties.created = formatPdfDate(info.CreationDate)
    properties.producer = info.Producer || info.Creator || ''
  } catch {
    // 元数据读不到不是致命问题，属性面板留空即可
  }
  propertiesVisible.value = true
}

/** 大纲按层摊平：官方是树，这里用缩进表达层级，点击跳目标页 */
function flattenOutline(items, level = 0, result = []) {
  for (const item of items || []) {
    result.push({ title: item.title || '(无标题)', dest: item.dest, url: item.url, level })
    if (item.items?.length) flattenOutline(item.items, level + 1, result)
  }
  return result
}

async function loadOutline() {
  try {
    outline.value = flattenOutline(await pdf?.getOutline())
  } catch {
    outline.value = []
  }
}

function setThumbCanvas(page, el) {
  if (el) thumbCanvases[page] = el
  else delete thumbCanvases[page]
}

async function renderThumb(pageNumber) {
  const canvas = thumbCanvases[pageNumber]
  if (!pdf || !canvas) return
  thumbTasks.get(pageNumber)?.cancel()
  const page = await pdf.getPage(pageNumber)
  const base = page.getViewport({ scale: 1 })
  const rotation = (page.rotate + (viewer?.pagesRotation || 0)) % 360
  // 按设备像素比出图，高分屏上缩略图才不发虚；CSS 尺寸换算回逻辑像素
  const ratio = window.devicePixelRatio || 1
  const viewport = page.getViewport({ scale: (THUMB_WIDTH / base.width) * ratio, rotation })
  canvas.width = Math.floor(viewport.width)
  canvas.height = Math.floor(viewport.height)
  canvas.style.width = `${Math.floor(viewport.width / ratio)}px`
  canvas.style.height = `${Math.floor(viewport.height / ratio)}px`
  const task = page.render({ canvasContext: canvas.getContext('2d'), viewport })
  thumbTasks.set(pageNumber, task)
  await task.promise
}

async function pumpThumbs() {
  if (thumbRunning) return
  thumbRunning = true
  while (thumbQueue.length) {
    const page = thumbQueue.shift()
    try {
      await renderThumb(page)
    } catch {
      // 取消（RenderingCancelledException）与真正的失败都退回缓存，下次滚动再试
      thumbRendered.delete(page)
    }
  }
  thumbRunning = false
}

function enqueueThumb(page) {
  if (thumbRendered.has(page)) return
  thumbRendered.add(page)
  thumbQueue.push(page)
  pumpThumbs()
}

/** 只观察滚进侧栏可视区的缩略图；侧栏隐藏时元素尺寸为 0，展开后回调会自己补上 */
function observeThumbs() {
  const root = thumbListRef.value
  if (!root) return
  thumbObserver?.disconnect()
  thumbObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) enqueueThumb(Number(entry.target.dataset.page))
      }
    },
    { root, rootMargin: '200px 0px' },
  )
  root.querySelectorAll('.pdf-thumb').forEach((el) => thumbObserver.observe(el))
}

function resetThumbs() {
  thumbTasks.forEach((task) => task.cancel())
  thumbTasks.clear()
  thumbRendered.clear()
  thumbQueue.length = 0
  thumbObserver?.disconnect()
  thumbObserver = null
}

/** 旋转后缩略图要按新朝向重画：清缓存，再把当前可见区重排进队列 */
function refreshThumbs() {
  resetThumbs()
  nextTick(() => {
    const root = thumbListRef.value
    if (!root) return
    const bounds = root.getBoundingClientRect()
    root.querySelectorAll('.pdf-thumb').forEach((el) => {
      const rect = el.getBoundingClientRect()
      if (rect.bottom >= bounds.top - 200 && rect.top <= bounds.bottom + 200) {
        enqueueThumb(Number(el.dataset.page))
      }
    })
    observeThumbs()
  })
}

/** 卸掉上一份文档：预览器与链接服务都要清空引用，否则 worker 与页面位图留在内存里 */
async function teardown() {
  loadToken += 1
  abort?.abort()
  abort = null
  resetThumbs()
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
  eventBus = null
}

async function loadPdf() {
  await teardown()
  const token = ++loadToken
  error.value = ''
  pageCount.value = 0
  pageNo.value = 1
  pageInput.value = '1'
  scalePercent.value = 100
  outline.value = []
  fileSize.value = 0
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
    viewer = new PDFViewer({
      container: containerRef.value,
      viewer: viewerRef.value,
      eventBus,
      linkService,
    })
    linkService.setViewer(viewer)
    abort = new AbortController()
    const { signal } = abort

    // 页码与缩放回显跟随 pdf.js 状态；翻页由滚动驱动，不由本组件记账
    eventBus.on(
      'pagechanging',
      (evt) => {
        if (token !== loadToken) return
        pageNo.value = evt.pageNumber
        pageInput.value = String(evt.pageNumber)
      },
      { signal },
    )
    eventBus.on(
      'scalechanging',
      (evt) => {
        if (token === loadToken) scalePercent.value = Math.round(evt.scale * 100)
      },
      { signal },
    )
    eventBus.on(
      'rotationchanging',
      () => {
        if (token === loadToken) refreshThumbs()
      },
      { signal },
    )
    // 定位到传入页要等页面建好：setDocument 之后立刻设会被 pdf.js 忽略
    eventBus.on(
      'pagesloaded',
      (evt) => {
        if (token !== loadToken) return
        pageCount.value = evt.pagesCount
        viewer.currentPageNumber = clampPage(props.initialPage)
        nextTick(observeThumbs)
      },
      { signal },
    )
    containerRef.value.addEventListener('wheel', onWheel, { passive: false })

    loadingTask = pdfjsLib.getDocument({ url: props.src })
    pdf = await loadingTask.promise
    if (token !== loadToken) return
    viewer.setDocument(pdf)
    linkService.setDocument(pdf, null)
    // 首页按容器宽度铺开：A4 竖页在 1080px 弹窗里不会溢出，也不会小到看不清
    viewer.currentScaleValue = 'page-width'
    // 文件大小只为属性面板服务，取不到就不显示
    pdf
      .getDownloadInfo()
      .then((info) => {
        if (token === loadToken) fileSize.value = info?.length || 0
      })
      .catch(() => {})
    loadOutline()
    loading.value = false
  } catch (err) {
    if (token !== loadToken) return
    error.value = `PDF 加载失败：${err?.message || err}`
    loading.value = false
  }
}

/** 调用方在同一弹窗里换页时（中栏点别的页）不重建预览器，直接滚过去 */
watch(
  () => props.initialPage,
  (value) => {
    if (!viewer?.pdfDocument) return
    viewer.currentPageNumber = clampPage(value)
  },
)

watch(
  () => props.src,
  () => loadPdf(),
)

onMounted(() => loadPdf())

onBeforeUnmount(() => teardown())
</script>

<style scoped lang="scss">
.pdf-preview {
  @include flex($direction: column, $align: stretch);
  position: relative;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background-color: #38383d;

  &__error {
    @include flex(center, center);
    width: 100%;
    height: 100%;
    color: #fbfbfe;

    // el-empty 的描述文字默认走深色主题文字色，深底上会看不见
    :deep(.el-empty__description p) {
      color: #d7d7db;
    }
  }
}

// ---------- 工具条 ----------
.pdf-toolbar {
  @include flex($gap: 4px);
  flex: none;
  height: 36px;
  padding: 0 8px;
  color: #fbfbfe;
  background-color: #323639;
  border-bottom: 1px solid #0000004d;
  font-size: 12px;

  &__page {
    width: 40px;
    height: 22px;
    padding: 0 4px;
    color: inherit;
    text-align: center;
    background-color: #ffffff0f;
    border: 1px solid #ffffff26;
    border-radius: 3px;
    font-size: 12px;

    &:focus {
      border-color: #0df;
      outline: none;
    }

    &:disabled {
      opacity: 0.4;
    }
  }

  &__text {
    color: #d7d7db;
    white-space: nowrap;
  }

  &__percent {
    min-width: 40px;
    color: #d7d7db;
    text-align: center;
    white-space: nowrap;
  }

  &__divider {
    width: 1px;
    height: 16px;
    margin: 0 4px;
    background-color: #ffffff26;
  }

  &__spacer {
    flex: 1;
  }
}

.pdf-tool {
  @include flex(center, center);
  flex: none;
  width: 26px;
  height: 26px;
  padding: 0;
  color: inherit;
  background-color: transparent;
  border: 0;
  border-radius: 4px;
  font-size: 14px;
  cursor: pointer;

  &:hover:not(:disabled) {
    background-color: #ffffff14;
  }

  &:active:not(:disabled),
  &.is-active {
    background-color: #ffffff26;
  }

  &:disabled {
    cursor: default;
    opacity: 0.4;
  }
}

// ---------- 侧栏 + 渲染区 ----------
.pdf-body {
  @include flex($align: stretch);
  flex: 1;
  min-height: 0;
}

.pdf-sidebar {
  @include flex($direction: column, $align: stretch);
  flex: none;
  width: 200px;
  min-height: 0;
  background-color: #38383d;
  border-right: 1px solid #0000004d;

  &__tabs {
    @include flex($gap: 2px);
    flex: none;
    padding: 6px 6px 0;
    color: #fbfbfe;
  }
}

.pdf-thumbs {
  flex: 1;
  min-height: 0;
  padding: 8px 0 16px;
  overflow-y: auto;
}

.pdf-thumb {
  @include flex($direction: column, $gap: 4px);
  width: 100%;
  padding: 6px 0;
  cursor: pointer;

  &__ring {
    @include flex(center, center);
    width: 112px;
    min-height: 40px;
    margin: 0 auto;
    background-color: #ffffff0f;
    border: 2px solid transparent;
    border-radius: 2px;
    transition: border-color 0.12s ease;
  }

  &__canvas {
    display: block;
    background-color: #fff;
  }

  &__label {
    color: #d7d7db;
    font-size: 11px;
    line-height: 1;
    text-align: center;
  }

  &:hover &__ring {
    border-color: #ffffff40;
  }

  &.is-selected &__ring {
    border-color: #00a4ff;
  }

  &.is-selected &__label {
    color: #fbfbfe;
  }
}

.pdf-outline {
  flex: 1;
  min-height: 0;
  padding: 8px 4px 16px;
  overflow-y: auto;

  &__empty {
    padding: 12px;
    color: #d7d7db;
    font-size: 12px;
    text-align: center;
  }

  &__item {
    display: block;
    width: 100%;
    padding: 6px 8px;
    overflow: hidden;
    color: #fbfbfe;
    font-size: 12px;
    text-align: left;
    white-space: nowrap;
    text-overflow: ellipsis;
    background-color: transparent;
    border: 0;
    border-radius: 3px;
    cursor: pointer;

    &:hover {
      background-color: #ffffff14;
    }
  }
}

.pdf-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
}

// pdf.js 要求滚动容器绝对定位（见 PDFViewer 构造校验）
.pdf-container {
  position: absolute;
  inset: 0;
  overflow: auto;
}

.pdf-properties__url {
  display: inline-block;
  max-width: 100%;
  overflow-wrap: anywhere;
  font-size: 12px;
  color: var(--app-text-secondary);
}
</style>

<style lang="scss">
/* 非 scoped：目标是 pdf.js 自己插入的 DOM（没有本组件的 scoped 标记）。 */

/* pdf_viewer.css 在 :root 上写了 color-scheme: light dark，会让整个控制台的滑动条与
 * 页面底色跟随系统深色偏好；本项目的深色主题由 html.dark 自己管，这里把全局声明收回，
 * 只让预览容器自己用 pdf.js 的那套 light/dark。选择器多一层 html 是为了压过后者的 :root。 */
html:root {
  color-scheme: normal;
}

.pdf-preview .pdf-container {
  color-scheme: light dark;
}

/* 官方把页面留白与投影放在 viewer.css 里，组件包不带，这里按同样的观感补齐 */
.pdf-preview .pdfViewer .page {
  margin: 8px auto;
  border: 0;
  background-color: #fff;
  box-shadow: 0 0 8px rgb(0 0 0 / 0.55);
}

/* reset.scss / index.scss 给全局 ::-webkit-scrollbar 上了品牌色圆角样式，
 * 落到深色预览区里很突兀；三个滚动区单独换成官方 viewer 那种深色细滚动条。
 * 选择器多一层 .pdf-preview 是为了在权重上压过全局伪元素声明。 */
.pdf-preview .pdf-container,
.pdf-preview .pdf-thumbs,
.pdf-preview .pdf-outline {
  scrollbar-width: thin;
  scrollbar-color: rgb(255 255 255 / 0.28) transparent;
}

.pdf-preview .pdf-container::-webkit-scrollbar,
.pdf-preview .pdf-thumbs::-webkit-scrollbar,
.pdf-preview .pdf-outline::-webkit-scrollbar {
  width: 10px;
  height: 10px;
}

.pdf-preview .pdf-container::-webkit-scrollbar-thumb,
.pdf-preview .pdf-thumbs::-webkit-scrollbar-thumb,
.pdf-preview .pdf-outline::-webkit-scrollbar-thumb {
  border: 2px solid transparent;
  border-radius: 8px;
  background-color: rgb(255 255 255 / 0.28);
  background-clip: padding-box;
}

.pdf-preview .pdf-container::-webkit-scrollbar-thumb:hover,
.pdf-preview .pdf-thumbs::-webkit-scrollbar-thumb:hover,
.pdf-preview .pdf-outline::-webkit-scrollbar-thumb:hover {
  background-color: rgb(255 255 255 / 0.45);
}

.pdf-preview .pdf-container::-webkit-scrollbar-track,
.pdf-preview .pdf-thumbs::-webkit-scrollbar-track,
.pdf-preview .pdf-outline::-webkit-scrollbar-track,
.pdf-preview .pdf-container::-webkit-scrollbar-corner {
  background-color: transparent;
}
</style>

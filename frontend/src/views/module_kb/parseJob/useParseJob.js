/**
 * 解析任务页面状态 module：列表查询、新建上传、详情抽屉、步骤台账、页图与切片联动、
 * 切片编辑、写入知识平台、关联发布单元与 PDF 预览。
 *
 * 视图 `index.vue` 只负责模板与绑定；这里集中全部状态与数据加载，纯计算与分组口径落在
 * 同目录的 `parseJobModel.js`（不依赖 Vue，可用 `node --test` 直接覆盖）。
 *
 * 求值顺序约束（Vue `<script setup>` 的已知陷阱）：本函数必须在视图 setup 顶层同步调用
 * ——`useTable` 的 `onMounted` 依赖同步注册；两个 `watch` 在 setup 阶段立即读取源 ref，
 * 因此必须位于被监听状态（`detail` / `activeGroup` / `activeTab`）声明之后。
 */
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox, genFileId } from 'element-plus'

import { getPublicationList } from '@/api/module_kb/publication'
import {
  getParseJobDetail,
  getParseJobList,
  getParseJobSteps,
  getParsePageImage,
  publishParseChunks,
  retryParseJob,
  submitParseJob,
  updateParseChunk,
} from '@/api/module_kb/parseJob'
import { useTable } from '@/hooks/useTable'
import { formatDateTime } from '@/utils/format'

import {
  RESOURCE_TYPE_OPTIONS,
  STATUS_OPTIONS,
  buildQueryParams,
  chunkExcerpt,
  chunkPageText,
  failedStepIn,
  formatDuration,
  formatFileSize,
  groupChunksByPage,
  groupStepAttempts,
  pickNormalizedPreviewRow,
  progressStatus,
  resolvePreviewUrl as buildPreviewUrl,
  resourceTypeLabel,
  statusLabel,
  statusTagType,
  stepLabel,
  stepStatusLabel,
  stepSummary,
  stepTagType,
} from './parseJobModel'

export function useParseJob() {
  const resourceTypeOptions = RESOURCE_TYPE_OPTIONS
  const statusOptions = STATUS_OPTIONS

  const { loading, list, total, pagination, query, load, search, reset, handlePageChange, handleSizeChange } = useTable(
    (params) => getParseJobList(buildQueryParams(params)),
    {
      defaultQuery: {
        uuid: '',
        resource_type: '',
        status: '',
        error_code: '',
        file_name: '',
        doc_id: '',
        version_id: '',
        tenant_id: '',
        file_id: '',
        metadata_key: '',
        metadata_value: '',
      },
    },
  )

  // ── 新建解析（管理端自助上传） ─────────────────────────────────────
  const createVisible = ref(false)
  const creating = ref(false)
  const uploadRef = ref()
  const createFileList = ref([])
  const createForm = reactive({
    resource_type: 'document',
    chunk: true,
    language: 'zh-CN',
    prompt_text: '',
    model_key: '',
  })

  function openCreate() {
    createFileList.value = []
    Object.assign(createForm, {
      resource_type: 'document',
      chunk: true,
      language: 'zh-CN',
      prompt_text: '',
      model_key: '',
    })
    createVisible.value = true
  }

  /** 只收单文件：超出时用新选中的文件替换已选文件（el-upload 默认会忽略第二次选择） */
  function handleFileExceed(files) {
    uploadRef.value?.clearFiles()
    const file = files[0]
    file.uid = genFileId()
    uploadRef.value?.handleStart(file)
  }

  /** multipart 提交：文件 + 解析选项；解析在响应后由后台任务执行，结果看列表状态 */
  async function submitCreate() {
    const file = createFileList.value[0]?.raw
    if (!file) {
      ElMessage.warning('请先选择待解析文件')
      return
    }
    const data = new FormData()
    data.append('file', file)
    data.append('resource_type', createForm.resource_type)
    data.append('chunk', createForm.chunk ? 'true' : 'false')
    data.append('language', createForm.language || 'zh-CN')
    if (createForm.prompt_text) data.append('prompt_text', createForm.prompt_text)
    if (createForm.model_key) data.append('model_key', createForm.model_key)

    creating.value = true
    try {
      const job = await submitParseJob(data)
      ElMessage.success(`解析任务已受理${job?.uuid ? `：${job.uuid}` : ''}`)
      createVisible.value = false
      load()
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      creating.value = false
    }
  }

  // ── 详情 ──────────────────────────────────────────────────────────
  const detailVisible = ref(false)
  const detailLoading = ref(false)
  const detail = ref(null)
  const activeTab = ref('fileMeta')

  // ── 流水线步骤台账（跟踪 / 失败原因 / 从失败步续跑） ────────────────────
  const retrying = ref(false)
  const stepsLoading = ref(false)

  /** pdf.js 预览弹窗：src 为同源 API 地址（后端代理读取归一化 PDF，规避对象存储 CORS） */
  const pdfPreview = reactive({ visible: false, url: '', page: 1, title: 'PDF 预览' })

  const API_BASE = (import.meta.env.VITE_APP_BASE_API || '/api/v1').replace(/\/$/, '')
  const resolvePreviewUrl = (path) => buildPreviewUrl(path, API_BASE)

  function openStepPreview(row) {
    pdfPreview.url = resolvePreviewUrl(row.preview_url)
    pdfPreview.page = 1
    pdfPreview.title = `文档预处理预览 · 第 ${row.attempt ?? 1} 轮`
    pdfPreview.visible = true
  }

  /** 从解析产物的页图面板跳到预处理 PDF 原页：整页上下文与按需页图失败时的兜底都看这里 */
  function openNormalizedPreview(page) {
    if (!normalizedPreviewUrl.value) return
    pdfPreview.url = normalizedPreviewUrl.value
    pdfPreview.page = Math.max(1, Number(page) || 1)
    pdfPreview.title = `预处理 PDF · ${sourceFileName.value}`
    pdfPreview.visible = true
  }

  /** 按执行轮次分组：最新一轮在前（重跑后先看这一轮），组内保持后端执行顺序 */
  const stepAttempts = computed(() => groupStepAttempts(detail.value?.steps))

  /** 当前轮次里失败的那一步：抽屉顶部的「重跑」直接以它作起点 */
  const failedStep = computed(() => failedStepIn(detail.value?.steps, detail.value?.attempt ?? 1))

  /** 预处理 PDF 预览地址：优先当前轮次，历史轮次兜底取最近一条（后端已按轮次给出同源路径） */
  const normalizedPreviewUrl = computed(() =>
    resolvePreviewUrl(pickNormalizedPreviewRow(detail.value?.steps, detail.value?.attempt ?? 1)?.preview_url),
  )

  /** 只有失败与运行中可重跑：成功的重跑会覆盖已审核产物（后端同样 409） */
  const canRetry = computed(() => ['failed', 'running'].includes(detail.value?.status))

  /**
   * 已成功的任务可以只重切片：换切块口径时不必重新解析原件（FAQ 没有 chunk 步，不适用）。
   * 产物里若有人工修订过的切片，后端会 409 拒绝，由拦截器统一提示。
   */
  const canReslice = computed(
    () =>
      detail.value?.status === 'succeeded' &&
      detail.value?.resource_type !== 'faq' &&
      detail.value?.file_meta?.options?.chunk !== false,
  )

  const retryLabel = computed(() => (failedStep.value ? `从「${stepLabel(failedStep.value.step)}」重跑` : '重新排队'))

  const stepTimelineHint = computed(() => {
    if (!detail.value) return ''
    if (detail.value.status === 'failed') return '已失败：从失败步骤重跑，之前的步骤复用台账快照，不重新解析文档'
    if (detail.value.status === 'running') return '执行中：最后一行「运行中」即当前正在执行的步骤'
    return '每一步一行；重跑会追加新的执行轮次，历史记录保留'
  })

  /** 对象存储预签名地址只对当前会话有效，每次打开详情重新取（后端detail已重签） */
  const artifactImageUrls = computed(() => (detail.value?.artifact_urls?.images || []).map((image) => image.image_url))

  const artifactMeta = computed(() => {
    const artifacts = detail.value?.result?.artifacts
    if (!artifacts) return '未归档'
    const parts = [artifacts.parser || 'MinerU', `${artifacts.image_count ?? 0} 张图片`]
    if (artifacts.content_list_key) parts.push('含版面 JSON')
    return parts.join(' · ')
  })

  const artifactEmptyHint = computed(() =>
    detail.value?.result?.artifacts
      ? '产物已归档，但对象存储未启用或预签名失败，暂时取不到下载地址'
      : '未归档 MinerU 产物：对象存储未启用，或本次解析未走 MinerU',
  )

  /** 产物下载：预签名 URL 直开新窗口（md 直接展示、json 随浏览器策略、图片可放大） */
  function openArtifact(url) {
    if (url) window.open(url, '_blank', 'noopener')
  }

  /** 只刷新步骤台账：轮询时不动产物与选中页，避免列表页跳变 */
  async function refreshSteps() {
    const jobId = detail.value?.uuid
    if (!jobId || stepsLoading.value) return
    stepsLoading.value = true
    try {
      detail.value.steps = await getParseJobSteps(jobId)
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      stepsLoading.value = false
    }
  }

  /** 从指定步骤重跑：不传则由后端取上一轮第一处失败的步骤 */
  async function retryFromStep(step) {
    const jobId = detail.value?.uuid
    if (!jobId || retrying.value) return
    retrying.value = true
    try {
      const out = await retryParseJob(jobId, step ? { from_step: step } : {})
      Object.assign(detail.value, {
        status: out.status,
        progress: out.progress,
        attempt: out.attempt,
        error_code: out.error_code,
        error_message: out.error_message,
      })
      ElMessage.success(
        step === 'chunk'
          ? `已受理重新切片（第 ${out.attempt} 轮）`
          : `已受理重跑（第 ${out.attempt} 轮）${step ? `，从「${stepLabel(step)}」继续` : ''}`,
      )
      activeTab.value = 'steps'
      load()
      // 新一轮的步骤行由后台任务逐条写入，先同步一次已有记录
      await refreshSteps()
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      retrying.value = false
    }
  }

  /**
   * 只重切片：后端从解析快照重算切片，不重新调解析器。
   * 会整体替换产物里的切片，所以先弹窗确认（已发布的知识不受影响，需重新写入才生效）。
   */
  async function resliceChunks() {
    if (!detail.value?.uuid || retrying.value) return
    try {
      await ElMessageBox.confirm(
        '将按当前切块口径重新切分这份文档，不重新解析原件。产物里的切片会被整体替换；若已有切片被人工修订，后端会拒绝本次操作。',
        '重新切片',
        { type: 'warning', confirmButtonText: '开始重切', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    await retryFromStep('chunk')
  }

  /** 预渲染页数组：只保留带 image_url 的项，供放大预览的缩略图条使用 */
  const pageItems = computed(() => (detail.value?.result?.pages || []).filter((page) => page?.image_url))
  const pageUrls = computed(() => pageItems.value.map((page) => page.image_url))

  // ── 页图与切片的联动：左栏按页去重，中栏跟随该页页图，右栏列出该页切片 ────────
  const resultChunks = computed(() => detail.value?.result?.chunks || [])
  /** 目录选中项（页分组 key）；null 时按第一页兜底，避免打开详情后三栏全空 */
  const activePageKey = ref(null)
  /** 预签名地址失效或瞬时失败时改 key 重建 el-image，让它重新发一次请求 */
  const previewRetryKey = ref(0)

  const pageGroups = computed(() => groupChunksByPage(resultChunks.value))

  const activeGroup = computed(
    () => pageGroups.value.find((group) => group.key === activePageKey.value) || pageGroups.value[0] || null,
  )

  /** 右栏只列当前页的切片：目录已按页归并，这里直接取组内成员 */
  const pageChunks = computed(() => activeGroup.value?.chunks || [])

  // ── 按需页图：解析阶段只预渲染前几页，剩下的页选到才拉，结果缓存到本次详情打开为止 ──
  /** 页码 → 接口返回的四字段（与预渲染项同构，可直接喂给中栏） */
  const lazyPages = ref({})
  /** 正在按需渲染的页码；并发切页时只对「发起的那一页」记账 */
  const lazyLoadingPage = ref(null)
  const lazyPending = new Set()
  /** 失败原因（后端给的可读文案）；非空时中栏空态换成「重试」入口 */
  const lazyError = ref('')

  /**
   * 拉取单页页图。
   * 只在「归档里有 PDF 可渲染」时发请求：预处理步骤没产出预览地址的多半不是 PDF，
   * 按需接口只会回一条可读错误，为它跑一轮既不渲染也徒增一次提示。
   */
  async function loadLazyPage(pageNo) {
    const jobId = detail.value?.uuid
    if (!jobId || !pageNo || !normalizedPreviewUrl.value) return
    // 预渲染页已在 result.pages 里，直接用它显示；不查这里会给每个前几页都补一次无用请求
    if (pageItems.value.some((page) => page.page_no === pageNo)) return
    if (lazyPages.value[pageNo] || lazyPending.has(pageNo)) return
    lazyPending.add(pageNo)
    lazyError.value = ''
    lazyLoadingPage.value = pageNo
    try {
      // quiet：失败原因渲染在中栏空态里，切页时不再弹一次全局错误
      const row = await getParsePageImage(jobId, pageNo, { quiet: true })
      lazyPages.value = { ...lazyPages.value, [pageNo]: row }
    } catch (error) {
      if (activeGroup.value?.pageNo === pageNo) lazyError.value = error?.message || '该页页图加载失败'
    } finally {
      lazyPending.delete(pageNo)
      if (lazyLoadingPage.value === pageNo) lazyLoadingPage.value = null
    }
  }

  watch(
    () => [detail.value?.uuid, activeGroup.value?.pageNo],
    ([, pageNo]) => {
      lazyError.value = ''
      loadLazyPage(pageNo)
    },
  )

  /** 中栏只对当前选中页显加载态 */
  const lazyLoading = computed(() => lazyLoadingPage.value !== null && lazyLoadingPage.value === activeGroup.value?.pageNo)

  /** 选中页：先取预渲染页，其次取本次按需拉到的页；未标注页码的组不预览页图 */
  const activePage = computed(() => {
    const pageNo = activeGroup.value?.pageNo
    if (pageNo === null || pageNo === undefined) return null
    return pageItems.value.find((page) => page.page_no === pageNo) || lazyPages.value[pageNo] || null
  })

  /** 放大预览的图集：缩略图条仍只列预渲染页；选中按需页时只放它自己，不定位到第一页 */
  const previewList = computed(() => {
    const url = activePage.value?.image_url
    return url && !pageUrls.value.includes(url) ? [url] : pageUrls.value
  })

  const activePageIndex = computed(() => Math.max(previewList.value.indexOf(activePage.value?.image_url), 0))

  /** 中栏空态文案：区分「该组无页码」「整个任务无页图」「按需拉取失败」「这一页没有页图」 */
  const previewHint = computed(() => {
    if (lazyError.value) return lazyError.value
    if (!activeGroup.value?.pageNo) return '该组切片未标注页码，无法定位页图'
    if (!pageItems.value.length) return '无页图预览：仅 PDF 且服务启用页图能力时生成'
    return `第 ${activeGroup.value.pageNo} 页暂无页图`
  })

  /**
   * 中栏图片加载失败后的重试。
   * 按需页的失败多半是预签名过期，重建 img 用的还是旧地址，得重新要一份；
   * 预渲染页的地址跟着详情一起下来，让 el-image 重新发一次请求就够了。
   */
  function retryActivePage() {
    const pageNo = activePage.value?.page_no
    if (!pageNo || !lazyPages.value[pageNo]) {
      previewRetryKey.value += 1
      return
    }
    const next = { ...lazyPages.value }
    delete next[pageNo]
    lazyPages.value = next
    loadLazyPage(pageNo)
  }

  const sourceFileName = computed(() => detail.value?.file_meta?.file_name || detail.value?.result?.file_name || '-')

  // ── 切片编辑（Markdown 源码 + 实时预览，保存后只回写这一条） ──────────
  const chunkEditor = reactive({ visible: false, seq: null, content: '', original: '', saving: false })

  /** 内容未改或清空时不允许提交：空正文入产物后检索侧会拿到空白切片 */
  const canSaveChunkEdit = computed(() => {
    const text = chunkEditor.content
    return !chunkEditor.saving && text.trim().length > 0 && text !== chunkEditor.original
  })

  function openChunkEditor(chunk) {
    chunkEditor.seq = chunk.seq
    chunkEditor.content = chunk.content || ''
    chunkEditor.original = chunk.content || ''
    chunkEditor.visible = true
  }

  async function saveChunkEdit() {
    const jobId = detail.value?.uuid
    if (!jobId || chunkEditor.seq === null) return
    chunkEditor.saving = true
    try {
      const out = await updateParseChunk(jobId, { seq: chunkEditor.seq, content: chunkEditor.content })
      // 局部回写：只替换这一条，避免整份详情重拉导致选中页与滚动位置丢失
      const hit = resultChunks.value.find((chunk) => chunk.seq === out.seq)
      if (hit) {
        hit.content = out.content
        hit.edited = out.edited
        hit.edited_time = out.edited_time
      }
      ElMessage.success(`切片 #${out.seq} 已保存`)
      chunkEditor.visible = false
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      chunkEditor.saving = false
    }
  }

  // ── 写入知识平台（03.1 等价：产物切片原样入库，不再二次切分） ─────────
  const publishDialog = reactive({ visible: false, saving: false })
  const publishForm = reactive({
    publication_id: '',
    title: '',
    tenant_id: 'gsi-default',
    resource_id: '',
    category: '',
    tags: [],
    owner: '',
    summary: '',
  })

  /** 已修订条数：写入前先告诉用户「改过的正文会一起入库」，避免以为写的是原始解析结果 */
  const editedChunkCount = computed(() => resultChunks.value.filter((chunk) => chunk.edited).length)

  const publishHint = computed(() => {
    const result = detail.value?.result
    if (!result) return ''
    const base = `${resultChunks.value.length} 条切片 · ${editedChunkCount.value} 条已修订`
    return result.publication_id
      ? `${base} · 写入于 ${formatDateTime(result.published_time)}`
      : `${base} · 按产物原样入库，一份产物只能写一次`
  })

  /** 标题缺省：原文件名去扩展名（与后端缺省口径一致） */
  function defaultPublishTitle() {
    const base = String(sourceFileName.value || '').split(/[\\/]/).pop() || ''
    const dot = base.lastIndexOf('.')
    return dot > 0 ? base.slice(0, dot) : base
  }

  function openPublishDialog() {
    Object.assign(publishForm, {
      publication_id: '',
      title: defaultPublishTitle(),
      tenant_id: 'gsi-default',
      resource_id: detail.value?.file_meta?.doc_id || '',
      category: '',
      tags: [],
      owner: '',
      summary: '',
    })
    publishDialog.visible = true
  }

  async function submitPublish() {
    const jobId = detail.value?.uuid
    if (!jobId || publishDialog.saving) return
    publishDialog.saving = true
    try {
      const out = await publishParseChunks(jobId, {
        publication_id: publishForm.publication_id.trim() || null,
        title: publishForm.title.trim() || null,
        tenant_id: publishForm.tenant_id.trim() || null,
        resource_id: publishForm.resource_id.trim() || null,
        category: publishForm.category.trim() || null,
        summary: publishForm.summary.trim() || null,
        tags: publishForm.tags,
        owner: publishForm.owner.trim() || null,
      })
      // 局部回写「已写入」标识：不重拉详情，保留当前选中页与滚动位置
      const result = detail.value?.result
      if (result) {
        result.publication_id = out.publication_id
        result.published_time = out.published_time
      }
      publishDialog.visible = false
      ElMessage.success(`已写入知识平台：${out.publication_id}（${out.chunk_count} 条切片）`)
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      publishDialog.saving = false
    }
  }

  // ── 关联发布单元（反向溯源：用 file_meta.doc_id 比对 publication.resource_id）───
  // 声明顺序：必须在 activeTab 之后（watch 在 setup 阶段立即读取它），且在 openDetail 之前
  const related = reactive({
    loading: false,
    data: null,
    list: [],
  })

  /** 契约任务才有 doc_id；管理台上传的任务没有这个字段，因此不存在可匹配的发布单元 */
  const relatedHint = computed(() => {
    const docId = detail.value?.file_meta?.doc_id
    return docId
      ? `按 doc_id=${docId} 匹配发布单元的 resource_id：线索，不构成强关联`
      : '该任务没有 doc_id（管理台上传），不参与发布单元匹配'
  })

  async function loadRelated() {
    const docId = detail.value?.file_meta?.doc_id
    if (!docId) {
      related.list = []
      return
    }
    related.loading = true
    try {
      const result = await getPublicationList({ resource_id: docId, page_size: 20 })
      related.data = result
      related.list = result.items || []
    } catch {
      related.list = []
    } finally {
      related.loading = false
    }
  }

  watch(activeTab, (name) => {
    if (name === 'publications' && related.data === null) {
      loadRelated()
    }
  })

  async function openDetail(row) {
    detail.value = null
    detailVisible.value = true
    detailLoading.value = true
    // 失败的任务直接落到步骤页签：失败原因与「从此步重跑」都在那里
    activeTab.value = row.status === 'failed' ? 'steps' : 'fileMeta'
    // 三栏联动状态随任务切换重置，避免沿用上一条任务的选中页
    activePageKey.value = null
    previewRetryKey.value = 0
    // 按需页图的缓存也随任务切换清空：预签名地址不跳任务复用，旧地址在新任务里必定 404
    lazyPages.value = {}
    lazyLoadingPage.value = null
    lazyError.value = ''
    lazyPending.clear()
    chunkEditor.visible = false
    publishDialog.visible = false
    pdfPreview.visible = false
    retrying.value = false
    stepsLoading.value = false
    related.data = null
    related.list = []
    try {
      detail.value = await getParseJobDetail(row.uuid)
    } catch {
      // 请求拦截器已统一提示错误
    } finally {
      detailLoading.value = false
    }
  }

  return {
    // 列表与查询
    loading,
    list,
    total,
    pagination,
    query,
    load,
    search,
    reset,
    handlePageChange,
    handleSizeChange,
    resourceTypeOptions,
    statusOptions,
    resourceTypeLabel,
    statusLabel,
    statusTagType,
    progressStatus,
    formatFileSize,
    // 新建解析
    createVisible,
    creating,
    uploadRef,
    createFileList,
    createForm,
    openCreate,
    handleFileExceed,
    submitCreate,
    // 详情与步骤台账
    detailVisible,
    detailLoading,
    detail,
    activeTab,
    retrying,
    stepsLoading,
    pdfPreview,
    openStepPreview,
    openNormalizedPreview,
    stepLabel,
    stepStatusLabel,
    stepTagType,
    formatDuration,
    stepSummary,
    stepAttempts,
    failedStep,
    normalizedPreviewUrl,
    canRetry,
    canReslice,
    retryLabel,
    stepTimelineHint,
    artifactImageUrls,
    artifactMeta,
    artifactEmptyHint,
    openArtifact,
    refreshSteps,
    retryFromStep,
    resliceChunks,
    // 页图与切片联动
    pageItems,
    resultChunks,
    activePageKey,
    previewRetryKey,
    pageGroups,
    activeGroup,
    pageChunks,
    lazyLoading,
    lazyError,
    loadLazyPage,
    activePage,
    previewList,
    activePageIndex,
    previewHint,
    retryActivePage,
    sourceFileName,
    chunkPageText,
    chunkExcerpt,
    // 切片编辑
    chunkEditor,
    canSaveChunkEdit,
    openChunkEditor,
    saveChunkEdit,
    // 写入知识平台
    publishDialog,
    publishForm,
    editedChunkCount,
    publishHint,
    openPublishDialog,
    submitPublish,
    // 关联发布单元
    related,
    relatedHint,
    openDetail,
  }
}

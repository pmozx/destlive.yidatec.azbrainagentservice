/**
 * `parseJobModel.js` 的口径测试（Node 内置测试运行器，零依赖）。
 * 覆盖查询参数裁剪、状态/步骤标签映射、耗时与步骤说明格式化、步骤轮次与页图分组 reducer。
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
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
  resolvePreviewUrl,
  resourceTypeLabel,
  statusLabel,
  statusTagType,
  stepLabel,
  stepStatusLabel,
  stepSummary,
  stepTagType,
} from './parseJobModel.js'

test('buildQueryParams 只下发有值的筛选条件', () => {
  const params = {
    page_no: 2,
    page_size: 20,
    uuid: '',
    resource_type: 'faq',
    status: '',
    error_code: 'E1',
    file_name: '合同',
    doc_id: '',
    version_id: '',
    tenant_id: 'gsi-default',
    file_id: '',
    metadata_key: 'doc_type',
    metadata_value: '',
  }
  assert.deepEqual(buildQueryParams(params), {
    page_no: 2,
    page_size: 20,
    resource_type: 'faq',
    error_code: 'E1',
    file_name: '合同',
    tenant_id: 'gsi-default',
    metadata_key: 'doc_type',
  })
})

test('formatFileSize 按 B / KB / MB 换算，缺失与非法值给横线', () => {
  assert.equal(formatFileSize(0), '0 B')
  assert.equal(formatFileSize(512), '512 B')
  assert.equal(formatFileSize(1024), '1.0 KB')
  assert.equal(formatFileSize(2048), '2.0 KB')
  assert.equal(formatFileSize(1024 * 1024), '1.0 MB')
  assert.equal(formatFileSize(3.5 * 1024 * 1024), '3.5 MB')
  assert.equal(formatFileSize(null), '-')
  assert.equal(formatFileSize(undefined), '-')
  assert.equal(formatFileSize(''), '-')
  assert.equal(formatFileSize(-1), '-')
  assert.equal(formatFileSize('abc'), '-')
})

test('状态与资源类型标签映射保留未知值兜底', () => {
  assert.equal(statusLabel('queued'), '排队中')
  assert.equal(statusLabel('weird'), 'weird')
  assert.equal(statusLabel(''), '-')
  assert.equal(statusTagType('failed'), 'danger')
  assert.equal(statusTagType('weird'), 'info')
  assert.equal(resourceTypeLabel('faq'), 'FAQ')
  assert.equal(resourceTypeLabel(undefined), '-')
})

test('progressStatus 只映射成功与失败', () => {
  assert.equal(progressStatus({ status: 'succeeded' }), 'success')
  assert.equal(progressStatus({ status: 'failed' }), 'exception')
  assert.equal(progressStatus({ status: 'running' }), undefined)
})

test('步骤标签与状态标签映射保留未知值兜底', () => {
  assert.equal(stepLabel('preprocess'), '文档预处理（LibreOffice → PDF）')
  assert.equal(stepLabel('unknown'), 'unknown')
  assert.equal(stepLabel(''), '-')
  assert.equal(stepStatusLabel('running'), '运行中')
  assert.equal(stepStatusLabel('unknown'), 'unknown')
  assert.equal(stepStatusLabel(''), '-')
  assert.equal(stepTagType('skipped'), 'info')
  assert.equal(stepTagType('unknown'), 'info')
})

test('formatDuration 毫秒原样、过一秒换秒、非法值给横线', () => {
  assert.equal(formatDuration(500), '500 ms')
  assert.equal(formatDuration(1000), '1.0 s')
  assert.equal(formatDuration(183000), '183.0 s')
  assert.equal(formatDuration(0), '0 ms')
  assert.equal(formatDuration(null), '-')
  assert.equal(formatDuration(undefined), '-')
  assert.equal(formatDuration('abc'), '-')
})

test('stepSummary 失败原因优先，成功按字段顺序拼轻量元数据', () => {
  assert.equal(stepSummary({ error_message: '解析失败', detail: { pages: 3 } }), '解析失败')
  assert.equal(stepSummary({}), '-')
  assert.equal(stepSummary({ detail: { kind: 'txt' } }), 'txt')
  assert.equal(
    stepSummary({
      detail: {
        kind: 'docx',
        converted: true,
        normalized_bytes: 123,
        parser: 'MinerU',
        page_map_source: 'pdf-text',
        pages: 5,
        chars: 1200,
        images: 0,
        section_chunks: 3,
        chunks: 0,
        title: 'VPN申请',
        markdown: 'full.md',
      },
    }),
    '已转 PDF（docx） · PDF 已归档 · MinerU · 页码按 PDF 回填 · 5 页 · 1200 字 · 0 张图 · 3 个段落 · 0 条切片 · VPN申请 · 已归档',
  )
})

test('groupStepAttempts 轮次倒序、组内保序并统计失败步数', () => {
  const steps = [
    { step: 'extract', attempt: 1, status: 'succeeded' },
    { step: 'chunk', attempt: 2, status: 'failed' },
    { step: 'persist', attempt: 2, status: 'skipped' },
    { step: 'preprocess', status: 'failed' },
  ]
  const groups = groupStepAttempts(steps)
  assert.deepEqual(
    groups.map((group) => group.attempt),
    [2, 1],
  )
  assert.deepEqual(
    groups[0].steps.map((row) => row.step),
    ['chunk', 'persist'],
  )
  assert.equal(groups[0].failed, 1)
  assert.equal(groups[1].failed, 1)
  assert.deepEqual(groupStepAttempts(undefined), [])
})

test('failedStepIn 只认当前轮次的失败步骤', () => {
  const failed = { step: 'extract', attempt: 1, status: 'failed' }
  const steps = [failed, { step: 'chunk', attempt: 2, status: 'succeeded' }]
  assert.equal(failedStepIn(steps, 1), failed)
  assert.equal(failedStepIn(steps, 2), null)
  assert.equal(failedStepIn(undefined, 1), null)
})

test('pickNormalizedPreviewRow 优先当前轮次，历史轮次兜底最近一条', () => {
  const first = { step: 'preprocess', attempt: 1, preview_url: '/a.pdf' }
  const second = { step: 'preprocess', attempt: 2, preview_url: '/b.pdf' }
  const steps = [first, second, { step: 'extract', attempt: 2, preview_url: '/c.pdf' }]
  assert.equal(pickNormalizedPreviewRow(steps, 2), second)
  assert.equal(pickNormalizedPreviewRow(steps, 3), second)
  assert.equal(pickNormalizedPreviewRow([{ step: 'extract', preview_url: '/c.pdf' }], 1), null)
  assert.equal(pickNormalizedPreviewRow(undefined, 1), null)
})

test('resolvePreviewUrl 空值给空串、绝对地址原样、相对路径补 API 前缀', () => {
  assert.equal(resolvePreviewUrl('', '/api/v1'), '')
  assert.equal(resolvePreviewUrl('/kb/parse/pdf/1', '/api/v1'), '/api/v1/kb/parse/pdf/1')
  assert.equal(resolvePreviewUrl('kb/parse/pdf/1', '/api/v1'), '/api/v1/kb/parse/pdf/1')
  assert.equal(resolvePreviewUrl('https://oss.example/x.pdf', '/api/v1'), 'https://oss.example/x.pdf')
  assert.equal(resolvePreviewUrl('http://oss.example/x.pdf', '/api/v1'), 'http://oss.example/x.pdf')
})

test('chunkPageText 区分未标注、单页与跨页', () => {
  assert.equal(chunkPageText({}), '未标注页码')
  assert.equal(chunkPageText(null), '未标注页码')
  assert.equal(chunkPageText({ page_from: 3 }), '第 3 页')
  assert.equal(chunkPageText({ page_from: 3, page_to: 3 }), '第 3 页')
  assert.equal(chunkPageText({ page_from: 2, page_to: 4 }), '第 2-4 页')
})

test('chunkExcerpt 去 Markdown 标题、压空白、超长截断', () => {
  assert.equal(chunkExcerpt({ content: '## 一级标题\n\n正文   多空白' }), '一级标题 正文 多空白')
  assert.equal(chunkExcerpt({ content: 'abcdefghijklmnopqrstuvwxyz' }, 10), 'abcdefghij…')
  assert.equal(chunkExcerpt({ content: '' }), '（空切片）')
  assert.equal(chunkExcerpt(null), '（空切片）')
})

test('groupChunksByPage 按起始页归并，缺页码单独成组', () => {
  const groups = groupChunksByPage([
    { seq: 1, page_from: 1, page_to: 1, heading: '标题', content: '甲' },
    { seq: 2, page_from: 1, page_to: 3, content: '乙' },
    { seq: 3, content: '丙' },
  ])
  assert.equal(groups.length, 2)

  assert.equal(groups[0].key, 'page-1')
  assert.equal(groups[0].pageNo, 1)
  assert.equal(groups[0].pageText, '第 1 页')
  assert.deepEqual(
    groups[0].chunks.map((chunk) => chunk.seq),
    [1, 2],
  )
  assert.equal(groups[0].summary, '2 条 · 标题')

  assert.equal(groups[1].key, 'unpaged')
  assert.equal(groups[1].pageNo, null)
  assert.equal(groups[1].pageText, '未标注页码')
  assert.equal(groups[1].summary, '1 条')

  assert.deepEqual(groupChunksByPage(undefined), [])
})

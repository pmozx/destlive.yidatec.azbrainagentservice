/**
 * `callbackLedgerModel.js` 的口径测试（Node 内置测试运行器，零依赖）。
 * 覆盖筛选参数裁剪、时间范围传参、回调类型/状态标签映射与时间线节点类型。
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  buildCallbackLedgerParams,
  callbackKindMeta,
  callbackStatusMeta,
  callbackTimelineType,
} from './callbackLedgerModel.js'

test('buildCallbackLedgerParams 只下发有值的筛选条件并裁剪空白', () => {
  assert.deepEqual(
    buildCallbackLedgerParams({
      page_no: 2,
      page_size: 20,
      job_id: '  job-1  ',
      callback_kind: 'succeeded',
      status: '',
      target_url: 'https://gsi.example/callback',
    }),
    {
      page_no: 2,
      page_size: 20,
      job_id: 'job-1',
      callback_kind: 'succeeded',
      target_url: 'https://gsi.example/callback',
    },
  )
})

test('buildCallbackLedgerParams 仅在时间范围完整时下发 started_time 数组', () => {
  assert.deepEqual(
    buildCallbackLedgerParams(
      { page_no: 1, page_size: 10, job_id: '', callback_kind: '', status: '', target_url: '' },
      ['2026-06-01 00:00:00', '2026-06-02 00:00:00'],
    ),
    {
      page_no: 1,
      page_size: 10,
      started_time: ['2026-06-01 00:00:00', '2026-06-02 00:00:00'],
    },
  )
  assert.deepEqual(
    buildCallbackLedgerParams({ page_no: 1, page_size: 10 }, []),
    { page_no: 1, page_size: 10 },
  )
  assert.deepEqual(
    buildCallbackLedgerParams({ page_no: 1, page_size: 10 }, ['2026-06-01 00:00:00']),
    { page_no: 1, page_size: 10 },
  )
})

test('回调类型与台账状态标签映射保留未知值兜底', () => {
  assert.deepEqual(callbackKindMeta('accepted'), { label: '已受理', type: 'info' })
  assert.deepEqual(callbackKindMeta('partial'), { label: '部分成功', type: 'warning' })
  assert.deepEqual(callbackKindMeta('weird'), { label: 'weird', type: 'info' })
  assert.deepEqual(callbackKindMeta(''), { label: '—', type: 'info' })
  assert.deepEqual(callbackStatusMeta('exhausted'), { label: '重试耗尽', type: 'danger' })
  assert.deepEqual(callbackStatusMeta('succeeded'), { label: '成功', type: 'success' })
  assert.deepEqual(callbackStatusMeta(undefined), { label: '—', type: 'info' })
})

test('callbackTimelineType 按状态映射时间线节点类型', () => {
  assert.equal(callbackTimelineType('succeeded'), 'success')
  assert.equal(callbackTimelineType('failed'), 'danger')
  assert.equal(callbackTimelineType('exhausted'), 'danger')
  assert.equal(callbackTimelineType('running'), 'warning')
  assert.equal(callbackTimelineType('unknown'), 'info')
  assert.equal(callbackTimelineType(null), 'info')
})

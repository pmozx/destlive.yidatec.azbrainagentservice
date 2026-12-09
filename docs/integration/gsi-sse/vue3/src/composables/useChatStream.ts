import { ref } from 'vue'
import { parseSse, type SseFrame } from '../sse/sseParser'

export type Phase = 'idle' | 'retrieving' | 'retrieved' | 'generating' | 'done' | 'error'

export interface CitationEntry {
  index: number
  title: string
  summary: string
  page: number
  preview_url: string
}

export interface ChatError {
  code: string
  message: string
  retryable: boolean
}

/** 服务端 ping 15s 一发，留余量：40s 内一个字节都没有就判定连接已死。 */
const HEARTBEAT_TIMEOUT_MS = 40_000

/**
 * 流式问答状态机：消费 BFF 的 SSE 帧，维护阶段提示、正文增量与引用条目。
 *
 * - 正文只做追加渲染，`done.answer` 到达后以终稿覆盖（服务端清洗过引用标记）；
 * - `delta` 用 SSE id（= seq）去重，断线重连后不重复追加；
 * - 断线后凭 operationId 调 /recover，由 BFF 用 #15 回查并合成同一套帧。
 */
export function useChatStream() {
  const phase = ref<Phase>('idle')
  const hits = ref<number | null>(null)
  const answer = ref('')
  const citations = ref<CitationEntry[]>([])
  const usedIndexes = ref<number[]>([])
  const error = ref<ChatError | null>(null)
  const sessionId = ref('')
  const operationId = ref('')
  const streaming = ref(false)

  let controller: AbortController | null = null
  let watchdog: number | undefined
  let lastSeq = 0
  let userStopped = false
  let timedOut = false

  function resetRun() {
    phase.value = 'retrieving'
    hits.value = null
    answer.value = ''
    citations.value = []
    usedIndexes.value = []
    error.value = null
    lastSeq = 0
  }

  async function ask(question: string) {
    if (!question.trim()) return
    stop()
    resetRun()
    await openStream('/api/kb/chat/stream', { sessionId: sessionId.value || undefined, question }, true)
  }

  /** 断线恢复：拿 operationId 让 BFF 回查回执，收到的是同一套 SSE 帧。 */
  async function recover() {
    if (!operationId.value) return
    stop()
    const id = operationId.value
    resetRun()
    operationId.value = id
    await openStream('/api/kb/chat/recover', { operationId: id }, false)
  }

  function stop() {
    if (controller) {
      userStopped = true
      controller.abort()
      controller = null
    }
    clearWatchdog()
    streaming.value = false
  }

  async function openStream(url: string, payload: unknown, captureOperation: boolean) {
    controller = new AbortController()
    userStopped = false
    timedOut = false
    streaming.value = true
    armWatchdog()
    try {
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal,
      })
      if (!response.ok) {
        throw new Error(`BFF 返回 ${response.status}`)
      }
      if (captureOperation) {
        operationId.value = response.headers.get('X-Chat-Operation-Id') ?? ''
      }
      if (!response.body) throw new Error('响应没有可读流')
      for await (const frame of parseSse(response.body, controller.signal)) {
        armWatchdog()
        handleFrame(frame)
        if (phase.value === 'done' || phase.value === 'error') break
      }
      if (phase.value !== 'done' && phase.value !== 'error') {
        phase.value = 'error'
        error.value = { code: 'STREAM_TRUNCATED', message: '连接提前结束，可尝试恢复。', retryable: true }
      }
    } catch (err) {
      if (userStopped) return
      phase.value = 'error'
      if (timedOut) {
        error.value = { code: 'HEARTBEAT_TIMEOUT', message: '40 秒未收到任何事件，连接可能已断开。', retryable: false }
      } else {
        error.value = { code: 'NETWORK_ERROR', message: (err as Error).message, retryable: true }
      }
    } finally {
      clearWatchdog()
      streaming.value = false
    }
  }

  function handleFrame(frame: SseFrame) {
    const data = JSON.parse(frame.data) as Record<string, unknown>
    switch (frame.event) {
      case 'meta': {
        if (typeof data.session_id === 'string') sessionId.value = data.session_id
        if (data.protocol_version !== 2) {
          console.warn(`协议版本 ${String(data.protocol_version)}，本样例按 v2 解析`)
        }
        break
      }
      case 'stage': {
        const stage = String(data.phase)
        if (stage === 'retrieving') phase.value = 'retrieving'
        else if (stage === 'retrieved') {
          phase.value = 'retrieved'
          hits.value = typeof data.hit_count === 'number' ? data.hit_count : 0
        } else if (stage === 'generating') phase.value = 'generating'
        break
      }
      case 'ping':
        break
      case 'delta': {
        const seq = Number(frame.id ?? data.seq ?? 0)
        if (seq && seq <= lastSeq) break
        lastSeq = seq
        answer.value += String(data.text ?? '')
        break
      }
      case 'citations':
        citations.value = (data.citations as CitationEntry[]) ?? []
        break
      case 'done': {
        if (typeof data.answer === 'string') answer.value = data.answer
        usedIndexes.value = (data.used_citation_indexes as number[]) ?? []
        phase.value = 'done'
        break
      }
      case 'error':
        error.value = {
          code: String(data.code ?? 'INTERNAL'),
          message: String(data.message ?? '未知错误'),
          retryable: Boolean(data.retryable),
        }
        phase.value = 'error'
        break
    }
  }

  function armWatchdog() {
    clearWatchdog()
    watchdog = window.setTimeout(() => {
      timedOut = true
      controller?.abort()
    }, HEARTBEAT_TIMEOUT_MS)
  }

  function clearWatchdog() {
    if (watchdog !== undefined) {
      window.clearTimeout(watchdog)
      watchdog = undefined
    }
  }

  return { phase, hits, answer, citations, usedIndexes, error, sessionId, operationId, streaming, ask, recover, stop }
}

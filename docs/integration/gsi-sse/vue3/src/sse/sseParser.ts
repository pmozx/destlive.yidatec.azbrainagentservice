/** SSE 帧：event 名 + 可选 id（delta 的 seq）+ 原始 data 文本。 */
export interface SseFrame {
  id?: string
  event: string
  data: string
}

/**
 * 按 SSE 规范把字节流切成帧。
 *
 * 只用 fetch + ReadableStream：POST 且需要自定义头，原生 EventSource 做不到。
 * 帧以空行分隔（兼容 CRLF）；多行 data 用 \n 拼接；注释行（: 开头）忽略。
 */
export async function* parseSse(
  body: ReadableStream<Uint8Array>,
  signal?: AbortSignal,
): AsyncGenerator<SseFrame> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  try {
    while (true) {
      if (signal?.aborted) throw new DOMException('aborted', 'AbortError')
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let boundary = findBoundary(buffer)
      while (boundary >= 0) {
        const frameLength = buffer[boundary] === '\r' ? 4 : 2
        const raw = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + frameLength)
        const frame = parseFrame(raw)
        if (frame) yield frame
        boundary = findBoundary(buffer)
      }
    }
    buffer += decoder.decode()
    const tail = parseFrame(buffer.trim())
    if (tail) yield tail
  } finally {
    reader.releaseLock()
  }
}

function findBoundary(text: string): number {
  const lf = text.indexOf('\n\n')
  const crlf = text.indexOf('\r\n\r\n')
  if (lf < 0) return crlf
  if (crlf < 0) return lf
  return Math.min(lf, crlf)
}

function parseFrame(raw: string): SseFrame | null {
  if (!raw.trim()) return null
  const data: string[] = []
  let event = 'message'
  let id: string | undefined
  for (const line of raw.split(/\r?\n/)) {
    if (!line || line.startsWith(':')) continue
    const colon = line.indexOf(':')
    const field = colon < 0 ? line : line.slice(0, colon)
    let value = colon < 0 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') event = value
    else if (field === 'data') data.push(value)
    else if (field === 'id') id = value
  }
  if (data.length === 0) return null
  return { id, event, data: data.join('\n') }
}

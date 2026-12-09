# Vue 3 流式问答样例

最小前端：`fetch + ReadableStream` 消费 GSI BFF 的 SSE（POST + 自定义头，不用原生 `EventSource`），
实时渲染阶段提示、正文增量、可点击引用，并演示断线恢复。

## 前置条件

- Node 18+
- 先启动同目录的 Spring Boot 样例（默认 `127.0.0.1:8080`）：

```bash
cd ../spring-boot-3
export AI_CONTRACT_SHARED_SECRET='<向 AI 服务部署方索取>'
mvn spring-boot:run
```

## 启动

```bash
cd docs/integration/gsi-sse/vue3
npm install
npm run dev        # http://127.0.0.1:5173
```

BFF 不在 8080 时，在 `.env.local` 里改代理目标（Vite 的 `server.proxy` 只对 dev 生效）：

```
BFF_BASE_URL=http://127.0.0.1:8080
```

生产环境由网关把 `/api` 反代到 BFF，并关闭该路径的响应缓冲（`proxy_buffering off`）。

## 结构

```
src/
├── sse/sseParser.ts           按空行切帧，解析 event / id / data（兼容 CRLF、多行 data）
├── composables/useChatStream.ts  状态机：阶段、增量去重、引用、心跳看门狗、断线恢复
├── components/AnswerBody.vue  正文渲染：`[n]` 命中引用才变锚点，全文不用 v-html
├── components/CitationList.vue  引用条目列表（标题 / 页码 / 摘要）
└── App.vue                    交互与阶段提示
```

## 关键行为

- **阶段提示**：`stage.phase` 依次 `retrieving → retrieved(hit_count) → generating`，首字前就有进度。
- **增量去重**：`delta` 帧的 SSE `id` 即 `seq`，序号不增的帧丢弃；`done.answer` 到达后以终稿覆盖。
- **引用渲染**：`[n]` 只在 `citations` 里有对应编号时变成按钮，点击打开 `preview_url`
  （相对路径 `/kb/documents/...`，经 BFF 映射为 `/api/kb/documents/...`）。
- **心跳看门狗**：服务端约 15s 一个 `ping`；40s 收不到任何帧即判死并中止，提示可恢复。
- **断线恢复**：首次请求的响应头 `X-Chat-Operation-Id` 存在 `operationId`；出错后点"恢复上次回答"
  调 `/api/kb/chat/recover`，BFF 用 `#15` 回查并合成同一套帧，已生成的部分不会重复计费。
- **主动停止**：abort 掉 fetch；服务端继续生成并落库，之后仍可恢复。

## 边界场景

| 场景 | 前端表现 |
| --- | --- |
| 首帧前 4xx | BFF 已翻译成 `error` 帧（如 `UNAUTHORIZED` / `IDEMPOTENCY_CONFLICT`），走同一错误路径 |
| 流中失败 | 收到 `error` 帧，展示 `code` 与 `message`，`retryable=true` 时可直接重问 |
| 检索无证据 | 无 `generating` 阶段，`citations` 为空，正文为无法回答提示 |
| 心跳超时 | 40s 无帧 → 中止并提示"连接可能已断开"，可点恢复 |
| 无预览产物 | 打开预览页得到 404，提示"暂无预览" |
| 协议版本不符 | `meta.protocol_version !== 2` 时控制台告警，仍按 v2 解析 |

## 已知降级

断线恢复与幂等回放走的是 BFF 合成的 `citations`：契约 `done.citations` 只含内部键，
合成侧只能给空标题与 `page=1`。真实流式路径的 `citations` 帧才有完整展示字段。

# GSI BFF 流式问答样例（JDK 17 + Spring Boot 3）

独立最小工程：浏览器 ← SSE → 本 BFF ← WebClient（HMAC 签名）→ 服务大脑 AI 契约 `#16`。
浏览器不持签名密钥，request_id 与签名全部留在服务端。

## 前置条件

- JDK 17+、Maven 3.9+
- 服务大脑 AI 服务已启动（默认 `http://127.0.0.1:8000`）
- 从 AI 服务部署方拿到 `client_id` 与共享密钥（本仓库不提供密钥）

## 配置（全部走环境变量）

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `AI_CONTRACT_BASE_URL` | 否 | `http://127.0.0.1:8000` | AI 服务地址 |
| `AI_CONTRACT_CLIENT_ID` | 否 | `gsi-service` | 签名头 client_id |
| `AI_CONTRACT_SHARED_SECRET` | **是** | 空 | HMAC 共享密钥；为空时启动可过、首次调用直接报配置错误 |
| `AI_TENANT_ID` | 否 | `gsi-default` | 租户 ID |
| `AI_DEMO_USER_ID` | 否 | `1` | 演示用户；预览授权与问答都用它，生产必须换登录态 |
| `AI_PROMPT_TEXT` | 否 | 仅依据参考资料回答… | prompt_text 示例 |
| `SERVER_PORT` | 否 | `8080` | 本 BFF 端口 |

## 启动

```bash
cd docs/integration/gsi-sse/spring-boot-3
export AI_CONTRACT_SHARED_SECRET='<向 AI 服务部署方索取>'
mvn spring-boot:run
```

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/kb/chat/sessions` | 建会话，返回 `{sessionId}` |
| POST | `/api/kb/chat/stream` | 流式问答；请求体 `{sessionId?, question, language?}`，响应头带 `X-Chat-Operation-Id` |
| POST | `/api/kb/chat/recover` | 断线恢复；请求体 `{operationId}`，用 `#15` 回查并合成 SSE |
| GET | `/api/kb/documents/{publication_id}/preview?page=N` | 引用原文预览代理，透传 Range |

`sessionId` 省略时自动建会话。`question` 为空返回 400。

## curl 验证

```bash
# 1. 建会话
curl -s -X POST http://127.0.0.1:8080/api/kb/chat/sessions

# 2. 流式问答（-N 关缓冲）
curl -N -X POST http://127.0.0.1:8080/api/kb/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"question":"年休假怎么计算？"}'

# 3. 断线恢复（替换成上一步响应头里的 operation id）
curl -N -X POST http://127.0.0.1:8080/api/kb/chat/recover \
  -H 'Content-Type: application/json' \
  -d '{"operationId":"<X-Chat-Operation-Id>"}'
```

## 帧透传与规范化

正常路径逐帧透传 `meta / stage / ping / delta / citations / done / error`，`id` 保留（delta 的 seq）。

三种非纯 SSE 的结果由 BFF 归一化，前端只维护一条 SSE 解析路径：

1. **幂等回放**：重试命中已完成请求时，上游返回 `200` JSON + `X-Idempotent-Replay: true`。BFF 合成 `meta → delta(全文) → citations → done` 突发送完。
2. **断线恢复**：`/recover` 走 `#15` 查到 `completed`，同样合成突发；`pending` 回 `INTERNAL_ERROR`（retryable），`failed` 回原错误码。
3. **首帧前失败**：上游 4xx/5xx JSON（如 401 签名错、409 幂等冲突）翻译成 `error` 帧下发，不让前端面对两种错误形态。

> 回放/恢复合成出的 `citations` 是降级载荷：契约 `done.citations` 只有内部键，没有 title/summary/page，合成侧填空标题、`page=1`、预览地址按 `publication_id` 拼。要拿到完整展示字段，只能走真实流式路径的 `citations` 帧。

## 断线恢复路径（示例）

1. 前端拿响应头 `X-Chat-Operation-Id` 存下；
2. 连接中断后调 `POST /api/kb/chat/recover`；
3. BFF 用 `#15` 查 `operation=completion`，2s 间隔、最多 5 分钟（本样例查一次，生产建议轮询）；
4. 前端按收到的合成 SSE 续渲染。

操作表是内存 `ConcurrentHashMap`，重启即丢；生产换成带 TTL 的存储（如 Redis），TTL 至少 5 分钟。

## 与主仓库的关系

样例不接入主链路。主应用代码在 `backend/`；本目录仅用于 GSI 侧对接演示。协议细节见
`00-document/01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/06-GSI流式问答(SSE)对接规范.md`。

## WebFlux 工程等价写法

本样例是普通 MVC 工程（`SseEmitter` 转发，WebClient 只是客户端，线程模型与 GSI 现有工程一致）。
若 GSI 侧是 WebFlux 工程，控制器可直接返回 `Flux<ServerSentEvent<String>>`，把 `AiChatClient.stream`
的帧映射为事件即可，不需要 SseEmitter：

```java
@PostMapping(value = "/api/kb/chat/stream", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
public ResponseEntity<Flux<ServerSentEvent<String>>> stream(@RequestBody StreamRequest request) {
    String operationId = UUID.randomUUID().toString();
    Flux<ServerSentEvent<String>> body = ai.stream(buildAiRequest(request))
            .map(frame -> ServerSentEvent.<String>builder(frame.data())
                    .id(frame.id())
                    .event(frame.event())
                    .build());
    return ResponseEntity.ok()
            .header("X-Chat-Operation-Id", operationId)
            .contentType(MediaType.TEXT_EVENT_STREAM)
            .body(body);
}
```

差异只在生命周期：断开时 `SseEmitter.onCompletion` 换成 Flux 的 `doOnCancel` / `doFinally`
释放上游订阅；幂等回放/`#15` 回查的合成逻辑要改成 `Flux.fromIterable` 帧序列拼进同一流。

## 边界场景速查

| 场景 | 表现 |
| --- | --- |
| 签名密钥未配置 | 首次调用抛配置错误 → `error` 帧 `INTERNAL_ERROR` |
| 签名过期/错误（上游 401） | 首帧前失败 → BFF 转 `error` 帧 `UNAUTHORIZED` |
| 同一 request_id 在途重试（上游 409） | 转 `error` 帧 `IDEMPOTENCY_CONFLICT`，`retryable=true` |
| 检索无证据 | 跳过 `generating`，`citations` 为空，正文为无法回答提示 |
| 心跳 | 检索阶段每 15s 一个 `ping` 帧；前端 40s 无任意帧判定断线 |
| 客户端主动断开 | BFF 断开上游订阅；服务端继续生成并落库，可凭 `#15` 取回执 |
| 无预览产物 | 预览代理透传上游 404，前端提示"暂无预览" |

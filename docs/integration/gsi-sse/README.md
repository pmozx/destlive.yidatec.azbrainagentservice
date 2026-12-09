# GSI SSE 对接样例

`#16`（本侧编号）/ 手册 `#14` 流式问答的 GSI 侧最小可运行样例，配套规范见
`00-document/01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/06-GSI流式问答(SSE)对接规范.md`。

| 目录 | 说明 |
| --- | --- |
| `spring-boot-3/` | JDK 17 + Spring Boot 3 BFF：HMAC 签名、WebClient 消费 SSE、SseEmitter 转发、#13 断线回查、引用预览代理 |
| `vue3/` | Vite + Vue 3 + TS 前端：fetch + ReadableStream 解析 SSE、阶段提示、增量渲染、`[n]` 跳转、心跳看门狗、断线恢复 |

样例不接入主应用（`backend/`），仅演示对接；密钥一律走环境变量，仓库不含真实值。

联调顺序：先起样例 BFF（需 `AI_CONTRACT_SHARED_SECRET`），再起前端；两者单独构建命令见各自 README。

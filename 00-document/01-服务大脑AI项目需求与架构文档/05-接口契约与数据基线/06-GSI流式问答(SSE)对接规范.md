# 06 · GSI 流式问答（SSE）对接规范

> 版本 v1.0 · 2026-12-04
> 性质：**本侧整理的对接规范（补充约定）**，不是契约变更申请。`01-知识平台与AI接口对接说明-v3.md` 仍是字段级唯一事实源；本文覆盖的**流式接口**是 v3 之后新增、手册尚未收录，编号按手册自然序编为 **#14**（本侧内部契约号为 **#16**，代码与提测单使用该号）。**引用预览接口**为 AI 管理端接口，手册同样未收录。以上两处需 GSI 确认后纳入下一版手册。
> 读者：GSI 后端（Spring Boot）联调人员、GSI 前端（Vue）开发人员、AI 侧实现人员。

变更记录：

| 日期 | 版本 | 内容 |
| --- | --- | --- |
| 2026-12-04 | v1.0 | 初版：流式问答 #14 帧协议、幂等与断线回查、引用预览代理、Spring Boot / Vue 集成样例、签名黄金向量 |

---

## 一、分工与边界

1. **浏览器永远不直连 AI 服务**。HMAC 密钥只在 GSI 服务端持有，由 GSI BFF 完成签名调用；前端只访问 GSI 自己的接口。
2. AI 返回**裸 JSON / SSE 帧**，不套 GSI 的 `code / msg / data` 包装。
3. 本文只覆盖**一次流式问答的完整链路**：建会话 → 流式生成（#14）→ 失败/超时回查（#13）→ 引用原文预览。解析、知识写入、检索、重复治理等接口见手册，不在此重复。
4. **#12（非流式生成）保持不变**：`stream` 仍必须为 `false`，传 `true` 返回 `UNSUPPORTED_STREAM`。流式是**新增独立接口 #14**，不是把 #12 的开关打开。GSI 可按需继续使用 #12 作为降级通道，两者入参同口径（#14 不要求 `stream` 字段）。
5. 契约稳定性：#08–#16 的入参、出参与错误文案按契约冻结；任何调整走版本流程并更新本文修订记录。

---

## 二、前置步骤与编号映射

### 2.1 先建会话（手册 #05 / 本侧 #08）

`POST /v1/chat/sessions`，成功返回 **HTTP 201**：

| 字段 | 说明 |
| --- | --- |
| `request_id` / `tenant_id` / `user_id` | 必填，同全链路口径 |
| `title` | 可选，缺省「新对话」，最多 100 字符 |
| `authorization` | 可选（#05 手册标注可选） |
| → `session_id` | **后续 #14 必须携带**；AI 分配的会话 ID，不能使用 GSI 旧会话的 `s-` 前缀 ID |

会话归属只看 `user_id`（GSI 登录用户的数字主键，字符串形式）。字段级细节见手册「七、接口详情 · 05 创建新会话」。

**调用时机**：页面点「新对话」时由 GSI 服务端创建并把 `session_id` 返回给前端；同一会话内的连续提问复用该 ID。

### 2.2 编号映射表

| 用途 | 手册 v3 编号 | 本侧内部编号 | 方法与路径 |
| --- | --- | --- | --- |
| 创建会话 | #05 | #08 | `POST /v1/chat/sessions` |
| 发送问题（非流式，保留） | #12 | #14 | `POST /v1/chat/completions` |
| 查询超时操作结果 | #13 | #15 | `POST /v1/chat/requests/{target_request_id}/query` |
| **发送问题（流式，新增）** | **#14** | **#16** | `POST /v1/chat/completions/stream` |
| **引用原文预览** | 未收录（AI 管理端） | — | `GET /api/v1/kb/documents/{publication_id}/preview` |

> 手册编号沿用原文档卡片编号（无 10 号，非缺漏）。本文正文一律使用手册编号，括号内注明本侧编号。

---

## 三、流式接口 #14（本侧 #16）

### 3.1 端点与请求头

```
POST /v1/chat/completions/stream
Content-Type: application/json; charset=utf-8
Accept: text/event-stream
+ 公共签名五头（见 §9.2，每请求重新生成时间戳、nonce 与签名）
```

签名五头：`X-AI-Signature-Version`（固定 `v1`）、`X-AI-Client-Id`（固定 `gsi-service`）、`X-AI-Timestamp`（13 位 Unix 毫秒，允许前后 5 分钟）、`X-AI-Nonce`（16–128 位字母、数字、下划线或连字符）、`X-AI-Signature`（64 位小写十六进制 HMAC-SHA256）。签名原文见 §9.2。

### 3.2 请求正文

与 #12 同口径，**没有 `stream` 字段**（多带的未知字段按忽略处理）：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `request_id` | string | 是 | GSI 本次操作 ID，同时是幂等键；非空 |
| `tenant_id` | string | 是 | 固定 `gsi-default`（GSI 服务端配置，不是前端参数） |
| `user_id` | string | 是 | GSI 登录用户数字主键，字符串形式；非空 |
| `session_id` | string | 是 | 先调 #05 获得；非空，不能传 GSI 旧 `s-` 前缀 ID |
| `question` | string | 是 | 本轮问题，非空 |
| `prompt_text` | string | 是 | GSI 服务端配置的提示词正文（不是 prompt_id），非空；只写业务约束，不要写输出格式（见 `05-对接细节说明.md` 第二节） |
| `model_key` | string | 是 | **已废弃**：字段保留、必填非空，取值被忽略（传 `default` 或其它值行为一致，非 `default` 仅记 info 日志，不再 400） |
| `authorization` | object | 是 | 短期授权块 |
| `authorization.scope_id` | string | 是 | 本次授权追踪标识，#14 会在 `done` 中原样回显为 `authorization_scope_id` |
| `authorization.issued_at` | integer | 是 | Unix 毫秒 |
| `authorization.expires_at` | integer | 是 | Unix 毫秒；**必须大于 issued_at，且跨度 ≤ 120 秒**；过期拒绝（401） |
| `options` | object | 是 | 输出设置 |
| `options.language` | string | 是 | 回答语言，如 `zh-CN`；非空 |
| `options.max_output_tokens` | integer | 是 | 1–8192 |

请求示例：

```json
{
  "request_id": "request-20261204-0001",
  "tenant_id": "gsi-default",
  "user_id": "42",
  "session_id": "ai-session-001",
  "question": "如何申请 VPN？",
  "prompt_text": "仅依据本轮证据回答",
  "model_key": "default",
  "authorization": {
    "scope_id": "scope-001",
    "issued_at": 1800000000000,
    "expires_at": 1800000120000
  },
  "options": { "language": "zh-CN", "max_output_tokens": 1024 }
}
```

### 3.3 响应头（HTTP 200，流模式）

| 响应头 | 值 | 说明 |
| --- | --- | --- |
| `Content-Type` | `text/event-stream; charset=utf-8` | 流式帧 |
| `X-Stream-Version` | `2` | 协议版本，与首帧 `meta.protocol_version` 一致 |
| `Cache-Control` | `no-cache, no-transform` | 禁止缓存与中间层改写/压缩 |
| `Connection` | `keep-alive` | 长连接 |
| `X-Accel-Buffering` | `no` | 关闭 Nginx 缓冲 |

**GSI 侧前置网关同样要关缓冲**（Nginx `proxy_buffering off;`，`proxy_read_timeout` ≥ 360s），否则帧会攒到流结束才一次性吐出。

**幂等回放是例外**：同一 `request_id` 同正文、且原请求已完成时，返回 **HTTP 200 + `Content-Type: application/json`** 与响应头 `X-Idempotent-Replay: true`，正文为首次 #14 回执（非 SSE）。判定方式：`Content-Type` 是不是 `text/event-stream`（见 §7.2）。

### 3.4 帧格式

```
[id: N\n]            ← 可选，当前只有 delta 帧带（值 = seq）
event: <事件名>\n
data: <单行 JSON>\n
\n                   ← 空行结束一帧
```

- `data` 恒为**单行** UTF-8 JSON（中文不转义），不会出现多行 `data:` 拼接；
- 事件名封闭为 7 种：`meta` / `stage` / `ping` / `delta` / `citations` / `done` / `error`；
- 客户端遇到**未知事件或未知字段一律忽略**（向前兼容），不要因新增帧或新增键解析失败。

---

## 四、事件序列

### 4.1 正常回答

```mermaid
sequenceDiagram
    participant B as GSI BFF
    participant AI as AI 服务
    B->>AI: POST /v1/chat/completions/stream
    AI-->>B: 200 text/event-stream
    AI-->>B: meta（protocol_version=2, request_id, session_id）
    AI-->>B: stage(retrieving)
    AI-->>B: ping*（检索等待期间每约 15s）
    AI-->>B: stage(retrieved, hit_count)
    AI-->>B: stage(generating)
    AI-->>B: delta(seq=1) … delta(seq=n)
    AI-->>B: citations（展示条目，一次）
    AI-->>B: done（终稿 + 协议字段）
```

### 4.2 证据不足（拒答）

`meta → stage(retrieving) → [ping]* → stage(retrieved) → delta(固定拒答文本) → citations(citations=[]) → done(no_evidence=true, finish_reason=no_evidence)`。

- **没有 `stage(generating)`**：检索后直接给出固定拒答话术；
- 拒答文本由 AI 侧固定，不调模型生成；`done.answer` 与 delta 文本一致；
- 页面据此展示「未找到依据」提示，而不是报错。

### 4.3 失败

`meta` 之后任一阶段失败：序列以 **`error` 帧收尾**，**不会再有 `done`**：

```
event: error
data: {"code":"INTERNAL_ERROR","message":"...","retryable":true,"session_id":"ai-session-001"}
```

`code` 是契约错误码（见 §5.7），`message` 面向使用者（不要按文案分支），`retryable=true` 表示**没有写入任何消息**，原样重试安全。

### 4.4 客户端可观测的等待与超时

| 现象 | 触发条件 | 客户端应对 |
| --- | --- | --- |
| `ping` 帧 | 检索阶段等待期间，约每 15 秒一帧 | 忽略内容，可用来重置「无数据」看门狗 |
| 首 token 超时 | 进入 `generating` 后 15 秒无首个 `delta` | 收到 `error`（`INTERNAL_ERROR`，`retryable=true`） |
| 生成停滞 | 相邻 `delta` 间隔超过 30 秒 | 同上 |
| 整条流上限 | 开流到结束超过 300 秒 | 同上，后台任务被回收 |
| 客户端读超时 | — | **建议不设或 ≥ 360 秒**；靠 `ping` 判断链路存活 |

> 浏览器 `fetch` 没有默认超时；若 BFF 设置异步请求超时（如 Spring MVC `spring.mvc.async.request-timeout`），必须 ≥ 360 秒，否则会先于 AI 的 300 秒上限掐断。

---

## 五、帧逐字段说明

### 5.1 `meta`（首帧）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `protocol_version` | integer | 当前 `2` |
| `request_id` | string | 回显请求的 `request_id` |
| `session_id` | string | 本轮落库的会话 ID |

### 5.2 `stage`（阶段帧）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `phase` | string | `retrieving` / `retrieved` / `generating`，只有这三个值 |
| `elapsed_ms` | integer | 开流至今毫秒 |
| `hit_count` | integer | **仅 `retrieved` 阶段出现**：候选命中条数，可能为 0 |

### 5.3 `ping`（心跳）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `elapsed_ms` | integer | 开流至今毫秒 |

只保活，不含业务字段。

### 5.4 `delta`（增量正文）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `seq` | integer | 从 1 连续递增；同一值同时作为 SSE `id:` 行 |
| `text` | string | 本片正文增量（可能是半个词/半个标点，直接拼接） |

### 5.5 `citations`（引用列表，一次）

`citations` 是**展示条目**，只含正文实际引用的条目，在 `done` 之前只发一次；无引用时为空数组：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `index` | integer | 与正文 `[n]` 对应，从 1 连续 |
| `title` | string | 文档标题 |
| `summary` | string | 摘要（超长截断） |
| `page` | integer | 命中切片页码（≥1） |
| `preview_url` | string | 原文预览相对路径，见 §8 |

`citations` 帧内**不含**文档/切片内部主键（`resource_id` / `chunk_id` 等），不能用于再授权；需要逐项校验时用 `done.source_snapshots`。

### 5.6 `done`（收尾帧）

正文 = **#14 响应字段** + 两个协议字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `request_id` | string | 原样回显 |
| `session_id` | string | 会话 ID |
| `user_message_id` / `assistant_message_id` | string | 落库消息 ID；反馈与历史定位用 |
| `status` | string | 固定 `completed` |
| `answer` | string | **终稿全文**；客户端必须用它覆盖流式期间拼接的文本 |
| `citations` | array | 契约引用对象：八元组 + `index` + `citation_id`（共 10 键：`index`、`citation_id`、`resource_type`、`resource_id`、`publication_id`、`record_id`、`version_id`、`revision`、`chunk_id`、`quote`）——**带内部 ID，不用于页面渲染**；渲染用 §5.5 |
| `source_snapshots` | array | 六元组：进入上下文的**全部**来源（含模型未显式引用的），GSI 返回前逐项再授权 |
| `authorization_scope_id` | string | 回显请求的 `authorization.scope_id` |
| `no_evidence` | boolean | `true` = 证据不足拒答 |
| `finish_reason` | string | `stop` / `no_evidence` |
| `used_citation_indexes` | integer[] | 清洗后正文里实际引用的编号，升序；拒答时 `[]` |
| `protocol_version` | integer | `2` |

### 5.7 `error`（错误帧）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | string | 契约错误码，见下表 |
| `message` | string | 面向使用者的说明，不泄漏内部信息 |
| `retryable` | boolean | `true` = 未写入任何消息，原样重试安全 |
| `session_id` | string \| null | 能确定会话时回带 |

流内错误码与处理：

| code | retryable | 含义 | 客户端动作 |
| --- | --- | --- | --- |
| `INVALID_REQUEST` | false | 本轮参数在生成中失效（正常情况下会在首帧前拦掉） | 提示并让用户修改 |
| `NOT_FOUND` | false | 会话在生成期间被删除 | 回「新对话」 |
| `RESULT_EXPIRED` | false | 生成期间会话被清空/删除，结果作废 | 丢弃本轮渲染 |
| `AUTHORIZATION_UNAVAILABLE` | true | 授权计算依赖暂不可用 | 稍后原样重试 |
| `INTERNAL_ERROR` | true | 模型/超时/内部异常 | 稍后原样重试；也可走 §7.3 回查 |

---

## 六、错误处理

### 6.1 首帧前失败（HTTP 4xx/5xx + JSON）

所有校验在写出第一个字节之前完成。此时返回**普通 JSON 错误体**（与 #12 同款，形状见手册「八、业务错误码」）：

| HTTP | code | retryable | 典型原因 |
| --- | --- | --- | --- |
| 400 | `INVALID_REQUEST` | false | 必填缺失/空串、类型错误、`expires_at <= issued_at`、授权跨度 > 120 秒 |
| 400 | `SCOPE_REQUIRED` | false | `authorization` 存在但 `scope_id` 缺失/空白 |
| 401 | `UNAUTHORIZED` | false | 五头缺失、版本/客户端不符、时间戳超窗、nonce 格式错误或重放、签名不符、`authorization` 已过期 |
| 404 | `NOT_FOUND` | false | 会话不存在**或不属于该 user_id**（同一出口，不泄漏存在性） |
| 409 | `IDEMPOTENCY_CONFLICT` | 见说明 | 同 ID 异正文（`false`）/ 原请求仍在处理中（`true`） |
| 503 | `AUTHORIZATION_UNAVAILABLE` | true | AI 侧签名密钥未配置、签名防重放台账不可用 |

**非 200 一律不要当流解析**：先看 HTTP 状态，非 200 读 JSON 错误体；只有 `200 + text/event-stream` 才是帧流。

### 6.2 流内失败

见 §5.7。判定顺序：`error` 帧出现即结束本流，**不再等待 `done`**。

### 6.3 响应形态判定

| HTTP | Content-Type | 含义 |
| --- | --- | --- |
| 200 | `text/event-stream` | 正常帧流 |
| 200 | `application/json` + `X-Idempotent-Replay: true` | 幂等回放：首次 #14 回执（§7.2） |
| 4xx / 5xx | `application/json` | 错误体 |

---

## 七、幂等、断线与结果回查

### 7.1 `request_id` 规则

- 幂等域为**请求域**：`request_id` 唯一标识一次生成操作；**新问题必须换新 ID**，只有「同一问题的重试」才复用原 ID。
- 幂等正文摘要**排除** `authorization.issued_at` / `expires_at`：重试时可以重新签发授权块、重新签名（时间戳、nonce 每次都要新生成），不会因此被判「正文已变」。
- 摘要基于**原始请求字节**：BFF 必须保证「算摘要的正文」与「发出去的正文」是同一份字节（先序列化一次，再签名并发送）。
- `tenant_id` / `user_id` 在重试中也不得变化。

### 7.2 三种重试语义

| 原请求状态 | 同 ID 同正文重试的结果 | 调用方动作 |
| --- | --- | --- |
| 仍在处理中 | **409** `IDEMPOTENCY_CONFLICT`，`retryable=true` | 稍后重试，或转 §7.3 回查 |
| 已完成 | **200 JSON**（首次 #14 回执）+ `X-Idempotent-Replay: true`，**不重放 SSE 字节** | 按完成处理；BFF 可合成 SSE（§7.4） |
| 失败 / 已取消 | 台账已释放，**重新执行**（不会回放失败） | 原样重试即可；仍失败则提示 |

### 7.3 断线续跑与 #13 回查

生成在**服务端后台继续**：客户端断开后任务照样跑完并落库。恢复方式：

`POST /v1/chat/requests/{target_request_id}/query`（手册 #13）

- 路径参数 `target_request_id` = **原生成请求**的 `request_id`；
- 正文：`request_id`（本次查询的**新** ID）+ `tenant_id` + `user_id` + `authorization`；
- 响应 `operation=completion`，`status` ∈ `pending` / `completed` / `failed` / `cancelled`：
  - `completed` 且 `result_visible=true`：`result` 为**结果结构 1**（与 #14 响应同形，含 `answer` / `citations` / `source_snapshots` 等）；
  - `completed` 且 `result_visible=false`：`reason=SOURCE_UNAVAILABLE`（撤权/清理导致不可展示），无 `result`；
  - `failed`：`error{code,message,retryable}`；
  - `pending`：仍在跑。建议每 2 秒轮询一次，每次**新 `request_id`**；总时长超过 5 分钟仍 `pending` 时按失败处理（服务端会回收）。

### 7.4 BFF 归一化（推荐口径）

对 Vue 来说，一次提问应只有**一种**数据形态：SSE 帧流。因此：

- `X-Idempotent-Replay` 的 JSON 回执、以及 #13 的 `completed` 结果，由 **BFF 合成一段 SSE 突发**再发给浏览器：
  `meta` → `delta`（整段 `answer`，`seq=1`）→ `citations` → `done`，随后关闭连接；
- `done` 用 #13/replay 的原始字段填充（`request_id` 等原操作字段），并补 `protocol_version=2`、`used_citation_indexes`（可由 `answer` 里的 `[n]` 正则提取，或取 `citations[].index`）。

**已知降级点**：回执与 #13 结果里的 `citations` 只有契约引用对象（八元组 + `index` + `citation_id`），**不含 `title` / `summary` / `page`**。合成 `citations` 帧时：

1. 若断线发生在 `citations` 帧之后、BFF 已缓存展示条目，直接复用；
2. 否则 `title` 由 BFF 按 `resource_id` / `publication_id` 反查 GSI 库，`page` 缺省 `1`，`preview_url` 按 §8 拼 BFF 代理地址；
3. 接受「恢复后的引用页码可能不精确」；需要精确页码时，应在生成完成前保持连接。

### 7.5 BFF 侧状态建议

- BFF 为每次提问生成并保存 `request_id`（同一 UI 操作的重试/recover 复用，新提问新建）；
- 保存问答状态：`streaming` / `completed` / `failed`，以及收到的 `answer`、`citations`（展示条目）；
- Vue 断线或用户点「恢复」时，BFF 先看本地状态：已完成 → 直接合成突发；否则走 #13 轮询。

---

## 八、引用预览

### 8.1 `preview_url` 语义

`citations` 帧里的 `preview_url` 形如：

```
/kb/documents/{publication_id}/preview?page=3&revision=101
```

- 它是**相对 AI 管理端 API 前缀**的路径，不含 `user_id`；AI 侧按 `user_id` 实时计算授权（与问答同一套权限口径）；
- `page` **只是阅读器定位提示**，不是分页参数，也不是切片边界；
- `revision` 固定预览引用时的历史版本，旧回答的引用原文保持不变；
- 实际 AI 端点：`GET /api/v1/kb/documents/{publication_id}/preview?user_id={uid}&page={n}&revision={r}`，**不走 HMAC 签名**；
- 成功返回 PDF/原件字节流，**支持 `Range`，按块返回 206**；无归档 PDF 时可能 307 重定向到原件地址。

### 8.2 GSI BFF 代理口径（推荐）

浏览器请求 GSI 自己的路由，BFF 服务端补 `user_id` 后转发：

```
浏览器 → GET /api/kb/documents/{publication_id}/preview?page=3&revision=101
BFF    → GET {AI_BASE}/api/v1/kb/documents/{publication_id}/preview?user_id={当前登录用户}&page=3&revision=101
```

| 要点 | 约定 |
| --- | --- |
| 路径 | 建议与 AI 同构（`/kb/documents/.../preview`），前端只需给 `preview_url` 补自己的前缀 |
| 授权 | `user_id` 由 BFF 从登录态取，**禁止取自前端参数** |
| `Range` / `If-Range` | 原样透传；响应透传 `206` + `Content-Range` + `Accept-Ranges`（pdf.js 分块加载必需，漏了会整文件下载） |
| 404 | 表示「不存在**或**无权限」，两者同码，BFF 直接透传，不要区分提示 |
| 307 | 上游指向对象存储原件：可透传给浏览器（注意跨域），或由 BFF 跟随下载后转发（注意大文件与超时） |
| 缓存 | 预览内容随权限变化，不要做跨用户共享缓存 |

---

## 九、Spring Boot 集成

> 可运行样例：`docs/integration/gsi-sse/spring-boot-3`（JDK 17 + Spring Boot 3，含签名、WebClient 流式消费、SseEmitter 转发、#13 断线回查、预览代理）。本章代码节选自该样例，样例已通过 `mvn package`。

### 9.1 总原则

1. **正文只序列化一次**：先 `writeValueAsBytes`，用同一份字节算摘要、签名并发送；签名后再让 Jackson 重序列化（字段顺序、空白、中文转义变化）会直接 401。
2. 每次请求**重新生成**时间戳、nonce 与签名；`authorization` 过期就重签授权块（幂等摘要不含其时间戳）。
3. 流式响应的读超时不要短于 360 秒；连接超时建议 5 秒。

### 9.2 签名工具类

签名原文共 7 行、LF 连接、**末尾无换行**：

```text
v1
gsi-service
{X-AI-Timestamp}
{X-AI-Nonce}
{大写 HTTP 方法}
{原始路径及可选查询字符串}
{请求正文原始字节的 SHA-256 小写十六进制}
```

```java
public final class GsiAiSigner {

    private GsiAiSigner() {}

    public record SignedHeaders(String version, String clientId, String timestamp,
                                String nonce, String signature) {
        public Map<String, String> asMap() {
            return Map.of(
                "X-AI-Signature-Version", version,
                "X-AI-Client-Id", clientId,
                "X-AI-Timestamp", timestamp,
                "X-AI-Nonce", nonce,
                "X-AI-Signature", signature
            );
        }
    }

    /** 每次调用重新生成 timestamp 与 nonce；body 必须是实际发送的原始字节。 */
    public static SignedHeaders sign(String secret, String clientId,
                                     String method, String pathAndQuery, byte[] body) {
        String timestamp = Long.toString(System.currentTimeMillis());
        String nonce = UUID.randomUUID().toString(); // 36 位，含连字符，符合 16–128 位规则
        String canonical = String.join("\n",
                "v1",
                clientId,
                timestamp,
                nonce,
                method.toUpperCase(Locale.ROOT),
                pathAndQuery,
                sha256Hex(body));
        return new SignedHeaders("v1", clientId, timestamp, nonce, hmacSha256Hex(secret, canonical));
    }

    private static String sha256Hex(byte[] data) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String hmacSha256Hex(String secret, String canonical) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return HexFormat.of().formatHex(mac.doFinal(canonical.getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }
}
```

### 9.3 用 WebClient 调用流式接口

```java
@Service
public class AiChatStreamClient {

    private final WebClient webClient;      // baseUrl = ai.contract.base-url，连接超时 5s
    private final ObjectMapper objectMapper;
    private final String clientId;
    private final String sharedSecret;

    public AiChatStreamClient(WebClient aiWebClient, ObjectMapper objectMapper,
                              AiContractProperties props) {
        this.webClient = aiWebClient;
        this.objectMapper = objectMapper;
        this.clientId = props.getClientId();
        this.sharedSecret = props.getSharedSecret();
    }

    /** 返回帧流；回放 JSON 以 AiFrame.replay(...) 单元素出现；上游错误以异常出现。 */
    public Flux<AiFrame> stream(StreamRequest request) {
        byte[] body;
        try {
            body = objectMapper.writeValueAsBytes(request);   // 只序列化这一次
        } catch (JsonProcessingException e) {
            return Flux.error(e);
        }
        String path = "/v1/chat/completions/stream";
        var signed = GsiAiSigner.sign(sharedSecret, clientId, "POST", path, body);

        return webClient.post()
                .uri(path)
                .contentType(MediaType.APPLICATION_JSON)
                .accept(MediaType.TEXT_EVENT_STREAM)
                .headers(h -> signed.asMap().forEach(h::set))
                .bodyValue(body)                              // 原字节，不能用 bodyValue(对象)
                .exchangeToFlux(resp -> {
                    int status = resp.statusCode().value();
                    boolean isSse = MediaType.TEXT_EVENT_STREAM
                            .isCompatibleWith(resp.headers().getContentType());
                    if (status == 200 && isSse) {
                        if ("true".equalsIgnoreCase(resp.headers().firstHeader("X-Idempotent-Replay"))) {
                            return resp.bodyToMono(String.class).map(AiFrame::replay);
                        }
                        return resp.bodyToFlux(new ParameterizedTypeReference<ServerSentEvent<String>>() {})
                                .map(e -> AiFrame.of(e.event(), e.id(), e.data()));
                    }
                    return resp.bodyToMono(String.class)
                            .defaultIfEmpty("")
                            .flatMapMany(json -> Flux.error(new AiUpstreamException(status, json)));
                });
    }
}
```

`AiFrame` 是 `record AiFrame(String event, String id, String data, String replayJson)`；`AiUpstreamException` 携带 HTTP 状态与错误体，由 BFF 统一转成自己的错误响应。

### 9.4 SseEmitter 转发骨架

```java
@RestController
public class ChatStreamController {

    private final AiChatStreamClient client;
    private final ChatRecoveryService recovery;   // #13 回查 + 合成 SSE（§7.4）

    @PostMapping(value = "/api/kb/chat/stream", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public SseEmitter stream(@RequestBody ChatStreamRequest request) {
        SseEmitter emitter = new SseEmitter(0L);   // 0 = 不超时；靠 AI 侧 300s 上限收尾
        ChatOperation op = request.prepare();      // BFF 补 tenant/user/prompt/authorization/request_id

        Disposable subscription = client.stream(op.toAiRequest()).subscribe(frame -> {
            try {
                if (frame.isReplay()) {            // 200 JSON 回执 → 合成帧
                    recovery.synthesize(op, frame.replayJson()).forEach(emitter::send);
                    emitter.complete();
                    return;
                }
                var event = SseEmitter.event();
                if (frame.id() != null) {
                    event.id(frame.id());
                }
                event.name(frame.event()).data(frame.data());   // data 是已序列化的 JSON 字符串
                emitter.send(event);
            } catch (IOException e) {
                emitter.completeWithError(e);
            }
        }, emitter::completeWithError, emitter::complete);

        emitter.onCompletion(subscription::dispose);
        emitter.onTimeout(subscription::dispose);
        emitter.onError(e -> subscription.dispose());
        return emitter;
    }
}
```

要点：

- `event.data(jsonString)` 直接写 `data:` 行，**不要把字符串再序列化成带引号的 JSON**；
- `ping` 帧可以原样转发（浏览器端忽略），也可在 BFF 过滤掉——两种都可以，但**不要**在 BFF 自己的定时器里另发心跳，避免双倍流量；
- `SseEmitter(0L)` 与 `spring.mvc.async.request-timeout`（若设置）都要 ≥ 360 秒；
- 客户端断开时 `subscription.dispose()` 只停转发，不影响 AI 侧后台生成——恢复走 §7.3。

### 9.5 配置项（示意）

```yaml
ai:
  contract:
    base-url: https://ai.internal.example   # 内网地址
    client-id: gsi-service
    shared-secret: ${AI_CONTRACT_SHARED_SECRET}   # 环境变量/密钥管理注入，禁止入库入仓
spring:
  mvc:
    async:
      request-timeout: 360s
```

### 9.6 签名黄金向量（仅自测，不得用于生产）

用固定输入验证签名实现。**注意**：向量比对要求请求正文与下表字节完全一致（紧凑 JSON、无空格、给定键序）；若你们序列化出的字节不同，签名仍可自洽，但不能与本向量直接比对。

固定参数：`secret = demo-shared-secret-2026`，`client_id = gsi-service`，`timestamp = 1800000000000`。

**向量 1：流式请求**

- 方法/目标：`POST /v1/chat/completions/stream`
- nonce：`aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee`
- 正文（单行）：

```json
{"request_id":"request-20261204-0001","tenant_id":"gsi-default","user_id":"42","session_id":"ai-session-001","question":"如何申请 VPN？","prompt_text":"仅依据本轮证据回答","model_key":"default","authorization":{"scope_id":"scope-001","issued_at":1800000000000,"expires_at":1800000120000},"options":{"language":"zh-CN","max_output_tokens":1024}}
```

- 正文 SHA-256：`90a0190fa6a8e97f0989c028c6b255fa9dca44ed7580176b70a383ea9748d4ac`
- 签名原文（7 行）：

```text
v1
gsi-service
1800000000000
aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee
POST
/v1/chat/completions/stream
90a0190fa6a8e97f0989c028c6b255fa9dca44ed7580176b70a383ea9748d4ac
```

- **期望签名**：`8eb67f15a6e57e4bd790bf0b571bad1e67fcff0aa73b4f3e18b39d1f4ea61d22`

**向量 2：GET 空正文**

- 方法/目标：`GET /v1/parse/jobs/job-001`
- nonce：`11111111-2222-4333-8444-555555555555`
- 正文：空字节序列（SHA-256 = `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`）
- **期望签名**：`6ad62ec58a130273091a70d6af0c8528cccf22eb3e62e4d19814730a000a7f3e`

---

## 十、Vue 集成

> 可运行样例：`docs/integration/gsi-sse/vue3`（Vite + Vue 3 + TS，fetch + ReadableStream 解析、阶段提示、增量去重、`[n]` 锚点、40s 心跳看门狗、断线恢复），配套 Spring Boot 样例使用。

### 10.1 对 BFF 的推荐接口

Vue 只与 GSI BFF 交互（字段名可按 GSI 习惯调整，语义保持）：

```
POST /api/kb/chat/stream       → text/event-stream（帧与 §5 同构）
POST /api/kb/chat/recover      → text/event-stream（§7.4 合成突发）
```

请求：`{ "session_id": "...", "question": "..." }`。`request_id`、`tenant_id`、`user_id`、`prompt_text`、`authorization` 全部由 BFF 生成/补全，**AI 的 `request_id` 不暴露给前端**。

恢复用的操作标识由 BFF 自己下发，例如在 `meta` 帧追加 `operation_id` 或响应头 `X-Chat-Operation-Id`；`recover` 请求体为 `{ "operation_id": "..." }`，由 BFF 映射回原 `request_id`。

### 10.2 为什么不能用 `EventSource`

接口是 **POST**，还带业务正文与 `Accept` 头；`EventSource` 只支持 GET 且不能自定义请求头。必须用 `fetch` + `ReadableStream`。

### 10.3 解析器

```ts
export interface SseFrame {
  event: string;
  data: any;
  id?: string;
}

export async function readSse(
  resp: Response,
  onFrame: (frame: SseFrame) => void
): Promise<void> {
  const contentType = resp.headers.get('Content-Type') ?? '';
  if (!resp.ok || !contentType.includes('text/event-stream')) {
    const body = await resp.json().catch(() => null);
    throw new ChatStreamError(resp.status, body?.error?.code, body?.error?.message);
  }
  const reader = resp.body!.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    // 统一换行：部分中间层会把 \n 改写为 \r\n，帧分隔统一按 \n\n 处理
    buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n');
    let cut: number;
    while ((cut = buffer.indexOf('\n\n')) >= 0) {
      const raw = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const frame = parseFrame(raw);
      if (frame) onFrame(frame);
    }
  }
}

function parseFrame(raw: string): SseFrame | null {
  let event = 'message';
  let id: string | undefined;
  const dataLines: string[] = [];
  for (const line of raw.replace(/\r\n/g, '\n').split('\n')) {
    if (!line || line.startsWith(':')) continue;
    const idx = line.indexOf(':');
    const field = idx === -1 ? line : line.slice(0, idx);
    const value = idx === -1 ? '' : line.slice(idx + 1).replace(/^ /, '');
    if (field === 'event') event = value;
    else if (field === 'id') id = value;
    else if (field === 'data') dataLines.push(value);
  }
  if (!dataLines.length) return null;
  try {
    return { event, id, data: JSON.parse(dataLines.join('\n')) };
  } catch {
    return null; // 坏帧丢弃，不要打断整条流
  }
}
```

### 10.4 渲染状态机

| 事件 | 处理 |
| --- | --- |
| `meta` | 记录 `session_id`；校验 `protocol_version`（未知主版本提示升级，不硬失败） |
| `stage` | 更新进度文案：`retrieving`「检索资料中…」、`retrieved`「已检索，命中 N 条」、`generating`「生成中…」 |
| `ping` | 忽略；可重置本地「无数据」看门狗 |
| `delta` | `answer += data.text`（SSE 有序，不必按 `seq` 重排；检测到跳号只记日志） |
| `citations` | 缓存展示条目并渲染引用列表（`data.citations`） |
| `done` | **`answer = data.answer`（覆盖增量）**；`no_evidence` 时展示拒答提示；引用列表用已缓存的 `citations` 帧，缺失时用 `done.citations[].index` 降级；冻结输入框 |
| `error` | 终止渲染，展示 `data.message`；`retryable=true` 时给「重试」按钮（透传原操作由 BFF 复用 `request_id`） |

失败与恢复：

- 网络中断 / 用户点「恢复」：调 `POST /api/kb/chat/recover`（BFF 走 §7.3/§7.4），拿到的仍是同样的帧流，用同一状态机消费；
- 用户主动「停止」：`AbortController.abort()` 中止 fetch；**不要**当成失败提示，服务端会继续生成，BFF 可保留恢复入口。

### 10.5 交互细节

- **粘性滚动**：仅当用户停留在底部附近（距底 < 80px）时自动滚动，否则显示「回到底部」按钮；
- 首字前只显示阶段进度，不要显示「正在输入」骨架满屏；
- 引用条目的跳转：`preview_url` 补 BFF 前缀（见 §8.2），新窗口/侧栏打开 PDF 阅读器，把 `page` 作为初始页提示；
- 渲染回答中的 `[n]`：只做上标标记与引用列表联动，不要把它当 Markdown 链接解析（编号映射以 `citations` 帧为准）。

---

## 十一、边界与版本

1. **版本协商**：以 `meta.protocol_version` 与响应头 `X-Stream-Version` 为准（当前 `2`）。不兼容升级会递增主版本并同步本文；客户端对未知事件、未知字段一律忽略。
2. **无断点重放**：SSE `id:` 只是 `delta` 的帧序号，服务端不支持 `Last-Event-ID` 续传；任何续传需求都走 #13 回查（§7.3）。
3. **一条流对应一次生成**；同一会话并发提问请开并行流（BFF 注意连接池上限与背压）。
4. **非目标**：本文不定义 WebSocket 通道、不做服务端主动推送（会话列表更新等由前端轮询 GSI 自身接口）。
5. **错误文案**：以服务端返回为准，客户端按 `code` / `retryable` 分支，不要匹配 `message` 文本。

---

## 附录 A · 完整 wire 示例

### A.1 正常回答

```text
event: meta
data: {"protocol_version":2,"request_id":"request-20261204-0001","session_id":"ai-session-001"}

event: stage
data: {"phase":"retrieving","elapsed_ms":0}

event: ping
data: {"elapsed_ms":15000}

event: stage
data: {"phase":"retrieved","elapsed_ms":18342,"hit_count":6}

event: stage
data: {"phase":"generating","elapsed_ms":18343}

id: 1
event: delta
data: {"seq":1,"text":"请在服务台提交"}

id: 2
event: delta
data: {"seq":2,"text":" VPN 申请，由负责人审核后开通账号。"}

event: citations
data: {"citations":[{"index":1,"title":"VPN 申请与开通流程","summary":"在服务台提交 VPN 申请，由负责人审核后开通账号。","page":3,"preview_url":"/kb/documents/pub-demo-001/preview?page=3&revision=101"}]}

event: done
data: {"request_id":"request-20261204-0001","session_id":"ai-session-001","user_message_id":"ai-user-001","assistant_message_id":"ai-assistant-001","status":"completed","answer":"请在服务台提交 VPN 申请，由负责人审核后开通账号。[1]","citations":[{"index":1,"citation_id":"c1","resource_type":"document","resource_id":"doc-demo-001","publication_id":"pub-demo-001","record_id":"record-demo-001","version_id":"1","revision":101,"chunk_id":"ai-chunk-001","quote":"在服务台提交 VPN 申请，由负责人审核后开通账号。"}],"source_snapshots":[{"resource_type":"document","resource_id":"doc-demo-001","publication_id":"pub-demo-001","record_id":"record-demo-001","version_id":"1","revision":101}],"authorization_scope_id":"scope-001","no_evidence":false,"finish_reason":"stop","used_citation_indexes":[1],"protocol_version":2}
```

### A.2 证据不足

```text
event: meta
data: {"protocol_version":2,"request_id":"request-20261204-0002","session_id":"ai-session-001"}

event: stage
data: {"phase":"retrieving","elapsed_ms":0}

event: stage
data: {"phase":"retrieved","elapsed_ms":8120,"hit_count":0}

event: delta
data: {"seq":1,"text":"抱歉，在您有权访问的知识库中没有找到足以回答这个问题的依据。建议补充更具体的信息，或联系相关业务同事确认。"}

event: citations
data: {"citations":[]}

event: done
data: {"request_id":"request-20261204-0002","session_id":"ai-session-001","user_message_id":"ai-user-002","assistant_message_id":"ai-assistant-002","status":"completed","answer":"抱歉，在您有权访问的知识库中没有找到足以回答这个问题的依据。建议补充更具体的信息，或联系相关业务同事确认。","citations":[],"source_snapshots":[],"authorization_scope_id":"scope-002","no_evidence":true,"finish_reason":"no_evidence","used_citation_indexes":[],"protocol_version":2}
```

### A.3 失败（流内错误）

```text
event: meta
data: {"protocol_version":2,"request_id":"request-20261204-0003","session_id":"ai-session-001"}

event: stage
data: {"phase":"retrieving","elapsed_ms":0}

event: error
data: {"code":"INTERNAL_ERROR","message":"服务内部错误，请稍后重试。","retryable":true,"session_id":"ai-session-001"}
```

> `message` 示例仅示意，实际文案以服务端为准。

---

## 附录 B · 自查清单

- [ ] 正文序列化一次，签名与发送使用同一份字节
- [ ] 每次请求新 nonce、新时间戳；授权块过期时重签（跨度 ≤120s）
- [ ] 签名原文 7 行、LF 连接、末尾无换行；HEX 小写
- [ ] 非 200 按 JSON 错误体处理；200 + JSON + `X-Idempotent-Replay` 按回放处理
- [ ] 网关关闭缓冲（`proxy_buffering off`、`X-Accel-Buffering` 透传）
- [ ] 异步/读超时 ≥ 360 秒
- [ ] `done.answer` 覆盖流式拼接文本；引用渲染用 `citations` 帧
- [ ] 断线后走 #13 回查 / 回放合成，不重复生成
- [ ] 预览代理透传 `Range` 与 206；`user_id` 服务端注入
- [ ] 签名黄金向量（§9.6）自测通过

---

## 附录 C · 参数速查

| 项 | 值 |
| --- | --- |
| 签名版本 / 客户端标识 | `v1` / `gsi-service` |
| 时间戳 | 13 位 Unix 毫秒，允许 ±300 秒 |
| nonce | 16–128 位 `[A-Za-z0-9_-]` |
| 签名 | HMAC-SHA256，64 位小写 hex |
| `authorization` 跨度 | ≤ 120 秒，`expires_at > issued_at` |
| 流协议版本 | `2`（`X-Stream-Version` / `meta.protocol_version`） |
| 检索期心跳 | 约 15 秒 / 帧 |
| 首 token 超时 | 15 秒 |
| 生成停滞超时 | 30 秒 |
| 单条流上限 | 300 秒 |
| 客户端读超时建议 | 不设或 ≥ 360 秒 |
| #13 轮询建议 | 每 2 秒，每次新 `request_id`，至多 5 分钟 |
| 预览 | 支持 `Range`/206；`page` 仅为定位提示 |

---

## 附录 D · 口径出处

| 内容 | 位置 |
| --- | --- |
| 手册字段级事实源（签名、#05/#12/#13） | `05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md` |
| 帧构造（事件名、阶段、错误码封闭集合） | `backend/app/modules/kb/chat/sse.py` |
| SSE 序列化与响应头 | `backend/app/utils/sse.py` |
| 契约路由（#08–#16） | `backend/app/modules_api/kb/chat/controller.py` |
| 流编排、幂等、台账、错误映射 | `backend/app/modules_api/kb/chat/service.py` |
| 请求/响应 Schema | `backend/app/modules_api/kb/chat/schema.py` |
| 签名算法 | `backend/app/core/security_signature.py`；接入层 `backend/app/modules_api/base/signature.py` |
| 幂等台账语义 | `backend/app/modules_api/base/idempotency.py`、`backend/app/modules/system/idempotency/service.py` |
| 预览接口与回退链 | `backend/app/modules/kb/document_preview/controller.py`、`service.py`、`paths.py` |
| 协议行为基线（测试） | `backend/tests/modules_api/kb/test_chat_stream_contract.py` |

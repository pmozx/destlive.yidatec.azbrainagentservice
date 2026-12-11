# 04-error_code 取值清单（我方交付稿 v0.2）

> **归属**：Q-33（02 / 03 的 `error_code` 取值清单未给出）的交付物。整理方：服务大脑 AI 项目（AI 侧）　日期：2026-12-11
> **适用范围**：02 查询任务状态 · `data.error_code`、03 质检状态与结果回调 · `error_code`，两处共用本表。01 受理拒绝（`rejected[].reason`）与 06 试跑录音态（`RuleTestRecording`）的码位提议见 §五、§六。
> **状态**：v0.2 草案，待 GSI 认可后写入 v3 契约与 OpenAPI 的 `enum`。

---

## 一、口径来源与沿用约定

质检接口是独立契约，`error_code` 的**取值**由我方定义并交付（契约留白）。但以下三条沿用知识平台接口（契约 #01–#16）已与 GSI 对齐的约定，不重新谈判：

| 约定 | 内容 | 出处 |
| --- | --- | --- |
| 码值风格 | 大写下划线，逐字比对（大小写不一致即算差异） | 知识平台接口手册 §七「业务错误码与处理方式」 |
| `retryable` 判定 | 仅「同一请求重试有机会成功」时为 `true`；语义类失败一律 `false` | 同上（仅 `retryable=true` 时自动重试） |
| 信息不外泄 | `error_message` 不回显密钥、签名原文、录音 URL 全文 | 同上「错误响应」约定 |

**为什么不直接复用知识平台的码表**：知识平台的码是**请求级**（回答「这次调用为什么被拒」，配套 HTTP 4xx/5xx 与裸 `{"error":{...}}` 错误体），而 02 / 03 的 `error_code` 是**任务级**（回答「已受理的质检任务为什么没出报告」，HTTP 与外层 `code` 仍是 200）。两者语义维度不同，硬搬会让 `NOT_FOUND` 一类码在 GSI 侧分不清「任务不存在」与「录音取不到」。唯一同名的是 `INTERNAL_ERROR`。

## 二、外层业务码与任务级错误码的分工

| 层 | 载体 | 取值 | 由谁产生 |
| --- | --- | --- | --- |
| 外层 | 02 响应 `code`（integer）、HTTP 状态 | `200` 成功；`40401` 未知任务；400 / 401 / 409 / 503 等 | 请求处理结果，**不进本表** |
| 任务级 | `data.error_code` / `error_code`（string） | 本表 §三 | 异步执行结果，本表管辖 |

一条任务被判 `failed` 时：外层 `code` 仍为 200（02 查询成功 / 03 回调接收成功），失败原因只体现在 `error_code` + `error_message`。

## 三、错误码取值清单（按流水线阶段分组）

| 阶段 | 码值 | 含义 | retryable | 典型 `error_message` |
| --- | --- | --- | --- | --- |
| 录音 | `AUDIO_URL_EXPIRED` | 录音地址已过期或签名失效，取不到文件 | ✅ | 录音地址已过期，请重新签发后重试 |
| 录音 | `AUDIO_DOWNLOAD_FAILED` | 地址有效但下载失败（网络 / 403 / 5xx） | ✅ | 录音下载失败：来源服务返回 403 |
| 录音 | `AUDIO_FORMAT_UNSUPPORTED` | 格式 / 编码 / 采样率不在支持范围 | ❌ | 音频格式不受支持：仅支持 WAV/MP3 8k–48k |
| 录音 | `AUDIO_TOO_LARGE` | 超过体积或时长上限（上限取值见 C-06） | ❌ | 录音超过允许上限（≤200MB / ≤2 小时） |
| 录音 | `NO_RECORDING` | 任务没有可用录音（对齐 06 的 `status=no_recording`） | ❌ | 该通话无录音文件 |
| 转写 | `ASR_FAILED` | ASR 服务调用失败或超时 | ✅ | 录音转写失败：ASR 服务超时 |
| 转写 | `TRANSCRIPT_EMPTY` | 转写成功但文本为空（静音 / 有效语音过短） | ❌ | 转写文本为空，无法执行规则判定 |
| 规则 | `RULE_CATALOG_UNAVAILABLE` | 04 目录连续取不到，无法定规则版本（GSI 邮件 Q-05 已提出） | ✅ | 规则目录暂不可用，请稍后重试 |
| 规则 | `RULE_RELEASE_NOT_FOUND` | `assignment_context[].release_id` 在 04 目录中不存在或已下线 | ❌ | 预选规则版本不存在：categories:12-21 |
| 规则 | `RULE_SET_EMPTY` | 选版结果里没有任何启用规则（`CatalogTeam.status≠1` 或分类全禁用） | ❌ | 所选团队 / 分类当前无启用规则 |
| 执行 | `LLM_FAILED` | 规则执行期间模型调用持续失败（重试耗尽） | ✅ | 规则执行失败：模型服务不可用 |
| 执行 | `JOB_TIMEOUT` | 整任务执行超时 | ✅ | 任务执行超时（超过预算 X 分钟） |
| 受理 | `INTERACTION_CLOSE_TIME_MISSING` | 无子单且 `interaction.close_time` 为 null，选版无基准（Q-28） | ❌ | 无子单且关单时间缺失，无法选版 |
| 终止 | `CANCELLED_BY_REQUEST` | 任务被取消（触发口径待 Q-36 明确） | ❌ | 任务已取消 |
| 兜底 | `INTERNAL_ERROR` | 未归类的内部错误（**沿用知识平台同名码**） | ✅ | 服务内部错误，请稍后重试 |

共 15 个。**不**单列「报告装配失败」「落库失败」等内部环节——一律归 `INTERNAL_ERROR`，细节留在日志。06 是同步接口，其失败走 HTTP 状态与外层 `code`，因此本表**不含**任何 `RULE_TEST_*` 码；整任务超时统一用 `JOB_TIMEOUT`。

## 四、全链路覆盖核对

| 实际会出的失败点 | 对应码 | 出处 |
| --- | --- | --- |
| 01 受理后才知无录音 | `NO_RECORDING` | `RuleTestRecording.no_recording` 同语义 |
| 下载中失败 / 重试 | `AUDIO_DOWNLOAD_FAILED` / `AUDIO_URL_EXPIRED` | 06 的 `retry_count` / `next_retry_at` 同理 |
| ASR 失败 / 空文本 | `ASR_FAILED` / `TRANSCRIPT_EMPTY` | — |
| 04 目录不可用 | `RULE_CATALOG_UNAVAILABLE` | GSI 邮件 Q-05 |
| 预选版本查不到 / 无启用规则 | `RULE_RELEASE_NOT_FOUND` / `RULE_SET_EMPTY` | `CatalogTeam.status` 语义 |
| 规则执行期模型失败 / 任务超时 | `LLM_FAILED` / `JOB_TIMEOUT` | — |
| 无子单且关单时间缺失 | `INTERACTION_CLOSE_TIME_MISSING` | Q-28 |
| 取消 | `CANCELLED_BY_REQUEST` | 枚举含 `cancelled`，但**契约无取消接口** → Q-36 |

## 五、01 受理阶段的码位提议（不新增字段）

`BatchReceipt.rejected[].reason` 是自由文本，契约未给码位。为便于贵方统计受理失败分布，我方建议 `reason` 统一采用 **`码值：中文说明`** 形式，冒号前取自本表，冒号后为可直接展示的说明：

```
INTERACTION_CLOSE_TIME_MISSING：无子单且 interaction.close_time 缺失，无法选版
RULE_RELEASE_NOT_FOUND：预选规则版本 categories:12-21 在目录中不存在
TICKET_DATA_INCONSISTENT：多子单的处理人或 release_id 不一致（若贵方要求我方拒收，见 Q-30）
```

如贵方更希望是独立字段（`rejected[].reason_code`），我方配合，但需要一次契约改动；默认按上面的文本前缀方案，无需改契约。上面三个示例码里，`INTERACTION_CLOSE_TIME_MISSING` 与 `RULE_RELEASE_NOT_FOUND` 见 §三清单，`TICKET_DATA_INCONSISTENT` 仅在 Q-30 裁决为「我方也拒收」时启用，故暂不入表。

## 六、06 试跑录音态的码位提议（需新增字段）

`RuleTestRecording` 有 `status`（`pending` / `downloading` / `ready` / `failed` / `no_recording`）与 `error_message`，**没有 `error_code`**。同一类失败（录音取不到）在 02 / 03 侧有机器码、在 06 侧只有文案。建议贵方新增可选字段：

```json
"recording": {
  "status": "failed",
  "error_code": "AUDIO_URL_EXPIRED",
  "error_message": "录音地址已过期，请重新签发后重试",
  "retry_count": 2,
  "next_retry_at": "2026-12-11T10:12:30+08:00"
}
```

取值即本表「录音」分组。字段落地前，我方在 06 的 `error_message` 里同样按 `码值：文案` 开头，方便贵方需要时解析（登记为 Q-37，⚪ 不阻塞）。

## 七、认可后的落地动作

1. 本表写入 v3 契约：02 的 `JobStatus.error_code` 与 03 的 `Callback.error_code` 补 `enum`，并把 GSI 邮件提出的 `RULE_CATALOG_UNAVAILABLE` 一并落进 OpenAPI（当前只存在于邮件正文）；
2. 我方侧把码表固化为常量与任务状态机映射（与知识平台的错误码表同层管理，但**单独一张表**：任务级码不参与 HTTP 状态推导），并登记到我方术语表；
3. 双方以实际报文验收：联调阶段每条 `failed` 回执的 `error_code` 必须落在本表内，出现表外值按 `INTERNAL_ERROR` 处理并回查。

**如贵方对分组粒度或码值命名有异议**（例如希望把「录音」五个码收敛为一个 `AUDIO_UNAVAILABLE`），请回复指出条目，我方按贵方展示侧的映射成本为准调整。

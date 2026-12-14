# 04-error_code 取值清单（我方交付稿 v0.3）

> **归属**：Q-33（02 / 03 的 `error_code` 取值清单未给出）的交付物。整理方：服务大脑 AI 项目（AI 侧）
> **适用范围**：02 查询任务状态 · `data.error_code`、03 质检状态与结果回调 · `error_code`，两处**共用本表**；01 受理拒绝（`rejected[].reason`）与 06 试跑录音态（`RuleTestRecording`）复用同一批码值，见 §五、§六。
> **状态**：v0.3。GSI 已于 2026-12-11 二轮回复中**认可 02 / 03 共用码表**，本版按该回复修订：补中文映射文案（§三 末列）、修正 `AUDIO_URL_EXPIRED` 的 `retryable`、明确 `NO_RECORDING` 不默认整单失败、把 `TICKET_DATA_INCONSISTENT` 正式入表（§三 受理分组 + §五）、撤回 §六 的补字段请求。
> **2026-12-14 GSI 三轮已结案（Q-33）**：认可本稿 v0.3 的 16 个码、中文映射与可重试判定，**已写入 v3 OpenAPI 的 `enum`（02 / 03 共用）**；GSI 另下发机读文件 `../01-…v3（GSI 提供）/错误码映射_v0.3.json`（与本表 §三 逐字对齐）。§七 的「写入 v3 契约」动作已由 GSI 完成。

---

## 一、口径来源与沿用约定

质检接口是独立契约，`error_code` 的**取值**由我方定义并交付（契约留白）。但以下三条沿用知识平台接口（契约 #01–#16）已与 GSI 对齐的约定，不重新谈判：

| 约定 | 内容 | 出处 |
| --- | --- | --- |
| 码值风格 | 大写下划线，逐字比对（大小写不一致即算差异） | 知识平台接口手册 §七「业务错误码与处理方式」 |
| `retryable` 判定 | 仅「同一请求原样重试有机会成功」时为 `true`；需先由人工或对方恢复条件（重签地址、恢复授权、修数据）的失败一律 `false` | 同上（仅 `retryable=true` 时自动重试）；GSI 二轮回复重申 |
| 信息不外泄 | `error_message` 不回显密钥、签名原文、录音 URL 全文 | 同上「错误响应」约定 |

**为什么不直接复用知识平台的码表**：知识平台的码是**请求级**（回答「这次调用为什么被拒」，配套 HTTP 4xx/5xx 与裸 `{"error":{...}}` 错误体），而 02 / 03 的 `error_code` 是**任务级**（回答「已受理的质检任务为什么没出报告」，HTTP 与外层 `code` 仍是 200）。两者语义维度不同，硬搬会让 `NOT_FOUND` 一类码在 GSI 侧分不清「任务不存在」与「录音取不到」。唯一同名的是 `INTERNAL_ERROR`。

## 二、外层业务码与任务级错误码的分工

| 层 | 载体 | 取值 | 由谁产生 |
| --- | --- | --- | --- |
| 外层 | 02 响应 `code`（integer）、HTTP 状态 | `200` 成功；`40401` 未知任务（贵方收到后停止重试，见 C-05）；400 / 401 / 409 / 503 等 | 请求处理结果，**不进本表** |
| 任务级 | `data.error_code` / `error_code`（string） | 本表 §三 | 异步执行结果，本表管辖 |

一条任务被判 `failed` 时：外层 `code` 仍为 200（02 查询成功 / 03 回调接收成功），失败原因只体现在 `error_code` + `error_message`。

## 三、错误码取值清单（按流水线阶段分组）

末列即贵方要求的**中文映射文案**：我方产出 `error_message` 时按该列取文案，贵方展示端可直接用，也可自行映射。

| 阶段 | 码值 | 含义 | retryable | 中文映射文案（`error_message`） |
| --- | --- | --- | --- | --- |
| 录音 | `AUDIO_URL_EXPIRED` | 录音地址已过期或签名失效，取不到文件 | ❌（二轮修正） | 录音地址已失效，需重新下发地址后再质检 |
| 录音 | `AUDIO_DOWNLOAD_FAILED` | 地址有效但下载失败——**限网络 / 瞬时故障**；权限性 403 需先恢复授权，不按自动重试处理 | ✅（仅瞬时故障） | 录音下载失败：来源服务暂时不可用 |
| 录音 | `AUDIO_FORMAT_UNSUPPORTED` | 格式 / 编码 / 采样率不在支持范围 | ❌ | 音频格式不受支持：仅支持 WAV/MP3 8k–48k |
| 录音 | `AUDIO_TOO_LARGE` | 超过体积或时长上限（上限见 C-06：≤200MB / ≤2 小时） | ❌ | 录音超过允许上限 |
| 录音 | `NO_RECORDING` | 任务没有可用录音（对齐 06 的 `status=no_recording`）。**仅在整单规则全部依赖录音时才终态失败**；否则不出现在本字段，改按 Q-34 的缺失口径在报告内表达（二轮意见：无录音不应一律判整单失败） | ❌ | 该通话无录音文件，录音类规则无法判定 |
| 转写 | `ASR_FAILED` | ASR 服务调用失败或超时 | ✅ | 录音转写失败：转写服务不可用 |
| 转写 | `TRANSCRIPT_EMPTY` | 转写成功但文本为空（静音 / 有效语音过短） | ❌ | 转写文本为空，无法执行规则判定 |
| 规则 | `RULE_CATALOG_UNAVAILABLE` | 04 目录连续取不到，无法定规则版本（贵方邮件 Q-05 提出） | ✅ | 规则目录暂不可用，请稍后重试 |
| 规则 | `RULE_RELEASE_NOT_FOUND` | `assignment_context[].release_id` 在 04 目录中不存在或已下线 | ❌ | 预选规则版本不存在：categories:12-21 |
| 规则 | `RULE_SET_EMPTY` | 选版结果里没有任何启用规则（团队停用或分类全禁用） | ❌ | 所选团队 / 分类当前无启用规则 |
| 执行 | `LLM_FAILED` | 规则执行期间模型调用持续失败（重试耗尽） | ✅ | 规则执行失败：模型服务不可用 |
| 执行 | `JOB_TIMEOUT` | 整任务执行超时 | ✅ | 任务执行超时，请稍后重推 |
| 受理 | `INTERACTION_CLOSE_TIME_MISSING` | 无子单且 `interaction.close_time` 为 null，选版无基准（Q-28 已裁决拒收） | ❌ | 无子单且关单时间缺失，无法选版 |
| 受理 | `TICKET_DATA_INCONSISTENT` | 多子单的处理人 / 业务团队 / `release_id` 不一致，无法合并质检（Q-30 已裁决：贵方推送前拦截、我方也拒收） | ❌ | 多子单的处理人、业务团队或 release_id 不一致，无法合并质检 |
| 终止 | `CANCELLED_BY_REQUEST` | 任务被取消。**本轮仅预留**：契约无取消入口，我方不主动产出该态（Q-36 已裁决） | ❌ | 任务已取消 |
| 兜底 | `INTERNAL_ERROR` | 未归类的内部错误（**沿用知识平台同名码**） | ✅ | 服务内部错误，请稍后重试 |

共 16 个。其中「受理」两码只出现在 01 回执的 `rejected[].reason`（任务未受理成功，因此不会有任务态记录），「终止」的 `CANCELLED_BY_REQUEST` 本轮为预留位。

**不**单列「报告装配失败」「落库失败」等内部环节——一律归 `INTERNAL_ERROR`，细节留在日志。06 是同步接口，其失败走 HTTP 状态与外层 `code`，因此本表**不含**任何 `RULE_TEST_*` 码；整任务超时统一用 `JOB_TIMEOUT`。

## 四、全链路覆盖核对

| 实际会出的失败点 | 对应码 | 出处 |
| --- | --- | --- |
| 01 受理阶段：无子单且缺关单时间 | `INTERACTION_CLOSE_TIME_MISSING` | Q-28（二轮裁决拒收） |
| 01 受理阶段：多子单不一致 | `TICKET_DATA_INCONSISTENT` | Q-30（二轮裁决拒收 + 固定文案） |
| 受理后才知无录音 | `NO_RECORDING`（或按缺失出报告） | Q-33 二轮意见 / Q-34 |
| 下载失败 / 地址失效 | `AUDIO_DOWNLOAD_FAILED` / `AUDIO_URL_EXPIRED` | 06 的 `retry_count` / `next_retry_at` 同理 |
| ASR 失败 / 空文本 | `ASR_FAILED` / `TRANSCRIPT_EMPTY` | — |
| 04 目录不可用 | `RULE_CATALOG_UNAVAILABLE` | 贵方邮件 Q-05 |
| 预选版本查不到 / 无启用规则 | `RULE_RELEASE_NOT_FOUND` / `RULE_SET_EMPTY` | 目录 `status` 语义 |
| 规则执行期模型失败 / 任务超时 | `LLM_FAILED` / `JOB_TIMEOUT` | — |
| 取消 | `CANCELLED_BY_REQUEST`（预留，本轮不产出） | 枚举含 `cancelled` 但无取消接口 → Q-36 |

## 五、01 受理阶段的 `rejected[].reason` 写法（已认可，不新增字段）

贵方二轮已确认：`reason` 采用 **`码值：中文说明`** 形式、不新增字段，并补入 `TICKET_DATA_INCONSISTENT`。我方按此产出，冒号前取自 §三，冒号后为固定文案：

```
INTERACTION_CLOSE_TIME_MISSING：无子单且 interaction.close_time 缺失，无法选版
TICKET_DATA_INCONSISTENT：多子单的处理人、业务团队或 release_id 不一致，无法合并质检
RULE_RELEASE_NOT_FOUND：预选规则版本 categories:12-21 在目录中不存在
```

冒号前的码可用「第一个全大写下划线串」解析；如需我方改成分隔符或其他形状，请回复指出。

## 六、06 试跑录音态的写法（已按二轮意见撤回补字段请求）

`RuleTestRecording` 有 `status`（`pending` / `downloading` / `ready` / `failed` / `no_recording`）与 `error_message`，**没有 `error_code`**。上一版（v0.2）曾建议贵方新增可选字段（登记为 Q-37），二轮已答复**暂不新增**，因此我方撤回该请求，改为：

- 我方在 06 的 `error_message` 里按 **`码值：文案`** 开头（码取 §三「录音」分组），贵方需要机器读取时按冒号解析，不需要则整串展示即可；
- 该对象不产出 `error_code` 键（不是输出空串）。

```json
"recording": {
  "status": "failed",
  "error_message": "AUDIO_URL_EXPIRED：录音地址已失效，需重新下发地址后再质检",
  "retry_count": 2,
  "next_retry_at": "2026-12-11 10:12:30"
}
```

（示例里的时间是北京时间本地字符串、不带时区后缀，按 C-07 二轮结论不再拼接 `+08:00`。）

## 七、双方后续动作

1. **契约侧**：贵方认可后把 §三 的码写进 v3 OpenAPI——02 的 `JobStatus.error_code` 与 03 的 `Callback.error_code` 补 `enum`，并把只存在于邮件正文的 `RULE_CATALOG_UNAVAILABLE` 一并落进机读文件；`cancelled` 分支的必填条件同步说明（本轮不产出，见 Q-36）。
2. **我方侧**：把码表固化为常量与任务状态机映射，与知识平台错误码表同层管理但**单独一张表**（任务级码不参与 HTTP 状态推导）。
3. **验收侧**：联调阶段每条 `failed` 回执的 `error_code` 必须落在本表内，出现表外值按 `INTERNAL_ERROR` 处理并回查；受理失败按 §五 前缀解析。

**如贵方对分组粒度或码值命名有异议**（例如希望把「录音」五个码收敛为一个 `AUDIO_UNAVAILABLE`，或希望 `NO_RECORDING` 完全不进任务态清单），请回复指出条目，我方按贵方展示侧的映射成本为准调整。

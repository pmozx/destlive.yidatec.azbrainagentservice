# 02-Re【服务大脑 AI｜语音质检】接口契约待确认事项清单（附件）

> **留档说明**：邮箱原始档（2026-12-18 经 mcp-email-server 从邮箱读回重建，正文与邮箱原文逐字一致，仅剔除引用的历史邮件；空行、列表标记与编号为排版还原）。
> **事实注记**：本封即 GSI 交付 **v2 契约原件**的邮件（附件 zip 解包为 14 份原件，已归档于历史子目录），并逐项裁决 Q-01 ~ Q-06 与 Q-03；正文「另补充一项近期落地的入参变更：Interaction 增加 close_time，并支持无子单已关闭场景开质检」即 v2 相对 v1 的实质变更。
> **方向**：收件（GSI → AI）
> **发件人**：吴强 <qiang.wu@yidatec.com>
> **收件人**：孟星旭 <xingxu.meng@yidatec.com>
> **抄送**：李高雄 <gaoxiong.li@yidatec.com>
> **时间**：2026-12-10 17:36:56 +08:00（UTC 2026-12-10T09:36:56Z，取自邮件 Received 头）
> **邮件主题**：Re:【服务大脑 AI｜语音质检】接口契约待确认事项清单（附件）
> **附件**：`质检平台AI对接文档_v2.zip`（v2 原件 14 份）
> - 原件存档（解包归档）：[`../01-语音质检需求接口文档（GSI%20提供）/历史存档-2026-12-10-v2/README.md`](../01-语音质检需求接口文档（GSI%20提供）/历史存档-2026-12-10-v2/README.md)（与 zip 内容逐字节一致；zip 本体不另存）
> **Message-ID**：`<AEMAoQC-LaUeyRy0*3ks3qpn.3.1796895416235.Hmail.qiang.wu@yidatec.com>`
> **邮箱 email_id**：`1768189387`
> **In-Reply-To**：`<AIcAqQDnLS*cfNbPpzZ0I4oQ.1.1796885504662.Hmail.xingxu.meng@yidatec.com>`（即 `01` 封）

---

各位好，

关于《语音质检接口契约 · 待确认事项清单》中的阻塞项及 Q-03，我方按当前质检平台实现口径答复如下。另补充一项近期落地的入参变更：Interaction 增加 close_time，并支持无子单已关闭场景开质检。请按条目核对；有异议请直接回对应编号。

**阻塞项答复**

**Q-01 · rule_release_id 构成规则**

- 同意采用前缀 `categories:`。
- 04 目录中单条 `releases[].release_id` 为分类发布记录的纯数字 id（字符串）。01/03 中整包 `rule_release_id` / `assignment_context[].release_id` 为：`categories:` + 各分类发布 id。多分类分隔符为 `-`（不是 `,`），拼接顺序与选版时启用分类顺序一致。
- 示例：`categories:12-21`。

**Q-02 · options.test_only=true 与 06 的关系**

- 正式质检：test_only=false。
- test_only=true 仅用于本地/联调历史回测（完整规则集 + 出报告 + 仍走 03 回调），与 06 不同链路，不建议从 01 移除。
- 06：同步返回、不走正式 03。
- 请贵方确认回测结果是否计入对外业务统计；我方仍按正式回调落结果并幂等接收。

**Q-04 · 03 回调失败重试**

- 同意：最多 3 次、退避 10s / 60s / 300s；达上限停重试，由我方走 02；4xx 不重试转 02；5xx 可退避重试。
- 补充：同一 job_id 终态业务内容一致；每次重试新时间戳与 nonce。我方对 03 按 job_id 幂等接收。

**Q-05 · 04 规则目录缓存**

- 同意短时进程内共享快照（如约 5 秒）；单 job_id 首次执行强制刷新。04 连续失败可 failed + RULE_CATALOG_UNAVAILABLE。
- 补充：我方 01 推送时已按关单时间选版并冻入 assignment_context[].release_id；已提交任务不要求新规则立即回溯生效。

**Q-06 · 多子单选版**

- 不以「仅主子单 close_time」混并选版。
- 有子单：各子单按各自 close_time 选版；处理人或 release_id 不一致则拒绝合并（业务错误）。
- is_primary 仅主展示，不决定规则版本。
- 预选与目录重算不一致时，以我方 01 入参预选为准。

**事实确认**

**Q-03 · 幂等 input 比较**

- 同意规范化 JSON 语义比较。录音 URL 若仅重签变化，建议排除 recording.url / oss_url；若贵方确认受理周期内稳定，可按全量比较并关闭本条。

**新增（请一并确认）**

**Q-xx · Interaction.close_time 与无子单质检**

interaction 增加字段 close_time（北京时间本地字符串；源缺失可为 null）。tickets 允许空数组（minItems: 0）。选版：有子单：仍按 tickets[].bus_team_id + tickets[].close_time；无子单：Interaction 已关闭且 close_time 有效时，按 interaction.bus_team_id + interaction.close_time；assignment_context 仍 1 条，ticket_id=interaction_id，matched_by=interaction_close_time。有子单时其余字段与原契约不变。其余 Q-11～Q-18 原则上同意贵方推荐口径先行；环境/密钥等登记项我方另行补齐(UAT环境还未下发)。

- 请确认后进入联调；建议短会重点对齐 Q-01 分隔符、Q-06 选版、以及新增 close_time/无子单。

谢谢。

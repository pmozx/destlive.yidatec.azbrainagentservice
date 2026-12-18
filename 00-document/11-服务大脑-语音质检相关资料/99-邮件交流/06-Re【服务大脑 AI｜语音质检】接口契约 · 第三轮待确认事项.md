# 06-Re【服务大脑 AI｜语音质检】接口契约 · 第三轮待确认事项

> **留档说明**：邮箱原始档（2026-12-18 经 mcp-email-server 从邮箱读回重建，正文与邮箱原文逐字一致，仅剔除引用的历史邮件；空行、列表标记与编号为排版还原）。
> **事实注记**：本封即 GSI 交付 **v3 契约原件**的邮件（附件 zip 解包为 17 份原件，即当前基线）；正文确认规则级 `status` 字段 v3 正式启用（推翻二轮「本轮不启用」）、`scoring_policy=exclude_not_applicable_v1`、`error_code` 16 码已写入 v3 OpenAPI `enum`。
> **方向**：收件（GSI → AI）
> **发件人**：吴强 <qiang.wu@yidatec.com>
> **收件人**：孟星旭 <xingxu.meng@yidatec.com>
> **抄送**：李高雄 <gaoxiong.li@yidatec.com>
> **时间**：2026-12-14 15:56:20 +08:00（UTC 2026-12-14T07:56:20Z，取自邮件 Received 头）
> **邮件主题**：Re:【服务大脑 AI｜语音质检】接口契约 · 第三轮待确认事项
> **附件**：`质检平台AI对接文档_v3.zip`（v3 原件 17 份，`info.version=2026-12-14-v3`）
> - 原件存档（解包归档）：[`../01-语音质检需求接口文档（GSI%20提供）/README.md`](../01-语音质检需求接口文档（GSI%20提供）/README.md)（本目录根 = 当前基线；与 zip 内容逐字节一致，zip 本体不另存）
> **Message-ID**：`<AJcAmADgLQ2sSGJOGlyREarZ.3.1797234980903.Hmail.qiang.wu@yidatec.com>`
> **邮箱 email_id**：`1768189389`
> **In-Reply-To**：`<APcA1QDSLbApzOYAhmNX54p0.3.1797212963952.Hmail.xingxu.meng@yidatec.com>`（即 `05` 封）

---

各位好，

第三轮确认事项及错误码清单已收到。我方已完成相关接口文档修订、平台代码适配及本地 AI Mock 回归测试，逐项回复如下：

**Q-29：无子单回调样例**

已补齐完整无子单回调样例。无子单及规则全部不适用场景，均须逐条返回冻结规则结果，不允许通过空数组或省略规则表达不适用。

**Q-35：接口说明勘误**

已修订 tickets 允许空数组及无子单按 interaction.close_time 选版的相关说明。

**Q-34：不适用规则计分**

v3 正式增加规则级 status 字段，统一按以下口径执行：

scored：正常计分。missing：计 0 分，纳入评分分母，并注明缺失内容。not_applicable：不参与计分，剔除评分分母，相关分值及通过状态返回 null，通过 reason 说明原因。整个分类不适用时，剔除该分类权重，剩余有效分类按权重重新折算。

整单全部不适用时：

scoring.status=not_scored；total_score、ai_score、summary.total_score 均返回 null；scoring.final_grade、summary.final_grade 均返回「无有效评分」；任务正常完成，报告正常生成，不纳入绩效统计。新计分策略通过 scoring_policy=exclude_not_applicable_v1 启用，双方完成适配后同步开启，历史任务沿用原计分口径。

**C-05：补偿查询**

超过 2 分钟未收到任务状态更新，启动补偿查询。非终态任务每 2 分钟查询一次。连接超时 3 秒，读取超时 15 秒，单次请求总超时上限 20 秒。查询异常采用指数退避，最大间隔 60 分钟。收到终态或 40401 后停止查询，不重复提交任务。

**Q-33：错误码清单**

认可贵方 v0.3 版本的 16 个错误码、中文映射及可重试判定，已纳入 v3 OpenAPI，02、03 共用同一套错误码枚举。

cancelled 状态预留，触发时须返回 error_code=CANCELLED_BY_REQUEST 及 error_message，本期不主动产生该状态。

如有异议，请按对应编号反馈，其余事项沿用前两轮确认结论。

谢谢。

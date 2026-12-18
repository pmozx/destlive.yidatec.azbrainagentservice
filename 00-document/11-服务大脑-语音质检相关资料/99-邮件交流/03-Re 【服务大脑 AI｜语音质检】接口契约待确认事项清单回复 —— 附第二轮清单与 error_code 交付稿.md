# 03-Re 【服务大脑 AI｜语音质检】接口契约待确认事项清单回复 —— 附第二轮清单与 error_code 交付稿

> **留档说明**：邮箱原始档（2026-12-18 经 mcp-email-server 从邮箱读回重建，正文与邮箱原文逐字一致，仅剔除引用的历史邮件；空行、列表标记与编号为排版还原）。
> **事实注记**：正文「感谢贵方 2026-12-11 的答复与 v2 契约原件」为写信口径，邮箱实测 v2 邮件（`02` 封）收到时间为 2026-12-10 17:36:56。附件 2 为 `error_code` 交付稿 **v0.2**；业务目录现行同名文件已升为 v0.3（v0.2 未单独留档，差异见交付稿 §三 状态段）。
> **方向**：发件（AI → GSI）
> **发件人**：孟星旭 <xingxu.meng@yidatec.com>
> **收件人**：吴强 <qiang.wu@yidatec.com>
> **抄送**：李高雄 <gaoxiong.li@yidatec.com>
> **时间**：2026-12-11 10:39:09 +08:00（UTC 2026-12-11T02:39:09Z，取自邮件 Received 头）
> **邮件主题**：Re: 【服务大脑 AI｜语音质检】接口契约待确认事项清单回复 —— 附第二轮清单与 error_code 交付稿
> **附件**：`03-语音质检接口契约待确认事项.md`（第二轮清单）、`04-error_code取值清单（我方交付稿v0.2）.md`
> - 清单存放：[`../02-语音质检业务说明%26需求分析/03-语音质检接口契约待确认事项.md`](../02-语音质检业务说明%26需求分析/03-语音质检接口契约待确认事项.md)（本身即 md，第二轮对外附件版，历史留档不回改）
> - 交付稿存放：[`../02-语音质检业务说明%26需求分析/04-error_code取值清单（我方交付稿）.md`](../02-语音质检业务说明%26需求分析/04-error_code取值清单（我方交付稿）.md)（现行 v0.3，含二轮结论回落）
> **Message-ID**：`<AKAAZgCJLZghKkVEjyroPqrN.3.1796956749971.Hmail.xingxu.meng@yidatec.com>`
> **邮箱 email_id**：`1768189941`
> **In-Reply-To**：`<AEMAoQC-LaUeyRy0*3ks3qpn.3.1796895416235.Hmail.qiang.wu@yidatec.com>`（即 `02` 封）

---

各位好，

感谢贵方 2026-12-11 的答复与 v2 契约原件。第一轮各项我方已按贵方结论更新实现口径，不再重开。我方对 v1 / v2 原件做了逐文件比对，确认 v2 为 v1 的超集（tickets 放宽为空数组、新增 interaction.close_time、两份无子单样例），接口与 schema 无增删。

以下事项需贵方裁决或确认，请按编号邮件回复：

**一、需裁决（阻塞实现）**

Q-27 · 无子单报告的工单字段：tickets[] 可为空后，result.work_order（主子单快照）、result.work_order_detail.primary_ticket、result.summary.work_order_ticket 三处无源可取，且仍在 Report.required 内。我方建议三处分别按 interaction 构造 / 只回 interaction / 留空。请明确：① 三处取值口径；② work_order 是否允许缺省（若允许需同步调整 Report.required）。

**二、需确认口径（我方已按下列方案实现，有异议请指出编号）**

Q-28：无子单且 interaction.close_time 为 null 时，我方在 01 受理阶段拒绝并写入 rejected[]；另请给出 matched_by 完整枚举。

Q-29：贵方 质检结果完整回调示例_无子单.json 的 result 缺 10 个 Report 必填字段，且 rule_results 为空数组却给出 total_score=80；我方以 OpenAPI 的 required 为准补齐。请确认接收端是否做 schema 校验，并修订该样例。

Q-30：多子单的处理人或 release_id 不一致「拒绝合并」，我方理解为贵方推送前拦截，AI 侧仅做一致性告警并按贵方预选 release_id 执行；若需我方拒收，请给出 rejected[].reason 标准文案。

Q-34：06 的 missing / not_applicable 在 03 报告中无状态字段承载，我方按 missing = 0 分并写明缺失字段、not_applicable = 不计入该分类计分处理，两者 evidence 返回空数组。请确认展示端读法一致。

Q-36：02 / 03 的 status 枚举含 cancelled，但契约没有取消任务的入口，且 error_code 只约定「failed 时必填」。我方暂不主动产生该态；若该态用于贵方侧动作，请说明触发方与配套码值（我方预留 CANCELLED_BY_REQUEST）。

Q-35：说明页 01 字段表 tickets 行未标「允许空数组」，04 章节正文仍写「effective_at ≤ 子单 close_time」；我方以 OpenAPI 与贵方邮件为准实现，建议方便时修订说明页。

**三、我方答复贵方**

Q-31：test_only=true 的回测结果不计入对外业务统计，请贵方在报表与看板按 test_only=false 过滤，单通详情页仍可见并标注为回测。

Q-03 余项：幂等摘要剔除 recording.url / oss_url；请确认受理窗口内（我方按 ≤30 分钟设计）是否会重签该 URL，不会则本条关闭。

**四、我方交付：error_code 取值清单（见附件 2）**

按流水线阶段分组共 15 个码（录音 5 / 转写 2 / 规则 3 / 执行 2 / 受理 1 / 终止 1 / 兜底 1），逐码标注是否可重试，02 与 03 共用同一套；RULE_CATALOG_UNAVAILABLE 已纳入。码值风格与 retryable 判定沿用知识平台接口已对齐的口径。请贵方确认四点：① 清单取值是否需要附中文映射文案；② 01 的 rejected[].reason 建议采用 码值：文案 形式（不新增字段）；③ Q-36 的 cancelled 码值；④ Q-37：06 的 RuleTestRecording 只有 error_message、没有 error_code，建议补一个可选字段，取值即清单「录音」分组。

**五、联调前置**

C-01：请给出 UAT 环境基地址与部署前缀、03 回调完整路径、HMAC 密钥交换流程的预计下发时间，我方据此排联调窗口；另需 C-02 / C-03 / C-05 / C-06 / C-07 的对应信息，详见附件 §七。

未收到异议的条目，我方按附件口径实现，联调时以实际报文验收。附件 1 为第二轮清单全文（Q 类 31 条 + C 类 7 条，含第一轮结论回执），条目编号沿用第一轮，新增项自 Q-27 起，下一轮从 Q-38 起顺延。

谢谢。

孟星旭 · 服务大脑 AI 项目 后端与接口对接

孟星旭
xingxu.meng@yidatec.com

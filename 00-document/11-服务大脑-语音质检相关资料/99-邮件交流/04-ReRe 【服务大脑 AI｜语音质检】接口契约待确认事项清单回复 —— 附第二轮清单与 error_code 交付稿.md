# 04-ReRe 【服务大脑 AI｜语音质检】接口契约待确认事项清单回复 —— 附第二轮清单与 error_code 交付稿

> **留档说明**：邮箱原始档（2026-12-18 经 mcp-email-server 从邮箱读回重建，正文与邮箱原文逐字一致，仅剔除引用的历史邮件；空行、列表标记与编号为排版还原）。
> **事实注记**：本封无附件，逐项裁决第二轮 Q-27 / Q-28 / Q-29 / Q-30 / Q-31 / Q-34 / Q-35 / Q-36 / Q-37 余项、`error_code` 交付稿反馈与 C-01 ~ C-07；其中**三处否决我方原推荐口径**（Q-30 要求 AI 侧也拒收、Q-34 `not_applicable` 剔除分母、Q-37 不新增 `RuleTestRecording.error_code`）。
> **方向**：收件（GSI → AI）
> **发件人**：吴强 <qiang.wu@yidatec.com>
> **收件人**：孟星旭 <xingxu.meng@yidatec.com>
> **抄送**：李高雄 <gaoxiong.li@yidatec.com>
> **时间**：2026-12-11 17:33:09 +08:00（UTC 2026-12-11T09:33:09Z，取自邮件 Received 头）
> **邮件主题**：Re:Re: 【服务大脑 AI｜语音质检】接口契约待确认事项清单回复 —— 附第二轮清单与 error_code 交付稿
> **附件**：无
> **Message-ID**：`<AJoAtgDsLckkOgarH18OvKqq.3.1796981589547.Hmail.qiang.wu@yidatec.com>`
> **邮箱 email_id**：`1768189388`
> **In-Reply-To**：`<AKAAZgCJLZghKkVEjyroPqrN.3.1796956749971.Hmail.xingxu.meng@yidatec.com>`（即 `03` 封）

---

各位好，

第二轮事项逐项回复如下，第一轮结论不再重开。

**接口与实现口径**

**Q-27**：`work_order` 必填，按 interaction 构造，`external_ticket_id=interaction_id`；`work_order_detail` 保留 interaction，省略 primary_ticket；`summary` 省略 work_order_ticket。后两项为可选字段，无需调整 Report.required。

**Q-28**：同意无子单且缺关单时间时01拒收。`matched_by` 完整取值为 assigned_id_to_username、`interaction_close_time`。

**Q-29**：接收端有必填结构及业务校验。已补充完整无子单样例并通过原 v2 OpenAPI 校验，补齐既有字段，不新增接口要求。

**Q-30**：我方推送前拦截，AI侧也需拒收，不能仅告警。`reason` 统一为：`TICKET_DATA_INCONSISTENT：多子单的处理人、业务团队或 release_id 不一致，无法合并质检`。

**Q-34**：业务资料 missing 按0分并注明缺失字段；技术失败不按缺失扣分。`not_applicable` 建议剔除评分分母，不能等价为满分；整个分类不适用则剔除分类权重，整单不适用则标记“无有效评分”、不计入绩效。状态字段及空分数表达另行补充契约确认，当前默认不启用。

**Q-35**：同意修订说明页，明确允许空子单数组及父单关单时间选版，属于文档勘误。

**Q-36**：同意暂不主动产生 cancelled；`CANCELLED_BY_REQUEST` 仅预留，本轮不新增取消入口。

**Q-31**：同意回测不计入对外统计及绩效，详情保留并标注回测。我方统计过滤及展示完成专项核验后确认验收。

**Q-03余项**：录音地址长期有效，受理窗口内无需因过期重签；同意幂等摘要排除 recording.url / oss_url，本项可关闭。

**错误码清单**

认可02/03共用码表，请附中文映射文案。01采用 码值：中文说明，不新增字段，并补入 TICKET_DATA_INCONSISTENT。CANCELLED_BY_REQUEST 按 Q-36 暂作预留。过期地址、权限性403须恢复地址或授权后再重试；无录音不应一律判整单失败。**Q-37**：暂不新增 RuleTestRecording.error_code，继续使用 error_message，可按 码值：文案 返回。

**联调前置**

**C-01**：目前无法提供具体 UAT 环境下发时间，环境就绪后另行通知。**C-02**：沿用知识库已对齐的密钥交互方式。**C-03**：录音地址长期有效，无需因任务执行期间过期而重签。**C-05**：02返回 40401 后停止重试；查询频率及单次超时另行确认。**C-06**：同意贵方建议：单批≤50条、录音≤200MB／≤2小时、并发≤20；请明确并发上限对正式质检和06试跑的分配口径。**C-07**：严格要求双方服务器时钟同步；北京时间本地字符串严格按 UTC+08:00 墙钟解释，不带时区后缀的字段不额外拼接 +08:00。真实 AI/UAT 联调待环境就绪，联调时给出测试环境访问接口地址。

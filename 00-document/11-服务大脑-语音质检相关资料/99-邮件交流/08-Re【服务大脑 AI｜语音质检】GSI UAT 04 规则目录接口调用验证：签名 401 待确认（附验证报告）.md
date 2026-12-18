# 08-Re【服务大脑 AI｜语音质检】GSI UAT 04 规则目录接口调用验证：签名 401 待确认（附验证报告）

> **留档说明**：邮箱原始档（2026-12-18 经 mcp-email-server 从邮箱读回重建，正文与邮箱原文逐字一致，仅剔除引用的历史邮件；空行、列表标记与编号为排版还原）。
> **事实注记**：本封即 `51` 目录统一口径中引用的「`08` 回复」（原编号 `06`）；逐项确认 UAT 03/04 外部地址、`/gsi-test-api/`→`/gsi-api/` 重写后签名、Client ID `ai-service` 无需注册、共享密钥统一为知识平台配置双向沿用、签名实现与总则一致、03/04 已完成开发待 UAT 更新部署、鉴权失败 HTTP 200 + 业务码 401、支持 HTTP/1.1。
> **方向**：收件（GSI → AI）
> **发件人**：吴强 <qiang.wu@yidatec.com>
> **收件人**：孟星旭 <xingxu.meng@yidatec.com>
> **抄送**：李高雄 <gaoxiong.li@yidatec.com>
> **时间**：2026-12-16 19:29:18 +08:00（UTC 2026-12-16T11:29:18Z，取自邮件 Received 头）
> **邮件主题**：Re:【服务大脑 AI｜语音质检】GSI UAT 04 规则目录接口调用验证：签名 401 待确认（附验证报告）
> **附件**：无
> **Message-ID**：`<AAcANABrLbk2EON5PVPee4o5.3.1797420558742.Hmail.qiang.wu@yidatec.com>`
> **邮箱 email_id**：`1768189395`
> **In-Reply-To**：`<AOcAtgCULT20rXlNo7d6x4r4.3.1797397348246.Hmail.xingxu.meng@yidatec.com>`（即 `07` 封）

---

各位好，

验证报告已收到。我方已完成签名机制及密钥配置核查与调整，语音质检平台与知识平台保持一致。逐项回复如下：

1. UAT 接口地址

确认访问地址如下：

- 03：`POST http://119.3.181.134:39400/gsi-test-api/internal/ai/qc-callback`
- 04：`GET http://119.3.181.134:39400/gsi-test-api/internal/ai/qc-rules`

2. 签名路径

Nginx 将 /gsi-test-api/ 重写为 /gsi-api/，请按重写后的路径签名：

- 03：`/gsi-api/internal/ai/qc-callback`
- 04：`/gsi-api/internal/ai/qc-rules`

外部访问地址保持不变。

3. Client ID

确认使用 ai-service，无需额外注册。

4. HMAC 共享密钥

已统一为与知识平台相同的密钥配置，双向均沿用知识平台联调密钥，无需单独下发。

5. 签名实现

确认与知识平台及契约总则一致，五个签名头、七行 LF 原文、GET 空正文摘要、HMAC-SHA256 小写 hex、±5 分钟时间窗。

6. 接口启用及响应结构

03、04 均已完成开发，04 成功响应遵循 v3 契约，返回 {code, msg, data: RuleCatalog}。最新配置待 UAT 更新部署后生效。

7. 鉴权失败响应

确认应用层鉴权失败采用 HTTP 200 + 业务码 401，请按业务码判断。

8. HTTP 协议版本

支持 HTTP/1.1，无须切换至 HTTP/2。

本次调整已通过我方本地回归测试。今晚 UAT 更新部署完成后，请沿用知识平台密钥及上述签名路径复测 04 和 03 接口。

谢谢。

各位好，

验证报告已收到。我方已完成签名机制及密钥配置核查与调整，语音质检平台与知识平台保持一致。逐项回复如下：

**1. UAT 接口地址**

确认访问地址如下：

- 03：`POST http://119.3.181.134:39400/gsi-test-api/internal/ai/qc-callback`
- 04：`GET http://119.3.181.134:39400/gsi-test-api/internal/ai/qc-rules`

**2. 签名路径**

Nginx 将 `/gsi-test-api/` 重写为 `/gsi-api/`，请按重写后的路径签名：

- 03：`/gsi-api/internal/ai/qc-callback`
- 04：`/gsi-api/internal/ai/qc-rules`

外部访问地址保持不变。

**3. Client ID**

确认使用 `ai-service`，无需额外注册。

**4. HMAC 共享密钥**

已统一为与知识平台相同的密钥配置，双向均沿用知识平台联调密钥，无需单独下发。

**5. 签名实现**

确认与知识平台及契约总则一致，五个签名头、七行 LF 原文、GET 空正文摘要、HMAC-SHA256 小写 hex、±5 分钟时间窗。

**6. 接口启用及响应结构**

03、04 均已完成开发，04 成功响应遵循 v3 契约，返回 `{code, msg, data: RuleCatalog}`。最新配置待 UAT 更新部署后生效。

**7. 鉴权失败响应**

确认应用层鉴权失败采用 HTTP 200 + 业务码 401，请按业务码判断。

**8. HTTP 协议版本**

支持 HTTP/1.1，无须切换至 HTTP/2。

本次调整已通过我方本地回归测试。今晚 UAT 更新部署完成后，请沿用知识平台密钥及上述签名路径复测 04 和 03 接口。

谢谢。
# 外部方 HMAC 契约的 HTTP 出站客户端归 core/clients/

GSI v3 语音质检契约的 5 个接口里，qc03「状态与结果回调」与 qc04「查询全部团队规则目录」都是 **AI → GSI 方向的出站调用**：AI 用 `ai-service` 身份对 body + headers 做 HMAC 签名、POST / GET 到 `{GSI_BASE_URL}/internal/ai/…`。核心签名算法与五头拼装已经在 `app/core/security_signature.py` 就位（`build_signed_headers` / `canonical_string`），但**没有对应的出站 HTTP 客户端**——AI 侧此前从未主动打过带 HMAC 契约头的外部方，只有 S3 / SiliconFlow 等 SaaS 客户端与内部 `httpx.AsyncClient`。落点若不钉，第一个消费者会就近塞进 `modules/voice/gsi_client/`，第二个消费者会塞进 `modules_gsi/`，出站签名的重试策略、台账写入、错误码翻译就会分叉。

本 ADR 钉住一件事：**外部方 HMAC 契约的出站 HTTP 客户端统一放 `app/core/clients/`，与 S3 / SiliconFlow 同层，不在业务域或 GSI 只读域内私建**。

**Status**: accepted

## Considered Options

- **`app/core/clients/gsi_contract.py`（已采用）**：与既有外部服务客户端（S3、SiliconFlow）同层，是「基础设施」。跨业务域复用（AI 预测系统、座席 CTI 后续都可能有 outbound 契约需求）不需要重新起头；重试退避 / 台账写入 / 错误码翻译有唯一落点。
- **`app/modules_gsi/qc_rules/client.py`**：否决。`modules_gsi/` 的语义边界由 ADR-0001 已经钉死为「GSI 数据库表在本服务里的只读引用」，是**表模型**域；把 HTTP 客户端塞进去会让「进 modules_gsi 找什么」变成两件事——找表模型和找客户端，破坏该域语义。
- **`app/modules/voice/gsi_client/`**：否决。语音质检是第一个消费者但不是唯一。就近放在业务域里意味着 AI 预测系统下一个 outbound 契约（DC-04 场景）要另起一套 `journey/gsi_client/`，重演 ADR-0002 处理过的「两套基座各写一遍」的模式；且业务域 service 会直接依赖外部方 URL 与签名细节，单元测试替换困难。
- **`app/core/http/gsi.py` 新起一层 `core/http/`**：否决。现有 `core/clients/` 已经是外部 HTTP 客户的落点，另开平行目录是新增分裂不是消除。

## Consequences

- **首个客户端**：`app/core/clients/gsi_contract.py` 承载语音质检 v3 的 qc03（回调）与 qc04（拉规则目录）；接口层至少暴露 `post_qc_callback(job_id, body)` 与 `get_qc_rules()` 两个方法，签名、时间戳、nonce 由内部拼装，调用方不接触 `build_signed_headers`。
- **签名复用不变**：`core/security_signature.build_signed_headers` 是签名的唯一入口，`modules_api/base/signature.py` 是入站验签的适配层——本 ADR 不重复这两处；`gsi_contract.py` 只是**消费**前者。
- **台账写入不在客户端**：出站调用的请求结果由**调用方**决定落 `sbp_ai_system_request_log`（通用）还是 `sbp_ai_voice_qc_callback_ledger`（域专用），客户端本身**不写库**——避免 `core/clients/` 与领域模型耦合。语音质检 qc03 用 `qc_callback_ledger` 的理由见 `00-document/11-服务大脑-语音质检相关资料/03-技术方案与实现设计/01-实现方案.md`。
- **失败语义**：客户端只负责**发起 + 收响应 + 抛 typed 异常**（如 `GsiContractError(code, retryable)`），不自动重试；重试策略由调用方 service 层按域需要决定（qc03 最多 3 次、退避 10s / 60s / 300s 已由 Q-04 裁决，落点在 voice 域 service，不落客户端）。
- **命名**：客户端按外部方+协议域命名，`gsi_contract.py`（GSI 侧 HMAC 契约族）；如未来 GSI 侧另有非 HMAC 接口，另起 `gsi_xxx.py` 不合并。
- **可测试性**：客户端接受 `httpx.AsyncClient` 注入（构造参数或方法参数），单元测试用 `httpx.MockTransport`；不在客户端内做全局 `AsyncClient` 缓存。
- **不适用**：内部服务间 HTTP 调用（本项目内 API ↔ Service 走函数直调，不走 HTTP）；知识库解析向 SiliconFlow 一类的模型调用已有独立客户端，不属于本 ADR 范围。
- **本 ADR 不覆盖**：具体 endpoint 数量、超时参数、连接池大小——属实施细节，落在 `01-实现方案.md` 与代码注释。

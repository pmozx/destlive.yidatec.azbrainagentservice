# 共享 /v1 契约基座为特定契约加默认不变的特化缝，不复制基座

座席辅助 CTI 智能匹配契约（`POST /v1/tickets/cti/match`）复用 `/v1` 契约基座（HMAC 验签、nonce、错误体、审计与幂等台账），但有几处口径与既有知识库 / 语音质检不同：缺必要密钥配置或防重放台账不可用要落 503 `CATALOG_UNAVAILABLE`（既有默认 `AUTHORIZATION_UNAVAILABLE`）；同编号异正文 / 处理中要落 400 `INVALID_REQUEST`（既有默认 409）；幂等回执保留期可配（CTI 默认 90 天）。此外 `/v1` 审计会强制记录 JSON 请求体，而 CTI 的 `problem` 是座席自由输入的原文，T-16 定稿不落原文。若不钉落点，实施者会复制一套验签 / 错误体 / 幂等适配，或直接改全局默认值把既有域一起改掉。

本 ADR 钉住：这些差异一律通过**默认不变的显式缝**加在共享基座上——新增可选参数默认沿用现行为，CTI 在路由装配或适配层传入自己的口径；审计脱敏改为**按请求生效**的键集合（`request.state` 默认空集合，只有 CTI 路由设置 `problem`），不改全局 `_SENSITIVE_KEYS`。

**Status**: accepted

## Considered Options

- **在共享基座上增加默认不变的可选参数缝（已采用）**：`errors.py` 增注册码；`signature.verify_request` 增 `unavailable_code / unavailable_message / log_body_on_failure`；`deps.verified_signature` 改工厂 `make_verified_signature(...)`（保留原同名默认实例）；`common.make_contract_router` 透传；`base/idempotency.py::reserve` 增 `conflict_code / conflict_message`、`complete` 与 `system/idempotency/service.py::complete` 增 `ttl_days`；`core/router_class.py::ApiLogRoute` 读取请求级审计脱敏键集合。每项默认值保持现状，kb / voice 与既有台账行为不变。
- **在 CTI 域复制一套验签、错误体、幂等与审计代码**：否决。同一套 HMAC 五头 / nonce / 错误体外壳 / 台账会分叉成两份，安全修复与契约回归要改两处；正是 ADR-0002、ADR-0013 一直在消除的同职责并存。
- **直接改全局默认（503 默认码、`_SENSITIVE_KEYS` 加 `problem`、幂等冲突默认 400）**：否决。会改变知识库、语音质检等既有契约入参出参与审计内容，违反「契约 #08–#15 入参出参与错误文案不变」；`problem` 也只存在于 CTI 这一条路由，不适合作为通用敏感键。

## Consequences

- **回归面**：所有缝必须带「默认不变」回归测试（既有 409、`AUTHORIZATION_UNAVAILABLE`、`CONTRACT_IDEMPOTENCY_TTL_DAYS`、其它路由 `request_payload` 原样留库）；改动后 `tests/contract/run_chat_tests.py --fresh` 由人决定执行时机。
- **CTI 的特化值只在一处声明**：由 `CtiRouter = make_contract_router(prefix="/tickets/cti", ...)` 及其依赖传入，业务代码不判断「当前是哪条契约」。
- **审计脱敏粒度**：请求级集合挂在 `request.state`，由 CTI 路由最外层设置，保证验签 / 校验失败请求也脱敏；`request_payload.body.problem` 落 `"******"`，`request_id` 保留以便对账。
- **可逆性**：任一可选参数若不再需要，删除调用点传参即可回到默认，不影响已上线数据。

## 落地文档同步

`00-document/31-服务大脑-座席辅助CTI智能匹配/03-技术方案与实现设计/01-实现方案.md` §二 / §五 / §六与 `02-业务模块说明.md` §三已加指针；`03-表结构设计.md` §四记录审计脱敏与 `problem` 落库口径。

# AI 侧自有数据落 public schema 靠前缀隔离，切片真源在 AI 侧

契约手册 v3（§一、§四）写「AI 使用独立数据库账号，在 `ai_knowledge` schema 管理正文、向量、会话、消息和幂等记录」，但本侧自表结构设计 v1.0 起已否决独立 schema 方案：AI 与 GSI 共用 `service_brain` 的 `public` schema，靠 `sbp_ai_[模块码]_[业务名]` 前缀划边界。同理，GSI 侧存在自己的知识块表 `sbp_km_chunk`（`doc_id + seq`，向量为「发布前暂存、检索走 ES」），而对外 `chunk_id` 的唯一真源是 AI 的 `sbp_ai_kb_chunk`——GSI 只引用、AI 不读写 `sbp_km_chunk`。

**Status**: accepted

## Considered Options

- **独立 `ai_knowledge` schema（契约字面口径）**：否决。共库场景下要额外维护 schema 级权限与 `search_path`，检索 SQL 需处处带 schema 前缀，而启动期 `bootstrap.py` 幂等建表与测试基建都按 `current_schema()` 编写。
- **`public` + 前缀隔离（已采用）**：命名空间靠 `sbp_ai_` 与 `sbp_` 区分，不动 schema 权限模型，GSI 的 Flyway 与 AI 的启动期建表各自独立演进。
- **复用 GSI 的 `sbp_km_chunk` 存 AI 切片**：否决。两边主键不同构（GSI 为 `doc_id + seq`，AI 为 `publication_id + record_id + revision + seq`），且 AI 需要 `vector(1024)` + HNSW，GSI 侧走 ES 检索，无法合并。

## Consequences

- 契约 §一/§四 的 `ai_knowledge` 措辞属**待 GSI 同步项**，不得据此修改代码或新增 schema 级逻辑；对外确认走 `02-…/01-接口复核结论.md` 的疑点登记流程。
- 契约同节留有「实际部署 schema / search_path 在开通账号时确认」，是这条偏差的合法依据，不是对契约的违背。
- 新增 AI 表必须走 `sbp_ai_` 前缀并在 `app/modules/__init__.py` 登记模块码，否则会侵入 GSI 的 `sbp_` 命名空间。
- 同一份知识在两侧各有切片，**不做行级对账**（键不同构）；一致性靠契约的「AI 写入完成 → GSI 切发布指针」时序保证，不靠表间比对。
- `sbp_km_chunk` 的退役或继续使用属 GSI 侧决策，本侧不推动、不依赖；若将来契约把 AI 切片写回该表，需重开此 ADR。

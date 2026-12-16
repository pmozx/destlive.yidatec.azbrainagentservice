# 契约出参由响应模型承载，service 直接返回模型实例

`/v1` 契约端点长期用 `dict[str, Any]` 拼装出参：形状散在 service 的字典字面量里，schema 里的模型只被 `response_model` 当作「事后过滤器」。两侧都能单独改动——服务层多写一个键只是被静默丢弃，少写一个键则可能被补成默认值，而 OpenAPI 里调用方看到的仍是模型声明。`#15` 的 `result` 更是自由对象，四种「结果结构」只写在手册的表格里，代码里无从表达。

本 ADR 钉住三件事：响应模型是契约形状的唯一声明；service 直接构造并返回模型实例；台账存的是同一份模型的 JSON 投影。

**Status**: accepted

## Considered Options

- **保留 dict 拼装，只补全 schema**：否决。形状仍是两份——拼字典的一处、声明模型的一处，且拼错不会失败（多余的键被丢、缺的键被补），只有人工比对才能发现。
- **service 先 `model_validate` 再 `model_dump` 回 dict**：否决。多一次往返，且 dump 出来的 dict 在返回路上仍可被修改，闸门位置反而模糊。
- **service 返回模型实例，`response_model` 既是文档也是运行时校验（已采用）**：形状只声明一次，缺必填键在读代码时就报错。
- **`#15` 的 `result` 保留 `dict[str, Any]`**：否决。手册明确「结构按 operation 判断，不是永远返回 Chat 答案」，自由对象等于把分支知识留给调用方猜。
- **`#15` 用 discriminated union**：暂不。四种结果结构没有共同判别字段——`status` 不是判别键（只有生成回执里有），`operation` 在 `mutation` 下对应两种结构。改用普通联合 + `model_validator` 钉 `operation` ↔ 类型。
- **`record_receipt` 继续收 dict**：否决。八个写端点各自 `model_dump`，回执与首次响应就有两份序列化口径。

## Consequences

- service 每一步都返回响应模型（`ChatSessionPayload` / `EntryWriteReceipt` / `DuplicateCheckResponse` …），路由的返回标注与 `response_model` 一致；`dict[str, Any]` 不再是契约层的出参类型。
- 台账（幂等回执与 `#15` 结果）存 `model_dump(mode="json")`：回放与首次响应同源，`#15` 查回来的结构也与原接口一致。DR-08 仍然成立——`#14` 落库时剔掉 `answer`，查询时按 `assistant_message_id` 回查消息表。
- 条件字段靠序列化口径表达，不放宽模型：投影里没给的键用 `response_model_exclude_unset` 整键消失；显式给 `null` 的字段（如 `next_cursor`）必须保留，所以不用 `exclude_none`。「缺键」与「null」是两种语义。
- **领域层的投影所有权（2026-12-16 C15 修订）**：`/v1` 响应形状由响应模型唯一声明；契约层的纯投影函数（如重复治理的 `modules_api/kb/duplicate/projection.py`）直接构造响应模型实例，不再经领域 `to_payload` → 字典重建 → `model_validate` 中转。领域层 `to_payload` 降级为内部快照序列化（结果快照落库 / 读回与管理端），不再作为契约响应字段口径的出处。本 ADR 仍不允许在 schema 里另写一套取值逻辑，响应模型的校验闸门不变。
- 形状由快照守住：`tests/stages/m1_contract/v1_response_shape.json` 记录 21 条端点的成功响应模型与可达模型的字段形状。改契约必须重新生成并逐行核对 diff，不能让它悄悄跟着代码走。
- 已接受的一处收窄：`#02` 不再返回契约外的 `edited` / `edited_time`。这是「按手册定死形状」的直接结果，不是兼容性事故。
- 本 ADR 不覆盖领域层模型（`app/modules/**/schema.py`）的设计，也不覆盖错误体与鉴权头——它们各有落点（错误体见 `modules_api/base/errors.py`）。

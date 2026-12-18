# 历史存档 · 2026-12-10 GSI v2 原件（语音质检接口契约）

> **本目录是 [上级统一目录](../README.md) 的历史子目录**：只存 GSI 2026-12-10 交付的 v2 原件（OpenAPI / HTML / 12 份 JSON 样例）与下方 v1→v2 差异记录；本项目的忠实转写与版本概览都在上级目录根（当前基线 v3）。
> 契约版本：GSI OpenAPI `info.version=2026-11-25`（v2 未改版本号，与 v1 同标）· 协议版本 输入 `1.0` / 规则与报告 `4.0` · `scoring_model=category_rule`。**当前基线为 v3（`2026-12-14-v3`），见 [`../README.md`](../README.md)。**
> 到货凭据：邮箱 2026-12-10 17:36:56 收件（[`../../99-邮件交流/02-Re…md`](../../99-邮件交流/02-Re【服务大脑%20AI｜语音质检】接口契约待确认事项清单（附件）.md)）附件 `质检平台AI对接文档_v2.zip`，本目录 14 份原件即该 zip 解包内容（逐字节一致，zip 本体不另存）。

---

## 一、版本沿革

| 轮次 | 时间（北京时间） | 内容与来源 |
| --- | --- | --- |
| v1 初版 | 2026-11-25 前 | GSI 首次交付的 OpenAPI + HTML + 10 份 JSON 样例（12 文件）；原件已于 2026-12-18 从本地 `质检平台AI对接文档_20261125.zip` 恢复至 [`../历史存档-2026-11-25-v1初版/`](../历史存档-2026-11-25-v1初版/README.md) |
| 我方第一轮清单 | 2026-12-10 14:51:44 | 27 条待确认事项；附件 [`../../02-语音质检业务说明&需求分析/03-语音质检接口契约待确认事项.md`](../../02-语音质检业务说明%26需求分析/03-语音质检接口契约待确认事项.md)（现为该文件的最新版，第一轮原文不保留） |
| **v2** | **2026-12-10 17:36:56** | GSI 首次回复 + 交付 v2 原件（新增 `interaction.close_time`、`tickets` 允许空数组、两份「无子单」样例），并裁决 Q-01 ~ Q-06 / Q-03（[`../../99-邮件交流/02-Re…md`](../../99-邮件交流/02-Re【服务大脑%20AI｜语音质检】接口契约待确认事项清单（附件）.md)） |
| 我方第二轮 | 2026-12-11 10:39:09 | 第二轮清单 + `error_code` 交付稿 v0.2（无新契约原件；[`../../99-邮件交流/03-…md`](../../99-邮件交流/03-Re%20【服务大脑%20AI｜语音质检】接口契约待确认事项清单回复%20——%20附第二轮清单与%20error_code%20交付稿.md)） |
| v2 二轮答复 | 2026-12-11 17:33:09 | GSI 二轮回复邮件裁决 Q-27 ~ Q-37 余项与 C-01 ~ C-07，**未附新契约文件**（[`../../99-邮件交流/04-ReRe…md`](../../99-邮件交流/04-ReRe%20【服务大脑%20AI｜语音质检】接口契约待确认事项清单回复%20——%20附第二轮清单与%20error_code%20交付稿.md)）；结论以「📌 GSI 二轮」标注回落到上级目录的三份转写与 `02-清单` §6.4 |
| **v3（当前基线）** | **2026-12-14 15:56:20** | GSI 随三轮回复邮件下发 v3 原件（上级目录根，17 个文件，首次带 `info.version=2026-12-14-v3`）：补齐无子单 / 全不适用 / 部分不适用样例、错误码写入 OpenAPI `enum`、新增规则级 `status` 与 `scoring_policy`；三轮结论以「📌 GSI 三轮」块落在上级目录转写。v2→v3 逐项定位见 [`../00-接口契约版本变更概览v3.md`](../00-接口契约版本变更概览v3.md) 与 `02-清单` §6.5 |

v2 是 v1 的**超集**（同名文件逐一比对，仅新增字段与新增样例，无字段删除、无接口增删），历史差异已固化到本 README §二。v1 原件现恢复在同级 [`../历史存档-2026-11-25-v1初版/`](../历史存档-2026-11-25-v1初版/README.md)，可与本目录逐文件对照（12 份中 6 份逐字节相同、6 份有差异）。

**要核某一处 v1→v2 改动具体在原件哪一行，读 [`../00-接口契约版本变更概览v2.md`](../00-接口契约版本变更概览v2.md)**：它把 §二 的每一行展开成可自查的坐标（OpenAPI 的 JSON pointer + 行号、HTML 的章节锚点 + 行号、样例文件名 + 行号），并登记了 v2 自身没同步到位的地方。

## 二、v2 相对 v1 的原件差异（逐文件比对结论）

| 位置 | v1 | v2 |
| --- | --- | --- |
| 01 批量提交 · 入参 `jobs[].input.interaction` | 无 `close_time` | 新增 `close_time`（string，`nullable`，列入 required）：「Interaction 关单时间，北京时间本地字符串，不含时区；无子单时作为选版基准，允许 null 表示源数据缺失」 |
| 01 批量提交 · 入参 `jobs[].input.tickets` | `minItems=1` | `minItems=0`；items 描述补「无关联子单时允许空数组，此时按 `interaction.close_time` 选版」 |
| 01 批量提交 · `TaskInput` 整体描述 | 「以 `tickets[].bus_team_id` 及 `close_time` 选版并核对 `assignment_context[].release_id`」 | 增加无子单分支：「无子单（tickets 为空数组）时按 `interaction.bus_team_id` 及 `interaction.close_time` 选版，`assignment_context` 仍为 1 条且 `ticket_id` 等于 `interaction_id`」 |
| 03 回调 · `result.work_order_detail.interaction` | 无 `close_time` | 新增 `close_time`（string，`nullable`）：「Interaction 关单时间，北京时间本地字符串；无子单时用于选版回溯」 |
| 接口说明页 · 调用流程与幂等 | 「按子单团队及关单时间匹配」 | 「有子单时按子单团队及关单时间匹配，无子单时按 `interaction.bus_team_id` 及 `interaction.close_time` 匹配」 |
| 接口说明页 · 任务输入与适用规则 | 「子单团队不能确定时不提交任务」 | 补「无子单时 `bus_team_id` 等于 `interaction.bus_team_id`；有子单时子单团队不能确定则不提交；无子单且已关闭时按 `interaction.close_time` 选版」 |
| 接口说明页 · 字段表 | — | 新增 `jobs[].input.interaction.close_time`（标注「必填 / 必返」且「允许 null」）与数据字典侧 `interaction.close_time` 两行 |
| JSON 样例 | 10 份 | 12 份：新增 `质检任务输入示例_无子单.json`、`质检结果完整回调示例_无子单.json`；`质检任务提交示例.json` / `质检任务输入示例.json` / `单通报告AI返回示例.json` / `质检结果完整回调示例.json` 的 `interaction` 内补 `close_time` |
| 接口与共享 schema 数量 | 5 接口 + 25 schema | 未变（无新增 / 删除的 path 与 schema） |
| 其余样例（04 规则目录 5 份、06 试跑 1 份） | — | 逐字节无差异 |

## 三、原件清单与用途

| 文件 | 类型 | 定位 |
| --- | --- | --- |
| `质检平台AI接口_OpenAPI.json` | OpenAPI 3.0.3 | 机读契约主源，可导入 Swagger / Apifox / Postman；5 个接口 + 25 个共享 schema |
| `质检平台AI接口设计_AI团队版.html` | 说明页 | 面向 AI 团队的人类可读接口说明，含签名规范、调用流程、验收用例与业务错误码；字段说明比 OpenAPI 更完整 |
| `质检任务提交示例.json` | 样例 | 01 请求体（含 batch 外壳与单个 job 完整 input） |
| `质检任务输入示例.json` | 样例 | 01 里 `jobs[].input` 的单条抽取 |
| `质检任务输入示例_无子单.json` | 样例（v2 新增） | 01 里 `jobs[].input` 的无子单形状：`tickets=[]`、`assignment_context` 1 条且 `matched_by=interaction_close_time` |
| `单通报告AI返回示例.json` | 样例 | 01 成功后 `Report` 完整形状，等价于 03 回调 `result` 与 02 查询 `data.result` |
| `质检结果完整回调示例.json` | 样例 | 03 完整请求体（外层 `job_id / result_id / batch_id / interaction_id / status / progress / result`） |
| `质检结果完整回调示例_无子单.json` | 样例（v2 新增） | 03 的无子单回调形状；v2 版本未给全 Report 必填字段（Q-29），**已由 GSI 随 v3 补齐**（见上级目录根 `质检结果完整回调示例_无子单.json`） |
| `规则全量查询返回示例.json` | 样例 | 04 返回：单分类两条 custom 规则 |
| `规则全量查询返回示例_fixed.json` | 样例 | 04 返回：fixed 规则的 groups/rows 完整形状 |
| `规则全量查询返回示例_custom.json` | 样例 | 04 返回：custom 规则的 path/content 形状 |
| `规则全量查询返回示例_ai.json` | 样例 | 04 返回：ai 规则的 dataScope/prompt 形状 |
| `规则全量查询返回示例_三类规则.json` | 样例 | 04 返回：同一发布内三类规则混合，分值 30+30+40 |
| `单规则测试完整请求示例.json` | 样例 | 06 完整请求体（interaction_id + config + input，input 里含 tickets[].details[] 与 recordings[]） |

**原件只读**：任何字段语义修订、样例补充都写进上级目录的三份转写 markdown；本目录原件保持与 GSI v2 交付时一致，便于对比。

## 四、转写与概览的去向

本目录不存放转写与概览。三份契约转写（`01-接口契约总则与签名认证.md` / `02-接口明细.md` / `03-数据字典与报告计分约定.md`）与两份版本概览（`00-…v2.md` / `00-…v3.md`）都在上级目录根（[`../README.md`](../README.md)），该 README 有完整清单与阅读顺序；其中 `00-接口契约版本变更概览v2.md` §八 / §九 是本目录 14 份原件与 v1 原件的指纹基线。
# 01-语音质检需求接口文档 v2（GSI 提供）

> **GSI v2 原件存档目录**。v3（2026-12-14）到达后，本项目的忠实转写 markdown 与版本概览已统一迁到 [`../01-语音质检需求接口文档 v3（GSI 提供）/`](../01-语音质检需求接口文档%20v3（GSI%20提供）/)；本目录仅保留 GSI v2 交付的原件（OpenAPI / HTML / 12 份 JSON 样例）与下方 v1→v2 差异记录，供回溯。
> 契约版本：GSI OpenAPI `2026-11-25`（v2 未改版本号标记）· 协议版本 输入 `1.0` / 规则与报告 `4.0` · `scoring_model=category_rule`。**当前基线为 v3（`2026-12-14-v3`），见 v3 目录。**

---

## 一、版本沿革

| 轮次 | 收到时间 | 内容与来源 |
| --- | --- | --- |
| v1 | 2026-12-10 前 | GSI 首次交付的 OpenAPI + HTML + 10 份 JSON 样例；本目录三份转写文档据此整理 |
| — | 2026-12-10 | 我方发出《语音质检接口契约 · 待确认事项清单》（27 条），见 [`../02-语音质检业务说明&需求分析/03-语音质检接口契约待确认事项.md`](../02-语音质检业务说明&需求分析/03-语音质检接口契约待确认事项.md) |
| **v2** | 2026-12-11 | GSI 交付 v2 原件（新增 `interaction.close_time`、`tickets` 允许空数组、两份「无子单」样例），并同批回复邮件裁决 Q-01 ~ Q-06 / Q-03（`../temp/【服务大脑 AI｜语音质检】接口契约待确认事项清单回复邮件.md`） |
| v2 二轮 | 2026-12-11 | GSI 二轮回复邮件裁决 Q-27 ~ Q-37 余项与 C-01 ~ C-07（`../temp/二轮邮件回复.md`，被 `.gitignore` 排除）；结论以「📌 GSI 二轮」标注回落到转写文档（现见 [`../01-…v3…/`](../01-语音质检需求接口文档%20v3（GSI%20提供）/)）与 `02-清单` §6.4 |
| **v3** | 2026-12-14 | GSI 随三轮回复邮件下发 v3 原件（目录 `../01-…v3…/`，17 个文件，首次带 `info.version=2026-12-14-v3`）：补齐无子单/全不适用/部分不适用样例、错误码写入 enum、新增规则级 `status` 与 `scoring_policy`。**转写正文与两份版本概览已从本目录迁至 `../01-…v3…/`**（本目录仅存 v2 原件），三轮结论以「📌 GSI 三轮」块落在那边；v2→v3 逐项定位见 [`../01-…v3…/00-接口契约版本变更概览v3.md`](../01-语音质检需求接口文档%20v3（GSI%20提供）/00-接口契约版本变更概览v3.md) 与 `02-清单` §6.5 |

v2 是 v1 的**超集**（同名文件逐一比对，仅新增字段与新增样例，无字段删除、无接口增删），历史差异已固化到本 README §二。v1 原件目录 `../01-语音质检需求接口文档（GSI 提供）/` 已于 2026-12-11 删除：删除前借一次 IDE「拒绝变更」回滚留下的窗口，用真实 diff 把 §二 的每一条与 `00-接口契约版本变更概览v2.md` 的逐处定位复核通过，改前值的行号坐标与 6 份差异文件的 v1 指纹留档在该文档 §八。**本目录是 v2 原件存档；当前契约基线是 v3，见 [`../01-…v3…/`](../01-语音质检需求接口文档%20v3（GSI%20提供）/)。**

**要核某一处 v1→v2 改动具体在原件哪一行，读 [`../01-…v3…/00-接口契约版本变更概览v2.md`](../01-语音质检需求接口文档%20v3（GSI%20提供）/00-接口契约版本变更概览v2.md)**（该概览随转写基线升级已迁至 v3 目录）：它把 §二 的每一行展开成可自查的坐标（OpenAPI 的 JSON pointer + 行号、HTML 的章节锚点 + 行号、样例文件名 + 行号），并登记了 v2 自身没同步到位的地方。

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
| `质检结果完整回调示例_无子单.json` | 样例（v2 新增） | 03 的无子单回调形状；v2 版本未给全 Report 必填字段（Q-29），**已由 GSI 随 v3 补齐**（见 `../01-…v3…/`） |
| `规则全量查询返回示例.json` | 样例 | 04 返回：单分类两条 custom 规则 |
| `规则全量查询返回示例_fixed.json` | 样例 | 04 返回：fixed 规则的 groups/rows 完整形状 |
| `规则全量查询返回示例_custom.json` | 样例 | 04 返回：custom 规则的 path/content 形状 |
| `规则全量查询返回示例_ai.json` | 样例 | 04 返回：ai 规则的 dataScope/prompt 形状 |
| `规则全量查询返回示例_三类规则.json` | 样例 | 04 返回：同一发布内三类规则混合，分值 30+30+40 |
| `单规则测试完整请求示例.json` | 样例 | 06 完整请求体（interaction_id + config + input，input 里含 tickets[].details[] 与 recordings[]） |

**原件只读**：任何字段语义修订、样例补充都写进转写 markdown（现位于 [`../01-…v3…/`](../01-语音质检需求接口文档%20v3（GSI%20提供）/)）；本目录原件保持与 GSI v2 交付时一致，便于对比。

## 四、转写与概览的去向

本目录不再存放转写。三份契约转写（`01-接口契约总则与签名认证.md` / `02-接口明细.md` / `03-数据字典与报告计分约定.md`）与两份版本概览（`00-…v2.md` / `00-…v3.md`）均在 [`../01-语音质检需求接口文档 v3（GSI 提供）/`](../01-语音质检需求接口文档%20v3（GSI%20提供）/)，该目录的 `README.md` 有完整清单与阅读顺序。

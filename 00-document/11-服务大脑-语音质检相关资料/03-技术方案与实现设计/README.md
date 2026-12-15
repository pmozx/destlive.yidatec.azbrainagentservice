# 03 · 技术方案与实现设计（服务大脑 · 语音质检）

> 定位：本目录是「GSI v3 接口契约」到「代码可实施」之间的**设计层文档**。契约原件在 `../01-语音质检需求接口文档 v3（GSI 提供）/`，业务需求与裁决历史在 `../02-语音质检业务说明&需求分析/`。
> 组织方式：`00` 是 grill 前的代码侧基线，`01`–`03` 是 grill 后的设计产出；ADR 与 GLOSSARY 落在仓库根，本目录内引用它们。
> 编写时间：2026-12-15，随 GSI v3 契约转写与 voice 域 grill-with-docs 一轮完成。

## 文档索引

| 文件 | 主题 | 关注对象 |
| - | --- | --- |
| [`00-现有实现基线调研.md`](./00-现有实现基线调研.md) | grill 前的代码事实：voice 旧 8 张表建模、契约基座、`/api/v1` vs `/v1` 分层、`parse_job` 范式、GSI 只读边界、ADR 索引、与 v3 契约的 8 条差距（G-1..G-8） | 接手实施前的**必读基线** |
| `01-实现方案.md` | v3 5 接口 → AI 侧调用链：入站 qc01/02/06、出站 qc03/04；跨链路关注点（幂等、台账、时间口径、分层判据）；边界与回退路径 | 决定「一个请求进来后走哪些文件、读写哪几张表」 |
| `02-业务模块说明.md` | voice 域 7 张表按 ADR-0012 落 5/3 层，目录树（虚拟）、命名规范、`modules/voice/*` 的边界与相邻域关系 | 决定「代码放在哪个目录、目录里有几个文件」 |
| `03-表结构设计.md` | 7 张表逐表 DDL：字段、类型、CHECK、索引、JSONB 载荷范围；关键取舍锚点（job_id UNIQUE、interaction_id 索引、`rule_set_snapshot` 冻结） | 决定「`bootstrap.py` 里 TABLES 登记什么」 |

## 与其他目录的关系

```
00-document/11-服务大脑-语音质检相关资料/
├── 01-语音质检需求接口文档 v3（GSI 提供）/    ← 一手契约原件（HTML + OpenAPI + JSON 样例）
│   └── 01/02/03 转写（我方 Markdown 版）
├── 02-语音质检业务说明&需求分析/               ← 业务说明 + Q-01..Q-39 三轮裁决台账
└── 03-技术方案与实现设计/                      ← 本目录：契约 → 代码 之间的设计层
```

## 阅读顺序

1. **接手实施**：先 `00` 建立代码侧事实基线 → 再 `01` 追一条完整调用链 → `02` 找到目标目录 → `03` 打开对应表看字段。
2. **评审接口/字段变更**：从 v3 契约（`../01-…v3…/02-接口明细.md`）出发 → `03` 找对应表列 → `01` 追该字段的读写路径。
3. **理解分层判据**：直接看 `docs/adr/0012-module-layering-by-role.md`，本目录内所有分层归因都指回它。

## 硬约束（本目录所有文档共同遵守）

- **表前缀** `sbp_ai_voice_`：受 ADR-0001 与本仓库 `app/modules/__init__.py` 命名规范双重约束；10 张候选表已裁剪为 7 张，全部落该前缀。
- **启动建表** 走 `app/bootstrap.py::ensure_all_tables()` 唯一入口，不使用迁移框架；已存在表跳过、不补列、不改类型。旧 8 张表的 DROP 由 `.scratch/qc-voice-redesign/drop_legacy_voice.sql` 手工执行。
- **契约前缀** 走 `/v1/voice/*`（HMAC 五头），与管理面 `/api/v1/*` 分层；具体基座复用见 `00` 调研 §五。
- **出站调用** 走 `app/core/clients/gsi_contract.py`（ADR-0013），不在业务域或 `modules_gsi/` 私建客户端。
- **流水线编排** 用手写 `qc_step` 台账 + service 顺序驱动，**不引入 LangGraph 图编排**；ai 规则判定走非图场景通道（ADR-0014）。

## 待后续落地

以下属于本轮设计明确「推到实施阶段」的项目，本目录内只标占位、不定细节：

- **`qc_step` 步骤枚举与状态迁移图**：`fetch_transcript` / `asr` / `judge_rules` / `aggregate` / `build_report` / `dispatch_callback` 等具体集合，与 v3 §四「一个任务一次目录读取」的组合方式，属实施细节。
- **`rule_set_snapshot` 内部结构（`schema_version=4.0`）**：字段清单以 v3 OpenAPI `RuleSnapshot` schema 为准，本目录不复制。
- **`qc_callback_ledger` 重试策略**：最多 3 次 / 退避 10s / 60s / 300s 已由 Q-04 裁决，但具体「超限转 02」的落库口径、dead letter 处理属实施细节。
- **seed 数据 / 首轮初始化**：voice 域无 AI 侧配置数据需要 seed；`sbp_ai_voice_finding` 与 `sbp_ai_voice_review` 由运行时产生，首轮建表为空。
- **接口实施挂载**：voice 域是否入 `modules_api/router.py::DOMAIN_CONTROLLERS` 属实施阶段决策，本目录只钉设计层。

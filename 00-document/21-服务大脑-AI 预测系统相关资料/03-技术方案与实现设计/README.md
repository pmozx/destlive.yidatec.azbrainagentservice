# 03 · 技术方案与实现设计（服务大脑 · AI 预测系统）

> 定位：本目录是「GSI AI 预测系统接口契约 **V3.0.1** + 三轮邮件裁决（2026-12-15 / 2026-12-16 / 2026-12-21）」到「代码可实施」之间的**设计层文档**。契约原件与转写在 `../01-AI 预测系统需求接口文档（GSI 提供）/`，业务说明与 D-/DC- 台账在 `../02-AI预测业务说明&需求分析/`。
> 组织方式：`00` 是代码侧事实基线（含与 V3.0.1 契约的差距 G-1..G-12 与设计落点）；`01`–`03` 是设计产出；ADR 与 GLOSSARY 落在仓库根，本目录只引用。
> 编写时间：2026-12-21（契约基线 V3.0.1，已含三轮 GSI 裁决；**代码中本模块零实现**）。**grill 第 1–2 轮共 27 项已全部拍板（`01` §十一 第 1、2 轮裁决表，2026-12-21 用户均「全部同意」），frontier 已清空、设计共识达成**；ADR-0017 已落盘，可进入实施。
> 术语：见 [`GLOSSARY.md`](../../../GLOSSARY.md)「旅程预测（AI 预测系统）」分区。GLOSSARY 回查条目已按 DC-01 修订为「同环境两方向共用知识平台现有密钥、签名身份填调用方自己」，与本目录口径一致。

## 文档索引

| 文件 | 主题 | 关注对象 |
| - | --- | --- |
| [`00-现有实现基线调研.md`](./00-现有实现基线调研.md) | 代码侧事实：AI 预测零实现现状、三业务域与命名规范、`/v1` 契约基座（验签 / 错误码与错误体 / 幂等 / 审计）、`gsi_contract.py` 出站现状、`rule_catalog.py` 缓存先例与 `qc-report-summary` 场景先例、复用台账表、ADR 索引、与 V3.0.1 契约的 12 条差距（G-1..G-12）及设计落点 | 接手实施前的**必读基线** |
| [`01-实现方案.md`](./01-实现方案.md) | 4 个接口 → AI 侧调用链：01 `POST /v3/dec/chat` 与 02 `POST /v3/dec/events` 入站（签名特化、字符串错误体、两套幂等语义、确定性规则引擎、话术生成）；03 `GET /gsi-api/internal/ai/dec-configs/v3/{version}` 与 04 `GET /gsi-api/internal/ai/dec-facts/v3/{facts_ref}` 出站（并行、业务码分流、03 缓存 / 04 禁缓存）；配置清单；边界回退；验收映射 | 决定「一个请求进来后走哪些文件、读写哪张表、失败落哪个码」 |
| [`02-业务模块说明.md`](./02-业务模块说明.md) | 新增第五业务域 `predict`（`sbp_ai_predict_` 前缀预留，本轮 0 表）、虚拟目录树（`modules/predict/dec/` + `modules_api/predict/dec/`）、对既有文件的增量改动、命名规范落点、与相邻域分工、启动与回归点、测试 seam | 决定「代码放在哪个目录、每个文件负责什么」 |
| [`03-表结构设计.md`](./03-表结构设计.md) | **本轮不新建业务表声明** + 复用系统台账表（`sbp_ai_system_idempotency` / `nonce` / `api_log`）字段级引用、01/02 两种回执 `result_ref` 结构、幂等判定顺序与事件身份四元组、为何不写 `request_log`、03 快照落库回退草稿 | 决定「要不要建表、复用哪张表、写什么键」 |

## 与其他目录的关系

```
00-document/21-服务大脑-AI 预测系统相关资料/
├── 01-AI 预测系统需求接口文档（GSI 提供）/   ← 一手契约原件（V3.0.1 HTML + gsi-dec-ai-openapi.json）
│   ├── 00-接口契约版本变更概览v3.0.1.md       ← 版本与三轮修订差异
│   ├── 01-AI预测系统接口契约转写.md           ← 我方忠实转写（含「📌 GSI 已裁决」）
│   └── 历史存档-…/                            ← 第一轮 / v1 原件与转写
├── 02-AI预测业务说明&需求分析/                ← 业务说明 + D-xx / DC-xx 三轮裁决台账 + 对外清单
├── 03-技术方案与实现设计/                      ← 本目录：契约 → 代码之间的设计层
└── 99-邮件交流/                                ← 7 封往来邮件原文（三轮沟通 + 排期反馈）
```

## 阅读顺序

1. **接手实施**：先 `00` 建立代码侧事实基线（尤其 §四 路由分层与 §五 基座可特化缝）→ 再 `01` 追 01/02 入站、03/04 出站与判定引擎 → `02` 找到目标目录与对既有文件的增量改动 → `03` 看复用台账表的键与回执结构。
2. **评审接口/字段变更**：从契约转写（`../01-AI 预测系统需求接口文档（GSI 提供）/01-AI预测系统接口契约转写.md`）§1–§4（签名）与 §5/§6（四接口）出发 → `01` 追该字段的读写路径 → `03` 查是否落到系统台账。
3. **对账残余待确认项**：`../02-AI预测业务说明&需求分析/02-接口契约疑问与设计缺陷清单.md` §七.3 残余汇总 + `../../51-服务大脑-AI 侧与 GSI 侧部署与联调/02-部署与联调对账总台账.md`；本模块残余为 DC-01 我方待办（确认 01/02 的 HTTPS 服务地址、UAT 后核对验签）、DC-05（我方另函列 01/02 并发限流建议与 03/04 回查频率）、DC-06（测试数据就绪时间与正式联调窗口待双方确认；GSI 计划 2027-01-12 开展 SIT；待我方答复最早可提供验签或最小可联调版本的日期）；DC-07 暂缓（环境切换前再对账）。

## 硬约束（本目录所有文档共同遵守）

- **不新增业务表**：本模块评审结论为「4 个接口、入站纯同步、签名完全复用既有基础设施、不新增业务表、无回调链路」；03 配置快照与 04 事实为**进程内**状态（03 按环境+版本缓存、04 禁止跨请求缓存），幂等回执复用 `sbp_ai_system_idempotency`，详见 `03-表结构设计.md`。
- **域与前缀**：新增第五业务域 `predict`（`app/modules/predict/`，表前缀 `sbp_ai_predict_` 预留），在 `app/modules/__init__.py` 登记模块码（ADR-0001）；本轮不出表，`app/bootstrap.py::MODULE_BOOTSTRAPS` 不加 `predict` 行，启动/关停步骤不动。
- **契约走 `/v3` 契约面**：01/02 为 `POST /v3/dec/chat`、`POST /v3/dec/events`（HMAC 五头，`gsi-service`），与 `/api/v1/*` 管理面、`/v1/*` 既有契约面分层。`router.py::API_PREFIX="/v1"` 不能承载 `/v3`，需新增无前缀挂载面（`01` §2.1 / `00` G-1）。
- **错误模型两套**：01/02 由 AI 返回，错误体为 `{"request_id": "...", "error": "<大写码>"}`——仅两键、`error` 为**字符串**、无 500 码；03/04 由 GSI 返回 `{code, msg, data}`，先查 HTTP 再查业务 `code`。六个新码 `INVALID_SIGNATURE` / `CONFIG_NOT_FOUND` / `VERSION_MISMATCH` / `FACTS_EXPIRED` / `SERVICE_UNAVAILABLE` / `SHORTCUT_UNAVAILABLE`（`SHORTCUT_UNAVAILABLE` 禁止自动重试），与既有 18 码并存且不改既有行为。
- **判定是确定性规则计算，模型只做话术**：两层左折叠（`conditions[i].join` 与 `groups[i].join` 各自左到右、无 AND 优先级）、18 field / 8 op / 6 source、D-09/D-15/D-16/D-19~D-23 口径全部在代码内实现，不交给 LLM；展示信号统一为引擎重算出的可推荐卡片集合（Q20）：02 无卡则 `answer=""`/`cards=[]`/不调模型，HOME 返回全集，CHAT 带 `selected_task_ref` 命中仅该卡、未命中/不可推荐为 `cards=[]`+引导；`reason`/`label` 为固定逐字文案（Q23，`label` 只取「确认完成」/「确认签收」，Q22）；自然语言 `answer` 走 ADR-0008 非图场景键 `dec-answer`（模板 `dec_answer` / module `kb` / v1，Q24；System=骨架、Human=只读视图 JSON、普通 `ainvoke`，视图不含员工档案/设备/`progress`/标识键且不落日志，Q25），失败按 §六 逐字模板降级保 200（Q6 / Q26，保留 `journeys`/`cards`）。
- **出站走 `core/clients/gsi_contract.py`**（ADR-0013）：扩展 `get_dec_config()` / `get_dec_facts()`（GET 空正文摘要、签名路径重写），不在业务域或 `modules_gsi/` 私建客户端；`_send` 不自动重试，重试预算由编排层承担（每次最多 5s、仅网络/暂时性服务错误可在总预算内再试 2 次，DC-05）。
- **共享基座默认不变**：预测对错误码 / 错误体形状 / 验签 401·503 码 / 幂等台账不可用码 / 鉴权码的差异只通过可选参数与子类钩子实现（ADR-0015），不复制基座、不改 kb / voice 既有行为。
- **幂等语义两套**：01 以 `request_id` + `canonical_json_sha256(payload)` 判重（Q1；同键同体回放、同键异体 409 `IDEMPOTENCY_CONFLICT`）；02 方案 A 两段式（Q2）：摘要键取 `{event.id, event.type, event.subject_ref, event.occurred_at}`（`subject_ref` 缺失/`null`/`""` 归一为 `""`，不替代 04 员工，Q16；不含 `config_version`/`request_id`/`facts_ref`）；回放不扩展基座、controller 见 `is_replay` 走自定义分支（不调 `replay_response`，Q17）：只拉 04，按 `cycle_ref`（409 `IDEMPOTENCY_CONFLICT`）→ 回执/04 `config_version`（409 `VERSION_MISMATCH`）顺序比对，04 410/失败透传且台账行不动，一致时拷贝首次 body 仅替换 `request_id`/`config_version`/`facts_ref`（`event_id` 同值），`event_identity` 损坏 → 503；失败（含 410、瞬时失败）不缓存为成功。01 `type=2` 在模型校验与幂等预约后、出站前短路 503 并 `release`（Q18）。
- **入站正文脱敏（已裁决 Q5）**：`message` 复用请求级脱敏缝 `set_audit_redact_keys(request, {"message"})`（`router_class.py` L133-142）+ `log_body_on_failure=False`，不动全局 `_SENSITIVE_KEYS`，`response_json` 保留 `answer` 不脱敏。
- **ADR-0017**：`docs/adr/0017-predict-v3-contract-surface-and-dual-idempotency.md` 记录 `/v3` 契约面与两套幂等语义（Q27）。

## 待后续落地

以下属本轮设计明确「推到实施阶段」的项目，本目录只钉设计口径：

- **对外残余待确认（DC 组）**：DC-01 我方待办（确认 01/02 的 HTTPS 服务地址；UAT 部署后与 GSI 核对实际验签结果）；DC-05 我方另函提供 01/02 并发及限流建议、03/04 预计回查频率（生产容量与压测计划在联调收尾后共同确认）；DC-06 测试数据就绪时间与正式联调窗口待双方确认，待我方答复最早可提供验签或最小可联调版本日期（GSI 计划 2027-01-12 开展 SIT）；DC-07 暂缓（Test/PRD 基址与外部前缀、直连形态、上线前验证方式，环境切换前再对账）。排期：我方预计 2027-01-20 提测、2027-01-21 开始联调（建议窗口 2027-01-21~2027-01-29）。
- **内部设计决策（grill 第 1–2 轮 Q1–Q27 全部裁决，见 `01` §十一 两张裁决表）**：第 1 轮 Q1–Q15：01 摘要 `canonical_json_sha256(payload)`（Q1）、02 方案 A 两段式（Q2）、入站强校验 `X-Request-Id` 与字段格式（Q3）、`/v3` 挂载共用 `CONTRACT_V1_ENABLE`（Q4）、`message` 请求级脱敏 + 关 DEBUG 正文打印（Q5）、话术失败降级确定性模板保 200（Q6）、03 缓存 LRU 32 单飞无 TTL 失败不覆盖（Q7）、出站 5.0s/再试 2 次/0.2s 指数退避/10.0s 总预算（Q8）、`/v3` 入 `API_LOG_FORCE_PATHS`（Q9）、401 保留 `WWW-Authenticate`（Q10）、取不到 `request_id` 省略键（Q11）、`occurred_at` 须带显式偏移并规范化 `+08:00`（Q12）、出站调用级 `timeout` 参数（Q13）、不动启动/关停步骤（Q14）、`request_id`/`event.id` ≤128（Q15）；第 2 轮 Q16–Q27：`subject_ref` 归一 `""`（Q16）、02 自定义回放边界（Q17）、`type=2` 预约后短路（Q18）、入参边角校验（Q19）、展示口径统一信号（Q20）、04/03 对不上与计分范围（Q21）、`actions`/`label`/`matched_rule_ids` 固定表（Q22）、`reason`/`label` 逐字文案（Q23）、`dec-answer` 种子与调用形状（Q24）、只读视图与 PII 边界（Q25）、降级文案（Q26）、ADR-0017（Q27）。
- **测试 seam**：最高 seam 走 HTTP `POST /v3/dec/chat` / `POST /v3/dec/events`（自签五头、真实验签 / nonce / 幂等 / 审计）；出站 03/04 用 `httpx.MockTransport`；判定引擎纯函数层单测（覆盖 §9 规则与 §10 六条验收基线）；话术生成用确定性桩；真实模型留联调验收（`02` §六）。
- **场景种子与存量库补数**：同步 `sbp_ai_system_agent_config.json`（新增 `dec-answer` 行，sort 60，`deepseek-v4-flash`，模板版本 0）、`sbp_ai_system_prompt_template.json`（新增 `dec_answer` 模板行，module `kb`，v1，`variables={"language":"中文"}`）与新增幂等补数 SQL `backend/sql/patch_prompt_template_dec_answer.sql`（UUID 顺延，Q24），执行后调 `POST /api/v1/system/agent-runtime/reload`（`02` §三）。
- **管理台页面**：本模块无管理台页面需求；不新增 `/api/v1/predict/*` 接口。

# 06 · 服务大脑AI项目测试用例与结果文档

> 回答「**如何验证系统行为**」。收录各接口的测试用例、测试数据与测试结果。
> 本目录聚焦**测试活动本身**：包含可执行的测试用例与实测结果。
> 文档按编号平铺（不再为每个接口建子目录），数据统一放 `test-data/`。
> 归集起始 2026-11-03

---

## 一、文档清单

> 用例设计与实测记录合并在同一份测试报告中（不再单独维护「测试用例」文档），一份报告 = 一个被测接口族的契约说明 + 用例设计 + 实测结果。

| 编号 | 文档 | 测试范围 | 内容 |
| --- | --- | --- | --- |
| 01 | [01-解析接口出入参测试报告.md](01-解析接口出入参测试报告.md) | `/v1/parse/jobs`（#01）、`/v1/parse/jobs/{job_id}`（#02） | 接口契约与字段约束、9 个用例的设计与实测、轮询与状态流转、结论与执行方式 |
| 02 | [02-知识写入接口出入参测试报告.md](02-知识写入接口出入参测试报告.md) | `/v1/knowledge/entries`（03.1–03.4） | 知识 CRUD 全链路的用例设计与实测记录 + 8 个异常场景 |
| 03 | [03-检索接口出入参测试报告.md](03-检索接口出入参测试报告.md) | `/v1/knowledge/search`（#07） | 检索契约与字段约束、授权先于召回的 7 个正向用例 + 7 个异常场景（含 `natural_language` 501 待交付记录） |
| 04 | [04-会话与问答接口出入参测试报告.md](04-会话与问答接口出入参测试报告.md) | `/v1/chat/*`（#08–#15） | 8 个接口的字段与授权块必填差异、两个会话的分工铺场、15 个用例的设计与判定要点（实测待执行） |
| 05 | [05-重复治理接口出入参测试报告.md](05-重复治理接口出入参测试报告.md) | `/v1/knowledge/duplicates/*`（#16 / D06 / #17–#19）、`/v1/knowledge/entries/{id}/deactivate`（#20） | 9 个用例的设计与判定要点、D06「恰好 2/3」的相似度矩阵构造、结果快照与拒绝顺序；**实测 9/9 + 2 条铺场全部通过**（2026-11-20） |
| — | [test-data/](test-data/README.md) | 全部契约测试 | 请求数据（`requests/`）、样例文档（`source_file/`）与实测结果（`responses/`）；测试代码包内不存任何 JSON |

---

## 二、测试覆盖

### 2.1 解析接口（01）

1. **正向场景**：验证 `#01` 提交文档解析与 FAQ 解析任务的完整出入参契约
2. **反向场景**：验证文件类型不支持、文件超限、FAQ 条件必填缺失等异常处理
3. **幂等性**：验证同 `job_id` 重试不重复创建任务
4. **状态机**：验证 `#02` 查询的四态流转（queued → running → succeeded / failed）
5. 实测 9/9 全部通过；`pages` 为对象存储预签名 URL（13 页）

### 2.2 知识写入（02）

- **正向 CRUD 全链路**：新增（201）→ 读取基线（200）→ 修改（200，revision 递增）→ 读取修订版（200）→ 删除（200，`deleted=true`）→ 读取已删除（404）
- **异常场景**：重复创建、`content_hash` 不一致、`base_record_id` 不匹配（均为 409 STALE_REVISION），publication 不存在、删除不存在（404 NOT_FOUND），必填字段缺失、`chunks.seq` 不连续、`resource_type` 非法（400 INVALID_REQUEST）
- 实测 14/14 全部通过

### 2.3 检索（03）

- **正向场景**：关键词命中（多词 AND、`score` 与 `snippet` 口径）、`limit` 截断、库外词无证据、授权与租户隔离（越权 / 无团队 / 非数字 `user_id` / 异租户均 0 命中）、自然语言检索（向量召回 + RRF + rerank）
- **异常场景**：`authorization` 跨度超限 400、已过期 401、缺块 400、空白 `query` / `limit` 越界 / `mode` 非法均 400
- 实测 14/14 全部通过（`natural_language` 原为 501 未交付，T4.2 落地后重跑改判，命中 3 条）

### 2.4 会话与问答（04）

- **正向流程**：建会话（带/不带授权块）→ 列表 → 详情（不含历史，`messages` 整体省略）→ 改名 → 问答生成 → 详情含历史（`user` + `assistant`）→ 查操作结果
- **破坏性流程**：只用临时会话验证清空与删除；删除后详情一律 404，不泄漏存在性
- **异常场景**：`stream=true` 在检索与模型调用之前就 400、`authorization` 必填接口缺块 400、`user_id` 非数字 400、查未知操作 ID 404
- 15 个用例，**实测待执行**（依赖模型与向量化两个外部依赖）

### 2.5 重复治理与停用（05）

- **正向流程**：保存前查重（候选为未入库草稿）→ 分组查询首查 → 翻页（同一份 `result_id` 快照）→ 分组详情（`full_text` + `evidence`）→ 合并预览（`preview_hash` + `warnings`）→ D06 切片查重 → #20 停用
- **异常场景**：非法游标 400、D06 候选不在授权范围 400（越权检测必须拒绝，不能回「未发现重复」）
- **确定性构造**：D06 用姊妹篇当候选（切片 1、2 与主篇逐字相同、切片 3 换成参考文献），`duplicate_chunks / total_chunks = 2 / 3` 对上契约示例值；相似度矩阵与 0.65 阈值的边界风险见报告 §1.3
- **实测 9/9 + 2 条铺场全部通过**（2026-11-20，dev 环境）：11 个请求的 HTTP 与关键字段逐条记录在报告 §4.2；D06 的 `duplicate_ratio` 恰为 `0.6666666666666666`，与契约示例值逐位一致；`#17` 首查与翻页返回同一 `result_id`，非法游标与越权候选均 400 `INVALID_REQUEST`

### 2.6 管理端管理能力（pytest，`backend/tests/modules/kb/`）

管理端 `/api/v1/kb/*` 不走契约签名，用例用 `httpx.ASGITransport` 直接打 ASGI 应用并断言库内行。与契约报告（01–05）的区别：这里验的是**页面能看到的操作**（自助上传、主动治理、逻辑删），不是 GSI 的出入参。

| 文件 | 覆盖 |
| --- | --- |
| `test_parse_job_admin.py` | 上传 md → 后台解析到 `succeeded`（含 `file_meta.submitted_by=admin` 与 `options` 快照）；空文件 / 非白名单后缀 / 超 `PARSE_MAX_FILE_BYTES` 均在**受理前**返回 400/413 且任务行不增长；同文件重复上传生成不同 `job_id` |
| `test_dup_group_admin.py` | `detect → list → check → preview` 全链路（含 `preview_hash` 回写 `merged_preview`）；不存在的发布单元/空范围 400；手工造分组无快照时预览 409 |
| `test_knowledge_admin.py` | 版本/切片/基线/删快照 + 发布单元**逻辑删**（`detail` 仍 200 且 `status=deleted`、重复删除幂等、`status=active` 过滤 total=0、版本与切片不减少） |
| `test_publication_entry.py` | 管理台正文三件套（= 03.1 / 03.3 / #20）：正文自动切片后 `content_hash` 与 03.2 基线一致、`seq` 连续、`kb-` 前缀自生成、空壳补录（归属字段同步）、已生效再写入 409、修订保留旧快照（`v2` + 旧切片 online）、基线不符 409、无快照修订/停用 409·400、停用后切片 `archived` 且版本 `searchable=false`、二次停用 409、空白正文不落行 |
| `test_publication_source.py` | 发布单元**来源与关联**（只读溯源）：写入渠道按 `record_id` 前缀判 `admin`/`contract`/`pending`；按 `parse_job.file_meta->>'doc_id'` 命中解析任务；无匹配回空列表 + `hint`；不存在 404；列表 `resource_id` 精确过滤（解析任务侧反查入口） |

**前置条件**：需要 PostgreSQL（`db_reachable()` 探测 `DATABASE_HOST:DATABASE_PORT`）。库不可用时用例整体 `skip`，不会假通过；若连得上但库不可读，会以 `ConnectionRefusedError` 失败（先查网络与库进程）。

**实测（2026-11-05，dev 库 192.168.29.120:39990）**：`pytest tests/modules/kb -q` → **106 passed**（含新增 10 条正文写入 + 5 条来源溯源用例）；`pytest tests -q` → **245 passed**，无失败无跳过。

---

## 三、测试辅助工具

为简化契约测试流程，项目提供了测试辅助接口（POST 与 GET 共用同一处理函数）：

| 项 | 说明 |
| --- | --- |
| 路径 | `POST` / `GET` `/v1/test/signed-headers` |
| query 参数 | `method`（必填，GET/POST/PUT/DELETE）、`path`（必填）、`query`（可选，不含 `?` 前缀） |
| 请求体 | **完整的原始请求体**，服务端逐字节算摘要；GET 传空正文 |
| 服务端自决 | `client_id` 取 `CONTRACT_V1_CLIENT_ID`、`timestamp` 取当前毫秒、`nonce` 每次随机，调用方无需传 |
| 返回 | `headers`、`signing_string`（7 行签名原文）、`client_id`、`timestamp_ms`、`nonce` |
| 后台日志 | 输出请求体、请求体长度、请求体 SHA-256、自定义安全头、Apifox 请求头（与 `tests/contract/debug_signed_headers.py` 同一份调试信息） |

知识整包摘要同样不在脚手架里算，而是由 `POST /v1/test/content-hash` 按服务端唯一口径计算：

| 项 | 说明 |
| --- | --- |
| 路径 | `POST` `/v1/test/content-hash` |
| 请求体 | 待计算的写入正文（必须含 `chunks`），如 `{"chunks": [...]}`，metadata 等其余字段忽略 |
| 返回 | `content_hash`（`sha256:<hex>`）、`chunk_count` |
| 调用方 | `tests/contract/client.py` 的 `resolve_content_hash()`：把请求文件里的 `__COMPUTED_AT_RUNTIME__` 换成真值 |
| 数据问题 | 正文非 JSON / 缺 `chunks` / 切片缺 `seq` 或 `seq` 非数字 → 400 |

**启用条件**：`env/.env.dev` 中配置 `CONTRACT_TEST_ENABLE=true`，且 `CONTRACT_V1_SHARED_SECRET` 有值

**安全提示**：测试辅助接口**不经过签名验证**，生产环境必须关闭。

---

## 四、测试执行

```bash
cd backend

# 1. 生成签名头（读 01_parse_jobs_doc.json，输出可直接粘贴到 Apifox / curl）
.venv\Scripts\python.exe -m tests.contract.debug_signed_headers

# 2. 解析接口契约测试（01），回写 test-data/responses/（一请求一响应，与 requests/ 同名）
.venv\Scripts\python.exe -m tests.contract.run_parse_tests

# 3. 知识写入接口契约测试（02），同样按同名规则回写 test-data/responses/（16 个请求 → 16 个响应）
.venv\Scripts\python.exe -m tests.contract.run_knowledge_tests

# 4. 检索接口契约测试（03）：先铺场再检索，按同名规则回写 test-data/responses/（15 个请求 → 15 个响应）
.venv\Scripts\python.exe -m tests.contract.run_search_tests

# 5. 会话与问答接口契约测试（04）：建两个会话，破坏性用例只作用于临时会话
.venv\Scripts\python.exe -m tests.contract.run_chat_tests

# 6. 重复治理与停用契约测试（05）：含两条铺场，按同名规则回写 test-data/responses/
.venv\Scripts\python.exe -m tests.contract.run_duplicate_tests

# 7. 管理端管理能力（自助上传 / 主动治理 / 逻辑删）：库可用时真实执行，不可用时 skip
.venv\Scripts\python.exe -m pytest tests/modules/kb -q
```

需先启动服务（默认 `127.0.0.1:8002`）。改动 `test-data/requests/` 后要重跑对应脚本，否则 `responses/` 里的请求快照与实际入参不符。

---

## 五、与其他目录的关系

| 目录 / 文件 | 关系 |
| --- | --- |
| [`../01-服务大脑AI项目需求与架构文档/`](../01-服务大脑AI项目需求与架构文档/README.md) | 接口契约手册定义了接口的规范，本目录验证实际实现是否符合规范 |
| [契约手册 §六 · 01–03.4](../01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md) | 用例字段与手册逐条对照 |
| [契约手册 §七 · 04 关键词 / 自然语言检索](../01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md) | #07 检索用例字段与手册逐条对照 |
| [契约手册 §七 · 对话历史 / 对话生成](../01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md) | #08–#15 会话与问答用例字段与手册逐条对照（授权块必填与否按接口区分） |
| [契约手册 §七 · 重复治理 + §九 重复治理对接说明](../01-服务大脑AI项目需求与架构文档/05-接口契约与数据基线/01-知识平台与AI接口对接说明-v3.md) | #16–#19 / D06 / #20 用例的字段、阈值与拒绝口径与手册逐条对照 |
| [`../../backend/app/modules_api/kb/`](../../backend/app/modules_api/kb/) | 被测实现：`parse/`（#01/#02）、`knowledge/`（03.1–03.4、#07 与 #20 停用）、`chat/`（#08–#15）与 `duplicate/`（#16–#19 / D06）；协议基座见 `backend/app/modules_api/base/` |

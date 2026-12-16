# 重构主线路线图

本文件是重构工作的**唯一入口**。新窗口的 agent 或人接手时，先读这里，不要从零重新调研。

主线不是「把重构做完」，而是一批**彼此独立的深化机会**，每条各自走完整流程、各自合入。做完一条就回这里更新状态表。

---

## 一、怎么用这份文件

1. 看下面的**状态表**，挑一条 `待办` 且没有前置阻塞的。
2. 按**每轮的标准流程**（第六节）推进，不要在流程外动手。
3. 一条做完，回来改状态表，并把新增的术语 / 决策写进 `GLOSSARY.md` 和 `docs/adr/`。

状态表里每个候选都标了**推荐强度**，来自 `/improve-codebase-architecture` 的评审结论：`Strong` 是有实测证据、删掉会集中复杂度；`Worth exploring` 方向对但边界还需谈清；`Speculative` 需要先核实前提。

---

## 二、状态表

| 编号 | 候选 | 推荐强度 | 状态 | 证据起点 |
|---|---|---|---|---|
| C2 + C3 + C9 | 查询层类型化：`Query` / `Condition` / `PageRequest` 收口 | Strong | ✅ **已完成** | `backend/app/core/query.py` |
| C7 | `rich_print` 477 行，实际只用了 1 个函数 | Strong | ✅ **已完成** | `backend/app/core/rich_print.py` |
| C8 + C9 剩余 | docstring 变成可校验的规格 + 裸 `-> Any` 分级清扫 | Strong | ✅ **已完成** | `backend/scripts/check_docstrings.py` |
| C1 | `lifespan` 从 153 行函数变成步骤表 | Strong | ✅ **已完成** | `backend/app/startup.py` |
| C4 | GSI 只读资源：从「复制 6 个文件」到「声明 1 条」 | Strong | ✅ **已完成** | `backend/app/modules_gsi/resources.py` |
| C5 | 解析流水线：跨步可变状态收进一个对象 | Strong | ✅ **已完成** | `backend/app/modules/kb/parse_job/step.py` |
| C6 | 契约投影：把确定的出参形状写进类型 | Worth exploring | ✅ **已完成** | `backend/app/modules_api/**` |
| C10 | `vector_store.py` 635 行里约 570 行无调用方 | Speculative | ✅ **已完成** | `backend/app/core/rag/pipeline.py` |
| AR | 智能体运行时：checkpointer 持久化 + `create_agent` 标准化装配 | — | ✅ **已完成** | `.scratch/agent-runtime/spec.md` |
| FAQ | 大文档 FAQ 抽取：段级并发、预算归位到模型行、续跑按段号集合 | Strong | ✅ **已完成** | `.scratch/large-doc-faq-extraction/spec.md` |
| C11 | 语音质检计分与报告装配：从 `runner.py` 提成纯计算 module `rule_scoring` | Strong | ✅ **已完成** | `backend/app/modules/voice/qc_job/rule_scoring.py` |
| C12 | 一轮问答编排：`completion` 与 `completion_stream` 的骨架收进纯编排 module `turn` | Worth exploring | ✅ **已完成** | `backend/app/modules/kb/chat/turn.py` |
| C13 | 契约守卫拆缝：验签流程与幂等生命周期各归 `signature.py` / `idempotency.py`，`deps.py` 只留 FastAPI 接线 | Worth exploring | ✅ **已完成** | `backend/app/modules_api/base/signature.py` / `idempotency.py` |
| C14 | 两份手写步骤台账：逐字同构的骨架（状态 / 生命周期 / 续跑扫描 / 看门狗判定）收进 `core.step_ledger` | Worth exploring | ✅ **已完成** | `backend/app/core/step_ledger.py` |
| C15 | 响应投影回到响应模型：删掉契约层的手工 dict 重建，改为纯投影函数直出响应模型实例 | Worth exploring | ✅ **已完成** | `backend/app/modules_api/kb/duplicate/projection.py` |
| C16 | 前端大页面拆状态 module：parseJob 首发（`useParseJob` 状态 / `parseJobModel` 纯计算 / 瘦视图），其余大页逐页跟进 | Worth exploring | ✅ **已完成** | `frontend/src/views/module_kb/parseJob/useParseJob.js` |

---

## 三、已完成

### 查询层类型化（C2 + C3 + C9 的查询层部分）

**解决了什么**：同一套查询语义曾有两处实现（`CRUDBase` 与 `SbpReadCRUD` 各自解析条件构造），分页换算散在 24 处手写，类型在 `search: Any` / `preload: list[str | Any]` 上泄漏。现在查询语义只有一个实现，分页是值对象，类型能静态校验。

**落地物**：

- `backend/app/core/query.py`（630 行）—— `Query` / `Condition` / `PageRequest` / `q_field`；`InvalidConditionError`；`Query.of()` 是唯一归一化入口，`Query.take()` 取走条件供非 SQL 消费者使用
- `backend/app/core/base_crud.py` —— 拆出 `ReadOnlyCRUD`（写方法在类型上不存在）；条件解析单点
- `backend/app/modules_gsi/base.py` —— 从 247 行降到 55 行，只剩 `SbpBase` 与 `SbpReadCRUD(ReadOnlyCRUD)` 一层薄适配
- `backend/tests/core/test_query.py`（317 行）+ 改写后的 `test_base_crud.py` —— 43 个纯函数测试，覆盖三条归一化口径、操作符分派、分页换算、排序兜底
- commit `241fac4`（87 文件，+2097 / −1445），已快进合入 `develop`

**两处用户可见的行为变更**（合入前已确认）：

1. GSI 各列表接口的默认排序，从「接口层恒非空的全局主键升序」变成业务声明的排序 —— 之前业务侧写的默认排序被永久覆盖，从未生效
2. 操作符或取值非法时，从静默忽略 / 退化等值改为抛 `InvalidConditionError` —— 之前 `CRUDBase` 返回空条件列表（静默丢条件），`SbpReadCRUD` 退化成等值比较

**顺带删除**：`backend/app/common/request.py`（`PaginationService`，59 行，全仓 0 引用；是分页语义的第三处重复实现）。

**这次暴露的流程问题，下一轮要避免**：8 张票被一次提交落地，`expand → migrate → contract` 的分批没有真的发生（瓶颈是其中一张票的验收标准写成了终态，把其余票的工作全部提前吃掉）。**下一轮若票数超过 4 张，要求按批次提交，每批独立可绿。**

### C7：`rich_print` 只留 `pretty_log`

477 行降到 37 行。原 16 个函数里 15 个全仓零引用（`render` / `markdown_*` / `json_*` / 文件读写几组以及它们的私有辅助），三个调用点都只导入 `pretty_log`，签名与输出格式未变。

- 删除前先做全仓 grep：15 处匹配全部落在 `rich_print.py` 自己文件内
- 三个调用点做了导入冒烟：`modules_api/base/deps.py:27`、`modules_api/base/test_utils/controller.py:16`、`tests/contract/debug_signed_headers.py:21`
- commit `1ecb582`（−462 / +17），已快进合入 `develop`

这一条不需要 spec 和 tickets —— 纯删除，调用面已经用 grep 加导入冒烟锁死。

### C8 + C9 剩余：docstring 规格与闸门

**解决了什么**：「函数注释要规范（参数、返回值说明）」此前没有任何机制承载——全仓 1317 个函数里 940 个有 docstring，但有参数的 1121 个函数中 752 个只有摘要、没有参数段，且两种段头写法并存（`Args:` 52 处、`参数:` 27 处）。现在规格写进了文档、由脚本守住。

**落地物**：

- `docs/standards/01-后端-命名与代码格式.md`（原 `docs/coding-standards.md`，2026-12-16 并入 `docs/standards/`）—— docstring 规格与 `Any` 政策
- `docs/adr/0003` —— 段头为什么用英文、存量为什么不批量补、为什么只有返回值标注全量把关
- `backend/scripts/check_docstrings.py`（约 330 行，纯标准库）—— 五条规则，默认只查本次改动碰到的函数
- commit `49774d0`（文档）、`b8d9e6b`（脚本）、`b56f32a`（类型收紧，11 文件 +151 / −79）

**C9 的结果**：返回值标注 26 处全部补齐（全仓零违规）；`_sql_errors` 用 `ParamSpec` + `Concatenate` 修好被擦掉的签名；6 处裸 `Any` 收紧（`request_body` 三个函数与 `idempotency_payload` 收成 `JsonValue`，`jsonable_response_content` 同步，`import_module` 收成 `type[Any]`）。

**grilling 定下 13 个决策，落地时有 4 处按实测改了口径**（都写进了 ADR 或标准）：

1. 原定「ruff 窄子集 + 自建脚本」两条腿走。实测 ruff 的 `D` 规则无法既只对改动函数生效、又不污染全局 `ruff check`（进 pyproject 就让每次 ruff 变 200+ 红字），于是把「有没有 docstring」也收进同一个脚本，一条命令一个输出。
2. 原定修 2 处装饰器。实测只有 `_sql_errors` 是真泄漏；`observability/tracing.py` 的 `traced` 用 `TypeVar F` 已经把调用方看到的签名保住了，内部那个 `Any` 不传染，不动。
3. 闸门增量口径从「文件级」改成「**函数级**」：`git diff` 行区间与函数行区间求交集。文件级会让「动一下这个文件就得补完它的存量债」（`common_util.py` 一次就要补 20 处）。
4. R3 跳过**路由处理函数**：否则 16 个契约端点要给 `request` / `payload` / `reservation` 写约 48 行参数说明，正是标准禁止的复述签名。同理豁免嵌套 `wrapper` 与 `@overload` 桩。

**写标准时抓到的自相矛盾**：初稿 1.4 写「参数只在语义非显然时写」，与闸门 R3「有参数就必须有 Args 段」互斥——照初稿执行，每碰一个函数要么违规、要么写废话。最终把 1.4 改成「写行为、不写类型」：段必须列全（机器校验），描述里出现类型名就是错的。

### C1：`lifespan` 变成步骤表

**解决了什么**：`backend/app/__init__.py` 里 154 行的 `lifespan` 平铺 16 步（启动 13 + 关停 3），失败语义混着三种代码形状（被调函数自守、现场 `try/except`、裸调用）、靠读注释才能分辨；「哪些步骤有先后依赖」也只能从注释里还原。现在步骤是可枚举的数据，失败之后怎么办由 `Step.on_error` 决定，`lifespan` 只剩三行。

**落地物**：

- `backend/app/startup.py`（301 行）—— `Step` 值对象 + `_run` 执行器 + `STARTUP_STEPS` / `SHUTDOWN_STEPS` 两张表 + 16 个步骤函数
- `backend/app/__init__.py` —— 235 行降到 91 行，只剩装配（异常出口、两套路由、健康检查、前端挂载）
- `backend/tests/core/test_startup.py` —— 假表验四种执行语义，真表验顺序快照

**七个决策**（全部按推荐落地，无改口）：

1. 步骤表放 `app/startup.py` 单文件，与 `app/bootstrap.py` 平级——一个管表、一个管顺序
2. 顺序靠**元组位置**表达，不引入依赖图；五条真实硬约束写进模块 docstring
3. 失败语义收敛成 `on_error: Literal["self", "guard", "fatal"]`，从代码形状变成数据
4. `settings.X_ENABLE` 这类开关留在步骤函数体内首行，表里不放条件字段
5. 日志归步骤自己（「新建 3 张表」这种信息只有步骤知道），执行器只打失败
6. `run_startup(steps=STARTUP_STEPS)` 允许注入假表——这是本条唯一的 seam
7. 关停复用同一个执行器，但 `abortable=False`：关停阶段抛异常没有接收方，不能带走后面的连接释放

**一处刻意的收紧**：`on_error="self"` 的步骤如果仍然抛出异常，执行器记 `warning` 而不是沉默——被调函数的正常失败路径已在内部打过日志，能走到执行器说明它的兜底漏了，这是需要修的信息，不是噪音。

**一处行为变化**（比原来更稳）：关停阶段的 `flush_pending_api_logs` 与 `engine.dispose` 原本是裸调用，现在失败只记日志。原实现里前一步抛异常会带走后面的连接池释放。

### C4：GSI 只读资源声明化

**解决了什么**：12 个 GSI 只读资源各由 `model / schema / crud / service / controller / __init__` 六个文件组成，靠隐式模板复制——6 个「原表直出」资源的 `crud.py` 是逐字同构的 11 行，`service.py` 与 `controller.py` 之间只差四处字符串（summary 前缀、成功 msg、默认排序、detail 用哪个出参）。新增一个资源要抄六个文件，改一条 summary 要开三个文件。现在这类资源只登记一行。

**判据**（决定一个资源落在表里还是留在目录里）：**这张表的查询语义是否仍只是 `ReadOnlyCRUD` 的直调**。与端点数量无关——`faq/faq_publication` 只有 1 个端点，但逐行解析生效规则，属加工资源。

**落地物**：

- `backend/app/modules_gsi/resources.py` —— `SbpResource` 声明 + `READ_ONLY_RESOURCES` 六条 + `SbpReadService` + `build_router()` + `DECLARED_ROUTERS`
- 删掉 18 个文件（6 个资源的 `crud.py` / `service.py` / `controller.py`），资源目录只剩 `model.py`、`schema.py` 与一句话的 `__init__.py`
- `backend/app/api/v1/routers.py` —— `/gsi` 域改成「加工资源逐个列 + `*DECLARED_ROUTERS`」
- `backend/tests/modules/gsi/test_gsi_openapi_snapshot.py` + `gsi_openapi.json` —— 26 条端点的契约快照，**改造前先生成**（commit `bee5048`）

**五个决策**（全部按推荐落地）：

1. 只把 6 个纯声明资源搬进表，6 个加工资源原样保留——把 `doc_publication` 那 270 行联表塞进 hook 等于自造 DSL
2. 声明表独立成 `app/modules_gsi/resources.py`，与 C1 的 `app/startup.py` 同构：一个管表、一个管装配
3. 差异点全部做成字段（`path` / `label` / `tag` / `pk` / `detail_schema` / `order`），`pk` 直接存 `Annotated[int, Path(...)]` 这种现成对象；不留钩子
4. 先落 OpenAPI 快照测试、再动代码，改后逐字比对
5. 两形状并存的边界规则写成词条进 `GLOSSARY.md`

**快照测试当场抓到的两个陷阱**（都属于「类型上看着对、FastAPI 静默降级」，接口不报错）：

1. `from app.core.query import Query` 会静默覆盖 FastAPI 的 `Query`——注解里的 `Query()` 变成项目的查询对象，FastAPI 认不出就把参数退化成请求体，6 个 `/list` 的筛选参数全部消失而 `/detail` 一切正常。改用 `QuerySpec` 别名，并把这条写进模块 docstring。
2. 本模块不能加 `from __future__ import annotations`——注解里写的是 `resource.query_param` 这样的运行时表达式，延迟求值就解析不到闭包里的 `resource`。

**一处行为变化**：无。26 条端点的路径、方法、summary、tag、参数名与约束、参数 description、响应模型名与改造前逐字相同。`operationId` 会变（由端点函数名派生），无人依赖，故刻意不纳入快照。

### C5：解析流水线的执行编排

**解决了什么**：`run_parse_job` 曾是单个 258 行函数：15 个入参平铺在签名上，跨步流转的值是 13 个局部变量，再由 8 个 `if STEP_X in todo:` 块按**书写顺序**推进——而 `todo` 是 `set`，执行顺序只存在于读者眼里。现在「一次执行怎么跑」是可枚举的数据：一个不可变请求 + 一个跨步状态 + 一张步骤表。

**判据（接缝在哪）**：由「谁拥有顺序」决定。`pipeline.py` 拥有「一份文档怎么变成正文、切片、页图、建议」，`runner.py` 拥有「一次任务按步骤跑、每步落什么台账、重跑从哪一步接」。两侧只共享 `pipeline` 的公开函数。

**落地物**：

- `backend/app/modules/kb/parse_job/runner.py`（649 行）—— `ParseRequest`（frozen，15 字段）、`ParseState`（可变，13 字段 + `from_snapshots`）、`_StepTracker`、8 个 `_step_*(state)`、`_STEP_HANDLERS` 步骤表、`run_parse_job`
- `backend/app/modules/kb/parse_job/pipeline.py` —— 743 行降到 338 行，只剩解析能力；`_build_pages` 公开成 `build_pages`
- `backend/app/modules/kb/parse_job/admin_service.py` —— 删掉 `ParseSubmitTask` 与 `run_submitted_parse`（管理端与契约入口共用 `run_parse_job`，`submit_upload` / `retry` 直接产出 `ParseRequest`）
- `backend/tests/modules/kb/test_parse_runner.py`（232 行，8 个用例，不挂 `@requires_db`）—— 4 个快照恢复口径、2 个派发顺序（含非零起点）、2 个失败落成任务结果

**等价性四约束**（写在 `runner.py` 模块 docstring 里）：

1. **顺序**：派发用 `steps[index:]` 这个有序切片，不用 `set`。`PARSE_STEPS` 里 `faq` / `chunk` 相邻且互斥，所以任一资源类型下有序切片的先后恰好等于原 `if` 块的先后。
2. **warnings 是累加器**：preprocess → extract → chunk → pages 依次追加，告警顺序是产物的一部分，不能改成并行或重排。
3. **skip 只作用于本步**：后续步骤照跑，所以「预处理没跑」必须让 pages 步自己看见 `state.preprocessed is None` 再 skip 一次。
4. **进度只由 `_track_step` 推进**：失败路径不推进——那一步并没有完成。

**十个决策**（全部按推荐落地，无改口）：

1. 行为边界是**严格等价**，不是顺手改语义——「告警顺序依赖步骤顺序」这类隐式契约用等价约束钉死，语义改进单开
2. 拆分粒度止于「状态对象 + 步骤函数 + 执行器」，不再上元数据表
3. 15 个入参收进 `ParseRequest`（frozen）；`failure_code` / `failure_message` **无默认值必填**——取值属于调用方词汇，领域层不预设
4. 单一 `ParseState` 装 13 项，不拆转瞬对象（「预处理后」与「解析后」不各自成对象）
5. `steps` / `index` / `todo` **不进** state：派发留在执行器里，状态只装产物
6. 新建 `runner.py` 而不是继续塞在 `pipeline.py`
7. 删掉 `run_submitted_parse`，两个入口共用 `run_parse_job`
8. `_step_artifacts` 里 `document is None` 的分支保留并加注释——`_resume_point` 那条硬规则变更时它是保护，不是死代码
9. 新接缝只补纯函数单测，不复制既有流水线测试
10. 测试独立成 `test_parse_runner.py`，全部靠替身驱动（`_resume_point` / `_STEP_HANDLERS` / `PARSE_JOB_SERVICE` 三处 monkeypatch）

**必须遵守的陷阱**：`runner` 里 `parse_and_chunk` 要写成 `pipeline.parse_and_chunk(...)`，不能值导入——`test_parse_job.py` 用 `monkeypatch.setattr(pipeline, "parse_and_chunk", boom)` 替换它，值导入会让替换**静默失效**，测试仍绿而实际路径已经变了。

**两处与设计原文的偏差**（都写在代码注释里）：

1. `_build_pages` 改名 `build_pages`：跨模块调用私有名不干净，连带改了 `test_parse_job.py` 的一行调用。
2. `split_text` 直接从 `app.core.rag` 导入而未经 `pipeline` 门面：它是 `core.rag` 的切片策略，绕经 `pipeline` 只多一层依赖——这是上面那条陷阱的反向例外。

**行为变化**：无。`test_parse_job.py` + `test_parse_job_admin.py` + `test_parse_runner.py` 共 45 个用例，`43 passed / 2 failed`，两条失败都是**环境性**、且重构前即存在：

- `test_parse_job_accepts_then_reaches_succeeded` —— `core.autocrlf=true` 让 `mock_gsi.py` 的三引号字面量以 CRLF 落盘，`preprocess` 归一到 LF 后字节不等，多出一条「文本编码已归一为 UTF-8」告警
- `test_admin_publish_writes_approved_chunks_verbatim` —— 本机没有 embedding 后端，`entry_service` 把向量化异常包成 `EntryEmbeddingError`，`publication/service.py` 翻成 500

### C6：契约投影——把确定的出参形状写进类型

**解决了什么**：`backend/app/modules_api/**` 的出参此前是 `dict[str, Any]` 拼装：21 条 `/v1` 端点在 OpenAPI 里只露出一部分模型，`#15` 的 `result` 更是自由对象，调用方拿不到静态保证；service 里的「拼字典」与 schema 里的模型声明是两份可能漂移的形状。

**判据（哪些形状定死）**：契约手册里有字段表的就定死——那是与 GSI 商定的对外口径；手册标「可选 / 条件」的保留开口，但用序列化口径表达（`exclude_unset` / `exclude_none`），而不是放宽成 `dict`；真正开放的只有 `metadata`，收成 `dict[str, JsonValue]`。

**落地物（6 个批次，各自独立可绿）**：

- 批次 1 `9278249` —— `/v1` 响应形状快照（`tests/stages/m1_contract/v1_response_shape.{py,json}`），改造前先落
- 批次 2 `fcc501b` —— `error_body()` 返回 `ContractErrorResponse`，错误体只声明一次
- 批次 3 `ad701cc` —— parse：#01 / #02，含 `ParseJobResult` 定型
- 批次 4 `579c3a6` —— knowledge：03.1–03.4 / #07 / #20
- 批次 5 `a55663a` —— duplicate：#16–#19 / D06，条件字段首用 `response_model_exclude_unset`
- 批次 6 `b2d465f` —— chat：#08–#15，`#15` 的 `result` 收成四结构联合；`record_receipt` 收模型

**十个决策（Q1–Q10，全部按推荐落地，无改口）**：

1. 四类缺口一起收口（自由 `dict`、裸 `Any`、错位字段、错误体重复），不挑着做
2. service 直接构造并返回响应模型实例，不写「先 validate 再 dump」
3. 严格等价：先落快照，再逐条比对形状，不顺手改语义
4. 分批顺序：基座（快照 + 错误体）→ parse → knowledge → duplicate → chat
5. `#02` 按契约定型，动手前先列出「将被丢弃的键」（`edited` / `edited_time`）
6. `#15` 四结构联合 + `model_validator` 钉住 `operation` ↔ 类型
7. duplicate 的投影所有权留在领域层（`to_payload` 是字段口径的出处），契约层只声明模型当闸门
8. `record_receipt` 收模型，序列化在依赖里做；`replay_response` 原样回
9. `error_body()` 返回模型，仍走 `json.dumps(model_dump(), ensure_ascii=False)`
10. `EntryQueryResponse.metadata` / `ParseJobRequest.metadata` 收成 `dict[str, JsonValue]`

**两条实测过的机制**（不是照文档推断）：

1. `exclude_unset` 让「投影里没给的键」整键消失，而显式给的 `None` 保留为 `null`；模型实例与 `dict` 两种返回形态行为一致（最小 FastAPI 探针验过）。所以条件字段用前者，`next_cursor` 这类「靠 null 表示结束」的字段不会被吞掉
2. `response_model` 是唯一的运行时执行点：返回 `dict` 时它只做「过滤 + 补默认」，返回模型实例时才真正校验。两处都不报错的漂移，只有快照比对能显形

**行为变化**：无。21 条端点的成功响应形状由快照逐字守住；`#02` 少了两个契约外的键，是 Q5 明确要的收窄。

**已知红（既有，非本条引入）**：`tests/modules/kb/test_keyword_search.py` 6 条与 `test_natural_language_search.py` 同类空召回——`7b653321` 给检索授权加了 `sbp_km_doc` / `sbp_km_doc_record` 两个 JOIN，而 `search_support.gsi_publication()` 只插 `sbp_km_doc_publication` 一行。已用 HEAD 对照定性（stash 后同版本代码同样 6 红），夹具补齐另开一笔。

### C10：`vector_store` 去留——删掉备用向量层

**解决了什么**：`core/rag/vector_store.py`（635 行）是一套自持表名与索引名的通用向量层，但它从未接入任何链路——`ensure_vector_store` / `upsert_documents` / `search_documents` / `delete_documents` / `count_documents` / `page_documents` / `close_vector_store` / `vector_store_ready` 全部零调用方。唯一有真实消费方的只有 `validate_embedding`（8 行）。而 kb 域早有一条完整路径：写入 `sbp_ai_kb_chunk.embedding`，检索由 `modules/kb/retrieval` 的原生 SQL 读同一列。两条路径只活了一条，另一条是「文档里写着待收敛、代码里早已停摆」。

**前提核实结论**（路线图原先标注「未核实」）：`pipeline.py` 与 `rag/__init__.py` 里的引用全是 docstring，其中 `pipeline.py` 提到的 `upsert_chunks` 在仓库里零定义。所以「约 570 行无调用方」成立。

**判据**：`validate_embedding` 有真实调用方，其余全部零调用；删除后 kb 的写入与检索链路一行未动。

**做了什么**：

- `validate_embedding` 迁到 `core/rag/pipeline.py`（编排层同时掌握「向量化」与「写库前校验」），由 `app.core.rag` 门面导出；测试迁到 `tests/core/test_pipeline.py`
- 删除 `vector_store.py` 与其 20 条单测
- 连带删除零消费者配置：`VECTOR_ENABLE`、`VECTOR_AUTO_CREATE`、`Settings.psycopg_url`（docstring 写「LangGraph PostgresSaver 专用」，而 `PostgresSaver` 全仓零引用）、`psycopg[binary]` 依赖；四个 `env/.env.<env>` 里的 `VECTOR_ENABLE` / `VECTOR_AUTO_CREATE` 一并删（`Settings` 是 `extra="forbid"`，留着启动即失败）
- `VECTOR_DIM` 保留：`sbp_ai_kb_chunk.embedding` 列宽、`clients.embedding` 维度告警、多处测试都以它为准
- 文档校正：`rag/__init__.py`、`pipeline.py`、`retrieval/crud.py`、`clients/embedding.py`、根 `README.md`、`devops/README.md`、`initdb/00-init.sql`、`docker-compose-postgres.yml`（原先「按 `VECTOR_AUTO_CREATE` 补建扩展」的描述是错的——`ensure_pgvector_extension()` 一直是无条件幂等执行）
- AI 表数 24 → 22

**四个决策**：① `validate_embedding` 落 `pipeline.py`（不是 `clients/embedding.py`——那里的 `_warn_dimension` 只告警不阻断，是另一档语义）；② 连带删掉三个零消费者配置与 `psycopg`，但**不碰** `loops.py`（它的理由是 psycopg **异步**，与同步连接池无关，理由在 `PostgresSaver` 删除时就已过期，另开一笔）；③ 库中孤儿表不写 DDL（无法判断哪个环境建过，一个可能删错表的脚本比两张空表危险）；④ 记 ADR-0005。

**行为变化**：无。`#03/#05` 的写入与 `#07` 的检索链路未动；`validate_embedding` 的错误码与文案逐字保留。唯一可见变化是启动不再接受 `VECTOR_ENABLE` / `VECTOR_AUTO_CREATE` 两个 env 键（`extra="forbid"`）。

**遗留（已由 AR 闭环）**：`loops.py` 的 Selector 循环理由当时已过期（为已删的 `PostgresSaver` 服务），删除要动 `main.py` 的 loop factory，故留待单独裁决。AR 接入 psycopg 异步 checkpointer 后，这个理由重新成立——Windows 的 `ProactorEventLoop` 不被 psycopg 异步模式接受，`loops.py` 保留且成为「能否持久化」的代码保证（commit `6bd1362`）。

### AR：智能体运行时（checkpointer 持久化 / 模型运行时 / 提示词模板 / 智能体装配 / 问答切换）

**解决了什么**：多副本部署下会话状态无处可放——Windows 开发机上「没有 checkpoint 表」只是这个问题的投影，不是根因；模型这层的读表 / 构造 / 快照挤在一处，内容解析还有两份实现（推理块会被当成正文拼进答案）；系统级提示词只能写死在代码里，改一句措辞要发版；「模型 + 提示词 + 工具」没有配置落点。七张票：`01-checkpointer` / `02-model-runtime` / `03-prompt-templates` / `04-agent-assembly` / `05-generation-seam` / `06-switch-to-agent` / `07-remove-fallback-and-docs`。

**落地物**（七张票、六笔提交：`6bd1362`（01–03）/ `4fc6194`（依赖说明）/ `471bc84`（04）/ `beeacd9`（05）/ `a730601`（06）/ 本笔（07））：

- `backend/app/core/checkpointer.py` —— `AsyncPostgresSaver` + 独立 `AsyncConnectionPool`（`open=False`，在事件循环里打开，`autocommit` + `prepare_threshold=0` 是官方 `setup()` 的前提）；`setup()` 幂等建四表；四条降级条件各有可见原因；`forget_threads` 只尽力而为
- `backend/app/core/loops.py` —— 显式事件循环工厂。C10 记录的「过期理由」在这里变回真实约束：psycopg 异步模式拒绝 Windows 的 `ProactorEventLoop`
- `backend/app/core/agents/{registry,model_builder,model_runtime}.py` —— 读表 / 构造 / 运行时快照三段分居；装配报告一行日志；单行失败只跳过该行；判死只约束业务取用路径
- `backend/app/core/messages.py` —— 内容解析唯一实现（整条正文 strip、流式增量不 strip、推理增量认 `additional_kwargs` 与 reasoning / thinking 块两种形态、用量求和全空返回 `None`）
- `backend/app/modules/system/prompt_template/service.py` —— 发布版解析（`active` 里版本最大）+ `{{var}}` 渲染（必填缺失即失败、多余变量告警）+ `load_published`；种子 `backend/sql/sbp_ai_system_prompt_template.json` 只放格式与安全边界
- `backend/app/core/agents/assembly.py` —— 装配器：配置行 + 模型字典 + 模板目录 → 已编译图 + 装配事实（含指纹）；模型 / 模板 / 工具摘要未变则复用实例；单条失败只进失败清单，整批无可用条目时按「当前没有可用智能体」失败，不新增契约错误码
- `backend/app/modules/system/agent_config/` —— `sbp_ai_system_agent_config`（调用键 / 模型键 / 模板名 + 钉选版本 / 工具 / 中间件 / 默认 / 启用 / 排序）+ 种子 `backend/sql/sbp_ai_system_agent_config.json`；写接口与页面按 spec 留给下一笔
- `backend/app/modules/kb/chat/generation.py` + `prompt.py` —— 生成阶段收成一个接缝（`AgentAnswerGenerator` 取已装配图执行）；证据块、「格式与安全边界」、本轮问题各只此一份；thread 由 `thread_id_for_session` 派生，超字符预算开 `:2` / `:3`… 并用裁剪后的业务历史播种（ADR-0007）

**四个决策**：① psycopg 依赖回归（ADR-0005 曾按零消费者删掉），且显式带 `binary` extra——纯 Python 实现要求系统 libpq，Windows 开发机与 bookworm-slim 镜像都没有，缺了连 `import psycopg.pq` 都失败，checkpointer 于是静默降级、目标落空；② 判死只约束 `from_config=True` 的档案，管理侧连通性测试要真的试一次；③ 解析函数住 `app/core/messages.py` 而不是 `core/chat/`——放 chat 包里会成 `clients → chat → judge/rerank → clients` 的环；④ 提示词模板只收格式与安全边界，业务约束由调用方随请求传入。

**后四笔的刻意取舍**：

1. 05 先删掉自研的流式 / 一次性出口，业务改取框架模型实例走 `ainvoke` / `astream`，内容与用量解析只留 `core/messages.py` 一份；这一步不切换行为，只为把「生成」抽成一个可替换协作者。
2. 06 用一次性开关灰度：两条路径对调用方不可区分，失败口径（503 / 502 / 空内容兜底）逐字不变；thread 派生、预算重开、清空清理都在这一笔落地，并顺手修掉「重开后仍读旧 `_last_answer`」的真 bug。
3. 07 按 spec 写死的撤除条件（契约脚本全绿 + 一轮复测）删掉开关与直出实现：`KB_ANSWER_AGENT_ENABLE`（含四个 `env/.env.*`）、`DirectAnswerGenerator`、`build_messages` / `_OUTPUT_RULES` / `_TURN_TEMPLATE`、以及直出专属的 `RUN_GENERATE` / `llm_config` —— 生成阶段的 run 由图自己产出。
4. 语言与格式边界的口径归模板发布版（种子里的 `{{language}}`，默认「中文」）：契约 #14 的 `options.language` 写进本轮状态，由装配层每轮按同一模板重渲染（`RenderedPrompt.render()`），不在别处另开字符串替换；`get_answer_generator()` 保留为测试替换生成侧的唯一接缝。两条都写进 ADR-0007 的 Consequences。

**遗留**：`ChatStreamChunk.reasoning` 已能产出但暂无生产消费者（前端折叠待接）；`checkpointer_backend()` 目前只有测试与排障脚本消费；契约脚本 `backend/tests/contract/run_chat_tests.py` 需打真实服务与库，由人决定执行时机（不进自动化范围）。

### FAQ：大文档 FAQ 抽取（段级并发 / 预算归位到模型行 / 按段号续跑）

**解决了什么**：100–150MB 的文档不只是「上限不够」，更是「跑得完却等不起」——20 余段严格串行要一到两小时，30 分钟无进展判定随时误杀活任务；预算口径被问答共用行上的 `max_tokens` 绑架（1500 / 4096 会把每段截断，还会被冒充成「返回空内容」）；续跑快照只记「连续完成了几段」，并发乱序后重跑会把已完成段重做一遍、重复付费；FAQ 的调用口径散在 `pipeline.py` / `faq_extract.py` / `faq_segments.py` 三处，改一段提示词要横跨两个模块。

**落地物**（六张票、七笔提交：`1538499`（01 抽出 `faq_answer`）/ `4971b9f`（02 预算归位）/ `1da1184`（03 `done_indexes`）/ `db4cd0e`（04 段级并发）/ `92a821b`（05 运维 SQL）/ `2ea78a2`（路线图补线）/ 本笔（06 实测回填））：

- `backend/app/modules/kb/parse_job/faq_answer.py` —— 「一段正文怎么调一次模型」：结束原因判定、截断话术（带模型行键与当前 `max_tokens`）、JSON 数组提取、页码夹取、问答投影，以及「答案是不是半句话」的尾巴正则
- `backend/app/modules/kb/parse_job/json_output.py` —— 「围栏 + 括号区间」提取唯一实现，FAQ 与建议元数据共用
- `backend/app/modules/kb/parse_job/faq_extract.py` —— 编排：切段 → 按 `done_indexes` 只补缺段 → `Semaphore` + `TaskGroup` 并发（`PARSE_FAQ_CONCURRENCY`，设 1 即串行）→ 按段号合并；失败取消其余在飞段、保留已完成段写新形状快照，报错带「第 k/共 N 段失败」前缀
- `backend/app/core/agents/profiles.py` —— FAQ 输出上限兜底 `PARSE_FAQ_MAX_TOKENS=16384` 落在 `builtin` 层（行值优先，场景不钉死数字）
- `backend/sql/patch_faq_model_row.sql` —— 存量库运维三步（建 `faq-extract` 行 → 场景行指向 → reload），幂等且带「目标行存在且启用」守卫；`patch_model_config_no_env.sql` 第 4 段改为指向它
- `docs/adr/0010`（页码归属）、`docs/adr/0011`（本线四个决策）；测试 `test_faq_extraction.py` / `test_faq_json_output.py` / `test_parse_runner.py`

**四个决策**：① 不提高 200MB / 300 页 / 50 万字上限，也不替业务分册——拆分的 `doc_id` / `version` 归属只有业务知道；② 并发只改调度、不改产物：切片按段号升序合并、告警按段号拼接，同一输入两次运行可比对；③ 续跑语义从「连续完成几段」改成「已完成段号集合」，旧形状按前缀恢复（存量失败任务升级后直接 retry，不清台账）；④ 预算三角各自归位——输出上限按模型行、整体预算 300s 走 `purpose_timeout`、段大小 20000 字符，FAQ 与问答不再共用一条行的 `max_tokens`。

**实测（2026-12-01，本机 dev 库 + 本机服务 + 真实模型，20 段 txt）**：

- 并发 3：216.1s / 20 段 / 162 条；并发 1：472.8s / 20 段 / 132 条 → 约 **2.19x**（达不到 3x 是段耗时离散 + 各轮一次段内重试，复现证据见 `.scratch/large-doc-faq-extraction/06-report.md`）
- 1500 陷阱：failed 12.3s，台账新形状 `{"segments": [], "done_indexes": [], "total_segments": 20}`，截断只调用一次；改回 16384 后 retry 212.5s 补满 20 段
- 旧快照（`done_segments=1`，docx 59 页）：retry 56.5s，「共 4 段，已完成 1 段…本次要补 3 段」，第 1 段未被重调；页码用独特事实锚点抽验 3/3 与原文一致

**已知边界**：纯文本没有 `page_map`，FAQ 页码按 ADR-0010 统一记第 1 页；旧快照会把升级前的 30000 字预算告警原样带回（`_from_legacy` 的设计，不是新缺陷）；带页文档的 `page_from` 由模型按段回报，不保证单调——排序保证的是 `seq` 连续，不是页码不减。

---

## 四、待办候选的证据摘要

空。C10 与 AR 已完成（见第三节）。新的候选从 `/improve-codebase-architecture` 重新产出，加进第二节。

---

## 五、建议顺序

状态表已全部完成，没有下一条。

C7 / C10 那种**纯删除**不需要完整 grilling（调用面用 grep 加导入冒烟就能锁死），但「前提是否成立」必须先核实完再动手；其余的**不建议跳过 grilling 直接写 spec**：`to-spec` 只做综合、不做访谈，跳过去等于让 agent 替你设计决策。

---

## 六、每轮的标准流程

```
/grill-with-docs   →  /to-spec  →  /to-tickets  →  /implement 或 /implement-spec  →  /retro
   把设计谈透          写成 spec      切成带阻塞边的票        按批次落地                  改进环境而不是代码
```

`grill-with-docs` → `to-spec` → `to-tickets` 三步**必须在同一个上下文窗口里连续完成**，中途不清理。落地阶段每张票各开一个干净窗口。

## 七、两条硬约定

- **分支**：每条线开 `refactor/<slug>`，做完合回 `develop`；不直接在 `develop` 上改
- **校验**：只跑**与改动直接相关的增量测试**加上改动文件的 ruff，**不跑 pytest 全量套件**；全量回归的时机由人决定

---

## 八、指针

| 内容 | 位置 |
|---|---|
| 领域术语 | [`GLOSSARY.md`](../GLOSSARY.md) |
| AI 数据归属与 chunk 事实源 | [`docs/adr/0001`](adr/0001-ai-data-ownership-and-chunk-source-of-truth.md) |
| 查询语义单点实现 | [`docs/adr/0002`](adr/0002-query-layer-single-implementation.md) |
| 团队规范总则（单一真源入口） | [`docs/standards/00-总则.md`](standards/00-总则.md) |
| docstring 规格与 `Any` 政策（正文） | [`docs/standards/01-后端-命名与代码格式.md`](standards/01-后端-命名与代码格式.md) |
| docstring 规格的取舍 | [`docs/adr/0003`](adr/0003-docstring-standard-and-args-header.md) |
| 契约出参由响应模型承载 | [`docs/adr/0004`](adr/0004-contract-response-models-as-single-shape-declaration.md) |
| 向量只落在业务分片表，不保通用向量层 | [`docs/adr/0005`](adr/0005-vector-only-in-chunk-table.md) |
| `checkpoint*` 四表不带 `sbp_ai_` 前缀 | [`docs/adr/0006`](adr/0006-checkpoint-tables-naming-exception.md) |
| 业务消息表与 checkpointer 的双真源分工、超预算开新 thread | [`docs/adr/0007`](adr/0007-dual-source-of-truth-and-thread-budget.md) |
| 查询层那条线的 spec 与 8 张票 | `.scratch/query-layer-typing/`（**未入库**，仅本机；已完成的决策摘要见第三节，不要依赖此目录） |
| `/v1` 响应形状快照（21 条端点 + 可达模型） | `backend/tests/stages/m1_contract/v1_response_shape.json` |
| 原始评审报告（10 个候选的完整论证） | `%TEMP%\architecture-review-20261120.html`（**临时文件**，随时可能被清理） |

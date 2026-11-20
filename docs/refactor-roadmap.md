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
| C5 | 解析流水线：跨步可变状态收进一个对象 | Strong | 待办（需先 grilling） | `backend/app/modules/kb/parse_job/step.py` |
| C6 | 契约投影：把确定的出参形状写进类型 | Worth exploring | 待办（边界先谈清） | `backend/app/modules_api/**` |
| C10 | `vector_store.py` 635 行里约 570 行无调用方 | Speculative | 待裁决（前提未核实） | `backend/app/core/rag/vector_store.py` |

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

- `docs/coding-standards.md` —— 只规定 docstring 与 `Any` 两件事，明确不覆盖命名与分层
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

---

## 四、待办候选的证据摘要

**C5 — 解析流水线状态对象**
`backend/app/modules/kb/parse_job/step.py` 的跨步可变状态散在函数参数与实例字段里，一个步骤改了状态，下游靠约定知道。目标是收进一个显式对象。

**C6 — 契约投影**
`backend/app/modules_api/**` 的出参形状目前靠 `dict` 拼装，调用方拿不到静态保证。方向对，但「哪些形状该定死、哪些该留开口」需要先谈。

**C10 — `vector_store` 去留**
评审报告称 635 行里约 570 行没有调用方，唯一确证的外部消费者是 `validate_embedding`（`backend/app/modules/kb/publication/entry_service.py:26`）。**前提未核实**：`app/core/rag/pipeline.py` 与 `app/core/rag/__init__.py` 里还有引用，需要先确认哪些是活路径。这条不是工作项，是一个**需要你拍板的问题**：留着当备用向量层，还是删掉只保 `validate_embedding`。

---

## 五、建议顺序

1. **C5 / C6** —— 各自一轮
2. **C10** —— 等你裁决，不是排期项

C7 那种**纯删除**不需要 grilling（调用面用 grep 加导入冒烟就能锁死）；其余的**不建议跳过 grilling 直接写 spec**：`to-spec` 只做综合、不做访谈，跳过去等于让 agent 替你做设计决策。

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
| docstring 规格与 `Any` 政策（正文） | [`docs/coding-standards.md`](coding-standards.md) |
| docstring 规格的取舍 | [`docs/adr/0003`](adr/0003-docstring-standard-and-args-header.md) |
| 查询层那条线的 spec 与 8 张票 | `.scratch/query-layer-typing/`（**未入库**，仅本机；已完成的决策摘要见第三节，不要依赖此目录） |
| 原始评审报告（10 个候选的完整论证） | `%TEMP%\architecture-review-20261120.html`（**临时文件**，随时可能被清理） |

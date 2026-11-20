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
| C8 | docstring 变成可校验的规格 | Strong | 待办（等 retro 产出） | 全仓 926 个函数 |
| C9 剩余 | 裸 `-> Any` 分级清扫 | Strong | 待办（与 C8 合并） | 全仓 20 处裸 `-> Any` |
| C1 | `lifespan` 从 153 行函数变成步骤表 | Strong | 待办（需先 grilling） | `backend/app/__init__.py` |
| C4 | GSI 只读资源：从「复制 6 个文件」到「声明 1 条」 | Strong | 待办（需先 grilling，最大一块） | `backend/app/modules_gsi/**` |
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

---

## 四、待办候选的证据摘要

**C8 — docstring 规格**
926 个函数签名里 850 个没有参数说明，且注释密度极不均匀（有的是长篇，有的是零）。目标不是「多写注释」，而是让 docstring 变成一条**可校验的规格**：函数必须有参数与返回值说明，由 ruff 的 pydocstyle 规则守住。**不要现在凭空定标准** —— 等 retro 从这次 87 个已按新写法落地的文件里归纳。

**C9 剩余 — 裸 `-> Any` 清扫**
20 处裸 `-> Any` 里约一半是该留的（真正的鸭子类型边界），另一半是没标。查询层这条线已处理掉其中最承重的一处（装饰器擦签名导致 `page()` / `get()` 对调用方是 `Any`）。剩下的是机械清扫，与 C8 一起做成一份标准 + 一个闸门，不要拆成 ticket。

**C1 — `lifespan` 步骤表**
`backend/app/__init__.py` 的 `lifespan` 是约 153 行顺序执行的函数（文件共 230 行），12 个启动步骤平铺。目标是变成声明式的步骤表，让「启动了什么」可枚举、可单独测试。**需要一个设计决策：步骤之间有哪些隐式依赖顺序**，所以先 grilling。

**C4 — GSI 只读资源声明化（最大一块）**
12 个只读资源各由 6 个文件组成，靠隐式模板复制，新增一个资源要抄 6 个文件。目标是声明 1 条、生成其余。**注意：现在并发安全了**（查询层那条线已合入，GSI 12 个资源的文件不再被别的线占着），但它是本清单里改动面最大的一条，值得单独一轮。

**C5 — 解析流水线状态对象**
`backend/app/modules/kb/parse_job/step.py` 的跨步可变状态散在函数参数与实例字段里，一个步骤改了状态，下游靠约定知道。目标是收进一个显式对象。

**C6 — 契约投影**
`backend/app/modules_api/**` 的出参形状目前靠 `dict` 拼装，调用方拿不到静态保证。方向对，但「哪些形状该定死、哪些该留开口」需要先谈。

**C10 — `vector_store` 去留**
评审报告称 635 行里约 570 行没有调用方，唯一确证的外部消费者是 `validate_embedding`（`backend/app/modules/kb/publication/entry_service.py:26`）。**前提未核实**：`app/core/rag/pipeline.py` 与 `app/core/rag/__init__.py` 里还有引用，需要先确认哪些是活路径。这条不是工作项，是一个**需要你拍板的问题**：留着当备用向量层，还是删掉只保 `validate_embedding`。

---

## 五、建议顺序

1. **C8 + C9 剩余** —— 等 retro 的产出，做成标准 + ruff 闸门
2. **C1** —— 一轮 grilling 后落地
3. **C4** —— 单独一轮，最大一块
4. **C5 / C6** —— 各自一轮
5. **C10** —— 等你裁决，不是排期项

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
| 查询层那条线的 spec 与 8 张票 | `.scratch/query-layer-typing/`（**未入库**，仅本机；已完成的决策摘要见第三节，不要依赖此目录） |
| 原始评审报告（10 个候选的完整论证） | `%TEMP%\architecture-review-20261120.html`（**临时文件**，随时可能被清理） |

# 模块按角色分层：五层 / 三层 / 一层

后端资源目录长期沿用「每资源五层（controller / crud / model / schema / service）」模板，GSI 只读侧的每资源六文件变体在 12 个资源上共产生 4066 行代码，其中 6 个无联表资源的 `crud.py` 全文 11 行、彼此同构。这套模板把「目录形状一致」当作目的，但资源的角色并不一致：有的直接映射对外接口，有的只做内部支撑（幂等台账、步骤快照、回调重试），有的仅承担跨域 ORM 引用。「五层齐不齐」成了 review 的硬要求，导致新增一个纯内部表也得配齐五层，反向鼓励样板。服务大脑语音质检域（voice）本轮（2026-12）按 GSI v3 契约重建表设计时，需要把这个隐性倾向钉成显式判据。

本 ADR 钉住一件事：**资源目录的分层数量由它在系统里的角色决定，不由「所有资源保持一致形状」决定**。判据三条：

| 角色 | 判据 | 层数 | 目录内容 |
| --- | --- | --- | --- |
| **对外资源** | 直接映射一个对外接口（契约面 `/v1` 或管理台面 `/api/v1`）；有独立的入参/出参/校验/异常映射 | **5 层** | `controller.py` + `service.py` + `crud.py` + `schema.py` + `model.py` |
| **内部支撑** | 不映射任何对外接口，但被其他资源的 service 读写；需要类型约束与查询语义 | **3 层** | `crud.py` + `schema.py` + `model.py`（消费方 service 直接调 CRUD，不再套一层 service 空转发） |
| **纯 ORM** | 只被 `select(Model.join(...))` 用到，从不通过它做 CRUD；跨域只读表常用此形态 | **1 层** | `model.py` 单文件 |

**Status**: accepted

## Considered Options

- **所有资源统一五层**：否决。GSI 只读侧的 11 行同构 `crud.py` 与「无对外接口」的内部表被强行配 controller/service，是本轮 voice 重建希望摆脱的模式。
- **所有资源统一三层（model/schema/crud），controller 全部下沉到域顶层**：否决。对外资源需要「接口级校验 + 异常映射」的落点，把它抽到域顶层会让一个 controller 文件承载多个资源的路由，与 `modules_api/router.py` 的 `DOMAIN_CONTROLLERS` 逐资源登记惯例冲突。
- **由实施者按当下感觉判断**：否决。同一个 `qc_step`（步骤台账）在上一次评审被建议加 controller 便于运维查询、这次又被建议剥离，判据不存在时决策会漂移。
- **按角色分层，五层 / 三层 / 一层三档（已采用）**：判据以「是否映射对外接口」为主，「是否被独立消费」为辅。表可枚举、review 可核对。

## Consequences

- **首次应用**：语音质检域（voice）按 v3 契约重建的 7 张表按本判据落位——`qc_job` / `qc_result` / `qc_report` / `finding` / `review` 是 5 层，`qc_step` / `qc_callback_ledger` 是 3 层；无 1 层（voice 无跨域只读需求）。详见 `00-document/11-服务大脑-语音质检相关资料/03-技术方案与实现设计/02-业务模块说明.md`。后续回调台账新增管理台只读接口，按下方「判据升级」将 `qc_callback_ledger` 就地升为 5 层，现为 6 张五层 + 1 张三层。
- **不追溯**：本 ADR 不要求已经落地的 kb / system / gsi 域立刻重构。kb 域 `parse_step` 现况是 3 层（`model.py` + `schema.py` + `step.py`，controller 在 `parse_job` 里），符合本判据；system 域台账表（`sbp_ai_system_nonce` / `sbp_ai_system_idempotency` / `sbp_ai_system_request_log`）是内部支撑但当前落 `modules/system/` 的独立子目录，本 ADR 之后新表按判据落位、既有表保留。
- **判据升级**：一个「内部支撑」表若后续新增对外接口（例如运维页要查 `qc_callback_ledger` 的重试历史），**就地升 5 层**，不需要新 ADR；反向降级同理（对外接口下线，controller/service 删除即可）。目录层数是**当下角色**的结果，不是一次定终身。
- **与 ADR-0002 的关系**：ADR-0002 管 CRUD 基座（`ReadOnlyCRUD` / `CRUDBase` / `SbpReadCRUD`）的实现单点，本 ADR 管**资源顶层目录**该放几层文件。两者正交：本 ADR 决定「有没有 crud.py」，ADR-0002 决定「crud.py 继承哪个基座」。
- **与 ADR-0003（docstring 规格）的关系**：三层资源没有 controller/service，docstring 检查器只查存在的文件，不会因为「缺 controller.py」报错。
- **不适用**：`modules_gsi/` 下的 12 张跨域只读表按 ADR-0001 归 GSI 侧所有，本服务只引用，形态上属于「纯 ORM」或「1 层 + schema」；本 ADR 的三档判据不改变那条既有约定。
- **本 ADR 不覆盖**：单个文件内部的分层（例如 `service.py` 是否再拆 helper 文件），也不覆盖命名规范（`sbp_ai_[模块]_[业务名]` 见 `modules/__init__.py`）。

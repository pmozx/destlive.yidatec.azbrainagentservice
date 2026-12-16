# 语音质检流水线用手写步骤台账编排，不引入图编排框架

项目已把 langgraph 钉为直接依赖（`pyproject.toml`：「随 langchain 传递引入；显式钉版本防漂移（当前无直接图编排代码）」），但全仓没有一处 `StateGraph` / `add_node`——图只以两种形态存在：`core/agents/assembly.py` 经 `langchain.agents.create_agent` 编译出的问答智能体图（唯一消费者是 kb 问答生成），以及 `core/checkpointer.py` 的会话后端（ADR-0007 钉死它「只承载模型上下文，不是任务状态真源」）。语音质检按 GSI v3 契约重建时，其流水线是一条固定八步批处理（拉取录音 → ASR → 拉规则目录 → 选版 → 逐规则判定 → 聚合计分 → 装配报告 → 出站回调），编排手段存在两个候选：对齐 `parse_job` 的手写步骤台账，或用项目"已有"的 LangGraph StateGraph。不钉这一条，后来的读者会在 langgraph 已在依赖清单的事实下面反复问「qc 为什么不用图」；而第一个动态路由需求出现时，也没有明确的换轨判据。

本 ADR 钉住三件事：**voice 域流水线编排 = DB 步骤台账 + service 内顺序驱动**；**模型调用走非图场景通道，"复用已引入的模型栈"与"图编排"是两个概念**；**重开图编排讨论的三条触发信号**。

**Status**: accepted

## Considered Options

- **LangGraph StateGraph 编排流水线**：否决。三点错配——(1) 图执行态在 checkpointer、步骤台账必须在 DB（GSI 会重推、服务会重启、运维要扫超时），两边都维护「进行到哪一步」是双真源，且与 ADR-0007 对 checkpointer 的定位相反；(2) 图的核心能力是模型驱动的动态路由与条件边，qc 是不依赖模型决策的固定线性流，用不上只背复杂度；(3) 会开出「多步长任务」的第二套编排范式（parse_job 手写、qc 用图），正是 ADR-0002 处理过的同职责并存病。
- **引入 langgraph 但只当执行壳、DB 台账仍为真源**：否决。图状态与表状态每步都要对账，checkpointer 退化成纯开销；等于付了框架的成本，买到的只是把 `if/elif` 换个写法。
- **引入外部任务队列框架（Celery / ARQ 等）**：不在本 ADR 范围。项目现状是进程内 asyncio + DB 台账驱动（parse_job 同构），无 MQ 基础设施；voice 不单独引入，未来全域若要换执行模型另立 ADR。
- **手写 `qc_step` 台账 + service 顺序驱动，对齐 parse_job（已采用）**：续跑快照、`attempt` 乐观锁、看门狗扫超时、FATAL_STEPS 中断判据四项能力在 `modules/kb/parse_job/step.py` 已有实测形状可迁移；`sbp_ai_voice_qc_step` 表设计见 `00-document/11-服务大脑-语音质检相关资料/03-技术方案与实现设计/03-表结构设计.md` 表 4。

## Consequences

- **`sbp_ai_voice_qc_step` 是步骤状态的唯一权威源**：不存在第二份「图执行态」；每步状态变更必须携带 `attempt`（乐观锁），与 parse_job 同不变量。
- **ai 类规则的 LLM 判定走非图场景通道**：在 `app/core/agents/scenes.py::SCENES` 登记场景键（首版建议 `qc-rule-judge`，命名沿用 `parse-faq` / `kb-grade-judge` 的 kebab 惯例），配置行落 `sbp_ai_system_agent_config`，经 `AgentRuntime.scene` 取「模板 + 档案」做单次模型调用。ADR-0008 的「缺行即 503、不回落代码旧骨架」不变量同样适用。
- **概念区分钉死**：上一条是「复用已引入的模型调用栈」，不是「图编排」——本 ADR 禁的是后者（业务域直接构造 StateGraph / 使用图运行时），不禁前者。业务侧继续不得直接 `import create_agent`（`core/agents/__init__.py` 既有禁令）。
- **重开触发信号**：出现以下任一情形时，图编排讨论必须重新立项（新 ADR），不得静默滑入——
  1. **动态路由**：判定结果决定后续流程分叉（如 `not_applicable` 率超阈值自动触发人工复核子流程，复核结论回灌计分），FATAL_STEPS 二元集合表达不了多路条件边；
  2. **循环回灌**：报告产物经模型自评后带轮次上限地重跑中间步骤，手写循环 + 每轮断点语义等于重造 checkpointer 已做好的事；
  3. **人审中断恢复**：流程需要「暂停在中间步骤、人工输入后从断点继续」且存在多个并存等待态。
  只要 qc 仍是「八步走完即结束」的批处理，三条均不成立，引入即纯复杂度税。
- **范围**：只钉 voice 域 qc 流水线。不构成「全项目禁用图编排」的一般性禁令——其他域（如未来对话式复核）若需要图形态，按自己的 ADR 立项，并先回答 ADR-0007 的状态真源分工。
- **共享骨架**：voice 与 parse_job 逐字同构的步骤状态、单步生命周期、续跑扫描与看门狗判定模板收在 `app/core/step_ledger.py`（C14）；表、CRUD、字段集与领域续跑守卫仍各归各域，此处「手写台账」的定位不变。
- **落地文档同步**：`01-实现方案.md` §四跨链路关注点与 §六 ADR 索引、`02-业务模块说明.md` §五与相邻域分工已加指针。

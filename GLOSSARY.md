# 词汇表

只收录在本仓库里**被收敛过**、且容易望文生义的术语。写代码、写 spec、写测试时用这里的叫法，不要另起同义词。

架构决策的来龙去脉在 `docs/adr/`，此处只给定义和落点。

## 查询层

**Query** —— 一次查询的全部结构化筛选条件。由查询模型（Pydantic 的 QueryParam）归一而来，不可变，按列名索引一组 `Condition`。

查询语义的唯一载体。任何把筛选条件表达成「未类型化键值映射」或「`**kwargs`」的做法，都不叫 Query。

**Condition** —— 单条筛选条件，由一个操作符和一个值组成。只能通过具名构造器产生（等值、模糊、集合包含、区间、日期、月份、判空），构造器负责钉死「操作符 + 值」的合法组合，因此非法组合在构造点就失败。

**QueryOp** —— 操作符的封闭集合。它是个 `Literal` 联合而不是裸字符串，目的是让拼错在类型检查阶段可见，而不是在拼 SQL 时静默降级。

**raw_filters** —— 不受 Query 约束的原始 SQL 条件，用于 Query 结构上表达不了的过滤（典型是 JSONB 路径匹配、窗口聚合）。开口是显式的：参数名本身就承认它绕过了结构化过滤，且只接受列级表达式，不接受 JOIN 与聚合。它不是兜底路径，正常情况下不该被使用。

**PageRequest** —— 分页请求值对象：页序号、每页条数、排序。从接口层构造后一路传到数据访问层，页序号与偏移量的换算只在它内部发生一次。偏移量不是业务层的概念。

**ReadOnlyCRUD** —— 只提供查询能力的基类。GSI 只读表的 CRUD 从它派生，**写方法在类型上不存在**。

## 契约层

**响应模型（response model）** —— `/v1` 接口对外形状的唯一声明，落在 `app/modules_api/<域>/schema.py`。路由用 `response_model` 引用，service 直接构造并返回实例，结果台账存的是它的 JSON 投影。它不承载业务规则，只当闸门：契约外的键被丢弃、缺必填键当场报错。

领域层的投影函数（如 `dup_result.to_payload`）仍是字段口径的出处，响应模型不另写一套取值逻辑——两处各写一遍就是两份会漂移的形状。

**条件字段** —— 只在某些场景出现的出参字段。两种序列化口径不是一回事：`response_model_exclude_unset` 让「投影里没给的键」整键消失（用于条件字段），`response_model_exclude_none` 让「值为 null 的键」消失（用于「本场景不适用」）。显式给 `null` 的字段（如 `next_cursor`）只能用前者——契约靠 null 告知分页结束，**缺键与 null 不是一回事**。

**结果结构（result structure）** —— 契约 #15 超时查询里 `result` 的四种形态：生成回执、会话回执、删除回执、清空回执。`operation` 单独定不了类型（#13 清空也记 `mutation`），类型由必填字段区分，再由 `model_validator` 钉住 `operation` ↔ 类型，以及它与 `status` / `result_visible` 的合法组合。

## 应用装配

**步骤表（step table）** —— 应用生命周期的唯一载体：一组有序的 `Step`，每个 `Step` 只由「名字 + 无参协程 + 失败语义」三部分组成。启动与关停各一张，`lifespan` 只负责按表执行，不再持有任何顺序逻辑。

顺序靠**位置**表达，不建依赖图；少数几条真实顺序约束写在 `app/startup.py` 的模块 docstring 里，并由 `tests/core/test_startup.py` 的顺序快照守住。失败语义只有三种取值：`self`（被调函数自己兜底并记日志）、`guard`（执行器兜住，记 error 后继续）、`fatal`（上抛，拒绝启动）。

**会话持久化（checkpointer）** —— 多轮会话状态的落库后端：`AsyncPostgresSaver`，与业务库共用 DSN、连接池独立，关停时先于业务池释放。拿不到持久化条件（开关关闭 / 非 PostgreSQL / Windows `ProactorEventLoop` / 建连建表失败）时降级为进程内 `InMemorySaver`——重启即丢、多副本不共享，所以降级一律打 error，只有「开关关闭」是运维意图才打 info。四张 `checkpoint*` 表的命名例外见 ADR-0006。

## 模型与提示词

**模型运行时（model runtime）** —— 「配置行 → 可用模型实例」的进程级装配段，落在 `app/core/agents/model_runtime.py`。三件事各归各位：读表在 `registry`（带 TTL 与降级）、构造在 `model_builder`（provider 归一、参数装配、实例与 httpx 池分桶缓存）、运行时只持有快照与取用口径（`model_for` / `aclose`）。三者互不读对方的表或状态。

**装配报告（assembly report）** —— 一次模型装配的结果：可用键、失败清单、默认键、缺默认行的服务类型、装配时间，启动日志按它打一行。单行配置建不成只跳过该行并记 error，同批其它行照常可用；默认键只指向真正建成的模型。嵌入 / 重排序的默认行也进报告：只做「能不能构造」的静态体检，缺默认行的类型单独列出——两类服务缺了就整体 503。

**判死（verdict）** —— 装配期把某条配置行判为不可构造（对话行构造失败，或嵌入 / 重排序默认行缺 `base_url`），取用时直接给可读 503 原因，不再发一次注定失败的请求。所有档案都来自配置表（没有 env 档案），所以判死覆盖全部业务取用路径；唯一例外是管理侧连通性测试——它就是要真的试一次才知道通不通。

**提示词模板（prompt template）** —— 系统级提示词的版本行，落在 `sbp_ai_system_prompt_template`：`{{变量}}` 占位符、`status` 三态（draft / active / retired）、`variables` 给默认值（`null` 表示必填）。**发布版是 `active` 里 `version` 最大的一行**，草稿与退役版不参与装配；变量取值只来自模板自己的 `variables`，不读请求上下文。种子在 `backend/sql/`，只放格式与安全边界，业务约束由调用方随请求传入。

**骨架（bone）** —— 提示词模板发布版渲染出来的那段文本，只装话术与判定标准（引用怎么标、没证据怎么办、语言）。与**业务约束（business，契约入参 `prompt_text`）** 是两条不同的文本：合成 system 时业务约束在前、骨架在后（`compose_system_prompt`），任何场景都不另立顺序。

**场景（scene）** —— 一个「要骨架 + 模型档案」的调用点，与它是否装配成图无关。四个场景登记在 `app/core/agents/scenes.py` 的 `SCENES`，场景键就是 `sbp_ai_system_agent_config.agent_key`：`kb-answer` 装配成图走生成，`parse-faq` / `parse-suggest` / `kb-grade-judge` 不建图、只调一次模型。归属（哪个键属于哪个用途、要不要成图）写在代码里，配置行只决定用哪个模型与模板；**缺行是明确失败（503），不回落代码里的旧骨架**（见 ADR-0008）。

**场景资产（scene assets）** —— `AgentRuntime.scene(key)` 的返回值：渲染好的骨架、该行的模型档案、以及 `模板名@版本`。解析与二判都从这里取，不各自读库；要按本轮语言重渲染时用 `template.render({"language": ...})`，不要自己拼字符串。契约里的 `model_key` 已废弃：模型只由该行的 `model_config_key` 决定，调用方传什么取值都不参与选型（保留字段与校验，忽略取值，见 ADR-0009）。

## 数据边界

**GSI 只读表** —— 归 GSI 侧所有、本服务只引用不写入的表（`sbp_` 前缀，见 ADR-0001）。「不写入」这件事由类型系统承载：继承 `ReadOnlyCRUD` 的 CRUD 上没有 `create` / `update` / `delete`，而不是靠代码评审时的自觉。

**原表直出资源（table-direct resource）** —— 查询语义只是 `ReadOnlyCRUD` 直调的 GSI 只读资源：没有联表、没有逐行加工、没有自己的查询方法。登记在 `app/modules_gsi/resources.py` 的 `READ_ONLY_RESOURCES` 里，服务与路由由 `build_router()` 生成，资源目录只剩模型与出参。

判据是**「这张表的查询语义是否仍只是 `ReadOnlyCRUD` 的直调」**，与端点数量无关——`faq/faq_publication` 只有一个端点，但逐行解析生效规则，属于**加工资源**，四件套留在目录里手写。资源一旦需要自己的查询方法（联表、按用户反查、建树、规则解析）就搬出表；退化回直调就搬回来。

## 解析流水线

**执行编排（run orchestration）** —— 一次解析任务「按什么顺序跑、每步落什么台账、重跑从哪一步接」。落在 `app/modules/kb/parse_job/runner.py`，与**解析能力**（`pipeline.py`：一份文档怎么变成正文、切片、页图、建议）分成两个文件。两侧只共享 `pipeline` 的公开函数，且 `parse_and_chunk` 必须经模块属性取用——测试会替换它，值导入会让那次替换静默失效。

**解析请求（parse request）** —— 一次执行的全部输入，不可变值对象。三类字段：任务身份（`job_id` / `attempt` / `from_step`）、原件来源（`data` / `object_key` / `file_url`；`data` 为空表示流水线自己按后两者取）、产物口径（`resource_type` / `chunk_enabled` / `prompt_text` / `model_key` / `metadata` / `language`）。`failure_code` / `failure_message` 没有默认值：它们要落库并按契约 `#02` 原样回传，属于调用方的词汇，领域层不预设。

**跨步状态（parse state）** —— 步骤之间流转的东西，**只装产物**：正文、页码映射、告警、切片、页图、归档产物、建议，以及 FAQ 分段抽取已完成的那几段（失败重跑只补缺段用）；另有三个不进快照的中间对象（原件字节、预处理结果、解析器对象）。步骤序号与剩余步骤不计入——顺序属于执行器。

**续跑快照（resume snapshot）** —— 步骤台账 `output` 列里可 JSON 化的那部分，是续跑的唯一依据。`source` / `preprocessed` / `document` / `chunked` 不进快照，所以 `preprocess` / `extract` / `artifacts` 必须同轮执行（`_resume_point` 强制把起点回退到 0）；`chunk` 不受此限，它只需要正文。`faq` 是分段抽取，失败那一轮的快照保留已完成段，重跑读回来只补缺段。

**页标记（page marker）** —— 解析中间态正文里独占一行的 `<<<PAGE n>>>`，由服务端按版面块生成，是页码的唯一来源。它不是正文的一部分：切片正文、向量与内容摘要都必须先剥离它。页码不是「算出来的」，而是「标记给出来的」——这条区分是整个页码链路的立命之本。

**依据页（evidence page）** —— 契约 `page_from` / `page_to` 的实际语义：该切片或该条问答的依据所在的那一页，**不是连续区间**。跨页时取起始页（问答取所报页中的最小页），于是 `page_to` 恒等于 `page_from`；无分页文档（txt / md / csv 等）统一记为第 1 页。

**页码退化字段（page_to）** —— 契约里保留但已无独立含义的字段：语义从「区间上限」退化为「恒等于 `page_from`」。保留是为了不破形状，不是因为还有第二种取法；引用页码时应只读 `page_from`。

**FAQ 段（FAQ segment）** —— FAQ 抽取的调度单位，不是业务概念：正文按页标记切成若干段，每段不超过 `PARSE_FAQ_MAX_CHARS`，相邻段重叠 1 页；单页超预算时按行硬切并重复该页标记。段号从 0 起，是「哪几段已完成」「第几段失败」的唯一标识。一册文档的交付单位仍是文档，不是段。

**段级并发（segment concurrency，目标口径）** —— FAQ 抽取同时进行的段数，落地后由 `PARSE_FAQ_CONCURRENCY` 决定（1 即串行，是排障回退路径）；**当前实现是按段串行，该配置项还不存在**。并发不改变产物：切片按段号升序合并、warnings 按段号升序拼接，同一输入两次运行的顺序一致。任一最终失败仍整任务失败，不引入部分成功。

**已完成段号集合（done indexes）** —— FAQ 续跑快照的进度口径：一组已成功段落的段号，而不是「连续完成了几段」。后者只能表达前缀，乱序完成时会把已完成段重做一遍并重复付费。某段做完了但没有问答同样记进集合（空切片），否则续跑会白调一次。分段规则变化后，集合里越界的段号一律丢弃并记日志；旧台账（`chunks` + `done_segments`）按连续前缀兼容读入。

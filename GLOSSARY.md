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

响应模型只声明形状、不写取值；取值由**响应投影**（见下）产出——两处各写一遍就是两份会漂移的形状。

**响应投影（response projection）** —— 把领域结果映射成响应模型实例的纯函数，落在契约层的 `projection.py`（如重复治理的 `modules_api/kb/duplicate/projection.py`）。它直接构造响应模型实例，不经 `to_payload` 字典中转：条件字段只在有值时传入（未传不进 `model_fields_set`），显式给 `null` 的键总是传入。读库、错误码映射与业务数据补齐留在 service。领域层的 `to_payload` 降级为内部快照序列化（结果快照落库 / 读回与管理端），不再作为 `/v1` 响应字段口径的出处。

**条件字段** —— 只在某些场景出现的出参字段。两种序列化口径不是一回事：`response_model_exclude_unset` 让「投影里没给的键」整键消失（用于条件字段），`response_model_exclude_none` 让「值为 null 的键」消失（用于「本场景不适用」）。显式给 `null` 的字段（如 `next_cursor`）只能用前者——契约靠 null 告知分页结束，**缺键与 null 不是一回事**。

**结果结构（result structure）** —— 契约 #15 超时查询里 `result` 的四种形态：生成回执、会话回执、删除回执、清空回执。`operation` 单独定不了类型（#13 清空也记 `mutation`），类型由必填字段区分，再由 `model_validator` 钉住 `operation` ↔ 类型，以及它与 `status` / `result_visible` 的合法组合。

**契约守卫（contract guard）** —— `/v1` 请求进入路由前的两道关：验签流程在 `app/modules_api/base/signature.py`（`verify_request`：五头验签 → nonce 原子登记 → 审计留痕逐步回填，传输中立、不依赖 FastAPI），幂等生命周期在 `app/modules_api/base/idempotency.py`（`IdempotencyGuard`：受理时抽键算摘要并预约 → 成功登记回执 / 失败释放）。`deps.py` 只做 FastAPI 接线：取出请求上的原始字节与正文、把留痕回调接到 `request.state`、把依赖退出时的收尾挂到路由上；测试替身与传输变化只动接线，不改两道关的流程。

**请求结果台账（request ledger）** —— `sbp_ai_system_request_log`：一行一次可回查的生成/写操作，管「超时后查询最终结果」，与幂等台账（管「重试返回首次结果」）分工。状态 `running → succeeded / failed / cancelled / expired`；过期后 #15 返回 `RESULT_EXPIRED` 而不是 404。流式请求同样入账：首帧前失败记 `failed`、客户端断开后仍继续生成到 `succeeded`、超 5 分钟无人取回执则回收；台账只存回执投影不存正文（DR-08），正文由消息表回填。

**流式协议版本（stream protocol version）** —— SSE 帧口径的版本号，当前为 `2`，契约 #16 与管理端流式端点共用。`meta` 声明版本；`stage` 三阶段 `retrieving → retrieved（带候选命中数）→ generating`；`delta.seq` 单调递增并同时作为 SSE `id:`；`citations` 在 `done` 前只发一次，只含正文实际引用的条目；`done` 是 #14 响应字段加 `used_citation_indexes` 与 `protocol_version`。帧构造只在 `chat/sse.py` 一处，两端只是传入不同的 `done` 载荷；断线策略不同（契约续跑、管理端即弃）。

## 应用装配

**步骤表（step table）** —— 应用生命周期的唯一载体：一组有序的 `Step`，每个 `Step` 只由「名字 + 无参协程 + 失败语义」三部分组成。启动与关停各一张，`lifespan` 只负责按表执行，不再持有任何顺序逻辑。

顺序靠**位置**表达，不建依赖图；少数几条真实顺序约束写在 `app/startup.py` 的模块 docstring 里，并由 `tests/core/test_startup.py` 的顺序快照守住。失败语义只有三种取值：`self`（被调函数自己兜底并记日志）、`guard`（执行器兜住，记 error 后继续）、`fatal`（上抛，拒绝启动）。

**会话持久化（checkpointer）** —— 多轮会话状态的落库后端：`AsyncPostgresSaver`，与业务库共用 DSN、连接池独立，关停时先于业务池释放。拿不到持久化条件（开关关闭 / 非 PostgreSQL / Windows `ProactorEventLoop` / 建连建表失败）时降级为进程内 `InMemorySaver`——重启即丢、多副本不共享，所以降级一律打 error，只有「开关关闭」是运维意图才打 info。四张 `checkpoint*` 表的命名例外见 ADR-0006。

## 运行与观测

**日志审计（API 日志）** —— 管理端「系统管理 → 日志审计」里的请求记录视图：一行一个被记录的 HTTP 请求，入出参以 JSONB 落在 `sbp_ai_system_api_log`。流式响应不属于它——流没有可回查的一次性响应体。

**调用明细（access trace）** —— 与日志审计同表同数据的按请求追溯视图，只是入口与筛选不同；不另存一份日志。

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

## 检索与精排

**检索通道（retrieval channel）** —— 召回的独立来源，各自定打分口径、只在融合处汇合：向量通道按余弦距离召回并按最低分下推；关键词通道分词后逐词 OR、跨词 AND，命中范围是切片正文 / 标题与发布单元标题 / 摘要。关键词命中发布单元标题或摘要的权重低于正文命中。

**融合（fusion）** —— 把多路候选按名次合并成一条排序（RRF，k=60，分数归一到头部为 1）。它只用名次不用各路原始分，所以某一路换打分方式不改变融合口径。

**单文档片数上限（per-publication cap）** —— 融合后、精排前同一发布单元最多保留的切片数（默认 3）。它把有限的精排窗口摊到更多文档上，属于召回策略而不是证据语义：既不改变证据判定，也不改变引用序号。

**精排窗口（rerank window）** —— 送进重排序模型的候选条数（默认 10）。候选数不超过最终条数时整段跳过精排，直接用融合序。

**HNSW 查询参数（query-time HNSW settings）** —— 查询期生效的向量索引参数：`hnsw.ef_search` 与 `hnsw.iterative_scan`，作用域是当前事务（`SET LOCAL`），不常驻连接。与建索引期参数（`m` / `ef_construction`）是两个概念：后者决定索引结构与体积，改动只能离线重建。

**切片参数（chunk params）** —— 切片的尺寸 / 重叠 / 最短字符数。缺省一套全局值，可按资源类型覆盖；覆盖只作用于新解析，存量切片不重切。

**token_count** —— 切片随解析落库的 token 估算数（可空）。它只用于观测与预算参考，不参与切片内容哈希、证据判定或引用口径。

## 问答与引用

**引用标记（citation marker）** —— 回答正文里模型按骨架规则输出的 `[n]`，编号指向本轮证据在上下文里的序号。它只是文本标记，不是引用条目：服务端只做越界清洗（无效编号删除、不重编号），不产出代号映射表。

**引用条目（citation entry）** —— 随问答返回的引用列表项，只承载展示所需的最小信息：条目序号、标题、摘要、页码、预览地址。列表只包含终稿正文实际标注过的编号，没被引用的证据不出条目；文档与切片 id 只做内部键，不对外暴露。引用条目不等于证据：证据是检索到的切片全文，引用条目是它的可读摘要。

**一轮问答编排（chat turn）** —— 一次问答从检索到落库的完整推进：快照 → 检索（预算 + 心跳）→ 二判 → 生成或拒答 → 引用投影 → 落库与指标。唯一实现落在 `app/modules/kb/chat/turn.py` 的 `run_turn`，对出口产出传输中立事件（阶段 / 心跳 / 增量 / 答案就绪 / 完成）；`service.py` 的两个出口只是薄 adapter：同步只读 `Completed.outcome.turn`，流式把事件映射为 `sse.py` 的帧并把异常映射成错误帧，`meta` / `done` 载荷与 `done_body` 也只在流式 adapter。IO 步骤以 `TurnSteps` 由门面在调用时绑定，不在这里 import `service.py` 的模块级名字——否则既有测试的 monkeypatch 会静默失效（同解析流水线「执行编排」词条）。

## 共享骨架

**步骤台账（step ledger）** —— 解析任务（`sbp_ai_kb_parse_step`）与语音质检（`sbp_ai_voice_qc_step`）两条手写流水线共用的步骤状态骨架，落在 `app/core/step_ledger.py`：状态口径（`running` / `succeeded` / `failed` / `skipped` 与「已走完」集合 `DONE_STATUSES` 含跳过）、单步生命周期（`step_run` + `StepOutcome`：开始建行 → 成功/跳过/非致命失败回写 → 异常先映射失败码回写 `failed` 再原样抛出，异常路径保留已记明细与续跑快照）、续跑首个未走完位置的通用扫描、看门狗共用的超时判定与原因文案模板（「步骤「X」超过 N 分钟无任何进展，已判定为卡死/超时。」）。**不共享**表与 CRUD、字段集差异、领域续跑守卫与快照恢复、失败码映射与看门狗触发入口——这些由各自 runner 的薄 adapter（`StepLedgerAdapter` 的 `begin` / `finish`）和域内 service 保留。

## 解析流水线

**执行编排（run orchestration）** —— 一次解析任务「按什么顺序跑、每步落什么台账、重跑从哪一步接」。落在 `app/modules/kb/parse_job/runner.py`，与**解析能力**（`pipeline.py`：一份文档怎么变成正文、切片、页图、建议）分成两个文件。两侧只共享 `pipeline` 的公开函数，且 `parse_and_chunk` 必须经模块属性取用——测试会替换它，值导入会让那次替换静默失效。

**解析请求（parse request）** —— 一次执行的全部输入，不可变值对象。三类字段：任务身份（`job_id` / `attempt` / `from_step`）、原件来源（`data` / `object_key` / `file_url`；`data` 为空表示流水线自己按后两者取）、产物口径（`resource_type` / `chunk_enabled` / `prompt_text` / `model_key` / `metadata` / `language`）。`failure_code` / `failure_message` 没有默认值：它们要落库并按契约 `#02` 原样回传，属于调用方的词汇，领域层不预设。

**跨步状态（parse state）** —— 步骤之间流转的东西，**只装产物**：正文、总页数、告警、切片、页图、归档产物、建议，以及 FAQ 分段抽取已完成的那几段（失败重跑只补缺段用）；另有三个不进快照的中间对象（原件字节、预处理结果、解析器对象）。步骤序号与剩余步骤不计入——顺序属于执行器。

**续跑快照（resume snapshot）** —— 步骤台账 `output` 列里可 JSON 化的那部分，是续跑的唯一依据。`source` / `preprocessed` / `document` / `chunked` 不进快照，所以 `preprocess` / `extract` / `artifacts` 必须同轮执行（`_resume_point` 强制把起点回退到 0）；`chunk` 不受此限，它只需要正文。`faq` 是分段抽取，失败那一轮的快照保留已完成段，重跑读回来只补缺段。

**页标记（page marker）** —— 解析中间态正文里独占一行的 `<<<PAGE n>>>`，由解析器给出的规范化页结构直接生成（每页恰好一个，空页也保留标记），是页码的唯一来源。它不是正文的一部分：切片正文、向量与内容摘要都必须先剥离它。页码不是「算出来的」，而是「标记给出来的」——这条区分是整个页码链路的立命之本。

**依据页（evidence page）** —— 契约 `page_from` / `page_to` 的实际语义：该切片或该条问答的依据所在的那一页，**不是连续区间**。跨页时取起始页（问答取所报页中的最小页），于是 `page_to` 恒等于 `page_from`；无分页文档（txt / md / csv 等）统一记为第 1 页。

**页码退化字段（page_to）** —— 契约里保留但已无独立含义的字段：语义从「区间上限」退化为「恒等于 `page_from`」。保留是为了不破形状，不是因为还有第二种取法；引用页码时应只读 `page_from`。

**FAQ 段（FAQ segment）** —— FAQ 抽取的调度单位，不是业务概念：正文按页标记切成若干段，每段不超过 `PARSE_FAQ_MAX_CHARS`，相邻段重叠 1 页；单页超预算时按行硬切并重复该页标记。段号从 0 起，是「哪几段已完成」「第几段失败」的唯一标识。一册文档的交付单位仍是文档，不是段。

**段级并发（segment concurrency）** —— FAQ 抽取同时进行的段数，由 `PARSE_FAQ_CONCURRENCY` 决定（默认 3，1 即串行，是排障回退路径）。并发不改变产物：切片按段号升序合并、warnings 按段号升序拼接，同一输入两次运行的顺序一致。任一最终失败仍整任务失败，不引入部分成功。

**已完成段号集合（done indexes）** —— FAQ 续跑快照的进度口径：一组已成功段落的段号，而不是「连续完成了几段」。后者只能表达前缀，乱序完成时会把已完成段重做一遍并重复付费。某段做完了但没有问答同样记进集合（空切片），否则续跑会白调一次。分段规则变化后，集合里越界的段号一律丢弃并记日志；旧台账（`chunks` + `done_segments`）按连续前缀兼容读入。

**解析器协议与实现** —— 按后缀分发到 `DocumentParser`（`app/core/rag/parsers.py`）；纯文本 / HTML 走内置解析器，PDF / Office / 图片由 MinerU 解析器接管并在启动期注册。解析结果含正文、规范化分页 `pages`（1 起页号 + 每页 Markdown，含空页）、`content_list`、`images`、`middle_json` 与 `meta`；没有分页信息的纯文本解析器 `pages` 为空。

**私有化 MinerU 解析（private MinerU parse）** —— 通过内网部署的 MinerU 4.x V1 API（`/v1/tasks`）解析文档；后端客户端固定使用官方 `mineru` 包（`MinerUApiParser`）并与服务端镜像同版本，构造时读取一次配置快照（`MineruConfig`），按解析器的规范化分页逐页渲染 Markdown。启用时 `MINERU_BASE_URL` 必填，空地址或 `mineru.net` 公网域名在启动期直接失败；主路径默认不访问公网 SaaS，也没有「无 token 即 flash」的降级模式。

**公网 MinerU 兜底（public mineru.net fallback）** —— 私有化 MinerU 出现资源/临时故障（超时、服务不可达、解析失败，如渲染子进程被 OOM 杀掉）时，在 `MINERU_FALLBACK_ENABLE=true` 显式开启且配置 `MINERU_FALLBACK_API_TOKEN` 的前提下，由 `mineru_online.py` 用 `httpx` 直连 `https://mineru.net/api/v4` 兜底一次。默认关闭；token 只随 `mineru.net` API 请求发送，不发给预签名上传/下载地址；鉴权、档位、输入与结果转换错误不兜底；`meta.provider` 记录 `private` / `mineru.net`。生产开启前须完成数据外发合规审批。

**解析档位（MinerU tier）** —— `flash / basic / standard / advanced` 四档，由环境级 `MINERU_TIER` 固定传给服务端（不随请求变化）。`meta.mode` 记录服务端实际执行的档位（`extensions.mineru.tier`；Office/HTML 等原生文档固定为 flash），`meta.model` 记录 `mineru-<producer.version>`；官方 SDK 不暴露任务 ID，`meta.task_id` 为空串。

**页图（page image）** —— 解析产物里按页渲染的 PNG 预览，落对象存储、库内只存引用；用于页面目录与切片页码联动。它与「PDF 原页预览」是两种不同的预览：页图是渲染快照，原页预览读的是归一化 PDF，能看完整版面且不受页数上限影响。

**建议元数据（suggested metadata）** —— 解析产物里的标题 / 摘要 / 标签 / 文档类型建议，由模型基于正文给出。它只是建议，发布时是否采用由业务决定。

## 语音质检

术语对应契约字段与问题清单指针详见 `00-document/11-服务大脑-语音质检相关资料/`；此处只钉叫法与边界。

**Interaction** —— 一次客户服务的**主单**（服务请求本体），语音质检的任务粒度。一个 Interaction 关联 0 到多条**子单**（`tickets[]`，`ticket_type ∈ {Incident, Request, …}`）与至多一条**通话**（`recording`）。质检报告以 Interaction 为主键回挂，不以子单或通话为主键——「一通电话」不等于「一个质检对象」。

**无子单质检 / 无子单质检构造（ticket-less QC）** —— v2 起 `tickets[]` 允许为空数组（`minItems: 1 → 0`）时的情形：只有关闭的 Interaction 与通话，没有任何工单可依据。它与「有子单」是选版与报告装配的两条分支而非缺省兜底——选版基准从 `tickets[].close_time` 换成 `interaction.close_time`（Q-06），GSI 侧的 `assignment_context[]` 仍有一条、其 `ticket_id` 等于 `interaction_id`、`matched_by=interaction_close_time`。报告侧的工单字段口径**已由 GSI 二轮裁决（Q-27）**：`work_order` 必填、按 `interaction` 构造、`external_ticket_id=interaction_id`；`work_order_detail` **只输出 `interaction`**（省略 `primary_ticket`）；`summary` 省略 `work_order_ticket` 键；无需改 `Report.required`。无子单回调样例**已由 GSI 随 v3 补齐（Q-29 三轮）**：`质检结果完整回调示例_无子单.json` 从 43 行扩到 157 行、`Report` 必填字段齐全；无子单及规则全不适用场景均须**逐条返回冻结规则结果，不得用空数组或省略规则来表达不适用**。

**规则发布标识（rule_release_id）** —— 一次任务实际生效的规则版本组合，报告原样回传、GSI 用来反查规则配置。字面构成已裁决（Q-01）：`"categories:"` 前缀 + 各启用分类的 `release_id`，多分类按选版时启用分类的顺序以 **`-`** 连接，示例 `categories:12-21`。它与 04 目录里的**分类发布 ID**（`CatalogRelease.release_id`，纯数字）不是一个东西：后者是目录侧的单分类主键，前者是任务侧跨分类的组合键。

**冻结（frozen rule snapshot）** —— 任务执行时把 04 目录选版结果**快照**成一份不可变的 `RuleSnapshot`（`schema_version=4.0` / `scoring_model=category_rule` / `time_basis=ticket_close_time` / `categories[]` / `rules[]` / `rule_version_map`），此后 ASR、规则判定、计分、回调全部读这份快照，即使 GSI 侧规则被再次发布也不追改。冻结是**任务级**的：一个 `job_id` 一份，跨任务不共享。契约里 `RuleSnapshot` 有 schema 定义但 5 个接口都不直接返回，属于 AI 侧内部落库口径。

**选版（release selection）** —— 依据 `TaskInput.bus_team_id` 与关单时间，在 04 目录的 `CatalogTeam.categories[].releases[]` 里定位**当时生效**的那条 `CatalogRelease`。判据是「`effective_at ≤ close_time` 且 `release_id` 数值最大」。关单时间的取法已裁决（Q-06）：**有子单时逐子单各按自己的 `tickets[].close_time` 选版**，`is_primary` 只用于主展示、不参与选版；**无子单时（v2 起 `tickets` 允许为空）按 `interaction.bus_team_id` + `interaction.close_time` 选版**。选版与冻结是两步：先选出版本、再冻结成快照。`assignment_context[].release_id` 是 GSI 侧的预选结果，预选与 AI 侧目录重算不一致时**以 GSI 预选为准**（Q-06）。多子单的处理人（`assigned_id`）、业务团队或 `release_id` 不一致时，GSI 侧推送前拦截，**且 AI 侧也需拒收**（Q-30 二轮裁决，否决我方原「只告警不拒收」口径），固定 `reason=TICKET_DATA_INCONSISTENT`；落点与错误码见 Q-30 / `04` 交付稿。

**试跑（06 rule test）** —— GSI 侧配置规则时的**同步**验证通道：单条规则 + 单通样本，同步返回一条 `RuleTestResult`，不走 03 回调、不落正式台账、不占用 `job_id`、不产生 `Report`。与**正式质检**（01 批量异步）是两条完全独立的链路：数据结构不同（`RuleTestResult` vs `Report`）、生命周期不同（同步 vs 回调）、幂等口径不同（无 `job_id`）。`01.options.test_only=true` 已裁决（Q-02）**不属于**试跑：它仍走完整规则集、照常出报告并经 03 回调，只是用于历史回测，与 06 是两条不同链路。

**座席 / 处理人** —— 报告里被评估对象在不同上下文里的三种字段：`tickets[].assigned_id`（**用户 ID**，稳定主键）、`tickets[].assigned_to`（**用户名**，登录名或工号）、`agent_name`（**显示名**，UI 呈现，出现在 `summary` / `work_order` / `call_record` / `recording` 四处）。三者语义分层不重叠：ID 用来关联、用户名用来对齐账号体系、显示名用来看。**不推测、不互相填充**——某处缺失就返回 `null`，不得从另外两处反查补齐；三处优先级与是否允许回填见 Q-26。

**数据使用范围（dataScope）** —— `kind="ai"` 规则里声明本条规则**允许使用哪些数据类别**（如「工单全部字段」「通话转录」）的清单。它是 AI 侧执行 `prompt` 时的**边界约束**，不是提示词的一部分：`dataScope` 之外的数据不得进入 LLM 上下文，也不得作为证据。契约层明确「当前契约不授予全库知识检索权限」，因此 06 试跑的 `evidence[].source_type` 只允许 `audio` / `ticket_field`，`knowledge` 不产出（Q-11，GSI 已原则同意）。

**回测数据（backtest / `test_only=true`）** —— 01 提交时 `options.test_only=true` 的任务：走完整规则集、照常出 `Report` 并经 03 回调，仅用于本地 / 联调的历史重跑（Q-02）。与 06「试跑」是两条链路。GSI 二轮已裁决（Q-31）：回测结果**不计入对外业务统计与绩效**——对外取数需按 `test_only` 过滤，它仍是完整报告、只是不进统计口径。

**无有效评分（no valid score）** —— 整单所选规则全部为 `not_applicable`（对本通均不适用）时的报告形态：`score = Σ awarded_score ÷ Σ max_score` 的分母为空，此时**不给出分数**、标「无有效评分」且不计绩效（Q-34）。它与 `missing`（按 0 分计入分母）不同——`not_applicable` 是把规则从分母**剔除**而非按满分或 0 分处理（此处否决了我方原「按满分记」推荐口径）。整分类全不适用时该分类**剔除分类权重**。空分数的契约表达**已由 v3 定形（Q-34 三轮）**：`scoring.status=not_scored`，`total_score` / `ai_score` / `summary.total_score` 三处均为 `null`，`final_grade` 记「无有效评分」，且不发布绩效结果；样例见 v3 `质检结果完整回调示例_全部不适用.json`。

**规则级状态（rule status）与 `scoring_policy`** —— v3 起报告 `rule_results[].status` 正式启用（**推翻二轮「本轮不启用状态字段」的口径**），枚举三值 `scored` / `missing` / `not_applicable`：`scored` 带数值、`missing` 计 0 分入分母、`not_applicable` 剔除分母且其 `raw_score`/`awarded_score`/`deduction`/`passed` 显式 `null`、由 `reason` 说明不适用（技术失败不得包装成成功规则，故报告侧无 `failed`）。06 试跑的 `RuleTestResult.status` 仍是四值（多一个 `failed`），与报告侧不对称（Q-38）。整单启用该剔除口径由 01 入参 `scoring_policy=exclude_not_applicable_v1` 冻结（v3 新增；缺省沿用 v2 旧口径、不得自行补值，Q-39）。`category_results[].status` / `scoring.status` 见上条「无有效评分」。

**规则评分与报告装配（rule scoring）** —— 把逐规则三态判定汇成一次评定全部产物（分项结果、总分 / 等级、`summary` 与 `Report`）的**纯计算** module，落在 `app/modules/voice/qc_job/rule_scoring.py`，无 IO、同一输入可重算。唯一入口 `assemble(job, rule_results, *, catalog, rule_snapshot, release_id)` 返回 `Assessment`；`exclude_not_applicable_v1` 与旧口径的分母 / 权重差异、等级阈值（90 / 70）、无有效评分（Q-34）与无子单（Q-27）的展示口径只在这里写一份，`runner.py` 只负责调用并把产物落库（首轮与续跑共用同一条路径）。`round_score` / `primary_ticket` / `is_not_scored` / `NOT_SCORED_GRADE` 同时被 `rule_judge` 与 `qc_report` 复用：两位小数四舍五入、主子单选取、「无有效评分」判定不再各写一份。

**时间口径（Beijing wall-clock）** —— 语音质检契约里「北京时间本地字符串」字段的解释与序列化规则（C-07 二轮裁决）：严格要求双方服务器时钟同步；不带时区后缀的本地时间串一律按 **UTC+08:00 墙钟**解释；**出站不额外拼接 `+08:00`**（禁止 `astimezone().isoformat()` 一类自动带偏移），以保持与入参字面一致。**仅适用语音质检**；AI 预测系统的预测时间口径相反（DC-04 裁决为明确例外），见下文「旅程预测」分区的「预测时间口径」。

**单通报告（qc_report）** —— 管理台四层报告体系的「单通」层：以 Interaction 为主键的一份质检结果**展示形状**（`sbp_ai_voice_qc_report`）。它与判定结果 `qc_result`（契约形状）的字段冗余是刻意的——展示形状跟管理台口径走（无子单按 Interaction 构造工单摘要；无有效评分的分数为 null 且不计绩效），契约形状跟 v3 回调走，两者演进解耦、不合并。

**管理发现（finding）** —— 跨通话的管理层结论（违规聚类、质量趋势、辅导缺口等），不是单通判定：带作用范围 `scope`、严重度、建议动作、处理状态与证据引用（指向单通报告 / 任务 / 判定结果 / 规则判定行）。它是**发现**而不是**看板**——没有聚合统计实体，只有逐条记录与状态跟踪。

**复核申诉（review）** —— 针对单条规则判定或整单结果发起的申诉 / 修正记录：创建时由服务端从判定结果快照 `original_value`，原始 AI 判断永不被覆盖，同一对象的多次复核各自成行；决定态 `pending → approved / rejected`，**最终决定人须与发起人不同**，进入终态后整条只读。

## 旅程预测（AI 预测系统）

术语对应契约字段与问题清单指针详见 `00-document/21-服务大脑-AI 预测系统相关资料/`；此处只钉叫法与边界。本子域与知识库、语音质检并列：管员工旅程推进的阶段判定与任务推荐，不管文档证据、不管通话评分。

**旅程（journey）/ 旅程模板（journey template）** —— 一类员工办理路径的定义（如「新员工 IT 准备」），由阶段与任务节点组成，按部门与岗位范围匹配员工。模板是定义，不是员工的办理记录；`template_id` 指向它。

**旅程实例（journey instance）** —— 某员工在某入职周期内被分配的一条旅程的办理记录，按「员工、入职周期、模板」唯一创建或复用；刷新、重试、多标签页都复用同一实例。`journey_instance_id` 指向它。不同旅程可并行；正式返聘开新入职周期，历史周期保留。

**入职周期（cycle）** —— 员工一段在职历程的边界（入职到离职，返聘另起一段），旅程实例与事实快照都绑定到它。`cycle_ref` 指向它。

**阶段（stage）** —— 旅程内按配置顺序排列的办理段落（入职首日、第一周……），带 `order`。当前阶段按 `order` 升序选「最早尚未完成的计分阶段」，同序按数组顺序；每旅程 `current_stage_ids` 至多一个元素（D-10）。以 04 任务实例为准，有必需项只计必需项、否则计全部适用项；计分项非空且全完成时 `completed=true` 且阶段数组为空；空旅程为 `false` 和 `[]`。跨阶段提前开放的任务保留其真实阶段归属，不提前挪阶段。

**任务卡（card）** —— AI 向员工推荐的一个可办理任务：节点与实例引用、所属阶段、标题、指引、推荐原因、建议操作。`description` 承载节点 `instructions` 指引，附件由 GSI 管权限、AI 不下载/回传（D-12）。卡片按推荐顺序返回 0 至多张；**卡片不授予办理权限**，办理校验始终在 GSI。`cards[].type` 枚举 `TASK`；`actions[].code` 枚举 `COMPLETE_TASK` / `CONFIRM_RECEIPT`（无权限时返回 `[]`）。请求类型（入参 `type`：1 首页/提问/点卡、2 快捷链接）与卡片类型是两个不同的 type，不混用；`type=2` 本轮固定返回 HTTP 503 `SHORTCUT_UNAVAILABLE`、禁止自动重试，`shortcut_id` 对 AI 是不透明字符串（D-08）。

**任务定义与任务引用（node_id / task_ref）** —— `node_id` 指向配置里的任务节点定义（模板侧，全员相同）；`task_ref` 指向员工自己的任务办理记录（实例侧，因人而异）。推荐用 task_ref，关联定义用 node_id，两者不互相替代。

**配置版本（config_version）** —— GSI 按员工当前入职周期已分配旅程模板集合生成的**静态配置快照**标识（含仍在办理的停用模板、阶段、启用节点及其启用规则，规则目标仅保留范围内节点）；值为快照序列化字节的 SHA-256，同版本内容不可变、可跨员工复用，AI 按「环境 + 版本」缓存且直接使用返回值（勿对 JSONB 回读重新散列，D-02）。它与规则自身的 `version` 不是一个东西：后者是单条规则的版本字段。

**事实快照引用（facts_ref）** —— GSI 为一次请求签发的不可猜测引用，绑定员工入职周期、配置版本与有效期（**15 分钟**，D-13）；AI 经它读取同一时点的任务完成事实、设备与员工属性，**禁止跨请求缓存**（D-02）。收到 04 业务码 410 后 AI 向 01/02 返 HTTP 410；GSI 重取事实并换 `request_id`，最多立即重发一次、02 保留 `event.id`（D-13）。

**规则折叠（rule folding）** —— 判定引擎对 `rules[].groups[].conditions[]` 的两层左折叠（D-03）：`conditions[i].join` 连接组内累计值与第 i 条，`groups[i].join` 连接外层累计值与第 i 组；两层首项 `join` 忽略（建议 AND），先组内再组间、均从左到右、无 AND 优先级；组与条件不能为空。同节点同动作的启用规则按 OR、强制父节点全部完成；每次固定一台设备算整条规则再对设备取 OR，无设备按空设备算一次，缺值条件即使 `ne`/`out` 也为假。未知动作/字段/运算符记告警并停止该节点推荐、禁止默认放行（D-09）。

**预测时间口径（prediction time）** —— AI 预测系统的业务时间口径（DC-04 裁决，与语音质检「时间口径」相反）：`event.occurred_at` / `data.as_of` 等时间字段使用 ISO 8601、**发出时带 `+08:00`**；纯日期为 `YYYY-MM-DD`，按 `Asia/Shanghai` 计算自然日。签名时间戳仍为 Unix 毫秒 UTC，与业务时间分工不变。

**Chat 场景（chat scene）** —— 契约入参 `scene`：HOME（打开首页）或 CHAT（提问与卡片追问）。**与「模型与提示词」分区的「场景（scene）」不是同一概念**：后者是本服务内部的提示词装配调用点（kb-answer 等），前者是 DEC 契约的请求场景字段，两者不互换叫法。

**事件身份（event identity）** —— 接口 02 中标识「同一次事件」的业务身份：事件编号 `event.id` 加事件类型、主体 `subject_ref`、发生时间 `occurred_at`，再与员工入职周期 `cycle_ref` 合起来判定是否同一事件；`subject_ref` 缺失与空串同义（无主体）。同一事件编号下类型 / 主体 / 发生时间 / 周期任一不一致即事件冲突，配置版本不一致另判版本冲突（D-11 / D-17）。

**幂等回放（replay）** —— 同键重发的请求不再执行一次决定，而是回显首次成功结果：接口 01 按 `request_id` 加请求正文摘要判同键同体，接口 02 按 `event.id` 与事件身份判重；回放保留首次的旅程、卡片与话术，仅把请求引用（`request_id`、`config_version`、`facts_ref`）换成当次请求的值；失败（含事实过期、瞬时失败）不缓存为成功。

**回查（callback query）** —— AI 以 `ai-service` 身份向 GSI 发起的签名 GET 查询（配置回查 / 事实回查），与 GSI 以 `gsi-service` 身份发起的正向调用方向相反；同一环境两方向共用知识平台现有签名密钥（DC-01 裁决，与座席辅助 CTI 子域同口径），不另分两套密钥，签名身份填调用方自己。

## 座席辅助 CTI 智能匹配

术语对应契约字段与问题清单指针详见 `00-document/31-服务大脑-座席辅助CTI智能匹配/`；此处只钉叫法与边界。本子域与知识库、语音质检、旅程预测并列：管「座席一句问题描述 → 开单分类候选」，不管文档证据、不管通话评分、不管员工旅程。

**CTI 目录（CTI catalog）** —— GSI 维护的**开单分类全集**，条目以 `info_id` 为唯一键，带 `app_name` / `description` / `cti` / `category` / `sub_category` / `configuration_item` 六个字段（除编号与 `cti` 外均允许空字符串，**空字符串 = 未维护**；GSI 过滤 `info_id` 或 `cti` 为空的记录，T-02）。匹配字段口径（T-02 / T-05）：`description` 与 `app_name` 优先，其余四个字段辅助，前两项均空时仅用 `cti`；`cti` 是独立分类名称或路径，按原值使用，分类字段分别参与匹配。AI 通过接口 02 **全量拉取并自维护副本**（单次拉取超时 10 秒、后台最多重试 2 次；校验 `total`、字段类型与编号唯一性）——这是本子域独有的状态面，前三个子域都是 GSI 推数据或 AI 按引用回查。

**开单信息编号（info_id）** —— 目录条目与工单开单信息的关联键，字符串且**保留前导零**，全程按字符串处理（T-11）。AI 侧只当不透明键：不解析含义、不做数值转换、不按编号数值排序（同分并列时按 `info_id` **字符串**升序，T-06）。

**匹配度（percent）** —— 接口 01 返回的 0 至 100 整数，是 AI 自定算法下的**相对匹配度**（不是概率、不是置信度）。**初始阈值 60**，AI 过滤低分项，按分数降序返回最多三条、编号不重复，同分按 `info_id` 字符串升序（T-06）；GSI 按返回顺序展示。它只用于 GSI 展示与排序，不参与任何办理判断。

**目录副本陈旧（stale catalog）** —— 缓存窗口内 GSI 已移除的编号仍可能被 AI 推荐。口径已定（T-01，2026-12-17）：AI 每 **5 分钟**全量刷新、成功后整批替换；拉取失败告警并沿用旧副本，但**旧副本自上次成功获取起最多使用 30 分钟，超期按不可用处理**（接口 01 返回 503 `CATALOG_UNAVAILABLE`）；**有效空目录覆盖旧副本**，匹配返回 200 与空 `matches`（T-04）。GSI 校验返回的推荐编号，失效时拒绝整组并提示重新匹配。

**幂等回放窗口（replay window）** —— 同一 `request_id` 与同一原始正文自首次成功响应起 5 分钟内复用首次成功结果；超过 5 分钟按当前目录副本重新计算并更新回执；同编号不同正文在记录尚未被清理时无论是否过期均返回 400 `INVALID_REQUEST`（T-03 / T-17）。

**台账保留期限（retention period）** —— 请求编号、正文摘要与回执在幂等台账中的保存时长，我方定为 90 天（2026-12-21 定稿，对外待告知 GSI）。它与 5 分钟回放窗口是两个量：回放窗口决定是否复用旧结果，保留期限决定台账记录何时清理；记录被清理后的同编号按新请求处理。

**CTI 匹配不是检索，也不是精排** —— 与「检索与精排」分区的「精排」不是同一件事：本模块**没有证据、没有引用、不生成自然语言**，输出只有编号与分数；向量只用于在目录条目间做相似度打分。本轮只做向量相似度、**不引入 LLM 精排、不接外部 LLM**（T-16）；若后续引入 LLM 精排，需按「模型与提示词」分区的场景登记新增场景键（建议 `cti-match`，非图场景），不得借用 `kb-answer`。

## 前端视图

**组合式函数（composable）／瘦视图** —— 大页面的状态与交互编排从 SFC 拆到同目录的组合式函数，视图只留模板、样式与解构绑定（`views/dashboard/useHomeStats.js` 先例，`views/module_kb/parseJob/useParseJob.js` 为 parseJob 页的落地）：单入口 `useXxx()` 平铺返回模板所需的全部绑定，必须在 `<script setup>` 顶层同步调用（`useTable` 的 `onMounted` 与 setup 阶段立即求值的 `watch` 都依赖声明顺序），模板绑定名与样式一字不改。入参出参都是普通值的标签映射、查询参数裁剪、分组 reducer 落在同目录 `<page>Model.js`（如 `parseJobModel.js`），不依赖 Vue、`@/` 别名与 `import.meta.env`，可直接用 Node 内置测试（`node --test`）覆盖。

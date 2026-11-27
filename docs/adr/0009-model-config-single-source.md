# 模型配置以配置表为唯一真理源，删除环境变量回落

`sbp_ai_system_model_config` 与 `backend/env/.env.<env>` 同时承载模型配置时，「留空沿用环境变量」这条语义让每个字段都有两个真源：种子行里 `base_url` / `api_key` / `model_provider` 留空是刻意的（不把某个环境的内网地址与密钥带进仓库），但运行结果却取决于那个环境恰好填了什么 env。三类故障因此反复出现：

1. 换网关要同时改表与环境变量，漏一处就是「页面改了没生效」；
2. `EMBEDDING_PROTOCOL` 只存在于 env，`model_provider` 列对嵌入协议形同虚设——表里看不到「用哪种协议说话」；
3. dev / uat / prod 的 env 各自漂移，同一份种子在不同环境行为不同，而配置表里看不出来。

本项目的部署形态是「AI 侧自建自维护这张表」（见 ADR-0001 的归属划分），运维已经通过「模型配置」页看这份数据；env 里再留一份模型配置，等于给同一个事实留两个互不校验的副本。

**Status**: accepted

## Decision

**模型配置只有一处真源：`sbp_ai_system_model_config`。环境变量不再承载任何模型连接或调优参数。**

- **删除的 env 字段**：`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL_*` / `LLM_PROVIDER` 一类、`EMBEDDING_*`、`RERANK_*` 全部移除。env 只保留「行为参数」——TTL（`LLM_CONFIG_CACHE_TTL`）、用途预算（`KB_LLM_TIMEOUT`、`KB_ANSWER_TEMPERATURE` 等）、检索阈值（`KB_RERANK_*`、`SEARCH_RERANK_*`）、`VECTOR_DIM`。这些决定「怎么用」，不决定「连哪里、用哪个模型」。
- **对话模型按场景键取**：场景行 `sbp_ai_system_agent_config.model_config_key` 是唯一入口，`load_profile(purpose, key=...)` 只认配置表里的启用对话行；键为空或未命中即 `LookupError`，装配层归为「场景不可用」（503）。**没有「默认行兜底」**——场景行没填键就该在装配期暴露，而不是悄悄用默认模型答完。
- **嵌入 / 重排序按各自默认行取**：客户端工厂同步读进程内快照，取该类型 `is_default` 的行；缺默认行、或该行 `base_url` 为空，直接 503，文案指出缺什么。装配报告同时记两类信息：`failures`（行不可构造的原因）与 `missing_defaults`（没有默认行的类型），启动日志一行可见。
- **协议与分数口径进表**：嵌入协议由 `model_provider` 列显式表达（`ollama` / 其它一律 OpenAI 兼容），不再从 env 推断；重排序的 `score_is_logit` 进 `default_config_json` 白名单（缺省 `true` = llama.cpp logit 口径）。
- **种子与存量库**：种子 json 写 docker 编排里的服务名（`http://service-brain-ollama:11434`、`http://service-brain-rerank:8001`），对话行的 `api_key` 是 `sk-REPLACE-ME` 占位符，不带任何真实密钥。存量库的种子是「表非空即整表跳过」，必须执行 `backend/sql/patch_model_config_no_env.sql` 补齐协议 / 地址 / 分数口径（幂等，只补空值），并重启进程（嵌入 / 重排序客户端是进程级单例）。

## Considered Options

- **保留 env 回落，只在文档里标注「即将废弃」**：否决。双真源的成本不随「标记废弃」降低——只要回落还在，就必须同时理解表和 env 才能回答「当前连的是哪里」；而判死也只能判表行，判不了 env 那一半。
- **保留 env，但把种子行填满、让回落永不触发**：否决。回落路径仍然存在，下一个改配置的人照样会踩；且各环境地址不同，填满种子等于把某个环境的地址写死给所有人。
- **`load_profile` 在键为空时回落该类型 `is_default` 行**：否决。这会把「场景行漏填键」从启动期可读失败变成线上随机模型；问答用哪个模型必须由场景行显式决定（ADR-0008）。
- **嵌入 / 重排序缺行时降级（检索只走关键词通道、精排降级召回序）**：否决。降级会让「向量库有数据但语义检索悄悄失效」变成常态；缺配置就该在调用点明确 503（精排层对**运行期**失败仍有降级，见 `core/chat/rerank.py`，那是上游抖动，不是配置缺失）。

## Consequences

- 升级顺序有要求：存量环境先执行 `patch_model_config_no_env.sql`（或在页面逐行补齐），再上代码；否则嵌入可能按 OpenAI 协议打 Ollama（404）、或两类服务直接 503。部署文档（README 的「模型服务」节）同步改写。
- 运维只在一处维护模型；页面改完即生效（写路径会清快照并重建连接类客户端），手工改库则需重启。
- 缺行的故障形态提前：从运行期 401 / 404 / 连接错误，变成装配期失败清单 + 取用点 503，文案直接指向「哪一行、缺什么」。
- 测试不能再靠环境变量走捷径：用例改为构造 `ModelProfile` 或注入行快照，断言也更贴近真实配置路径。
- 代价是「换模型必须能进库」：没有数据库的环境（纯单测、脚本）需要自行构造档案，不能靠 env 起一个可用客户端。

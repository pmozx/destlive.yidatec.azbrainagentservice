# checkpoint 四表不带 `sbp_ai_` 前缀，落在 `public`

会话持久化用 LangGraph 官方的 `AsyncPostgresSaver`。它的 `setup()` 会建四张表：`checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations`。这四张表的**名字硬编码在第三方库的迁移脚本里**，配不出前缀，也没有 schema 参数；DDL 本身不带 schema 限定。

本仓库的既有规范是「AI 表一律 `sbp_ai_` 前缀、落 `public`」（ADR-0001）。这次是一次**明确的命名例外**：接受 `checkpoint*` 原样落在 `public`，不进 `sbp_` / `sbp_ai_` 命名空间。

**Status**: accepted

## Considered Options

- **给四张表加前缀**：否决。改名意味着自己维护一份与上游迁移脚本平行的 DDL 与 SQL（读写两个方向都要），上游每次加列或加表都要重新对一遍。为了命名一致性承担一个永久的分叉，收益远小于成本。
- **建独立 schema，用连接池的 `search_path` 导流**：否决。技术上可行（DDL 无限定，会话级 `search_path` 能让它落到别处），但 `search_path` 是连接级全局设置，同一池里的每条语句都会受影响；而 psycopg 池只服务 checkpointer 这一件事，为它引入一个「影响所有语句解析顺序」的隐式设置，排查成本大于收益。
- **自己实现一个文件式 / Redis 版 saver**：否决。会话持久化不是本项目的差异化能力；官方实现已经把「多副本、并发写、迁移」这些问题解决过一遍。
- **只支持内存版，不落库**：否决。多副本部署下请求被负载均衡到另一副本就「失忆」，而这正是本次要解决的问题（Windows 开发机上「没有 checkpoint 表」只是它的投影，不是根因）。

## Consequences

- **边界**：这四张表只由 `AsyncPostgresSaver.setup()` 建、只由它读写。业务代码不得直接查询或写入它们，也不得把它们当作接口真源——接口侧的真源始终是业务消息表（数据归属口径见 ADR-0001）。
- 表数量口径要写清：`sbp_ai_` 前缀的 AI 表按各域 `bootstrap.py` 的实际声明计数（本次新增 `sbp_ai_system_prompt_template` 一张），`checkpoint*` 四张**不计入**该口径，单独说明。智能体相关表落地时再计入。
- 引入第二个 PostgreSQL 驱动（psycopg / psycopg-pool），只服务 checkpointer，与业务的 asyncpg 连接池完全分离：DSN 同源但连接池不共用，关停顺序上先收会话侧再释放业务池。
- 依赖回归：ADR-0005 曾因「零消费者」删掉 psycopg，现在它有了真实消费者，依赖恢复。当时遗留的 Selector 循环问题也随之从「过期理由」变成「真实约束」，由 `app/core/loops.py` 的显式事件循环工厂闭环。
- 命名一致性靠「边界说明 + 本 ADR」维持，而不是靠前缀。审查新表时，看到 `checkpoint*` 应当立刻想到这份例外，而不是当成漏加前缀。

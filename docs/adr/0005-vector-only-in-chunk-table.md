# 向量只落在业务分片表，不保通用向量层

`app/core/rag/vector_store.py` 是一套自持表名与索引名的通用向量层（`sbp_ai_kb_vector_collection` / `sbp_ai_kb_vector_embedding`）：635 行里建表、幂等 upsert、余弦检索、分页浏览一应俱全，还各自配了 HNSW 与 GIN 索引。但它从未接入任何链路——`ensure_vector_store` / `upsert_documents` / `search_documents` / `delete_documents` / `count_documents` / `page_documents` / `close_vector_store` / `vector_store_ready` 全部零调用方，`close_vector_store` 甚至没进关停步骤表。唯一有真实消费方的只有 `validate_embedding`（8 行，被 `kb/publication/entry_service.py` 调用做维度校验）。

与此同时，kb 域早有一条完整且唯一的向量路径：写入是 `sbp_ai_kb_chunk.embedding`（`vector(VECTOR_DIM)` + HNSW），检索由 `modules/kb/retrieval` 的原生 SQL 直接读同一列。`pipeline.py` 与 `rag/__init__.py` 里那些「引用」只是 docstring，其中 `pipeline.py` 提到的 `upsert_chunks` 在仓库里零定义。也就是说，两条向量路径只活了一条，另一条是文档里写着「待收敛」、代码里早已停摆的备用层。

本 ADR 钉住一件事：向量层不再有第二套，`core/rag` 只保留从分片到落库的编排与维度校验。

**Status**: accepted

## Considered Options

- **留着当备用向量层**：否决。它写的是一份与 `sbp_ai_kb_chunk` 平行的数据副本，`cmetadata` 里的业务字段没有同步机制，一旦真接入就是「同一份分片两处存」——这正是它自己 docstring 第 25 行警告的场景。无人调用的代码不是资产，是延期发现的负债。
- **保留检索能力，把 kb 检索切过来**：否决。`modules/kb/retrieval` 的关键词与向量两条通道共用一套「授权 + 生效指针 + 状态」下推过滤，切到通用层就得把那套过滤在 `cmetadata` 上重写一遍（而且 `jsonb` 过滤写法与业务列过滤不是同一套口径），收益为零。
- **`validate_embedding` 留在原地，只删其余 570 行**：否决。函数留在 `vector_store.py` 里，模块名就还在描述一个不存在的层，读者仍需读完整份删除后的残骸才能确认「这里没有别的能力」。
- **`validate_embedding` 内联进唯一调用方 `entry_service.py`**：否决。它是「落库前拒绝维度错位」的强校验，下沉到业务层意味着其他域接入向量时要各写一遍；且它与 `embed_chunks` 同属「向量化产物」这一层。
- **`validate_embedding` 挪进 `core/clients/embedding.py`**：否决。客户端层的 `_warn_dimension` 是「只告警不阻断」（换模型的中间态不该让整条链路瘫掉），强校验是另一档语义，放一起会把两档混成一档。
- **`validate_embedding` 挪进 `core/rag/pipeline.py`（已采用）**：编排层同时掌握「向量化」与「写库前校验」，`build_embedding_rows` 已经在做向量的 float 归一，两者同源。

## Consequences

- `core/rag/vector_store.py` 与其 20 条单测删除；`validate_embedding` 迁到 `core/rag/pipeline.py`，由 `app.core.rag` 门面导出，测试迁到 `tests/core/test_pipeline.py`。
- **连带删除「只因它而存在」的配置**：`VECTOR_ENABLE`、`VECTOR_AUTO_CREATE`、`Settings.psycopg_url`（docstring 写着「LangGraph PostgresSaver 专用」，而 `PostgresSaver` 全仓零引用）与 `psycopg[binary]` 依赖。业务表走 `postgresql+asyncpg`，`psycopg` 的唯一消费者就是被删的连接池。
- `VECTOR_DIM` 保留：`sbp_ai_kb_chunk.embedding` 的列宽、`clients.embedding` 的维度告警、多处测试都以它为准。四个 `env/.env.<env>` 里的 `VECTOR_ENABLE` / `VECTOR_AUTO_CREATE` 一并删掉——`Settings` 是 `extra="forbid"`，留着会让启动直接失败。
- pgvector 扩展的创建与这两个开关从来无关：`app/core/table_bootstrap.py` 的 `ensure_pgvector_extension()` 无条件幂等执行，失败只告警不阻断。原先「按 `VECTOR_AUTO_CREATE` 补建」的文档描述是错的，已一并改正。
- **库中可能的孤儿表不写 DDL**：这两张表由懒建产生、没有迁移脚本，仓库无从判断哪个环境真的建过。代码不再访问它们；确有残留时手工 `DROP TABLE` 即可，不引入一个「可能删错表」的脚本。
- AI 表数由 24 降为 22（`README.md` 与 `devops/README.md` 同步）。
- `loops.py` 的 Selector 循环**不在本次范围**：它的理由是 psycopg 的**异步**模式，而 `vector_store` 用的是**同步** psycopg（在 `to_thread` 里跑），从来不是它的消费者。那条理由在 LangGraph `PostgresSaver` 删除时就已过期，是独立的一笔。

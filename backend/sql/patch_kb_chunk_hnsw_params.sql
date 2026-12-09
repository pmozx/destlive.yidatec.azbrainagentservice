-- HNSW 索引参数调档：存量库补丁（离线窗口执行，可回滚）
--
-- 背景：检索过滤很重（租户 + 授权集合 + 状态 + 生效指针），m=16 / ef_construction=64 在
-- 过滤选择性高时召回偏低。本补丁把索引重建为 m=24 / ef_construction=200：m 决定每个节点的
-- 邻居数（索引体积约与 m 成正比），ef_construction 决定建图时的候选广度（只影响构建质量与
-- 耗时，不影响查询）。查询期另有 `hnsw.ef_search` / `hnsw.iterative_scan` 由应用层
-- `SET LOCAL` 下发（见 KbSearchCRUD._apply_hnsw_settings），不在本脚本里设置。
--
-- 执行窗口：重建期索引不可用，检索会自动退化为顺序扫描（结果不变、只是变慢），
-- 因此放在低峰期人工执行，不做自动迁移（本仓库没有迁移框架，表存在时模型声明不生效）。
--
-- 注意：CONCURRENTLY 不能在事务块里执行，本脚本故意不包 BEGIN/COMMIT。
--
-- 回滚（恢复默认参数 m=16 / ef_construction=64）：
--   DROP INDEX CONCURRENTLY IF EXISTS ix_sbp_ai_kb_chunk_embedding_hnsw;
--   CREATE INDEX CONCURRENTLY ix_sbp_ai_kb_chunk_embedding_hnsw
--     ON sbp_ai_kb_chunk USING hnsw (embedding vector_cosine_ops)
--     WITH (m = 16, ef_construction = 64);

DROP INDEX CONCURRENTLY IF EXISTS ix_sbp_ai_kb_chunk_embedding_hnsw;

CREATE INDEX CONCURRENTLY ix_sbp_ai_kb_chunk_embedding_hnsw
    ON sbp_ai_kb_chunk USING hnsw (embedding vector_cosine_ops)
    WITH (m = 24, ef_construction = 200);

-- 检查清单（执行后人工确认）：
--   SELECT indexrelid::regclass AS index_name,
--          pg_size_pretty(pg_relation_size(indexrelid)) AS index_size,
--          reloptions
--   FROM pg_index
--   WHERE indexrelid = 'ix_sbp_ai_kb_chunk_embedding_hnsw'::regclass;
--   —— reloptions 含 m=24 / ef_construction=200；索引大小应比旧索引更大。
--   查询有效性：EXPLAIN ANALYZE 一条带授权过滤的向量查询应走 Index Scan。

-- 切片 token 观测列：存量库补丁（幂等，可重复执行）
--
-- 背景：`token_count` 是切片近似 token 数（口径见 app/core/rag/chunker.py 的 count_tokens），
-- 只服务上下文预算观测与换模型前评估，不参与检索过滤。新解析 / 新写入才会计算，存量行为
-- NULL——不做回填：回填要重扫全部切片正文，收益只是观测值更完整，不值得一次全表写。
--
-- 幂等：ADD COLUMN IF NOT EXISTS，重复执行不报错、不丢数据。
--
-- 回滚：
--   ALTER TABLE sbp_ai_kb_chunk DROP COLUMN IF EXISTS token_count;

BEGIN;

ALTER TABLE sbp_ai_kb_chunk ADD COLUMN IF NOT EXISTS token_count INTEGER;

COMMENT ON COLUMN sbp_ai_kb_chunk.token_count IS '切片近似 token 数（观测用；存量 NULL）';

-- 检查清单：
--   SELECT count(*) FILTER (WHERE token_count IS NULL) AS null_rows,
--          count(*) AS total_rows
--   FROM sbp_ai_kb_chunk;

COMMIT;

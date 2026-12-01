-- 模型配置脱离环境变量：存量库补齐（模板，执行前按实际部署改地址）
--
-- 背景：连接信息与调优参数不再读环境变量，只看配置表 sbp_ai_system_model_config（ADR-0009）。
-- 新库由启动种子 sbp_ai_system_model_config.json 写入；存量库的种子是「表非空即整表跳过」，
-- 必须手工执行本脚本（或直接在「模型配置」页面逐行改）。
--
-- 不补会怎样：
-- 1. 嵌入行 model_provider 为空 → 按 openai 协议说话；原来靠 EMBEDDING_PROTOCOL=ollama 的部署会 404；
-- 2. 嵌入 / 重排序默认行 base_url 为空 → 该服务直接 503（没有 env 兜底）；
-- 3. 重排序行缺 score_is_logit → 按 logit 口径处理（与原来 RERANK_SCORE_IS_LOGIT 默认一致）；
-- 4. 对话行 api_key 为空（原来靠 env 的 LLM_API_KEY）→ 上游 401；
-- 5. FAQ 抽取引用的行 max_tokens 是 1500 → 每段输出在中途被截断（JSON 不完整、条数偏少）；
--    本脚本不再动它，拆行见 patch_faq_model_row.sql（下面第 4 段说明）。

-- 幂等：只补空值、只补缺失的默认参数键，已填的值一律不覆盖，可重复执行。
-- 生效：手工改库后重启进程（嵌入 / 重排序客户端是进程级单例，只在启动或页面写配置时重建）；
--       若改的是页面，则改完即生效。
--
-- 回滚：本脚本不改动任何非空字段，无需回滚；若要退回 env 口径，需回退代码版本。

BEGIN;

-- 1. 嵌入默认行：显式协议 + 地址 + 调优参数
--    base_url 的兜底值对应 docker 编排（http://service-brain-ollama:11434）；部署不在同一编排内时，
--    把下面的字面量换成你自己的地址，或执行前先手工填好该列（非空即不会被覆盖）。
UPDATE sbp_ai_system_model_config
SET model_provider = COALESCE(NULLIF(model_provider, ''), 'ollama'),
    base_url = COALESCE(NULLIF(base_url, ''), 'http://service-brain-ollama:11434'),
    default_config_json = jsonb_build_object(
        'timeout', 60,
        'batch_size', 8,
        'concurrency', 2,
        'max_retries', 2
    ) || default_config_json,
    updated_time = now()
WHERE model_type = 'embedding'
  AND is_default
  AND enabled;

-- 2. 重排序默认行：地址 + 分数口径
UPDATE sbp_ai_system_model_config
SET model_provider = COALESCE(NULLIF(model_provider, ''), 'local'),
    base_url = COALESCE(NULLIF(base_url, ''), 'http://service-brain-rerank:8001'),
    default_config_json = jsonb_build_object(
        'timeout', 30,
        'score_is_logit', true
    ) || default_config_json,
    updated_time = now()
WHERE model_type = 'rerank'
  AND is_default
  AND enabled;

-- 3. 对话行密钥：原来「留空 = 用 env 的 LLM_API_KEY」，现在留空就是 401。
--    本脚本不写任何真实密钥；请任选一种方式：
--    a) 在「模型配置」页面逐行填写并保存（改完即生效）；
--    b) 解除下面语句的注释，把占位符换成真实密钥后执行（会覆盖所有密钥为空的对话行）：
--
-- UPDATE sbp_ai_system_model_config
-- SET api_key = 'REPLACE-WITH-YOUR-KEY', updated_time = now()
-- WHERE model_type = 'chat' AND api_key = '';
--
-- 4. FAQ 抽取的输出上限：本脚本不动任何行的 max_tokens。
--    上限只能按模型行配（ADR-0011），而「问答与 FAQ 共用一个对话行」时行值只能迁就其中一方。
--    正确做法是给 FAQ 建专用行：执行 patch_faq_model_row.sql（建行 → 把 parse-faq 场景行指过去
--    → 调 /api/v1/system/agent-runtime/reload），之后行情互不影响。
--    不拆行时 FAQ 吃的就是对话行的值：1500 会在中途截断 JSON，4096 只是能跑而不是上限。
--    兜底口径：parse-faq 引用的行没写 max_tokens 时用 PARSE_FAQ_MAX_TOKENS（默认 16384）；
--    行值永远优先，管理台新建行默认带的 1500 不会被兜底救回来。

-- 检查清单（执行后人工确认）：
--   SELECT model_config_key, model_type, model_provider, base_url,
--          default_config_json, is_default, enabled
--   FROM sbp_ai_system_model_config
--   ORDER BY model_type, sort;
--   —— 嵌入 / 重排序各恰好一行 is_default=true 且 base_url 非空；对话行的 api_key 不为空。

COMMIT;

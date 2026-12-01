-- FAQ 抽取专用模型行：存量库补丁（幂等，可重复执行）
--
-- 背景：FAQ 抽取的输出上限只能按模型行配（ADR-0011）。`parse-faq` 场景行当前指向与问答共用的
-- 对话行，行上的 `max_tokens` 就成了 FAQ 的实际上限；要单独放大、或让 FAQ 换一个模型时，
-- 正确做法是给 FAQ 建一行独立配置，把场景行指过去。问答侧的上限由用途配置钉住
-- （`KB_ANSWER_MAX_TOKENS`，scene_params 覆盖行值），与 FAQ 行无关——拆行后两边互不牵制。
--
-- 三个步骤（本脚本只做前两步，第三步必须人工执行）：
--   1. 建行：从 `parse-faq` 当前引用的对话行复制连接与密钥，`max_tokens` 显式设为 16384；
--   2. 改场景行：`sbp_ai_system_agent_config.model_config_key` 改成 `faq-extract`；
--   3. 重载：手工改库不会刷新装配快照（ADR-0008），执行后调用
--        curl -X POST http://<host>:<port>/api/v1/system/agent-runtime/reload
--      改「智能体配置」页则不需要这一步（页面写路径会清快照）。
--
-- 输出上限的优先级（与代码一致，见 app/core/agents/profiles.py）：
--   行值 `default_config_json.max_tokens` 永远优先；行没写这个键时用
--   `PARSE_FAQ_MAX_TOKENS`（默认 16384）兜底。所以「兜底 16384」救不了行上写小的值。
--   1500 陷阱：管理台「新建」会预填 `max_tokens=1500`，忘记改就会在每段输出中途截断，
--   并表现为「LLM 服务 返回空内容」或 JSON 不完整——报错里会印出引用的行键与当前值，
--   先核对 `max_tokens` 再看模型是否可用。
--   16384 只是本次的取值：模型 / 网关的单次输出上限更低时改成那个值，更高可以调大。
--
-- 幂等：行按 `model_config_key` 唯一索引判重，重复执行不新增行、不报错；
--       已存在的 `faq-extract` 行一律不动（运维后来调过的上限与密钥都保留）。
--       场景行已经是 `faq-extract` 时不再更新。
--
-- 前置：存量库若还没有 `parse-faq` 场景行，先执行 patch_prompt_template_scenes.sql；
--       本脚本找不到可复制的源行时什么也不做（下方检查清单能看出来）。
--
-- 回滚：把场景行指回原模型键即可（行可以留着，没人引用不影响运行）：
--   UPDATE sbp_ai_system_agent_config SET model_config_key = 'deepseek-v4-flash', updated_time = now()
--     WHERE agent_key = 'parse-faq';
--   然后重新调用重载接口。

BEGIN;

-- 1. 建行：连接 / 密钥 / 其余调优参数照抄 parse-faq 当前引用的对话行，只把 max_tokens 放大。
--    `||` 右侧的值优先，因此源行里原来写的 1500 / 4096 会被 16384 覆盖。
INSERT INTO sbp_ai_system_model_config
    (uuid, model_type, model_config_name, model_config_key, model_name, model_provider,
     base_url, api_key, default_config_json, description, enabled, is_default, sort,
     created_time, updated_time)
SELECT
    'c1f0a4d6e2b74f0fa5c3d81b7e6a9201',
    'chat',
    'FAQ 抽取专用',
    'faq-extract',
    s.model_name,
    s.model_provider,
    s.base_url,
    s.api_key,
    s.default_config_json || jsonb_build_object('max_tokens', 16384),
    '解析 FAQ 分段抽取专用（parse-faq 场景引用）：连接与密钥在拆行时从原对话行复制，之后两行互不影响；'
    'max_tokens 是 FAQ 输出的实际上限（行值优先，PARSE_FAQ_MAX_TOKENS=16384 只是行没写时的兜底）',
    true,
    false,
    10,
    now(),
    now()
FROM sbp_ai_system_agent_config a
JOIN sbp_ai_system_model_config s
  ON s.model_config_key = a.model_config_key
 AND s.model_type = 'chat'
WHERE a.agent_key = 'parse-faq'
ON CONFLICT (model_config_key) DO NOTHING;

-- 2. 改场景行：只在目标行确实存在且启用时才改——指向一个不存在的键会让 FAQ 场景直接 503（ADR-0009）。
UPDATE sbp_ai_system_agent_config a
SET model_config_key = 'faq-extract',
    updated_time = now()
WHERE a.agent_key = 'parse-faq'
  AND a.model_config_key <> 'faq-extract'
  AND EXISTS (
      SELECT 1 FROM sbp_ai_system_model_config m
      WHERE m.model_config_key = 'faq-extract' AND m.enabled
  );

-- 检查清单（执行后人工确认，再调用重载接口）：
--   SELECT a.agent_key, a.model_config_key,
--          m.model_name, m.model_provider, m.base_url,
--          m.default_config_json ->> 'max_tokens' AS max_tokens,
--          m.enabled
--   FROM sbp_ai_system_agent_config a
--   LEFT JOIN sbp_ai_system_model_config m ON m.model_config_key = a.model_config_key
--   WHERE a.agent_key = 'parse-faq';
--   —— model_config_key 是 faq-extract；max_tokens 是这次设的值（不是 1500）；
--      base_url / api_key 非空且与原对话行一致（换网关后两行要分别改）。

COMMIT;

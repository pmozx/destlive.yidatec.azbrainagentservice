-- 语音识别（asr）模型行：存量库补丁（幂等，可重复执行）
--
-- 背景：语音质检录音转写按「模型配置」表的 asr 行取连接与密钥（ADR-0009：连接只看表，不从 env 回落）。
-- 新库由启动种子 sbp_ai_system_model_config.json 写入；种子是「表非空即整表跳过」，存量库必须执行
-- 本脚本，或直接在「模型配置」页面按同样参数新增一行。
--
-- 选型：硅基流动 XingChenAGI/XingChenASR-V3.2-Ultra（面向工业级场景，中英 + 60 种方言混说）。
-- 备选：Qwen/Qwen3-ASR-1.7B（22 方言 / 30 语种）；dev/test 想免费兜底可换 FunAudioLLM/SenseVoiceSmall。
-- 接口：OpenAI 兼容 POST {base_url}/audio/transcriptions（multipart：model + file）。
--
-- 生效：手工改库后重启进程，或直接「模型配置」页保存该行（页面写路径会清快照并重建客户端）。
--
-- 回滚：DELETE FROM sbp_ai_system_model_config WHERE model_config_key = 'xingchen-asr-v3.2-ultra';

BEGIN;

INSERT INTO sbp_ai_system_model_config
    (uuid, model_type, model_config_name, model_config_key, model_name, model_provider,
     base_url, api_key, default_config_json, description, enabled, is_default, sort,
     created_time, updated_time)
SELECT
    'd4e5f6a7b8c94d0e9f1a2b3c4d5e6f70',
    'asr',
    'XingChenASR V3.2-Ultra（硅基流动）',
    'xingchen-asr-v3.2-ultra',
    'XingChenAGI/XingChenASR-V3.2-Ultra',
    'openai',
    'https://api.siliconflow.cn/v1',
    'sk-REPLACE-ME',
    '{"timeout": 120, "max_retries": 2}'::jsonb,
    '语音质检录音转写（OpenAI 兼容 POST {base_url}/audio/transcriptions，multipart：model + file）；硅基流动 XingChenASR V3.2-Ultra 面向工业级场景，支持中英 + 60 种方言混说，按音频时长计费（¥0.000168/秒，约 ¥0.6/小时）；api_key 是占位符——部署后在「模型配置」页替换成真实密钥（可与对话行共用同一把硅基流动 key）',
    true,
    NOT EXISTS (SELECT 1 FROM sbp_ai_system_model_config WHERE model_type = 'asr'),
    0,
    now(),
    now()
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_model_config WHERE model_config_key = 'xingchen-asr-v3.2-ultra'
)
ON CONFLICT (model_config_key) DO NOTHING;

-- 检查清单（执行后人工确认）：
--   SELECT model_config_key, model_name, base_url, api_key, default_config_json, is_default, enabled
--   FROM sbp_ai_system_model_config
--   WHERE model_type = 'asr'
--   ORDER BY sort;
--   —— 恰好一行、enabled=true、base_url 为 https://api.siliconflow.cn/v1；
--      api_key 若仍是 sk-REPLACE-ME，在「模型配置」页替换后点「测试」：返回「语音转写连通正常」即通。

COMMIT;

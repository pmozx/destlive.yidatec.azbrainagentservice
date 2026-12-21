-- AI 预测话术场景 dec-answer：存量库补齐（幂等，可重复执行）
--
-- 背景：01/02 的 answer 话术改为从非图场景 dec-answer 取模板发布版与模型档案，
-- 生成侧失败降级确定性模板。新库由启动种子自动写入
-- （sbp_ai_system_prompt_template.json / sbp_ai_system_agent_config.json）；
-- 存量库的种子是「表非空即整表跳过」，必须手动执行本脚本。
--
-- 本脚本只插缺失的 name@v1 模板行与缺失的 agent_key 行，不覆盖运维手工改动，
-- 可重复执行。执行后调用 POST /api/v1/system/agent-runtime/reload，装配快照才会看到新行。
-- 未执行时：话术生成按「场景未登记」降级为确定性模板（接口仍返回 200，但不会调模型）。
--
-- 回滚（会删掉运维在该窗口内的手工改动，先备份）：
--   DELETE FROM sbp_ai_system_agent_config WHERE agent_key = 'dec-answer';
--   DELETE FROM sbp_ai_system_prompt_template WHERE name = 'dec_answer' AND version = 1;
--
-- 正文含真实换行与中文，请确保客户端以 UTF-8 执行。

BEGIN;

-- 话术模板：只插缺失的 name@v1，不覆盖已存在的同名同版本行
INSERT INTO sbp_ai_system_prompt_template
    (uuid, name, module, version, template, variables, remark, status, created_time, updated_time)
SELECT
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a78',
    'dec_answer',
    'kb',
    1,
    '你是员工旅程的引导助手：只依据给定的旅程、卡片与等待原因，用{{language}}写 2 至 3 句简洁自然的纯文本引导，总长度约 120 字以内。不要使用 Markdown、列表或表情符号；不得新增、删除或修改任务、状态与动作，不得编造给定事实之外的信息。',
    '{"language":"中文"}'::jsonb,
    '种子：旅程话术骨架（纯文本短句与只读事实边界；模型失败由调用方降级确定性模板）',
    'active',
    now(),
    now()
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_prompt_template t
    WHERE t.name = 'dec_answer' AND t.version = 1
);

-- 场景登记行：只插缺失的 agent_key，不动既有行的默认键与排序
INSERT INTO sbp_ai_system_agent_config
    (uuid, agent_key, agent_name, model_config_key, prompt_template_name, prompt_template_version,
     tools_json, middleware_json, description, enabled, is_default, sort, created_time, updated_time)
SELECT
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b89',
    'dec-answer',
    '旅程话术',
    'deepseek-v4-flash',
    'dec_answer',
    0,
    '[]'::jsonb,
    '[]'::jsonb,
    '员工旅程引导话术：骨架 dec_answer，只依据判定只读视图生成纯文本 answer，不改变旅程与卡片；模型或场景不可用时降级确定性模板；不装配成图，经 AgentRuntime.scene 取用。',
    true,
    false,
    60,
    now(),
    now()
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_agent_config a WHERE a.agent_key = 'dec-answer'
);

COMMIT;

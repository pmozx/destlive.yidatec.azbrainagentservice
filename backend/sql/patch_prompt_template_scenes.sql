-- 提示词模板多场景：存量库补齐（幂等，可重复执行）
--
-- 背景：解析 FAQ 提取 / 建议元数据 / 证据二判三个场景改为从模板发布版取骨架，
-- 每个场景需要「一条 active 模板 + 一行 agent_config 登记」，对照表见
-- app/core/agents/scenes.py。新库由启动种子自动写入（sbp_ai_system_prompt_template.json /
-- sbp_ai_system_agent_config.json）；存量库的种子是「表非空即整表跳过」，必须手动执行本脚本。
--
-- 执行后调用 POST /api/v1/system/agent-runtime/reload，装配快照才会看到新行。
-- 未执行时：FAQ 解析以「场景未登记」失败（明确失败，不静默回落旧骨架）；
-- 建议元数据降级为规则推导；证据二判 fail-open（按「资料够答」处理）。
--
-- 回滚（会删掉运维在该窗口内的手工改动，先备份）：
--   UPDATE sbp_ai_system_prompt_template SET status = 'retired'
--     WHERE name = 'parse_faq_extract' AND version = 2;    -- 先回落 v1
--   DELETE FROM sbp_ai_system_agent_config WHERE agent_key IN ('parse-faq','parse-suggest','kb-grade-judge');
--   DELETE FROM sbp_ai_system_prompt_template WHERE version = 1
--     AND name IN ('parse_faq_extract','parse_suggested_meta','kb_grade_judge');
--
-- 正文含真实换行与中文，请确保客户端以 UTF-8 执行。

BEGIN;

-- 场景模板：只插缺失的 name@v1，不覆盖已存在的同名同版本行
INSERT INTO sbp_ai_system_prompt_template
    (uuid, name, module, version, template, variables, remark, status, created_time, updated_time)
SELECT v.uuid, v.name, 'kb', 1, v.template, v.variables::jsonb, v.remark, 'active', now(), now()
FROM (VALUES
  (
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a71',
    'parse_faq_extract',
    '请从给定文档中提取常见问题（FAQ）。只依据原文作答，不得编造原文没有的事实。
输出必须是严格的 JSON 数组，每项形如 {"question": "问题标题", "answer": "答案正文"}；不要输出 JSON 以外的任何解释文字。
每条必须同时满足以下要求，不满足就整条不输出，不要交半成品：
1. question 是完整、脱离原文也能看懂的独立问句：主语或对象要写具体（文档标题、系统名、研究方法、数据集等），不得用「该研究」「本文」「上述」「它」这类没有指代的说法，也不要输出「目的是什么？」这种缺少主语的泛问；
2. answer 必须是完整的句子，能独立回答 question：不得停在「旨在」「来自」「包括」「如下」「以及」这类话没说完的地方，不得用省略号截断，不得只写「同上」「参见上文」；
3. answer 要给出具体的结论、名称、数值或步骤，不能只是把问题换个说法复述一遍；
4. 原文本身断句不完整或缺关键信息时，跳过该条，不要猜测，也不要用自己的解释去补全。
问题与答案都使用{{language}}表述。',
    '{"language":"中文"}',
    '种子：FAQ 提取骨架（格式要求与条目自足性约束；业务约束仍由契约 prompt_text 每单传入）'
  ),
  (
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a72',
    'parse_suggested_meta',
    '你是企业知识库的文档编目助手：只依据给定原文，为这份文档生成建议元数据。
输出必须是严格的 JSON 对象，形如 {"title": "标题", "summary": "摘要", "tags": ["标签"], "doc_type": "类型"}；不要输出 JSON 以外的任何解释文字。
字段要求：
1. title：不超过 100 字，概括文档主题；原文有明确标题就用原标题，不要另起风格；
2. summary：不超过 200 字，写清文档解决什么问题、覆盖哪些范围，不要复述目录；
3. tags：3 至 5 个短标签，取自原文出现的系统名、流程名、对象名，不要编造同义词；
4. doc_type：只能取以下之一：{{doc_type_options}}；判断不了就输出 null，不要自造类别。
原文没有写到的信息一律不要编造；无法判断的字段输出空字符串或 null，不要猜测补全。
全部字段使用{{language}}表述。',
    '{"language":"中文","doc_type_options":"Document/FAQ/Code/API/Test/Runbook/Handover"}',
    '种子：建议元数据骨架（字段口径与 doc_type 枚举约束；模型失败由调用方回落规则推导）'
  ),
  (
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a73',
    'kb_grade_judge',
    '你是企业知识库问答的质检员：判断给定「参考资料」是否足以回答「问题」。
判 false 的标准：参考资料只覆盖问题的边缘或部分条件，要答出来必须靠常识或推测补全。
判 true 的标准：参考资料直接给出了回答问题所需的关键事实。
拿不准时判 true：质检是增强而不是门禁，误判为「不足」会让本来能答的问题被拒答。
只输出判定结果，不要回答问题；missing 只写缺少哪类信息，不要写答案内容。
判定理由使用{{language}}表述。',
    '{"language":"中文"}',
    '种子：证据二判骨架（true/false 判定标准与「拿不准判 true」偏置；结构化 schema 留在代码）'
  ),
  (
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a75',
    'qc_rule_judge',
    '你是企业服务质检的规则判定员：依据给定的通话转写与规则口径，判断每条质检规则是否命中并给出扣分与理由。
每条规则只输出三种状态之一：passed（未命中）、violated（命中违规）、skipped（证据不足无法判断）；拿不准时判 skipped，不要猜测。
判定理由与证据摘要使用{{language}}表述；只依据给定材料，不得编造通话内容。',
    '{"language":"中文"}',
    '种子：语音质检规则判定骨架（三态口径与证据边界；业务口径随规则目录每轮传入，不入本模板）'
  ),
  (
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a77',
    'qc_report_summary',
    '你是企业服务质检的报告摘要员：依据给定的通话转写、工单与规则判定结果，为这通质检生成整单摘要、改进建议、逐单摘要、风险、工单一致性与工单范围一致性明细。
输出要求：
1. ai_summary：概括本通业务问题、处理过程与结论，不得编造给定材料之外的事实；
2. improvement_advice：针对未通过或缺少依据的规则给出可执行建议；没有建议时输出空字符串；
3. related_tickets：与输入的工单列表一一对应（无工单时为空数组），每项输出 {"number": "工单编号", "ai_summary": "该单概括"}；
4. risks：只输出确有依据的风险，每项 {"name", "type", "level"}，level 只能取 low / medium / high；无风险输出空数组；
5. ticket_consistency：{"status", "summary"}，status 只能取 consistent / inconsistent / insufficient，描述工单记录与通话、处理过程是否一致；
6. consistency_checks：只做工单范围（scope 固定 ticket，source 固定 ai）的检查明细，每项 {"id", "name", "score", "result", "remark", "scope"}；不要输出 knowledge 范围条目，也不要输出知识一致性结论；
7. 只能依据给定材料，不得检索或臆造授权知识库与知识文档；资料不足时如实说明，不要猜测补全。
所有文本使用{{language}}表述。',
    '{"language":"中文"}',
    '种子：语音质检报告摘要骨架（字段口径与只做 ticket 范围一致性的边界；模型失败由调用方回落确定性模板）'
  )
) AS v(uuid, name, template, variables, remark)
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_prompt_template t WHERE t.name = v.name AND t.version = 1
);

-- 场景登记行：只插缺失的 agent_key，不动既有行的默认键与排序
INSERT INTO sbp_ai_system_agent_config
    (uuid, agent_key, agent_name, model_config_key, prompt_template_name, prompt_template_version,
     tools_json, middleware_json, description, enabled, is_default, sort, created_time, updated_time)
SELECT v.uuid, v.agent_key, v.agent_name, 'deepseek-v4-flash', v.prompt_template_name, 0,
       '[]'::jsonb, '[]'::jsonb, v.description, true, false, v.sort, now(), now()
FROM (VALUES
  (
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b84',
    'parse-faq',
    'FAQ 提取',
    'parse_faq_extract',
    10,
    '解析 FAQ 提取：骨架 parse_faq_extract，业务约束仍由契约 prompt_text 每单传入；不装配成图，经 AgentRuntime.scene 取用。'
  ),
  (
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b85',
    'parse-suggest',
    '建议元数据',
    'parse_suggested_meta',
    20,
    '解析建议元数据：骨架 parse_suggested_meta，模型失败回落规则推导，不影响任务成功；不装配成图，经 AgentRuntime.scene 取用。'
  ),
  (
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b86',
    'kb-grade-judge',
    '证据二判',
    'kb_grade_judge',
    30,
    '灰区证据二判：骨架 kb_grade_judge，判定失败按「资料够答」处理；不装配成图，经 AgentRuntime.scene 取用。'
  ),
  (
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b87',
    'qc-rule-judge',
    '规则判定',
    'qc_rule_judge',
    40,
    '语音质检规则判定：骨架 qc_rule_judge，判定结果以三态形状写回步骤台账；不装配成图，经 AgentRuntime.scene 取用。'
  ),
  (
    '9e2b5d3c8a4f5b61b0d7e92c3f4a5b88',
    'qc-report-summary',
    '报告摘要',
    'qc_report_summary',
    50,
    '语音质检报告摘要：骨架 qc_report_summary，一次结构化调用生成整单摘要、改进建议、逐单摘要、风险与工单范围一致性明细；模型或场景不可用时降级确定性模板；不装配成图，经 AgentRuntime.scene 取用。'
  )
) AS v(uuid, agent_key, agent_name, prompt_template_name, sort, description)
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_agent_config a WHERE a.agent_key = v.agent_key
);

-- FAQ 提取模板 v2：输出增加 pages 数组（页码来自正文的 <<<PAGE n>>> 标记）
-- 只插缺失的 name@v2；场景行 prompt_template_version 保持 0（跟随发布版，取 active 中最大版本）。
-- 回滚：把本行 status 改回 'retired' 即回落 v1，不必删行。
INSERT INTO sbp_ai_system_prompt_template
    (uuid, name, module, version, template, variables, remark, status, created_time, updated_time)
SELECT
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a74',
    'parse_faq_extract',
    'kb',
    2,
    '请从给定文档中提取常见问题（FAQ）。只依据原文作答，不得编造原文没有的事实。
文档正文里用 <<<PAGE n>>> 标出每一页的起始位置，n 是页码，取值范围 1 到 {{page_count}}。
输出必须是严格的 JSON 数组，每项形如 {"question": "问题标题", "answer": "答案正文", "pages": [11, 32]}；不要输出 JSON 以外的任何解释文字。
每条必须同时满足以下要求，不满足就整条不输出，不要交半成品：
1. question 是完整、脱离原文也能看懂的独立问句：主语或对象要写具体（文档标题、系统名、研究方法、数据集等），不得用「该研究」「本文」「上述」「它」这类没有指代的说法，也不要输出「目的是什么？」这种缺少主语的泛问；
2. answer 必须是完整的句子，能独立回答 question：不得停在「旨在」「来自」「包括」「如下」「以及」这类话没说完的地方，不得用省略号截断，不得只写「同上」「参见上文」；
3. answer 要给出具体的结论、名称、数值或步骤，不能只是把问题换个说法复述一遍；
4. pages 必须是非空的整数数组，逐页列出答案内容真正出自的页（跨页就都列上，不要写成区间），只写页码数字；
5. 答案依据落在哪一页说不清、又不是无分页文档时，跳过该条，不要猜页码；文档正文没有任何页标记（无分页文档）时，pages 一律写 [1]；
6. 原文本身断句不完整或缺关键信息时，跳过该条，不要猜测，也不要用自己的解释去补全。
问题与答案都使用{{language}}表述。',
    '{"language":"中文","page_count":"1"}'::jsonb,
    'v2：输出增加 pages 数组（答案依据所在页，服务端取最小值）；页码来自正文的 <<<PAGE n>>> 标记，无标记文档 pages 写 [1]',
    'active',
    now(),
    now()
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_prompt_template t
    WHERE t.name = 'parse_faq_extract' AND t.version = 2
);

-- 规则判定模板 v2：三态改为 scored/missing/not_applicable，无证据口径以变量声明
-- 只插缺失的 name@v2；场景行 prompt_template_version 保持 0（跟随发布版，取 active 中最大版本）。
-- 回滚：把本行 status 改回 'retired' 即回落 v1，不必删行。
INSERT INTO sbp_ai_system_prompt_template
    (uuid, name, module, version, template, variables, remark, status, created_time, updated_time)
SELECT
    '8f1a4c2d7b3e4f50a9c6d81b2e3f4a76',
    'qc_rule_judge',
    'kb',
    2,
    '你是企业服务质检的规则判定员：依据给定的规则口径与业务材料，对单条质检规则给出判定结果。
每条规则只输出三种状态之一：
1. scored：规则可判定，给出 0 到 100 的 raw_score（满分标准分）、判定理由与证据；
2. missing：规则应判定但缺少必要业务依据，raw_score 记 0 并逐项注明缺失的字段或材料；
3. not_applicable：规则明显不适用于本通业务场景，raw_score 与 passed 不适用，在理由中说明不适用原因。
无证据或依据不足时的口径：{{no_evidence_policy}}
判定理由与证据摘要使用{{language}}表述；只依据给定材料，不得编造通话内容、工单字段或规则要求之外的事实。',
    '{"language":"中文","no_evidence_policy":"判断所需资料缺失时判 missing 并在 reason 中注明缺失字段，不得猜测补全；规则明显不属于本通业务场景时判 not_applicable"}'::jsonb,
    'v2：三态改为 scored/missing/not_applicable 并以变量声明无证据口径（语言与安全边界只在发布版，代码不写第二份）',
    'active',
    now(),
    now()
WHERE NOT EXISTS (
    SELECT 1 FROM sbp_ai_system_prompt_template t
    WHERE t.name = 'qc_rule_judge' AND t.version = 2
);

COMMIT;

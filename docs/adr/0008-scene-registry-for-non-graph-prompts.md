# 非图场景也登记进 agent_config，缺行明确失败而不是回落代码骨架

解析 FAQ 提取、建议元数据、证据二判这三处原来各有一份「提示词」：一处是 `pipeline._FAQ_FORMAT_INSTRUCTION` 常量，一处根本没有提示词（`build_suggested` 纯规则），一处是 `judge._SYSTEM` 常量。只有问答场景吃「模板发布版 + 模型档案」，「改模板就能改行为」这句话对它以外的场景不成立。

四类场景需要的其实是同一对东西：**一条发布的骨架 + 一份模型档案**。差别只在要不要建图。把「场景键 → 模型用途 → 是否成图」写成代码里的只读对照表（`app/core/agents/scenes.py` 的 `SCENES`），并让所有场景都经同一个取用口 `AgentRuntime.scene(key)`，是本次的决定。

**Status**: accepted

## Decision

**场景是代码接缝，配置是运维面；两者的交点是 `sbp_ai_system_agent_config` 的一行。**

| 场景键（`agent_key`） | 用途 | 装配成图 | 模板 `name` |
| --- | --- | --- | --- |
| `kb-answer` | `kb_answer` | 是 | `kb_answer_system` |
| `parse-faq` | `parse_faq` | 否 | `parse_faq_extract` |
| `parse-suggest` | `parse_suggested` | 否 | `parse_suggested_meta` |
| `kb-grade-judge` | `kb_grade_judge` | 否 | `kb_grade_judge` |

- **「哪个键属于哪个用途、要不要成图」写在代码里，`agent_config` 不加列**。运维改的是那一行的「模型键 / 模板名 / 版本」，改不了场景归属——否则一次误填就能让 FAQ 提取去跑问答的模型预算。
- **非图场景不建图**：`_build_all` 仍然逐行解析模板与档案（失败进清单），但 `graph=False` 的行不调 `create_agent`，不占 checkpointer。取用口是 `await get_agent_runtime().scene(key) -> SceneAssets`（骨架、档案、`模板名@版本`）。
- **缺行即明确失败**（`SceneUnavailableError`，503）：存量库没补种子时，报错直接说缺哪一行、怎么补。不悄悄回落代码里的旧骨架——否则「模板改了没生效」永远无从发现。
- **模板未发布原样上抛**（`PromptTemplateError`）：致命性归调用方决定。FAQ 提取是硬依赖（任务失败），建议元数据只降级（回落规则推导 + 一条 warning，任务仍成功），证据二判 fail-open（按「资料够答」处理）。
- **业务约束仍是调用方的**：契约 `prompt_text` 作为「业务约束」经 `compose_system_prompt(bone, business)` 拼在骨架之前，问答页面的 `ADMIN_DEFAULT_PROMPT_TEXT` 也留在代码里（见 ADR-0007）。骨架只装格式与判定标准。
- **存量库补数走幂等 SQL**（`backend/sql/patch_prompt_template_scenes.sql`）：种子只对空库生效，存量库必须显式执行一次再调 `POST /api/v1/system/agent-runtime/reload`。

## Considered Options

- **各场景自己 `load_profile` + `load_published`**：否决。等于各自绕开 TTL 快照、失败清单与失效标记；运维在管理台点了「重载」也管不到它们。
- **`agent_config` 加一列 `scene_type`，让运维也能登记新场景**：否决。场景对应的是代码里的取用点（一段会调 `scene()` 的逻辑），运维加一行只会得到一条没人取的配置；「哪些键有意义」必须与代码一起发布。
- **缺行时回落代码里的旧骨架（保留硬编码常量作兜底）**：否决。两份提示词长期并存，模板改了没生效就变成常态；旧常量已删。
- **给二判与建议元数据也建图**：否决。它们都是一次性结构化调用，建图要多一层状态与 checkpointer 开销，换不来任何能力。
- **建议元数据失败让任务失败**：否决。它只是调用方起草稿，页面值永远优先；因为起草稿挂掉整份解析，是把可用功能降级成不可用。

## Consequences

- 「改模板就能改行为」现在对四个场景同时成立；代码里不再有第二份格式要求或判定标准。
- 装配期多几次 `load_profile` 读（配置表 TTL 快照），非图场景在装配期即可判死并出现在失败清单与装配报告里，管理端的「可用键 == 启用行」判定不再被非图行打破（`report.agent_keys` 记的是全部场景键）。
- 部署顺序有要求：存量环境必须先执行 `patch_prompt_template_scenes.sql` 再上代码，否则 FAQ 解析会以「场景未登记」失败（建议元数据降级、二判 fail-open，问答不受影响）。
- 解析步骤台账多了 `detail.template`（骨架编号）；指标表 `sbp_ai_kb_chat_turn_metric.prompt_hash` 不变，仍只哈希业务约束，历史可比。
- 迁移期 GSI 侧若仍在 FAQ 的 `prompt_text` 里写格式要求，会与骨架并存、形成两份约束；需对接方把格式类语句从 `prompt_text` 里删掉（AI 侧不过滤别人的提示词）。

## See also

- [ADR-0009](0009-model-config-single-source.md)：场景行引用的模型键只从配置表解析，没有 env / 默认行兜底；缺键即场景 503。

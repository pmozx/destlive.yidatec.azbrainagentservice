# Agent 指南

## Agent skills

### Issue tracker

Issues、spec 与 ticket 以本地 markdown 形式存放在 `.scratch/<feature-slug>/` 下。详见 `docs/agents/issue-tracker.md`。

### Triage labels

五个标准 triage 角色，标签字符串与角色名一致（`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`），以 issue 文件顶部的 `Status:` 行记录。详见 `docs/agents/triage-labels.md`。

### Domain docs

领域文档为单上下文布局：根目录 `GLOSSARY.md` + `docs/adr/`。详见 `docs/agents/domain.md`。

### 编码标准

团队规范单一真源在 `docs/standards/`（入口 `00-总则.md`；docstring 规格与 `Any` 政策见 `01-后端-命名与代码格式.md`）。改完代码跑 `python backend/scripts/check_docstrings.py`，它默认只查本次工作区的改动。

### 问答生成（唯一路径）

问答的「模型生成」只有一个实现：`backend/app/modules/kb/chat/generation.py` 的 `AgentAnswerGenerator`（取已装配的图执行）。编排层只通过 `get_answer_generator()` 拿生成实现——它是测试替换生成侧的唯一接缝，不是第二条实现路径。

- thread 由 `thread_id_for_session(session_id, epoch)` 从会话 ID 派生；超历史字符预算时开新 thread，并用裁剪后的业务历史播种。预算只算对话正文（AI 回答全文 + human 消息里 `问题：` 之后的部分），证据块不计入。
- 业务消息表是接口真源，checkpointer 只承载模型上下文，分工见 `docs/adr/0007-dual-source-of-truth-and-thread-budget.md`。
- 格式与安全边界（引用标注 / 无证据怎么办 / 语言）只存在于提示词模板的发布版（`backend/sql/sbp_ai_system_prompt_template.json`），代码里不再有第二份；契约 #14 的 `options.language` 写进本轮状态，由装配层按模板的 `{{language}}` 每轮重渲染（`RenderedPrompt.render()`）。

### 闸门

提交前只跑与改动直接相关的增量（**不跑 pytest 全量套件**，全量回归的时机由人决定），在 `backend/` 下执行：

- `python scripts/check_docstrings.py` —— docstring 规格，默认只查本次工作区的改动
- `ruff check app tests` —— 静态检查
- 动了启动 / 关停步骤：`pytest tests/core/test_startup.py`，真表顺序快照会拦住挪位
- 动了 checkpointer 或生成接缝：`pytest tests/core/test_checkpointer.py tests/modules/kb/test_chat_generation.py`
- 契约 #08–#15 的入参出参与错误文案不许变：`tests/contract/run_chat_tests.py` 打真实服务与库，**由人决定执行时机**，不进自动化范围。验证**新代码**时必须加 `--fresh`：不带它时 `request_id` 是写死的幂等键，台账里有记录就只回放旧回执（`X-Idempotent-Replay: true`），脚本全绿但一行新代码都没跑；`--fresh` 给本轮键加时间戳，结果另存 `.scratch/contract-runs/<时间戳>/`，不覆盖基线 `responses/`。

### 重构主线

重构候选的现状、建议顺序、每轮的标准流程与硬约定，见 `docs/refactor-roadmap.md`。接手重构相关任务时先读它，不要从零重新调研。

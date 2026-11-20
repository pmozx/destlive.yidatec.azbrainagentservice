# Agent 指南

## Agent skills

### Issue tracker

Issues、spec 与 ticket 以本地 markdown 形式存放在 `.scratch/<feature-slug>/` 下。详见 `docs/agents/issue-tracker.md`。

### Triage labels

五个标准 triage 角色，标签字符串与角色名一致（`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`），以 issue 文件顶部的 `Status:` 行记录。详见 `docs/agents/triage-labels.md`。

### Domain docs

领域文档为单上下文布局：根目录 `GLOSSARY.md` + `docs/adr/`。详见 `docs/agents/domain.md`。

### 编码标准

docstring 规格与 `Any` 政策见 `docs/coding-standards.md`。改完代码跑 `python backend/scripts/check_docstrings.py`，它默认只查本次工作区的改动。

### 重构主线

重构候选的现状、建议顺序、每轮的标准流程与硬约定，见 `docs/refactor-roadmap.md`。接手重构相关任务时先读它，不要从零重新调研。

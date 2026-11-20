# 领域文档

说明工程类 skill 在探查本仓库代码时应如何消费领域文档。

## 探查之前先读这些

- 仓库根目录的 **`GLOSSARY.md`**，或
- 若存在 **`GLOSSARY-MAP.md`**（根目录）：它指向每个上下文各自的 `GLOSSARY.md`，读其中与当前话题相关的那些。
- **`docs/adr/`**：读与即将改动的区域相关的 ADR。多上下文仓库中还要检查 `src/<context>/docs/adr/` 下的上下文级决策。

如果这些文件不存在，**静默继续**。不要强调它们缺失，也不要主动建议先创建它们。`/domain-modeling` skill（经由 `/grill-with-docs` 与 `/improve-codebase-architecture` 触达）会在术语或决策真正定下来时按需懒创建。

## 文件结构

本仓库为单上下文布局（大多数仓库都是）：

```
/
├── GLOSSARY.md
├── docs/adr/
│   ├── 0001-event-sourced-orders.md
│   └── 0002-postgres-for-write-model.md
└── src/
```

多上下文布局（根目录存在 `GLOSSARY-MAP.md` 时）：

```
/
├── GLOSSARY-MAP.md
├── docs/adr/                          ← 全系统级决策
└── src/
    ├── ordering/
    │   ├── GLOSSARY.md
    │   └── docs/adr/                  ← 上下文级决策
    └── billing/
        ├── GLOSSARY.md
        └── docs/adr/
```

## 使用 glossary 的词汇

当输出中出现领域概念（issue 标题、重构提案、假设、测试名），使用 `GLOSSARY.md` 中定义的术语，不要漂移到 glossary 明确回避的同义词。

如果需要的概念还没进 glossary，这是个信号：要么你在发明项目并不使用的语言（重新考虑），要么确实存在空白（记下来交给 `/domain-modeling`）。

## 标注 ADR 冲突

如果你的输出与某条既有 ADR 相矛盾，显式暴露出来，而不是悄悄覆盖：

> _与 ADR-0007（事件溯源订单）冲突，但因为……值得重新讨论。_

"""问答编排子模块（#10 历史 / #14 生成）：本目录**不对应任何表**，只承载问答的领域结构、取证 SQL 与编排。

`prompt.py` 负责「提示词 → 模型消息体」的组装与上下文裁剪；
`generation.py` 是「模型生成」这一个动作的接缝（一次性 / 流式两种出口共用它）；
`crud.py` 负责按命中回查切片原文（引用要求逐字，不能拿摘要冒充）；
`turn.py` 是一轮问答的唯一编排（检索 → 二判 → 生成 → 落库），对出口产出传输中立事件；
`service.py` 负责两个薄 adapter（`completion` 一次性返回、`completion_stream` 逐帧返回）
消费同一份事件流，以及历史消息的可见性判定与各段 IO 步骤；
`sse.py` 是 SSE 帧口径（事件名、错误码、payload 构造），帧契约以它为准；
`admin_service.py` + `controller.py` 是管理端「AI 对话」试问台（`/kb/chat/ask` 与
`/kb/chat/ask/stream`），只做身份与异常转换，编排仍走 `service.py`；
契约字段投影（Pydantic / 错误码）在 `app/modules_api/kb/chat`。
"""

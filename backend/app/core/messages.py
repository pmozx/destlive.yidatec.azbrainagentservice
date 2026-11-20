"""消息内容解析：把 LangChain 的 ``content`` 与用量字段归一到业务口径（全仓只有这一份）。

**为什么放在 ``app/core`` 根下**：这是协议级的纯函数（只读消息对象，不依赖任何包），
调用方有两个方向——上层是智能体执行与问答业务，下层是 ``core.clients`` 的调用出口。
放在 ``core.chat`` 包里会让「``clients`` 包初始化 → 引用解析函数 → ``chat`` 包 → ``judge`` /
``rerank`` → ``clients``」成环，因此它必须待在 ``chat`` 包**之下**。

三种形态必须分开对待，混用要么吃掉正文的空格，要么把思考当答案：

- **整条消息的正文**用 :func:`content_text`：取文本块、去首尾空白，适合落库与判空；
- **流式增量**用 :func:`content_delta`：**不 strip**——逐片归一会把模型吐的空格吃掉
  （``"订单" + " 已发货"`` 变成 ``"订单已发货"``），归一交给拼接完成后做一次；
- **推理增量**用 :func:`reasoning_delta`：DeepSeek / Qwen 系走 ``additional_kwargs``，
  Anthropic / OpenAI Responses 系走 ``content`` 里 ``type`` 为 ``reasoning`` / ``thinking``
  的块，两种都要认。推理属于「过程」，与答案分开上报，前端才能折叠。

``usage_counts`` 是 token 用量的唯一解析点：流式只在末片上报，所以调用方应「有值就覆盖、
无值就沿用」；一个字段都没收到时给 ``(0, 0)``，不把缺失当成真的零。
"""

from collections.abc import Mapping

#: 推理块的内容类型：各家 SDK 的叫法不一致，两种都要认
_REASONING_BLOCK_TYPES: tuple[str, ...] = ("reasoning", "thinking")


def _block_texts(content: object) -> list[str]:
    """内容块列表 → 文本块（按出现顺序，排除推理块与不认识的形状；不做任何归一）。"""
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, Mapping) and block.get("type") not in _REASONING_BLOCK_TYPES:
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return parts


def content_text(content: object) -> str:
    """消息内容 → 纯文本（整条消息用，去首尾空白、排除推理块）。

    Args:
        content: ``BaseMessage.content`` 的原值：字符串或内容块列表。

    Returns:
        str: 拼好的正文；没有可读文本时是空串。
    """
    if isinstance(content, str):
        return content.strip()
    return "\n".join(part.strip() for part in _block_texts(content) if part.strip())


def content_delta(content: object) -> str:
    """消息内容 → **原样**文本增量（流式用，不 strip、排除推理块）。

    Args:
        content: 流式分片的 ``content``：字符串或内容块列表。

    Returns:
        str: 本片的正文增量；纯推理片或空片返回空串。
    """
    if isinstance(content, str):
        return content
    return "".join(_block_texts(content))


def reasoning_delta(message: object) -> str:
    """消息（或流式分块）→ 推理增量文本；没有思考内容时返回空串。

    Args:
        message: 任意 LangChain 消息或分块，只读 ``additional_kwargs`` 与 ``content``。
    """
    extra = getattr(message, "additional_kwargs", None)
    if isinstance(extra, Mapping):
        text = extra.get("reasoning_content")
        if isinstance(text, str) and text:
            return text
    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, Mapping) or block.get("type") not in _REASONING_BLOCK_TYPES:
            continue
        for key in ("text", "reasoning", "thinking"):
            value = block.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
                break
    return "".join(parts)


def usage_counts(message: object) -> tuple[int, int]:
    """单条消息（或流式分片）的 ``(输入, 输出)`` token 数。

    LangChain 已把各家厂商的用量字段统一到 ``usage_metadata``，本函数是全仓唯一的读取点；
    没上报（或不是正整数）时给 0，不把「没收到」猜成一个数。

    Args:
        message: 任意 LangChain 消息或分片，只读 ``usage_metadata``。

    Returns:
        tuple[int, int]: ``(tokens_in, tokens_out)``。
    """
    usage = getattr(message, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        return (0, 0)
    return (_count(usage.get("input_tokens")), _count(usage.get("output_tokens")))


def _count(value: object) -> int:
    """用量字段 → 非负整数（bool 不算数，它不是 token 数）。"""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


__all__ = ["content_delta", "content_text", "reasoning_delta", "usage_counts"]

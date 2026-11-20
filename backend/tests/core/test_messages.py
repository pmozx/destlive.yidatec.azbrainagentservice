"""消息解析（``app.core.messages``）的回归测试。

这层是「模型吐出来的东西怎么读」的唯一实现，守住四条：

1. **正文与增量分开**：整条消息去首尾空白（落库、判空），流式增量原样返回——
   逐片 strip 会把 ``"订单" + " 已发货"`` 拼成 ``"订单已发货"``；
2. **推理块不进正文**：``type`` 为 ``reasoning`` / ``thinking`` 的块只归
   :func:`reasoning_delta`，混进正文就是把思考当答案播给用户；
3. **两种推理形态都认**：DeepSeek / Qwen 走 ``additional_kwargs.reasoning_content``，
   Anthropic / Responses 走内容块；
4. **用量按轮求和**：一轮多条 AI 消息各自上报，只读最后一条会漏掉前面几步。
"""

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage

from app.core.messages import content_delta, content_text, reasoning_delta, usage_totals


def test_content_text_strips_and_joins_blocks() -> None:
    """整条消息：字符串去首尾空白；块列表逐块取文本、按行拼接、丢弃空块。"""
    assert content_text("  答案  ") == "答案"
    assert content_text([{"type": "text", "text": " 第一段 "}, {"type": "text", "text": "第二段"}]) == "第一段\n第二段"
    assert content_text([{"type": "text", "text": "   "}, {"type": "image_url"}]) == ""
    assert content_text(None) == "", "不认识的形状按空内容处理，不抛异常"


def test_reasoning_blocks_never_leak_into_content() -> None:
    """推理块只属于「过程」：正文与增量都必须把它排除，否则思考会混进答案。"""
    content = [
        {"type": "reasoning", "reasoning": "先看订单状态"},
        {"type": "text", "text": "已发货"},
    ]

    assert content_text(content) == "已发货"
    assert content_delta(content) == "已发货"


def test_content_delta_keeps_spacing() -> None:
    """流式增量不 strip：空格属于分片内容，归一只能在拼接完成后做一次。"""
    assert content_delta(" 已发货") == " 已发货"
    assert content_delta("") == ""
    assert content_delta([{"type": "text", "text": "a"}, "b"]) == "ab"


def test_reasoning_delta_reads_both_shapes() -> None:
    """推理内容两种形态都要认：``additional_kwargs``（DeepSeek 系）与内容块（Responses 系）。"""
    deepseek = AIMessage(content="答案", additional_kwargs={"reasoning_content": "先判断意图"})
    blocks = AIMessageChunk(content=[{"type": "thinking", "thinking": "拆解问题"}, {"type": "text", "text": "答"}])

    assert reasoning_delta(deepseek) == "先判断意图"
    assert reasoning_delta(blocks) == "拆解问题"
    assert reasoning_delta(AIMessage(content="只有答案")) == ""
    assert reasoning_delta(object()) == "", "任意对象都不能让本层抛异常"


def test_usage_totals_sums_every_message_of_the_turn() -> None:
    """一轮多条 AI 消息（工具循环）逐条累加；一条都没上报时返回 ``None`` 而不是三个 0。"""
    result = {
        "messages": [
            HumanMessage(content="问题"),
            AIMessage(content="", usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}),
            AIMessage(content="", usage_metadata={"input_tokens": 15, "output_tokens": 5, "total_tokens": 20}),
        ]
    }

    assert usage_totals(result) == {"input_tokens": 25, "output_tokens": 7, "total_tokens": 32}
    assert usage_totals({"messages": [SystemMessage(content="无用量")]}) is None
    assert usage_totals("不是图结果") is None

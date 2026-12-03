"""生成接缝：问答的「模型生成」这一个动作，编排层只通过它拿答案。

输入是一轮问答的全部素材（会话标识 / 业务约束 / 语言 / 历史 / 证据 / 本轮问题 / 模型档案 /
上限），输出要么是收齐的整段答案，要么是「正文 + 思考过程 + 用量」的增量流。**不含检索、
落库、审计**：回答怎么清洗、空回答怎么兜底、用量怎么记、迟到怎么丢，全部留在编排层。

实现只有一个：:class:`AgentAnswerGenerator` —— 生成交给已装配的图，多轮上下文来自
checkpointer；线程累积超过历史字符预算时开新 thread，并用裁剪后的业务历史做本轮种子。
灰度期的直出实现与它的开关已删除，仓库里不再有第二条路径；撤除前应有的契约脚本复测
由人执行（``backend/tests/contract/run_chat_tests.py`` 要起真实服务与库，不进自动化范围）。

三条约束：

1. 本轮消息只由 :mod:`prompt` 拼（证据块 + 本轮问题同一个函数），本层不重排、不裁剪；
2. 一次性出口**不带用量**：非流式的指标口径就是「不返回用量、记 0」
   （见 ``tests/modules/kb/test_chat_metric.py``），带一个没人消费的字段只会误导；
3. 调用失败的报错口径沿用 :mod:`app.core.clients.llm`（上游故障 502 / 空回答 502），
   本层只做「一次调用」与「解析」。
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.config.setting import settings
from app.core.agents import ModelProfile
from app.core.agents.assembly import AgentGraph, get_agent_runtime
from app.core.checkpointer import MAX_THREAD_EPOCHS, thread_id_for_session
from app.core.clients.llm import empty_answer, model_failure
from app.core.exceptions import CustomException
from app.core.messages import content_delta, content_text, reasoning_delta, usage_counts

from .prompt import asked_text, history_messages, history_turns, turn_text
from .schema import ChatEvidence


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """一轮生成的输入：素材给全，实现自己决定怎么拼消息、怎么调模型。

    ``history`` 是**已合规落库**的最近若干轮（``(role, content)``，正序）；``evidences``
    的编号在编排层已定死，实现只按序放进上下文，不重排。``session_id`` 用来派生 thread。
    ``language`` 由本层原样写进本轮状态，由装配层的动态提示词按模板的 ``{{language}}``
    变量渲染进 system——语言口径属于模板发布版，本层不拼第二份。

    ``usage`` 是**仅供观测**的旁路收集器（契约一次性出口的对外口径仍不带用量、指标记 0）：
    实现把本轮模型调用次数 / token / ``finish_reason`` 写进去，供编排层打一条观测日志；
    为 ``None`` 时实现什么都不做，因此老用例与流式路径不受影响。
    """

    session_id: str
    question: str
    prompt_text: str
    language: str
    evidences: Sequence[ChatEvidence]
    history: Sequence[tuple[str, str]]
    profile: ModelProfile
    max_tokens: int | None = None
    usage: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AnswerChunk:
    """一条增量分片：正文增量 + 推理增量 + （可能为 0 的）累计用量。

    ``reasoning`` 是思考型模型的过程输出，与正文分开上报：它属于「过程」，拼进答案会让
    引用校验与二判看到一堆思考文本，前端也需要单独折叠。问答目前不展示思考，但接缝
    必须承诺「不把思考混进正文」。

    用量只在流末尾的那一片里给全，因此消费方应「有值就覆盖、无值就沿用」。
    """

    delta: str = ""
    reasoning: str = ""
    tokens_in: int = 0
    tokens_out: int = 0


class AnswerGenerator(Protocol):
    """生成接缝：一次性拿答案，或按增量流式产出（两种出口共用同一个实现）。"""

    async def answer(self, request: GenerationRequest) -> str:
        """跑一次生成，返回收齐的正文（去首尾空白；空回答按 502 抛）。

        Args:
            request: 本轮素材。

        Returns:
            str: 已去首尾空白的答案正文。
        """

    def stream(self, request: GenerationRequest) -> AsyncIterator[AnswerChunk]:
        """按增量产出（正文 / 思考 / 用量分列）。

        产出的是**未清洗**的原始增量：超时、断连、拼接与引用清洗都由调用方负责。

        Args:
            request: 本轮素材。

        Returns:
            AsyncIterator[AnswerChunk]: 增量分片流。
        """


class AgentAnswerGenerator:
    """智能体实现：把生成交给已装配的图，多轮上下文来自 checkpointer。

    **双真源分工**（ADR-0007）：业务消息表继续是接口真源（#10 历史、引用回查、审计、可见性），
    checkpointer 只承载模型上下文。两者不互相对抗：thread 为空就用业务历史播种，线程超预算
    就开新 thread 重播一份裁剪后的历史——模型永远读到「与业务表一致的那一段」。

    thread 命名与清理共用 ``core.checkpointer.thread_id_for_session``：写得进、清得掉。
    """

    async def answer(self, request: GenerationRequest) -> str:
        """一次性生成：等图跑完，取最后一条有正文的 AI 消息。

        Args:
            request: 本轮素材。

        Returns:
            str: 去首尾空白的答案正文。

        Raises:
            CustomException: 没有可用智能体（503，原样上抛）或上游故障/空回答（502）。
        """
        try:
            graph = self._graph()
            thread_id, payload = await self._prepare(graph, request)
            state = await graph.ainvoke(payload, config=_thread_config(thread_id))
        except CustomException:
            raise  # 没有可用智能体 / 构造期判定不可用：本层可读异常原样上抛
        except Exception as exc:  # noqa: BLE001 图内异常统一成可读的 502
            raise model_failure(exc) from exc
        answer = _last_answer(state)
        if not answer:
            raise empty_answer()
        if request.usage is not None:
            request.usage.update(_collect_usage(state))
        return answer

    async def stream(self, request: GenerationRequest) -> AsyncIterator[AnswerChunk]:
        """流式生成：只接模型吐的增量，工具与图内部消息不上报。

        Args:
            request: 本轮素材。

        Yields:
            AnswerChunk: 每一片的增量（正文未 strip，归一交给拼接完成后做一次）。

        Raises:
            CustomException: 没有可用智能体（503，原样上抛）或上游故障（502）。
        """
        try:
            graph = self._graph()
            thread_id, payload = await self._prepare(graph, request)
            stream = graph.astream(payload, config=_thread_config(thread_id), stream_mode="messages")
            async for chunk, _metadata in stream:
                if not isinstance(chunk, AIMessageChunk):
                    continue
                usage = usage_counts(chunk)
                yield AnswerChunk(
                    delta=content_delta(chunk.content),
                    reasoning=reasoning_delta(chunk),
                    tokens_in=usage[0],
                    tokens_out=usage[1],
                )
        except CustomException:
            raise
        except Exception as exc:  # noqa: BLE001 图内异常统一成可读的 502
            raise model_failure(exc) from exc

    @staticmethod
    def _graph() -> AgentGraph:
        """取默认智能体（装配失败或全批为空时长 503，由 ``agent_for`` 负责说明原因）。"""
        return get_agent_runtime().agent_for()

    async def _prepare(
        self, graph: AgentGraph, request: GenerationRequest
    ) -> tuple[str, dict[str, Any]]:
        """定 thread 并组装本轮输入：空 thread 播种历史，超预算开新 thread。

        Args:
            graph: 已装配的图（需要读状态判断预算）。
            request: 本轮素材。

        Returns:
            ``(thread_id, 初始状态)``：初始状态含本轮消息、业务约束与本轮输出上限。
        """
        thread_id, seed = await self._thread_for(graph, request.session_id, request.history)
        messages = [*seed, HumanMessage(content=turn_text(request.evidences, request.question))]
        payload: dict[str, Any] = {
            "messages": messages,
            "business_prompt": request.prompt_text,
            "language": request.language,
        }
        if request.max_tokens:
            payload["max_tokens"] = request.max_tokens
        return thread_id, payload

    @staticmethod
    async def _thread_for(
        graph: AgentGraph, session_id: str, history: Sequence[tuple[str, str]]
    ) -> tuple[str, list[BaseMessage]]:
        """选 thread：第一条装得下用它，第一条就超预算则开下一条。

        重开的 thread 是连续的，所以从 1 逐个查：遇到空 thread 就用它（并用业务历史播种）；
        遇到装得下的就用它（历史已在 checkpointer 里，不再重复注入）。

        Args:
            graph: 已装配的图。
            session_id: 业务会话 ID。
            history: 落库的最近若干轮（未裁剪）。

        Returns:
            ``(thread_id, 种子消息)``：种子为空表示历史已在线程里。
        """
        budget = max(0, settings.KB_HISTORY_MAX_CHARS)
        for epoch in range(1, MAX_THREAD_EPOCHS + 1):
            thread_id = thread_id_for_session(session_id, epoch)
            used = await _thread_chars(graph, thread_id)
            if used is None:
                # 空线程（首轮 / 内存版重启）：用业务历史播种，保证模型看到的与业务表一致
                return thread_id, history_messages(history_turns(history))
            if used <= budget:
                return thread_id, []
        # 代号用尽仍超预算：复用最后一条，宁可再长也不再开新线程（避免无上限增长）
        return thread_id_for_session(session_id, MAX_THREAD_EPOCHS), []


_generator = AgentAnswerGenerator()


def get_answer_generator() -> AnswerGenerator:
    """当前生效的生成实现（进程级单例）。

    只剩一个实现时这层函数仍然保留：它是测试替换生成侧的唯一接缝——编排层的用例
    用一个假实现验证「一次性与流式两条出口都只依赖接缝」，不必碰图与 checkpointer。

    Returns:
        AnswerGenerator: 进程内唯一的生成实现。
    """
    return _generator


def _thread_config(thread_id: str) -> RunnableConfig:
    """图执行配置：thread_id 就在这里（命名空间留空，一个会话一串 thread）。"""
    return {"configurable": {"thread_id": thread_id}}


async def _thread_chars(graph: AgentGraph, thread_id: str) -> int | None:
    """线程已累积的**对话正文**字符数；空线程返回 ``None``（区别于「有状态但为 0 字」）。

    只算对话本身：AI 回答全文 + human 消息里 ``问题：`` 之后的部分。证据块是每轮独立的
    上下文（上限 ``KB_CONTEXT_MAX_CHARS``），把它计入会让带证据的轮次恒超历史预算。
    用字符而非 token：与 ``KB_HISTORY_MAX_CHARS`` 同一口径，本地也没分词器。
    """
    state = await graph.aget_state(_thread_config(thread_id))
    messages = (state.values or {}).get("messages") or []
    if not messages:
        return None
    total = 0
    for message in messages:
        text = content_text(getattr(message, "content", ""))
        total += len(asked_text(text)) if isinstance(message, HumanMessage) else len(text)
    return total


def _turn_messages(state: Any) -> list[Any]:
    """本轮新增的消息（最后一条 HumanMessage 之后）：不把上一轮的 AI 消息算进本轮用量。"""
    messages = (state or {}).get("messages") or []
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            start = index + 1
            break
    return messages[start:]


def _reasoning_tokens(message: Any) -> int:
    """一条消息的推理 token：取 ``usage_metadata.output_token_details.reasoning``（拿不到算 0）。"""
    usage = getattr(message, "usage_metadata", None)
    if not isinstance(usage, dict):
        return 0
    details = usage.get("output_token_details")
    if not isinstance(details, dict):
        return 0
    value = details.get("reasoning")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _collect_usage(state: Any) -> dict[str, Any]:
    """从本轮图状态提炼观测用量（调用次数 / token / ``finish_reason``）。

    ``retries`` 需靠回调才能分离，单次 ``ainvoke`` 拿不到可靠值：同步预算用 ``wait_for``
    取消整段生成（含客户端内部重试）把最坏墙钟收敛到预算内，并未接管客户端逐次计数，
    故 ``retries`` 固定为 0——它是「未接入调用级回调」的缺省值，不等于「本轮确无重试」。
    """
    turn = [message for message in _turn_messages(state) if isinstance(message, AIMessage)]
    tokens_in = tokens_out = reasoning = 0
    finish_reason: str | None = None
    for message in turn:
        count_in, count_out = usage_counts(message)
        tokens_in += count_in
        tokens_out += count_out
        reasoning += _reasoning_tokens(message)
        meta = getattr(message, "response_metadata", None)
        reason = meta.get("finish_reason") if isinstance(meta, dict) else None
        if isinstance(reason, str) and reason:
            finish_reason = reason
    return {
        "model_calls": len(turn),
        "retries": 0,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "reasoning_tokens": reasoning,
        "finish_reason": finish_reason,
    }


def _last_answer(state: Any) -> str:
    """取本轮最后一条有正文的 AI 消息（走到本轮 user 消息就停，不拿历史当答案）。

    一轮里可能有工具往返，最后一条才是答案；而线程里还躺着上一轮的 AI 消息，
    往回收时必须以本轮 user 消息为界，否则本轮模型没吐字时会静默拿旧回答充数。
    """
    messages = (state or {}).get("messages") or []
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return ""
        if not isinstance(message, AIMessage):
            continue
        text = content_text(message.content)
        if text:
            return text
    return ""


__all__ = [
    "AgentAnswerGenerator",
    "AnswerChunk",
    "AnswerGenerator",
    "GenerationRequest",
    "get_answer_generator",
]

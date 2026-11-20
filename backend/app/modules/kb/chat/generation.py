"""生成接缝：问答的「模型生成」这一个动作，编排层只通过它拿答案。

输入是一轮问答的全部素材（会话标识 / 业务约束 / 语言 / 历史 / 证据 / 本轮问题 / 模型档案 /
上限），输出要么是收齐的整段答案，要么是「正文 + 思考过程 + 用量」的增量流。**不含检索、
落库、审计**：回答怎么清洗、空回答怎么兜底、用量怎么记、迟到怎么丢，全部留在编排层。

两个实现，由 ``KB_ANSWER_AGENT_ENABLE`` 二选一（对调用方不可区分）：

- :class:`AgentAnswerGenerator`（默认）：交给已装配的图，多轮上下文来自 checkpointer；
  线程累积超过历史字符预算时开新 thread，并用裁剪后的业务历史做本轮种子。
- :class:`DirectAnswerGenerator`（回退）：一次模型调用，历史由 ``build_messages`` 拼进
  消息体。保留它只为灰度回退，撤除条件见 spec（契约脚本全绿 + 一轮复测）。

两条实现守同一批约束：

1. 消息正文只由 :mod:`prompt` 拼（证据块 + 本轮问题同一个函数），本层不重排、不裁剪；
2. 一次性出口**不带用量**：非流式的指标口径就是「不返回用量、记 0」
   （见 ``tests/modules/kb/test_chat_metric.py``），带一个没人消费的字段只会误导；
3. 调用失败的报错口径沿用 :mod:`app.core.clients.llm`（上游故障 502 / 空回答 502），
   本层只做「一次调用」与「解析」。
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.config.setting import settings
from app.core.agents import ModelProfile
from app.core.agents.assembly import AgentGraph, get_agent_runtime
from app.core.checkpointer import MAX_THREAD_EPOCHS, thread_id_for_session
from app.core.clients import get_llm_client
from app.core.clients.llm import empty_answer, model_failure
from app.core.exceptions import CustomException
from app.core.messages import content_delta, content_text, reasoning_delta
from app.core.observability import RUN_GENERATE, llm_config

from ..chat_metric.meter import MODE_STREAM, MODE_SYNC
from .prompt import build_messages, history_messages, history_turns, turn_text
from .schema import ChatEvidence


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """一轮生成的输入：素材给全，实现自己决定怎么拼消息、怎么调模型。

    ``history`` 是**已合规落库**的最近若干轮（``(role, content)``，正序）；``evidences``
    的编号在编排层已定死，实现只按序放进上下文，不重排。``session_id`` 只给需要跨轮记忆的
    实现用（智能体据此派生 thread），直出实现不读它。
    """

    session_id: str
    question: str
    prompt_text: str
    language: str
    evidences: Sequence[ChatEvidence]
    history: Sequence[tuple[str, str]]
    profile: ModelProfile
    max_tokens: int | None = None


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


def _messages(request: GenerationRequest) -> list[BaseMessage]:
    """按本轮素材拼消息体（``system(业务约束 + 格式边界) → 历史 → user(证据 + 问题)``）。"""
    return build_messages(
        prompt_text=request.prompt_text,
        language=request.language,
        evidences=request.evidences,
        history=history_turns(request.history),
        question=request.question,
    )


def _overrides(max_tokens: int | None) -> dict[str, Any] | None:
    """请求级 ``max_tokens`` 是三级覆盖的最后一层（配置表默认 < 用途场景 < 本次调用）。"""
    return {"max_tokens": max_tokens} if max_tokens else None


def _config(request: GenerationRequest, mode: str) -> RunnableConfig:
    """模型调用的追踪配置：让模型 run 挂回本轮（关闭追踪时是空 dict，不是 None）。"""
    return llm_config(RUN_GENERATE, mode=mode, evidence_count=len(request.evidences))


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
                usage = getattr(chunk, "usage_metadata", None) or {}
                yield AnswerChunk(
                    delta=content_delta(chunk.content),
                    reasoning=reasoning_delta(chunk),
                    tokens_in=int(usage.get("input_tokens") or 0),
                    tokens_out=int(usage.get("output_tokens") or 0),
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
        payload: dict[str, Any] = {"messages": messages, "business_prompt": request.prompt_text}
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


class DirectAnswerGenerator:
    """直出实现：一次模型调用拿答案（不建图、不带记忆，历史由消息体承载）。"""

    async def answer(self, request: GenerationRequest) -> str:
        """一次性生成：收齐正文，空回答按 502 抛。

        Args:
            request: 本轮素材。

        Returns:
            str: 已去首尾空白的答案正文。

        Raises:
            CustomException: 上游故障（502）或空回答（502）；构造层给出的 503 原样上抛。
        """
        model = self._model(request)
        try:
            message = await model.ainvoke(_messages(request), config=_config(request, MODE_SYNC))
        except CustomException:
            raise  # 未配置 / 构造期判定不可用：本层可读异常原样上抛，别被包成 502
        except Exception as exc:  # noqa: BLE001 上游异常统一成可读的 502
            raise model_failure(exc) from exc
        answer = content_text(message.content)
        if not answer:
            raise empty_answer()
        return answer

    async def stream(self, request: GenerationRequest) -> AsyncIterator[AnswerChunk]:
        """流式生成：逐片解析正文 / 思考 / 用量。

        Args:
            request: 本轮素材。

        Yields:
            AnswerChunk: 每一片的增量（正文未 strip，归一交给拼接完成后做一次）。

        Raises:
            CustomException: 上游故障（502）；构造层给出的 503 原样上抛。
        """
        model = self._model(request)
        try:
            stream = model.astream(_messages(request), config=_config(request, MODE_STREAM))
            async for chunk in stream:
                usage = getattr(chunk, "usage_metadata", None) or {}
                yield AnswerChunk(
                    delta=content_delta(chunk.content),
                    reasoning=reasoning_delta(chunk),
                    tokens_in=int(usage.get("input_tokens") or 0),
                    tokens_out=int(usage.get("output_tokens") or 0),
                )
        except CustomException:
            raise
        except Exception as exc:  # noqa: BLE001 流式故障统一成可读的 502
            raise model_failure(exc) from exc

    @staticmethod
    def _model(request: GenerationRequest) -> BaseChatModel:
        """按档案取模型实例（连接参数与默认参数都在档案里）。"""
        return get_llm_client().chat_model(request.profile, overrides=_overrides(request.max_tokens))


_direct = DirectAnswerGenerator()
_agent = AgentAnswerGenerator()


def get_answer_generator() -> AnswerGenerator:
    """当前生效的生成实现：开关一改就切，两个实例都是进程级单例。

    每次调用都重新读开关（而不是在导入期定下），这样环境变量/配置改完不需要重启进程；
    两条路径的接缝形状一致，编排层不需要知道自己在走哪一个。
    """
    return _agent if settings.KB_ANSWER_AGENT_ENABLE else _direct


def _thread_config(thread_id: str) -> RunnableConfig:
    """图执行配置：thread_id 就在这里（命名空间留空，一个会话一串 thread）。"""
    return {"configurable": {"thread_id": thread_id}}


async def _thread_chars(graph: AgentGraph, thread_id: str) -> int | None:
    """线程已累积的正文字符数；空线程返回 ``None``（区别于「有状态但为 0 字」）。

    用字符而非 token：与 ``KB_HISTORY_MAX_CHARS`` 同一口径，本地也没分词器。
    """
    state = await graph.aget_state(_thread_config(thread_id))
    messages = (getattr(state, "values", None) or {}).get("messages") or []
    if not messages:
        return None
    return sum(len(content_text(getattr(message, "content", ""))) for message in messages)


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
    "DirectAnswerGenerator",
    "GenerationRequest",
    "get_answer_generator",
]

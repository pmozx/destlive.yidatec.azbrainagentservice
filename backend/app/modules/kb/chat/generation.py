"""生成接缝：问答的「模型生成」这一个动作，编排层只通过它拿答案。

输入是一轮问答的全部素材（业务约束 / 语言 / 历史 / 证据 / 本轮问题 / 模型档案 / 上限），
输出要么是收齐的整段答案，要么是「正文 + 思考过程 + 用量」的增量流。**不含检索、落库、
审计**：回答怎么清洗、空回答怎么兜底、用量怎么记、迟到怎么丢，全部留在编排层。

当前唯一实现 :class:`DirectAnswerGenerator` 是「直出」：一次模型调用，历史由 ``build_messages``
拼进消息体。它守三条：

1. 消息体只由 :func:`build_messages` 拼（与实际发给模型的口径同一份），本层不重排、不裁剪；
2. 一次性出口**不带用量**：非流式的指标口径就是「不返回用量、记 0」
   （见 ``tests/modules/kb/test_chat_metric.py``），带一个没人消费的字段只会误导；
3. 调用失败的报错口径沿用 :mod:`app.core.clients.llm`（上游故障 502 / 空回答 502），
   本层只做「一次调用」与「解析」。
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig

from app.core.agents import ModelProfile
from app.core.clients import get_llm_client
from app.core.clients.llm import empty_answer, model_failure
from app.core.exceptions import CustomException
from app.core.messages import content_delta, content_text, reasoning_delta
from app.core.observability import RUN_GENERATE, llm_config

from ..chat_metric.meter import MODE_STREAM, MODE_SYNC
from .prompt import build_messages, history_turns
from .schema import ChatEvidence


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """一轮生成的输入：素材给全，实现自己决定怎么拼消息、怎么调模型。

    ``history`` 是**已合规落库**的最近若干轮（``(role, content)``，正序）；``evidences``
    的编号在编排层已定死，实现只按序放进上下文，不重排。
    """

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


def get_answer_generator() -> AnswerGenerator:
    """当前生效的生成实现（进程级单例，两条出口共用同一个实例）。"""
    return _direct


__all__ = [
    "AnswerChunk",
    "AnswerGenerator",
    "DirectAnswerGenerator",
    "GenerationRequest",
    "get_answer_generator",
]

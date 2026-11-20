"""生成接缝（``kb/chat/generation.py``）的回归测试。

三组断言：

1. **直出实现的解析口径**：消息体按序送进模型、正文去首尾空白、思考增量单列不混进正文、
   用量随末片给出；空回答与上游故障都是可读 502，未配置的 503 不被兜底成 502；
2. **追踪配置**：每次调用都带上一份 ``config``（关闭追踪时是空 dict 而不是 ``None``），
   模型 run 才挂得回本轮；
3. **接缝是真的接缝**：把实现换成假对象后，编排的一次性与流式两条出口都照常跑通——
   这两条出口共用编排，差别只在「怎么把答案交给调用方」。

不连库、不连模型：模型与实现都停在进程外边界。
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, SystemMessage

from app.core.agents import PURPOSE_KB_ANSWER, profile_for
from app.core.exceptions import CustomException
from app.core.observability import RUN_GENERATE
from app.modules.kb.chat import generation as generation_module
from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.generation import (
    AnswerChunk,
    DirectAnswerGenerator,
    GenerationRequest,
)
from app.modules.kb.chat.schema import ChatEvidence
from app.modules.kb.chat.service import KbChatService
from app.modules.kb.chat_metric.meter import MODE_STREAM, MODE_SYNC, TurnMeter

TENANT = "tenant-1"
USER_ID = 7


def _evidence() -> ChatEvidence:
    """一条证据：编号在编排层已定死，接缝只按序放进上下文。"""
    return ChatEvidence(
        index=1,
        resource_type="document",
        resource_id="doc-1",
        publication_id="pub-1",
        record_id="rec-1",
        version_id="1",
        revision=101,
        chunk_id="rec-1:1",
        quote="在服务台提交申请。",
        content="在服务台提交申请，由负责人开通账号。",
        title="开通流程",
        score=0.9,
    )


def _request(*, evidences: tuple[ChatEvidence, ...] = ()) -> GenerationRequest:
    """一轮生成的标准输入（用例只覆盖自己关心的字段）。"""
    return GenerationRequest(
        session_id="s-1",
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        language="zh-CN",
        evidences=evidences,
        history=(("user", "上一轮问题"), ("assistant", "上一轮回答")),
        profile=profile_for(PURPOSE_KB_ANSWER, model="stub-model"),
    )


class _StubModel:
    """桩模型：记录收到的消息与调用参数；一次性返回 ``answer``，流式吐 ``deltas``。"""

    def __init__(
        self,
        answer: str = "  答案  ",
        *,
        deltas: tuple[str, ...] = (),
        reasoning: tuple[str, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.answer = answer
        self.deltas = deltas
        self.reasoning = reasoning
        self.error = error
        self.seen: list[list[BaseMessage]] = []
        self.calls: list[dict[str, Any]] = []

    async def ainvoke(self, messages: list[BaseMessage], **kwargs: Any) -> AIMessage:
        self.seen.append(list(messages))
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        return AIMessage(content=self.answer)

    async def astream(self, messages: list[BaseMessage], **kwargs: Any) -> AsyncIterator[AIMessageChunk]:
        self.seen.append(list(messages))
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        for piece in self.reasoning:  # 思考型模型先吐过程，再吐答案
            yield AIMessageChunk(content="", additional_kwargs={"reasoning_content": piece})
        for delta in self.deltas:
            yield AIMessageChunk(content=delta)
        yield AIMessageChunk(content="", usage_metadata={"input_tokens": 11, "output_tokens": 22, "total_tokens": 33})


def _stub(monkeypatch: pytest.MonkeyPatch, model: _StubModel) -> _StubModel:
    """把「按档案取模型」换成桩：接缝的调用与解析照跑，只是不建真客户端。"""
    monkeypatch.setattr(generation_module, "get_llm_client", lambda: _Client(model))
    return model


class _Client:
    """``LlmClient`` 的最小调用面：只给 ``chat_model``。"""

    def __init__(self, model: _StubModel) -> None:
        self.model = model
        self.overrides: list[Any] = []

    def chat_model(self, profile: Any, *, overrides: Any = None) -> _StubModel:
        self.overrides.append(overrides)
        return self.model


class _UnconfiguredClient:
    """部署缺配置的构造层：取模型时直接给 503，调用面不该发生。"""

    def chat_model(self, profile: Any, *, overrides: Any = None) -> Any:
        raise CustomException(msg="缺少 LLM_BASE_URL", status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


async def test_answer_sends_messages_in_order_and_strips(monkeypatch: pytest.MonkeyPatch) -> None:
    """消息体按「system → 历史 → 本轮」送进模型，正文去掉首尾空白。"""
    model = _stub(monkeypatch, _StubModel())

    answer = await DirectAnswerGenerator().answer(_request(evidences=(_evidence(),)))

    assert answer == "答案", "首尾空白应被清掉"
    roles = [type(message).__name__ for message in model.seen[0]]
    assert roles == ["SystemMessage", "HumanMessage", "AIMessage", "HumanMessage"]
    system = model.seen[0][0]
    assert isinstance(system, SystemMessage)
    # 业务约束在前、格式边界在后；证据与问题在同一条 human 里且位于历史之后
    assert "只依据参考资料回答" in str(system.content)
    assert "【回答要求】" in str(system.content)
    assert "[1] 开通流程" in str(model.seen[0][-1].content)
    assert model.seen[0][-1].content.rstrip().endswith("问题：如何申请 VPN？")


async def test_answer_rejects_empty_and_wraps_upstream_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """空回答是 502，上游异常也归一成 502；构造层的 503 不得被兜底成语义不同的错。"""
    _stub(monkeypatch, _StubModel(answer="   "))
    with pytest.raises(CustomException) as empty:
        await DirectAnswerGenerator().answer(_request())
    assert empty.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert "空内容" in empty.value.msg

    _stub(monkeypatch, _StubModel(error=RuntimeError("connection reset")))
    with pytest.raises(CustomException) as broken:
        await DirectAnswerGenerator().answer(_request())
    assert broken.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert "connection reset" in broken.value.msg

    monkeypatch.setattr(generation_module, "get_llm_client", lambda: _UnconfiguredClient())
    with pytest.raises(CustomException) as unconfigured_exc:
        await DirectAnswerGenerator().answer(_request())
    assert unconfigured_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "LLM_BASE_URL" in unconfigured_exc.value.msg


async def test_stream_keeps_reasoning_apart_and_reports_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """正文增量不 strip、思考增量单列、用量随末片给出（落库 token 统计依赖它）。"""
    _stub(monkeypatch, _StubModel(deltas=("你", " 好"), reasoning=("先看资料", "再答")))

    chunks: list[AnswerChunk] = [chunk async for chunk in DirectAnswerGenerator().stream(_request())]

    assert [chunk.delta for chunk in chunks if chunk.delta] == ["你", " 好"], "增量不 strip，归一留给拼接后"
    assert "".join(chunk.reasoning for chunk in chunks) == "先看资料再答", "推理属于过程，不能混进正文"
    assert (chunks[-1].tokens_in, chunks[-1].tokens_out) == (11, 22)


async def test_model_calls_carry_trace_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """两条调用都带 ``config``：模型 run 挂回本轮、节点名固定，并且不传 ``None``。

    追踪关掉时 ``llm_config`` 给的是空 dict；关掉与打开两种情况下都必须是一个 dict——
    传 ``None`` 会让模型 run 在 trace 里变成孤立根节点。
    """
    model = _stub(monkeypatch, _StubModel(deltas=("好",)))

    await DirectAnswerGenerator().answer(_request(evidences=(_evidence(),)))
    _ = [chunk async for chunk in DirectAnswerGenerator().stream(_request(evidences=(_evidence(),)))]

    configs = [call["config"] for call in model.calls]
    assert all(isinstance(config, dict) for config in configs), "不能给 None"
    assert [config.get("run_name") for config in configs] == [RUN_GENERATE, RUN_GENERATE]
    assert [config.get("metadata", {}).get("mode") for config in configs] == [MODE_SYNC, MODE_STREAM]
    assert all(config.get("metadata", {}).get("evidence_count") == 1 for config in configs)


class _EchoGenerator:
    """接缝的假实现：一次性返回固定正文，流式吐两片（用于验证编排只依赖接缝）。"""

    async def answer(self, request: GenerationRequest) -> str:
        return "按 [1] 办理。"

    async def stream(self, request: GenerationRequest) -> AsyncIterator[AnswerChunk]:
        yield AnswerChunk(delta="按 [1] ")
        yield AnswerChunk(delta="办理。", tokens_in=3, tokens_out=4)


def _meter() -> TurnMeter:
    """指标对象的空壳：本轮不落库，只验证编排与接缝的接线。"""
    return TurnMeter(session_id="s-1", tenant_id=TENANT, user_id=USER_ID, mode=MODE_SYNC, model="stub-model")


async def test_orchestration_runs_on_a_fake_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    """换成假实现后，编排的一次性与流式两条出口都跑通——接缝不是摆设。"""
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _EchoGenerator())
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    answer = await service._generate(
        session_id="s-1",
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        language="zh-CN",
        evidences=[_evidence()],
        history=(),
        max_tokens=None,
        meter=_meter(),
        profile=profile_for(PURPOSE_KB_ANSWER, model="stub-model"),
    )
    assert answer == "按 [1] 办理。"

    parts: list[str] = []
    frames = [
        frame
        async for frame in service._delta_frames(
            session_id="s-1",
            question="如何申请 VPN？",
            prompt_text="只依据参考资料回答。",
            language="zh-CN",
            evidences=[_evidence()],
            history=(),
            max_tokens=None,
            deadline=float("inf"),
            is_disconnected=None,
            parts=parts,
            meter=_meter(),
            profile=profile_for(PURPOSE_KB_ANSWER, model="stub-model"),
        )
    ]
    assert [frame["data"]["text"] for frame in frames] == ["按 [1] ", "办理。"]
    assert [frame["data"]["seq"] for frame in frames] == [1, 2]
    assert "".join(parts) == "按 [1] 办理。"

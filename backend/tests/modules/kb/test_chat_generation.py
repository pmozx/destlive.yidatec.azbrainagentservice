"""生成接缝（``kb/chat/generation.py``）的回归测试。

五组断言：

1. **thread 与会话一一对应**：首轮用会话 ID 命名 thread，空线程用业务历史播种
   （内存版重启后模型仍能接着答，且模型看到的与业务表一致）；
2. **超预算开新 thread**：线程累积的**对话正文**超过 ``KB_HISTORY_MAX_CHARS`` 就换 ``:2``，
   并把裁剪后的历史作为本轮种子——证据块是每轮独立上下文，不计入这个预算；
3. **失败口径不变**：没有可用智能体原样 503（不新增契约错误码）、图内异常与空回答都是 502；
4. **流式解析口径**：正文增量不 strip、思考增量单列、用量随末片给出；
5. **接缝是真的接缝**：把实现换成假对象后，编排的一次性与流式两条出口都照常跑通。

不连库、不建真图：替身停在「已装配的图」这一个进程外边界。
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.config.setting import settings
from app.core.agents import PURPOSE_KB_ANSWER, build_profile
from app.core.exceptions import CustomException
from app.modules.kb.chat import generation as generation_module
from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.generation import (
    AgentAnswerGenerator,
    AnswerChunk,
    GenerationRequest,
)
from app.modules.kb.chat.schema import ChatEvidence
from app.modules.kb.chat.service import KbChatService
from app.modules.kb.chat.turn import TurnSnapshot, TurnSteps
from app.modules.kb.chat_metric.meter import MODE_SYNC, TurnMeter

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


def _request(*, session_id: str = "s-1", max_tokens: int | None = 512) -> GenerationRequest:
    """一轮生成的标准输入（用例只覆盖自己关心的字段）。"""
    return GenerationRequest(
        session_id=session_id,
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        language="zh-CN",
        evidences=(_evidence(),),
        history=(("user", "上一轮问题"), ("assistant", "上一轮回答")),
        profile=build_profile(PURPOSE_KB_ANSWER, key="stub-model", model="stub-model"),
        max_tokens=max_tokens,
    )


class _State:
    """``aget_state`` 的返回值：只需要 ``values.messages``。"""

    def __init__(self, messages: list[Any]) -> None:
        self.values = {"messages": messages}


class _FakeGraph:
    """已装配图的最小替身：按 thread 存消息，记录每次调用的输入与配置。"""

    def __init__(
        self,
        *,
        answer: str = "  答案  ",
        deltas: tuple[str, ...] = (),
        reasoning: tuple[str, ...] = (),
        error: Exception | None = None,
        threads: dict[str, list[Any]] | None = None,
    ) -> None:
        self.answer = answer
        self.deltas = deltas
        self.reasoning = reasoning
        self.error = error
        self.threads = threads or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def aget_state(self, config: dict[str, Any]) -> _State:
        return _State(self.threads.get(config["configurable"]["thread_id"], []))

    async def ainvoke(self, data: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
        thread_id = (config or {})["configurable"]["thread_id"]
        self.calls.append((thread_id, data))
        if self.error is not None:
            raise self.error
        stored = self.threads.setdefault(thread_id, [])
        stored.extend(data["messages"])
        stored.append(AIMessage(content=self.answer))
        return {"messages": list(stored)}

    async def astream(
        self,
        data: dict[str, Any],
        config: dict[str, Any] | None = None,
        *,
        stream_mode: str = "messages",
    ) -> AsyncIterator[tuple[Any, dict[str, Any]]]:
        thread_id = (config or {})["configurable"]["thread_id"]
        self.calls.append((thread_id, data))
        if self.error is not None:
            raise self.error
        self.threads.setdefault(thread_id, []).extend(data["messages"])
        for piece in self.reasoning:  # 思考型模型先吐过程，再吐答案
            yield AIMessageChunk(content="", additional_kwargs={"reasoning_content": piece}), {}
        for delta in self.deltas:
            yield AIMessageChunk(content=delta), {}
        yield AIMessageChunk(content="", usage_metadata={"input_tokens": 11, "output_tokens": 22, "total_tokens": 33}), {}


class _FakeRuntime:
    """``AgentRuntime`` 的最小调用面：只给 ``agent_for``。"""

    def __init__(self, graph: Any = None, *, error: Exception | None = None) -> None:
        self.graph = graph
        self.error = error

    def agent_for(self, key: str | None = None) -> Any:
        if self.error is not None:
            raise self.error
        return self.graph


def _use(monkeypatch: pytest.MonkeyPatch, graph: _FakeGraph | None = None, **kwargs: Any) -> _FakeRuntime:
    """把「取已装配的智能体」换成替身：本层照跑，只是不碰装配与 checkpointer。"""
    runtime = _FakeRuntime(graph, **kwargs)
    monkeypatch.setattr(generation_module, "get_agent_runtime", lambda: runtime)
    return runtime


async def test_answer_uses_session_thread_and_seeds_empty_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首轮用会话 ID 命名 thread；空线程用业务历史播种，并把本轮约束与上限写进初始状态。"""
    graph = _FakeGraph()
    _use(monkeypatch, graph)

    answer = await AgentAnswerGenerator().answer(_request())

    assert answer == "答案", "取的是最后一条 AI 消息，且去首尾空白"
    thread_id, payload = graph.calls[0]
    assert thread_id == "s-1", "thread_id 由会话 ID 派生"
    roles = [type(message).__name__ for message in payload["messages"]]
    assert roles == ["HumanMessage", "AIMessage", "HumanMessage"], "历史播种在前，本轮问题在最后"
    last = payload["messages"][-1]
    assert isinstance(last, HumanMessage)
    assert "[1] 开通流程" in last.content
    assert last.content.rstrip().endswith("问题：如何申请 VPN？")
    assert payload["business_prompt"] == "只依据参考资料回答。"
    assert payload["language"] == "zh-CN", "契约 #14 的语言要进本轮状态，由模板的 {{language}} 渲染"
    assert payload["max_tokens"] == 512, "契约必填的输出上限必须传进图里"


async def test_existing_thread_does_not_repeat_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """线程里已有上下文时只送本轮问题：历史来自 checkpointer，不再重复注入一遍。"""
    graph = _FakeGraph(threads={"s-1": [HumanMessage(content="旧问题"), AIMessage(content="旧回答")]})
    _use(monkeypatch, graph)

    await AgentAnswerGenerator().answer(_request())

    _thread_id, payload = graph.calls[0]
    assert len(payload["messages"]) == 1, "只送本轮 user 消息"
    assert isinstance(payload["messages"][0], HumanMessage)


async def test_over_budget_thread_opens_next_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    """线程累积超过历史字符预算：开 ``:2`` 并把裁剪后的历史作为本轮种子。"""
    monkeypatch.setattr(settings, "KB_HISTORY_MAX_CHARS", 10)
    graph = _FakeGraph(threads={"s-1": [HumanMessage(content="很长的旧上下文" * 20)]})
    _use(monkeypatch, graph)

    await AgentAnswerGenerator().answer(_request())

    thread_id, payload = graph.calls[0]
    assert thread_id == "s-1:2", "超预算就换下一条 thread，而不是让历史挤掉本轮证据"
    assert [type(message).__name__ for message in payload["messages"]] == [
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
    ], "新线程从业务历史重新播种"


async def test_evidence_block_does_not_count_against_history_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """证据块不算历史：带长参考资料的一轮仍留在原 thread，不会每轮开新 epoch。"""
    monkeypatch.setattr(settings, "KB_HISTORY_MAX_CHARS", 10)
    long_turn = HumanMessage(content="参考资料：\n" + "很长的证据" * 100 + "\n问题：短")
    graph = _FakeGraph(threads={"s-1": [long_turn, AIMessage(content="好")]})
    _use(monkeypatch, graph)

    await AgentAnswerGenerator().answer(_request())

    thread_id, payload = graph.calls[0]
    assert thread_id == "s-1", "只有「问题：」之后的正文与回答计入预算"
    assert len(payload["messages"]) == 1, "线程已装得下，不重播历史"


async def test_failures_keep_the_same_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有可用智能体原样 503；图内异常与空回答都是 502。"""
    _use(monkeypatch, error=CustomException(msg="当前没有可用智能体", status_code=status.HTTP_503_SERVICE_UNAVAILABLE))
    with pytest.raises(CustomException) as missing:
        await AgentAnswerGenerator().answer(_request())
    assert missing.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    _use(monkeypatch, _FakeGraph(error=RuntimeError("connection reset")))
    with pytest.raises(CustomException) as broken:
        await AgentAnswerGenerator().answer(_request())
    assert broken.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert "connection reset" in broken.value.msg

    _use(monkeypatch, _FakeGraph(answer="   "))
    with pytest.raises(CustomException) as empty:
        await AgentAnswerGenerator().answer(_request())
    assert empty.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert "空内容" in empty.value.msg


async def test_stream_keeps_reasoning_apart_and_reports_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """正文增量不 strip、思考增量单列、用量随末片给出（落库 token 统计依赖它）。"""
    graph = _FakeGraph(deltas=("你", " 好"), reasoning=("先看资料", "再答"))
    _use(monkeypatch, graph)

    chunks: list[AnswerChunk] = [chunk async for chunk in AgentAnswerGenerator().stream(_request())]

    assert [chunk.delta for chunk in chunks if chunk.delta] == ["你", " 好"], "增量不 strip，归一留给拼接后"
    assert "".join(chunk.reasoning for chunk in chunks) == "先看资料再答", "推理属于过程，不能混进正文"
    assert (chunks[-1].tokens_in, chunks[-1].tokens_out) == (11, 22)
    thread_id, _payload = graph.calls[0]
    assert thread_id == "s-1"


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


async def test_stream_empty_answer_reports_model_failed_with_error_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式只吐思考/用量、没有正文：按模型失败收尾并记录 error_code，不落库。"""
    saved: list[dict[str, Any]] = []

    async def fake_save(self: TurnMeter, **kwargs: Any) -> None:
        saved.append(kwargs)

    monkeypatch.setattr(TurnMeter, "save", fake_save)

    async def fake_profile() -> Any:
        return build_profile(PURPOSE_KB_ANSWER, key="stub-model", model="stub-model")

    monkeypatch.setattr(chat_service, "_answer_profile", fake_profile)

    class _EmptyStreamGenerator:
        async def answer(self, request: GenerationRequest) -> str:
            raise AssertionError("流式路径不应调用一次性生成 answer()")

        async def stream(self, request: GenerationRequest) -> AsyncIterator[AnswerChunk]:
            yield AnswerChunk(delta="", reasoning="思考耗尽输出预算", tokens_in=1201, tokens_out=1024)

    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _EmptyStreamGenerator())

    async def fake_snapshot(session_id: str) -> TurnSnapshot:
        return TurnSnapshot(status="active", history=())

    async def fake_retrieve(
        question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None
    ) -> list[ChatEvidence]:
        return [_evidence()]

    async def fake_insufficient(
        question: str, evidences: list[ChatEvidence], *, on_model_call: Any = None
    ) -> bool:
        return False

    async def fake_generate(**kwargs: Any) -> str:
        raise AssertionError("流式路径不应调用一次性生成")

    async def fake_persist(**kwargs: Any) -> tuple[str, str]:
        raise AssertionError("空回答不能落库")

    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    def fake_steps() -> TurnSteps:
        return TurnSteps(
            snapshot=fake_snapshot,
            retrieve=fake_retrieve,
            insufficient=fake_insufficient,
            generate=fake_generate,
            stream_answer=service._stream_answer,
            persist=fake_persist,
        )

    monkeypatch.setattr(service, "_steps", fake_steps)

    frames = [
        frame
        async for frame in service.completion_stream(
            session_id="s-1",
            question="如何申请 VPN？",
            prompt_text="只依据参考资料回答。",
            request_id="req-empty",
        )
    ]

    assert "done" not in [frame["event"] for frame in frames]
    error = next(frame["data"] for frame in frames if frame["event"] == "error")
    assert error["code"] == "MODEL_FAILED"
    assert error["retryable"] is True
    assert saved == [{"error_code": "MODEL_FAILED"}]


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
        profile=build_profile(PURPOSE_KB_ANSWER, key="stub-model", model="stub-model"),
    )
    assert answer == "按 [1] 办理。"

    parts: list[str] = []
    deltas = [
        delta
        async for delta in service._stream_answer(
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
            profile=build_profile(PURPOSE_KB_ANSWER, key="stub-model", model="stub-model"),
        )
    ]
    assert [delta.text for delta in deltas] == ["按 [1] ", "办理。"]
    assert [delta.seq for delta in deltas] == [1, 2]
    assert "".join(parts) == "按 [1] 办理。"

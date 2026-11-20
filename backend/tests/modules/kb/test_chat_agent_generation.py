"""智能体生成实现（``AgentAnswerGenerator``）与开关切换的回归测试。

四组断言：

1. **开关两态**：打开走智能体、关闭走直出，切换只改一个布尔配置；
2. **thread 与会话一一对应**：首轮用会话 ID 命名 thread，空线程用业务历史播种
   （内存版重启后模型仍能接着答，且模型看到的与业务表一致）；
3. **超预算开新 thread**：线程累积超过 ``KB_HISTORY_MAX_CHARS`` 就换 ``:2``，并把裁剪后的
   历史作为本轮种子；
4. **失败口径不变**：没有可用智能体原样 503（不新增契约错误码）、图内异常与空回答都是 502。

不连库、不建真图：替身停在「已装配的图」这一个进程外边界。
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.config.setting import settings
from app.core.agents import PURPOSE_KB_ANSWER, profile_for
from app.core.exceptions import CustomException
from app.modules.kb.chat import generation as generation_module
from app.modules.kb.chat.generation import (
    AgentAnswerGenerator,
    AnswerChunk,
    DirectAnswerGenerator,
    GenerationRequest,
    get_answer_generator,
)
from app.modules.kb.chat.schema import ChatEvidence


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
        profile=profile_for(PURPOSE_KB_ANSWER, model="stub-model"),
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
        error: Exception | None = None,
        threads: dict[str, list[Any]] | None = None,
    ) -> None:
        self.answer = answer
        self.deltas = deltas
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


def test_switch_selects_the_implementation(monkeypatch: pytest.MonkeyPatch) -> None:
    """开关打开走智能体、关闭走直出：切换只改一个布尔，不改代码也不改配置表。"""
    monkeypatch.setattr(settings, "KB_ANSWER_AGENT_ENABLE", True)
    assert isinstance(get_answer_generator(), AgentAnswerGenerator)

    monkeypatch.setattr(settings, "KB_ANSWER_AGENT_ENABLE", False)
    assert isinstance(get_answer_generator(), DirectAnswerGenerator)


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


async def test_stream_maps_model_chunks_to_answer_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """流式只接模型增量：正文不 strip、用量随末片给出（落库 token 统计依赖它）。"""
    graph = _FakeGraph(deltas=("你", " 好"))
    _use(monkeypatch, graph)

    chunks: list[AnswerChunk] = [chunk async for chunk in AgentAnswerGenerator().stream(_request())]

    assert [chunk.delta for chunk in chunks if chunk.delta] == ["你", " 好"]
    assert (chunks[-1].tokens_in, chunks[-1].tokens_out) == (11, 22)
    thread_id, _payload = graph.calls[0]
    assert thread_id == "s-1"

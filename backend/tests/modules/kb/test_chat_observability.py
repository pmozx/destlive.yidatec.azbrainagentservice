"""同步问答一轮阶段观测（ticket 01）的回归测试。

观测只有一条对外行为：**每一轮同步问答落一条结构化日志**，能看出各阶段耗时与模型用量；
它不落表、不改任何响应，采集失败也不能影响答案与落库。分两层验：

1. **收集器本身**：字段恒定存在、只吸收非负整数、异常吞掉；
2. **编排接线**：把 DB 与外部调用替换成假对象，跑完整一轮（有证据 / 无证据两条路径各一次），
   断言带 request_id 与 session_id 的完整日志确实打出来了。

不连库：会话快照、检索取证回查、落库、指标落库都停在边界上打桩。
"""

from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.core.agents import PURPOSE_KB_ANSWER, build_profile
from app.modules.kb.chat import generation as generation_module
from app.modules.kb.chat import observability as obs_module
from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.generation import AgentAnswerGenerator, GenerationRequest
from app.modules.kb.chat.observability import TURN_OBSERVE_TAG, ChatTurnObservation
from app.modules.kb.chat.schema import ChatEvidence
from app.modules.kb.chat.service import KbChatService, _Snapshot
from app.modules.kb.chat_metric.meter import MODE_SYNC, TurnMeter

TENANT = "tenant-1"
USER_ID = 7
REQUEST_ID = "req-obs-1"
SESSION_ID = "s-obs"


class _Recorder:
    """替身 logger：按级别存 ``(message, args)``，便于断言观测行内容与数量。"""

    def __init__(self) -> None:
        self.records: list[tuple[str, tuple[Any, ...]]] = []

    def info(self, message: str, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        self.records.append((message, args))

    def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass

    def error(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass

    def observed(self) -> dict[str, Any] | None:
        """取本轮观测字段字典（前缀匹配 ``TURN_OBSERVE_TAG``）；没有则 None。"""
        for message, args in self.records:
            if args and args[0] == TURN_OBSERVE_TAG:
                return args[1]
        return None


def _evidence(score: float = 0.9) -> ChatEvidence:
    """一条证据：编号在编排层已定死，观测与引用都按它来。"""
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
        score=score,
    )


# ── 收集器单元 ──


def test_observation_fields_always_present() -> None:
    """空观测的字段字典也包含全部键（取值可为 0 / None），保证日志形状稳定。"""
    fields = ChatTurnObservation(request_id="r", session_id="s").fields()
    for key in (
        "request_id",
        "session_id",
        "authorize_ms",
        "embed_ms",
        "vector_ms",
        "keyword_ms",
        "fuse_ms",
        "rerank_ms",
        "rerank_skipped",
        "judge_ms",
        "generate_ms",
        "persist_ms",
        "model_calls",
        "retries",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "finish_reason",
        "budget_remaining_ms",
    ):
        assert key in fields, f"缺字段 {key}"
    assert fields["model_calls"] == 0 and fields["finish_reason"] is None


def test_absorb_only_non_negative_ints() -> None:
    """只吸收非负整数：负数、布尔、字符串一律忽略，不把脏数据写进日志。"""
    obs = ChatTurnObservation()
    obs.absorb_retrieval({"authorize_ms": 12, "embed_ms": -5, "vector_ms": "x", "rerank_skipped": True})
    assert obs.authorize_ms == 12
    assert obs.embed_ms is None, "负数不算有效耗时"
    assert obs.vector_ms is None, "非整数忽略"
    assert obs.rerank_skipped is True

    obs.absorb_generation({"model_calls": 3, "input_tokens": True, "output_tokens": 40, "finish_reason": "length"})
    assert obs.model_calls == 3
    assert obs.input_tokens == 0, "bool 不是 token 数"
    assert obs.output_tokens == 40
    assert obs.finish_reason == "length"


def test_log_swallows_collection_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """logger 抛异常也不能外溢：观测是副产物，不能让问答翻车。"""

    class _Boom:
        def info(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sink 挂了")

    monkeypatch.setattr(obs_module, "logger", _Boom())
    obs = ChatTurnObservation(request_id="r", session_id="s")
    obs.log()  # 不抛即通过


# ── 生成侧用量：真实现尽力从图状态取 ──


class _State:
    def __init__(self, messages: list[Any]) -> None:
        self.values = {"messages": messages}


class _FakeGraph:
    """已装配图替身：本轮吐一条带用量与 finish_reason 的 AI 消息。"""

    def __init__(self, ai: AIMessage) -> None:
        self.ai = ai

    async def aget_state(self, config: dict[str, Any]) -> _State:
        return _State([])

    async def ainvoke(self, data: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"messages": [*data["messages"], self.ai]}


def _request(usage: dict[str, Any] | None) -> GenerationRequest:
    return GenerationRequest(
        session_id=SESSION_ID,
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        language="zh-CN",
        evidences=(_evidence(),),
        history=(),
        profile=build_profile(PURPOSE_KB_ANSWER, key="stub", model="stub"),
        usage=usage,
    )


async def test_answer_fills_usage_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    """一次性生成把本轮 token / 调用次数 / finish_reason 回写进 usage 旁路。"""
    ai = AIMessage(
        content="按 [1] 办理。",
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "output_token_details": {"reasoning": 20},
        },
        response_metadata={"finish_reason": "length"},
    )
    monkeypatch.setattr(generation_module, "get_agent_runtime", lambda: _Runtime(_FakeGraph(ai)))
    usage: dict[str, Any] = {}

    await AgentAnswerGenerator().answer(_request(usage))

    assert usage["model_calls"] == 1
    assert usage["input_tokens"] == 100
    assert usage["output_tokens"] == 50
    assert usage["reasoning_tokens"] == 20
    assert usage["finish_reason"] == "length"


async def test_answer_without_collector_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """没给 usage 时行为与改动前一致：返回纯文本，不报错。"""
    ai = AIMessage(content="答案", response_metadata={"finish_reason": "stop"})
    monkeypatch.setattr(generation_module, "get_agent_runtime", lambda: _Runtime(_FakeGraph(ai)))

    assert await AgentAnswerGenerator().answer(_request(None)) == "答案"


class _Runtime:
    def __init__(self, graph: Any) -> None:
        self.graph = graph

    def agent_for(self, key: str | None = None) -> Any:
        return self.graph


# ── 编排接线：整轮日志（有证据 / 无证据） ──


async def _fake_profile() -> Any:
    return build_profile(PURPOSE_KB_ANSWER, key="stub", model="stub")


class _FakeGenerator:
    def __init__(self, text: str) -> None:
        self._text = text

    async def answer(self, request: GenerationRequest) -> str:
        if request.usage is not None:
            request.usage.update(
                model_calls=3, retries=0, input_tokens=1200, output_tokens=640, reasoning_tokens=300,
                finish_reason="length",
            )
        return self._text

    def stream(self, request: GenerationRequest) -> Any:
        raise AssertionError("一次性问答不应走 stream")


def _wire(monkeypatch: pytest.MonkeyPatch, recorder: _Recorder, *, evidences: list[ChatEvidence]) -> None:
    """把一轮同步问答的外部边界全部换成假对象，只留编排与观测的接线为真。"""
    monkeypatch.setattr(chat_service, "_answer_profile", _fake_profile)
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _FakeGenerator("按 [1] 办理。"))
    monkeypatch.setattr(obs_module, "logger", recorder)

    async def _snapshot(self: KbChatService, session_id: str) -> _Snapshot:
        return _Snapshot(status="active", history=())

    async def _retrieve(self: KbChatService, question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None):  # noqa: ANN202
        if timing is not None:
            timing.update(authorize_ms=5, embed_ms=8, vector_ms=20, keyword_ms=6, fuse_ms=1, rerank_ms=30, rerank_skipped=False)
        meter.evidences([e.score for e in evidences])
        meter.retrieve_ms = 70
        return list(evidences)

    async def _insufficient(self: KbChatService, question: str, evidences: Any, **_kwargs: Any) -> bool:
        return False

    async def _persist(self: KbChatService, **kwargs: Any) -> tuple[str, str]:
        return ("u-1", "a-1")

    async def _save(self: TurnMeter, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(KbChatService, "_snapshot", _snapshot)
    monkeypatch.setattr(KbChatService, "_retrieve", _retrieve)
    monkeypatch.setattr(KbChatService, "_insufficient", _insufficient)
    monkeypatch.setattr(KbChatService, "_persist", _persist)
    monkeypatch.setattr(TurnMeter, "save", _save)


async def test_completion_logs_full_turn_with_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """有证据轮：一条日志带齐请求/会话标识、各阶段非负耗时与模型用量。"""
    recorder = _Recorder()
    _wire(monkeypatch, recorder, evidences=[_evidence()])
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    turn = await service.completion(
        session_id=SESSION_ID,
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        request_id=REQUEST_ID,
    )

    fields = recorder.observed()
    assert fields is not None, "有证据轮必须打一条观测日志"
    assert fields["request_id"] == REQUEST_ID and fields["session_id"] == SESSION_ID
    for key in ("authorize_ms", "embed_ms", "vector_ms", "keyword_ms", "fuse_ms", "rerank_ms"):
        assert isinstance(fields[key], int) and fields[key] >= 0, f"{key} 应为非负整数"
    for key in ("judge_ms", "generate_ms", "persist_ms"):
        assert isinstance(fields[key], int) and fields[key] >= 0, f"{key} 应为非负整数"
    assert fields["model_calls"] == 3
    assert fields["input_tokens"] == 1200 and fields["output_tokens"] == 640
    assert fields["reasoning_tokens"] == 300 and fields["finish_reason"] == "length"
    assert turn.answer == "按 [1] 办理。"


async def test_completion_logs_no_evidence_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """无证据轮：同样打日志，但生成阶段与模型用量保持零 / 缺省。"""
    recorder = _Recorder()
    _wire(monkeypatch, recorder, evidences=[])
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    turn = await service.completion(
        session_id=SESSION_ID,
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        request_id=REQUEST_ID,
    )

    fields = recorder.observed()
    assert fields is not None, "无证据轮也必须打一条观测日志"
    assert fields["request_id"] == REQUEST_ID
    assert turn.no_evidence is True
    assert fields["generate_ms"] is None, "没调模型就没有生成耗时"
    assert fields["model_calls"] == 0 and fields["finish_reason"] is None


async def test_observation_failure_does_not_break_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """日志采集抛异常也不影响答案与落库：本轮照常返回成功结果。"""

    class _Boom:
        def info(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sink 挂了")

        def warning(self, *args: Any, **kwargs: Any) -> None:
            pass

        def error(self, *args: Any, **kwargs: Any) -> None:
            pass

    _wire(monkeypatch, _Recorder(), evidences=[_evidence()])
    monkeypatch.setattr(obs_module, "logger", _Boom())
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    turn = await service.completion(
        session_id=SESSION_ID,
        question="如何申请 VPN？",
        prompt_text="只依据参考资料回答。",
        request_id=REQUEST_ID,
    )
    assert turn.answer == "按 [1] 办理。"
    assert turn.assistant_message_id == "a-1"


def test_meter_is_sync_only_helper() -> None:
    """占位断言：MODE_SYNC 常量存在，观测只挂同步链路（流式另有帧上报）。"""
    assert MODE_SYNC == "sync"

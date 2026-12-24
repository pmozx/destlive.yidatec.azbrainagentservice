"""一轮问答编排（turn.py）：事件序列、拒答、二判、预算与引用投影的纯桩回归。

不连库、不建真图：快照 / 检索 / 二判 / 生成 / 流式生成 / 落库全部是假协作者，
只验证 ``run_turn`` 这一份编排本身（两个出口的 adapter 接线由各自集成用例覆盖）。
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status

from app.core.agents import PURPOSE_KB_ANSWER, build_profile
from app.core.exceptions import CustomException
from app.modules.kb.chat import observability as obs_module
from app.modules.kb.chat.observability import TURN_OBSERVE_TAG, ChatTurnObservation
from app.modules.kb.chat.schema import (
    FINISH_NO_EVIDENCE,
    FINISH_STOP,
    NO_EVIDENCE_ANSWER,
    ChatEvidence,
)
from app.modules.kb.chat.turn import (
    AnswerReady,
    Completed,
    Delta,
    Generating,
    Heartbeat,
    Retrieving,
    Retrieved,
    TurnOptions,
    TurnRequest,
    TurnSnapshot,
    TurnSteps,
    run_turn,
)
from app.modules.kb.chat_metric.meter import MODE_STREAM, MODE_SYNC, TurnMeter

TENANT = "tenant-1"
USER_ID = 7
SESSION_ID = "s-turn"


def _profile() -> Any:
    """本轮模型档案：只需要 ``label``（指标与生成共用）。"""
    return build_profile(PURPOSE_KB_ANSWER, key="stub", model="stub")


def _evidence(index: int = 1) -> ChatEvidence:
    """一条证据：正文含 ``[1]`` 可引用。"""
    return ChatEvidence(
        index=index,
        resource_type="document",
        resource_id=f"doc-{index}",
        publication_id=f"pub-{index}",
        record_id=f"rec-{index}",
        version_id="1",
        revision=101,
        chunk_id=f"rec-{index}:1",
        quote="在服务台提交申请。",
        content="在服务台提交申请，由负责人开通账号。",
        title="开通流程",
        score=0.9,
    )


def _request() -> TurnRequest:
    """默认轮次输入。"""
    return TurnRequest(session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。")


def _meter(mode: str = MODE_SYNC) -> TurnMeter:
    """只用于累加的指标对象；落库已被 ``save_calls`` 夹具换成记账。"""
    return TurnMeter(session_id=SESSION_ID, tenant_id=TENANT, user_id=USER_ID, mode=mode)


class _ObsRecorder:
    """替身 logger：只收集同步观测行。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def info(self, message: str, *args: Any, **kwargs: Any) -> None:
        if len(args) >= 2 and args[0] == TURN_OBSERVE_TAG:
            self.rows.append(args[1])

    def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass

    def error(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass


class _Steps:
    """假协作者束：记录调用顺序，按配置返回证据 / 二判结论 / 生成文本 / 增量。"""

    def __init__(
        self,
        *,
        evidences: list[ChatEvidence],
        insufficient: bool = False,
        on_judge_call: bool = False,
        answer: str = "按 [1] 办理。",
        deltas: tuple[str, ...] = ("按 [1] ", "办理。"),
        retrieve_delay: float = 0.0,
    ) -> None:
        self.evidences = evidences
        self.insufficient = insufficient
        self.on_judge_call = on_judge_call
        self.answer = answer
        self.deltas = deltas
        self.retrieve_delay = retrieve_delay
        self.retrieve_cancelled = False
        self.calls: list[str] = []
        self.persist_kwargs: list[dict[str, Any]] = []

    def steps(self) -> TurnSteps:
        """绑定成核心要的协作者束。"""
        return TurnSteps(
            snapshot=self.snapshot,
            retrieve=self.retrieve,
            insufficient=self.judge,
            generate=self.generate,
            stream_answer=self.stream_answer,
            persist=self.persist,
        )

    async def snapshot(self, session_id: str) -> TurnSnapshot:
        self.calls.append("snapshot")
        return TurnSnapshot(status="active", history=(("user", "旧问题"),))

    async def retrieve(
        self, question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None
    ) -> list[ChatEvidence]:
        self.calls.append("retrieve")
        if self.retrieve_delay:
            try:
                await asyncio.sleep(self.retrieve_delay)
            except asyncio.CancelledError:
                self.retrieve_cancelled = True
                raise
        if timing is not None:
            timing.update(authorize_ms=1, rerank_skipped=True)
        meter.evidences([item.score for item in self.evidences])
        return list(self.evidences)

    async def judge(
        self, question: str, evidences: list[ChatEvidence], *, on_model_call: Any = None
    ) -> bool:
        self.calls.append("judge")
        if self.on_judge_call and on_model_call is not None:
            on_model_call()
        return self.insufficient

    async def generate(self, **kwargs: Any) -> str:
        self.calls.append("generate")
        usage = kwargs.get("usage")
        if usage is not None:
            usage.update(model_calls=1, input_tokens=10, output_tokens=20, finish_reason="stop")
        return self.answer

    async def stream_answer(self, **kwargs: Any) -> AsyncIterator[Delta]:
        self.calls.append("stream_answer")
        parts: list[str] = kwargs["parts"]
        for seq, text in enumerate(self.deltas, start=1):
            parts.append(text)
            yield Delta(seq=seq, text=text)

    async def persist(self, **kwargs: Any) -> tuple[str, str]:
        self.calls.append("persist")
        self.persist_kwargs.append(kwargs)
        return "u-1", "a-1"


@pytest.fixture
def save_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """把 ``TurnMeter.save`` 换成记账，避免用例连库。"""
    calls: list[dict[str, Any]] = []

    async def _save(self: TurnMeter, **kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(TurnMeter, "save", _save)
    return calls


async def _run(steps: _Steps, options: TurnOptions) -> list[Any]:
    """收集一轮问答产出的全部事件。"""
    return [
        event
        async for event in run_turn(
            _request(),
            profile=_profile(),
            steps=steps.steps(),
            options=options,
        )
    ]


async def test_streaming_turn_emits_progress_deltas_and_projects_citations(
    save_calls: list[dict[str, Any]],
) -> None:
    """流式有证据轮：阶段 → 增量 → 答案就绪（落库前）→ 落库与指标 → 完成。"""
    steps = _Steps(evidences=[_evidence()])
    events = await _run(
        steps,
        TurnOptions(meter=_meter(MODE_STREAM), budget_seconds=10.0, streaming=True),
    )

    assert [type(event) for event in events] == [
        Retrieving,
        Retrieved,
        Generating,
        Delta,
        Delta,
        AnswerReady,
        Completed,
    ]
    assert events[1].hit_count == 1
    assert [(event.seq, event.text) for event in events if isinstance(event, Delta)] == [
        (1, "按 [1] "),
        (2, "办理。"),
    ]
    ready = events[5]
    assert ready.answer == "按 [1] 办理。"
    assert ready.used == (1,)
    assert ready.no_evidence is False and ready.finish_reason == FINISH_STOP
    assert [item["index"] for item in ready.citations] == [1]

    completed = events[-1]
    turn = completed.outcome.turn
    assert turn.answer == "按 [1] 办理。"
    assert turn.user_message_id == "u-1" and turn.assistant_message_id == "a-1"
    assert turn.no_evidence is False and turn.finish_reason == FINISH_STOP
    assert completed.outcome.used == (1,)
    assert [snapshot["record_id"] for snapshot in turn.source_snapshots] == ["rec-1"]
    assert save_calls == [{"no_evidence": False, "finish_reason": FINISH_STOP}]
    assert steps.calls == ["snapshot", "retrieve", "judge", "stream_answer", "persist"]


async def test_no_evidence_emits_refusal_without_calling_generator(
    save_calls: list[dict[str, Any]],
) -> None:
    """无证据轮：跳过生成阶段，一条拒答增量 + 空引用的答案就绪，照样落库。"""
    steps = _Steps(evidences=[])
    events = await _run(
        steps,
        TurnOptions(meter=_meter(MODE_STREAM), budget_seconds=10.0, streaming=True),
    )

    assert [type(event) for event in events] == [
        Retrieving,
        Retrieved,
        Delta,
        AnswerReady,
        Completed,
    ]
    assert events[1].hit_count == 0
    assert events[2] == Delta(seq=1, text=NO_EVIDENCE_ANSWER)
    ready = events[3]
    assert ready.answer == NO_EVIDENCE_ANSWER
    assert ready.citations == () and ready.used == ()
    assert ready.no_evidence is True and ready.finish_reason == FINISH_NO_EVIDENCE
    assert "generate" not in steps.calls and "stream_answer" not in steps.calls
    assert steps.persist_kwargs[0]["evidences"] == []
    assert save_calls == [{"no_evidence": True, "finish_reason": FINISH_NO_EVIDENCE}]


async def test_judge_rejection_goes_to_refusal_and_counts_model_call(
    save_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """二判判为资料不足：转拒答、不调生成，二判的模型调用仍计入观测。"""
    recorder = _ObsRecorder()
    monkeypatch.setattr(obs_module, "logger", recorder)
    observation = ChatTurnObservation(request_id="req-judge", session_id=SESSION_ID)
    steps = _Steps(evidences=[_evidence()], insufficient=True, on_judge_call=True)
    events = await _run(
        steps,
        TurnOptions(
            meter=_meter(MODE_SYNC),
            budget_seconds=10.0,
            streaming=False,
            observation=observation,
        ),
    )

    assert [type(event) for event in events] == [
        Retrieving,
        Retrieved,
        Delta,
        AnswerReady,
        Completed,
    ]
    assert events[2].text == NO_EVIDENCE_ANSWER
    assert "generate" not in steps.calls
    assert save_calls == [{"no_evidence": True, "finish_reason": FINISH_NO_EVIDENCE}]
    assert len(recorder.rows) == 1
    fields = recorder.rows[0]
    assert fields["request_id"] == "req-judge"
    assert fields["model_calls"] == 1, "二判一次模型调用要计入本轮（判后拒答不显示 0）"
    assert fields["generate_ms"] is None
    assert isinstance(fields["judge_ms"], int) and fields["judge_ms"] >= 0


@pytest.mark.parametrize("deltas", [(), ("   ", "\n")])
async def test_streaming_empty_answer_is_model_failure(
    save_calls: list[dict[str, Any]],
    deltas: tuple[str, ...],
) -> None:
    """流式模型没吐正文（含只吐空白）：按模型失败处理，不伪装成无证据拒答，也不落库。"""
    steps = _Steps(evidences=[_evidence()], deltas=deltas)
    with pytest.raises(CustomException) as exc_info:
        await _run(
            steps,
            TurnOptions(meter=_meter(MODE_STREAM), budget_seconds=10.0, streaming=True),
        )

    assert exc_info.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert "空内容" in exc_info.value.msg
    assert "persist" not in steps.calls
    assert save_calls == []


async def test_zero_budget_stops_before_retrieve(
    save_calls: list[dict[str, Any]],
) -> None:
    """预算为 0：不再发起检索，直接以超时结束且不落库、不写指标。"""
    steps = _Steps(evidences=[_evidence()])
    events: list[Any] = []
    with pytest.raises(TimeoutError):
        async for event in run_turn(
            _request(),
            profile=_profile(),
            steps=steps.steps(),
            options=TurnOptions(meter=_meter(MODE_STREAM), budget_seconds=0.0, streaming=True),
        ):
            events.append(event)

    assert events == [Retrieving()]
    assert "retrieve" not in steps.calls and "persist" not in steps.calls
    assert save_calls == []


async def test_heartbeat_and_budget_apply_to_stream_retrieve(
    save_calls: list[dict[str, Any]],
) -> None:
    """流式检索：等待期发心跳，超预算取消在途检索且不落库。"""
    steps = _Steps(evidences=[], retrieve_delay=30.0)
    events: list[Any] = []
    with pytest.raises(TimeoutError):
        async for event in run_turn(
            _request(),
            profile=_profile(),
            steps=steps.steps(),
            options=TurnOptions(
                meter=_meter(MODE_STREAM),
                budget_seconds=0.05,
                streaming=True,
                heartbeat_interval=0.01,
            ),
        ):
            events.append(event)

    assert isinstance(events[0], Retrieving)
    assert any(isinstance(event, Heartbeat) for event in events)
    assert steps.retrieve_cancelled is True
    assert "persist" not in steps.calls
    assert save_calls == []


async def test_batch_turn_projects_only_used_citations_and_absorbs_usage(
    save_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一次性出口：无增量事件，只投影被引用条目的引用（来源快照仍覆盖全部证据）。"""
    recorder = _ObsRecorder()
    monkeypatch.setattr(obs_module, "logger", recorder)
    observation = ChatTurnObservation(request_id="req-batch", session_id=SESSION_ID)
    steps = _Steps(evidences=[_evidence(1), _evidence(2)], answer="按 [2] 办理。")
    events = await _run(
        steps,
        TurnOptions(
            meter=_meter(MODE_SYNC),
            budget_seconds=10.0,
            streaming=False,
            observation=observation,
        ),
    )

    assert [type(event) for event in events] == [
        Retrieving,
        Retrieved,
        Generating,
        AnswerReady,
        Completed,
    ]
    ready = events[3]
    assert ready.used == (2,)
    assert [item["index"] for item in ready.citations] == [2]
    assert len(events[-1].outcome.turn.source_snapshots) == 2
    assert "stream_answer" not in steps.calls
    assert steps.calls == ["snapshot", "retrieve", "judge", "generate", "persist"]

    fields = recorder.rows[0]
    assert fields["input_tokens"] == 10 and fields["output_tokens"] == 20
    assert fields["finish_reason"] == "stop"
    assert fields["authorize_ms"] == 1 and fields["rerank_skipped"] is True
    for key in ("judge_ms", "generate_ms", "persist_ms"):
        assert isinstance(fields[key], int) and fields[key] >= 0
    assert isinstance(fields["budget_remaining_ms"], int) and fields["budget_remaining_ms"] >= 0
    assert save_calls == [{"no_evidence": False, "finish_reason": FINISH_STOP}]


async def test_streaming_turn_sanitizes_invalid_citations_before_ready(
    save_calls: list[dict[str, Any]],
) -> None:
    """流式生成完才清洗：越界编号摘除、invalid_citations 计数，终稿与 done 一致。"""
    steps = _Steps(evidences=[_evidence()], deltas=("按 [9] 办理。",))
    meter = _meter(MODE_STREAM)
    events = await _run(
        steps,
        TurnOptions(meter=meter, budget_seconds=10.0, streaming=True),
    )

    ready = next(event for event in events if isinstance(event, AnswerReady))
    assert ready.answer == "按 办理。"
    assert ready.used == ()
    assert ready.citations == ()
    assert ready.no_evidence is False and ready.finish_reason == FINISH_STOP
    assert meter.invalid_citations == 1
    completed = events[-1]
    assert completed.outcome.turn.answer == "按 办理。"
    assert completed.outcome.used == ()
    assert save_calls == [{"no_evidence": False, "finish_reason": FINISH_STOP}]

"""同步问答整轮预算与重试收敛（ticket 02）的回归测试。

预算只改**编排层的收敛行为**，不动契约：慢检索 / 慢生成都要在「预算 + 少量余量」内以
:class:`TimeoutError` 结束（上层转既有内部错误），在途调用被取消、不落半条消息；预算充足
时答案、引用、状态与改动前一致。外部边界（快照、检索、判定、生成、落库、指标）全部打桩，
不连库、不建真图。
"""

import asyncio
from time import perf_counter
from typing import Any

import pytest

from app.config.setting import settings
from app.core.agents import PURPOSE_KB_ANSWER, build_profile
from app.modules.kb.chat import observability as obs_module
from app.modules.kb.chat import service as chat_service
from app.modules.kb.chat.generation import GenerationRequest
from app.modules.kb.chat.schema import ChatEvidence
from app.modules.kb.chat.service import KbChatService, _Snapshot
from app.modules.kb.chat_metric.meter import MODE_SYNC, TurnMeter

TENANT = "tenant-1"
USER_ID = 7
SESSION_ID = "s-budget"
REQUEST_ID = "req-budget-1"


def _evidence() -> ChatEvidence:
    """一条证据：足够触发「有证据 → 生成」分支（``KB_GRADE_MIN_CHUNKS`` 默认 1）。"""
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


class _Recorder:
    """替身 logger：只关心观测行的预算余量字段。"""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def info(self, message: str, *args: Any, **kwargs: Any) -> None:
        if args and args[0] == obs_module.TURN_OBSERVE_TAG:
            self.records.append(args[1])

    def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass

    def error(self, message: str, *args: Any, **kwargs: Any) -> None:
        pass

    def observed(self) -> dict[str, Any] | None:
        return self.records[-1] if self.records else None


async def _fake_profile() -> Any:
    return build_profile(PURPOSE_KB_ANSWER, key="stub", model="stub")


class _InstantGenerator:
    """秒回的生成实现：填一点 usage，只用于「预算充足」路径。"""

    def __init__(self, text: str) -> None:
        self._text = text

    async def answer(self, request: GenerationRequest) -> str:
        if request.usage is not None:
            request.usage.update(model_calls=1, output_tokens=20, finish_reason="stop")
        return self._text

    def stream(self, request: GenerationRequest) -> Any:  # pragma: no cover
        raise AssertionError("一次性问答不应走 stream")


class _HangingGenerator:
    """会一直挂住的生成实现：记录进入次数与被取消次数，验证在途调用确实被取消。"""

    def __init__(self) -> None:
        self.entered = 0
        self.cancelled = 0

    async def answer(self, request: GenerationRequest) -> str:
        self.entered += 1
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return "不该到达"  # pragma: no cover

    def stream(self, request: GenerationRequest) -> Any:  # pragma: no cover
        raise AssertionError("一次性问答不应走 stream")


def _wire_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _snapshot(self: KbChatService, session_id: str) -> _Snapshot:
        return _Snapshot(status="active", history=())

    monkeypatch.setattr(KbChatService, "_snapshot", _snapshot)


def _wire_instant_retrieve(monkeypatch: pytest.MonkeyPatch, *, evidences: list[ChatEvidence]) -> None:
    async def _retrieve(
        self: KbChatService, question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None
    ) -> list[ChatEvidence]:
        if timing is not None:
            timing.update(authorize_ms=1, embed_ms=1, vector_ms=1, keyword_ms=1, fuse_ms=1, rerank_ms=1)
        meter.evidences([e.score for e in evidences])
        return list(evidences)

    monkeypatch.setattr(KbChatService, "_retrieve", _retrieve)


def _wire_common(monkeypatch: pytest.MonkeyPatch, recorder: _Recorder) -> list[str]:
    """把快照 / 判定 / 落库 / 指标落到桩上，返回 persist 调用标记。"""
    monkeypatch.setattr(chat_service, "_answer_profile", _fake_profile)
    monkeypatch.setattr(obs_module, "logger", recorder)
    _wire_snapshot(monkeypatch)

    async def _insufficient(self: KbChatService, question: str, evidences: Any, **_kwargs: Any) -> bool:
        return False

    persist_calls: list[str] = []

    async def _persist(self: KbChatService, **kwargs: Any) -> tuple[str, str]:
        persist_calls.append("persisted")
        return ("u-1", "a-1")

    async def _save(self: TurnMeter, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(KbChatService, "_insufficient", _insufficient)
    monkeypatch.setattr(KbChatService, "_persist", _persist)
    monkeypatch.setattr(TurnMeter, "save", _save)
    return persist_calls


async def test_budget_sufficient_answer_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """预算充足：答案 / 引用 / 状态与改动前一致，日志带上真实的预算余量。"""
    recorder = _Recorder()
    _wire_common(monkeypatch, recorder)
    _wire_instant_retrieve(monkeypatch, evidences=[_evidence()])
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _InstantGenerator("按 [1] 办理。"))
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 55.0)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    turn = await service.completion(session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。")

    assert turn.answer == "按 [1] 办理。"
    assert turn.no_evidence is False
    assert len(turn.citations) == 1, "预算充足时引用不受影响"
    fields = recorder.observed()
    assert fields is not None
    assert isinstance(fields["budget_remaining_ms"], int) and fields["budget_remaining_ms"] >= 0


async def test_slow_generate_aborts_within_budget_and_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    """慢生成：预算内以超时结束，在途调用被取消（不后台烧 token），且一条消息都不落库。"""
    recorder = _Recorder()
    persist_calls = _wire_common(monkeypatch, recorder)
    _wire_instant_retrieve(monkeypatch, evidences=[_evidence()])
    generator = _HangingGenerator()
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: generator)
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 0.2)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    started = perf_counter()
    with pytest.raises(TimeoutError):
        await service.completion(
            session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。", request_id=REQUEST_ID
        )
    elapsed = perf_counter() - started

    assert elapsed < 0.2 + 1.0, f"应在预算 + 少量余量内结束，实际 {elapsed:.3f}s"
    assert generator.entered == 1
    assert generator.cancelled == 1, "预算耗尽必须取消在途生成调用"
    assert persist_calls == [], "预算中止不得落半条消息"
    fields = recorder.observed()
    assert fields is not None and fields["budget_remaining_ms"] == 0, "中止轮的预算余量应为 0"


async def test_slow_retrieve_aborts_before_generate(monkeypatch: pytest.MonkeyPatch) -> None:
    """慢检索：预算内以超时结束，根本不进入生成，也不落库。"""
    recorder = _Recorder()
    persist_calls = _wire_common(monkeypatch, recorder)
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _HangingGenerator())

    async def _slow_retrieve(
        self: KbChatService, question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None
    ) -> list[ChatEvidence]:
        await asyncio.sleep(30)
        return [_evidence()]  # pragma: no cover

    monkeypatch.setattr(KbChatService, "_retrieve", _slow_retrieve)
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 0.2)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    started = perf_counter()
    with pytest.raises(TimeoutError):
        await service.completion(
            session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。", request_id=REQUEST_ID
        )
    elapsed = perf_counter() - started

    assert elapsed < 0.2 + 1.0, f"检索超预算应在预算内收敛，实际 {elapsed:.3f}s"
    assert persist_calls == []


async def test_zero_budget_does_not_start_new_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """剩余预算不足（≤0）时不再发起新调用：检索一次都不跑，直接以超时结束。"""
    _wire_common(monkeypatch, _Recorder())
    retrieve_calls: list[str] = []

    async def _never_retrieve(
        self: KbChatService, question: str, *, meter: TurnMeter, timing: dict[str, Any] | None = None
    ) -> list[ChatEvidence]:
        retrieve_calls.append("called")
        return []

    monkeypatch.setattr(KbChatService, "_retrieve", _never_retrieve)
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 0.0)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    with pytest.raises(TimeoutError):
        await service.completion(
            session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。", request_id=REQUEST_ID
        )
    assert retrieve_calls == [], "剩余预算不足时不得再发起检索调用"


def test_budget_mode_sync_only_helper() -> None:
    """占位：预算只挂同步链路，MODE_SYNC 常量存在（流式仍走 KB_LLM_TIMEOUT）。"""
    assert MODE_SYNC == "sync"


async def test_budget_abort_still_records_stage_timings(monkeypatch: pytest.MonkeyPatch) -> None:
    """预算中止轮仍要保留已完成阶段的耗时：超时轮「时间花在哪」正是运维最需要看的。

    旧接线把 absorb / 阶段计时放在 await 成功之后，预算一取消就全部丢失；现改成每段
    自己 finally，中止时 authorize_ms / embed_ms 与 generate_ms 仍进日志。
    """
    recorder = _Recorder()
    _wire_common(monkeypatch, recorder)
    _wire_instant_retrieve(monkeypatch, evidences=[_evidence()])
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _HangingGenerator())
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 0.2)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    with pytest.raises(TimeoutError):
        await service.completion(
            session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。", request_id=REQUEST_ID
        )

    fields = recorder.observed()
    assert fields is not None
    assert fields["authorize_ms"] == 1 and fields["embed_ms"] == 1, "检索分段耗时须在中止轮保留"
    assert isinstance(fields["generate_ms"], int) and fields["generate_ms"] >= 0, "生成阶段计时也要落进日志"
    assert fields["budget_remaining_ms"] == 0


async def test_judge_model_call_counted_into_model_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """灰区二判的模型调用独立于生成图，必须计入本轮 model_calls（否则判后拒答的轮会显示 0）。

    生成桩回 1 次，二判桩再触发 1 次 on_model_call → 本轮共 2 次模型调用。
    """
    recorder = _Recorder()
    monkeypatch.setattr(chat_service, "_answer_profile", _fake_profile)
    monkeypatch.setattr(obs_module, "logger", recorder)
    _wire_snapshot(monkeypatch)
    _wire_instant_retrieve(monkeypatch, evidences=[_evidence()])
    monkeypatch.setattr(chat_service, "get_answer_generator", lambda: _InstantGenerator("按 [1] 办理。"))

    async def _judging_insufficient(
        self: KbChatService, question: str, evidences: Any, *, on_model_call: Any = None
    ) -> bool:
        if on_model_call is not None:
            on_model_call()
        return False

    async def _persist(self: KbChatService, **kwargs: Any) -> tuple[str, str]:
        return ("u-1", "a-1")

    async def _save(self: TurnMeter, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(KbChatService, "_insufficient", _judging_insufficient)
    monkeypatch.setattr(KbChatService, "_persist", _persist)
    monkeypatch.setattr(TurnMeter, "save", _save)
    monkeypatch.setattr(settings, "KB_CHAT_SYNC_BUDGET_SECONDS", 55.0)
    service = KbChatService(user_id=USER_ID, tenant_id=TENANT)

    await service.completion(session_id=SESSION_ID, question="如何申请 VPN？", prompt_text="只依据资料回答。")

    fields = recorder.observed()
    assert fields is not None
    assert fields["model_calls"] == 2, "生成 1 次 + 二判 1 次都计入本轮模型调用"

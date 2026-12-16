"""共享步骤台账骨架的纯桩测试：生命周期顺序、终态优先级、续跑扫描与看门狗判定。

这层是解析与语音两条流水线共用的那部分骨架，不连库、不建表——通过 :class:`StepLedgerAdapter`
的假实现验证：

1. **异常先回写再重抛**：步骤体抛异常时，先映射失败码回写 ``failed`` 并保留已记的明细/快照，
   再把原异常原样抛出；
2. **终态优先级**：``degrade``（失败）不被后到的 ``skip`` 覆盖；异常态压过两者；
3. **正常收尾**：``on_finished`` 只在非异常路径执行；
4. **续跑与看门狗纯函数**：首个未走完的位置、超时判定与最早超时行、文案逐字。
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.step_ledger import (
    STEP_FAILED,
    STEP_RUNNING,
    STEP_SKIPPED,
    STEP_SUCCEEDED,
    StepOutcome,
    first_unfinished_index,
    is_stalled,
    pick_stalled,
    stalled_reason,
    step_run,
)


class _FakeAdapter:
    """记录调用顺序与回写内容的假 adapter；可配置 ``begin`` 抛出。"""

    def __init__(self, *, begin_error: Exception | None = None) -> None:
        """Args:
            begin_error: 若给出，``begin`` 直接抛出该异常，用于验证建行失败不进入回写。
        """
        self.begin_error = begin_error
        self.calls: list[tuple[str, Any]] = []
        self.outcomes: list[StepOutcome] = []

    async def begin(
        self, *, job_id: str, attempt: int, step: str, seq: int | None = None
    ) -> Any:
        """登记一步开始，返回包含入参的字典句柄。

        Args:
            job_id: 任务业务主键。
            attempt: 当前执行轮次。
            step: 步骤名。
            seq: 步骤序号。
        """
        self.calls.append(("begin", (job_id, attempt, step, seq)))
        if self.begin_error is not None:
            raise self.begin_error
        return {"job_id": job_id, "attempt": attempt, "step": step, "seq": seq}

    async def finish(self, handle: Any, outcome: StepOutcome) -> None:
        """记录回写时看到的句柄与终态快照。

        Args:
            handle: ``begin`` 返回的句柄。
            outcome: 本步终态。
        """
        self.calls.append(("finish", handle))
        self.outcomes.append(outcome)


def test_step_outcome_record_merges_detail_and_overwrites_output() -> None:
    """record 合并明细、只在 output 非 None 时覆盖快照。"""
    outcome = StepOutcome()

    outcome.record(detail={"a": 1}, output={"pages": 3})
    outcome.record(detail={"b": 2}, output=None)

    assert outcome.detail == {"a": 1, "b": 2}
    assert outcome.output == {"pages": 3}, "output=None 不抹掉已有快照"
    outcome.record(output={"pages": 4})
    assert outcome.output == {"pages": 4}, "再次 record 可覆盖快照"
    assert outcome.status == STEP_SUCCEEDED


def test_step_outcome_degrade_wins_over_skip_but_exception_wins_over_both() -> None:
    """终态优先级：degrade 后 skip 不覆盖；异常映射压过两者。"""
    degraded = StepOutcome()
    degraded.degrade("模型不可用")
    degraded.skip("缺输入")

    assert degraded.status == STEP_FAILED
    assert degraded.error_code is None
    assert degraded.error_message == "模型不可用"

    skipped = StepOutcome()
    skipped.skip("无录音")
    assert skipped.status == STEP_SKIPPED
    assert skipped.error_message == "无录音"

    failed = StepOutcome()
    failed.record(detail={"k": "v"}, output={"snap": 1})
    failed.skip("先跳过")
    failed.degrade("再降级")
    failed._mark_failed(error_code="STEP_X", error_message="炸了")
    assert failed.status == STEP_FAILED
    assert failed.error_code == "STEP_X"
    assert failed.error_message == "炸了"
    assert failed.detail == {"k": "v"}, "异常路径保留已记录明细"
    assert failed.output == {"snap": 1}, "异常路径保留续跑快照"


async def test_step_run_success_writes_finish_then_runs_hook() -> None:
    """正常路径：begin → 步骤体 → finish → on_finished，且按顺序记录。"""
    adapter = _FakeAdapter()
    order: list[str] = []

    async def hook(outcome: StepOutcome) -> None:
        order.append(f"hook:{outcome.status}")

    async with step_run(
        adapter,
        job_id="job-1",
        attempt=2,
        step="extract",
        seq=1,
        error_mapper=lambda exc: ("X", str(exc)),
        on_finished=hook,
    ) as outcome:
        order.append(f"body:{adapter.calls[-1][0]}")
        outcome.record(detail={"chars": 10}, output={"text": "hello"})

    assert order == ["body:begin", f"hook:{STEP_SUCCEEDED}"]
    assert [name for name, _ in adapter.calls] == ["begin", "finish"]
    assert adapter.calls[0][1] == ("job-1", 2, "extract", 1)
    assert adapter.calls[1][1] == {"job_id": "job-1", "attempt": 2, "step": "extract", "seq": 1}
    finished = adapter.outcomes[0]
    assert finished.status == STEP_SUCCEEDED
    assert finished.detail == {"chars": 10}
    assert finished.output == {"text": "hello"}
    assert finished.error_code is None


async def test_step_run_skip_and_degrade_still_run_hook() -> None:
    """skip/degrade 都不抛，正常走 finish 与 on_finished。"""
    adapter = _FakeAdapter()
    hooked: list[str] = []

    async def hook(outcome: StepOutcome) -> None:
        hooked.append(outcome.status)

    async with step_run(
        adapter,
        job_id="job-1",
        attempt=1,
        step="asr",
        error_mapper=lambda exc: ("X", str(exc)),
        on_finished=hook,
    ) as outcome:
        outcome.skip("无录音")

    async with step_run(
        adapter,
        job_id="job-1",
        attempt=1,
        step="suggest",
        error_mapper=lambda exc: ("X", str(exc)),
        on_finished=hook,
    ) as outcome:
        outcome.degrade("非致命失败")

    assert hooked == [STEP_SKIPPED, STEP_FAILED]
    assert [o.status for o in adapter.outcomes] == [STEP_SKIPPED, STEP_FAILED]
    assert adapter.outcomes[0].error_code is None
    assert adapter.outcomes[0].error_message == "无录音"
    assert adapter.outcomes[1].error_message == "非致命失败"


async def test_step_run_exception_writes_failed_then_reraises_without_hook() -> None:
    """异常路径：先映射失败码回写 failed（保留已记快照）再原样重抛；不执行 on_finished。"""
    adapter = _FakeAdapter()
    hooked = False

    async def hook(outcome: StepOutcome) -> None:
        nonlocal hooked
        hooked = True

    boom = ValueError("boom")

    with pytest.raises(ValueError) as exc_info:
        async with step_run(
            adapter,
            job_id="job-1",
            attempt=3,
            step="faq",
            error_mapper=lambda exc: ("FAQ_FAILED", f"映射:{exc}"),
            on_finished=hook,
        ) as outcome:
            outcome.record(detail={"segments": 2}, output={"done": [0]})
            raise boom

    assert exc_info.value is boom, "原异常原样重抛"
    assert hooked is False, "失败那一步不算完成，不推进度"
    assert [name for name, _ in adapter.calls] == ["begin", "finish"]
    finished = adapter.outcomes[0]
    assert finished.status == STEP_FAILED
    assert finished.error_code == "FAQ_FAILED"
    assert finished.error_message == "映射:boom"
    assert finished.detail == {"segments": 2}
    assert finished.output == {"done": [0]}


async def test_step_run_begin_failure_propagates_without_finish() -> None:
    """建行本身失败：异常原样抛出，不走 finish 也不跑 on_finished。"""
    adapter = _FakeAdapter(begin_error=RuntimeError("建行失败"))

    with pytest.raises(RuntimeError, match="建行失败"):
        async with step_run(
            adapter,
            job_id="job-1",
            attempt=1,
            step="extract",
            error_mapper=lambda exc: ("X", str(exc)),
        ):
            pytest.fail("建行失败不应进入步骤体")

    assert [name for name, _ in adapter.calls] == ["begin"]
    assert adapter.outcomes == []


def test_first_unfinished_index_finds_first_gap() -> None:
    """按有序步骤表找第一处缺失或非 done 的位置；全走完返回 len(steps)。"""
    steps = ["a", "b", "c", "d"]

    assert first_unfinished_index(steps, {}) == 0
    assert first_unfinished_index(steps, {"a": STEP_SUCCEEDED, "b": STEP_SKIPPED}) == 2
    assert first_unfinished_index(steps, {"a": STEP_SUCCEEDED, "b": STEP_FAILED}) == 1
    assert first_unfinished_index(steps, {"a": STEP_RUNNING}) == 0
    assert (
        first_unfinished_index(
            steps, {"a": STEP_SUCCEEDED, "b": STEP_SKIPPED, "c": STEP_SUCCEEDED, "d": STEP_SKIPPED}
        )
        == len(steps)
    )


def test_is_stalled_and_pick_stalled_choose_earliest_timed_out() -> None:
    """超时判定严格要求大于阈值；pick_stalled 只挑已超时且最早开始的一行。"""
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    rows = [
        SimpleNamespace(step="late", started_time=now - timedelta(minutes=3)),
        SimpleNamespace(step="none", started_time=None),
        SimpleNamespace(step="edge", started_time=now - timedelta(minutes=5)),
        SimpleNamespace(step="earliest", started_time=now - timedelta(minutes=8)),
    ]

    assert is_stalled(None, now=now, timeout_seconds=60) is False
    assert is_stalled(now - timedelta(minutes=5), now=now, timeout_seconds=300) is False, "等于阈值不算超时"
    assert is_stalled(now - timedelta(minutes=5, seconds=1), now=now, timeout_seconds=300) is True

    picked = pick_stalled(rows, now=now, timeout_seconds=300)
    assert picked is not None
    assert picked.step == "earliest"

    assert pick_stalled(rows[:2], now=now, timeout_seconds=600) is None
    assert pick_stalled([], now=now, timeout_seconds=300) is None


def test_stalled_reason_keeps_both_verdict_wording() -> None:
    """看门狗文案逐字：解析侧「卡死」、语音侧「超时」，分钟数取整展示。"""
    assert stalled_reason("extract", 60, verdict="卡死") == "步骤「extract」超过 1 分钟无任何进展，已判定为卡死。"
    assert stalled_reason("judge_rules", 300, verdict="超时") == "步骤「judge_rules」超过 5 分钟无任何进展，已判定为超时。"

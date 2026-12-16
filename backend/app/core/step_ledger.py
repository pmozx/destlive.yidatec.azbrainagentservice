"""步骤台账的共享骨架：状态口径、单步生命周期、续跑扫描与看门狗判定。

服务大脑里有两条「一次执行、一步一行」的手写流水线（解析任务与语音质检），各自有独立的
表、CRUD 与领域续跑边界。这个 module 只收两份实现里**逐字同构**的那层，不统一执行器：

1. 步骤状态与「已走完」集合（``succeeded`` / ``skipped``）；
2. 单步生命周期：开始建行 → 成功/跳过回写 → 异常时先映射失败码回写 ``failed`` 再原样抛出；
3. 有步骤表与状态表时「首个未走完的步骤」的通用扫描（领域回退守卫留在各自 runner）；
4. 看门狗共用的超时判定与原因文案模板（触发入口、失败码与调度仍在各自域内）。

表结构与 CRUD 契约不在这里：解析侧 ``start`` 返回行 id、``finish`` 无 attempt 条件且带
``detail``；语音侧 ``create`` + ``finish_if_attempt`` 带 attempt 乐观锁与 ``seq``。两者由
各自 runner 里的薄 adapter 适配到 :class:`StepLedgerAdapter`，共享的只有生命周期顺序。
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

STEP_RUNNING = "running"
STEP_SUCCEEDED = "succeeded"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

#: 续跑扫描认为「这一步已经走完」的状态：跳过也是走完，不阻塞后续步骤复用快照
DONE_STATUSES: frozenset[str] = frozenset({STEP_SUCCEEDED, STEP_SKIPPED})


@dataclass
class StepOutcome:
    """一步的执行句柄与终态：步骤体往里写产出/原因，生命周期收尾时读取。

    ``record`` 补台账明细与续跑快照；``skip`` 是无需执行（非致命、不抛）；``degrade``
    是试过但失败且不致命（台账记 ``failed``）。两者都不抛，失败优先于跳过。
    """

    detail: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] | None = None
    status: str = STEP_SUCCEEDED
    error_code: str | None = None
    error_message: str | None = None

    def record(
        self,
        *,
        detail: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
    ) -> None:
        """补本步台账的明细与续跑快照。

        Args:
            detail: 台账投影里的明细字段；多次调用会合并。
            output: 续跑快照；``None`` 表示不修改已有快照。
        """
        if detail:
            self.detail.update(detail)
        if output is not None:
            self.output = output

    def skip(self, reason: str) -> None:
        """标记本步无需执行（已有失败标记时不覆盖）。

        Args:
            reason: 落进台账的跳过原因。
        """
        if self.status != STEP_FAILED:
            self.status = STEP_SKIPPED
            self.error_message = reason

    def degrade(self, reason: str) -> None:
        """标记本步试过但失败，且不致命。

        Args:
            reason: 落进台账的降级原因。
        """
        self.status = STEP_FAILED
        self.error_code = None
        self.error_message = reason

    def _mark_failed(self, *, error_code: str, error_message: str) -> None:
        """异常路径的终态：写入映射后的失败码与原因，保留已记录的明细与快照。"""
        self.status = STEP_FAILED
        self.error_code = error_code
        self.error_message = error_message


class StepLedgerAdapter(Protocol):
    """步骤台账的域内 adapter 契约：开始一行、结束时回写终态。

    句柄形状由实现自行决定（解析侧是行 id，语音侧是复合键），共享生命周期只原样回传。
    """

    async def begin(
        self,
        *,
        job_id: str,
        attempt: int,
        step: str,
        seq: int | None = None,
    ) -> Any:
        """登记一步开始并返回实现自己的回写句柄。

        Args:
            job_id: 任务业务主键。
            attempt: 当前执行轮次。
            step: 步骤名。
            seq: 步骤序号；语音侧建行需要，解析侧忽略。
        """
        ...

    async def finish(self, handle: Any, outcome: StepOutcome) -> None:
        """按实现自己的写库契约回写一步终态。

        Args:
            handle: :meth:`begin` 返回的句柄。
            outcome: 本步的终态、明细、续跑快照与失败原因。
        """
        ...


ErrorMapper = Callable[[Exception], tuple[str, str]]
FinishedHook = Callable[[StepOutcome], Awaitable[None]]


@asynccontextmanager
async def step_run(
    adapter: StepLedgerAdapter,
    *,
    job_id: str,
    attempt: int,
    step: str,
    error_mapper: ErrorMapper,
    seq: int | None = None,
    on_finished: FinishedHook | None = None,
) -> AsyncIterator[StepOutcome]:
    """跑一步并落台账：正常退出回写终态，异常先回写失败再原样抛出。

    异常路径必须先回写再重抛——页面要能说清哪一步为什么失败，靠调用方自觉写必定有漏网；
    正常退出后的 ``on_finished``（解析侧推进度）只在非异常路径执行，失败那一步不算完成。

    Args:
        adapter: 域内台账适配器，负责建行与按域内契约回写。
        job_id: 任务业务主键。
        attempt: 当前执行轮次。
        step: 步骤名。
        error_mapper: 把异常翻成（失败码, 失败说明）的域内映射。
        seq: 步骤序号；语音侧需要，解析侧可省略。
        on_finished: 正常回写后的额外动作（如推进任务进度），不参与失败路径。

    Raises:
        Exception: 步骤体内的异常在失败回写后原样重抛。
    """
    outcome = StepOutcome()
    handle = await adapter.begin(job_id=job_id, attempt=attempt, step=step, seq=seq)
    try:
        yield outcome
    except Exception as exc:
        error_code, error_message = error_mapper(exc)
        outcome._mark_failed(error_code=error_code, error_message=error_message)
        await adapter.finish(handle, outcome)
        raise
    await adapter.finish(handle, outcome)
    if on_finished is not None:
        await on_finished(outcome)


def first_unfinished_index(steps: Sequence[str], statuses: Mapping[str, str]) -> int:
    """按有序步骤表找第一处未走完（缺失或非 done）的位置。

    Args:
        steps: 有序步骤表（执行顺序）。
        statuses: 已有步骤行的状态表，键为步骤名。

    Returns:
        int: 第一处未走完的下标；全部走完时返回 ``len(steps)``。
    """
    for index, step in enumerate(steps):
        if statuses.get(step) not in DONE_STATUSES:
            return index
    return len(steps)


def is_stalled(started_time: datetime | None, *, now: datetime, timeout_seconds: float) -> bool:
    """判断一条步骤行是否已超过无进展阈值。

    Args:
        started_time: 步骤开始时间；``None`` 视为不可判定（不算超时）。
        now: 判定时刻。
        timeout_seconds: 允许无进展的最长秒数。

    Returns:
        bool: 已开始且经过秒数严格大于阈值时为 True。
    """
    if started_time is None:
        return False
    return (now - started_time).total_seconds() > timeout_seconds


def pick_stalled(
    rows: Iterable["_StalledRow"], *, now: datetime, timeout_seconds: float
) -> "_StalledRow | None":
    """从候选步骤行里挑出最早开始且已超时的一行。

    Args:
        rows: 候选步骤行，需带 ``started_time`` 属性；顺序无关。
        now: 判定时刻。
        timeout_seconds: 允许无进展的最长秒数。

    Returns:
        _StalledRow | None: 最早超时的行；没有超时行时为 None。
    """
    candidates = [
        (row.started_time, row)
        for row in rows
        if row.started_time is not None
        and is_stalled(row.started_time, now=now, timeout_seconds=timeout_seconds)
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def stalled_reason(step: str, timeout_seconds: float, *, verdict: str) -> str:
    """看门狗改判失败时写进台账的原因文案。

    Args:
        step: 卡住的步骤名。
        timeout_seconds: 超时阈值（按分钟取整展示）。
        verdict: 结论用词（解析侧「卡死」、语音侧「超时」）。

    Returns:
        str: 含步骤名、分钟数与结论的统一文案。
    """
    minutes = timeout_seconds / 60
    return f"步骤「{step}」超过 {minutes:.0f} 分钟无任何进展，已判定为{verdict}。"


class _StalledRow(Protocol):
    """看门狗候选行的最小形状：只要求带开始时间。"""

    started_time: datetime | None

"""一轮问答的核心编排：检索 → 二判 → 生成（或拒答）→ 引用投影 → 落库 → 指标。

同步出口 ``KbChatService.completion`` 与流式出口 ``KbChatService.completion_stream`` 只做
两件薄事：把各自的 IO 步骤装进 :class:`TurnSteps`、消费 :func:`run_turn` 吐出的事件。
「一轮问答怎么往前走」只在这里写一遍——整轮预算（检索 / 二判 / 生成三段 ``wait_for``）、
无证据拒答、引用清洗、``used`` 投影、落库时机与指标收尾；``sse.py`` 的帧形状、错误码映射、
``meta`` / ``done`` 帧只在流式 adapter，同步 adapter 只取最终 ``Completed.outcome``。

为什么 IO 步骤以 :class:`TurnSteps` 传入而不是在这里 import：``service.py`` 的模块级名字
（``_answer_profile`` / ``get_answer_generator`` / ``judge_sufficiency``）与
``KbChatService`` 的方法都是测试既有打桩面，值导入会让 monkeypatch 静默失效；协作者由门面
在调用时绑定，核心只调用它。
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from app.config.setting import settings
from app.core.agents import ModelProfile
from app.core.chat.cite import cited_indexes, sanitize_citations
from app.core.chat.streaming import TICK, iter_with_heartbeat
from app.core.clients.llm import empty_answer
from app.core.logger import logger

from ..chat_metric.meter import TurnMeter
from .observability import ChatTurnObservation
from .schema import FINISH_NO_EVIDENCE, FINISH_STOP, NO_EVIDENCE_ANSWER, ChatEvidence, ChatTurn


@dataclass(frozen=True, slots=True)
class TurnRequest:
    """一轮问答的业务输入（与出口无关：没有 request_id 这类协议字段）。"""

    session_id: str
    question: str
    prompt_text: str
    language: str = "zh-CN"
    max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class TurnSnapshot:
    """生成前的会话快照：只需要「当时的状态」和「当时的合规历史」。"""

    status: str
    history: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Retrieving:
    """开始检索（阶段进度，同步出口忽略）。"""


@dataclass(frozen=True, slots=True)
class Retrieved:
    """检索结束：先给出候选命中条数（不对最终引用背书），再进入二判。"""

    hit_count: int


@dataclass(frozen=True, slots=True)
class Generating:
    """进入生成阶段（有证据才会出现；同步出口忽略）。"""


@dataclass(frozen=True, slots=True)
class Heartbeat:
    """检索等待期间的心跳占位（流式 adapter 据此发 ping 帧）。"""


@dataclass(frozen=True, slots=True)
class Delta:
    """生成增量：``seq`` 单调递增，正文已汇总进落库用的 ``parts``。"""

    seq: int
    text: str


@dataclass(frozen=True, slots=True)
class AnswerReady:
    """答案与引用已定（尚在落库之前）：流式 adapter 据此先发 citations 帧。"""

    answer: str
    citations: tuple[dict[str, Any], ...]
    no_evidence: bool
    finish_reason: str
    used: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """一轮问答的最终结果：落库后的轮次快照与被引用的证据编号。"""

    turn: ChatTurn
    used: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Completed:
    """终态事件：消息已成对落库、指标已写完，正常路径必以它收尾。"""

    outcome: TurnOutcome


TurnEvent = Retrieving | Retrieved | Generating | Heartbeat | Delta | AnswerReady | Completed


@dataclass(frozen=True, slots=True)
class TurnSteps:
    """一轮问答要用的 IO 步骤（由门面绑定自身方法，核心不直接引用门面模块名）。"""

    snapshot: Callable[[str], Awaitable[TurnSnapshot]]
    retrieve: Callable[..., Awaitable[list[ChatEvidence]]]
    insufficient: Callable[..., Awaitable[bool]]
    generate: Callable[..., Awaitable[str]]
    stream_answer: Callable[..., AsyncIterator[Delta]]
    persist: Callable[..., Awaitable[tuple[str, str]]]


@dataclass(frozen=True, slots=True)
class TurnOptions:
    """出口差异：同样是预算、观测、心跳与断连探测，两端传入不同值。"""

    meter: TurnMeter
    budget_seconds: float
    streaming: bool
    observation: ChatTurnObservation | None = None
    heartbeat_interval: float | None = None
    is_disconnected: Callable[[], Awaitable[bool]] | None = None


def elapsed_ms(started: float) -> int:
    """把 ``perf_counter`` 起点换算为毫秒整数（帧、出参与指标同一口径）。

    Args:
        started: ``perf_counter()`` 记下的起点。
    """
    return round((perf_counter() - started) * 1000)


def _budget_remaining(deadline: float) -> float:
    """整轮预算的剩余秒数；耗尽即抛 :class:`TimeoutError`，不再发起新调用。

    Args:
        deadline: 以 ``loop.time()`` 计的绝对截止点。

    Returns:
        float: 剩余秒数（严格大于 0）。

    Raises:
        TimeoutError: 预算已耗尽。
    """
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise TimeoutError("问答整轮预算已耗尽，取消在途调用")
    return remaining


def _budget_remaining_ms(deadline: float) -> int:
    """预算余量（毫秒，取非负）：只写进观测日志，不因耗尽而报错。"""
    remaining = deadline - asyncio.get_running_loop().time()
    return max(0, round(remaining * 1000))


def _has_evidence(evidences: Sequence[ChatEvidence]) -> bool:
    """证据够不够：少于 ``KB_GRADE_MIN_CHUNKS`` 直接拒答（流式与非流式同一口径）。"""
    return len(evidences) >= max(1, settings.KB_GRADE_MIN_CHUNKS)


def _project_citations(
    evidences: Sequence[ChatEvidence], used: tuple[int, ...]
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    """把证据投影成「被引用条目的落库引用」与「全部来源快照」。

    只回模型实际引用到的条目：编号映射与正文一致，没被引用的来源仍由 source_snapshots
    覆盖（GSI 侧逐项再授权，口径不变）。
    """
    citations = tuple(evidence.to_stored_citation() for evidence in evidences if evidence.index in used)
    snapshots = tuple(evidence.to_snapshot() for evidence in evidences)
    return citations, snapshots


async def run_turn(
    request: TurnRequest,
    *,
    profile: ModelProfile,
    steps: TurnSteps,
    options: TurnOptions,
) -> AsyncIterator[TurnEvent]:
    """编排一轮问答，按里程碑产出传输中立事件，最终以 ``Completed`` 收尾。

    事件顺序：检索开始 → 检索命中数 →（有证据）生成阶段与增量 → 答案已定（引用 / 拒答
    口径）→ 落库与指标 → ``Completed``。无证据（含二判拒答）时跳过生成阶段，直接产出一条
    拒答 ``Delta`` 与空引用的 ``AnswerReady``。

    整轮预算覆盖检索 / 二判 / 生成三段：每段前重算剩余并在途调用包 ``asyncio.wait_for``，
    预算耗尽抛 :class:`TimeoutError` 且不落库；落库不占预算。同步链路传 observation 时额外
    收集分段耗时与用量（流式传 None，不影响逐帧协议）。

    Args:
        request: 本轮会话、问题、业务提示词与语言。
        profile: 已取到的模型档案（取档案失败的出口口径由各自 adapter 决定：同步直抛、
            流式发错误帧）。
        steps: IO 步骤束；快照 / 检索 / 二判 / 生成 / 流式生成 / 落库各一个。
        options: 出口选项：指标累加器、预算秒数、是否流式、观测器、心跳间隔与断连探测。

    Yields:
        TurnEvent: 阶段、心跳、增量、答案与完成事件；同步出口只读最后的 ``Completed``。

    Raises:
        TimeoutError: 整轮预算耗尽（检索 / 二判 / 生成任一段）。
        CustomException: 模型调用失败或流式生成返回空正文（502）。
    """
    meter = options.meter
    observation = options.observation
    meter.prompt(request.prompt_text)
    meter.model = profile.label
    meter.annotate()
    deadline = asyncio.get_running_loop().time() + options.budget_seconds
    retrieval_timing: dict[str, Any] | None = {} if observation is not None else None
    judge_model_calls = 0

    def _note_judge_call() -> None:
        """二判发生一次模型调用（与生成图分开计数）。"""
        nonlocal judge_model_calls
        judge_model_calls += 1

    try:
        snapshot = await steps.snapshot(request.session_id)
        yield Retrieving()
        remaining = _budget_remaining(deadline)
        retrieve_awaitable = asyncio.wait_for(
            steps.retrieve(request.question, meter=meter, timing=retrieval_timing),
            remaining,
        )
        evidences: list[ChatEvidence] = []
        try:
            if options.heartbeat_interval is None:
                evidences = await retrieve_awaitable
            else:
                # 检索没有增量帧但可能跑好几秒：期间用心跳占住连接（网关 30–60s 就断空闲连接）
                async for item in iter_with_heartbeat(
                    retrieve_awaitable, interval=options.heartbeat_interval
                ):
                    if item is TICK:
                        yield Heartbeat()
                    else:
                        evidences = item.value
        finally:
            if observation is not None:
                # 检索被预算取消时，已写入 timing 的分段耗时仍要吸收：超时轮「时间花在哪」最该看
                observation.absorb_retrieval(retrieval_timing)
        # 候选命中数在二判之前给：retrieved 只承诺「检索到了几条」，不对最终引用背书
        yield Retrieved(hit_count=len(evidences))

        judge_started = perf_counter()
        remaining = _budget_remaining(deadline)
        try:
            insufficient = await asyncio.wait_for(
                steps.insufficient(
                    request.question,
                    evidences,
                    on_model_call=_note_judge_call if observation is not None else None,
                ),
                remaining,
            )
        finally:
            if observation is not None:
                observation.judge_ms = elapsed_ms(judge_started)
        if insufficient:
            # 二判判为「资料不足」：当成无证据走拒答，不拿半相关材料硬答
            evidences = []

        if _has_evidence(evidences):
            yield Generating()
            if options.streaming:
                parts: list[str] = []
                async for delta in steps.stream_answer(
                    session_id=request.session_id,
                    question=request.question,
                    prompt_text=request.prompt_text,
                    language=request.language,
                    evidences=evidences,
                    history=snapshot.history,
                    max_tokens=request.max_tokens,
                    deadline=deadline,
                    is_disconnected=options.is_disconnected,
                    parts=parts,
                    meter=meter,
                    profile=profile,
                ):
                    yield delta
                # 模型只吐思考不吐正文时不能伪装成「无证据拒答」：按模型失败处理并记录错误码
                raw_answer = "".join(parts)
                if not raw_answer.strip():
                    raise empty_answer()
                # 已发出的字节收不回来：越界引用编号与多余空白在落库前统一清洗，
                # 终稿随 done 帧下发，客户端以它为准覆盖渲染（规范 S14）。
                answer, invalid = sanitize_citations(raw_answer, len(evidences))
                meter.invalid_citations = len(invalid)
                if invalid:
                    logger.warning("模型引用了不存在的证据编号，已摘除：user_id={} invalid={}", meter.user_id, invalid)
                answer = answer.strip() or NO_EVIDENCE_ANSWER
                used = tuple(cited_indexes(answer, len(evidences)))
                citations, snapshots = _project_citations(evidences, used)
                no_evidence, finish_reason = False, FINISH_STOP
            else:
                generation_usage: dict[str, Any] = {}
                generate_started = perf_counter()
                remaining = _budget_remaining(deadline)
                try:
                    answer = await asyncio.wait_for(
                        steps.generate(
                            session_id=request.session_id,
                            question=request.question,
                            prompt_text=request.prompt_text,
                            language=request.language,
                            evidences=evidences,
                            history=snapshot.history,
                            max_tokens=request.max_tokens,
                            meter=meter,
                            profile=profile,
                            usage=generation_usage if observation is not None else None,
                        ),
                        remaining,
                    )
                finally:
                    if observation is not None:
                        # 生成被预算取消时，已回填的用量与耗时仍要进观测（部分回写优于全空）
                        observation.generate_ms = elapsed_ms(generate_started)
                        observation.absorb_generation(generation_usage)
                no_evidence, finish_reason = False, FINISH_STOP
                used = tuple(cited_indexes(answer, len(evidences)))
                citations, snapshots = _project_citations(evidences, used)
        else:
            if options.streaming:
                logger.info(
                    "问答无证据（流式）：user_id={} session={} 命中={}",
                    meter.user_id,
                    request.session_id,
                    len(evidences),
                )
            else:
                logger.info(
                    "问答无证据：user_id={} session={} 命中={}",
                    meter.user_id,
                    request.session_id,
                    len(evidences),
                )
            evidences = []
            answer, no_evidence, finish_reason = NO_EVIDENCE_ANSWER, True, FINISH_NO_EVIDENCE
            citations = ()
            snapshots = ()
            used = ()
            # 拒答也走 delta：前端只需要「渲染正文」，不必为拒答写分支
            yield Delta(seq=1, text=answer)

        yield AnswerReady(
            answer=answer,
            citations=citations,
            no_evidence=no_evidence,
            finish_reason=finish_reason,
            used=used,
        )

        persist_started = perf_counter()
        user_message_id, assistant_message_id = await steps.persist(
            session_id=request.session_id,
            prior_status=snapshot.status,
            question=request.question,
            answer=answer,
            citations=citations,
            evidences=evidences,
            meter=meter,
        )
        if observation is not None:
            observation.persist_ms = elapsed_ms(persist_started)
        await meter.save(no_evidence=no_evidence, finish_reason=finish_reason)
        turn = ChatTurn(
            session_id=request.session_id,
            user_message_id=user_message_id,
            assistant_message_id=assistant_message_id,
            answer=answer,
            citations=citations,
            source_snapshots=snapshots,
            no_evidence=no_evidence,
            finish_reason=finish_reason,
        )
        yield Completed(outcome=TurnOutcome(turn=turn, used=used))
    finally:
        if observation is not None:
            # 成功、无证据还是预算中止，本轮都打一条观测日志：预算中止的耗时分布正是运维要看的
            # 二判独立于生成图，收尾并入本轮模型调用次数（判后拒答的轮不会显示 0）
            observation.model_calls += judge_model_calls
            observation.budget_remaining_ms = _budget_remaining_ms(deadline)
            observation.log()

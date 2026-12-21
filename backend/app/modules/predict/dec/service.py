"""预测决策业务编排：并行回查 03/04 → 确定性引擎 → 场景话术生成。

01 对话决策与 02 事件决策共用回查与判定；02 回放另走只查 04 的比对入口，
不拉 03、不跑引擎、不调话术。话术生成计入整请求总预算：先扣出站与判定耗时，
再把剩余预算交给 ``dec-answer`` 场景；生成失败降级确定性模板且不影响判定结果。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from app.config.setting import settings

from .answer import generate_answer
from .engine import evaluate
from .facts import load_decision_inputs, load_facts_snapshot
from .observability import record_cards, record_scene
from .schema import (
    DecEventIdentityConflictError,
    DecVersionMismatchError,
    JourneyState,
    TaskCard,
)


@dataclass(frozen=True)
class DecChatResult:
    """01 对话决策的领域结果：旅程状态、卡片与话术。"""

    journeys: list[JourneyState]
    cards: list[TaskCard]
    answer: str


def _remaining_budget(started_at: float, budget_seconds: float | None) -> float:
    """计算整请求剩余预算（秒）：显式覆盖优先，否则取 ``DEC_TOTAL_BUDGET_SECONDS``。"""
    total = float(settings.DEC_TOTAL_BUDGET_SECONDS if budget_seconds is None else budget_seconds)
    return max(0.0, total - (time.monotonic() - started_at))


async def evaluate_chat(
    *,
    config_version: str,
    facts_ref: str,
    scene: str,
    message: str = "",
    selected_task_ref: str | None = None,
    budget_seconds: float | None = None,
) -> DecChatResult:
    """执行一次 01 对话决策：回查输入、运行确定性引擎并生成话术。

    Args:
        config_version: 请求配置版本（64 位小写十六进制）。
        facts_ref: 事实快照引用（UUID）。
        scene: 视角场景，``HOME`` 或 ``CHAT``。
        message: 员工消息原文；写入只读视图供模型话术参考，不落日志。
        selected_task_ref: CHAT 卡片追问任务引用；HOME 或空串按未提供处理。
        budget_seconds: 整请求总预算覆盖值（秒）；不传沿用配置。

    Returns:
        DecChatResult: 旅程状态、按场景过滤后的卡片与话术。

    Raises:
        DecDecisionError: 03/04 回查失败的领域异常子类，由契约适配层翻译成错误码。
    """
    effective_ref = selected_task_ref if scene == "CHAT" and selected_task_ref else None
    started_at = time.monotonic()
    record_scene(scene)
    snapshot, facts = await load_decision_inputs(
        config_version,
        facts_ref,
        budget_seconds=budget_seconds,
    )
    decision = evaluate(
        snapshot,
        facts,
        scene=scene,
        message=message,
        selected_task_ref=effective_ref,
    )
    record_cards(decision.cards)
    answer = await generate_answer(
        scene=scene,
        cards=decision.cards,
        journeys=decision.journeys,
        gaps=decision.gaps,
        message=message,
        selected_task_ref=effective_ref,
        event=False,
        remaining_budget=_remaining_budget(started_at, budget_seconds),
    )
    return DecChatResult(
        journeys=decision.journeys,
        cards=decision.cards,
        answer=answer,
    )


@dataclass(frozen=True)
class DecEventResult:
    """02 事件决策的领域结果：旅程状态、卡片、话术与事实周期引用。"""

    journeys: list[JourneyState]
    cards: list[TaskCard]
    answer: str
    cycle_ref: str


async def evaluate_event(
    *,
    config_version: str,
    facts_ref: str,
    budget_seconds: float | None = None,
) -> DecEventResult:
    """执行一次 02 事件决策：回查输入、运行确定性引擎并按有无卡片决定是否生成话术。

    卡片非空时经 ``dec-answer`` 场景生成回答；卡片为空时 ``answer`` 为空串且不调用话术生成；
    ``journeys`` 始终返回全部可评估实例。

    Args:
        config_version: 请求配置版本（64 位小写十六进制）。
        facts_ref: 事实快照引用（UUID）。
        budget_seconds: 整请求总预算覆盖值（秒）；不传沿用配置。

    Returns:
        DecEventResult: 旅程状态、可推荐卡片全集、话术与本次事实的周期引用。

    Raises:
        DecDecisionError: 03/04 回查失败的领域异常子类，由契约适配层翻译成错误码。
    """
    started_at = time.monotonic()
    record_scene("HOME")
    snapshot, facts = await load_decision_inputs(
        config_version,
        facts_ref,
        budget_seconds=budget_seconds,
    )
    decision = evaluate(snapshot, facts, scene="HOME")
    record_cards(decision.cards)
    if decision.cards:
        answer = await generate_answer(
            scene="HOME",
            cards=decision.cards,
            journeys=decision.journeys,
            gaps=decision.gaps,
            message="",
            selected_task_ref=None,
            event=True,
            remaining_budget=_remaining_budget(started_at, budget_seconds),
        )
    else:
        answer = ""
    return DecEventResult(
        journeys=decision.journeys,
        cards=decision.cards,
        answer=answer,
        cycle_ref=facts.cycle_ref,
    )


async def verify_event_replay(
    *,
    config_version: str,
    facts_ref: str,
    receipt_cycle_ref: str,
    receipt_config_version: str,
    budget_seconds: float | None = None,
) -> None:
    """校验 02 回放请求与首次回执的事件身份：只实拉 04 并按固定顺序判定冲突。

    比对顺序固定：04 ``cycle_ref`` 与回执不一致 → ``DecEventIdentityConflictError``；
    本次 ``config_version`` 与回执不一致 → ``DecVersionMismatchError``；
    04 ``config_version`` 与本次请求不一致 → ``DecVersionMismatchError``。

    Args:
        config_version: 本次请求的配置版本。
        facts_ref: 本次请求的事实快照引用。
        receipt_cycle_ref: 首次回执保存的入职周期引用。
        receipt_config_version: 首次回执保存的配置版本。
        budget_seconds: 04 回查总预算覆盖值（秒）；不传沿用配置。

    Returns:
        None: 周期与版本全部一致时正常返回，由调用方使用回执响应体。

    Raises:
        DecEventIdentityConflictError: 04 ``cycle_ref`` 与首次回执不一致。
        DecVersionMismatchError: 回执版本或 04 事实版本与本次请求不一致。
        DecFactsExpiredError: 04 返回业务码 410。
        DecServiceUnavailableError: 04 其余失败、响应结构非法或总预算耗尽。
    """
    facts = await load_facts_snapshot(facts_ref, budget_seconds=budget_seconds)
    if facts.cycle_ref != receipt_cycle_ref:
        raise DecEventIdentityConflictError()
    if config_version != receipt_config_version:
        raise DecVersionMismatchError()
    if facts.config_version != config_version:
        raise DecVersionMismatchError()

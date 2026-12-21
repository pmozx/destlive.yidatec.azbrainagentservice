"""预测决策业务编排：并行回查 03/04 → 确定性引擎 → 确定性话术。

票 02 只提供 01 对话决策的端到端编排；02 事件决策与模型话术分别在后续票接入。
"""

from __future__ import annotations

from dataclasses import dataclass

from .answer import generate_answer
from .engine import evaluate
from .facts import load_decision_inputs
from .schema import JourneyState, TaskCard


@dataclass(frozen=True)
class DecChatResult:
    """01 对话决策的领域结果：旅程状态、卡片与话术。"""

    journeys: list[JourneyState]
    cards: list[TaskCard]
    answer: str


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
        message: 员工消息原文；票 02 的确定性话术不使用，但原样保留给后续模型话术。
        selected_task_ref: CHAT 卡片追问任务引用；HOME 或空串按未提供处理。
        budget_seconds: 出站回查总预算覆盖值（秒）；不传沿用配置。

    Returns:
        DecChatResult: 旅程状态、按场景过滤后的卡片与确定性话术。

    Raises:
        DecDecisionError: 03/04 回查失败的领域异常子类，由契约适配层翻译成错误码。
    """
    effective_ref = selected_task_ref if scene == "CHAT" and selected_task_ref else None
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
    answer = await generate_answer(
        scene=scene,
        cards=decision.cards,
        journeys=decision.journeys,
        event=False,
    )
    return DecChatResult(
        journeys=decision.journeys,
        cards=decision.cards,
        answer=answer,
    )

"""预测话术生成：``dec-answer`` 场景调模型写 ``answer``，失败降级确定性模板。

模型只读判定结果的只读视图（不含员工档案字段、设备明细、进度百分比与请求标识键），
输出只替换 ``answer``，不得改写旅程与卡片。五类失败（场景不可用 / 模板渲染失败 /
模型超时或异常 / 响应不是纯文本 / 去空白后为空串）均降级为逐字确定性模板，
保持 HTTP 200 与 ``journeys`` / ``cards`` 原样；日志只记场景与话术来源
``model|fallback``，不落只读视图内容、``message`` 原文与卡片文本。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence

from langchain_core.messages import HumanMessage, SystemMessage

from app.config.setting import settings
from app.core.agents import SCENE_DEC_ANSWER, get_agent_runtime
from app.core.clients import get_llm_client
from app.core.logger import logger

from .observability import record_answer_source
from .schema import JourneyState, TaskCard

#: 本轮固定中文：模板变量 ``language`` 渲染取默认值
_ANSWER_LANGUAGE = "中文"

#: 文案中最多列出的卡片标题数量（超过时追加「等」）
_TITLE_LIMIT = 3


def _title_list(cards: Sequence[TaskCard]) -> str:
    """把卡片标题拼成中文顿号列表；超过 3 张截断并追加「等」。"""
    titles = [card.title for card in cards[:_TITLE_LIMIT]]
    text = "、".join(titles)
    if len(cards) > _TITLE_LIMIT:
        text += "等"
    return text


def fallback_answer(
    *,
    scene: str,
    cards: Sequence[TaskCard],
    journeys: Sequence[JourneyState],
    event: bool = False,
) -> str:
    """生成确定性降级话术（纯文本，无 Markdown）。

    Args:
        scene: 视角场景，``HOME`` 或 ``CHAT``。
        cards: 本次可推荐卡片（已按场景过滤）。
        journeys: 本次旅程状态列表（用于区分 HOME 无卡时有旅程 / 无旅程）。
        event: 是否 02 事件决策视角；为 True 时使用「推荐任务已更新」话术。

    Returns:
        str: 固定中文话术；02 无卡时为空串。
    """
    if event:
        if not cards:
            return ""
        return f"推荐任务已更新：{_title_list(cards)}。"
    if scene == "CHAT":
        if not cards:
            return "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。"
        return f"根据你的情况，可以先办理：{_title_list(cards)}。"
    if cards:
        return f"今天可以先办理：{_title_list(cards)}。"
    if journeys:
        return "当前暂无需要办理的任务，请稍后再来看看。"
    return "当前暂无进行中的旅程。"


def _read_only_view(
    *,
    scene: str,
    message: str,
    selected_task_ref: str | None,
    cards: Sequence[TaskCard],
    journeys: Sequence[JourneyState],
    gaps: Sequence[str],
) -> dict[str, object]:
    """构造模型只读视图：只含场景上下文、对外旅程 / 卡片字段与等待原因短语。"""
    return {
        "scene": scene,
        "message": message,
        "selected_task_ref": selected_task_ref,
        "journeys": [
            {
                "journey_instance_id": journey.journey_instance_id,
                "current_stage_ids": list(journey.current_stage_ids),
                "completed": journey.completed,
                "reason": journey.reason,
            }
            for journey in journeys
        ],
        "cards": [
            {
                "type": card.type,
                "journey_instance_id": card.journey_instance_id,
                "stage_id": card.stage_id,
                "node_id": card.node_id,
                "task_ref": card.task_ref,
                "title": card.title,
                "description": card.description,
                "reason": card.reason,
                "matched_rule_ids": list(card.matched_rule_ids),
                "actions": [
                    {"code": action.code, "label": action.label}
                    for action in card.actions
                ],
            }
            for card in cards
        ],
        "gaps": list(gaps),
    }


def _fallback(
    *,
    scene: str,
    cards: Sequence[TaskCard],
    journeys: Sequence[JourneyState],
    event: bool,
    reason: str,
    error_type: str = "",
) -> str:
    """降级到确定性模板并记录话术来源（不写视图内容、消息原文与卡片文本）。"""
    logger.warning(
        "预测话术生成降级，使用确定性模板：scene={} source=fallback reason={} error_type={}",
        scene,
        reason,
        error_type or "-",
    )
    record_answer_source("fallback")
    return fallback_answer(scene=scene, cards=cards, journeys=journeys, event=event)


async def generate_answer(
    *,
    scene: str,
    cards: Sequence[TaskCard],
    journeys: Sequence[JourneyState],
    gaps: Sequence[str] = (),
    message: str = "",
    selected_task_ref: str | None = None,
    event: bool = False,
    remaining_budget: float | None = None,
) -> str:
    """调 ``dec-answer`` 场景生成纯文本话术；任何生成侧失败均降级为确定性模板。

    Args:
        scene: 视角场景，``HOME`` 或 ``CHAT``。
        cards: 本次可推荐卡片（已按场景过滤）。
        journeys: 本次旅程状态列表。
        gaps: 等待原因短语（去重保序），进入只读视图供模型引用。
        message: 员工消息原文，仅写入只读视图，不落日志。
        selected_task_ref: CHAT 指定任务引用；HOME 或未指定为 ``None``。
        event: 是否 02 事件决策视角；为 True 时降级文案使用「推荐任务已更新」。
        remaining_budget: 整请求总预算扣除已用耗时后的剩余秒数；不传只受配置超时约束。

    Returns:
        str: 模型生成的纯文本话术；五类失败时为确定性降级话术。
    """
    view = _read_only_view(
        scene=scene,
        message=message,
        selected_task_ref=selected_task_ref,
        cards=cards,
        journeys=journeys,
        gaps=gaps,
    )
    try:
        assets = await get_agent_runtime().scene(SCENE_DEC_ANSWER)
    except Exception as exc:  # noqa: BLE001 场景不可用必须降级，不能阻断 200
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="scene_unavailable",
            error_type=type(exc).__name__,
        )
    try:
        rendered = assets.template.render({"language": _ANSWER_LANGUAGE})
    except Exception as exc:  # noqa: BLE001 模板渲染失败按降级处理
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="template_render",
            error_type=type(exc).__name__,
        )
    if not isinstance(rendered, str):
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="template_render",
            error_type=type(rendered).__name__,
        )
    messages = [
        SystemMessage(content=rendered),
        HumanMessage(content=json.dumps(view, ensure_ascii=False)),
    ]
    timeout = max(0.0, float(settings.DEC_ANSWER_TIMEOUT))
    if remaining_budget is not None:
        timeout = min(timeout, max(0.0, float(remaining_budget)))
    try:
        model = get_llm_client().chat_model(assets.profile)
        response = await asyncio.wait_for(model.ainvoke(messages), timeout=timeout)
    except TimeoutError as exc:
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="model_timeout",
            error_type=type(exc).__name__,
        )
    except Exception as exc:  # noqa: BLE001 模型异常必须降级，不能阻断 200
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="model_error",
            error_type=type(exc).__name__,
        )
    content = getattr(response, "content", None)
    if not isinstance(content, str):
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="non_text",
            error_type=type(content).__name__,
        )
    text = content.strip()
    if not text:
        return _fallback(
            scene=scene,
            cards=cards,
            journeys=journeys,
            event=event,
            reason="empty",
        )
    logger.info("预测话术生成完成：scene={} source=model", scene)
    record_answer_source("model")
    return text

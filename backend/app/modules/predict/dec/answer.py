"""预测确定性降级话术：票 02 只输出固定中文模板，模型话术在票 05 接入。

文案逐字对齐设计 §六 / Q26：HOME / CHAT / 02 三类场景分别有卡、无卡（HOME 再分有旅程 /
无旅程）；卡片标题最多列前 3 张，超过 3 张追加「等」；只替换 ``answer``，不影响
``journeys`` / ``cards``。
"""

from __future__ import annotations

from collections.abc import Sequence

from .schema import JourneyState, TaskCard

#: 文案中最多列出的卡片标题数量（超过时追加「等」）
_TITLE_LIMIT = 3


def _title_list(cards: Sequence[TaskCard]) -> str:
    """把卡片标题拼成中文顿号列表；超过 3 张截断并追加「等」。"""
    titles = [card.title for card in cards[:_TITLE_LIMIT]]
    text = "、".join(titles)
    if len(cards) > _TITLE_LIMIT:
        text += "等"
    return text


async def generate_answer(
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

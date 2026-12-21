"""预测确定性降级话术单测：HOME / CHAT / 事件三类场景的有卡与无卡矩阵。"""

from __future__ import annotations

import pytest

from app.modules.predict.dec.answer import generate_answer
from app.modules.predict.dec.schema import JourneyState, TaskCard


def _task(title: str) -> TaskCard:
    """构造一张仅关心标题的最小任务卡。"""
    return TaskCard(
        type="TASK",
        journey_instance_id="ji1",
        stage_id="d1",
        node_id="n1",
        task_ref="t1",
        title=title,
        description="",
        reason="",
        matched_rule_ids=[],
        actions=[],
    )


def _journey() -> JourneyState:
    """构造一条进行中的旅程状态。"""
    return JourneyState(
        journey_instance_id="ji1",
        current_stage_ids=["d1"],
        completed=False,
        reason="入职首日必需任务尚未完成。",
    )


@pytest.mark.parametrize(
    ("scene", "titles", "has_journey", "expected"),
    [
        ("HOME", ("A", "B"), True, "今天可以先办理：A、B。"),
        ("HOME", ("A", "B", "C"), True, "今天可以先办理：A、B、C。"),
        ("HOME", ("A", "B", "C", "D"), False, "今天可以先办理：A、B、C等。"),
        ("HOME", (), True, "当前暂无需要办理的任务，请稍后再来看看。"),
        ("HOME", (), False, "当前暂无进行中的旅程。"),
        ("CHAT", ("A",), True, "根据你的情况，可以先办理：A。"),
        ("CHAT", ("A", "B", "C", "D"), True, "根据你的情况，可以先办理：A、B、C等。"),
        (
            "CHAT",
            (),
            True,
            "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。",
        ),
        (
            "CHAT",
            (),
            False,
            "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。",
        ),
    ],
)
async def test_generate_answer_scene_matrix(
    scene: str,
    titles: tuple[str, ...],
    has_journey: bool,
    expected: str,
) -> None:
    """HOME 区分有 / 无旅程无卡话术，CHAT 固定对话话术，超过 3 张追加「等」。"""
    answer = await generate_answer(
        scene=scene,
        cards=[_task(title) for title in titles],
        journeys=[_journey()] if has_journey else [],
    )
    assert answer == expected


@pytest.mark.parametrize(
    ("scene", "titles", "expected"),
    [
        ("HOME", ("A", "B"), "推荐任务已更新：A、B。"),
        ("CHAT", ("A",), "推荐任务已更新：A。"),
        ("HOME", (), ""),
        ("CHAT", (), ""),
    ],
)
async def test_generate_answer_event_scene(
    scene: str,
    titles: tuple[str, ...],
    expected: str,
) -> None:
    """事件视角有卡固定「推荐任务已更新」话术，无卡返回空串。"""
    answer = await generate_answer(
        scene=scene,
        cards=[_task(title) for title in titles],
        journeys=[_journey()],
        event=True,
    )
    assert answer == expected

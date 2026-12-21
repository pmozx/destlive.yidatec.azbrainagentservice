"""预测决策编排单测：回查 → 引擎 → 话术的参数透传与领域异常传播。"""

from __future__ import annotations

from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest

from app.config.setting import settings
from app.modules.predict.dec import service as service_module
from app.modules.predict.dec.answer import fallback_answer
from app.modules.predict.dec.engine import evaluate as real_evaluate
from app.modules.predict.dec.schema import (
    DecConfigNotFoundError,
    DecDecisionError,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
)
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    expected_chat_selected_body,
    expected_open_first_body,
    facts,
    snapshot,
)


def _install_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    snapshot_obj: Any = None,
    facts_obj: Any = None,
) -> dict[str, list[dict[str, Any]]]:
    """替换回查与引擎接缝：记录入参并委托真实引擎，隔离出站网络。"""
    records: dict[str, list[dict[str, Any]]] = {"load": [], "evaluate": [], "answer": []}
    resolved_snapshot = snapshot() if snapshot_obj is None else snapshot_obj
    resolved_facts = facts() if facts_obj is None else facts_obj

    async def fake_load(
        config_version: str,
        facts_ref: str,
        *,
        budget_seconds: float | None = None,
    ) -> tuple[Any, Any]:
        records["load"].append(
            {
                "config_version": config_version,
                "facts_ref": facts_ref,
                "budget_seconds": budget_seconds,
            }
        )
        return resolved_snapshot, resolved_facts

    def spy_evaluate(
        snapshot_arg: Any,
        facts_arg: Any,
        *,
        scene: str = "HOME",
        message: str = "",
        selected_task_ref: str | None = None,
    ) -> Any:
        records["evaluate"].append(
            {
                "scene": scene,
                "message": message,
                "selected_task_ref": selected_task_ref,
            }
        )
        return real_evaluate(
            snapshot_arg,
            facts_arg,
            scene=scene,
            message=message,
            selected_task_ref=selected_task_ref,
        )

    monkeypatch.setattr(service_module, "load_decision_inputs", fake_load)
    monkeypatch.setattr(service_module, "evaluate", spy_evaluate)
    calls: list[dict[str, Any]] = []

    async def fake_answer(**kwargs: Any) -> str:
        """记录话术入参并按确定性降级文案返回，隔离模型场景。"""
        calls.append(
            {
                "scene": kwargs["scene"],
                "message": kwargs.get("message", ""),
                "selected_task_ref": kwargs.get("selected_task_ref"),
                "gaps": list(kwargs.get("gaps", ())),
                "event": kwargs.get("event", False),
                "remaining_budget": kwargs.get("remaining_budget"),
            }
        )
        return fallback_answer(
            scene=kwargs["scene"],
            cards=kwargs["cards"],
            journeys=kwargs["journeys"],
            event=kwargs.get("event", False),
        )

    monkeypatch.setattr(service_module, "generate_answer", fake_answer)
    records["answer"] = calls
    return records


async def test_home_open_first_orchestrates_load_evaluate_and_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HOME 首登：回查入参、引擎入参与最终响应体逐项对齐契约样例。"""
    records = _install_stubs(monkeypatch)
    result = await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="HOME",
    )
    expected = expected_open_first_body()
    assert [asdict(journey) for journey in result.journeys] == expected["journeys"]
    assert [asdict(card) for card in result.cards] == expected["cards"]
    assert result.answer == expected["answer"]
    assert records["load"] == [
        {
            "config_version": CONFIG_VERSION,
            "facts_ref": FACTS_REF_OPEN_FIRST,
            "budget_seconds": None,
        }
    ]
    assert records["evaluate"] == [
        {"scene": "HOME", "message": "", "selected_task_ref": None}
    ]


async def test_chat_selected_task_ref_passes_through_to_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CHAT 指定任务引用：原样透传给引擎并产出对应单卡与对话话术。"""
    records = _install_stubs(monkeypatch)
    result = await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="CHAT",
        message="怎么绑定？",
        selected_task_ref="t2",
    )
    expected = expected_chat_selected_body()
    assert [asdict(card) for card in result.cards] == expected["cards"]
    assert result.answer == expected["answer"]
    assert [asdict(journey) for journey in result.journeys] == expected_open_first_body()["journeys"]
    assert records["evaluate"] == [
        {"scene": "CHAT", "message": "怎么绑定？", "selected_task_ref": "t2"}
    ]


async def test_home_ignores_selected_task_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOME 携带任务引用：编排层按未提供处理，引擎仍返回可推荐全集。"""
    records = _install_stubs(monkeypatch)
    result = await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="HOME",
        selected_task_ref="t2",
    )
    expected = expected_open_first_body()
    assert [asdict(card) for card in result.cards] == expected["cards"]
    assert [asdict(journey) for journey in result.journeys] == expected["journeys"]
    assert records["evaluate"] == [
        {"scene": "HOME", "message": "", "selected_task_ref": None}
    ]


async def test_chat_empty_selected_task_ref_treated_as_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CHAT 空串任务引用按未提供处理：返回卡片全集与对话话术全集文案。"""
    records = _install_stubs(monkeypatch)
    result = await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="CHAT",
        message="怎么绑定？",
        selected_task_ref="",
    )
    expected = expected_open_first_body()
    assert [asdict(card) for card in result.cards] == expected["cards"]
    assert result.answer == "根据你的情况，可以先办理：首次触达用户、Authenticator 配置。"
    assert records["evaluate"] == [
        {"scene": "CHAT", "message": "怎么绑定？", "selected_task_ref": None}
    ]


async def test_message_passed_through_without_stripping(monkeypatch: pytest.MonkeyPatch) -> None:
    """员工消息原样透传给引擎，不做裁剪或改写。"""
    records = _install_stubs(monkeypatch)
    await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="CHAT",
        message="  如何配置  ",
    )
    assert records["evaluate"] == [
        {"scene": "CHAT", "message": "  如何配置  ", "selected_task_ref": None}
    ]


@pytest.mark.parametrize(
    ("budget_seconds", "expected"),
    [(None, None), (1.5, 1.5)],
    ids=["default-budget", "explicit-budget"],
)
async def test_budget_seconds_forwarded(
    monkeypatch: pytest.MonkeyPatch,
    budget_seconds: float | None,
    expected: float | None,
) -> None:
    """总预算覆盖值原样传给回查层；未传时保持 None 由配置决定。"""
    records = _install_stubs(monkeypatch)
    await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="HOME",
        budget_seconds=budget_seconds,
    )
    assert records["load"][0]["budget_seconds"] == expected


@pytest.mark.parametrize(
    ("budget_seconds", "total", "elapsed", "expected_remaining"),
    [
        (None, 15.0, 3.0, 12.0),
        (10.0, 10.0, 2.5, 7.5),
        (10.0, 10.0, 20.0, 0.0),
    ],
    ids=["default-total", "explicit-total", "exhausted-clamped-zero"],
)
async def test_answer_remaining_budget_deducts_elapsed_from_total(
    monkeypatch: pytest.MonkeyPatch,
    budget_seconds: float | None,
    total: float,
    elapsed: float,
    expected_remaining: float,
) -> None:
    """话术剩余预算 = 整请求总预算 - 回查与判定耗时；耗尽按 0 交给生成侧降级。"""
    monkeypatch.setattr(settings, "DEC_TOTAL_BUDGET_SECONDS", total)
    records = _install_stubs(monkeypatch)
    ticks = iter([100.0, 100.0 + elapsed])
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))

    await service_module.evaluate_chat(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        scene="CHAT",
        message="怎么绑定？",
        selected_task_ref="t2",
        budget_seconds=budget_seconds,
    )

    answer_call = records["answer"][0]
    assert answer_call["remaining_budget"] == pytest.approx(expected_remaining)
    assert answer_call["message"] == "怎么绑定？"
    assert answer_call["selected_task_ref"] == "t2"
    assert answer_call["gaps"] == ["前置任务尚未完成"]
    assert answer_call["event"] is False


@pytest.mark.parametrize(
    "error",
    [
        DecConfigNotFoundError(),
        DecFactsExpiredError(),
        DecVersionMismatchError(),
        DecServiceUnavailableError(),
    ],
    ids=["config-not-found", "facts-expired", "version-mismatch", "service-unavailable"],
)
async def test_load_errors_propagate_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    error: DecDecisionError,
) -> None:
    """回查层抛出的领域异常原样上抛，由契约适配层负责翻译。"""
    async def failing_load(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        raise error

    monkeypatch.setattr(service_module, "load_decision_inputs", failing_load)
    with pytest.raises(type(error)) as exc_info:
        await service_module.evaluate_chat(
            config_version=CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            scene="HOME",
        )
    assert exc_info.value is error

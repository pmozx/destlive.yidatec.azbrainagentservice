"""预测 02 事件决策业务域单测：判定编排、无卡不生成话术与回放比对顺序。"""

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
    DecDecisionError,
    DecEventIdentityConflictError,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
)
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    OTHER_CONFIG_VERSION,
    expected_open_first_body,
    facts,
    facts_data,
    snapshot,
)


def _install_decision_stubs(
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


def _install_replay_stub(
    monkeypatch: pytest.MonkeyPatch,
    *,
    facts_obj: Any = None,
    error: Exception | None = None,
) -> list[dict[str, Any]]:
    """替换 04 单拉接缝：记录入参并按需返回事实或抛出领域异常。"""
    records: list[dict[str, Any]] = []
    resolved_facts = facts() if facts_obj is None else facts_obj

    async def fake_load_facts(
        facts_ref: str,
        *,
        budget_seconds: float | None = None,
    ) -> Any:
        records.append({"facts_ref": facts_ref, "budget_seconds": budget_seconds})
        if error is not None:
            raise error
        return resolved_facts

    monkeypatch.setattr(service_module, "load_facts_snapshot", fake_load_facts)
    return records


async def test_event_with_cards_returns_cards_journeys_event_answer_and_cycle_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有卡事件：返回全集卡片、旅程与「推荐任务已更新」话术，并带回事实周期引用。"""
    records = _install_decision_stubs(monkeypatch)
    result = await service_module.evaluate_event(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
    )
    expected = expected_open_first_body()
    assert [asdict(journey) for journey in result.journeys] == expected["journeys"]
    assert [asdict(card) for card in result.cards] == expected["cards"]
    assert result.answer == "推荐任务已更新：首次触达用户、Authenticator 配置。"
    assert result.cycle_ref == "cycle-20261213"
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


async def test_event_without_cards_returns_empty_answer_without_generating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无卡事件：answer 为空串、cards 为空、不调用话术生成，旅程仍返回。"""
    all_completed = facts_data(
        completed=("welcome", "mfa", "password", "tools", "receipt")
    )
    _install_decision_stubs(monkeypatch, facts_obj=facts(all_completed))

    async def fail_answer(**_kwargs: Any) -> str:
        raise AssertionError("02 无卡时不应调用话术生成")

    monkeypatch.setattr(service_module, "generate_answer", fail_answer)
    result = await service_module.evaluate_event(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
    )
    assert result.cards == []
    assert result.answer == ""
    assert [asdict(journey) for journey in result.journeys] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": [],
            "completed": True,
            "reason": "所有必需任务均已完成。",
        }
    ]
    assert result.cycle_ref == "cycle-20261213"


async def test_event_with_cards_calls_generate_answer_in_event_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有卡事件沿用语术生成接缝：以 02 视角（event=True、scene=HOME）调用。"""
    _install_decision_stubs(monkeypatch)
    calls: list[dict[str, Any]] = []

    async def fake_answer(**kwargs: Any) -> str:
        calls.append(kwargs)
        return "桩话术"

    monkeypatch.setattr(service_module, "generate_answer", fake_answer)
    result = await service_module.evaluate_event(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
    )
    assert result.answer == "桩话术"
    assert len(calls) == 1
    assert calls[0]["scene"] == "HOME"
    assert calls[0]["event"] is True
    assert len(calls[0]["cards"]) == 2
    assert len(calls[0]["journeys"]) == 1


async def test_event_budget_seconds_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """总预算覆盖值原样传给回查层；未传时保持 None 由配置决定。"""
    records = _install_decision_stubs(monkeypatch)
    await service_module.evaluate_event(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        budget_seconds=1.5,
    )
    assert records["load"][0]["budget_seconds"] == 1.5


async def test_event_answer_remaining_budget_deducts_elapsed_from_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """02 有卡时话术同样吃整请求剩余预算，入参只含事件视角与判定只读上下文。"""
    records = _install_decision_stubs(monkeypatch)
    ticks = iter([200.0, 202.5])
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(settings, "DEC_TOTAL_BUDGET_SECONDS", 10.0)

    await service_module.evaluate_event(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
    )

    answer_call = records["answer"][0]
    assert answer_call["remaining_budget"] == pytest.approx(7.5)
    assert answer_call["scene"] == "HOME"
    assert answer_call["message"] == "" and answer_call["selected_task_ref"] is None
    assert answer_call["event"] is True
    assert answer_call["gaps"] == ["前置任务尚未完成"]


@pytest.mark.parametrize(
    "error",
    [
        DecFactsExpiredError(),
        DecVersionMismatchError(),
        DecServiceUnavailableError(),
    ],
    ids=["facts-expired", "version-mismatch", "service-unavailable"],
)
async def test_event_load_errors_propagate_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    error: DecDecisionError,
) -> None:
    """回查层抛出的领域异常原样上抛，由契约适配层负责翻译。"""

    async def failing_load(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        raise error

    monkeypatch.setattr(service_module, "load_decision_inputs", failing_load)
    with pytest.raises(type(error)) as exc_info:
        await service_module.evaluate_event(
            config_version=CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
        )
    assert exc_info.value is error


async def test_verify_event_replay_loads_facts_and_passes_when_identity_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回放校验只单拉 04：周期与版本一致时正常返回，预算覆盖值透传。"""
    records = _install_replay_stub(monkeypatch)
    await service_module.verify_event_replay(
        config_version=CONFIG_VERSION,
        facts_ref=FACTS_REF_OPEN_FIRST,
        receipt_cycle_ref="cycle-20261213",
        receipt_config_version=CONFIG_VERSION,
        budget_seconds=2.5,
    )
    assert records == [{"facts_ref": FACTS_REF_OPEN_FIRST, "budget_seconds": 2.5}]


async def test_verify_event_replay_cycle_mismatch_raises_identity_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """04 的 cycle_ref 与首次回执不一致：抛身份冲突领域异常。"""
    _install_replay_stub(monkeypatch)
    with pytest.raises(DecEventIdentityConflictError):
        await service_module.verify_event_replay(
            config_version=CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            receipt_cycle_ref="cycle-other",
            receipt_config_version=CONFIG_VERSION,
        )


async def test_verify_event_replay_receipt_version_mismatch_raises_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本次 config_version 与首次回执不一致：即便 04 也是新版本，仍抛版本不一致。"""
    _install_replay_stub(
        monkeypatch,
        facts_obj=facts(facts_data(config_version=OTHER_CONFIG_VERSION)),
    )
    with pytest.raises(DecVersionMismatchError):
        await service_module.verify_event_replay(
            config_version=OTHER_CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            receipt_cycle_ref="cycle-20261213",
            receipt_config_version=CONFIG_VERSION,
        )


async def test_verify_event_replay_facts_version_mismatch_raises_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回执版本与本次一致但 04 返回的 config_version 不一致：抛版本不一致。"""
    _install_replay_stub(
        monkeypatch,
        facts_obj=facts(facts_data(config_version=OTHER_CONFIG_VERSION)),
    )
    with pytest.raises(DecVersionMismatchError):
        await service_module.verify_event_replay(
            config_version=CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            receipt_cycle_ref="cycle-20261213",
            receipt_config_version=CONFIG_VERSION,
        )


async def test_verify_event_replay_checks_cycle_before_receipt_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """周期冲突与版本冲突同时存在时，固定顺序先判 cycle_ref 身份冲突。"""
    _install_replay_stub(
        monkeypatch,
        facts_obj=facts(
            facts_data(cycle_ref="cycle-other", config_version=OTHER_CONFIG_VERSION)
        ),
    )
    with pytest.raises(DecEventIdentityConflictError):
        await service_module.verify_event_replay(
            config_version=OTHER_CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            receipt_cycle_ref="cycle-20261213",
            receipt_config_version=CONFIG_VERSION,
        )


@pytest.mark.parametrize(
    "error",
    [DecFactsExpiredError(), DecServiceUnavailableError()],
    ids=["facts-expired", "service-unavailable"],
)
async def test_verify_event_replay_propagates_facts_errors_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    error: DecDecisionError,
) -> None:
    """04 单拉的领域异常原样上抛，由契约适配层映射为 410 / 503。"""
    _install_replay_stub(monkeypatch, error=error)
    with pytest.raises(type(error)) as exc_info:
        await service_module.verify_event_replay(
            config_version=CONFIG_VERSION,
            facts_ref=FACTS_REF_OPEN_FIRST,
            receipt_cycle_ref="cycle-20261213",
            receipt_config_version=CONFIG_VERSION,
        )
    assert exc_info.value is error

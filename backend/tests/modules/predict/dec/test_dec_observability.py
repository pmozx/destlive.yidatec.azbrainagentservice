"""预测请求观测收集器单测：字段恒定、只收标识、计数口径、异常吞掉与上下文作用域。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from app.modules.predict.dec import config_cache
from app.modules.predict.dec import observability as obs_module
from app.modules.predict.dec.observability import (
    DEC_OBSERVE_TAG,
    DecRequestObservation,
    current_observation,
    observation_scope,
    record_answer_source,
    record_cache_hit,
    record_cards,
    record_outbound_ms,
    record_response_body,
    record_retry,
    record_scene,
)
from app.modules.predict.dec.schema import JourneyState, TaskCard
from tests.modules.predict.dec_support import RecordingLogger, snapshot


def _card(*matched: str) -> TaskCard:
    """构造一张只关心规则命中列表的领域卡片。"""
    return TaskCard(
        type="TASK",
        journey_instance_id="ji1",
        stage_id="d1",
        node_id="n1",
        task_ref="t1",
        title="节点",
        description="指引",
        reason="原因",
        matched_rule_ids=list(matched),
        actions=[],
    )


def test_fields_always_present_with_defaults() -> None:
    """空观测的字段字典也包含全部键，计数按零、来源与结果码为 None。"""
    fields = DecRequestObservation().fields()
    for key in (
        "request_id",
        "event_id",
        "config_version",
        "facts_ref",
        "scene",
        "outbound_ms",
        "cache_hit",
        "retry_count",
        "rule_hits",
        "card_count",
        "answer_source",
        "result_code",
        "http_status",
    ):
        assert key in fields, f"缺字段 {key}"
    assert fields["outbound_ms"] == 0
    assert fields["cache_hit"] is False
    assert fields["retry_count"] == 0
    assert fields["rule_hits"] == 0
    assert fields["card_count"] == 0
    assert fields["answer_source"] is None
    assert fields["result_code"] is None


def test_absorb_request_body_only_takes_identifiers() -> None:
    """从正文只抽标识与场景：message、卡片、员工档案等字段完全不吸收。"""
    obs = DecRequestObservation()
    obs.absorb_request_body(
        {
            "request_id": " req-1 ",
            "config_version": "a" * 64,
            "facts_ref": "00000000-0000-4000-8000-000000000017",
            "scene": "CHAT",
            "message": "如何配置 Authenticator？-机密",
            "selected_task_ref": "t2",
            "cards": [{"title": "卡片标题"}],
            "employee": {"region": "上海"},
            "event": {"id": "ev-1", "type": "TASK_COMPLETED", "subject_ref": "d-ipad"},
        }
    )

    fields = obs.fields()
    assert fields["request_id"] == " req-1 ", "原值不裁剪"
    assert fields["config_version"] == "a" * 64
    assert fields["facts_ref"] == "00000000-0000-4000-8000-000000000017"
    assert fields["scene"] == "CHAT"
    assert fields["event_id"] == "ev-1"
    serialized = str(fields)
    for forbidden in ("机密", "Authenticator", "t2", "卡片标题", "上海", "TASK_COMPLETED", "d-ipad"):
        assert forbidden not in serialized


@pytest.mark.parametrize("payload", [None, [], "text", 123], ids=["none", "list", "text", "number"])
def test_absorb_request_body_ignores_non_objects(payload: Any) -> None:
    """非对象正文不写任何标识，也不抛异常。"""
    obs = DecRequestObservation()
    obs.absorb_request_body(payload)
    assert obs.fields()["request_id"] is None


def test_absorb_request_body_ignores_invalid_identifier_shapes() -> None:
    """非字符串、空白串与缺 event.id 的正文不写入脏值。"""
    obs = DecRequestObservation()
    obs.absorb_request_body(
        {
            "request_id": "   ",
            "config_version": 123,
            "facts_ref": None,
            "scene": "",
            "event": {"id": 42},
        }
    )
    assert obs.request_id is None
    assert obs.config_version is None
    assert obs.facts_ref is None
    assert obs.scene is None
    assert obs.event_id is None


def test_record_cards_counts_cards_and_distinct_rule_hits() -> None:
    """卡片数按返回卡片条数；规则命中数按 matched_rule_ids 去重。"""
    obs = DecRequestObservation()
    obs.record_cards([_card("account"), _card("account", "mix"), _card()])
    assert obs.card_count == 3
    assert obs.rule_hits == 2

    obs.record_cards([])
    assert obs.card_count == 0
    assert obs.rule_hits == 0


def test_record_response_body_reads_receipt_shape() -> None:
    """回放路径从回执响应体补齐卡片数与规则命中数；形状非法时忽略。"""
    obs = DecRequestObservation()
    obs.record_response_body(
        {
            "cards": [
                {"matched_rule_ids": ["r1"]},
                {"matched_rule_ids": ["r1", "r2"]},
                {"matched_rule_ids": []},
            ]
        }
    )
    assert obs.card_count == 3
    assert obs.rule_hits == 2

    obs.record_response_body({"cards": "bad"})
    obs.record_response_body(None)
    assert obs.card_count == 3, "形状非法不得覆盖旧值"


def test_record_scalar_fields_and_finish() -> None:
    """场景、出站耗时、重试、缓存命中、话术来源与结果码按口径落字段。"""
    obs = DecRequestObservation()
    obs.record_scene("CHAT")
    obs.record_scene("")
    obs.record_outbound_ms(12.6)
    obs.record_outbound_ms(-5.0)
    obs.record_retry()
    obs.record_retry()
    obs.record_cache_hit(True)
    obs.record_answer_source("model")
    obs.record_answer_source("other")
    obs.finish(status_code=200, result_code="OK")

    fields = obs.fields()
    assert fields["scene"] == "CHAT"
    assert fields["outbound_ms"] == 13
    assert fields["retry_count"] == 2
    assert fields["cache_hit"] is True
    assert fields["answer_source"] == "model"
    assert fields["http_status"] == 200
    assert fields["result_code"] == "OK"

    obs.record_answer_source("fallback")
    assert obs.fields()["answer_source"] == "fallback"


def test_log_uses_fixed_tag_and_swallows_sink_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """观测行带固定前缀与完整字典；logger 抛异常也不能外溢。"""
    records: list[tuple[str, tuple[Any, ...]]] = []
    recorder = RecordingLogger()
    original_info = recorder.info

    def capture(message: str, *args: Any, **kwargs: Any) -> None:
        records.append((message, args))
        original_info(message, *args, **kwargs)

    recorder.info = capture  # type: ignore[method-assign]
    monkeypatch.setattr(obs_module, "logger", recorder)
    obs = DecRequestObservation()
    obs.record_scene("HOME")
    obs.finish(status_code=200, result_code="OK")
    obs.log()

    assert len(records) == 1
    message, args = records[0]
    assert message == "{} {}"
    assert args[0] == DEC_OBSERVE_TAG
    assert args[1]["scene"] == "HOME"

    class _Boom:
        def info(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("sink 挂了")

    monkeypatch.setattr(obs_module, "logger", _Boom())
    obs.log()  # 不抛即通过


def test_scope_helpers_noop_outside_and_restore_nested_scope() -> None:
    """无请求作用域时写入静默跳过；嵌套作用域退出后恢复外层观测。"""
    outer = DecRequestObservation()
    inner = DecRequestObservation()
    record_retry()
    record_cache_hit(True)
    record_answer_source("model")
    assert current_observation() is None

    with observation_scope(outer):
        record_scene("CHAT")
        record_outbound_ms(1.0)
        record_cards([_card("r1")])
        record_response_body({"cards": [{"matched_rule_ids": ["r1"]}]})
        with observation_scope(inner):
            record_retry()
            record_answer_source("fallback")
            assert current_observation() is inner
        assert current_observation() is outer
        record_retry()
    assert current_observation() is None

    assert outer.fields()["scene"] == "CHAT"
    assert outer.fields()["retry_count"] == 1
    assert outer.fields()["answer_source"] is None
    assert inner.fields()["retry_count"] == 1
    assert inner.fields()["answer_source"] == "fallback"


def test_scope_swallows_record_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """写入动作抛异常时被吞掉，不影响请求主链路。"""
    obs = DecRequestObservation()

    def _boom(source: str) -> None:
        raise RuntimeError("采集失败")

    monkeypatch.setattr(obs, "record_answer_source", _boom)
    with observation_scope(obs):
        record_answer_source("model")
    assert obs.answer_source is None


@pytest.fixture
def _fresh_cache() -> Iterator[None]:
    """独占空 03 缓存，避免计数器相互污染。"""
    config_cache.reset_dec_config_cache()
    yield
    config_cache.reset_dec_config_cache()


async def test_config_cache_counts_hit_and_miss(_fresh_cache: None) -> None:
    """03 缓存命中 / 未命中都计数，并同步写入当前请求观测。"""
    snap = snapshot()

    async def loader() -> Any:
        return snap

    first_obs = DecRequestObservation()
    with observation_scope(first_obs):
        assert await config_cache.get_or_load("v" * 64, loader) is snap
    assert first_obs.fields()["cache_hit"] is False
    assert config_cache.cache_counts() == {"hit": 0, "miss": 1}

    second_obs = DecRequestObservation()
    with observation_scope(second_obs):
        assert await config_cache.get_or_load("v" * 64, loader) is snap
    assert second_obs.fields()["cache_hit"] is True
    assert config_cache.cache_counts() == {"hit": 1, "miss": 1}

    config_cache.reset_dec_config_cache()
    assert config_cache.cache_counts() == {"hit": 0, "miss": 0}


def test_observation_ignores_journey_objects() -> None:
    """旅程对象不参与观测计数：卡片为唯一计数来源。"""
    obs = DecRequestObservation()
    obs.record_cards([JourneyState("ji1", ["d1"], False, "原因")])  # type: ignore[list-item]
    assert obs.card_count == 1
    assert obs.rule_hits == 0

"""`POST /v3/dec/events` 幂等与自定义回放矩阵：只调 04、冲突顺序、台账不动与首败释放。"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.modules.system.idempotency.crud import STATUS_SUCCEEDED
from app.modules_api.base.errors import (
    FACTS_EXPIRED,
    IDEMPOTENCY_CONFLICT,
    INVALID_REQUEST,
    SERVICE_UNAVAILABLE,
    VERSION_MISMATCH,
)
from app.modules_api.base.idempotency import SCOPE_EVENT
from app.modules_api.predict.dec import controller as controller_module
from app.modules_api.predict.dec.schema import DecEventRequest, event_identity_projection
from app.modules.predict.dec import config_cache
from app.modules.predict.dec import service as service_module
from app.utils.common_util import canonical_json_sha256
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    OTHER_CONFIG_VERSION,
    RecordingLogger,
    config_envelope,
    expected_event_open_first_body,
    facts_data,
    facts_envelope,
)
from tests.modules_api.predict.dec_support import (
    EVENT_ID,
    EVENT_REQUEST_ID,
    DecEndpointEnv,
    assert_dec_error,
    capture_audits,
    config_calls,
    dec_environment,
    event_detail,
    event_payload,
    facts_calls,
    install_dec_transport,
    make_dec_handler,
    post_dec_event,
)

#: 回放请求换一个请求编号与事实引用：身份投影不含二者，应命中回放并替换三键
SECOND_REQUEST_ID = "req-ev-2"
SECOND_FACTS_REF = "00000000-0000-4000-8000-000000000099"


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个幂等用例独占空配置缓存、内存 nonce / 幂等台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


def _event_digest(payload: dict[str, Any]) -> str:
    """按请求模型归一口径计算 02 事件身份投影摘要。"""
    model = DecEventRequest.model_validate(payload)
    return canonical_json_sha256(event_identity_projection(model.event))


def _snapshot_row(row: Any) -> tuple[Any, ...] | None:
    """记录台账行全部字段快照（含存在态），用于断言回放前后完全未改动。"""
    if row is None:
        return None
    return (
        row.scope,
        row.biz_id,
        row.body_hash,
        row.status,
        copy.deepcopy(row.result_ref),
        row.created_time,
        row.expires_at,
    )


def _replay_payload(**overrides: Any) -> dict[str, Any]:
    """与首次默认事件同身份、仅换请求编号与事实引用的回放请求体。"""
    body = event_payload(request_id=SECOND_REQUEST_ID, facts_ref=SECOND_FACTS_REF)
    body.update(overrides)
    return body


async def test_replay_calls_only_facts_and_replaces_three_keys_preserving_decision(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """同事件同身份重发：只调 04、不调 03/引擎/话术，替换三键并保留首次决定与台账行。"""
    captured = capture_audits(monkeypatch)
    first = await post_dec_event()
    assert first.status_code == 200
    first_body = first.json()
    assert first_body == expected_event_open_first_body(EVENT_REQUEST_ID)
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    assert len(config_calls(dec_env.calls)) == 1
    assert len(facts_calls(dec_env.calls)) == 1
    outbound_before = len(dec_env.calls)

    # 清掉 03 缓存，任何再次拉 03 的行为都会留下出站记录
    config_cache.reset_dec_config_cache()

    async def fail_evaluate(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("回放不应运行确定性引擎")

    async def fail_answer(**_kwargs: Any) -> str:
        raise AssertionError("回放不应调用话术生成")

    monkeypatch.setattr(service_module, "evaluate", fail_evaluate)
    monkeypatch.setattr(service_module, "generate_answer", fail_answer)

    second = await post_dec_event(_replay_payload())

    assert second.status_code == 200
    assert second.headers.get("x-idempotent-replay") == "true"
    replayed = second.json()
    assert replayed == {
        **first_body,
        "request_id": SECOND_REQUEST_ID,
        "facts_ref": SECOND_FACTS_REF,
    }
    assert replayed["config_version"] == CONFIG_VERSION
    assert replayed["event_id"] == EVENT_ID
    assert replayed["journeys"] == first_body["journeys"]
    assert replayed["answer"] == first_body["answer"]
    assert replayed["cards"] == first_body["cards"]

    assert len(config_calls(dec_env.calls)) == 1
    assert len(facts_calls(dec_env.calls)) == 2
    assert len(dec_env.calls) == outbound_before + 1
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []

    assert len(captured) == 2
    replay_record = captured[1]
    assert replay_record["status"] == 0
    assert replay_record["response_code"] == 200
    assert replay_record["request_path"] == "/v3/dec/events"
    assert replay_record["response_json"] == replayed


async def test_repeated_event_displays_once_baseline(
    dec_env: DecEndpointEnv,
) -> None:
    """契约基线「重复事件只展示一次」：同事件重发回放并且只登记一次成功回执。"""
    first = await post_dec_event(event_payload(request_id="req-ev-a"))
    second = await post_dec_event(event_payload(request_id="req-ev-b"))

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.headers.get("x-idempotent-replay") is None
    assert second.headers.get("x-idempotent-replay") == "true"
    assert first.json()["cards"] == second.json()["cards"]
    assert first.json()["journeys"] == second.json()["journeys"]
    assert first.json()["answer"] == second.json()["answer"]
    assert first.json()["event_id"] == second.json()["event_id"] == EVENT_ID
    assert len(config_calls(dec_env.calls)) == 1
    assert len(facts_calls(dec_env.calls)) == 2
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


@pytest.mark.parametrize(
    ("case_label", "event_override"),
    [
        ("different-type", event_detail(id=EVENT_ID, type="DEVICE_CHANGED")),
        ("different-subject", event_detail(id=EVENT_ID, subject_ref="d-other")),
        ("empty-subject", event_detail(id=EVENT_ID, subject_ref="")),
        (
            "different-occurred-at",
            event_detail(id=EVENT_ID, occurred_at="2026-12-16T09:00:01+08:00"),
        ),
    ],
    ids=["different-type", "different-subject", "empty-subject", "different-occurred-at"],
)
async def test_event_identity_mismatch_returns_409_conflict_without_outbound(
    dec_env: DecEndpointEnv,
    case_label: str,
    event_override: dict[str, Any],
) -> None:
    """同 event.id 异类型 / 异主体 / 异发生时间：摘要不同直接 409，不出站、台账行不动。"""
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    outbound_before = len(dec_env.calls)

    response = await post_dec_event(
        event_payload(request_id=SECOND_REQUEST_ID, event=event_override)
    )

    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(dec_env.calls) == outbound_before
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_replay_cycle_ref_mismatch_returns_409_idempotency_conflict(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回放时 04 的 cycle_ref 与回执不一致：409 IDEMPOTENCY_CONFLICT，只读 04、台账不动。"""
    state = {"cycle": "cycle-20261213"}

    async def facts_spec(_request: httpx.Request) -> dict[str, Any]:
        return facts_envelope(facts_data(cycle_ref=state["cycle"]))

    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=facts_spec),
    )
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    state["cycle"] = "cycle-other"

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(config_calls(calls)) == 1
    assert len(facts_calls(calls)) == 2
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_replay_receipt_version_mismatch_returns_409_version_mismatch(
    dec_env: DecEndpointEnv,
) -> None:
    """本次 config_version 与首次回执不一致：409 VERSION_MISMATCH，只读 04、台账不动。"""
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])

    response = await post_dec_event(
        _replay_payload(config_version=OTHER_CONFIG_VERSION)
    )

    assert_dec_error(
        response,
        status_code=409,
        code=VERSION_MISMATCH,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(config_calls(dec_env.calls)) == 1
    assert len(facts_calls(dec_env.calls)) == 2
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_replay_facts_version_mismatch_returns_409_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回执版本与本次一致但 04 返回的 config_version 不一致：409 VERSION_MISMATCH。"""
    state = {"version": CONFIG_VERSION}

    async def facts_spec(_request: httpx.Request) -> dict[str, Any]:
        return facts_envelope(facts_data(config_version=state["version"]))

    install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=facts_spec),
    )
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    state["version"] = OTHER_CONFIG_VERSION

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=409,
        code=VERSION_MISMATCH,
        request_id=SECOND_REQUEST_ID,
    )
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_replay_cycle_conflict_wins_over_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回放冲突顺序固定：cycle_ref 不一致优先于版本不一致，落 IDEMPOTENCY_CONFLICT。"""
    state = {"cycle": "cycle-20261213", "version": CONFIG_VERSION}

    async def facts_spec(_request: httpx.Request) -> dict[str, Any]:
        return facts_envelope(
            facts_data(cycle_ref=state["cycle"], config_version=state["version"])
        )

    install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=facts_spec),
    )
    first = await post_dec_event()
    assert first.status_code == 200
    state["cycle"] = "cycle-other"
    state["version"] = OTHER_CONFIG_VERSION

    response = await post_dec_event(
        _replay_payload(config_version=OTHER_CONFIG_VERSION)
    )

    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_replay_facts_expired_passes_through_410_and_keeps_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回放时 04 业务 410 透传 410 FACTS_EXPIRED：不拉 03、台账行原样保留。"""
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    replay_calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(
            config=config_envelope(),
            facts=facts_envelope(code=410, msg="过期"),
        ),
    )

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=410,
        code=FACTS_EXPIRED,
        request_id=SECOND_REQUEST_ID,
    )
    assert config_calls(replay_calls) == []
    assert len(facts_calls(replay_calls)) == 1
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


@pytest.mark.parametrize(
    "failure_spec",
    [
        facts_envelope(code=404, msg="事实不存在"),
        facts_envelope(code=500, msg="内部错误"),
        httpx.Response(500, json={"code": 500, "msg": "err"}),
    ],
    ids=["business-404", "business-500", "http-500"],
)
async def test_replay_facts_other_failures_return_503_and_keep_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    failure_spec: Any,
) -> None:
    """回放时 04 其他失败（业务 404 / 5xx / HTTP 5xx）统一 503，台账行原样保留。"""
    first = await post_dec_event()
    assert first.status_code == 200
    row_before = _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)])
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    replay_calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=failure_spec),
    )

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=SECOND_REQUEST_ID,
    )
    assert config_calls(replay_calls) == []
    assert len(facts_calls(replay_calls)) == 1
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


_CORRUPTIONS = (
    "missing-identity",
    "identity-not-dict",
    "identity-none",
    "missing-cycle-ref",
    "non-string-config-version",
    "empty-event-type",
)


def _corrupt_identity(result_ref: dict[str, Any], kind: str) -> None:
    """按用例构造损坏的 `event_identity` 回执结构。"""
    if kind == "missing-identity":
        result_ref.pop("event_identity")
        return
    if kind == "identity-not-dict":
        result_ref["event_identity"] = "bad"
        return
    if kind == "identity-none":
        result_ref["event_identity"] = None
        return
    identity = result_ref["event_identity"]
    if kind == "missing-cycle-ref":
        identity.pop("cycle_ref")
    elif kind == "non-string-config-version":
        identity["config_version"] = 123
    elif kind == "empty-event-type":
        identity["event_type"] = ""
    else:
        raise AssertionError(f"未知损坏类型：{kind}")


@pytest.mark.parametrize("corruption", _CORRUPTIONS, ids=list(_CORRUPTIONS))
async def test_replay_corrupt_event_identity_returns_503_without_recompute_or_invalidation(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    corruption: str,
) -> None:
    """回执 event_identity 缺失或损坏：记错误日志并 503，不重算、不出站、台账行不动。"""
    logs = RecordingLogger()
    monkeypatch.setattr(controller_module, "logger", logs)
    first = await post_dec_event()
    assert first.status_code == 200
    row = dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]
    assert isinstance(row.result_ref, dict)
    _corrupt_identity(row.result_ref, corruption)
    row_before = _snapshot_row(row)
    outbound_before = len(dec_env.calls)
    config_cache.reset_dec_config_cache()

    async def fail_evaluate(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("回执损坏时不应自动重算")

    async def fail_answer(**_kwargs: Any) -> str:
        raise AssertionError("回执损坏时不应调用话术生成")

    monkeypatch.setattr(service_module, "evaluate", fail_evaluate)
    monkeypatch.setattr(service_module, "generate_answer", fail_answer)

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(dec_env.calls) == outbound_before
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []
    assert any("event_identity" in record for record in logs.records)


async def test_replay_non_dict_result_ref_returns_503_without_touching_row(
    dec_env: DecEndpointEnv,
) -> None:
    """回执 result_ref 整体损坏为非对象：同样 503，不重算、台账行不动。"""
    first = await post_dec_event()
    assert first.status_code == 200
    row = dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]
    row.result_ref = "broken"  # type: ignore[assignment]
    row_before = _snapshot_row(row)
    outbound_before = len(dec_env.calls)

    response = await post_dec_event(_replay_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=SECOND_REQUEST_ID,
    )
    assert len(dec_env.calls) == outbound_before
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []


async def test_event_resend_while_processing_returns_409_conflict_without_touching_row(
    dec_env: DecEndpointEnv,
) -> None:
    """同事件仍在处理中：409 IDEMPOTENCY_CONFLICT，台账行保持 processing，不出站。"""
    payload = event_payload()
    row = dec_env.ledger.seed_processing(
        scope=SCOPE_EVENT,
        biz_id=EVENT_ID,
        body_hash=_event_digest(payload),
    )
    row_before = _snapshot_row(row)

    response = await post_dec_event(payload)

    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=EVENT_REQUEST_ID,
    )
    assert _snapshot_row(dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]) == row_before
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.release_calls == []
    assert dec_env.calls == []


async def test_event_first_transient_failure_releases_reservation_and_retry_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """02 首次瞬时失败（04 HTTP 500）释放预约不写回执，同一事件重试可重新受理。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    state = {"fail": True}

    async def facts_spec(_request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500, json={"code": 500, "msg": "err"})
        return httpx.Response(200, json=facts_envelope())

    install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=facts_spec),
    )

    first = await post_dec_event()
    assert_dec_error(
        first,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=EVENT_REQUEST_ID,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}

    state["fail"] = False
    second = await post_dec_event()

    assert second.status_code == 200
    assert second.json() == expected_event_open_first_body(EVENT_REQUEST_ID)
    assert dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)].status == STATUS_SUCCEEDED
    assert len(dec_env.ledger.complete_calls) == 1


async def test_event_invalid_before_reservation_never_touches_ledger(
    dec_env: DecEndpointEnv,
) -> None:
    """字段校验失败先于预约：400 INVALID_REQUEST 且不产生预约或释放记录。"""
    payload = event_payload(event=event_detail(id="   "))

    response = await post_dec_event(payload)

    assert_dec_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        request_id=EVENT_REQUEST_ID,
    )
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.release_calls == []
    assert dec_env.ledger.rows == {}

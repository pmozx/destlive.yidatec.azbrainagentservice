"""`POST /v3/dec/events` 接口矩阵：路由登记、端到端成功体、入参边角与展示口径。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app import create_app
from app.config.setting import settings
from app.core.security_signature import SIGNATURE_HEADERS
from app.modules.system.idempotency.crud import STATUS_SUCCEEDED
from app.modules_api.base.errors import (
    INVALID_REQUEST,
    INVALID_SIGNATURE,
)
from app.modules_api.base.idempotency import SCOPE_EVENT
from app.modules_api.predict.dec.controller import DecRouter
from app.modules_api.predict.dec.route import DecContractApiRoute
from app.modules_api.predict.dec.schema import DecEventRequest, event_identity_projection
from app.modules_api.router import DEC_DOMAIN_CONTROLLERS, DOMAIN_CONTROLLERS
from app.modules.predict.dec import service as service_module
from app.utils.common_util import canonical_json_sha256
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_REOPEN,
    config_envelope,
    expected_event_open_first_body,
    expected_event_reopen_body,
    facts_data,
    facts_envelope,
    facts_reopen_data,
)
from tests.modules_api.predict.dec_support import (
    CLIENT_ID,
    ENDPOINT,
    EVENT_ENDPOINT,
    EVENT_ID,
    EVENT_OCCURRED_AT,
    EVENT_REQUEST_ID,
    EVENT_SUBJECT_REF,
    EVENT_SUMMARY,
    DecEndpointEnv,
    assert_dec_error,
    assert_security_check,
    capture_audits,
    configure_dec_settings,
    dec_environment,
    encode_body,
    event_detail,
    event_payload,
    facts_calls,
    install_dec_transport,
    make_dec_handler,
    post_dec_event,
    redacted_body,
    signed_headers,
)

#: 契约路由总数（/v1 26 条 + /v3 2 条）
_LIVE_ROUTE_COUNT = 28
#: 非对象 JSON 正文的 Pydantic 固定文案
_NON_OBJECT_MESSAGE = "Input should be a valid dictionary or object to extract fields from"
#: 02 契约允许的事件类型枚举五值
_EVENT_TYPES = (
    "TASK_COMPLETED",
    "DEVICE_CHANGED",
    "CONFIG_CHANGED",
    "EMPLOYEE_FACT_CHANGED",
    "TIME_TICK",
)


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个接口用例独占空配置缓存、内存 nonce / 幂等台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


def _event_digest(payload: dict[str, object]) -> str:
    """按请求模型归一口径计算 02 事件身份投影摘要。"""
    model = DecEventRequest.model_validate(payload)
    return canonical_json_sha256(event_identity_projection(model.event))


def test_event_router_registered_with_v3_prefix_and_openapi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """02 路由登记在 /v3 独立总表，OpenAPI 声明事件响应模型且 503 不出现 SHORTCUT_UNAVAILABLE。"""
    configure_dec_settings(monkeypatch)
    assert [route.path for route in DecRouter.routes] == [ENDPOINT, EVENT_ENDPOINT]
    assert isinstance(DecRouter.routes[1], DecContractApiRoute)

    schema = create_app().openapi()
    assert EVENT_ENDPOINT in schema["paths"]
    operation = schema["paths"][EVENT_ENDPOINT]["post"]
    assert operation["summary"] == EVENT_SUMMARY
    responses = operation["responses"]
    assert {"200", "400", "401", "404", "409", "410", "422", "503"} <= set(responses)
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/DecEventResponse"
    )
    for status_key in ("400", "401", "404", "409", "410", "422", "503"):
        ref = responses[status_key]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/DecErrorResponse")
    assert "SHORTCUT_UNAVAILABLE" not in responses["503"]["description"]
    event_schema = schema["components"]["schemas"]["DecEventResponse"]
    assert "event_id" in event_schema["properties"]

    live_count = sum(
        len(controller.routes)
        for routers in (DOMAIN_CONTROLLERS, DEC_DOMAIN_CONTROLLERS)
        for controllers in routers.values()
        for controller in controllers
    )
    assert live_count == _LIVE_ROUTE_COUNT


async def test_event_open_first_end_to_end_returns_event_body_receipt_and_audit(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """首登事件全链路：01 形状加 event_id、event_identity 回执、并行出站与脱敏审计。"""
    captured = capture_audits(monkeypatch)
    payload = event_payload()
    body = encode_body(payload)
    headers = signed_headers(body, path=EVENT_ENDPOINT)

    response = await post_dec_event(payload, body=body, headers=headers)

    expected = expected_event_open_first_body(EVENT_REQUEST_ID)
    assert response.status_code == 200
    assert response.headers.get("x-idempotent-replay") is None
    assert response.headers.get("www-authenticate") is None
    assert response.json() == expected
    assert set(response.json()) == {
        "request_id",
        "config_version",
        "facts_ref",
        "journeys",
        "answer",
        "cards",
        "event_id",
    }

    identity = {
        "event_id": EVENT_ID,
        "event_type": "TASK_COMPLETED",
        "subject_ref": EVENT_SUBJECT_REF,
        "occurred_at": EVENT_OCCURRED_AT,
        "cycle_ref": "cycle-20261213",
        "config_version": CONFIG_VERSION,
    }
    assert dec_env.ledger.reserve_calls == [
        {
            "scope": SCOPE_EVENT,
            "biz_id": EVENT_ID,
            "body_hash": _event_digest(payload),
            "ttl_days": None,
        }
    ]
    assert dec_env.ledger.complete_calls == [
        {
            "scope": SCOPE_EVENT,
            "biz_id": EVENT_ID,
            "body_hash": _event_digest(payload),
            "result": {
                "status_code": 200,
                "body": expected,
                "event_identity": identity,
            },
            "tombstone": False,
            "ttl_days": None,
        }
    ]
    assert dec_env.ledger.release_calls == []
    row = dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {
        "status_code": 200,
        "body": expected,
        "event_identity": identity,
    }

    assert len(dec_env.calls) == 2
    assert any("/dec-configs/v3/" in call["path"] for call in dec_env.calls)
    assert any("/dec-facts/v3/" in call["path"] for call in dec_env.calls)

    assert len(captured) == 1
    record = captured[0]
    assert record["username"] == f"client:{CLIENT_ID}"
    assert record["status"] == 0
    assert record["response_code"] == 200
    assert record["description"] == EVENT_SUMMARY
    assert record["request_path"] == EVENT_ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_query"] is None
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["response_json"] == expected
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == EVENT_REQUEST_ID
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=None,
    )


async def test_event_reopen_returns_password_reset_card_after_mfa_completed(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """契约基线「完成绑定后返回密码重置卡片」：MFA 完成后 TASK_COMPLETED 事件解锁密码重置。"""
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(facts_reopen_data())),
    )
    payload = event_payload(
        facts_ref=FACTS_REF_REOPEN,
        event=event_detail(id=EVENT_ID, type="TASK_COMPLETED"),
    )

    response = await post_dec_event(payload)

    expected = expected_event_reopen_body(EVENT_REQUEST_ID)
    assert response.status_code == 200
    assert response.json() == expected
    cards = response.json()["cards"]
    assert [card["node_id"] for card in cards] == ["welcome", "password"]
    password_card = cards[1]
    assert password_card["task_ref"] == "t3"
    assert password_card["title"] == "密码重置"
    assert password_card["reason"] == "前置任务「Authenticator 配置」已完成"
    assert [action["code"] for action in password_card["actions"]] == ["COMPLETE_TASK"]


async def test_event_types_share_display_signal_and_echo_event_id(
    dec_env: DecEndpointEnv,
) -> None:
    """五种事件类型入参均合法，展示口径只认当前可推荐卡片集合，并逐一回显 event_id。"""
    expected = expected_event_open_first_body(EVENT_REQUEST_ID, event_id="ev-type")
    expected_cards = expected["cards"]
    expected_journeys = expected["journeys"]
    for index, event_type in enumerate(_EVENT_TYPES):
        event_id = f"ev-type-{index}"
        payload = event_payload(
            request_id=f"req-type-{index}",
            event=event_detail(id=event_id, type=event_type),
        )
        response = await post_dec_event(payload)
        assert response.status_code == 200
        data = response.json()
        assert data["event_id"] == event_id
        assert data["cards"] == expected_cards
        assert data["journeys"] == expected_journeys
        assert data["answer"].startswith("推荐任务已更新：")


async def test_event_without_cards_returns_empty_answer_and_skips_answer_generation(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """02 无卡：answer 为空串、cards 为空、不调用模型侧话术且 journeys 仍返回。"""
    all_completed = facts_data(
        completed=("welcome", "mfa", "password", "tools", "receipt")
    )
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(all_completed)),
    )

    async def fail_answer(**_kwargs: object) -> str:
        raise AssertionError("02 无卡时不应调用话术生成")

    monkeypatch.setattr(service_module, "generate_answer", fail_answer)

    response = await post_dec_event()

    assert response.status_code == 200
    data = response.json()
    assert data["event_id"] == EVENT_ID
    assert data["answer"] == ""
    assert data["cards"] == []
    assert data["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": [],
            "completed": True,
            "reason": "所有必需任务均已完成。",
        }
    ]


async def test_event_bad_signature_returns_401_with_www_authenticate_and_audit(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """02 复用 01 验签：签名不符 401 INVALID_SIGNATURE、保留诊断头并落失败审计。"""
    captured = capture_audits(monkeypatch)
    payload = event_payload()
    body = encode_body(payload)
    headers = signed_headers(body, secret="wrong-secret", path=EVENT_ENDPOINT)

    response = await post_dec_event(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=401,
        code=INVALID_SIGNATURE,
        request_id=EVENT_REQUEST_ID,
    )
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 401
    assert record["security_check"]["signature_result"] == "failed"
    assert record["security_check"]["failure_code"] == INVALID_SIGNATURE
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []


_VALIDATION_CASES: list[tuple[str, dict[str, object]]] = [
    (
        "event-missing",
        {key: value for key, value in event_payload().items() if key != "event"},
    ),
    ("event-not-object", event_payload(event="bad")),
    (
        "event-id-missing",
        event_payload(
            event={
                key: value
                for key, value in event_detail().items()
                if key != "id"
            }
        ),
    ),
    ("event-id-blank", event_payload(event=event_detail(id="   "))),
    ("event-id-too-long", event_payload(event=event_detail(id="e" * 129))),
    ("event-id-not-string", event_payload(event=event_detail(id=123))),
    (
        "event-type-missing",
        event_payload(
            event={
                key: value
                for key, value in event_detail().items()
                if key != "type"
            }
        ),
    ),
    ("event-type-unknown", event_payload(event=event_detail(type="UNKNOWN"))),
    (
        "occurred-at-missing",
        event_payload(
            event={
                key: value
                for key, value in event_detail().items()
                if key != "occurred_at"
            }
        ),
    ),
    (
        "occurred-at-no-offset",
        event_payload(event=event_detail(occurred_at="2026-12-16T09:00:00")),
    ),
    (
        "occurred-at-pure-date",
        event_payload(event=event_detail(occurred_at="2026-12-16")),
    ),
    (
        "occurred-at-space-separator",
        event_payload(event=event_detail(occurred_at="2026-12-16 09:00:00+08:00")),
    ),
    (
        "occurred-at-garbage",
        event_payload(event=event_detail(occurred_at="not-a-time")),
    ),
    (
        "occurred-at-not-string",
        event_payload(event=event_detail(occurred_at=20261216)),
    ),
    ("subject-ref-not-string", event_payload(event=event_detail(subject_ref=123))),
    ("extra-top-level-field", event_payload(extra_field="x")),
    ("extra-event-field", event_payload(event=event_detail(extra_field="x"))),
]


@pytest.mark.parametrize(
    ("case_label", "payload"),
    _VALIDATION_CASES,
    ids=[case[0] for case in _VALIDATION_CASES],
)
async def test_event_validation_failures_return_400_without_touching_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case_label: str,
    payload: dict[str, object],
) -> None:
    """02 入参边角：统一 400 INVALID_REQUEST、回显 request_id，不预约也不出站。"""
    captured = capture_audits(monkeypatch)

    response = await post_dec_event(payload)

    assert_dec_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        request_id=EVENT_REQUEST_ID,
    )
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["request_path"] == EVENT_ENDPOINT
    assert record["description"].startswith(f"{EVENT_SUMMARY} | ")
    assert set(record["response_json"]) == {"error"}
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []


@pytest.mark.parametrize(
    "header_request_id",
    ["other-id", None],
    ids=["mismatch", "missing"],
)
async def test_event_request_id_header_mismatch_or_missing_returns_400_without_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    header_request_id: str | None,
) -> None:
    """02 同样要求 X-Request-Id 存在且等于正文 request_id；不符 400 且不触碰台账。"""
    payload = event_payload()
    body = encode_body(payload)
    headers = signed_headers(body, request_id=header_request_id, path=EVENT_ENDPOINT)

    response = await post_dec_event(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        request_id=EVENT_REQUEST_ID,
    )
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []


async def test_event_subject_ref_empty_forms_normalize_equally_and_replay(
    dec_env: DecEndpointEnv,
) -> None:
    """subject_ref 缺失 / null / 空串统一归一为 ""：不 400、摘要相同、重发命中回放。"""
    missing_detail = event_detail(id="ev-subject")
    missing_detail.pop("subject_ref")
    payloads = [
        event_payload(event=missing_detail),
        event_payload(event=event_detail(id="ev-subject", subject_ref="")),
        event_payload(event=event_detail(id="ev-subject", subject_ref=None)),
    ]

    responses = [await post_dec_event(payload) for payload in payloads]

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert responses[0].headers.get("x-idempotent-replay") is None
    assert responses[1].headers.get("x-idempotent-replay") == "true"
    assert responses[2].headers.get("x-idempotent-replay") == "true"
    row = dec_env.ledger.rows[(SCOPE_EVENT, "ev-subject")]
    assert row.result_ref is not None
    identity = row.result_ref["event_identity"]
    assert identity["subject_ref"] == ""
    digests = {call["body_hash"] for call in dec_env.ledger.reserve_calls}
    assert digests == {_event_digest(payloads[0])}


async def test_event_subject_ref_non_empty_kept_verbatim_without_length_limit(
    dec_env: DecEndpointEnv,
) -> None:
    """非空 subject_ref 原样保留且不设长度限制：超长值仍 200 并落入回执身份。"""
    long_subject = "s" * 300
    payload = event_payload(
        event=event_detail(id="ev-long-subject", subject_ref=long_subject)
    )

    response = await post_dec_event(payload)

    assert response.status_code == 200
    row = dec_env.ledger.rows[(SCOPE_EVENT, "ev-long-subject")]
    assert row.result_ref is not None
    assert row.result_ref["event_identity"]["subject_ref"] == long_subject


async def test_event_occurred_at_offsets_normalize_to_shanghai_and_replay(
    dec_env: DecEndpointEnv,
) -> None:
    """同一时刻的不同偏移写法规范化为 +08:00：摘要相同命中回放，回执元信息为规范化值。"""
    first = event_payload(
        event=event_detail(id="ev-time", occurred_at="2026-12-16T09:00:00+0800")
    )
    first_response = await post_dec_event(first)
    assert first_response.status_code == 200
    row = dec_env.ledger.rows[(SCOPE_EVENT, "ev-time")]
    assert row.result_ref is not None
    assert row.result_ref["event_identity"]["occurred_at"] == "2026-12-16T09:00:00+08:00"

    same_instant = event_payload(
        event=event_detail(id="ev-time", occurred_at="2026-12-16T01:00:00Z")
    )
    second_response = await post_dec_event(same_instant)

    assert second_response.status_code == 200
    assert second_response.headers.get("x-idempotent-replay") == "true"
    assert dec_env.ledger.rows[(SCOPE_EVENT, "ev-time")].result_ref == row.result_ref


async def test_event_id_preserved_verbatim_in_response_and_receipt(
    dec_env: DecEndpointEnv,
) -> None:
    """event.id 只做去空白非空与长度校验，不改写原值：带空白的编号原样回显与入账。"""
    raw_id = " ev-raw "
    payload = event_payload(event=event_detail(id=raw_id))

    response = await post_dec_event(payload)

    expected = expected_event_open_first_body(EVENT_REQUEST_ID, event_id=raw_id)
    assert response.status_code == 200
    assert response.json() == expected
    row = dec_env.ledger.rows[(SCOPE_EVENT, raw_id)]
    assert row.result_ref is not None
    assert row.result_ref["event_identity"]["event_id"] == raw_id


async def test_event_non_object_json_body_returns_400_without_message(
    dec_env: DecEndpointEnv,
) -> None:
    """02 非对象 JSON 正文：400 INVALID_REQUEST，不触碰台账。"""
    body = b"[]"

    response = await post_dec_event(body=body)

    assert_dec_error(response, status_code=400, code=INVALID_REQUEST, request_id=None)
    assert _NON_OBJECT_MESSAGE not in response.text
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []


async def test_event_first_failure_releases_reservation_and_retry_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """02 首次失败（04 业务 410）释放预约不写回执，随后同事件重试按首次成功处理。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    state = {"expired": True}

    async def facts_spec(_request):
        if state["expired"]:
            return facts_envelope(code=410, msg="过期")
        return facts_envelope()

    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(), facts=facts_spec),
    )

    first = await post_dec_event()
    assert_dec_error(
        first,
        status_code=410,
        code="FACTS_EXPIRED",
        request_id=EVENT_REQUEST_ID,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}

    state["expired"] = False
    second = await post_dec_event()

    assert second.status_code == 200
    assert second.json() == expected_event_open_first_body(EVENT_REQUEST_ID)
    assert dec_env.ledger.rows[(SCOPE_EVENT, EVENT_ID)].status == STATUS_SUCCEEDED
    assert len(dec_env.ledger.reserve_calls) == 2
    assert len(dec_env.ledger.complete_calls) == 1
    assert len(dec_env.ledger.release_calls) == 1
    assert len(facts_calls(calls)) == 2


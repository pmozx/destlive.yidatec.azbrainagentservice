"""`POST /v3/dec/chat` 幂等矩阵：回执保留期、同键回放、冲突 / 处理中、失败释放与台账不可用。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.config.setting import settings
from app.core.router_class import _REDACTED
from app.core.security_signature import SIGNATURE_HEADERS
from app.modules.system.idempotency.crud import STATUS_PROCESSING, STATUS_SUCCEEDED
from app.modules_api.base.errors import (
    CONFIG_NOT_FOUND,
    DEFAULT_MESSAGES,
    IDEMPOTENCY_CONFLICT,
    INVALID_SIGNATURE,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
)
from app.modules_api.base.idempotency import SCOPE_REQUEST
from app.modules_api.predict.dec import idempotency as dec_idempotency_module
from app.utils.common_util import canonical_json_sha256
from tests.modules.predict.dec_support import (
    RecordingLogger,
    config_envelope,
    expected_chat_selected_body,
    expected_open_first_body,
    response_body,
)
from tests.modules_api.predict.dec_support import (
    CHAT_MESSAGE,
    CHAT_REQUEST_ID,
    CLIENT_ID,
    REQUEST_ID,
    SECRET,
    SUMMARY,
    DecEndpointEnv,
    assert_audit_omits,
    assert_dec_error,
    assert_security_check,
    capture_audits,
    chat_payload,
    dec_environment,
    encode_body,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
    redacted_body,
    signed_headers,
)


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个幂等用例独占空配置缓存、内存 nonce / 幂等台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


async def test_first_success_registers_receipt_with_90_day_retention(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """首次成功立即登记回执：摘要取规范化 JSON，保留期按 90 天默认值。"""
    capture_audits(monkeypatch)
    fixed_now = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    dec_env.ledger.clock = lambda: fixed_now
    payload = home_payload()
    expected = expected_open_first_body(REQUEST_ID)

    response = await post_dec(payload)

    assert response.status_code == 200
    assert response.json() == expected
    payload_hash = canonical_json_sha256(payload)
    assert dec_env.ledger.reserve_calls == [
        {
            "scope": SCOPE_REQUEST,
            "biz_id": REQUEST_ID,
            "body_hash": payload_hash,
            "ttl_days": None,
        }
    ]
    assert dec_env.ledger.complete_calls == [
        {
            "scope": SCOPE_REQUEST,
            "biz_id": REQUEST_ID,
            "body_hash": payload_hash,
            "result": {"status_code": 200, "body": expected},
            "tombstone": False,
            "ttl_days": None,
        }
    ]
    assert dec_env.ledger.release_calls == []
    row = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {"status_code": 200, "body": expected}
    assert row.body_hash == payload_hash
    assert row.created_time == fixed_now
    assert row.expires_at == fixed_now + timedelta(days=90)


async def test_replay_with_reordered_body_returns_identical_body_and_replay_header(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """同键同规范化正文重发（键序 / 空白不同）：回放首次响应并带诊断头，不重复出站。"""
    captured = capture_audits(monkeypatch)
    payload = chat_payload(selected_task_ref="t2")
    expected = expected_chat_selected_body(CHAT_REQUEST_ID)
    first = await post_dec(payload)
    assert first.status_code == 200
    assert first.json() == expected
    outbound_after_first = len(dec_env.calls)

    reordered = dict(reversed(list(payload.items())))
    second_body = json.dumps(reordered, ensure_ascii=False, indent=2).encode()
    second_headers = signed_headers(second_body)
    second = await post_dec(body=second_body, headers=second_headers)

    assert second.status_code == 200
    assert second.headers.get("x-idempotent-replay") == "true"
    assert second.json() == first.json() == expected
    assert CHAT_MESSAGE not in second.text
    assert len(dec_env.calls) == outbound_after_first
    assert len(dec_env.ledger.reserve_calls) == 2
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []
    row = dec_env.ledger.rows[(SCOPE_REQUEST, CHAT_REQUEST_ID)]
    assert row.result_ref == {"status_code": 200, "body": expected}
    assert len(captured) == 2
    replay_record = captured[1]
    assert replay_record["status"] == 0
    assert replay_record["response_code"] == 200
    assert replay_record["description"] == SUMMARY
    assert replay_record["response_json"] == expected
    assert replay_record["request_payload"] == {"body": redacted_body(payload)}
    assert replay_record["request_payload"]["body"]["message"] == _REDACTED
    assert_audit_omits(replay_record, CHAT_MESSAGE)
    assert_security_check(
        replay_record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=None,
    )


async def test_different_body_same_request_id_returns_409_conflict(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """同 request_id 不同正文：409 IDEMPOTENCY_CONFLICT，台账行与回执保持不变。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    first = await post_dec(payload)
    assert first.status_code == 200
    expected = expected_open_first_body(REQUEST_ID)
    result_before = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].result_ref
    outbound_before = len(dec_env.calls)

    changed = home_payload(message="换个正文")
    response = await post_dec(changed)

    conflict_message = f"相同 request_id={REQUEST_ID} 已用于不同的请求正文。"
    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=REQUEST_ID,
    )
    assert response.headers.get("www-authenticate") is None
    assert len(captured) == 2
    record = captured[1]
    assert record["status"] == 1
    assert record["response_code"] == 409
    assert record["description"] == f"{SUMMARY} | {conflict_message}"
    assert record["response_json"] == {"error": conflict_message}
    assert record["request_payload"] == {"body": redacted_body(changed)}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=IDEMPOTENCY_CONFLICT,
    )
    row = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == result_before == {"status_code": 200, "body": expected}
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []
    assert len(dec_env.calls) == outbound_before


async def test_processing_request_id_returns_409_with_processing_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """原请求仍在处理中：409 IDEMPOTENCY_CONFLICT，预置行保持 processing 不被释放。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    dec_env.ledger.seed_processing(
        scope=SCOPE_REQUEST,
        biz_id=REQUEST_ID,
        body_hash=canonical_json_sha256(payload),
    )

    response = await post_dec(payload)

    processing_message = "原请求仍在处理中，请稍后使用同一正文重试。"
    assert_dec_error(
        response,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=REQUEST_ID,
    )
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 409
    assert record["description"] == f"{SUMMARY} | {processing_message}"
    assert record["response_json"] == {"error": processing_message}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=IDEMPOTENCY_CONFLICT,
    )
    assert dec_env.calls == []
    assert len(dec_env.ledger.reserve_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.release_calls == []
    assert dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_PROCESSING


async def test_failure_releases_reservation_and_same_key_retry_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """首次判定失败释放预约且不写回执；同键同正文重试可成功并补写回执。"""
    captured = capture_audits(monkeypatch)
    state = {"fail_config": True}

    async def config_spec(_request: httpx.Request) -> dict[str, Any]:
        if state["fail_config"]:
            return config_envelope(code=404, msg="配置不存在")
        return config_envelope()

    calls = install_dec_transport(monkeypatch, make_dec_handler(config=config_spec))
    payload = home_payload()
    expected = expected_open_first_body(REQUEST_ID)

    failed = await post_dec(payload)

    assert_dec_error(failed, status_code=404, code=CONFIG_NOT_FOUND, request_id=REQUEST_ID)
    assert dec_env.ledger.rows == {}
    assert len(dec_env.ledger.reserve_calls) == 1
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []

    state["fail_config"] = False
    retried = await post_dec(payload)

    assert retried.status_code == 200
    assert retried.json() == expected
    assert len(dec_env.ledger.reserve_calls) == 2
    assert len(dec_env.ledger.complete_calls) == 1
    assert len(dec_env.ledger.release_calls) == 1
    row = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == {"status_code": 200, "body": expected}
    assert len(calls) >= 2
    assert len(captured) == 2
    assert captured[0]["status"] == 1
    assert captured[0]["response_code"] == 404
    assert captured[0]["security_check"]["failure_code"] == CONFIG_NOT_FOUND
    assert captured[1]["status"] == 0
    assert captured[1]["response_json"] == expected


async def test_type2_short_circuits_after_reservation_and_releases(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """type=2 在预约后短路：503 SHORTCUT_UNAVAILABLE，不出站、不写回执并释放预约。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload(type=2, shortcut_id="sc-1")

    response = await post_dec(payload)

    assert_dec_error(
        response,
        status_code=503,
        code=SHORTCUT_UNAVAILABLE,
        request_id=REQUEST_ID,
    )
    assert dec_env.calls == []
    assert len(dec_env.ledger.reserve_calls) == 1
    assert dec_env.ledger.reserve_calls[0]["body_hash"] == canonical_json_sha256(payload)
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}
    record = captured[0]
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SHORTCUT_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SHORTCUT_UNAVAILABLE]}
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=SHORTCUT_UNAVAILABLE,
    )


async def test_type2_after_succeeded_type1_same_key_returns_409_conflict(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """已成功 type=1 同键再发 type=2：正文不同先判 409 冲突，而不是 503 短路。"""
    captured = capture_audits(monkeypatch)
    first = await post_dec(home_payload())
    assert first.status_code == 200
    expected = expected_open_first_body(REQUEST_ID)
    result_before = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].result_ref
    outbound_before = len(dec_env.calls)

    conflict = await post_dec(home_payload(type=2, shortcut_id="sc-1"))

    assert_dec_error(
        conflict,
        status_code=409,
        code=IDEMPOTENCY_CONFLICT,
        request_id=REQUEST_ID,
    )
    conflict_message = f"相同 request_id={REQUEST_ID} 已用于不同的请求正文。"
    assert len(captured) == 2
    record = captured[1]
    assert record["description"] == f"{SUMMARY} | {conflict_message}"
    assert record["response_json"] == {"error": conflict_message}
    row = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.status == STATUS_SUCCEEDED
    assert row.result_ref == result_before == {"status_code": 200, "body": expected}
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.release_calls == []
    assert len(dec_env.calls) == outbound_before


async def test_signature_failure_does_not_touch_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """验签失败不触碰幂等台账；随后合法请求仍能正常预约并登记回执。"""
    capture_audits(monkeypatch)
    payload = home_payload()
    body = encode_body(payload)
    bad_headers = signed_headers(body, secret="wrong-secret")

    rejected = await post_dec(payload, body=body, headers=bad_headers)

    assert_dec_error(
        rejected,
        status_code=401,
        code=INVALID_SIGNATURE,
        request_id=REQUEST_ID,
    )
    assert dec_env.ledger.rows == {}
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.release_calls == []
    assert dec_env.calls == []

    accepted = await post_dec(payload)

    assert accepted.status_code == 200
    assert accepted.json() == expected_open_first_body(REQUEST_ID)
    assert dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED


async def test_receipt_write_failure_warns_but_returns_200_and_releases(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回执写入失败只告警：已成功响应照常返回，预约被释放且日志不落消息原文。"""
    captured = capture_audits(monkeypatch)
    logs = RecordingLogger()
    monkeypatch.setattr(dec_idempotency_module, "logger", logs)
    dec_env.ledger.complete_error = SQLAlchemyError("幂等台账写入失败")
    payload = chat_payload()
    expected = response_body(
        request_id=CHAT_REQUEST_ID,
        journeys=expected_open_first_body()["journeys"],
        cards=expected_open_first_body()["cards"],
        answer="根据你的情况，可以先办理：首次触达用户、Authenticator 配置。",
    )

    response = await post_dec(payload)

    assert response.status_code == 200
    assert response.headers.get("x-idempotent-replay") is None
    assert response.json() == expected
    assert CHAT_MESSAGE not in response.text
    assert len(dec_env.ledger.complete_calls) == 1
    assert dec_env.ledger.complete_calls[0]["result"] == {"status_code": 200, "body": expected}
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.rows == {}
    failure_lines = [line for line in logs.records if "预测幂等回执登记失败" in line]
    assert len(failure_lines) == 1
    assert f"biz_id={CHAT_REQUEST_ID}" in failure_lines[0]
    assert "error_type=SQLAlchemyError" in failure_lines[0]
    assert all(CHAT_MESSAGE not in line for line in logs.records)
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 0
    assert record["response_json"] == expected
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert_audit_omits(record, CHAT_MESSAGE)


async def test_ledger_unavailable_returns_503_service_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """幂等台账不可用：503 SERVICE_UNAVAILABLE，响应不泄漏台账文案与消息原文。"""
    captured = capture_audits(monkeypatch)
    dec_env.ledger.reserve_error = SQLAlchemyError("幂等台账不可用")
    payload = chat_payload()

    response = await post_dec(payload)

    unavailable_message = "幂等台账暂不可用，请稍后重试。"
    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=CHAT_REQUEST_ID,
    )
    assert "幂等台账" not in response.text
    assert CHAT_MESSAGE not in response.text
    assert len(dec_env.ledger.reserve_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.release_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {unavailable_message}"
    assert record["response_json"] == {"error": unavailable_message}
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == CHAT_REQUEST_ID
    assert record["username"] == f"client:{CLIENT_ID}"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=SERVICE_UNAVAILABLE,
    )
    assert_audit_omits(record, CHAT_MESSAGE, SECRET)


async def test_receipt_expiry_uses_contract_idempotency_ttl_days(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """回执过期时刻取 CONTRACT_IDEMPOTENCY_TTL_DAYS，适配层不显式传 ttl_days。"""
    capture_audits(monkeypatch)
    fixed_now = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    dec_env.ledger.clock = lambda: fixed_now
    monkeypatch.setattr(settings, "CONTRACT_IDEMPOTENCY_TTL_DAYS", 7)

    response = await post_dec()

    assert response.status_code == 200
    assert dec_env.ledger.reserve_calls[0]["ttl_days"] is None
    assert dec_env.ledger.complete_calls[0]["ttl_days"] is None
    row = dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)]
    assert row.created_time == fixed_now
    assert row.expires_at == fixed_now + timedelta(days=7)

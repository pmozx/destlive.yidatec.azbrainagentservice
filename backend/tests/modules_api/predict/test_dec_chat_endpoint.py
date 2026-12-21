"""`POST /v3/dec/chat` 接口矩阵：路由注册、端到端成功体、验签 / 校验失败与错误映射审计。"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

import app.modules as modules_pkg
import app.modules_api as modules_api_module
from app import create_app
from app.api.v1 import routers as admin_routers
from app.config.setting import settings
from app.core.router_class import _REDACTED
from app.core.security_signature import (
    HEADER_CLIENT_ID,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_VERSION,
    SIGNATURE_HEADERS,
    now_ms,
)
from app.modules.system.idempotency.crud import STATUS_SUCCEEDED
from app.modules.predict.dec import engine as engine_module
from app.modules_api.base import deps as deps_module
from app.modules_api.base import signature as signature_module
from app.modules_api.base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CONFIG_NOT_FOUND,
    DEFAULT_MESSAGES,
    FACTS_EXPIRED,
    INVALID_REQUEST,
    INVALID_SIGNATURE,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
    VERSION_MISMATCH,
    ContractApiError,
)
from app.modules_api.base.idempotency import SCOPE_REQUEST
from app.modules_api.predict.dec import controller as controller_module
from app.modules_api.predict.dec.controller import DecRouter
from app.modules_api.predict.dec.route import DecContractApiRoute
from app.modules_api.router import DEC_DOMAIN_CONTROLLERS, DOMAIN_CONTROLLERS
from app.utils.common_util import canonical_json_sha256
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_DEVICE,
    FACTS_REF_OPEN_FIRST,
    FACTS_REF_REOPEN,
    OTHER_CONFIG_VERSION,
    RecordingLogger,
    config_envelope,
    expected_chat_selected_body,
    expected_open_first_body,
    expected_reopen_body,
    facts_data,
    facts_device_data,
    facts_envelope,
    facts_open_first_data,
    facts_reopen_data,
)
from tests.modules_api.predict.dec_support import (
    CHAT_MESSAGE,
    CHAT_REQUEST_ID,
    CLIENT_ID,
    ENDPOINT,
    GSI_BASE_URL,
    REQUEST_ID,
    SECRET,
    SUMMARY,
    DecEndpointEnv,
    assert_audit_omits,
    assert_dec_error,
    assert_security_check,
    capture_audits,
    chat_payload,
    config_calls,
    configure_dec_settings,
    dec_environment,
    encode_body,
    facts_calls,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
    redacted_body,
    signed_headers,
)
from tests.support import call

#: 契约路由总数（/v1 26 条 + /v3 2 条）
_LIVE_ROUTE_COUNT = 28
#: 非对象 JSON 正文的 Pydantic 固定文案
_NON_OBJECT_MESSAGE = "Input should be a valid dictionary or object to extract fields from"


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个接口用例独占空配置缓存、内存 nonce / 幂等台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


def _matrix_headers(case: str, body: bytes) -> dict[str, str]:
    """按验签失败场景构造请求头（其余头均为合法自签值）。"""
    nonce = f"sig-{uuid.uuid4().hex}"
    if case == "missing-all":
        return {}
    if case == "bad-client":
        return signed_headers(body, client_id="other-client", nonce=nonce)
    if case == "clock-skew":
        return signed_headers(body, timestamp_ms=now_ms() - 360_000, nonce=nonce)
    if case == "bad-nonce":
        return signed_headers(body, nonce="short")
    if case == "bad-signature":
        return signed_headers(body, secret="wrong-secret", nonce=nonce)
    headers = signed_headers(body, nonce=nonce)
    if case == "missing-version":
        headers.pop(HEADER_VERSION)
    elif case == "missing-client":
        headers.pop(HEADER_CLIENT_ID)
    elif case == "missing-timestamp":
        headers.pop(HEADER_TIMESTAMP)
    elif case == "missing-nonce":
        headers.pop(HEADER_NONCE)
    elif case == "missing-signature":
        headers.pop(HEADER_SIGNATURE)
    elif case == "bad-version":
        headers[HEADER_VERSION] = "v2"
    elif case == "bad-timestamp":
        headers[HEADER_TIMESTAMP] = "123"
    else:
        raise AssertionError(f"未知验签失败场景：{case}")
    return headers


def test_dec_router_registered_with_v3_prefix_and_openapi(monkeypatch: pytest.MonkeyPatch) -> None:
    """路由登记在 /v3 独立总表，OpenAPI 声明两键错误体且挂载日志含 v3 提示。"""
    configure_dec_settings(monkeypatch)
    assert DEC_DOMAIN_CONTROLLERS["predict"] == [DecRouter]
    assert DecRouter.route_class is DecContractApiRoute
    assert [route.path for route in DecRouter.routes] == [ENDPOINT, "/v3/dec/events"]
    assert isinstance(DecRouter.routes[0], DecContractApiRoute)
    live_count = sum(
        len(controller.routes)
        for routers in (DOMAIN_CONTROLLERS, DEC_DOMAIN_CONTROLLERS)
        for controllers in routers.values()
        for controller in controllers
    )
    assert live_count == _LIVE_ROUTE_COUNT
    assert "/v3" in settings.API_LOG_FORCE_PATHS
    assert "predict" not in admin_routers.DOMAIN_CONTROLLERS
    assert "sbp_ai_predict_" in (modules_pkg.__doc__ or "")

    schema = create_app().openapi()
    assert ENDPOINT in schema["paths"]
    assert not any(path.startswith("/api/v1/predict") for path in schema["paths"])
    operation = schema["paths"][ENDPOINT]["post"]
    assert operation["summary"] == SUMMARY
    responses = operation["responses"]
    assert {"200", "400", "401", "404", "409", "410", "422", "503"} <= set(responses)
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/DecChatResponse")
    for status_key in ("400", "401", "404", "409", "410", "422", "503"):
        ref = responses[status_key]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/DecErrorResponse")
    error_schema = schema["components"]["schemas"]["DecErrorResponse"]
    assert set(error_schema["properties"]) == {"request_id", "error"}

    logs = RecordingLogger()
    monkeypatch.setattr(modules_api_module, "logger", logs)
    modules_api_module.register_api(FastAPI())
    assert any(f"已挂载：{_LIVE_ROUTE_COUNT} 条路由" in line for line in logs.records)
    assert not any("CONTRACT_V1_SHARED_SECRET 未配置" in line for line in logs.records)

    logs.records.clear()
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", "")
    modules_api_module.register_api(FastAPI())
    assert any("/v3/dec 为 SERVICE_UNAVAILABLE" in line for line in logs.records)


async def test_dec_route_not_mounted_when_contract_v1_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CONTRACT_V1_ENABLE 关闭时 /v3 不挂载，请求 404 且不进入契约审计。"""
    configure_dec_settings(monkeypatch)
    monkeypatch.setattr(settings, "CONTRACT_V1_ENABLE", False)
    schema = create_app().openapi()
    assert ENDPOINT not in schema["paths"]
    captured = capture_audits(monkeypatch)
    response = await post_dec()
    assert response.status_code == 404
    assert captured == []


async def test_home_open_first_end_to_end_returns_contract_body_and_audits(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """首登 HOME 全链路：无外壳响应体、90 天幂等回执、并行出站与脱敏审计逐项对齐。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    body = encode_body(payload)
    headers = signed_headers(body)
    digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]

    response = await post_dec(payload, body=body, headers=headers)

    expected = expected_open_first_body(REQUEST_ID)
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
    }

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
    assert row.expires_at is not None

    config_records = config_calls(dec_env.calls)
    facts_records = facts_calls(dec_env.calls)
    assert len(config_records) == 1
    assert len(facts_records) == 1
    assert config_records[0]["method"] == "GET"
    assert config_records[0]["path"] == f"/gsi-api/internal/ai/dec-configs/v3/{CONFIG_VERSION}"
    assert config_records[0]["url"] == f"{GSI_BASE_URL}/internal/ai/dec-configs/v3/{CONFIG_VERSION}"
    assert facts_records[0]["method"] == "GET"
    assert facts_records[0]["path"] == f"/gsi-api/internal/ai/dec-facts/v3/{FACTS_REF_OPEN_FIRST}"
    assert facts_records[0]["url"] == f"{GSI_BASE_URL}/internal/ai/dec-facts/v3/{FACTS_REF_OPEN_FIRST}"

    assert len(captured) == 1
    record = captured[0]
    assert record["username"] == f"client:{CLIENT_ID}"
    assert record["status"] == 0
    assert record["response_code"] == 200
    assert record["description"] == SUMMARY
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_query"] is None
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["response_json"] == expected
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    check = assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=None,
    )
    assert check["signature_digest"] == digest


async def test_chat_sensitive_message_returns_selected_card_and_redacts_audit(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """CHAT 追问返回单卡对话话术，响应与审计均不落员工消息原文。"""
    captured = capture_audits(monkeypatch)
    payload = chat_payload(selected_task_ref="t2")

    response = await post_dec(payload)

    expected = expected_chat_selected_body(CHAT_REQUEST_ID)
    assert response.status_code == 200
    assert response.json() == expected
    assert CHAT_MESSAGE not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["request_payload"]["body"]["message"] == _REDACTED
    assert_audit_omits(record, CHAT_MESSAGE)
    assert record["response_json"] == expected
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == CHAT_REQUEST_ID
    assert record["username"] == f"client:{CLIENT_ID}"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=None,
    )


@pytest.mark.parametrize(
    (
        "case",
        "expected_message",
        "expected_present",
        "expected_client",
        "deviation_is_int",
    ),
    [
        (
            "missing-version",
            f"缺少签名请求头：{HEADER_VERSION}。",
            [HEADER_CLIENT_ID, HEADER_TIMESTAMP, HEADER_NONCE, HEADER_SIGNATURE],
            CLIENT_ID,
            True,
        ),
        (
            "missing-client",
            f"缺少签名请求头：{HEADER_CLIENT_ID}。",
            [HEADER_VERSION, HEADER_TIMESTAMP, HEADER_NONCE, HEADER_SIGNATURE],
            None,
            True,
        ),
        (
            "missing-timestamp",
            f"缺少签名请求头：{HEADER_TIMESTAMP}。",
            [HEADER_VERSION, HEADER_CLIENT_ID, HEADER_NONCE, HEADER_SIGNATURE],
            CLIENT_ID,
            False,
        ),
        (
            "missing-nonce",
            f"缺少签名请求头：{HEADER_NONCE}。",
            [HEADER_VERSION, HEADER_CLIENT_ID, HEADER_TIMESTAMP, HEADER_SIGNATURE],
            CLIENT_ID,
            True,
        ),
        (
            "missing-signature",
            f"缺少签名请求头：{HEADER_SIGNATURE}。",
            [HEADER_VERSION, HEADER_CLIENT_ID, HEADER_TIMESTAMP, HEADER_NONCE],
            CLIENT_ID,
            True,
        ),
        (
            "missing-all",
            f"缺少签名请求头：{'、'.join(SIGNATURE_HEADERS)}。",
            [],
            None,
            False,
        ),
        (
            "bad-version",
            "不支持的签名版本：v2（当前仅 v1）。",
            list(SIGNATURE_HEADERS),
            CLIENT_ID,
            True,
        ),
        (
            "bad-client",
            "客户端标识无效。",
            list(SIGNATURE_HEADERS),
            "other-client",
            True,
        ),
        (
            "bad-timestamp",
            "时间戳须为 13 位 Unix 毫秒。",
            list(SIGNATURE_HEADERS),
            CLIENT_ID,
            False,
        ),
        (
            "clock-skew",
            "请求时间戳超出允许窗口，请校准时钟后重新签名。",
            list(SIGNATURE_HEADERS),
            CLIENT_ID,
            True,
        ),
        (
            "bad-nonce",
            "nonce 须为 16–128 位字母、数字、下划线或连字符。",
            list(SIGNATURE_HEADERS),
            CLIENT_ID,
            True,
        ),
        (
            "bad-signature",
            "服务签名认证失败，请检查签名、时间戳和 nonce。",
            list(SIGNATURE_HEADERS),
            CLIENT_ID,
            True,
        ),
    ],
)
async def test_signature_failure_matrix_returns_401_and_audits_without_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case: str,
    expected_message: str,
    expected_present: list[str],
    expected_client: str | None,
    deviation_is_int: bool,
) -> None:
    """验签各类失败统一 401 INVALID_SIGNATURE，审计保留已到达头且不落消息原文。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    body = encode_body(payload)
    headers = _matrix_headers(case, body)

    response = await post_dec(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=401,
        code=INVALID_SIGNATURE,
        request_id=REQUEST_ID,
    )
    assert SECRET not in response.text
    assert expected_message not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["username"] == "anonymous"
    assert record["status"] == 1
    assert record["response_code"] == 401
    assert record["description"] == f"{SUMMARY} | {expected_message}"
    assert record["response_json"] == {"error": expected_message}
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == expected_client
    assert record["request_id"] == REQUEST_ID
    assert_security_check(
        record,
        headers_present=expected_present,
        nonce_state="not_checked",
        signature_result="failed",
        failure_code=INVALID_SIGNATURE,
        deviation_is_int=deviation_is_int,
    )
    assert_audit_omits(record, SECRET)
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.calls == []
    assert dec_env.nonce_store.calls == []


async def test_nonce_replay_returns_401_and_marks_reused(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """同 nonce 第二次请求验签通过但判定重放：401、审计 reused 且不重复出站。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    body = encode_body(payload)
    headers = signed_headers(body, nonce=f"replay-{uuid.uuid4().hex}")
    digest = headers[HEADER_SIGNATURE][:8] + headers[HEADER_SIGNATURE][-4:]

    first = await post_dec(payload, body=body, headers=headers)
    assert first.status_code == 200
    assert first.json() == expected_open_first_body(REQUEST_ID)
    outbound_after_first = len(dec_env.calls)

    second = await post_dec(payload, body=body, headers=headers)

    replay_message = "nonce 已使用（疑似重放请求），请重新生成。"
    assert_dec_error(
        second,
        status_code=401,
        code=INVALID_SIGNATURE,
        request_id=REQUEST_ID,
    )
    assert SECRET not in second.text
    assert len(captured) == 2
    record = captured[1]
    assert record["status"] == 1
    assert record["response_code"] == 401
    assert record["description"] == f"{SUMMARY} | {replay_message}"
    assert record["response_json"] == {"error": replay_message}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    assert record["request_payload"] == {"body": redacted_body(payload)}
    check = assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="reused",
        signature_result="passed",
        failure_code=INVALID_SIGNATURE,
    )
    assert check["signature_digest"] == digest
    assert_audit_omits(record, SECRET)
    assert len(dec_env.ledger.reserve_calls) == 1
    assert dec_env.ledger.rows[(SCOPE_REQUEST, REQUEST_ID)].status == STATUS_SUCCEEDED
    assert len(dec_env.calls) == outbound_after_first
    assert len(dec_env.nonce_store.calls) == 2


async def test_non_json_raw_body_returns_400_and_audits_redacted_raw_body(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """非 JSON 正文在依赖前即被拒绝：400、审计无鉴权上下文且原始正文整段脱敏。"""
    captured = capture_audits(monkeypatch)
    raw = "not-json-机密消息原文".encode()

    response = await call("POST", ENDPOINT, body=raw)

    assert_dec_error(response, status_code=400, code=INVALID_REQUEST, request_id=None)
    assert SECRET not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"].startswith(f"{SUMMARY} | ")
    message = record["description"].removeprefix(f"{SUMMARY} | ")
    assert "JSON decode error" in message
    assert record["response_json"] == {"error": message}
    assert record["request_payload"] == {"body": _REDACTED}
    assert record["auth_mode"] is None
    assert record["client_id"] is None
    assert record["request_id"] is None
    assert record["security_check"] is None
    assert_audit_omits(record, "not-json-机密消息原文")
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.calls == []


@pytest.mark.parametrize(
    ("json_body", "secret_fragment"),
    [
        (b"null", None),
        ('"机密消息原文"'.encode(), "机密消息原文"),
        (b"123", None),
    ],
    ids=["null", "string", "number"],
)
async def test_non_object_json_bodies_return_400_and_audit_without_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    json_body: bytes,
    secret_fragment: str | None,
) -> None:
    """JSON 标量正文：验签通过后模型校验失败，400 且请求体整段脱敏。"""
    captured = capture_audits(monkeypatch)

    response = await post_dec(body=json_body)

    assert_dec_error(response, status_code=400, code=INVALID_REQUEST, request_id=None)
    assert SECRET not in response.text
    if secret_fragment is not None:
        assert secret_fragment not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{SUMMARY} | {_NON_OBJECT_MESSAGE}"
    assert record["response_json"] == {"error": _NON_OBJECT_MESSAGE}
    assert record["request_payload"] == {"body": _REDACTED}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] is None
    assert record["username"] == f"client:{CLIENT_ID}"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    if secret_fragment is not None:
        assert_audit_omits(record, secret_fragment)
    assert dec_env.ledger.reserve_calls == []


async def test_array_json_body_returns_400_and_audits_redacted_items(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """JSON 数组正文：400 且逐项脱敏保留数组结构。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()

    response = await post_dec(body=encode_body([payload]))

    assert_dec_error(response, status_code=400, code=INVALID_REQUEST, request_id=None)
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["request_payload"] == {"body": [redacted_body(payload)]}
    assert record["request_payload"]["body"][0]["message"] == _REDACTED
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] is None
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    assert dec_env.ledger.reserve_calls == []


_VALIDATION_CASES: list[tuple[str, dict[str, object], str | None, str, str]] = [
    (
        "extra-field",
        {**home_payload(), "user_id": "u-1"},
        REQUEST_ID,
        "user_id 无效：Extra inputs are not permitted",
        "user:u-1",
    ),
    (
        "authorization-extra-field",
        {
            **home_payload(),
            "authorization": {"scope_id": "", "issued_at": 1, "expires_at": 2},
        },
        REQUEST_ID,
        "authorization 无效：Extra inputs are not permitted",
        f"client:{CLIENT_ID}",
    ),
    (
        "message-not-string",
        {**home_payload(), "message": 123},
        REQUEST_ID,
        "message 无效：Input should be a valid string",
        f"client:{CLIENT_ID}",
    ),
    (
        "config-version-upper",
        home_payload(config_version="A" * 64),
        REQUEST_ID,
        "config_version 无效：Value error, config_version 必须为 64 位小写十六进制",
        f"client:{CLIENT_ID}",
    ),
    (
        "facts-ref-invalid",
        home_payload(facts_ref="not-a-uuid"),
        REQUEST_ID,
        "facts_ref 无效：Value error, facts_ref 必须为 UUID",
        f"client:{CLIENT_ID}",
    ),
    (
        "type-zero",
        home_payload(type=0),
        REQUEST_ID,
        "type 无效：Value error, type 仅允许整数 1 或 2",
        f"client:{CLIENT_ID}",
    ),
    (
        "scene-invalid",
        home_payload(scene="ALL"),
        REQUEST_ID,
        "scene 无效：Input should be 'HOME' or 'CHAT'",
        f"client:{CLIENT_ID}",
    ),
    (
        "request-id-not-string",
        home_payload(request_id=123),
        None,
        "request_id 无效：Input should be a valid string",
        f"client:{CLIENT_ID}",
    ),
    (
        "request-id-empty",
        home_payload(request_id=""),
        None,
        "request_id 无效：Value error, request_id 不能为空白且长度不得超过 128",
        f"client:{CLIENT_ID}",
    ),
    (
        "request-id-blank",
        home_payload(request_id="   "),
        None,
        "request_id 无效：Value error, request_id 不能为空白且长度不得超过 128",
        f"client:{CLIENT_ID}",
    ),
    (
        "request-id-too-long",
        home_payload(request_id="r" * 129),
        "r" * 129,
        "request_id 无效：Value error, request_id 不能为空白且长度不得超过 128",
        f"client:{CLIENT_ID}",
    ),
    (
        "request-id-missing",
        {key: value for key, value in home_payload().items() if key != "request_id"},
        None,
        "request_id 无效：Field required",
        f"client:{CLIENT_ID}",
    ),
    (
        "message-missing",
        {key: value for key, value in home_payload().items() if key != "message"},
        REQUEST_ID,
        "message 无效：Field required",
        f"client:{CLIENT_ID}",
    ),
    (
        "chat-blank-message",
        chat_payload(message="   "),
        CHAT_REQUEST_ID,
        "Value error, CHAT 场景的 message 不能为空白",
        f"client:{CLIENT_ID}",
    ),
]


@pytest.mark.parametrize(
    ("case_label", "payload", "expected_request_id", "expected_message", "expected_username"),
    _VALIDATION_CASES,
    ids=[case[0] for case in _VALIDATION_CASES],
)
async def test_validation_failures_return_400_with_string_error_body_and_redacted_audit(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case_label: str,
    payload: dict[str, object],
    expected_request_id: str | None,
    expected_message: str,
    expected_username: str,
) -> None:
    """入参边角校验失败：400 两键错误体、request_id 回显规则与审计脱敏逐项对齐。"""
    captured = capture_audits(monkeypatch)

    response = await post_dec(payload)

    assert_dec_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        request_id=expected_request_id,
    )
    assert len(captured) == 1
    record = captured[0]
    raw_request_id = payload.get("request_id")
    expected_audit_request_id = (
        str(raw_request_id) if raw_request_id not in (None, "") else None
    )
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{SUMMARY} | {expected_message}"
    assert record["response_json"] == {"error": expected_message}
    assert record["request_path"] == ENDPOINT
    assert record["request_method"] == "POST"
    assert record["request_payload"] == {"body": redacted_body(payload)}
    if "message" in payload:
        assert record["request_payload"]["body"]["message"] == _REDACTED
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == expected_audit_request_id
    assert record["username"] == expected_username
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}


@pytest.mark.parametrize(
    "header_request_id",
    ["other-id", None],
    ids=["mismatch", "missing"],
)
async def test_request_id_header_mismatch_or_missing_returns_400_without_touching_ledger(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    header_request_id: str | None,
) -> None:
    """X-Request-Id 缺失或与正文不一致：400，不触碰幂等台账。"""
    captured = capture_audits(monkeypatch)
    payload = home_payload()
    body = encode_body(payload)
    headers = signed_headers(body, request_id=header_request_id)

    response = await post_dec(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=400,
        code=INVALID_REQUEST,
        request_id=REQUEST_ID,
    )
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 400
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[INVALID_REQUEST]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[INVALID_REQUEST]}
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == REQUEST_ID
    assert record["username"] == f"client:{CLIENT_ID}"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=INVALID_REQUEST,
    )
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.ledger.rows == {}
    assert dec_env.calls == []


async def test_type1_with_shortcut_id_is_ignored_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """type=1 携带 shortcut_id：忽略并记告警，响应仍为首登全集。"""
    logs = RecordingLogger()
    monkeypatch.setattr(controller_module, "logger", logs)

    response = await post_dec(home_payload(shortcut_id="sc-1"))

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    assert (
        f"预测 01 type=1 携带 shortcut_id，已忽略：request_id={REQUEST_ID}"
        in logs.records
    )


async def test_home_selected_task_ref_is_ignored_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """HOME 携带 selected_task_ref：忽略并记告警，卡片仍为全集。"""
    logs = RecordingLogger()
    monkeypatch.setattr(controller_module, "logger", logs)

    response = await post_dec(home_payload(selected_task_ref="t5"))

    assert response.status_code == 200
    assert response.json() == expected_open_first_body(REQUEST_ID)
    assert (
        f"预测 01 HOME 携带 selected_task_ref，已忽略：request_id={REQUEST_ID}"
        in logs.records
    )


async def test_empty_optional_strings_are_treated_as_absent(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """可选字段空串按未提供处理：不记告警，CHAT 空任务引用返回全集与对话话术。"""
    logs = RecordingLogger()
    monkeypatch.setattr(controller_module, "logger", logs)

    home_response = await post_dec(home_payload(shortcut_id=""))
    assert home_response.status_code == 200
    assert home_response.json() == expected_open_first_body(REQUEST_ID)

    chat_response = await post_dec(chat_payload(selected_task_ref=""))
    assert chat_response.status_code == 200
    body = chat_response.json()
    assert body["cards"] == expected_open_first_body()["cards"]
    assert body["answer"] == "根据你的情况，可以先办理：首次触达用户、Authenticator 配置。"
    assert not any("携带" in line for line in logs.records)


async def test_config_not_found_returns_404(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """03 业务码 404 → 404 CONFIG_NOT_FOUND，审计与释放预约对齐。"""
    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(config=config_envelope(code=404, msg="配置不存在")),
    )

    response = await post_dec(home_payload())

    assert_dec_error(
        response,
        status_code=404,
        code=CONFIG_NOT_FOUND,
        request_id=REQUEST_ID,
    )
    assert len(config_calls(calls)) == 1
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 404
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[CONFIG_NOT_FOUND]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[CONFIG_NOT_FOUND]}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=CONFIG_NOT_FOUND,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


async def test_facts_expired_returns_410(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """04 业务码 410 → 410 FACTS_EXPIRED，审计与释放预约对齐。"""
    captured = capture_audits(monkeypatch)
    calls = install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(code=410, msg="事实过期")),
    )

    response = await post_dec(home_payload())

    assert_dec_error(
        response,
        status_code=410,
        code=FACTS_EXPIRED,
        request_id=REQUEST_ID,
    )
    assert len(facts_calls(calls)) == 1
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 410
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[FACTS_EXPIRED]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[FACTS_EXPIRED]}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=FACTS_EXPIRED,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


async def test_version_mismatch_returns_409(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """04 事实配置版本与请求不一致 → 409 VERSION_MISMATCH，不重试且释放预约。"""
    captured = capture_audits(monkeypatch)
    install_dec_transport(
        monkeypatch,
        make_dec_handler(
            facts=facts_envelope(facts_data(config_version=OTHER_CONFIG_VERSION))
        ),
    )

    response = await post_dec(home_payload())

    assert_dec_error(
        response,
        status_code=409,
        code=VERSION_MISMATCH,
        request_id=REQUEST_ID,
    )
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 409
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[VERSION_MISMATCH]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[VERSION_MISMATCH]}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=VERSION_MISMATCH,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


_DEPENDENCY_FAILURE_CASES: list[tuple[str, dict[str, object]]] = [
    ("config-business-500", {"config": config_envelope(code=500, msg="err")}),
    (
        "config-http-500",
        {"config": httpx.Response(500, json={"code": 500, "msg": "err"})},
    ),
    ("config-missing-data", {"config": {"code": 200, "msg": "success"}}),
    (
        "config-invalid-structure",
        {"config": config_envelope({"timezone": "Asia/Shanghai"})},
    ),
    ("facts-business-500", {"facts": facts_envelope(code=500, msg="err")}),
    (
        "facts-http-500",
        {"facts": httpx.Response(500, json={"code": 500, "msg": "err"})},
    ),
    ("facts-missing-data", {"facts": {"code": 200, "msg": "success"}}),
    (
        "facts-invalid-structure",
        {"facts": facts_envelope({"config_version": CONFIG_VERSION})},
    ),
]


@pytest.mark.parametrize(
    ("case_label", "handler_kwargs"),
    _DEPENDENCY_FAILURE_CASES,
    ids=[case[0] for case in _DEPENDENCY_FAILURE_CASES],
)
async def test_dependency_failures_return_503_without_leaking_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case_label: str,
    handler_kwargs: dict[str, object],
) -> None:
    """03/04 出站失败、缺 data 或结构非法统一 503，响应与审计均不泄漏消息原文。"""
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
    captured = capture_audits(monkeypatch)
    install_dec_transport(monkeypatch, make_dec_handler(**handler_kwargs))

    response = await post_dec(chat_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=CHAT_REQUEST_ID,
    )
    assert "INTERNAL_ERROR" not in response.text
    assert "AUTHORIZATION_UNAVAILABLE" not in response.text
    assert CHAT_MESSAGE not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}
    assert record["request_payload"] == {"body": redacted_body(chat_payload())}
    assert_audit_omits(record, CHAT_MESSAGE)
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=SERVICE_UNAVAILABLE,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


async def test_type2_returns_503_shortcut_unavailable(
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
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SHORTCUT_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SHORTCUT_UNAVAILABLE]}
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=SHORTCUT_UNAVAILABLE,
    )
    assert len(dec_env.ledger.reserve_calls) == 1
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


@pytest.mark.parametrize("error_type", ["RuntimeError", "SQLAlchemyError"])
async def test_unexpected_exception_maps_to_503_and_logs_without_message(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    error_type: str,
) -> None:
    """未预期异常统一降级 503，日志只记 request_id 与异常类型，不泄漏消息原文。"""
    error_class = RuntimeError if error_type == "RuntimeError" else SQLAlchemyError
    error = error_class(f"异常原文-{CHAT_MESSAGE}")

    async def broken_evaluate_chat(**_kwargs: object) -> object:
        raise error

    monkeypatch.setattr(controller_module, "evaluate_chat", broken_evaluate_chat)
    logs = RecordingLogger()
    monkeypatch.setattr(controller_module, "logger", logs)
    captured = capture_audits(monkeypatch)

    response = await post_dec(chat_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=CHAT_REQUEST_ID,
    )
    assert "INTERNAL_ERROR" not in response.text
    assert "异常原文" not in response.text
    assert CHAT_MESSAGE not in response.text
    assert any(
        "预测对话决策未预期异常" in line
        and f"request_id={CHAT_REQUEST_ID}" in line
        and f"error_type={error_type}" in line
        for line in logs.records
    )
    assert all(CHAT_MESSAGE not in line and "异常原文" not in line for line in logs.records)
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}
    assert record["request_payload"] == {"body": redacted_body(chat_payload())}
    assert_audit_omits(record, CHAT_MESSAGE, "异常原文", SECRET)
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="first_use",
        signature_result="passed",
        failure_code=SERVICE_UNAVAILABLE,
    )
    assert len(dec_env.ledger.release_calls) == 1
    assert dec_env.ledger.complete_calls == []
    assert dec_env.ledger.rows == {}


async def test_missing_shared_secret_returns_503_service_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """入站共享密钥缺失：503 SERVICE_UNAVAILABLE，审计保留头信息且不泄漏消息。"""
    captured = capture_audits(monkeypatch)
    payload = chat_payload()
    body = encode_body(payload)
    headers = signed_headers(body)
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", "")

    response = await post_dec(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=CHAT_REQUEST_ID,
    )
    assert CHAT_MESSAGE not in response.text
    assert SECRET not in response.text
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}
    assert record["request_payload"] == {"body": redacted_body(payload)}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == CHAT_REQUEST_ID
    assert record["username"] == "anonymous"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="not_checked",
        signature_result="skipped",
        failure_code=SERVICE_UNAVAILABLE,
    )
    assert_audit_omits(record, CHAT_MESSAGE, SECRET)
    assert dec_env.nonce_store.calls == []
    assert dec_env.ledger.reserve_calls == []


async def test_nonce_store_failure_maps_to_503_service_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """nonce 台账不可用：503 SERVICE_UNAVAILABLE，不把台账文案透传给调用方。"""
    captured = capture_audits(monkeypatch)

    class _BrokenNonceStore:
        def __init__(self) -> None:
            self.calls = 0

        async def register(self, **_kwargs: object) -> bool:
            self.calls += 1
            raise ContractApiError(
                AUTHORIZATION_UNAVAILABLE,
                "签名防重放台账暂不可用，请稍后重试。",
            )

    broken_store = _BrokenNonceStore()
    monkeypatch.setattr(deps_module, "nonce_store", broken_store)

    response = await post_dec(chat_payload())

    assert_dec_error(
        response,
        status_code=503,
        code=SERVICE_UNAVAILABLE,
        request_id=CHAT_REQUEST_ID,
    )
    assert "签名防重放台账" not in response.text
    assert CHAT_MESSAGE not in response.text
    assert broken_store.calls == 1
    assert len(captured) == 1
    record = captured[0]
    assert record["status"] == 1
    assert record["response_code"] == 503
    assert record["description"] == f"{SUMMARY} | {DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}"
    assert record["response_json"] == {"error": DEFAULT_MESSAGES[SERVICE_UNAVAILABLE]}
    assert record["request_payload"] == {"body": redacted_body(chat_payload())}
    assert record["auth_mode"] == "hmac"
    assert record["client_id"] == CLIENT_ID
    assert record["request_id"] == CHAT_REQUEST_ID
    assert record["username"] == "anonymous"
    assert_security_check(
        record,
        headers_present=list(SIGNATURE_HEADERS),
        nonce_state="not_checked",
        signature_result="passed",
        failure_code=SERVICE_UNAVAILABLE,
    )
    assert_audit_omits(record, CHAT_MESSAGE, "签名防重放台账", SECRET)
    assert dec_env.ledger.reserve_calls == []
    assert dec_env.calls == []


async def test_signature_failure_debug_log_does_not_print_request_body(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """验签失败只打摘要与长度；DEBUG 日志不打印请求体原文与消息内容。"""
    logs = RecordingLogger()
    monkeypatch.setattr(signature_module, "logger", logs)
    payload = chat_payload()
    body = encode_body(payload)
    headers = signed_headers(body, secret="wrong-secret")

    response = await post_dec(payload, body=body, headers=headers)

    assert_dec_error(
        response,
        status_code=401,
        code=INVALID_SIGNATURE,
        request_id=CHAT_REQUEST_ID,
    )
    failure_lines = [line for line in logs.records if "验签失败 INVALID_SIGNATURE" in line]
    assert len(failure_lines) == 1
    assert "body_sha256=" in failure_lines[0]
    assert all("请求体原文" not in line for line in logs.records)
    assert all(CHAT_MESSAGE not in line for line in logs.records)
    assert all(SECRET not in line for line in logs.records)


async def test_chat_known_unrecommended_task_ref_returns_200_empty_cards(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """CHAT 指定存在但当前不可推荐的任务引用：200、空卡片、引导话术且不记告警。"""
    logs = RecordingLogger()
    monkeypatch.setattr(engine_module, "logger", logs)

    response = await post_dec(chat_payload(selected_task_ref="t5"))

    assert response.status_code == 200
    body = response.json()
    assert body["cards"] == []
    assert body["answer"] == "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。"
    assert body["journeys"] == expected_open_first_body()["journeys"]
    assert logs.records == []


async def test_chat_unknown_task_ref_returns_200_empty_cards_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """CHAT 指定不存在的任务引用：200、空卡片、引导话术并记 WARNING，不返回 400。"""
    logs = RecordingLogger()
    monkeypatch.setattr(engine_module, "logger", logs)

    response = await post_dec(chat_payload(selected_task_ref="t-ghost"))

    assert response.status_code == 200
    body = response.json()
    assert body["cards"] == []
    assert body["answer"] == "暂时没有找到对应的待办任务，可以换一种问法，或回到首页查看推荐。"
    assert body["journeys"] == expected_open_first_body()["journeys"]
    assert logs.records == ["预测 01 CHAT 指定的任务引用不存在：task_ref=t-ghost"]


async def test_home_device_missing_returns_waiting_reason_and_actionless_card(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """验收基线 4：设备数据缺失时旅程原因返回等待原因，签收卡无动作。"""
    install_dec_transport(
        monkeypatch,
        make_dec_handler(facts=facts_envelope(facts_device_data(devices=[]))),
    )

    response = await post_dec(home_payload(facts_ref=FACTS_REF_DEVICE))

    assert response.status_code == 200
    body = response.json()
    assert body["journeys"] == [
        {
            "journey_instance_id": "ji1",
            "current_stage_ids": ["w1"],
            "completed": False,
            "reason": "第一周必需任务尚未完成。其中「iPad 签收」等待设备尚未发放或签收。",
        }
    ]
    cards = {item["node_id"]: item for item in body["cards"]}
    assert list(cards) == ["tools", "receipt"]
    assert cards["tools"]["actions"] == [{"code": "COMPLETE_TASK", "label": "确认完成"}]
    assert cards["receipt"]["actions"] == []
    assert cards["receipt"]["matched_rule_ids"] == []
    assert cards["receipt"]["reason"] == "前置任务「首次触达用户」已完成"


async def test_two_requests_fetch_facts_per_request_without_cross_request_cache(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """验收基线 6：两次请求各自实拉 04 事实并返回各自判定，不跨请求缓存。"""

    def facts_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(FACTS_REF_OPEN_FIRST):
            return httpx.Response(200, json=facts_envelope(facts_open_first_data()))
        if request.url.path.endswith(FACTS_REF_REOPEN):
            return httpx.Response(200, json=facts_envelope(facts_reopen_data()))
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    calls = install_dec_transport(monkeypatch, make_dec_handler(facts=facts_handler))

    first = await post_dec(home_payload())
    second = await post_dec(home_payload(request_id="req-home-2", facts_ref=FACTS_REF_REOPEN))

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == expected_open_first_body(REQUEST_ID)
    assert second.json() == expected_reopen_body("req-home-2")
    assert len(config_calls(calls)) == 1
    assert len(facts_calls(calls)) == 2


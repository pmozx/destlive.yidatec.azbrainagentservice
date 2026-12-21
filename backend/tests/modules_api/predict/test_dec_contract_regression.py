"""预测契约全局回归：§4.4 离线签名固定向量与 §5.6 八个错误模型样例。

- 签名向量逐字节钉住：正文 UTF-8 SHA-256、七行原文、HMAC 期望值，且旧路径 ``/v2/dec/chat`` 不成立；
- 错误模型逐条走真实路由：HTTP 状态、仅两键字符串错误体、``request_id`` 回显与取不到时省略。
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from app.config.setting import settings
from app.core.security_signature import (
    HEADER_SIGNATURE,
    SignatureCheckError,
    SignatureFailure,
    body_digest,
    build_signed_headers,
    canonical_string,
    check_signature,
    compute_signature,
)
from app.modules_api.base.errors import (
    CONFIG_NOT_FOUND,
    FACTS_EXPIRED,
    IDEMPOTENCY_CONFLICT,
    INVALID_REQUEST,
    INVALID_SIGNATURE,
    SERVICE_UNAVAILABLE,
    SHORTCUT_UNAVAILABLE,
    VERSION_MISMATCH,
)
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    OTHER_CONFIG_VERSION,
    config_envelope,
    facts_data,
    facts_envelope,
)
from tests.modules_api.predict.dec_support import (
    DecEndpointEnv,
    assert_dec_error,
    capture_audits,
    dec_environment,
    encode_body,
    home_payload,
    install_dec_transport,
    make_dec_handler,
    post_dec,
    signed_headers,
)

#: 契约 §4.3 原始正文（逐字节，无空格，字段顺序与原件一致）
_VECTOR_BODY = (
    '{"request_id":"req-ask","config_version":"990618729dc2ff331834ea3258917b7589687e448dfc79edd000908a52ca04a6",'
    '"facts_ref":"00000000-0000-4000-8000-000000000017","type":1,"scene":"CHAT",'
    '"message":"如何配置 Authenticator？"}'
).encode("utf-8")
_VECTOR_SECRET = "example-only-dec-signing-key"
_VECTOR_TIMESTAMP = "1797033600000"
_VECTOR_TIMESTAMP_MS = 1_797_033_600_000
_VECTOR_NONCE = "example-dec-nonce-0001"
_VECTOR_DIGEST = "bd7a7ed6112c13aeccc5bbde2ba69288a186a48119f61d6848c5421f02dde2cb"
_VECTOR_SIGNATURE = "22af94f42000c0c01466a9e2644ea988cbbe23affdb3b0120981e2dd714bd91d"
_VECTOR_CANONICAL = "\n".join(
    [
        "v1",
        "gsi-service",
        _VECTOR_TIMESTAMP,
        _VECTOR_NONCE,
        "POST",
        "/v3/dec/chat",
        _VECTOR_DIGEST,
    ]
)
_VECTOR_HEADERS = {
    "X-AI-Signature-Version": "v1",
    "X-AI-Client-Id": "gsi-service",
    "X-AI-Timestamp": _VECTOR_TIMESTAMP,
    "X-AI-Nonce": _VECTOR_NONCE,
    "X-AI-Signature": _VECTOR_SIGNATURE,
}


def test_offline_signature_vector_matches_contract_byte_for_byte() -> None:
    """契约 §4.4 离线向量：正文摘要、七行原文、签名与构造器逐字节一致。"""
    assert body_digest(_VECTOR_BODY) == _VECTOR_DIGEST
    canonical = canonical_string(
        client_id="gsi-service",
        timestamp=_VECTOR_TIMESTAMP,
        nonce=_VECTOR_NONCE,
        method="POST",
        target="/v3/dec/chat",
        body=_VECTOR_BODY,
    )
    assert canonical == _VECTOR_CANONICAL
    assert compute_signature(_VECTOR_SECRET, canonical) == _VECTOR_SIGNATURE
    headers = build_signed_headers(
        _VECTOR_SECRET,
        client_id="gsi-service",
        method="POST",
        path="/v3/dec/chat",
        body=_VECTOR_BODY,
        timestamp_ms=_VECTOR_TIMESTAMP_MS,
        nonce=_VECTOR_NONCE,
    )
    assert headers[HEADER_SIGNATURE] == _VECTOR_SIGNATURE
    assert headers["X-AI-Timestamp"] == _VECTOR_TIMESTAMP
    assert headers["X-AI-Nonce"] == _VECTOR_NONCE

    verified = check_signature(
        _VECTOR_HEADERS,
        method="POST",
        path="/v3/dec/chat",
        query="",
        body=_VECTOR_BODY,
        secret=_VECTOR_SECRET,
        client_id="gsi-service",
        clock_skew_ms=300_000,
        current_ms=_VECTOR_TIMESTAMP_MS,
    )
    assert verified.signature_hex == _VECTOR_SIGNATURE


def test_offline_signature_vector_rejects_old_v2_path() -> None:
    """契约明确旧路径 ``/v2/dec/chat`` 不成立：同一组头按旧路径验签必须失败。"""
    old_path_canonical = canonical_string(
        client_id="gsi-service",
        timestamp=_VECTOR_TIMESTAMP,
        nonce=_VECTOR_NONCE,
        method="POST",
        target="/v2/dec/chat",
        body=_VECTOR_BODY,
    )
    assert compute_signature(_VECTOR_SECRET, old_path_canonical) != _VECTOR_SIGNATURE
    with pytest.raises(SignatureCheckError) as exc_info:
        check_signature(
            _VECTOR_HEADERS,
            method="POST",
            path="/v2/dec/chat",
            query="",
            body=_VECTOR_BODY,
            secret=_VECTOR_SECRET,
            client_id="gsi-service",
            clock_skew_ms=300_000,
            current_ms=_VECTOR_TIMESTAMP_MS,
        )
    assert exc_info.value.reason is SignatureFailure.SIGNATURE_MISMATCH


@pytest.fixture
def dec_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """每个错误样例独占空缓存、内存台账与 03/04 出站桩。"""
    yield from dec_environment(monkeypatch)


_ERROR_CASES: list[tuple[str, int, str, str]] = [
    ("invalid-request", 400, INVALID_REQUEST, "req-ask"),
    ("invalid-signature", 401, INVALID_SIGNATURE, "req-ask"),
    ("config-not-found", 404, CONFIG_NOT_FOUND, "req-ask"),
    ("version-mismatch", 409, VERSION_MISMATCH, "req-ask"),
    ("idempotency-conflict", 409, IDEMPOTENCY_CONFLICT, "req-ask"),
    ("facts-expired", 410, FACTS_EXPIRED, "req-ask"),
    ("service-unavailable", 503, SERVICE_UNAVAILABLE, "req-ask"),
    ("shortcut-unavailable", 503, SHORTCUT_UNAVAILABLE, "req-shortcut"),
]


async def _invoke_error_case(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case: str,
) -> httpx.Response:
    """按错误样例名装配前置条件并打一次 01 接口。"""
    capture_audits(monkeypatch)
    if case == "invalid-request":
        return await post_dec(home_payload(request_id="req-ask", config_version="not-64-hex"))
    if case == "invalid-signature":
        payload = home_payload(request_id="req-ask")
        raw = encode_body(payload)
        headers = signed_headers(raw, secret="wrong-secret")
        return await post_dec(payload, body=raw, headers=headers)
    if case == "config-not-found":
        install_dec_transport(monkeypatch, make_dec_handler(config=config_envelope(code=404)))
    elif case == "version-mismatch":
        install_dec_transport(
            monkeypatch,
            make_dec_handler(facts=facts_envelope(facts_data(config_version=OTHER_CONFIG_VERSION))),
        )
    elif case == "idempotency-conflict":
        first = await post_dec(home_payload(request_id="req-ask"))
        assert first.status_code == 200
        return await post_dec(home_payload(request_id="req-ask", message="changed"))
    elif case == "facts-expired":
        install_dec_transport(monkeypatch, make_dec_handler(facts=facts_envelope(code=410)))
    elif case == "service-unavailable":
        monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 0)
        install_dec_transport(
            monkeypatch,
            make_dec_handler(facts=httpx.Response(500, json={"code": 500, "msg": "err"})),
        )
    elif case == "shortcut-unavailable":
        return await post_dec(home_payload(request_id="req-shortcut", type=2))
    return await post_dec(home_payload(request_id="req-ask"))


@pytest.mark.parametrize(
    ("case", "status_code", "code", "request_id"),
    _ERROR_CASES,
    ids=[item[0] for item in _ERROR_CASES],
)
async def test_eight_error_model_samples_return_two_key_string_body(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
    case: str,
    status_code: int,
    code: str,
    request_id: str,
) -> None:
    """八个错误模型样例：HTTP 状态正确、仅两键字符串错误体、request_id 原样回显。"""
    response = await _invoke_error_case(monkeypatch, dec_env, case)

    data = assert_dec_error(
        response,
        status_code=status_code,
        code=code,
        request_id=request_id,
    )
    assert set(data) == {"request_id", "error"}, "错误体只有两个键"
    assert isinstance(data["request_id"], str) and data["request_id"] == request_id
    assert isinstance(data["error"], str)


async def test_error_body_omits_request_id_when_body_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """取不到 request_id（非 JSON 正文）：错误体只剩 ``error`` 键，不填空串或 null。"""
    capture_audits(monkeypatch)

    response = await post_dec(body=b"not-json-body")

    assert response.status_code == 400
    assert response.json() == {"error": INVALID_REQUEST}
    assert "request_id" not in response.json()
    assert response.text == '{"error": "INVALID_REQUEST"}'
    assert response.headers.get("www-authenticate") is None


async def test_error_body_message_values_are_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
    dec_env: DecEndpointEnv,
) -> None:
    """错误体不回显内部文案或期望值：仅有错误码与请求编号。"""
    capture_audits(monkeypatch)
    install_dec_transport(monkeypatch, make_dec_handler(config=config_envelope(code=404)))

    response = await post_dec(home_payload(request_id="req-ask"))

    assert response.status_code == 404
    assert set(response.json()) == {"request_id", "error"}
    assert response.json()["error"] == CONFIG_NOT_FOUND
    for forbidden in ("配置版本不存在", "配置不存在", CONFIG_VERSION, FACTS_REF_OPEN_FIRST):
        assert forbidden not in response.text

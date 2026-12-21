"""验签流程（``signature.verify_request``）的纯桩测试。

不连库、不绕 HTTP：验签结果与 nonce 登记器都换成桩，只钉住「流程在哪一步停、
留痕怎样逐步回填、成功后带出哪些信息」。
"""

from collections.abc import Awaitable, Callable

import pytest

from app.modules_api.base import signature
from app.modules_api.base.audit import (
    NONCE_FIRST_USE,
    NONCE_NOT_CHECKED,
    NONCE_REUSED,
    SIGNATURE_FAILED,
    SIGNATURE_PASSED,
    SIGNATURE_SKIPPED,
)
from app.modules_api.base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CATALOG_UNAVAILABLE,
    INVALID_SIGNATURE,
    SERVICE_UNAVAILABLE,
    UNAUTHORIZED,
    ContractApiError,
)
from app.modules_api.base.signature import SecurityTrace, SignatureMaterial, VerifiedRequest, body_meta

_HEADERS = {
    "X-AI-Client-Id": "gsi-service",
    "X-AI-Timestamp": "1793258848000",
    "X-AI-Nonce": "nonce-0000000001",
}
_NOW_MS = 1_800_000_000_000


def _material() -> SignatureMaterial:
    """一份验签通过的材料：字段值本身不参与流程断言，只作原样透传。"""
    return SignatureMaterial(
        client_id="gsi-service",
        nonce="nonce-0000000001",
        timestamp_ms=1_793_258_848_000,
        timestamp_deviation_ms=12,
        signature_digest="9d1c0f4ac3b1",
        headers_present=("X-AI-Client-Id", "X-AI-Timestamp", "X-AI-Nonce"),
    )


def _collect() -> tuple[list[dict[str, object]], Callable[[SecurityTrace], None]]:
    """收集每次 flush 时的安全记录快照（``as_dict`` 每次返回新 dict）。"""
    snapshots: list[dict[str, object]] = []

    def flush(trace: SecurityTrace) -> None:
        snapshots.append(trace.record.as_dict())

    return snapshots, flush


async def _verify(
    *,
    flush: Callable[[SecurityTrace], None],
    check_nonce: Callable[..., Awaitable[bool]] | None = None,
    payload: object = None,
    body: bytes = b"{}",
    unavailable_code: str | None = None,
    unavailable_message: str | None = None,
    unauthorized_code: str | None = None,
    log_body_on_failure: bool = True,
) -> VerifiedRequest:
    """以固定输入调用 ``verify_request``；桩由各用例自己装。"""
    return await signature.verify_request(
        _HEADERS,
        method="POST",
        path="/v1/kb/faq/search",
        query="a=1",
        body=body,
        payload={"request_id": "req-1"} if payload is None else payload,
        flush=flush,
        check_nonce=check_nonce,
        current_ms=_NOW_MS,
        unavailable_code=unavailable_code,
        unavailable_message=unavailable_message,
        unauthorized_code=unauthorized_code,
        log_body_on_failure=log_body_on_failure,
    )


async def test_missing_secret_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """共享密钥未配置：503 失败关闭，且不进入验签。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "   ")
    verify_calls: list[str] = []

    def _verify_signature(*_args: object, **_kwargs: object) -> SignatureMaterial:
        verify_calls.append("verify")
        return _material()

    monkeypatch.setattr(signature, "verify_signature", _verify_signature)
    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush)

    assert exc_info.value.code == AUTHORIZATION_UNAVAILABLE
    assert exc_info.value.message == "服务端未配置 HMAC 共享密钥，暂不可用。"
    assert verify_calls == [], "缺密钥时不能进入验签"
    assert [item["failure_code"] for item in snapshots] == [None, AUTHORIZATION_UNAVAILABLE]


async def test_signature_failure_marks_failed_and_skips_nonce(monkeypatch: pytest.MonkeyPatch) -> None:
    """验签失败：留痕记 failed 与失败码，不登记 nonce。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")

    def _reject(*_args: object, **_kwargs: object) -> SignatureMaterial:
        raise ContractApiError(UNAUTHORIZED, "签名不匹配。")

    monkeypatch.setattr(signature, "verify_signature", _reject)
    nonce_calls: list[str] = []

    async def _register(**_kwargs: object) -> bool:
        nonce_calls.append("register")
        return True

    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, check_nonce=_register)

    assert exc_info.value.code == UNAUTHORIZED
    assert nonce_calls == [], "验签没过不能登记 nonce，否则伪造请求能抢占合法 nonce"
    assert snapshots[-1]["signature_result"] == SIGNATURE_FAILED
    assert snapshots[-1]["failure_code"] == UNAUTHORIZED
    assert snapshots[-1]["nonce_state"] == NONCE_NOT_CHECKED


async def test_reused_nonce_rejected_with_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    """nonce 已用：签名已通过的留痕保留，记 reused 与 401。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    monkeypatch.setattr(signature, "verify_signature", lambda *_a, **_k: _material())

    async def _reused(**_kwargs: object) -> bool:
        return False

    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, check_nonce=_reused)

    assert exc_info.value.code == UNAUTHORIZED
    assert snapshots[-1]["signature_result"] == SIGNATURE_PASSED
    assert snapshots[-1]["nonce_state"] == NONCE_REUSED
    assert snapshots[-1]["failure_code"] == UNAUTHORIZED


async def test_reused_nonce_uses_custom_unauthorized_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """特化未授权码：nonce 重放的异常码与留痕失败码同步改为传入码。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    monkeypatch.setattr(signature, "verify_signature", lambda *_a, **_k: _material())

    async def _reused(**_kwargs: object) -> bool:
        return False

    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, check_nonce=_reused, unauthorized_code=INVALID_SIGNATURE)

    assert exc_info.value.code == INVALID_SIGNATURE
    assert exc_info.value.status_code == 401
    assert snapshots[-1]["nonce_state"] == NONCE_REUSED
    assert snapshots[-1]["failure_code"] == INVALID_SIGNATURE


async def test_verify_request_forwards_unauthorized_code_to_verify_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验签失败：unauthorized_code 透传给 verify_signature，失败码与留痕同步。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    received: list[str | None] = []

    def _reject(*_args: object, **kwargs: object) -> SignatureMaterial:
        code = kwargs.get("unauthorized_code")
        received.append(code if isinstance(code, str) else None)
        raise ContractApiError(INVALID_SIGNATURE, "签名不匹配。")

    monkeypatch.setattr(signature, "verify_signature", _reject)
    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, unauthorized_code=INVALID_SIGNATURE)

    assert received == [INVALID_SIGNATURE]
    assert exc_info.value.code == INVALID_SIGNATURE
    assert snapshots[-1]["signature_result"] == SIGNATURE_FAILED
    assert snapshots[-1]["failure_code"] == INVALID_SIGNATURE


def test_verify_signature_custom_unauthorized_code() -> None:
    """验签失败归口可特化未授权码：缺头仍 401，但码为传入值；默认不变。"""
    with pytest.raises(ContractApiError) as custom:
        signature.verify_signature(
            {},
            method="POST",
            path="/v3/dec/chat",
            query="",
            body=b"{}",
            secret="test-secret",
            client_id="gsi-service",
            unauthorized_code=INVALID_SIGNATURE,
        )
    assert custom.value.code == INVALID_SIGNATURE
    assert custom.value.status_code == 401

    with pytest.raises(ContractApiError) as default:
        signature.verify_signature(
            {},
            method="POST",
            path="/v1/kb/faq/search",
            query="",
            body=b"{}",
            secret="test-secret",
            client_id="gsi-service",
        )
    assert default.value.code == UNAUTHORIZED


async def test_missing_secret_keeps_unavailable_code_over_unauthorized_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同时特化两类码：缺密钥仍落不可用码（503），不被未授权码覆盖。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "   ")
    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(
            flush=flush,
            unavailable_code=SERVICE_UNAVAILABLE,
            unauthorized_code=INVALID_SIGNATURE,
        )

    assert exc_info.value.code == SERVICE_UNAVAILABLE
    assert exc_info.value.status_code == 503
    assert snapshots[-1]["failure_code"] == SERVICE_UNAVAILABLE


async def test_nonce_store_failure_marks_failure_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """防重放台账不可用：503 上抛，留痕带失败码。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    monkeypatch.setattr(signature, "verify_signature", lambda *_a, **_k: _material())

    async def _broken(**_kwargs: object) -> bool:
        raise ContractApiError(AUTHORIZATION_UNAVAILABLE, "签名防重放台账暂不可用，请稍后重试。")

    snapshots, flush = _collect()

    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, check_nonce=_broken)

    assert exc_info.value.code == AUTHORIZATION_UNAVAILABLE
    assert exc_info.value.message == "签名防重放台账暂不可用，请稍后重试。"
    assert snapshots[-1]["failure_code"] == AUTHORIZATION_UNAVAILABLE
    assert snapshots[-1]["nonce_state"] == NONCE_NOT_CHECKED


async def test_custom_unavailable_code_applies_to_missing_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """特化不可用码：缺密钥落传入的码与默认/显式文案，留痕同步。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "   ")

    snapshots, flush = _collect()
    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, unavailable_code=CATALOG_UNAVAILABLE)
    assert exc_info.value.code == CATALOG_UNAVAILABLE
    assert exc_info.value.message == "开单目录暂不可用"
    assert exc_info.value.status_code == 503
    assert exc_info.value.retryable is True
    assert snapshots[-1]["failure_code"] == CATALOG_UNAVAILABLE

    snapshots, flush = _collect()
    with pytest.raises(ContractApiError) as exc_info:
        await _verify(
            flush=flush,
            unavailable_code=CATALOG_UNAVAILABLE,
            unavailable_message="开单目录暂不可用（特化）",
        )
    assert exc_info.value.message == "开单目录暂不可用（特化）"
    assert snapshots[-1]["failure_code"] == CATALOG_UNAVAILABLE


async def test_custom_unavailable_code_applies_to_nonce_store_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """特化不可用码：nonce 台账不可用也落传入的码与文案。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    monkeypatch.setattr(signature, "verify_signature", lambda *_a, **_k: _material())

    async def _broken(**_kwargs: object) -> bool:
        raise ContractApiError(AUTHORIZATION_UNAVAILABLE, "签名防重放台账暂不可用，请稍后重试。")

    snapshots, flush = _collect()
    with pytest.raises(ContractApiError) as exc_info:
        await _verify(flush=flush, check_nonce=_broken, unavailable_code=CATALOG_UNAVAILABLE)

    assert exc_info.value.code == CATALOG_UNAVAILABLE
    assert exc_info.value.message == "开单目录暂不可用"
    assert exc_info.value.status_code == 503
    assert exc_info.value.retryable is True
    assert snapshots[-1]["failure_code"] == CATALOG_UNAVAILABLE


async def test_log_body_on_failure_false_hides_request_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """DEBUG 验签失败：默认打印正文原文，特化关闭时只留摘要与长度。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    monkeypatch.setattr(signature.settings, "DEBUG", True)

    def _reject(*_args: object, **_kwargs: object) -> SignatureMaterial:
        raise ContractApiError(UNAUTHORIZED, "签名不匹配。")

    monkeypatch.setattr(signature, "verify_signature", _reject)
    calls: list[str] = []

    class _Recorder:
        def warning(self, message: str, *_args: object, **_kwargs: object) -> None:
            calls.append(str(message))

    monkeypatch.setattr(signature, "logger", _Recorder())
    secret_body = b'{"problem":"VPN-\xe8\xbf\x9e\xe6\x8e\xa5\xe5\xa4\xb1\xe8\xb4\xa5-\xe6\x9c\xba\xe5\xaf\x86"}'

    _, flush = _collect()
    with pytest.raises(ContractApiError):
        await _verify(flush=flush, body=secret_body, log_body_on_failure=False)
    assert all("请求体原文" not in message for message in calls)
    assert "VPN" not in "\n".join(calls)

    calls.clear()
    _, flush = _collect()
    with pytest.raises(ContractApiError):
        await _verify(flush=flush, body=secret_body)
    assert any("请求体原文" in message for message in calls)


async def test_success_returns_material_and_body_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    """成功路径：逐步回填留痕（初态 → 验签通过 → nonce 首用），带出验签材料与正文元信息。"""
    monkeypatch.setattr(signature.settings, "CONTRACT_V1_SHARED_SECRET", "test-secret")
    material = _material()
    monkeypatch.setattr(signature, "verify_signature", lambda *_a, **_k: material)
    registered: list[dict[str, object]] = []

    async def _first_use(**kwargs: object) -> bool:
        registered.append(kwargs)
        return True

    snapshots, flush = _collect()

    verified = await _verify(
        flush=flush,
        check_nonce=_first_use,
        payload={"request_id": "req-1", "user_id": "u-1"},
    )

    assert verified.material == material
    assert (verified.request_id, verified.user_id) == ("req-1", "u-1")
    assert registered == [
        {"client_id": "gsi-service", "nonce": "nonce-0000000001", "request_id": "req-1", "current_ms": _NOW_MS}
    ]
    assert [item["signature_result"] for item in snapshots] == [
        SIGNATURE_SKIPPED,
        SIGNATURE_PASSED,
        SIGNATURE_PASSED,
    ]
    assert [item["nonce_state"] for item in snapshots] == [
        NONCE_NOT_CHECKED,
        NONCE_NOT_CHECKED,
        NONCE_FIRST_USE,
    ]
    assert snapshots[-1]["failure_code"] is None
    assert snapshots[-1]["signature_digest"] == material.signature_digest


def test_body_meta_reads_request_and_user_id() -> None:
    """正文里的 request_id / user_id 转成字符串，供审计回带与操作人回填。"""
    assert body_meta({"request_id": "req-1", "user_id": 42}) == ("req-1", "42")


def test_body_meta_tolerates_missing_or_non_dict() -> None:
    """缺字段、空串或非对象正文都取不到，不影响主流程。"""
    assert body_meta({"request_id": "", "user_id": None}) == (None, None)
    assert body_meta(["req-1"]) == (None, None)

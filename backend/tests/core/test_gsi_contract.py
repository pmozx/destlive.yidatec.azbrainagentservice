"""GSI 契约出站客户端：签名路径按网关重写口径与业务码判定的回归测试。"""

from collections.abc import Callable

import httpx
import pytest
from pydantic import ValidationError

from app.config.setting import Settings, settings
from app.core.clients import gsi_contract
from app.core.security_signature import (
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    build_signed_headers,
)

BASE_URL = "https://gsi.example.com/gsi-test-api"
SECRET = "unit-test-gsi-secret"
CLIENT_ID = "ai-service"


def _configure(monkeypatch: pytest.MonkeyPatch, *, source: str, target: str) -> None:
    """写入测试用 GSI 出站配置与签名路径重写口径。"""
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", BASE_URL)
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", source)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", target)


def _expected_signature(request: httpx.Request, *, signed_path: str, body: bytes) -> str:
    """按给定期望签名路径与请求头时间戳/nonce 重算签名，用于比对实际出站签名。"""
    headers = build_signed_headers(
        SECRET,
        client_id=CLIENT_ID,
        method=request.method,
        path=signed_path,
        query=request.url.query.decode(),
        body=body,
        timestamp_ms=int(request.headers[HEADER_TIMESTAMP]),
        nonce=request.headers[HEADER_NONCE],
    )
    return headers[HEADER_SIGNATURE]


async def test_get_qc_rules_signs_rewritten_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """启用重写口径时：请求仍打外部前缀路径，但签名第 6 行取重写后的 /gsi-api 路径。

    Args:
        monkeypatch: pytest 夹具，用于覆写 GSI 出站配置。
    """
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": {"schema_version": "4.0"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        response = await gsi_contract.get_qc_rules(client=client)
    finally:
        await client.aclose()

    assert response.business_code == 200
    sent = captured[0]
    assert str(sent.url) == f"{BASE_URL}/internal/ai/qc-rules"
    assert sent.headers[HEADER_SIGNATURE] == _expected_signature(
        sent, signed_path="/gsi-api/internal/ai/qc-rules", body=b""
    )
    assert sent.headers[HEADER_SIGNATURE] != _expected_signature(
        sent, signed_path="/gsi-test-api/internal/ai/qc-rules", body=b""
    )


async def test_callback_signs_rewritten_path_from_task_callback_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """任务自带 callback_url 同样按网关重写口径签名，签名与发送正文共用同一份字节。

    Args:
        monkeypatch: pytest 夹具，用于覆写 GSI 出站配置。
    """
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 200, "msg": "success"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        await gsi_contract.post_qc_callback(
            "job-test",
            {"job_id": "job-test", "status": "accepted", "progress": 0},
            callback_url=f"{BASE_URL}/internal/ai/qc-callback",
            client=client,
        )
    finally:
        await client.aclose()

    sent = captured[0]
    assert str(sent.url) == f"{BASE_URL}/internal/ai/qc-callback"
    assert sent.headers[HEADER_SIGNATURE] == _expected_signature(
        sent, signed_path="/gsi-api/internal/ai/qc-callback", body=sent.content
    )


async def test_sign_path_unchanged_when_rewrite_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置重写口径时沿用实际请求路径签名，不影响直连/其他环境。

    Args:
        monkeypatch: pytest 夹具，用于覆写 GSI 出站配置。
    """
    _configure(monkeypatch, source="", target="")
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        await gsi_contract.get_qc_rules(client=client)
    finally:
        await client.aclose()

    sent = captured[0]
    assert sent.headers[HEADER_SIGNATURE] == _expected_signature(
        sent, signed_path="/gsi-test-api/internal/ai/qc-rules", body=b""
    )


async def test_http_200_business_401_is_non_retryable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """GSI 应用层鉴权失败为 HTTP 200 + 业务码 401：按业务失败抛出且不可重试。

    Args:
        monkeypatch: pytest 夹具，用于覆写 GSI 出站配置。
    """
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 401, "msg": "AI 回调签名无效"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(gsi_contract.GsiContractError) as excinfo:
            await gsi_contract.get_qc_rules(client=client)
    finally:
        await client.aclose()

    error = excinfo.value
    assert error.code == "GSI_BUSINESS_401"
    assert error.status_code == 200
    assert error.business_code == 401
    assert error.retryable is False
    assert error.summary == "AI 回调签名无效"


def test_settings_requires_sign_path_rewrite_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """签名路径重写的前后缀必须成对配置，只配一个时启动期就报错。

    Args:
        monkeypatch: pytest 夹具，用于设置环境变量。
    """
    monkeypatch.setenv("GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "/gsi-test-api")
    monkeypatch.setenv("GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    with pytest.raises(ValidationError) as excinfo:
        Settings()
    assert "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM" in str(excinfo.value)

    monkeypatch.setenv("GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "/gsi-api")
    loaded = Settings()
    assert loaded.GSI_CONTRACT_SIGN_PATH_REWRITE_FROM == "/gsi-test-api"
    assert loaded.GSI_CONTRACT_SIGN_PATH_REWRITE_TO == "/gsi-api"


async def test_get_cti_catalog_signs_rewritten_path_with_empty_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """CTI 目录拉取：GET + 空正文签名，UAT 场景签名路径按重写后的 /gsi-api 口径。"""
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": {"items": []}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        response = await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    assert gsi_contract.CTI_CATALOG_PATH == "/internal/ai/cti-catalog"
    assert "CTI_CATALOG_PATH" in gsi_contract.__all__
    assert "get_cti_catalog" in gsi_contract.__all__
    assert response.status_code == 200
    assert response.business_code == 200
    assert response.body == {"code": 200, "msg": "success", "data": {"items": []}}
    assert len(captured) == 1
    sent = captured[0]
    assert sent.method == "GET"
    assert sent.content == b""
    assert str(sent.url) == f"{BASE_URL}/internal/ai/cti-catalog"
    assert sent.headers[HEADER_SIGNATURE] == _expected_signature(
        sent, signed_path="/gsi-api/internal/ai/cti-catalog", body=b""
    )
    assert sent.headers[HEADER_SIGNATURE] != _expected_signature(
        sent, signed_path="/gsi-test-api/internal/ai/cti-catalog", body=b""
    )


async def test_get_cti_catalog_signs_actual_path_without_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置重写口径时：CTI 目录按实际请求路径签名，不影响直连环境。"""
    _configure(monkeypatch, source="", target="")
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 200, "msg": "success", "data": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    sent = captured[0]
    assert str(sent.url) == f"{BASE_URL}/internal/ai/cti-catalog"
    assert sent.headers[HEADER_SIGNATURE] == _expected_signature(
        sent, signed_path="/gsi-test-api/internal/ai/cti-catalog", body=b""
    )


async def test_get_cti_catalog_http_failure_is_classified_and_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 非 2xx：按既有出站分类抛出可重试错误，单次调用只发一次请求。"""
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, json={"code": 503, "msg": "upstream down"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(gsi_contract.GsiContractError) as excinfo:
            await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    error = excinfo.value
    assert error.code == "GSI_HTTP_503"
    assert error.status_code == 503
    assert error.retryable is True
    assert error.summary == "upstream down"
    assert len(calls) == 1


async def test_get_cti_catalog_business_failure_is_non_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP 200 + 业务码 401：按业务失败抛出且不可重试，不重发请求。"""
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"code": 401, "msg": "AI 回调签名无效"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(gsi_contract.GsiContractError) as excinfo:
            await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    error = excinfo.value
    assert error.code == "GSI_BUSINESS_401"
    assert error.business_code == 401
    assert error.retryable is False
    assert error.summary == "AI 回调签名无效"
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("exc_factory", "expected_code"),
    [
        (lambda: httpx.ReadTimeout("timeout"), "GSI_TIMEOUT"),
        (lambda: httpx.ConnectError("refused"), "GSI_NETWORK_ERROR"),
    ],
)
async def test_get_cti_catalog_timeout_and_network_errors_are_retryable(
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Callable[[], httpx.HTTPError],
    expected_code: str,
) -> None:
    """超时与网络异常：按既有分类抛出可重试错误，且函数内部不重试。"""
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise exc_factory()

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(gsi_contract.GsiContractError) as excinfo:
            await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    assert excinfo.value.code == expected_code
    assert excinfo.value.retryable is True
    assert len(calls) == 1


async def test_get_cti_catalog_missing_secret_fails_before_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺少出站共享密钥：按未配置错误失败，且不会发出任何请求。"""
    _configure(monkeypatch, source="/gsi-test-api", target="/gsi-api")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", "   ")
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"code": 200})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(gsi_contract.GsiContractError) as excinfo:
            await gsi_contract.get_cti_catalog(client=client)
    finally:
        await client.aclose()

    assert excinfo.value.code == "GSI_CONTRACT_NOT_CONFIGURED"
    assert excinfo.value.retryable is False
    assert calls == []

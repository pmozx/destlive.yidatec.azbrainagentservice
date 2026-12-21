"""预测 /v3/dec/chat 测试公共装置：自签五头、MockTransport 出站、配置隔离与 DEC 错误体断言。

与 ``tests/modules_api/cti/cti_support.py`` 共享内存 nonce / 幂等台账与审计断言口径；
本模块只补预测契约特有的样例入参、字符串错误体断言与 03/04 出站桩。
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.core.agents.scenes import unavailable_error
from app.core.clients import gsi_contract
from app.core.router_class import _REDACTED, _SENSITIVE_KEYS
from app.core.security_signature import build_signed_headers
from app.modules.predict.dec import answer as answer_module
from app.modules.predict.dec import config_cache
from app.modules_api.base import deps as deps_module
from app.modules_api.predict.dec.schema import REQUEST_ID_HEADER
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    DEFAULT_REQUEST_ID,
    EVENT_ID,
    EVENT_OCCURRED_AT,
    FACTS_REF_OPEN_FIRST,
    config_envelope,
    facts_envelope,
    new_nonce,
)
from tests.modules_api.cti.cti_support import (
    MemoryIdempotencyService,
    MemoryNonceStore,
    assert_audit_omits,
    assert_security_check,
    capture_audits,
    encode_body,
    install_idempotency_ledger,
)
from tests.support import call

__all__ = [
    "CHAT_MESSAGE",
    "CHAT_REQUEST_ID",
    "CLIENT_ID",
    "ENDPOINT",
    "EVENT_ENDPOINT",
    "EVENT_ID",
    "EVENT_OCCURRED_AT",
    "EVENT_REQUEST_ID",
    "EVENT_SUBJECT_REF",
    "EVENT_SUMMARY",
    "GSI_BASE_URL",
    "GSI_CLIENT_ID",
    "MemoryIdempotencyService",
    "MemoryNonceStore",
    "REQUEST_ID",
    "SECRET",
    "SUMMARY",
    "DecEndpointEnv",
    "assert_audit_omits",
    "assert_dec_error",
    "assert_security_check",
    "capture_audits",
    "chat_payload",
    "config_calls",
    "configure_dec_settings",
    "dec_environment",
    "delayed",
    "encode_body",
    "event_detail",
    "event_payload",
    "facts_calls",
    "home_payload",
    "install_dec_transport",
    "install_idempotency_ledger",
    "make_dec_handler",
    "post_dec",
    "post_dec_event",
    "redacted_body",
    "signed_headers",
]

#: 被测契约端点（01 对话决策 / 02 事件决策）
ENDPOINT = "/v3/dec/chat"
EVENT_ENDPOINT = "/v3/dec/events"
#: 测试用共享密钥与调用方标识（入站 / 出站自签自验，不依赖真实密钥）
SECRET = "unit-test-dec-shared-secret"
CLIENT_ID = "gsi-service"
GSI_CLIENT_ID = "ai-service"
#: 接口 03/04 出站目标（仅用于拼地址，实际由 MockTransport 拦截）
GSI_BASE_URL = "https://gsi.example.com/gsi-api"
#: controller summary（审计 description 的成功口径）
SUMMARY = "对话决策"
EVENT_SUMMARY = "事件决策"
#: 默认请求编号、事件编号 / 类型 / 主体与敏感消息样例
REQUEST_ID = DEFAULT_REQUEST_ID
CHAT_REQUEST_ID = "req-chat-1"
CHAT_MESSAGE = "如何配置 Authenticator？-机密消息原文"
EVENT_REQUEST_ID = "req-ev-1"
EVENT_SUBJECT_REF = "d-ipad"
#: 区分「显式不设置请求头」与「未传参时按正文推导」
_UNSET = object()


def configure_dec_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """统一钉住契约 / 审计 / 预测配置以隔离本机环境；nonce 台账由调用方替换。"""
    monkeypatch.setattr(settings, "CONTRACT_V1_ENABLE", True)
    monkeypatch.setattr(settings, "CONTRACT_TEST_ENABLE", False)
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "CONTRACT_V1_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "CONTRACT_CLOCK_SKEW_MS", 300_000)
    monkeypatch.setattr(settings, "CONTRACT_NONCE_TTL_SECONDS", 600)
    monkeypatch.setattr(settings, "CONTRACT_AUTHORIZATION_MAX_TTL_MS", 120_000)
    monkeypatch.setattr(settings, "CONTRACT_IDEMPOTENCY_TTL_DAYS", 90)
    monkeypatch.setattr(settings, "API_LOG_ENABLE", True)
    monkeypatch.setattr(settings, "API_LOG_RECORD_METHOD", ["POST", "PUT", "PATCH", "DELETE"])
    monkeypatch.setattr(settings, "API_LOG_FORCE_PATHS", ["/v1", "/v3"])
    monkeypatch.setattr(settings, "API_LOG_USER_HEADER", "")
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", GSI_BASE_URL)
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", GSI_CLIENT_ID)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_TIMEOUT", 10.0)
    monkeypatch.setattr(settings, "DEC_HTTP_TIMEOUT_SECONDS", 5.0)
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 2)
    monkeypatch.setattr(settings, "DEC_HTTP_RETRY_BACKOFF_SECONDS", 0.2)
    monkeypatch.setattr(settings, "DEC_TOTAL_BUDGET_SECONDS", 10.0)
    monkeypatch.setattr(settings, "DEC_CONFIG_CACHE_MAX_ENTRIES", 32)
    monkeypatch.setattr(settings, "DEC_ANSWER_TIMEOUT", 30.0)


def home_payload(**overrides: Any) -> dict[str, Any]:
    """一份合法 HOME 请求体；用例只覆盖自己关心的字段。"""
    body: dict[str, Any] = {
        "request_id": REQUEST_ID,
        "config_version": CONFIG_VERSION,
        "facts_ref": FACTS_REF_OPEN_FIRST,
        "type": 1,
        "scene": "HOME",
        "message": "",
    }
    body.update(overrides)
    return body


def chat_payload(**overrides: Any) -> dict[str, Any]:
    """一份合法 CHAT 请求体（默认带敏感消息原文，用于脱敏断言）。"""
    body: dict[str, Any] = {
        "request_id": CHAT_REQUEST_ID,
        "config_version": CONFIG_VERSION,
        "facts_ref": FACTS_REF_OPEN_FIRST,
        "type": 1,
        "scene": "CHAT",
        "message": CHAT_MESSAGE,
    }
    body.update(overrides)
    return body


def event_detail(**overrides: Any) -> dict[str, Any]:
    """一份合法 02 事件体；用例只覆盖自己关心的字段。"""
    detail: dict[str, Any] = {
        "id": EVENT_ID,
        "type": "TASK_COMPLETED",
        "occurred_at": EVENT_OCCURRED_AT,
        "subject_ref": EVENT_SUBJECT_REF,
    }
    detail.update(overrides)
    return detail


def event_payload(
    *,
    event: Any = None,
    **overrides: Any,
) -> dict[str, Any]:
    """一份合法 02 事件决策请求体；``event`` 可整体替换（含边角用例的非对象值）。"""
    body: dict[str, Any] = {
        "request_id": EVENT_REQUEST_ID,
        "config_version": CONFIG_VERSION,
        "facts_ref": FACTS_REF_OPEN_FIRST,
        "event": event_detail() if event is None else (dict(event) if isinstance(event, dict) else event),
    }
    body.update(overrides)
    return body


def redacted_body(value: Any) -> Any:
    """按全局敏感键 + DEC 请求级脱敏口径递归复刻审计载荷：``message`` 与敏感键落掩码。"""
    if isinstance(value, dict):
        return {
            key: (
                _REDACTED
                if str(key).lower() == "message" or str(key).lower() in _SENSITIVE_KEYS
                else redacted_body(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redacted_body(item) for item in value]
    return value


def signed_headers(
    body: bytes,
    *,
    request_id: Any = _UNSET,
    secret: str | None = None,
    client_id: str | None = None,
    timestamp_ms: int | None = None,
    nonce: str | None = None,
    path: str = ENDPOINT,
) -> dict[str, str]:
    """为 `/v3/dec` 契约 POST 自签五头；默认按正文 request_id 自动补 ``X-Request-Id``。"""
    headers = build_signed_headers(
        SECRET if secret is None else secret,
        client_id=CLIENT_ID if client_id is None else client_id,
        method="POST",
        path=path,
        body=body,
        timestamp_ms=timestamp_ms,
        nonce=nonce or new_nonce(),
    )
    if request_id is _UNSET:
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            value = data.get("request_id")
            if isinstance(value, str) and value.strip():
                headers[REQUEST_ID_HEADER] = value
    elif isinstance(request_id, str):
        headers[REQUEST_ID_HEADER] = request_id
    return headers


async def post_dec(
    payload: Any = None,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    request_id: Any = _UNSET,
    secret: str | None = None,
    client_id: str | None = None,
    timestamp_ms: int | None = None,
    nonce: str | None = None,
) -> httpx.Response:
    """带合法签名（或指定头 / 原始正文）在进程内打对话决策端点。"""
    raw = encode_body(home_payload() if payload is None else payload) if body is None else body
    if headers is None:
        headers = signed_headers(
            raw,
            request_id=request_id,
            secret=secret,
            client_id=client_id,
            timestamp_ms=timestamp_ms,
            nonce=nonce,
        )
    return await call("POST", ENDPOINT, body=raw, headers=headers)


async def post_dec_event(
    payload: Any = None,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    request_id: Any = _UNSET,
    secret: str | None = None,
    client_id: str | None = None,
    timestamp_ms: int | None = None,
    nonce: str | None = None,
) -> httpx.Response:
    """带合法签名（或指定头 / 原始正文）在进程内打事件决策端点。"""
    raw = encode_body(event_payload() if payload is None else payload) if body is None else body
    if headers is None:
        headers = signed_headers(
            raw,
            request_id=request_id,
            secret=secret,
            client_id=client_id,
            timestamp_ms=timestamp_ms,
            nonce=nonce,
            path=EVENT_ENDPOINT,
        )
    return await call("POST", EVENT_ENDPOINT, body=raw, headers=headers)


def _clone_response(response: httpx.Response) -> httpx.Response:
    """复制 MockTransport 响应，避免复用同一个流式响应对象。"""
    return httpx.Response(
        response.status_code,
        content=response.content,
        headers=response.headers,
    )


def _as_response(result: Any) -> httpx.Response:
    """把 handler 返回值归一成响应：dict 视为 200 JSON，响应对象原样复制。"""
    if isinstance(result, httpx.Response):
        return _clone_response(result)
    if isinstance(result, dict):
        return httpx.Response(200, json=result)
    raise TypeError(f"出站桩返回值非法：{type(result).__name__}")


async def _resolve_response(
    spec: Any,
    request: httpx.Request,
    default_body: dict[str, Any],
) -> httpx.Response:
    """按 spec 形态产出响应：None 取默认体、callable 调用后归一、字典 / 响应直接归一。"""
    if spec is None:
        return _as_response(default_body)
    if callable(spec):
        result = spec(request)
        if inspect.isawaitable(result):
            result = await result
        return _as_response(result)
    return _as_response(spec)


def make_dec_handler(
    *,
    config: Any = None,
    facts: Any = None,
) -> Callable[[httpx.Request], Any]:
    """构造 03/04 出站路由桩：按路径前缀分派到 config / facts 规格。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if gsi_contract.DEC_CONFIGS_PATH_PREFIX in path:
            return await _resolve_response(config, request, config_envelope())
        if gsi_contract.DEC_FACTS_PATH_PREFIX in path:
            return await _resolve_response(facts, request, facts_envelope())
        return httpx.Response(404, json={"code": 404, "msg": "not found"})

    return handler


def install_dec_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], Any] | None = None,
) -> list[dict[str, Any]]:
    """挂载 MockTransport 并记录出站调用（方法 / 路径 / URL / 小写请求头）。"""
    inner = make_dec_handler() if handler is None else handler
    calls: list[dict[str, Any]] = []

    async def recording_handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "url": str(request.url),
                "headers": {key.lower(): value for key, value in request.headers.items()},
            }
        )
        result = inner(request)
        if inspect.isawaitable(result):
            result = await result
        return result

    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(recording_handler)),
    )
    return calls


def config_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """筛出接口 03 配置回查的调用记录。"""
    return [item for item in calls if gsi_contract.DEC_CONFIGS_PATH_PREFIX in item["path"]]


def facts_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """筛出接口 04 事实回查的调用记录。"""
    return [item for item in calls if gsi_contract.DEC_FACTS_PATH_PREFIX in item["path"]]


def delayed(delay: float, spec: Any) -> Callable[[httpx.Request], Any]:
    """给某个出站规格套一层延迟，用于超时与并行性用例。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(delay)
        return await _resolve_response(spec, request, {})

    return handler


def assert_dec_error(
    response: httpx.Response,
    *,
    status_code: int,
    code: str,
    request_id: Any = _UNSET,
) -> dict[str, Any]:
    """断言 DEC 两键字符串错误体、HTTP 状态与 401 诊断头。"""
    assert response.status_code == status_code
    if status_code == 401:
        assert response.headers.get("www-authenticate") == 'HMAC realm="ai-service"'
    else:
        assert response.headers.get("www-authenticate") is None
    data = response.json()
    assert isinstance(data, dict)
    assert set(data) <= {"request_id", "error"}
    assert isinstance(data["error"], str)
    assert data["error"] == code
    if request_id is None:
        assert data == {"error": code}
    elif isinstance(request_id, str):
        assert data == {"request_id": request_id, "error": code}
    return data


@dataclass
class DecEndpointEnv:
    """单测环境句柄：内存幂等台账、内存 nonce 台账与出站调用录像。"""

    ledger: MemoryIdempotencyService
    nonce_store: MemoryNonceStore
    calls: list[dict[str, Any]]


def dec_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[DecEndpointEnv]:
    """装配隔离测试环境：空配置缓存、钉住配置、替换 nonce / 幂等台账与 03/04 出站。"""
    config_cache.reset_dec_config_cache()
    configure_dec_settings(monkeypatch)
    nonce_store = MemoryNonceStore()
    monkeypatch.setattr(deps_module, "nonce_store", nonce_store)
    ledger = install_idempotency_ledger(monkeypatch)
    calls = install_dec_transport(monkeypatch)

    class _UnavailableAnswerRuntime:
        """默认把话术场景置为不可用：接口用例走确定性降级，不触网触库。"""

        async def scene(self, key: str) -> object:
            """任何场景取用都按不可用失败，由 answer 层降级。"""
            raise unavailable_error(key)

    monkeypatch.setattr(answer_module, "get_agent_runtime", lambda: _UnavailableAnswerRuntime())
    try:
        yield DecEndpointEnv(ledger=ledger, nonce_store=nonce_store, calls=calls)
    finally:
        config_cache.reset_dec_config_cache()

"""票 01 共享契约基座特化缝的默认不变回归测试。

不连库、不绕 HTTP：错误码表、Router 工厂透传、幂等冲突码 / TTL 与验签依赖工厂
都换成记录调用参数的桩，钉住「不传特化参数时行为与改动前一致」。
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest

from app.config.setting import settings
from app.modules.system.idempotency import service as idempotency_service
from app.modules.system.idempotency.service import IdempotencyOutcome
from app.modules_api.base import common, deps, idempotency
from app.modules_api.base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CATALOG_UNAVAILABLE,
    ERROR_CODE_STATUS,
    IDEMPOTENCY_CONFLICT,
    INVALID_REQUEST,
    RETRYABLE_CODES,
    ContractApiError,
    code_for_status,
)
from app.modules_api.base.signature import SignatureMaterial, VerifiedRequest
from tests.support import make_request


def test_catalog_unavailable_code_keeps_503_default_mapping() -> None:
    """CATALOG_UNAVAILABLE 注册为可重试 503，503 状态兜底码仍是 AUTHORIZATION_UNAVAILABLE。"""
    exc = ContractApiError(CATALOG_UNAVAILABLE)

    assert exc.status_code == 503
    assert exc.message == "开单目录暂不可用"
    assert exc.retryable is True
    assert ERROR_CODE_STATUS[CATALOG_UNAVAILABLE] == 503
    assert CATALOG_UNAVAILABLE in RETRYABLE_CODES
    assert code_for_status(503) == AUTHORIZATION_UNAVAILABLE
    assert ERROR_CODE_STATUS[AUTHORIZATION_UNAVAILABLE] == 503


def test_contract_router_default_keeps_verified_signature_dependency() -> None:
    """不传特化参数：Router 仍用全局默认验签依赖，503 描述同时列出两个不可用码。"""
    router = common.make_contract_router(prefix="/v1/kb", tags=["kb"])

    dependencies = [item.dependency for item in router.dependencies]
    assert dependencies == [common.verified_signature, common.enforced_authorization]
    assert router.route_class is common.ContractApiRoute
    description = common.COMMON_RESPONSES[503]["description"]
    assert "AUTHORIZATION_UNAVAILABLE" in description
    assert "CATALOG_UNAVAILABLE" in description


async def test_contract_router_forwards_signature_specialization(monkeypatch: pytest.MonkeyPatch) -> None:
    """特化参数交给 make_verified_signature，并把生成的依赖装到 Router 上。"""
    captured: list[dict[str, object]] = []

    async def sentinel() -> None:
        return None

    def fake_factory(**kwargs: object) -> Callable[..., Awaitable[SignatureMaterial]]:
        captured.append(kwargs)
        return sentinel

    monkeypatch.setattr(common, "make_verified_signature", fake_factory)

    router = common.make_contract_router(
        prefix="/v1/cti",
        tags=["cti"],
        signature_unavailable_code=CATALOG_UNAVAILABLE,
        signature_unavailable_message="开单目录暂不可用（特化）",
        signature_log_body=False,
    )

    assert captured == [
        {
            "unavailable_code": CATALOG_UNAVAILABLE,
            "unavailable_message": "开单目录暂不可用（特化）",
            "log_body_on_failure": False,
        }
    ]
    assert router.dependencies[0].dependency is sentinel
    assert router.dependencies[1].dependency is common.enforced_authorization

    captured.clear()
    router = common.make_contract_router(prefix="/v1/cti", tags=["cti"], signature_log_body=False)
    assert captured == [
        {
            "unavailable_code": None,
            "unavailable_message": None,
            "log_body_on_failure": False,
        }
    ]
    assert router.dependencies[0].dependency is sentinel


class _FakeLedgerService:
    """幂等台账服务桩：按顺序返回预约结果，并记录 reserve / complete 的调用参数。"""

    def __init__(self, outcomes: list[IdempotencyOutcome]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def reserve(self, **kwargs: object) -> IdempotencyOutcome:
        self.calls.append(("reserve", kwargs))
        return self._outcomes.pop(0)

    async def complete(self, **kwargs: object) -> None:
        self.calls.append(("complete", kwargs))


def _patch_service(
    monkeypatch: pytest.MonkeyPatch, outcomes: list[IdempotencyOutcome]
) -> _FakeLedgerService:
    service = _FakeLedgerService(outcomes)
    monkeypatch.setattr(idempotency, "_SERVICE", service)
    return service


async def test_reserve_default_conflict_and_processing_stay_409(monkeypatch: pytest.MonkeyPatch) -> None:
    """不传特化冲突码：同 ID 异正文与处理中仍 409 IDEMPOTENCY_CONFLICT。"""
    _patch_service(
        monkeypatch,
        [IdempotencyOutcome("body_conflict"), IdempotencyOutcome("processing")],
    )

    with pytest.raises(ContractApiError) as conflict:
        await idempotency.reserve(scope="request", biz_id="req-1", body_hash="h1")
    assert conflict.value.code == IDEMPOTENCY_CONFLICT
    assert conflict.value.status_code == 409
    assert conflict.value.retryable is False
    assert conflict.value.message == "相同 request_id=req-1 已用于不同的请求正文。"

    with pytest.raises(ContractApiError) as processing:
        await idempotency.reserve(scope="request", biz_id="req-1", body_hash="h1")
    assert processing.value.code == IDEMPOTENCY_CONFLICT
    assert processing.value.status_code == 409
    assert processing.value.retryable is True
    assert processing.value.message == "原请求仍在处理中，请稍后使用同一正文重试。"


async def test_reserve_custom_conflict_code_and_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """传入特化冲突码：异正文与处理中都用该码，并各自落到指定文案。"""
    _patch_service(
        monkeypatch,
        [IdempotencyOutcome("body_conflict"), IdempotencyOutcome("processing")],
    )

    with pytest.raises(ContractApiError) as conflict:
        await idempotency.reserve(
            scope="request",
            biz_id="req-1",
            body_hash="h1",
            conflict_code=INVALID_REQUEST,
            conflict_message="请求编号已用于不同的开单请求。",
        )
    assert conflict.value.code == INVALID_REQUEST
    assert conflict.value.status_code == 400
    assert conflict.value.retryable is False
    assert conflict.value.message == "请求编号已用于不同的开单请求。"

    with pytest.raises(ContractApiError) as processing:
        await idempotency.reserve(
            scope="request",
            biz_id="req-1",
            body_hash="h1",
            conflict_code=INVALID_REQUEST,
            processing_message="请求编号正在处理中，请使用新的请求编号。",
        )
    assert processing.value.code == INVALID_REQUEST
    assert processing.value.status_code == 400
    assert processing.value.retryable is False
    assert processing.value.message == "请求编号正在处理中，请使用新的请求编号。"


async def test_complete_forwards_ttl_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """幂等层 complete 把 ttl_days 原样透传给台账服务，不传时保持 None。"""
    service = _patch_service(monkeypatch, [])
    result = {"status_code": 200, "body": {}}

    await idempotency.complete(
        scope="request",
        biz_id="req-1",
        body_hash="h1",
        result=result,
        ttl_days=7,
    )
    await idempotency.complete(scope="request", biz_id="req-2", body_hash="h2", result=result)

    assert service.calls == [
        (
            "complete",
            {
                "scope": "request",
                "biz_id": "req-1",
                "body_hash": "h1",
                "result": result,
                "tombstone": False,
                "ttl_days": 7,
            },
        ),
        (
            "complete",
            {
                "scope": "request",
                "biz_id": "req-2",
                "body_hash": "h2",
                "result": result,
                "tombstone": False,
                "ttl_days": None,
            },
        ),
    ]


class _FakeSession:
    """台账会话桩：只提供 async with 与 commit，不碰数据库。"""

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def commit(self) -> None:
        return None


async def test_system_idempotency_service_complete_ttl_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """台账服务 complete：ttl_days 优先、不传取配置值，tombstone 时不过期。"""
    captured: list[dict[str, object]] = []

    class _FakeCRUD:
        def __init__(self, session: object) -> None:
            self._session = session

        async def complete(self, **kwargs: object) -> None:
            captured.append(kwargs)

    monkeypatch.setattr(idempotency_service, "async_session_factory", _FakeSession)
    monkeypatch.setattr(idempotency_service, "SystemIdempotencyCRUD", _FakeCRUD)
    monkeypatch.setattr(settings, "CONTRACT_IDEMPOTENCY_TTL_DAYS", 13)

    service = idempotency_service.SystemIdempotencyService()

    before_custom = datetime.now(UTC)
    await service.complete(scope="request", biz_id="req-1", body_hash="h1", ttl_days=7)
    after_custom = datetime.now(UTC)
    custom_expires = captured[-1]["expires_at"]
    assert isinstance(custom_expires, datetime)
    assert before_custom + timedelta(days=7) <= custom_expires <= after_custom + timedelta(days=7)

    before_default = datetime.now(UTC)
    await service.complete(scope="request", biz_id="req-2", body_hash="h2")
    after_default = datetime.now(UTC)
    default_expires = captured[-1]["expires_at"]
    assert isinstance(default_expires, datetime)
    assert before_default + timedelta(days=13) <= default_expires <= after_default + timedelta(days=13)

    await service.complete(scope="request", biz_id="req-3", body_hash="h3", tombstone=True)
    assert captured[-1]["expires_at"] is None


async def test_make_verified_signature_forwards_specialization(monkeypatch: pytest.MonkeyPatch) -> None:
    """工厂把三个特化参数与 nonce 登记器透传给 verify_request，默认实例保持现行为。"""
    captured: list[dict[str, object]] = []
    material = SignatureMaterial(
        client_id="gsi-service",
        nonce="nonce-0000000001",
        timestamp_ms=1_793_258_848_000,
        timestamp_deviation_ms=0,
        signature_digest="9d1c0f4ac3b1",
        headers_present=("X-AI-Client-Id", "X-AI-Timestamp", "X-AI-Nonce"),
    )

    async def fake_verify_request(*args: object, **kwargs: object) -> VerifiedRequest:
        captured.append(kwargs)
        return VerifiedRequest(material=material, request_id=None, user_id=None)

    monkeypatch.setattr(deps, "verify_request", fake_verify_request)

    dependency = deps.make_verified_signature(
        unavailable_code=CATALOG_UNAVAILABLE,
        unavailable_message="开单目录暂不可用（特化）",
        log_body_on_failure=False,
    )
    await dependency(make_request())
    assert captured[-1]["unavailable_code"] == CATALOG_UNAVAILABLE
    assert captured[-1]["unavailable_message"] == "开单目录暂不可用（特化）"
    assert captured[-1]["log_body_on_failure"] is False
    assert captured[-1]["check_nonce"] == deps.nonce_store.register

    await deps.verified_signature(make_request())
    assert captured[-1]["unavailable_code"] is None
    assert captured[-1]["unavailable_message"] is None
    assert captured[-1]["log_body_on_failure"] is True
    assert captured[-1]["check_nonce"] == deps.nonce_store.register


def test_contract_router_forwards_route_class() -> None:
    """特化路由类：传入则装到 Router 上，不传保持默认 ``ContractApiRoute``。"""

    class _CustomContractRoute(common.ContractApiRoute):
        """仅用于验证 route_class 透传的路由类子类。"""

    router = common.make_contract_router(
        prefix="/tickets/cti",
        tags=["cti"],
        route_class=_CustomContractRoute,
    )
    assert router.route_class is _CustomContractRoute
    default_router = common.make_contract_router(prefix="/v1/kb", tags=["kb"])
    assert default_router.route_class is common.ContractApiRoute

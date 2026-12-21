"""CTI 入站匹配测试公共装置：目录与嵌入桩、内存 nonce / 幂等台账、可控时钟、自签五头与审计断言。

``test_cti_match_endpoint.py``（不连库 HTTP 矩阵）、``test_cti_match_idempotency.py``（幂等矩阵）
与 ``test_cti_match_db_nonce.py``（真实 nonce 台账）共享同一套目录数据、确定性嵌入与错误体断言口径，
保证多份用例只在外部存储（nonce / 幂等台账）上不同。
"""

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.core import router_class
from app.core.clients import gsi_contract
from app.core.router_class import _REDACTED
from app.core.security_signature import build_signed_headers, now_ms
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.cti.cti_match import service as service_module
from app.modules.cti.cti_match.schema import CtiCatalogSnapshot
from app.modules.system.idempotency.crud import (
    STATUS_PROCESSING,
    STATUS_SUCCEEDED,
    STATUS_TOMBSTONE,
)
from app.modules.system.idempotency.service import (
    STATE_BODY_CONFLICT,
    STATE_NEW,
    STATE_PROCESSING,
    STATE_REPLAY,
    IdempotencyOutcome,
)
from app.modules_api.base import idempotency as idempotency_module
from app.modules_api.base.errors import (
    AUTHORIZATION_UNAVAILABLE,
    CATALOG_UNAVAILABLE,
    INTERNAL_ERROR,
)
from app.modules_api.cti.cti_match import idempotency as cti_idempotency_module

from tests.support import call

#: 被测契约端点
ENDPOINT = "/v1/tickets/cti/match"
#: 测试用入站共享密钥与调用方标识（自签自验，不依赖真实密钥）
SECRET = "unit-test-cti-endpoint-secret"
CLIENT_ID = "gsi-service"
#: 接口 02 出站目标（仅用于拼地址，实际由 MockTransport 拦截）
GSI_BASE_URL = "https://gsi.example.com/gsi-api"
#: controller summary（审计 description 的成功口径）
CTI_SUMMARY = "CTI 智能匹配"
#: 目录不可用固定对外文案
CATALOG_UNAVAILABLE_MESSAGE = "开单目录暂不可用"
#: 请求编号 / 问题描述校验失败统一文案
INVALID_PARAMETERS_MESSAGE = "请检查请求编号和问题描述"
REQUEST_ID = "req-cti-001"
PROBLEM = "VPN 连接失败-机密问题原文"


class RecordingLogger:
    """收集日志文案的假 logger（用于断言日志不含请求体原文）。"""

    def __init__(self) -> None:
        self.records: list[str] = []

    def _render(self, message: str, args: tuple[Any, ...]) -> str:
        """把 loguru 风格占位符渲染成最终文案；渲染失败时保留模板本身。"""
        try:
            return message.format(*args)
        except (IndexError, KeyError, ValueError):
            return message

    def info(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 info 级日志。"""
        self.records.append(self._render(message, args))

    def warning(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 warning 级日志。"""
        self.records.append(self._render(message, args))

    def error(self, message: str, *args: Any, **_kwargs: Any) -> None:
        """记录 error 级日志。"""
        self.records.append(self._render(message, args))


class MemoryNonceStore:
    """进程内 nonce 登记桩：首用返回 True、重复返回 False（替代真实台账）。"""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()
        self.calls: list[dict[str, Any]] = []

    async def register(
        self,
        *,
        client_id: str,
        nonce: str,
        request_id: str | None,
        current_ms: int,
    ) -> bool:
        """记录调用参数并返回是否首用。"""
        self.calls.append(
            {
                "client_id": client_id,
                "nonce": nonce,
                "request_id": request_id,
                "current_ms": current_ms,
            }
        )
        key = (client_id, nonce)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


@dataclass
class MemoryIdempotencyRow:
    """内存幂等台账行：字段口径对齐 ``sbp_ai_system_idempotency``。"""

    scope: str
    biz_id: str
    body_hash: str
    status: str = STATUS_PROCESSING
    result_ref: dict[str, Any] | None = None
    created_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime | None = None


class MemoryIdempotencyService:
    """进程内幂等台账桩：镜像 ``SystemIdempotencyService`` 的预约 / 完成 / 释放 / 清理语义。

    ``clock`` 声明时传入，也可由 ``install_cti_clock`` 在装配后替换为可控时钟；
    ``reserve_error`` / ``complete_error`` / ``release_error`` 用于注入台账不可用异常。
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self.clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self.rows: dict[tuple[str, str], MemoryIdempotencyRow] = {}
        self.reserve_calls: list[dict[str, Any]] = []
        self.complete_calls: list[dict[str, Any]] = []
        self.release_calls: list[dict[str, Any]] = []
        self.reserve_error: Exception | None = None
        self.complete_error: Exception | None = None
        self.release_error: Exception | None = None

    def _expires_at(self, now: datetime, ttl_days: int | None) -> datetime:
        """按 ``ttl_days``（缺省 ``CONTRACT_IDEMPOTENCY_TTL_DAYS``）算过期时刻。"""
        days = ttl_days if ttl_days is not None else settings.CONTRACT_IDEMPOTENCY_TTL_DAYS
        return now + timedelta(days=days)

    async def reserve(
        self,
        *,
        scope: str,
        biz_id: str,
        body_hash: str,
        ttl_days: int | None = None,
    ) -> IdempotencyOutcome:
        """预约幂等键：按真实服务顺序判定新建 / 异正文 / 过期接管 / 处理中 / 回放。"""
        self.reserve_calls.append(
            {
                "scope": scope,
                "biz_id": biz_id,
                "body_hash": body_hash,
                "ttl_days": ttl_days,
            }
        )
        if self.reserve_error is not None:
            raise self.reserve_error
        now = self.clock()
        key = (scope, biz_id)
        row = self.rows.get(key)
        if row is None:
            self.rows[key] = MemoryIdempotencyRow(
                scope=scope,
                biz_id=biz_id,
                body_hash=body_hash,
                status=STATUS_PROCESSING,
                result_ref=None,
                created_time=now,
                expires_at=self._expires_at(now, ttl_days),
            )
            return IdempotencyOutcome(STATE_NEW)
        if row.body_hash != body_hash:
            return IdempotencyOutcome(STATE_BODY_CONFLICT)
        if row.expires_at is not None and row.expires_at < now:
            row.body_hash = body_hash
            row.status = STATUS_PROCESSING
            row.result_ref = None
            row.created_time = now
            row.expires_at = self._expires_at(now, ttl_days)
            return IdempotencyOutcome(STATE_NEW)
        if row.status == STATUS_PROCESSING:
            return IdempotencyOutcome(STATE_PROCESSING)
        return IdempotencyOutcome(STATE_REPLAY, row.result_ref)

    async def get_result(self, *, scope: str, biz_id: str) -> dict[str, Any] | None:
        """读取已完成台账的首次结果；不存在或仍在处理中返回 None。"""
        row = self.rows.get((scope, biz_id))
        if row is None or row.status == STATUS_PROCESSING:
            return None
        return row.result_ref

    async def complete(
        self,
        *,
        scope: str,
        biz_id: str,
        body_hash: str,
        result: dict[str, Any] | None = None,
        tombstone: bool = False,
        ttl_days: int | None = None,
    ) -> None:
        """登记结果：条件匹配 scope/biz_id/body_hash 后更新状态、回执与过期时刻。"""
        self.complete_calls.append(
            {
                "scope": scope,
                "biz_id": biz_id,
                "body_hash": body_hash,
                "result": result,
                "tombstone": tombstone,
                "ttl_days": ttl_days,
            }
        )
        if self.complete_error is not None:
            raise self.complete_error
        row = self.rows.get((scope, biz_id))
        if row is None or row.body_hash != body_hash:
            return
        row.status = STATUS_TOMBSTONE if tombstone else STATUS_SUCCEEDED
        row.result_ref = result
        row.expires_at = None if tombstone else self._expires_at(self.clock(), ttl_days)

    async def release(self, *, scope: str, biz_id: str, body_hash: str) -> None:
        """释放未完成的预约（墓碑不受影响）。"""
        self.release_calls.append(
            {"scope": scope, "biz_id": biz_id, "body_hash": body_hash}
        )
        if self.release_error is not None:
            raise self.release_error
        row = self.rows.get((scope, biz_id))
        if row is None or row.body_hash != body_hash or row.status == STATUS_TOMBSTONE:
            return
        del self.rows[(scope, biz_id)]

    async def purge_expired(self, *, current_ms: int | None = None) -> int:
        """物理清理过期台账行（墓碑 expires_at=NULL 不清），返回清理条数。"""
        now = (
            datetime.fromtimestamp(current_ms / 1000, tz=UTC)
            if current_ms is not None
            else self.clock()
        )
        expired = [
            key
            for key, row in self.rows.items()
            if row.expires_at is not None and row.expires_at < now
        ]
        for key in expired:
            del self.rows[key]
        return len(expired)

    def seed_processing(self, *, scope: str, biz_id: str, body_hash: str) -> MemoryIdempotencyRow:
        """预置一条仍在处理中的预约行（用于覆盖并发处理中场景）。"""
        now = self.clock()
        row = MemoryIdempotencyRow(
            scope=scope,
            biz_id=biz_id,
            body_hash=body_hash,
            status=STATUS_PROCESSING,
            result_ref=None,
            created_time=now,
            expires_at=self._expires_at(now, None),
        )
        self.rows[(scope, biz_id)] = row
        return row


def install_idempotency_ledger(monkeypatch: pytest.MonkeyPatch) -> MemoryIdempotencyService:
    """把契约幂等基座的 ``_SERVICE`` 换成内存台账桩（不走数据库）。"""
    ledger = MemoryIdempotencyService()
    monkeypatch.setattr(idempotency_module, "_SERVICE", ledger)
    return ledger


class ManualClock:
    """可控毫秒时钟：同时驱动 CTI 回放窗口判定与内存台账的 ``expires_at`` 计算。"""

    def __init__(self, start_ms: int) -> None:
        self.current_ms = start_ms

    def now_ms(self) -> int:
        """当前 13 位毫秒时间戳（用于替换 CTI 幂等适配层的 ``now_ms``）。"""
        return self.current_ms

    def now_datetime(self) -> datetime:
        """当前 UTC 时间（用于内存台账时钟）。"""
        return datetime.fromtimestamp(self.current_ms / 1000, tz=UTC)

    def advance_ms(self, delta_ms: int) -> None:
        """向前推进指定毫秒数。"""
        self.current_ms += delta_ms


def install_cti_clock(
    monkeypatch: pytest.MonkeyPatch,
    ledger: MemoryIdempotencyService,
    *,
    start_ms: int | None = None,
) -> ManualClock:
    """把 CTI 幂等适配层的 ``now_ms`` 与内存台账时钟钉到同一个可控时钟。"""
    clock = ManualClock(now_ms() if start_ms is None else start_ms)
    monkeypatch.setattr(cti_idempotency_module, "now_ms", clock.now_ms)
    ledger.clock = clock.now_datetime
    return clock


class StubEmbedding:
    """确定性嵌入桩：目录批量向量化与查询单条向量化由同一实例提供。"""

    def __init__(
        self,
        *,
        text_vectors: Callable[[str], list[float]] | None = None,
        query_vectors: Callable[[str], list[float]] | None = None,
        query_error: Exception | None = None,
        query_delay: float = 0.0,
    ) -> None:
        self.text_vectors = text_vectors or (lambda _text: [1.0, 0.0])
        self.query_vectors = query_vectors or (lambda _text: [1.0, 0.0])
        self.query_error = query_error
        self.query_delay = query_delay
        self.embed_texts_calls: list[list[str]] = []
        self.embed_query_calls: list[str] = []

    async def embed_texts(self, texts: list[str], *, batch_size: int | None = None) -> list[list[float]]:
        """批量向量化并记录入参文本。"""
        self.embed_texts_calls.append(list(texts))
        return [self.text_vectors(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        """单条查询向量化：支持延迟与异常注入，覆盖超时与失败映射。"""
        self.embed_query_calls.append(text)
        if self.query_delay:
            await asyncio.sleep(self.query_delay)
        if self.query_error is not None:
            raise self.query_error
        return self.query_vectors(text)


def vectors(text: str) -> list[float]:
    """确定性嵌入口径：VPN 命中 001、密码命中 002、其余与 003 对齐。"""
    lower = text.lower()
    if "vpn" in lower:
        return [1.0, 0.0]
    if "密码" in text or "password" in lower:
        return [0.6, 0.8]
    return [0.0, 1.0]


def item(info_id: str = "001", **overrides: Any) -> dict[str, Any]:
    """构造一条合法目录条目（七字段齐全）。"""
    entry: dict[str, Any] = {
        "info_id": info_id,
        "app_name": "VPN客户端",
        "description": "VPN 连接失败",
        "cti": "Network/VPN",
        "category": "网络",
        "sub_category": "VPN",
        "configuration_item": "客户端配置",
    }
    entry.update(overrides)
    return entry


def catalog_items() -> list[dict[str, Any]]:
    """三条确定性目录：VPN（001）、密码（002）、打印机（003）。

    ``PROBLEM`` 的查询向量为 ``[1.0, 0.0]``，预期命中 ``001:100`` 与 ``002:60``，
    ``003`` 余弦为 0 低于阈值落选。
    """
    return [
        item(info_id="001"),
        item(
            info_id="002",
            app_name="账号密码",
            description="密码重置",
            cti="Account/Password",
            category="账号",
            sub_category="密码",
            configuration_item="重置配置",
        ),
        item(
            info_id="003",
            app_name="打印服务",
            description="打印机故障",
            cti="Hardware/Printer",
            category="硬件",
            sub_category="打印机",
            configuration_item="设备配置",
        ),
    ]


def expected_matches() -> list[dict[str, Any]]:
    """``PROBLEM`` 在标准三条目录上的契约结果。"""
    return [{"info_id": "001", "percent": 100}, {"info_id": "002", "percent": 60}]


def payload(**overrides: Any) -> dict[str, Any]:
    """一份合法请求体；用例只覆盖自己关心的字段。"""
    body: dict[str, Any] = {"request_id": REQUEST_ID, "problem": PROBLEM}
    body.update(overrides)
    return body


def encode_body(value: Any) -> bytes:
    """契约正文按原始字节发送：签名摘要吃这一份，中文不转义。"""
    return json.dumps(value, ensure_ascii=False).encode()


def install_gsi_transport(monkeypatch: pytest.MonkeyPatch, items: list[dict[str, Any]]) -> None:
    """配置接口 02 出站并挂载 MockTransport，返回给定目录。"""
    body = {"code": 200, "msg": "success", "data": {"total": len(items), "items": items}}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", GSI_BASE_URL)
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", "ai-service")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def install_embedding(monkeypatch: pytest.MonkeyPatch, stub: StubEmbedding) -> None:
    """目录刷新与在线匹配共用同一个确定性嵌入桩。"""
    monkeypatch.setattr(catalog_module, "get_embedding_client", lambda: stub)
    monkeypatch.setattr(service_module, "get_embedding_client", lambda: stub)


async def load_catalog(
    monkeypatch: pytest.MonkeyPatch,
    items: list[dict[str, Any]],
) -> tuple[CtiCatalogSnapshot, StubEmbedding]:
    """经接口 02 MockTransport 与确定性嵌入刷新出进程内可用快照。"""
    install_gsi_transport(monkeypatch, items)
    stub = StubEmbedding(text_vectors=vectors, query_vectors=vectors)
    install_embedding(monkeypatch, stub)
    snapshot = await catalog_module.refresh_catalog()
    assert snapshot is not None
    return snapshot, stub


def signed_headers(
    body: bytes,
    *,
    secret: str | None = None,
    client_id: str | None = None,
    timestamp_ms: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """为 ``POST /v1/tickets/cti/match`` 自签五头；默认每次生成新 nonce。"""
    return build_signed_headers(
        SECRET if secret is None else secret,
        client_id=CLIENT_ID if client_id is None else client_id,
        method="POST",
        path=ENDPOINT,
        body=body,
        timestamp_ms=timestamp_ms,
        nonce=nonce or f"cti-{uuid.uuid4().hex}",
    )


async def post(body: bytes, *, headers: dict[str, str] | None = None) -> httpx.Response:
    """带合法签名（或指定头）在进程内打 CTI 匹配端点。"""
    request_headers = signed_headers(body) if headers is None else headers
    return await call("POST", ENDPOINT, body=body, headers=request_headers)


def configure_cti_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """统一钉住契约 / 审计 / CTI 配置以隔离本机环境；nonce 台账由调用方决定是否替换。"""
    monkeypatch.setattr(settings, "CONTRACT_V1_ENABLE", True)
    monkeypatch.setattr(settings, "CONTRACT_TEST_ENABLE", False)
    monkeypatch.setattr(settings, "CONTRACT_V1_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "CONTRACT_V1_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "CONTRACT_CLOCK_SKEW_MS", 300_000)
    monkeypatch.setattr(settings, "CONTRACT_NONCE_TTL_SECONDS", 600)
    monkeypatch.setattr(settings, "API_LOG_ENABLE", True)
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "CTI_CATALOG_REFRESH_SECONDS", 300)
    monkeypatch.setattr(settings, "CTI_CATALOG_MAX_STALE_SECONDS", 1800)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "CTI_CATALOG_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(settings, "CTI_MATCH_SCORE_THRESHOLD", 60)
    monkeypatch.setattr(settings, "CTI_MATCH_MAX_RESULTS", 3)
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 2.5)
    monkeypatch.setattr(settings, "CTI_MATCH_IDEMPOTENCY_WINDOW_SECONDS", 300)
    monkeypatch.setattr(settings, "CTI_IDEMPOTENCY_RETENTION_DAYS", 90)


def capture_audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """把审计落库派发换成收集：只看组装出的记录，不写审计表。"""
    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(router_class, "_schedule_write", captured.append)
    return captured


def assert_contract_error(
    response: httpx.Response,
    *,
    status_code: int,
    code: str,
    message: str,
    retryable: bool,
    request_id: str | None,
) -> dict[str, Any]:
    """断言契约错误体整份形状（仅 ``error`` + 可识别的 ``request_id``）与 401 响应头。"""
    assert response.status_code == status_code
    if status_code == 401:
        assert response.headers.get("www-authenticate") == 'HMAC realm="ai-service"'
    else:
        assert response.headers.get("www-authenticate") is None
    expected: dict[str, Any] = {
        "error": {"code": code, "message": message, "retryable": retryable},
    }
    if request_id is not None:
        expected["request_id"] = request_id
    data = response.json()
    assert data == expected
    return data


def assert_catalog_unavailable(response: httpx.Response, *, request_id: str | None = REQUEST_ID) -> dict[str, Any]:
    """断言 503 ``CATALOG_UNAVAILABLE`` 映射（不出现 ``INTERNAL_ERROR`` / ``AUTHORIZATION_UNAVAILABLE``）。"""
    data = assert_contract_error(
        response,
        status_code=503,
        code=CATALOG_UNAVAILABLE,
        message=CATALOG_UNAVAILABLE_MESSAGE,
        retryable=True,
        request_id=request_id,
    )
    assert data["error"]["code"] not in {INTERNAL_ERROR, AUTHORIZATION_UNAVAILABLE}
    return data


def assert_security_check(
    record: dict[str, Any],
    *,
    headers_present: list[str],
    nonce_state: str,
    signature_result: str,
    failure_code: str | None,
    deviation_is_int: bool = True,
) -> dict[str, Any]:
    """断言 ``security_check`` 六键结构与签名摘要的有无口径。"""
    check = record["security_check"]
    assert set(check) == {
        "headers_present",
        "timestamp_deviation_ms",
        "nonce_state",
        "signature_result",
        "signature_digest",
        "failure_code",
    }
    assert check["headers_present"] == headers_present
    assert check["nonce_state"] == nonce_state
    assert check["signature_result"] == signature_result
    assert check["failure_code"] == failure_code
    if deviation_is_int:
        assert isinstance(check["timestamp_deviation_ms"], int)
    else:
        assert check["timestamp_deviation_ms"] is None
    if signature_result == "passed":
        assert isinstance(check["signature_digest"], str)
        assert len(check["signature_digest"]) == 12
    else:
        assert check["signature_digest"] is None
    return check


def assert_audit_omits(record: dict[str, Any], *secrets: str) -> None:
    """断言整条审计记录（JSON 序列化后）不含任何敏感原文片段。"""
    dumped = json.dumps(record, ensure_ascii=False)
    for secret in secrets:
        assert secret not in dumped


def redacted_payload_body(**extra: Any) -> dict[str, Any]:
    """``request_payload.body`` 的标准脱敏结果：``problem`` 落掩码，其余键保留。"""
    body: dict[str, Any] = {"request_id": REQUEST_ID, "problem": _REDACTED}
    body.update(extra)
    return body

"""CTI 目录进程内快照：T-18 校验、T-02 拼装、重试与生命周期回归测试。"""

import asyncio
import time
from collections.abc import Callable, Iterator
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from app.config.setting import Settings, settings
from app.core.clients import gsi_contract
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.cti.cti_match.matcher import build_entry_text
from app.modules.cti.cti_match.schema import CtiCatalogEntry
from app.startup import _cancel_cti_catalog_refresh, _cti_catalog_preload

BASE_URL = "https://gsi.example.com/gsi-api"
SECRET = "unit-test-cti-secret"


class _RecordingLogger:
    """收集日志文案的假 logger（断言不含目录原文）。"""

    def __init__(self) -> None:
        self.records: list[str] = []

    def info(self, message: str, *args: Any) -> None:
        self.records.append(message.format(*args))

    def warning(self, message: str, *args: Any) -> None:
        self.records.append(message.format(*args))


class _StubEmbedding:
    """确定性嵌入桩：记录入参文本，按配置返回向量、抛错或自定义形状。"""

    def __init__(
        self,
        *,
        vectors: Callable[[list[str]], list[list[float]]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.vectors = vectors
        self.error = error

    async def embed_texts(self, texts: list[str], *, batch_size: int | None = None) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.error is not None:
            raise self.error
        if self.vectors is not None:
            return self.vectors(list(texts))
        return [[float(len(text)), 1.0] for text in texts]


def _item(info_id: str = "001", **overrides: Any) -> dict[str, Any]:
    """构造一条合法目录条目（七字段齐全）。"""
    item: dict[str, Any] = {
        "info_id": info_id,
        "app_name": "VPN客户端",
        "description": "VPN 连接失败",
        "cti": "Network/VPN",
        "category": "网络",
        "sub_category": "VPN",
        "configuration_item": "客户端配置",
    }
    item.update(overrides)
    return item


def _payload(items: list[Any], *, total: Any = None, code: Any = 200) -> dict[str, Any]:
    """构造接口 02 响应体；``total`` 缺省取 ``len(items)``。"""
    return {
        "code": code,
        "msg": "success",
        "data": {"total": len(items) if total is None else total, "items": items},
    }


def _json_response(body: dict[str, Any], status_code: int = 200) -> httpx.Response:
    """把响应体包成 httpx 响应。"""
    return httpx.Response(status_code, json=body)


def _install_gsi_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    """配置 GSI 出站并挂载 MockTransport，返回请求记录列表。"""
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", BASE_URL)
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", "ai-service")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    return captured


def _install_embedding(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> _StubEmbedding:
    """把目录模块的嵌入客户端工厂替换为确定性桩。"""
    stub = _StubEmbedding(**kwargs)
    monkeypatch.setattr(catalog_module, "get_embedding_client", lambda: stub)
    return stub


@pytest.fixture(autouse=True)
def _isolate_catalog(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """每个用例前后清空目录快照，并固定默认节拍 / 重试配置。"""
    catalog_module.reset_cti_catalog_cache()
    monkeypatch.setattr(settings, "CTI_CATALOG_REFRESH_SECONDS", 300)
    monkeypatch.setattr(settings, "CTI_CATALOG_MAX_STALE_SECONDS", 1800)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "CTI_CATALOG_RETRY_BACKOFF_SECONDS", 0.0)
    yield
    catalog_module.reset_cti_catalog_cache()


def test_cti_settings_defaults_are_pinned() -> None:
    """新增 CTI_* 九键默认值固定，GSI_CONTRACT_TIMEOUT 描述补 CTI 目录拉取。"""
    fields = Settings.model_fields
    assert fields["CTI_CATALOG_REFRESH_SECONDS"].default == 300
    assert fields["CTI_CATALOG_MAX_STALE_SECONDS"].default == 1800
    assert fields["CTI_CATALOG_FETCH_ATTEMPTS"].default == 3
    assert fields["CTI_CATALOG_RETRY_BACKOFF_SECONDS"].default == 1.0
    assert fields["CTI_MATCH_SCORE_THRESHOLD"].default == 60
    assert fields["CTI_MATCH_MAX_RESULTS"].default == 3
    assert fields["CTI_MATCH_IDEMPOTENCY_WINDOW_SECONDS"].default == 300
    assert fields["CTI_IDEMPOTENCY_RETENTION_DAYS"].default == 90
    assert fields["CTI_MATCH_TIMEOUT_SECONDS"].default == 2.5
    assert "CTI 目录拉取" in (fields["GSI_CONTRACT_TIMEOUT"].description or "")


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {},
            "VPN 连接失败\nVPN客户端\nNetwork/VPN\n网络\nVPN\n客户端配置",
        ),
        (
            {"app_name": ""},
            "VPN 连接失败\nNetwork/VPN\n网络\nVPN\n客户端配置",
        ),
        (
            {
                "description": "",
                "app_name": "",
                "category": "分类",
                "sub_category": "子类",
                "configuration_item": "配置项",
            },
            "Network/VPN",
        ),
        ({"description": "  ", "app_name": "\t"}, "Network/VPN"),
        (
            {"cti": "Network/VPN/SSL", "category": "", "sub_category": " ", "configuration_item": ""},
            "VPN 连接失败\nVPN客户端\nNetwork/VPN/SSL",
        ),
    ],
)
def test_build_entry_text_follows_t02(overrides: dict[str, str], expected: str) -> None:
    """T-02：主字段优先、空串跳过、主字段均空仅用 cti、cti 按原值。"""
    fields: dict[str, str] = {
        "info_id": "001",
        "app_name": "VPN客户端",
        "description": "VPN 连接失败",
        "cti": "Network/VPN",
        "category": "网络",
        "sub_category": "VPN",
        "configuration_item": "客户端配置",
    }
    fields.update(overrides)
    assert build_entry_text(CtiCatalogEntry(**fields)) == expected


async def test_refresh_success_builds_immutable_snapshot_and_embeds_texts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功刷新：GET 接口 02、T-18 放行、T-02 拼装文本批量向量化并冻结快照。"""
    items = [
        _item(info_id="001", extra="ignored"),
        _item(
            info_id="1",
            description="",
            app_name="",
            category="",
            sub_category="",
            configuration_item="",
        ),
    ]
    captured = _install_gsi_transport(monkeypatch, lambda request: _json_response(_payload(items)))
    stub = _install_embedding(monkeypatch)
    logs = _RecordingLogger()
    monkeypatch.setattr(catalog_module, "logger", logs)

    snapshot = await catalog_module.refresh_catalog()

    assert snapshot is not None
    assert len(captured) == 1
    assert captured[0].method == "GET"
    assert str(captured[0].url) == f"{BASE_URL}/internal/ai/cti-catalog"
    assert [entry.info_id for entry in snapshot.entries] == ["001", "1"]
    first = snapshot.entries[0]
    assert first.embedding_text == "VPN 连接失败\nVPN客户端\nNetwork/VPN\n网络\nVPN\n客户端配置"
    assert not hasattr(first, "extra")
    assert snapshot.entries[1].embedding_text == "Network/VPN"
    assert stub.calls == [[first.embedding_text, snapshot.entries[1].embedding_text]]
    assert isinstance(snapshot.vectors, tuple)
    assert snapshot.vectors[0] == (float(len(first.embedding_text)), 1.0)
    assert snapshot.vectors[1] == (float(len("Network/VPN")), 1.0)
    assert snapshot.fetched_at.tzinfo == timezone.utc
    assert snapshot.revision == 1
    assert catalog_module._snapshot is snapshot
    assert catalog_module.usable_snapshot() is snapshot
    assert len(captured) == 1
    assert any("total=2" in record and "revision=1" in record for record in logs.records)
    assert all("VPN 连接失败" not in record for record in logs.records)

    with pytest.raises(FrozenInstanceError):
        snapshot.revision = 99  # type: ignore[misc]
    with pytest.raises(TypeError):
        snapshot.vectors[0][0] = 9.0  # type: ignore[index]


async def test_valid_empty_catalog_replaces_old_snapshot_and_skips_embedding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有效空目录覆盖旧副本并生成空快照，跳过嵌入且对调用方仍是可用快照。"""
    responses = [_payload([_item()]), _payload([])]
    index = {"value": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = responses[min(index["value"], len(responses) - 1)]
        index["value"] += 1
        return _json_response(body)

    _install_gsi_transport(monkeypatch, handler)
    stub = _install_embedding(monkeypatch)

    first = await catalog_module.refresh_catalog()
    assert first is not None and len(first.entries) == 1 and len(stub.calls) == 1

    second = await catalog_module.refresh_catalog()
    assert second is not None
    assert second.entries == ()
    assert second.vectors == ()
    assert second.revision == 2
    assert len(stub.calls) == 1
    assert catalog_module.usable_snapshot() is second


def _invalid_bodies() -> list[tuple[str, dict[str, Any]]]:
    """T-18 各必查项的失败响应样本。"""
    return [
        ("code_zero", {"code": 0, "msg": "ok", "data": {"total": 1, "items": [_item()]}}),
        ("code_str", {"code": "200", "msg": "ok", "data": {"total": 1, "items": [_item()]}}),
        ("data_not_object", {"code": 200, "data": []}),
        ("items_not_array", {"code": 200, "data": {"total": 1, "items": {}}}),
        ("total_bool", {"code": 200, "data": {"total": True, "items": [_item()]}}),
        ("total_str", {"code": 200, "data": {"total": "1", "items": [_item()]}}),
        ("total_mismatch", {"code": 200, "data": {"total": 2, "items": [_item()]}}),
        ("item_not_object", {"code": 200, "data": {"total": 1, "items": ["x"]}}),
        (
            "missing_field",
            {
                "code": 200,
                "data": {
                    "total": 1,
                    "items": [{key: value for key, value in _item().items() if key != "category"}],
                },
            },
        ),
        ("field_not_str", {"code": 200, "data": {"total": 1, "items": [_item(description=123)]}}),
        ("info_id_blank", {"code": 200, "data": {"total": 1, "items": [_item(info_id="   ")]}}),
        ("cti_blank", {"code": 200, "data": {"total": 1, "items": [_item(cti="\t")]}}),
        (
            "info_id_duplicate",
            {
                "code": 200,
                "data": {"total": 2, "items": [_item(info_id="01"), _item(info_id="01")]},
            },
        ),
    ]


@pytest.mark.parametrize(
    ("body",),
    [(body,) for _, body in _invalid_bodies()],
    ids=[name for name, _ in _invalid_bodies()],
)
async def test_t18_invalid_payload_keeps_old_snapshot(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    """T-18 任一必查项不满足：整批拒收、不向量化、保留旧副本与版本号。"""
    state = {"bad": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["bad"]:
            return _json_response(body)
        return _json_response(_payload([_item(info_id="OLD", description="旧目录")]))

    _install_gsi_transport(monkeypatch, handler)
    stub = _install_embedding(monkeypatch)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 1)

    old = await catalog_module.refresh_catalog()
    assert old is not None and old.revision == 1 and len(stub.calls) == 1

    state["bad"] = True
    failed = await catalog_module.refresh_catalog()

    assert failed is None
    assert len(stub.calls) == 1
    assert catalog_module._snapshot is old
    assert catalog_module.usable_snapshot() is old


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "not-object",
        {"code": True, "data": {"total": 0, "items": []}},
        {"code": "200", "data": {"total": 0, "items": []}},
    ],
)
def test_t18_parse_rejects_non_object_and_non_200(body: Any) -> None:
    """T-18 解析入口直接面向非对象体与非 200 外层码时同样拒收。"""
    with pytest.raises(catalog_module._RefreshAttemptError) as excinfo:
        catalog_module._parse_catalog_payload(body)
    assert excinfo.value.category == "t18_validation"


async def test_t18_validation_failure_counts_toward_retry_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-18 校验失败计入重试：默认 3 次尝试后放弃并保留旧副本。"""
    invalid = {"code": 200, "data": {"total": 1, "items": [_item(cti=" ")]}}
    captured = _install_gsi_transport(monkeypatch, lambda request: _json_response(invalid))
    stub = _install_embedding(monkeypatch)

    assert await catalog_module.refresh_catalog() is None
    assert len(captured) == 3
    assert stub.calls == []
    assert catalog_module._snapshot is None


async def test_refresh_retries_with_linear_backoff_until_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单轮最多 3 次尝试：前两次 503，第三次成功并记录退避。"""
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] < 3:
            return httpx.Response(503, json={"code": 503, "msg": "busy"})
        return _json_response(_payload([_item()]))

    captured = _install_gsi_transport(monkeypatch, handler)
    _install_embedding(monkeypatch)
    monkeypatch.setattr(settings, "CTI_CATALOG_RETRY_BACKOFF_SECONDS", 1.0)
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(catalog_module.asyncio, "sleep", fake_sleep)

    snapshot = await catalog_module.refresh_catalog()

    assert snapshot is not None and snapshot.revision == 1
    assert len(captured) == 3
    assert delays == [1.0, 2.0]


async def test_refresh_stops_after_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """持续可重试失败时尝试次数不超过 CTI_CATALOG_FETCH_ATTEMPTS。"""
    captured = _install_gsi_transport(
        monkeypatch,
        lambda request: httpx.Response(503, json={"code": 503, "msg": "busy"}),
    )
    _install_embedding(monkeypatch)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "CTI_CATALOG_RETRY_BACKOFF_SECONDS", 0.5)
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(catalog_module.asyncio, "sleep", fake_sleep)

    assert await catalog_module.refresh_catalog() is None
    assert len(captured) == 3
    assert delays == [0.5, 1.0]
    assert catalog_module._snapshot is None


async def test_non_retryable_gsi_error_aborts_after_one_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 401（业务码 401）不可重试：不等待退避、不再重复请求。"""
    captured = _install_gsi_transport(
        monkeypatch,
        lambda request: httpx.Response(401, json={"code": 401, "msg": "auth"}),
    )
    _install_embedding(monkeypatch)
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(catalog_module.asyncio, "sleep", fake_sleep)

    assert await catalog_module.refresh_catalog() is None
    assert len(captured) == 1
    assert delays == []


@pytest.mark.parametrize(
    ("embedding_error", "vectors_factory"),
    [
        (RuntimeError("embedding down"), None),
        (None, lambda texts: [[1.0, 0.0]]),
        (None, lambda texts: [[1.0, 0.0], [1.0]]),
        (None, lambda texts: [[], []]),
    ],
    ids=["embedding_error", "count_mismatch", "dim_mismatch", "empty_vector"],
)
async def test_embedding_failure_or_dimension_mismatch_keeps_old_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    embedding_error: Exception | None,
    vectors_factory: Callable[[list[str]], list[list[float]]] | None,
) -> None:
    """向量化失败 / 条数或维度不一致视为刷新失败，保留旧副本。"""
    state = {"bad": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["bad"]:
            return _json_response(_payload([_item(info_id="N1"), _item(info_id="N2")]))
        return _json_response(_payload([_item(info_id="OLD")]))

    _install_gsi_transport(monkeypatch, handler)
    stub = _install_embedding(monkeypatch)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 1)

    old = await catalog_module.refresh_catalog()
    assert old is not None

    state["bad"] = True
    stub.error = embedding_error
    stub.vectors = vectors_factory

    assert await catalog_module.refresh_catalog() is None
    assert catalog_module._snapshot is old
    assert catalog_module.usable_snapshot() is old


async def test_usable_snapshot_without_snapshot_returns_unavailable_and_schedules_single_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无快照时返回不可用并按单飞触发后台刷新，同刻重复调用不重复起任务。"""
    captured = _install_gsi_transport(
        monkeypatch, lambda request: _json_response(_payload([_item()]))
    )
    _install_embedding(monkeypatch)

    first = catalog_module.usable_snapshot()
    second = catalog_module.usable_snapshot()
    task = catalog_module._inflight

    assert first is None and second is None
    assert task is not None and not task.done()
    assert catalog_module.schedule_refresh() is task

    await task

    assert len(captured) == 1
    snapshot = catalog_module.usable_snapshot()
    assert snapshot is not None and snapshot.revision == 1
    assert len(captured) == 1


async def test_usable_snapshot_cadence_expired_returns_old_and_refreshes_in_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """节拍到期：立即返回旧快照（不阻塞），后台单飞刷新成功后原子替换。"""
    responses = [_payload([_item(info_id="V1")]), _payload([_item(info_id="V2")])]
    index = {"value": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = responses[min(index["value"], len(responses) - 1)]
        index["value"] += 1
        return _json_response(body)

    captured = _install_gsi_transport(monkeypatch, handler)
    _install_embedding(monkeypatch)

    old = await catalog_module.refresh_catalog()
    assert old is not None and old.revision == 1 and len(captured) == 1
    assert catalog_module.usable_snapshot() is old
    assert len(captured) == 1

    aged = replace(old, fetched_mono=time.monotonic() - 301)
    catalog_module._snapshot = aged

    returned = catalog_module.usable_snapshot()
    task = catalog_module._inflight

    assert returned is aged
    assert task is not None and not task.done()

    await task

    fresh = catalog_module.usable_snapshot()
    assert fresh is not None and fresh.revision == 2
    assert fresh.entries[0].info_id == "V2"
    assert len(captured) == 2


async def test_usable_snapshot_stale_over_30_minutes_returns_unavailable_and_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧副本墙钟超过 30 分钟（即使 monotonic 刷新时刻很新）按不可用返回并刷新恢复。"""
    responses = [_payload([_item(info_id="V1")]), _payload([_item(info_id="V2")])]
    index = {"value": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = responses[min(index["value"], len(responses) - 1)]
        index["value"] += 1
        return _json_response(body)

    captured = _install_gsi_transport(monkeypatch, handler)
    _install_embedding(monkeypatch)

    old = await catalog_module.refresh_catalog()
    assert old is not None
    stale = replace(old, fetched_at=datetime.now(timezone.utc) - timedelta(seconds=1801))
    catalog_module._snapshot = stale

    returned = catalog_module.usable_snapshot()
    task = catalog_module._inflight

    assert returned is None
    assert task is not None

    await task

    fresh = catalog_module.usable_snapshot()
    assert fresh is not None and fresh.revision == 2
    assert fresh.entries[0].info_id == "V2"
    assert len(captured) == 2


async def test_zero_refresh_interval_triggers_refresh_on_every_usable_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CTI_CATALOG_REFRESH_SECONDS<=0 时每次取快照都触发刷新（测试用语义）。"""
    captured = _install_gsi_transport(
        monkeypatch, lambda request: _json_response(_payload([_item()]))
    )
    _install_embedding(monkeypatch)
    monkeypatch.setattr(settings, "CTI_CATALOG_REFRESH_SECONDS", 0)

    first = await catalog_module.refresh_catalog()
    assert first is not None and first.revision == 1

    returned = catalog_module.usable_snapshot()
    task = catalog_module._inflight
    assert returned is first
    assert task is not None
    await task

    second = catalog_module.usable_snapshot()
    task2 = catalog_module._inflight
    assert second is not None and second.revision == 2
    assert task2 is not None
    await task2

    assert len(captured) == 3
    assert catalog_module._snapshot is not None and catalog_module._snapshot.revision == 3


async def test_reset_cti_catalog_cache_clears_snapshot_and_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重置入口清空快照、版本号与在途任务，重置后版本号从 1 重新计。"""
    _install_gsi_transport(monkeypatch, lambda request: _json_response(_payload([_item()])))
    _install_embedding(monkeypatch)

    first = await catalog_module.refresh_catalog()
    assert first is not None and first.revision == 1

    catalog_module.reset_cti_catalog_cache()

    assert catalog_module._snapshot is None
    assert catalog_module._revision == 0
    assert catalog_module._inflight is None
    again = await catalog_module.refresh_catalog()
    assert again is not None and again.revision == 1


async def test_logs_contain_summary_only_and_no_catalog_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功 / 校验失败日志只记总数、版本、耗时与错误分类，不出现目录文本。"""
    secret = "机密目录原文-不应入日志"
    logs = _RecordingLogger()
    monkeypatch.setattr(catalog_module, "logger", logs)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 1)
    state = {"bad": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["bad"]:
            return _json_response(_payload([_item(description={"secret": secret})]))
        return _json_response(_payload([_item(description=secret)]))

    _install_gsi_transport(monkeypatch, handler)
    _install_embedding(monkeypatch)

    snapshot = await catalog_module.refresh_catalog()
    assert snapshot is not None
    assert any("total=1" in record and "revision=1" in record for record in logs.records)

    state["bad"] = True
    assert await catalog_module.refresh_catalog() is None

    assert all(secret not in record for record in logs.records)
    assert any("t18_validation" in record for record in logs.records)


async def test_cti_preload_schedules_non_blocking_and_shutdown_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """启动预加载只投递后台任务不等待；关停取消并等待在途刷新。"""
    release = asyncio.Event()

    async def hanging_get_cti_catalog(
        *, client: httpx.AsyncClient | None = None
    ) -> gsi_contract.GsiContractResponse:
        await release.wait()
        return gsi_contract.GsiContractResponse(
            status_code=200, body=_payload([]), text="", business_code=200
        )

    monkeypatch.setattr(gsi_contract, "get_cti_catalog", hanging_get_cti_catalog)

    await _cti_catalog_preload()
    task = catalog_module._inflight
    assert task is not None and not task.done()

    await _cancel_cti_catalog_refresh()

    assert task.done()
    assert catalog_module._inflight is None


async def test_cti_preload_swallows_trigger_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """预加载触发阶段异常只告警、不阻断启动。"""

    def _boom(*, force: bool = False) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(catalog_module, "schedule_refresh", _boom)
    await _cti_catalog_preload()

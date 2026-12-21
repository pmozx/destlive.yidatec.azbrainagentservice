"""CTI 匹配纯函数打分与内部匹配服务回归测试。"""

import asyncio
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from app.config.setting import settings
from app.core.clients import gsi_contract
from app.modules.cti.cti_match import catalog as catalog_module
from app.modules.cti.cti_match import service as service_module
from app.modules.cti.cti_match.matcher import score_catalog
from app.modules.cti.cti_match.schema import (
    CtiCatalogEntry,
    CtiCatalogSnapshot,
    CtiMatchCandidate,
    CtiMatchResult,
)
from app.modules.cti.cti_match.service import (
    CTI_CATALOG_UNAVAILABLE,
    CTI_INVALID_REQUEST,
    CtiCatalogUnavailableError,
    CtiMatchValidationError,
    match_cti_problem,
)

BASE_URL = "https://gsi.example.com/gsi-api"
SECRET = "unit-test-cti-match-secret"


class _RecordingLogger:
    """收集日志文案的假 logger（断言不含问题描述与目录文本）。"""

    def __init__(self) -> None:
        self.records: list[str] = []

    def info(self, message: str, *args: Any) -> None:
        self.records.append(message.format(*args))

    def warning(self, message: str, *args: Any) -> None:
        self.records.append(message.format(*args))


class _StubEmbedding:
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

    async def embed_texts(
        self, texts: list[str], *, batch_size: int | None = None
    ) -> list[list[float]]:
        self.embed_texts_calls.append(list(texts))
        return [self.text_vectors(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.embed_query_calls.append(text)
        if self.query_delay:
            await asyncio.sleep(self.query_delay)
        if self.query_error is not None:
            raise self.query_error
        return self.query_vectors(text)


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


def _payload(items: list[Any]) -> dict[str, Any]:
    """构造接口 02 响应体。"""
    return {
        "code": 200,
        "msg": "success",
        "data": {"total": len(items), "items": items},
    }


def _install_gsi_transport(monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> None:
    """配置 GSI 出站并挂载 MockTransport。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    monkeypatch.setattr(settings, "GSI_CONTRACT_BASE_URL", BASE_URL)
    monkeypatch.setattr(settings, "GSI_CONTRACT_CLIENT_ID", "ai-service")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SHARED_SECRET", SECRET)
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_FROM", "")
    monkeypatch.setattr(settings, "GSI_CONTRACT_SIGN_PATH_REWRITE_TO", "")
    monkeypatch.setattr(
        gsi_contract,
        "build_http_client",
        lambda url: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _install_embedding(monkeypatch: pytest.MonkeyPatch, stub: _StubEmbedding) -> None:
    """目录刷新与在线匹配共用同一个确定性嵌入桩（模拟同一默认嵌入模型）。"""
    monkeypatch.setattr(catalog_module, "get_embedding_client", lambda: stub)
    monkeypatch.setattr(service_module, "get_embedding_client", lambda: stub)


async def _load_catalog(
    monkeypatch: pytest.MonkeyPatch,
    items: list[dict[str, Any]],
    *,
    text_vectors: Callable[[str], list[float]] | None = None,
    query_vectors: Callable[[str], list[float]] | None = None,
) -> tuple[CtiCatalogSnapshot, _StubEmbedding]:
    """经接口 02 MockTransport 与嵌入桩刷新出进程内可用快照。"""
    _install_gsi_transport(monkeypatch, _payload(items))
    stub = _StubEmbedding(text_vectors=text_vectors, query_vectors=query_vectors)
    _install_embedding(monkeypatch, stub)
    snapshot = await catalog_module.refresh_catalog()
    assert snapshot is not None
    return snapshot, stub


@pytest.fixture(autouse=True)
def _isolate_cti_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """每个用例前后清空目录快照，并固定 CTI 目录与匹配配置。"""
    catalog_module.reset_cti_catalog_cache()
    monkeypatch.setattr(settings, "CTI_CATALOG_REFRESH_SECONDS", 300)
    monkeypatch.setattr(settings, "CTI_CATALOG_MAX_STALE_SECONDS", 1800)
    monkeypatch.setattr(settings, "CTI_CATALOG_FETCH_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "CTI_CATALOG_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(settings, "CTI_MATCH_SCORE_THRESHOLD", 60)
    monkeypatch.setattr(settings, "CTI_MATCH_MAX_RESULTS", 3)
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 2.5)
    yield
    catalog_module.reset_cti_catalog_cache()


def _entry(info_id: str) -> CtiCatalogEntry:
    """构造打分用的最小目录条目。"""
    return CtiCatalogEntry(
        info_id=info_id,
        app_name="应用",
        description="描述",
        cti="Network/VPN",
        category="网络",
        sub_category="VPN",
        configuration_item="配置项",
        embedding_text="描述",
    )


def _snapshot(
    entries: list[CtiCatalogEntry], vectors: list[list[float]]
) -> CtiCatalogSnapshot:
    """构造测试用目录快照（向量维度与行数由调用方保证）。"""
    return CtiCatalogSnapshot(
        entries=tuple(entries),
        vectors=tuple(tuple(float(value) for value in vector) for vector in vectors),
        fetched_at=datetime.now(timezone.utc),
        fetched_mono=time.monotonic(),
        revision=1,
    )


def test_score_catalog_filters_at_threshold_inclusive_and_orders_by_percent() -> None:
    """余弦打分过滤含等于阈值、percent 降序，低于阈值与负余弦被排除。"""
    snapshot = _snapshot(
        [_entry("a"), _entry("b"), _entry("c"), _entry("d")],
        [[1.0, 0.0], [3.0, 4.0], [59.0, 80.0], [-1.0, 0.0]],
    )

    result = score_catalog(snapshot, [1.0, 0.0], 60, 3)

    assert result == (
        CtiMatchCandidate(info_id="a", percent=100),
        CtiMatchCandidate(info_id="b", percent=60),
    )
    assert all(isinstance(item.percent, int) for item in result)


def test_score_catalog_rounds_percent_boundaries() -> None:
    """percent 按 round(cos×100) 取整，0.596→60 入选、0.594→59 落选。"""
    snapshot = _snapshot(
        [_entry("below"), _entry("reach")],
        [
            [0.594, math.sqrt(1 - 0.594**2)],
            [0.596, math.sqrt(1 - 0.596**2)],
        ],
    )

    assert score_catalog(snapshot, [1.0, 0.0], 60, 3) == (
        CtiMatchCandidate(info_id="reach", percent=60),
    )
    assert score_catalog(snapshot, [1.0, 0.0], 59, 3) == (
        CtiMatchCandidate(info_id="reach", percent=60),
        CtiMatchCandidate(info_id="below", percent=59),
    )


def test_score_catalog_ties_sort_by_info_id_string_and_keep_leading_zeros() -> None:
    """同分按 info_id 字符串升序（保留前导零）并截断到最多条数。"""
    snapshot = _snapshot(
        [_entry("10"), _entry("2"), _entry("001"), _entry("003")],
        [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
    )

    default_limit = score_catalog(snapshot, [1.0, 0.0], 60, 3)

    assert [item.info_id for item in default_limit] == ["001", "003", "10"]
    assert all(item.percent == 100 for item in default_limit)
    assert [item.info_id for item in score_catalog(snapshot, [1.0, 0.0], 60, 2)] == [
        "001",
        "003",
    ]
    assert score_catalog(snapshot, [1.0, 0.0], 60, 0) == ()


def test_score_catalog_deduplicates_and_clamps_percent_bounds() -> None:
    """同一 info_id 只保留最高分兜底去重，percent 钳制在 0–100。"""
    snapshot = _snapshot(
        [_entry("001"), _entry("001"), _entry("002")],
        [[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]],
    )

    assert score_catalog(snapshot, [1.0, 0.0], 0, 5) == (
        CtiMatchCandidate(info_id="001", percent=100),
        CtiMatchCandidate(info_id="002", percent=0),
    )
    assert score_catalog(snapshot, [1.0, 0.0], 60, 5) == (
        CtiMatchCandidate(info_id="001", percent=100),
    )
    upper = _snapshot([_entry("same")], [[0.6, 0.8]])
    assert score_catalog(upper, [0.6, 0.8], 100, 3) == (
        CtiMatchCandidate(info_id="same", percent=100),
    )


def test_score_catalog_zero_vector_and_no_hit_return_empty() -> None:
    """零向量按余弦 0 处理，无命中或空快照返回空元组。"""
    snapshot = _snapshot([_entry("a")], [[1.0, 0.0]])
    zero_entry = _snapshot([_entry("a")], [[0.0, 0.0]])

    assert score_catalog(snapshot, [0.0, 0.0], 60, 3) == ()
    assert score_catalog(snapshot, [1.0, 0.0], 60, 3) == (
        CtiMatchCandidate(info_id="a", percent=100),
    )
    assert score_catalog(zero_entry, [1.0, 0.0], 60, 3) == ()
    assert score_catalog(snapshot, [0.0, 0.0], 0, 3) == (
        CtiMatchCandidate(info_id="a", percent=0),
    )
    assert score_catalog(_snapshot([], []), [1.0, 0.0], 60, 3) == ()


def test_score_catalog_is_deterministic() -> None:
    """同一快照与同一查询向量多次打分结果完全一致。"""
    snapshot = _snapshot(
        [_entry("002"), _entry("001"), _entry("003")],
        [[3.0, 4.0], [3.0, 4.0], [1.0, 0.0]],
    )

    first = score_catalog(snapshot, [1.0, 0.0], 60, 3)
    second = score_catalog(snapshot, (1.0, 0.0), 60, 3)

    assert first == second == (
        CtiMatchCandidate(info_id="003", percent=100),
        CtiMatchCandidate(info_id="001", percent=60),
        CtiMatchCandidate(info_id="002", percent=60),
    )


def test_score_catalog_rejects_invalid_vectors() -> None:
    """维度不一致、空查询向量、非有限值一律抛 ValueError 供服务层降级。"""
    snapshot = _snapshot([_entry("a")], [[1.0, 0.0]])

    for bad_query in ([1.0, 0.0, 0.0], [], [float("nan"), 0.0], [float("inf"), 0.0]):
        with pytest.raises(ValueError):
            score_catalog(snapshot, bad_query, 60, 3)

    nan_entry = _snapshot([_entry("a")], [[float("nan"), 0.0]])
    with pytest.raises(ValueError):
        score_catalog(nan_entry, [1.0, 0.0], 60, 3)


async def test_match_service_scores_against_t02_entry_text_with_shared_embedding_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """目录拼装文本进入向量化并按同一嵌入模型打分，请求编号原样回显。"""

    def vectors(text: str) -> list[float]:
        lower = text.lower()
        if "vpn" in lower:
            return [1.0, 0.0]
        if "密码" in text or "password" in lower:
            return [0.0, 1.0]
        return [0.0, 0.0]

    items = [
        _item(info_id="001", description="VPN 连接失败", app_name="VPN客户端"),
        _item(
            info_id="002",
            description="密码重置",
            app_name="账号密码",
            cti="Account/Password",
            category="账号",
            sub_category="密码",
            configuration_item="重置配置",
        ),
    ]
    _, stub = await _load_catalog(
        monkeypatch, items, text_vectors=vectors, query_vectors=vectors
    )

    result = await match_cti_problem(
        request_id="req-1", problem="  VPN 连接失败  "
    )

    expected_texts = [
        "VPN 连接失败\nVPN客户端\nNetwork/VPN\n网络\nVPN\n客户端配置",
        "密码重置\n账号密码\nAccount/Password\n账号\n密码\n重置配置",
    ]
    assert stub.embed_texts_calls == [expected_texts]
    assert stub.embed_query_calls == ["VPN 连接失败"]
    assert result == CtiMatchResult(
        request_id="req-1",
        matches=(CtiMatchCandidate(info_id="001", percent=100),),
    )


async def test_match_service_handles_chinese_english_and_mixed_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中文、英文与中英混合问法均按确定性嵌入结果命中对应目录条目。"""

    def vectors(text: str) -> list[float]:
        lower = text.lower()
        if "vpn" in lower:
            return [1.0, 0.0]
        if "密码" in text or "password" in lower:
            return [0.0, 1.0]
        return [0.0, 0.0]

    items = [
        _item(info_id="001", description="VPN 连接失败", app_name="VPN客户端"),
        _item(
            info_id="002",
            description="密码重置",
            app_name="账号密码",
            cti="Account/Password",
            category="账号",
            sub_category="密码",
            configuration_item="重置配置",
        ),
    ]
    await _load_catalog(monkeypatch, items, text_vectors=vectors, query_vectors=vectors)

    chinese = await match_cti_problem(request_id="cn", problem="VPN 连不上")
    english = await match_cti_problem(
        request_id="en", problem="cannot connect to vpn"
    )
    mixed = await match_cti_problem(
        request_id="mixed", problem="重置 password 失败"
    )

    assert chinese.matches == (CtiMatchCandidate(info_id="001", percent=100),)
    assert english.matches == (CtiMatchCandidate(info_id="001", percent=100),)
    assert mixed.matches == (CtiMatchCandidate(info_id="002", percent=100),)


async def test_match_service_boundary_scores_include_60_and_exclude_59(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务层按配置阈值 60 含等于过滤：60 入选、59 落选。"""

    def text_vectors(text: str) -> list[float]:
        if "边界六十" in text:
            return [3.0, 4.0]
        return [59.0, 80.0]

    items = [
        _item(info_id="001", description="边界六十", app_name="应用"),
        _item(info_id="002", description="边界五十九", app_name="应用"),
    ]
    await _load_catalog(
        monkeypatch,
        items,
        text_vectors=text_vectors,
        query_vectors=lambda _text: [1.0, 0.0],
    )

    result = await match_cti_problem(request_id="boundary", problem="边界分数")

    assert result.matches == (CtiMatchCandidate(info_id="001", percent=60),)


async def test_match_service_honors_threshold_and_max_results_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阈值与最多返回条数来自配置，修改配置后立即生效。"""
    items = [
        _item(info_id="003", description="同分一"),
        _item(info_id="001", description="同分二"),
        _item(info_id="002", description="同分三"),
    ]
    await _load_catalog(monkeypatch, items)

    monkeypatch.setattr(settings, "CTI_MATCH_MAX_RESULTS", 2)
    limited = await match_cti_problem(request_id="limit", problem="VPN")
    assert [item.info_id for item in limited.matches] == ["001", "002"]

    monkeypatch.setattr(settings, "CTI_MATCH_SCORE_THRESHOLD", 101)
    filtered = await match_cti_problem(request_id="threshold", problem="VPN")
    assert filtered.matches == ()


async def test_match_service_limits_results_with_tie_order_and_leading_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务层默认最多 3 条，同分按 info_id 字符串升序且保留前导零。"""
    items = [_item(info_id=info_id, description="VPN") for info_id in ("10", "2", "001", "003")]
    await _load_catalog(monkeypatch, items)

    result = await match_cti_problem(request_id="order", problem="VPN")

    assert result.matches == (
        CtiMatchCandidate(info_id="001", percent=100),
        CtiMatchCandidate(info_id="003", percent=100),
        CtiMatchCandidate(info_id="10", percent=100),
    )


async def test_match_service_validates_problem_without_truncating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """problem 去首尾空白后须 1–2000 码点：空白 / 超长报校验错误，2000 边界不截断。"""
    _, stub = await _load_catalog(monkeypatch, [_item()])

    invalid_problems = ["   \t\n ", "问" * 2001, "  " + "问" * 2001 + "  "]
    for index, problem in enumerate(invalid_problems):
        with pytest.raises(CtiMatchValidationError) as excinfo:
            await match_cti_problem(request_id=f"bad-{index}", problem=problem)
        assert excinfo.value.code == CTI_INVALID_REQUEST
        assert excinfo.value.message == "请检查请求编号和问题描述"

    assert stub.embed_query_calls == []

    boundary = "  " + "问" * 2000 + "  "
    accepted = await match_cti_problem(request_id="ok-boundary", problem=boundary)
    assert accepted.matches == (CtiMatchCandidate(info_id="001", percent=100),)
    assert stub.embed_query_calls == ["问" * 2000]


async def test_match_service_without_snapshot_returns_unavailable_and_schedules_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无有效快照返回目录不可用，且触发后台强刷、不调用嵌入。"""
    scheduled: list[bool] = []

    def fake_schedule(*, force: bool = False) -> None:
        scheduled.append(force)

    monkeypatch.setattr(catalog_module, "schedule_refresh", fake_schedule)

    def fail_if_called() -> Any:
        raise AssertionError("无有效快照时不应调用嵌入")

    monkeypatch.setattr(service_module, "get_embedding_client", fail_if_called)

    with pytest.raises(CtiCatalogUnavailableError) as excinfo:
        await match_cti_problem(request_id="req-none", problem="VPN 连接失败")

    assert excinfo.value.code == CTI_CATALOG_UNAVAILABLE
    assert excinfo.value.message == "开单目录暂不可用"
    assert scheduled == [True]


async def test_match_service_rejects_stale_snapshot_over_30_minutes_without_embedding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧副本墙钟超过 30 分钟按不可用处理，不调用嵌入并触发后台刷新。"""
    snapshot, stub = await _load_catalog(monkeypatch, [_item()])
    stale = replace(
        snapshot,
        fetched_at=datetime.now(timezone.utc) - timedelta(seconds=1801),
        fetched_mono=time.monotonic(),
    )
    catalog_module._snapshot = stale
    stub.embed_query_calls.clear()
    scheduled: list[bool] = []
    monkeypatch.setattr(
        catalog_module,
        "schedule_refresh",
        lambda *, force=False: scheduled.append(force),
    )

    with pytest.raises(CtiCatalogUnavailableError):
        await match_cti_problem(request_id="req-stale", problem="VPN 连接失败")

    assert stub.embed_query_calls == []
    assert scheduled == [True]


async def test_match_service_valid_empty_catalog_returns_empty_without_embedding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有效空目录直接返回空结果且不调用嵌入。"""
    _, stub = await _load_catalog(monkeypatch, [])
    assert stub.embed_texts_calls == []

    def fail_if_called() -> Any:
        raise AssertionError("有效空目录不应调用嵌入")

    monkeypatch.setattr(service_module, "get_embedding_client", fail_if_called)

    result = await match_cti_problem(request_id="req-empty", problem="VPN 连接失败")

    assert result == CtiMatchResult(request_id="req-empty", matches=())
    assert stub.embed_query_calls == []


async def test_match_service_maps_embedding_error_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询向量化异常统一映射为目录不可用领域错误。"""
    _, stub = await _load_catalog(monkeypatch, [_item()])
    stub.query_error = RuntimeError("机密问题原文-嵌入异常")

    with pytest.raises(CtiCatalogUnavailableError) as excinfo:
        await match_cti_problem(request_id="req-embed-error", problem="VPN 连接失败")

    assert excinfo.value.code == CTI_CATALOG_UNAVAILABLE
    assert "机密问题原文" not in str(excinfo.value)


async def test_match_service_maps_dimension_mismatch_and_scoring_exception_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询向量维度与目录不一致、打分异常均映射为目录不可用。"""
    _, stub = await _load_catalog(monkeypatch, [_item()])
    stub.query_vectors = lambda _text: [1.0, 0.0, 0.0]

    with pytest.raises(CtiCatalogUnavailableError):
        await match_cti_problem(request_id="req-dim", problem="VPN 连接失败")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("打分异常")

    monkeypatch.setattr(service_module, "score_catalog", boom)
    with pytest.raises(CtiCatalogUnavailableError):
        await match_cti_problem(request_id="req-score", problem="VPN 连接失败")


async def test_match_service_maps_timeout_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询向量化超过整体超时预算映射为目录不可用。"""
    _, stub = await _load_catalog(monkeypatch, [_item()])
    stub.query_delay = 5.0
    monkeypatch.setattr(settings, "CTI_MATCH_TIMEOUT_SECONDS", 0.05)
    started = time.monotonic()

    with pytest.raises(CtiCatalogUnavailableError):
        await match_cti_problem(request_id="req-timeout", problem="VPN 连接失败")

    assert time.monotonic() - started < 2.0
    assert stub.embed_query_calls == ["VPN 连接失败"]


async def test_match_service_logs_only_allowed_fields_and_never_problem_or_catalog_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功与失败日志只含请求标识、耗时、计数与错误码，不落问题与目录原文。"""
    logs = _RecordingLogger()
    monkeypatch.setattr(service_module, "logger", logs)
    catalog_secret = "机密目录原文-不应入日志"
    problem_secret = "机密问题原文-不应入日志"
    items = [_item(info_id="001", description=catalog_secret)]
    _, stub = await _load_catalog(monkeypatch, items)

    result = await match_cti_problem(request_id="req-ok", problem=problem_secret)
    assert result.matches == (CtiMatchCandidate(info_id="001", percent=100),)
    assert any(
        "request_id=req-ok" in record
        and "elapsed_ms=" in record
        and "matches=1" in record
        for record in logs.records
    )

    stub.query_error = RuntimeError(f"异常信息-{problem_secret}")
    with pytest.raises(CtiCatalogUnavailableError):
        await match_cti_problem(request_id="req-fail", problem=problem_secret)
    assert any(
        "request_id=req-fail" in record
        and "elapsed_ms=" in record
        and "matches=0" in record
        and f"error_code={CTI_CATALOG_UNAVAILABLE}" in record
        for record in logs.records
    )

    long_secret = "机密超长问题" * 400
    with pytest.raises(CtiMatchValidationError):
        await match_cti_problem(request_id="req-bad", problem=long_secret)
    assert any(
        "request_id=req-bad" in record
        and f"error_code={CTI_INVALID_REQUEST}" in record
        for record in logs.records
    )

    assert all(problem_secret not in record for record in logs.records)
    assert all(catalog_secret not in record for record in logs.records)
    assert all("机密超长问题" not in record for record in logs.records)
    assert all("异常信息" not in record for record in logs.records)

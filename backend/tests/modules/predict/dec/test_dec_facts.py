"""预测 03/04 出站编排单测：重试矩阵、超时、总预算、错误优先级、业务码分流与版本校验。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import pytest

from app.config.setting import settings
from app.core.clients import gsi_contract
from app.core.clients.gsi_contract import GsiContractError, GsiContractResponse
from app.modules.predict.dec import config_cache
from app.modules.predict.dec import facts as facts_module
from app.modules.predict.dec.schema import (
    DecConfigNotFoundError,
    DecFactsExpiredError,
    DecServiceUnavailableError,
    DecVersionMismatchError,
)
from tests.modules.predict.dec_support import (
    CONFIG_VERSION,
    FACTS_REF_OPEN_FIRST,
    OTHER_CONFIG_VERSION,
    config_envelope,
    facts,
    facts_data,
    facts_envelope,
    snapshot,
)


@pytest.fixture
def sleep_calls(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """替换退避等待为记录器：跳过真实等待并断言退避序列。"""
    calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        calls.append(seconds)

    monkeypatch.setattr(facts_module, "_sleep", fake_sleep)
    return calls


@pytest.fixture(autouse=True)
def _facts_environment(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> Iterator[None]:
    """每个用例独占空配置缓存，并把超时 / 重试 / 退避 / 总预算钉在评审默认值。"""
    config_cache.reset_dec_config_cache()
    monkeypatch.setattr(settings, "DEC_HTTP_TIMEOUT_SECONDS", 5.0)
    monkeypatch.setattr(settings, "DEC_HTTP_MAX_RETRIES", 2)
    monkeypatch.setattr(settings, "DEC_HTTP_RETRY_BACKOFF_SECONDS", 0.2)
    monkeypatch.setattr(settings, "DEC_TOTAL_BUDGET_SECONDS", 10.0)
    yield
    config_cache.reset_dec_config_cache()


def _response(body: dict[str, Any]) -> GsiContractResponse:
    """构造一次成功的出站响应投影。"""
    return GsiContractResponse(status_code=200, body=body, text="{}", business_code=200)


def _install_fetch_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    config_loader,
    facts_loader,
) -> None:
    """替换 ``_fetch_config`` / ``_fetch_facts``，隔离真实出站。"""
    monkeypatch.setattr(facts_module, "_fetch_config", config_loader)
    monkeypatch.setattr(facts_module, "_fetch_facts", facts_loader)


@pytest.mark.parametrize(
    ("code", "retryable", "expected"),
    [
        ("GSI_TIMEOUT", False, True),
        ("GSI_NETWORK_ERROR", False, True),
        ("GSI_RESPONSE_INVALID", True, False),
        ("GSI_CONTRACT_NOT_CONFIGURED", True, False),
        ("GSI_REQUEST_INVALID", True, False),
        ("GSI_HTTP_500", True, True),
        ("GSI_HTTP_429", True, True),
        ("GSI_BUSINESS_500", True, True),
        ("GSI_BUSINESS_429", True, True),
        ("GSI_HTTP_400", True, False),
        ("GSI_BUSINESS_404", True, False),
        ("GSI_HTTP_503", False, True),
    ],
)
def test_is_retryable_matrix(code: str, retryable: bool, expected: bool) -> None:
    """仅网络 / 超时与 HTTP、业务码 5xx / 429 可重试；4xx、响应非法与配置错误不重试。"""
    error = GsiContractError(code, "出站失败", retryable=retryable)
    assert facts_module._is_retryable(error) is expected


async def test_run_attempts_retries_transient_failure_with_backoff(sleep_calls: list[float]) -> None:
    """前两次网络错误，第三次成功：共调用 3 次，退避按 0.2 → 0.4，每次超时取配置值。"""
    timeouts: list[float] = []

    async def call_once(timeout: float) -> GsiContractResponse:
        timeouts.append(timeout)
        if len(timeouts) < 3:
            raise GsiContractError("GSI_NETWORK_ERROR", "网络错误", retryable=True)
        return _response(config_envelope())

    response = await facts_module._run_attempts(call_once)

    assert response.status_code == 200
    assert timeouts == [5.0, 5.0, 5.0]
    assert sleep_calls == [0.2, 0.4]


async def test_run_attempts_raises_last_error_when_retries_exhausted(sleep_calls: list[float]) -> None:
    """重试次数耗尽后抛出最后一次失败，不再继续尝试。"""
    timeouts: list[float] = []

    async def call_once(timeout: float) -> GsiContractResponse:
        timeouts.append(timeout)
        raise GsiContractError("GSI_NETWORK_ERROR", "网络错误", retryable=True)

    with pytest.raises(GsiContractError) as exc_info:
        await facts_module._run_attempts(call_once)

    assert exc_info.value.code == "GSI_NETWORK_ERROR"
    assert timeouts == [5.0, 5.0, 5.0]
    assert sleep_calls == [0.2, 0.4]


async def test_run_attempts_does_not_retry_non_retryable_failure(sleep_calls: list[float]) -> None:
    """不可重试失败（即便基座标记 retryable）只尝试一次且不退避。"""
    timeouts: list[float] = []

    async def call_once(timeout: float) -> GsiContractResponse:
        timeouts.append(timeout)
        raise GsiContractError("GSI_BUSINESS_400", "业务失败", retryable=True, business_code=400)

    with pytest.raises(GsiContractError) as exc_info:
        await facts_module._run_attempts(call_once)

    assert exc_info.value.code == "GSI_BUSINESS_400"
    assert timeouts == [5.0]
    assert sleep_calls == []


async def test_run_attempts_wraps_single_attempt_timeout(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> None:
    """单次调用超时归为可重试 ``GSI_TIMEOUT``，在总重试次数内继续尝试。"""
    monkeypatch.setattr(settings, "DEC_HTTP_TIMEOUT_SECONDS", 0.05)
    timeouts: list[float] = []

    async def call_once(timeout: float) -> GsiContractResponse:
        timeouts.append(timeout)
        await asyncio.sleep(0.2)
        return _response(config_envelope())

    with pytest.raises(GsiContractError) as exc_info:
        await facts_module._run_attempts(call_once)

    assert exc_info.value.code == "GSI_TIMEOUT"
    assert exc_info.value.retryable is True
    assert timeouts == [0.05, 0.05, 0.05]
    assert sleep_calls == [0.2, 0.4]


@pytest.mark.parametrize(
    ("error", "expected_exc"),
    [
        (
            GsiContractError("GSI_BUSINESS_404", "配置不存在", business_code=404, status_code=200),
            DecConfigNotFoundError,
        ),
        (
            GsiContractError("GSI_BUSINESS_410", "配置已过期", business_code=410, status_code=200),
            DecServiceUnavailableError,
        ),
        (
            GsiContractError("GSI_BUSINESS_400", "业务失败", retryable=False, business_code=400, status_code=200),
            DecServiceUnavailableError,
        ),
        (
            GsiContractError("GSI_HTTP_400", "HTTP 400", retryable=False, status_code=400),
            DecServiceUnavailableError,
        ),
    ],
)
async def test_fetch_config_maps_outbound_errors(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
    error: GsiContractError,
    expected_exc: type[Exception],
) -> None:
    """03 只认业务码 404 → 配置不存在；其余 4xx 一律 503 且不重试。"""
    calls: list[str] = []

    async def fake_get_config(version: str, *, timeout: float | None = None) -> GsiContractResponse:
        calls.append(version)
        raise error

    monkeypatch.setattr(gsi_contract, "get_dec_config", fake_get_config)

    with pytest.raises(expected_exc):
        await facts_module._fetch_config(CONFIG_VERSION)

    assert calls == [CONFIG_VERSION]
    assert sleep_calls == []


async def test_fetch_config_retries_5xx_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> None:
    """03 出站 5xx 在重试次数内退避重试，成功后返回解析后的配置快照。"""
    calls: list[tuple[str, float | None]] = []

    async def fake_get_config(version: str, *, timeout: float | None = None) -> GsiContractResponse:
        calls.append((version, timeout))
        if len(calls) < 3:
            raise GsiContractError("GSI_HTTP_500", "上游 500", retryable=True, status_code=500)
        return _response(config_envelope())

    monkeypatch.setattr(gsi_contract, "get_dec_config", fake_get_config)

    result = await facts_module._fetch_config(CONFIG_VERSION)

    assert result == snapshot()
    assert [version for version, _ in calls] == [CONFIG_VERSION] * 3
    assert [timeout for _, timeout in calls] == [5.0, 5.0, 5.0]
    assert sleep_calls == [0.2, 0.4]


async def test_fetch_config_missing_data_and_invalid_structure_raise_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> None:
    """03 响应缺 data 对象或结构非法：按 503 处理、不重试。"""
    responses = [
        GsiContractResponse(status_code=200, body={"code": 200, "msg": "success"}, text="{}", business_code=200),
        _response(config_envelope({"timezone": "Asia/Shanghai", "journeys": "bad"})),
    ]
    calls = 0

    async def fake_get_config(version: str, *, timeout: float | None = None) -> GsiContractResponse:
        nonlocal calls
        calls += 1
        return responses[calls - 1]

    monkeypatch.setattr(gsi_contract, "get_dec_config", fake_get_config)

    with pytest.raises(DecServiceUnavailableError):
        await facts_module._fetch_config(CONFIG_VERSION)
    with pytest.raises(DecServiceUnavailableError):
        await facts_module._fetch_config(CONFIG_VERSION)

    assert calls == 2
    assert sleep_calls == []


@pytest.mark.parametrize(
    ("error", "expected_exc"),
    [
        (
            GsiContractError("GSI_BUSINESS_410", "事实已过期", business_code=410, status_code=200),
            DecFactsExpiredError,
        ),
        (
            GsiContractError("GSI_BUSINESS_404", "事实不存在", business_code=404, status_code=200),
            DecServiceUnavailableError,
        ),
        (
            GsiContractError("GSI_BUSINESS_400", "业务失败", retryable=False, business_code=400, status_code=200),
            DecServiceUnavailableError,
        ),
    ],
)
async def test_fetch_facts_maps_outbound_errors(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
    error: GsiContractError,
    expected_exc: type[Exception],
) -> None:
    """04 只认业务码 410 → 事实过期；业务码 404 / 400 等其他失败一律 503 且不重试。"""
    calls: list[str] = []

    async def fake_get_facts(facts_ref: str, *, timeout: float | None = None) -> GsiContractResponse:
        calls.append(facts_ref)
        raise error

    monkeypatch.setattr(gsi_contract, "get_dec_facts", fake_get_facts)

    with pytest.raises(expected_exc):
        await facts_module._fetch_facts(FACTS_REF_OPEN_FIRST)

    assert calls == [FACTS_REF_OPEN_FIRST]
    assert sleep_calls == []


async def test_fetch_facts_retries_timeout_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> None:
    """04 出站超时在重试次数内退避重试，成功后返回解析后的事实快照。"""
    calls: list[str] = []

    async def fake_get_facts(facts_ref: str, *, timeout: float | None = None) -> GsiContractResponse:
        calls.append(facts_ref)
        if len(calls) < 3:
            raise GsiContractError("GSI_TIMEOUT", "出站超时", retryable=True)
        return _response(facts_envelope())

    monkeypatch.setattr(gsi_contract, "get_dec_facts", fake_get_facts)

    result = await facts_module._fetch_facts(FACTS_REF_OPEN_FIRST)

    assert result == facts()
    assert calls == [FACTS_REF_OPEN_FIRST] * 3
    assert sleep_calls == [0.2, 0.4]


async def test_fetch_facts_missing_data_and_invalid_structure_raise_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    sleep_calls: list[float],
) -> None:
    """04 响应缺 data 对象或结构非法：按 503 处理、不重试。"""
    responses = [
        GsiContractResponse(status_code=200, body={"code": 200, "msg": "success"}, text="{}", business_code=200),
        _response(facts_envelope({"config_version": CONFIG_VERSION})),
    ]
    calls = 0

    async def fake_get_facts(facts_ref: str, *, timeout: float | None = None) -> GsiContractResponse:
        nonlocal calls
        calls += 1
        return responses[calls - 1]

    monkeypatch.setattr(gsi_contract, "get_dec_facts", fake_get_facts)

    with pytest.raises(DecServiceUnavailableError):
        await facts_module._fetch_facts(FACTS_REF_OPEN_FIRST)
    with pytest.raises(DecServiceUnavailableError):
        await facts_module._fetch_facts(FACTS_REF_OPEN_FIRST)

    assert calls == 2
    assert sleep_calls == []


async def test_load_decision_inputs_returns_loaded_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """两路回查都成功时原样返回快照对象。"""
    snap = snapshot()
    fact = facts()
    seen: list[tuple[str, str]] = []

    async def fake_config(config_version: str):
        seen.append(("config", config_version))
        return snap

    async def fake_facts(facts_ref: str):
        seen.append(("facts", facts_ref))
        return fact

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=fake_facts)

    loaded_snap, loaded_fact = await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)

    assert loaded_snap is snap
    assert loaded_fact is fact
    assert set(seen) == {("config", CONFIG_VERSION), ("facts", FACTS_REF_OPEN_FIRST)}


async def test_priority_config_not_found_wins_and_cancels_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """03 业务 404 立即胜出并取消仍在途的 04 回查，不等满事实慢响应。"""
    cancelled = asyncio.Event()

    async def fake_config(config_version: str):
        raise DecConfigNotFoundError()

    async def slow_facts(facts_ref: str):
        try:
            await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise DecFactsExpiredError()

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=slow_facts)

    started = time.perf_counter()
    with pytest.raises(DecConfigNotFoundError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert cancelled.is_set()


async def test_priority_config_not_found_beats_faster_facts_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    """04 先返回 410 但 03 随后返回 404 时，仍以 404 配置不存在为最终错误。"""

    async def slow_config(config_version: str):
        await asyncio.sleep(0.05)
        raise DecConfigNotFoundError()

    async def fake_facts(facts_ref: str):
        raise DecFactsExpiredError()

    _install_fetch_stubs(monkeypatch, config_loader=slow_config, facts_loader=fake_facts)

    with pytest.raises(DecConfigNotFoundError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)


async def test_priority_facts_expired_beats_config_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """03 返回 503、04 返回 410 时，410 事实过期优先于 503。"""

    async def fake_config(config_version: str):
        raise DecServiceUnavailableError()

    async def slow_facts(facts_ref: str):
        await asyncio.sleep(0.05)
        raise DecFactsExpiredError()

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=slow_facts)

    with pytest.raises(DecFactsExpiredError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)


async def test_priority_facts_expired_beats_invalid_config_structure(monkeypatch: pytest.MonkeyPatch) -> None:
    """03 结构非法（内部按 503 归类）不掩盖 04 的 410 事实过期。"""

    async def fake_get_config(version: str, *, timeout: float | None = None) -> GsiContractResponse:
        return _response({"code": 200, "msg": "success"})

    monkeypatch.setattr(gsi_contract, "get_dec_config", fake_get_config)

    async def slow_facts(facts_ref: str):
        await asyncio.sleep(0.05)
        raise DecFactsExpiredError()

    monkeypatch.setattr(facts_module, "_fetch_facts", slow_facts)

    with pytest.raises(DecFactsExpiredError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)


async def test_double_unavailable_raises_service_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """两路都失败且不是 404 / 410 时，统一归为 503 依赖不可用。"""

    async def fake_config(config_version: str):
        raise DecServiceUnavailableError()

    async def fake_facts(facts_ref: str):
        raise DecServiceUnavailableError()

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=fake_facts)

    with pytest.raises(DecServiceUnavailableError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)


async def test_budget_exhaustion_raises_service_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """总预算耗尽时在预算时刻附近中止并归为 503，不等两路慢响应。"""

    async def slow_config(config_version: str):
        await asyncio.sleep(0.5)
        return snapshot()

    async def slow_facts(facts_ref: str):
        await asyncio.sleep(0.5)
        return facts()

    _install_fetch_stubs(monkeypatch, config_loader=slow_config, facts_loader=slow_facts)

    started = time.perf_counter()
    with pytest.raises(DecServiceUnavailableError):
        await facts_module.load_decision_inputs(
            CONFIG_VERSION,
            FACTS_REF_OPEN_FIRST,
            budget_seconds=0.02,
        )
    elapsed = time.perf_counter() - started

    assert elapsed < 0.4


async def test_version_mismatch_raises_domain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """04 事实的配置版本与请求不一致时抛版本冲突领域异常。"""

    async def fake_config(config_version: str):
        return snapshot()

    async def fake_facts(facts_ref: str):
        return facts(facts_data(config_version=OTHER_CONFIG_VERSION))

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=fake_facts)

    with pytest.raises(DecVersionMismatchError):
        await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)


async def test_config_cached_across_requests_but_facts_fetched_every_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同版本两次请求：03 只加载一次（命中缓存），04 每次实拉。"""
    snap = snapshot()
    fact = facts()
    counts = {"config": 0, "facts": 0}

    async def fake_config(config_version: str):
        counts["config"] += 1
        return snap

    async def fake_facts(facts_ref: str):
        counts["facts"] += 1
        return fact

    _install_fetch_stubs(monkeypatch, config_loader=fake_config, facts_loader=fake_facts)

    await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)
    await facts_module.load_decision_inputs(CONFIG_VERSION, FACTS_REF_OPEN_FIRST)

    assert counts == {"config": 1, "facts": 2}


async def test_load_facts_snapshot_only_fetches_facts_and_returns_dec_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """02 回放专用单拉：只调用 04，不触碰 03。"""

    async def fail_config(config_version: str):
        raise AssertionError("回放不应回查 03")

    async def fake_facts(facts_ref: str):
        return facts()

    _install_fetch_stubs(monkeypatch, config_loader=fail_config, facts_loader=fake_facts)

    result = await facts_module.load_facts_snapshot(FACTS_REF_OPEN_FIRST)

    assert result == facts()


@pytest.mark.parametrize(
    "error",
    [DecFactsExpiredError(), DecServiceUnavailableError()],
    ids=["facts-expired", "service-unavailable"],
)
async def test_load_facts_snapshot_propagates_facts_domain_errors(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """04 单拉的领域异常原样上抛（410 / 503 由调用方映射）。"""

    async def fail_config(config_version: str):
        raise AssertionError("回放不应回查 03")

    async def failing_facts(facts_ref: str):
        raise error

    _install_fetch_stubs(monkeypatch, config_loader=fail_config, facts_loader=failing_facts)

    with pytest.raises(type(error)) as exc_info:
        await facts_module.load_facts_snapshot(FACTS_REF_OPEN_FIRST)

    assert exc_info.value is error


async def test_load_facts_snapshot_budget_exhaustion_raises_service_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """04 单拉总预算耗尽时在预算时刻附近中止并归为 503。"""

    async def fail_config(config_version: str):
        raise AssertionError("回放不应回查 03")

    async def slow_facts(facts_ref: str):
        await asyncio.sleep(0.5)
        return facts()

    _install_fetch_stubs(monkeypatch, config_loader=fail_config, facts_loader=slow_facts)

    started = time.perf_counter()
    with pytest.raises(DecServiceUnavailableError):
        await facts_module.load_facts_snapshot(
            FACTS_REF_OPEN_FIRST,
            budget_seconds=0.02,
        )
    elapsed = time.perf_counter() - started

    assert elapsed < 0.4
